import { useEffect, useRef, useState } from 'react'
import { swarmChat, swarmModels, swarmRun, swarmRuns, swarmStatus, swarmStopRun, swarmPickFolder, swarmOpenFolder, swarmOpenPath, swarmReport, loaderStatus, startBackend, orchestratorStart, orchestratorLaunch, orchestratorPlan, orchestratorRun, orchestratorRuns, orchestratorResolve, orchestratorMemory, orchestratorSaveMemory, orchestratorSaveLessons, orchestratorReportBug, orchestratorTaskAction, orchestratorStop, type SwarmProfile, type OrchestratorTask, type OrchestratorPlan, type OrchestratorSession, type OrchestratorMemory, type LoaderStatus } from '../api'

interface RunReport {
  success?: boolean
  error?: string
  review?: {
    status?: string
    issues?: { severity?: string; file?: string; description?: string; suggestion?: string }[]
    recommendations?: string[]
  }
  tests?: { status?: string; command?: string; exit_code?: number; output?: string }
  evidence?: { success?: boolean; unresolved_risks?: string[] }
  files_written?: { path?: string; action?: string; bytes?: number }[]
  build?: { status?: string; artifact?: string }
  explore?: { status?: string; output?: string }
}

const GOAL_TEMPLATES = [
  { label: 'Web app', text: 'Build a small web app for this project with a clean UI and working core flow.' },
  { label: 'Fix & test', text: 'Add missing tests, fix every failing test, and make the build pass.' },
  { label: 'Refactor', text: 'Refactor the code for clarity and modularity without changing behaviour.' },
  { label: 'README', text: 'Write a clear README with quick start, usage and development notes.' },
]

// Mirrors server/orchestrator_agents.py: implementation, self-review and memory
// agents are always on; optional stages can be skipped per task.
const ORCH_AGENTS = ['planner', 'coder', 'reviewer', 'tester', 'polisher', 'compiler', 'explorer', 'debugger', 'archivist', 'asset', 'docs', 'release', 'auditor']
const ORCH_OPTIONAL_AGENTS = new Set(['explorer', 'polisher', 'compiler', 'asset', 'docs', 'release'])

function agentIsOn(agents: string[] | undefined, agent: string): boolean {
  if (!agents || agents.length === 0) return true
  if (!ORCH_OPTIONAL_AGENTS.has(agent)) return true
  return agents.includes(agent)
}

// One line of the swarm CLI's NDJSON stream. The swarm emits its own event
// names; we only special-case the ones the UI renders distinctly and dim the
// rest, so new event types keep flowing through without a frontend change.
interface SwarmEvent {
  type?: string
  [key: string]: unknown
}

interface Row {
  id: string
  kind: 'stage_start' | 'stage_end' | 'file_written' | 'run_end' | 'other'
  text: string
  error?: boolean
}

function requestNotifyPermission() {
  try {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      void Notification.requestPermission()
    }
  } catch {
    // notifications are optional
  }
}

function notifyUser(title: string, body: string) {
  try {
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      new Notification(title, { body })
    }
  } catch {
    // notifications are optional
  }
}

function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  const m = Math.floor(s / 60)
  const sec = s % 60
  return m > 0 ? `${m}:${String(sec).padStart(2, '0')}` : `${sec}s`
}

function pick(ev: SwarmEvent, ...keys: string[]): unknown {
  for (const k of keys) {
    if (ev[k] !== undefined) return ev[k]
  }
  return undefined
}

function shortValue(value: unknown, max = 180): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') {
    const flat = value.replace(/\s+/g, ' ').trim()
    return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat
  }
  if (Array.isArray(value)) {
    const items = value.slice(0, 4).map((v) => shortValue(v, 60)).filter(Boolean)
    const more = value.length > 4 ? ` +${value.length - 4}` : ''
    return items.join(', ') + more
  }
  if (typeof value === 'object') return shortValue(JSON.stringify(value), max)
  return String(value)
}

function eventSummary(ev: SwarmEvent): string {
  const type = String(ev.type ?? 'event')
  const parts: string[] = []
  for (const [key, value] of Object.entries(ev)) {
    if (key === 'type' || key === 'ts' || value === undefined || value === null || value === '') continue
    const rendered = shortValue(
      value,
      key === 'error' || key === 'reason' || key === 'line' ? 240 : 120,
    )
    if (rendered) parts.push(`${key}: ${rendered}`)
  }
  return parts.length ? `${type} — ${parts.join(' · ')}` : type
}

function toRow(ev: SwarmEvent): Omit<Row, 'id'> {
  const type = ev.type ?? ''
  if (type === 'stage_start') {
    const name = pick(ev, 'stage', 'name', 'label')
    return { kind: 'stage_start', text: `▶ ${name ?? 'stage'} started` }
  }
  if (type === 'stage_end') {
    const name = pick(ev, 'stage', 'name', 'label')
    const status = pick(ev, 'status', 'state')
    const suffix = status ? ` — ${status}` : ''
    return {
      kind: 'stage_end',
      text: `✓ ${name ?? 'stage'} done${suffix}`,
      error: /fail|error/i.test(String(status ?? '')),
    }
  }
  if (type === 'file_written') {
    const path = pick(ev, 'path', 'file', 'target')
    return { kind: 'file_written', text: String(path ?? 'file') }
  }
  if (type === 'run_end') {
    const ok = pick(ev, 'success', 'ok', 'status')
    const success = ok === true || ok === 'success' || ok === 'ok'
    const duration = pick(ev, 'duration', 'duration_s', 'elapsed')
    const dur = duration !== undefined ? ` · ${duration}s` : ''
    return {
      kind: 'run_end',
      text: success ? `✓ Swarm finished successfully${dur}` : `✗ Swarm failed${dur}`,
      error: !success,
    }
  }
  if (type === 'run_start') {
    const task = shortValue(pick(ev, 'task', 'goal'), 200)
    return { kind: 'other', text: `Run started${task ? ` — ${task}` : ''}` }
  }
  if (type === 'swarm_stderr' || type === 'stderr' || type === 'swarm_stdout' || type === 'stdout') {
    const line = shortValue(pick(ev, 'line', 'message', 'text'), 400)
    const isErr = type !== 'swarm_stdout' && type !== 'stdout'
    return {
      kind: 'other',
      text: `${isErr ? 'stderr' : 'stdout'}: ${line || '(empty)'}`,
      error: isErr && /error|fail|503|exception|traceback/i.test(line),
    }
  }
  if (type === 'coder_assigned') {
    const subtask = shortValue(pick(ev, 'subtask', 'task'), 80)
    const model = shortValue(pick(ev, 'model'), 80)
    return {
      kind: 'other',
      text: `Coder assigned${subtask ? ` — ${subtask}` : ''}${model ? ` (${model})` : ''}`,
    }
  }
  if (type === 'test_result') {
    const status = shortValue(pick(ev, 'status'), 40) || 'unknown'
    const code = pick(ev, 'exit_code')
    const command = shortValue(pick(ev, 'command'), 120)
    const tail = shortValue(pick(ev, 'output_tail'), 300)
    return {
      kind: 'other',
      text: `Tests ${status}${code !== undefined && code !== null ? ` (exit ${code})` : ''}${command ? ` — ${command}` : ''}${tail ? ` — ${tail}` : ''}`,
      error: /fail|error/i.test(status) || (typeof code === 'number' && code !== 0),
    }
  }
  if (type === 'fix_iteration') {
    const iteration = pick(ev, 'iteration')
    const reason = shortValue(pick(ev, 'reason'), 240)
    return {
      kind: 'other',
      text: `Fix iteration${iteration !== undefined ? ` ${iteration}` : ''}${reason ? ` — ${reason}` : ''}`,
    }
  }
  if (type === 'sandbox_failed' || type === 'sandbox_retry') {
    const files = shortValue(pick(ev, 'files'), 200)
    const command = shortValue(pick(ev, 'command'), 140)
    return {
      kind: 'other',
      text: `${type === 'sandbox_failed' ? 'Sandbox failed' : 'Sandbox retry'}${files ? ` — ${files}` : ''}${command ? ` — ${command}` : ''}`,
      error: type === 'sandbox_failed',
    }
  }
  return {
    kind: 'other',
    text: eventSummary(ev),
    error: /error|fail/i.test(type) || Boolean(ev.error) || Boolean(ev.stderr),
  }
}

function rowClass(kind: Row['kind']): string {
  switch (kind) {
    case 'stage_start':
      return 'swarm-row swarm-stage'
    case 'stage_end':
      return 'swarm-row swarm-stage'
    case 'file_written':
      return 'swarm-row swarm-file'
    case 'run_end':
      return 'swarm-row swarm-verdict'
    default:
      return 'swarm-row swarm-dim'
  }
}

const AGENT_LABELS: Record<string, string> = {
  planner: 'Planner',
  coder: 'Coder',
  reviewer: 'Reviewer',
  tester: 'Tester',
  polisher: 'Polisher',
  compiler: 'Compiler',
  explorer: 'Explorer',
  debugger: 'Debugger',
  archivist: 'Archivist',
  asset: 'Asset',
  docs: 'Docs',
  release: 'Release',
  auditor: 'Auditor',
}

const AGENT_ICONS: Record<string, string> = {
  planner: '📋',
  coder: '💻',
  reviewer: '🔍',
  tester: '🧪',
  polisher: '✨',
  compiler: '📦',
  explorer: '🕹️',
  debugger: '🩺',
  archivist: '📚',
  asset: '🎨',
  docs: '📖',
  release: '🚀',
  auditor: '🧾',
}

const AGENT_ORDER = ['planner', 'coder', 'reviewer', 'tester', 'asset', 'polisher', 'explorer', 'auditor', 'compiler', 'docs', 'release', 'debugger', 'archivist']

// The CLI names its stages after pipeline phases; map them to the agent that
// owns each phase so the cards light up as the run moves down the pipeline.
const STAGE_TO_AGENT: Record<string, string> = {
  plan: 'planner',
  implement: 'coder',
  review: 'reviewer',
  generate_tests: 'tester',
  run_tests: 'tester',
  polish: 'polisher',
  build: 'compiler',
  explore: 'explorer',
  debug_triage: 'debugger',
  archive: 'archivist',
  assets: 'asset',
  docs: 'docs',
  release: 'release',
  audit: 'auditor',
}

const STAGE_LABELS: Record<string, string> = {
  plan: 'Plan',
  implement: 'Implement',
  review: 'Review',
  generate_tests: 'Generate tests',
  run_tests: 'Run tests',
  polish: 'Polish',
  build: 'Build',
  explore: 'Explore',
  debug_triage: 'Debug',
  archive: 'Archive',
  assets: 'Assets',
  docs: 'Docs',
  release: 'Release',
  audit: 'Audit',
  tools: 'Tools',
  tool_stage: 'Tools',
  coder: 'Code',
  fix: 'Fix',
  verify: 'Verify',
}

type AgentState = 'idle' | 'running' | 'done' | 'failed'

interface AgentInfo {
  state: AgentState
  detail: string
}

function idleAgents(): Record<string, AgentInfo> {
  return Object.fromEntries(AGENT_ORDER.map((a) => [a, { state: 'idle', detail: '' }]))
}

interface Stats {
  files: number
  duration: string
  review: string
  tests: string
  result: string
}

const EMPTY_STATS: Stats = { files: 0, duration: '–', review: '–', tests: '–', result: '–' }

// Model picks survive restarts; an empty string means "swarm default".
function loadAgentModels(): Record<string, string> {
  try {
    return JSON.parse(localStorage.getItem('syrudas.swarmAgentModels') ?? '{}') as Record<
      string,
      string
    >
  } catch {
    return {}
  }
}

function loadCoderModels(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem('syrudas.swarmCoderModels') ?? '[]')
    return Array.isArray(v) ? (v.filter((x) => typeof x === 'string') as string[]) : []
  } catch {
    return []
  }
}

export default function SwarmView({
  handoff,
  onHandoffConsumed,
  runId,
  orchestratorId,
  onRunStarted,
  onOrchestratorStarted,
  onRunsChanged,
}: {
  /** a task handed off from the main chat - fired once availability is known */
  handoff?: string | null
  onHandoffConsumed?: () => void
  /** the persisted run selected in the sidebar; null = fresh panel */
  runId?: string | null
  /** the persisted orchestrator session selected in the sidebar */
  orchestratorId?: string | null
  /** a run we started just got its server-side id (and sidebar entry) */
  onRunStarted?: (id: string) => void
  /** an orchestrator session we started got its server-side id */
  onOrchestratorStarted?: (id: string) => void
  /** run metadata changed (status/verdict) - refresh the sidebar list */
  onRunsChanged?: () => void
}) {
  const [status, setStatus] = useState<{ available: boolean; path: string } | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [agentInfos, setAgentInfos] = useState<Record<string, AgentInfo>>(idleAgents)
  const [stats, setStats] = useState<Stats>(EMPTY_STATS)
  const [message, setMessage] = useState(
    () => localStorage.getItem('syrudas.goalDraft') ?? '',
  )
  const [recentGoals, setRecentGoals] = useState<string[]>(() => {
    try {
      const raw = JSON.parse(localStorage.getItem('syrudas.recentGoals') ?? '[]')
      return Array.isArray(raw) ? (raw.filter((x) => typeof x === 'string') as string[]) : []
    } catch {
      return []
    }
  })
  const [project, setProject] = useState(() => localStorage.getItem('syrudas.project') ?? '')
  const [recentProjects, setRecentProjects] = useState<string[]>([])
  const [resolvedProject, setResolvedProject] = useState<{
    workspace: string
    exists: boolean
    is_new: boolean
    entries: number
    is_empty: boolean
  } | null>(null)
  const [memoryInfo, setMemoryInfo] = useState<OrchestratorMemory | null>(null)
  const [memoryTick, setMemoryTick] = useState(0)
  const [stages, setStages] = useState<{ name: string; status: 'running' | 'done' | 'failed' }[]>([])
  const [logFilter, setLogFilter] = useState<'all' | 'stages' | 'files' | 'errors' | 'other'>('all')
  const [logQuery, setLogQuery] = useState('')
  const [autoScroll, setAutoScroll] = useState(true)
  const [copiedLog, setCopiedLog] = useState(false)
  const [elapsed, setElapsed] = useState(0)
  const [workspace, setWorkspace] = useState('')
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [orchNote, setOrchNote] = useState('')
  const [orchSessionId, setOrchSessionId] = useState<string | null>(null)
  const [orchDetails, setOrchDetails] = useState<{
    id: string
    workspace: string
    profile_id: string
    attempts: number
    run_ids: string[]
    status: string
    error: string
  } | null>(null)
  const [orchTasks, setOrchTasks] = useState<OrchestratorTask[]>([])
  const [taskBusy, setTaskBusy] = useState<string | null>(null)
  const [report, setReport] = useState<RunReport | null>(null)
  const [reportTick, setReportTick] = useState(0)
  const [runWorkspace, setRunWorkspace] = useState('')
  const [editingMemory, setEditingMemory] = useState(false)
  const [memoryDraft, setMemoryDraft] = useState('')
  const [lessonsDraft, setLessonsDraft] = useState('')
  const [memoryBusy, setMemoryBusy] = useState(false)
  const [loader, setLoader] = useState<LoaderStatus | null>(null)
  const [preloading, setPreloading] = useState(false)
  const [loaderNote, setLoaderNote] = useState('')
  const [soundEnabled, setSoundEnabled] = useState(
    () => localStorage.getItem('syrudas.notifySound') !== '0',
  )
  const [toast, setToast] = useState<{ text: string; kind: 'ok' | 'err' } | null>(null)
  const [bugOpen, setBugOpen] = useState(false)
  const [bugText, setBugText] = useState('')
  const [bugBusy, setBugBusy] = useState(false)
  const [modelsFetched, setModelsFetched] = useState(false)
  const startedAtRef = useRef<number | null>(null)
  const notifiedRef = useRef<Set<string>>(new Set())
  const [plannerModel, setPlannerModel] = useState(
    () => localStorage.getItem('syrudas.plannerModel') ?? 'codestral',
  )
  const [planPreview, setPlanPreview] = useState<OrchestratorPlan | null>(null)
  const [planBusy, setPlanBusy] = useState(false)
  const [models, setModels] = useState<string[]>([])
  const [agents, setAgents] = useState<string[]>([])
  const [defaults, setDefaults] = useState<Record<string, string>>({})
  const [agentModels, setAgentModels] = useState<Record<string, string>>(loadAgentModels)
  // coder ensemble picks: multiple models take turns implementing subtasks
  const [coderModels, setCoderModels] = useState<string[]>(loadCoderModels)
  const [profiles, setProfiles] = useState<SwarmProfile[]>([])
  const [profileId, setProfileId] = useState(
    () => localStorage.getItem('syrudas.swarmModelProfile') ?? 'custom',
  )
  const listRef = useRef<HTMLDivElement>(null)
  const abortRef = useRef<AbortController | null>(null)
  // the run this view is live-streaming right now; a matching runId prop must
  // NOT trigger a reload-from-db, or the replay would fight the live stream
  const liveRunRef = useRef<string | null>(null)
  // mirror of `running` for effects (state is stale inside their closures)
  const runningRef = useRef(false)

  function rememberGoal(goal: string) {
    const g = goal.trim()
    if (!g) return
    setRecentGoals((prev) => {
      const next = [g, ...prev.filter((x) => x !== g)].slice(0, 5)
      localStorage.setItem('syrudas.recentGoals', JSON.stringify(next))
      return next
    })
  }

  function playChime() {
    if (!soundEnabled) return
    try {
      const Ctor = window.AudioContext
        || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
      if (!Ctor) return
      const ctx = new Ctor()
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'sine'
      osc.frequency.value = 880
      gain.gain.setValueAtTime(0.0001, ctx.currentTime)
      gain.gain.exponentialRampToValueAtTime(0.08, ctx.currentTime + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35)
      osc.connect(gain)
      gain.connect(ctx.destination)
      osc.start()
      osc.stop(ctx.currentTime + 0.4)
      window.setTimeout(() => { void ctx.close().catch(() => {}) }, 600)
    } catch {
      // sound is optional
    }
  }

  function showToast(text: string, kind: 'ok' | 'err' = 'ok') {
    setToast({ text, kind })
    window.setTimeout(() => setToast(null), 5000)
  }

  function notifyDone(title: string, body: string, ok: boolean) {
    notifyUser(title, body)
    playChime()
    showToast(`${ok ? '✓' : '✗'} ${title}${body ? ` — ${body}` : ''}`, ok ? 'ok' : 'err')
  }

  function applySession(s: OrchestratorSession) {
    setOrchDetails({
      id: s.id,
      workspace: s.workspace,
      profile_id: s.profile_id,
      attempts: s.attempts,
      run_ids: s.run_ids || [],
      status: s.status,
      error: s.error || '',
    })
    const tasks = s.plan?.tasks ?? []
    const done = tasks.filter((t) => t.status === 'success').length
    setOrchTasks(tasks)
    setOrchNote(
      `Orchestrator ${s.status} — attempt ${s.attempts}` +
        (tasks.length ? ` · ${done}/${tasks.length} tasks done` : '') +
        (s.error ? `: ${s.error}` : ''),
    )
    setOrchSessionId(s.status === 'running' ? s.id : null)
    return tasks
  }

  useEffect(() => {
    localStorage.setItem('syrudas.goalDraft', message)
  }, [message])

  const activeRun = running || !!orchSessionId
  useEffect(() => {
    if (!activeRun) {
      setElapsed(0)
      return
    }
    if (!startedAtRef.current) startedAtRef.current = Date.now()
    setElapsed(Math.floor((Date.now() - startedAtRef.current) / 1000))
    const timer = window.setInterval(() => {
      setElapsed(Math.floor((Date.now() - (startedAtRef.current ?? Date.now())) / 1000))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [activeRun])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && (running || orchSessionId)) {
        e.preventDefault()
        stop()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running, orchSessionId])

  useEffect(() => {
    swarmStatus().then(setStatus).catch(() => setStatus({ available: false, path: '' }))
    swarmModels()
      .then((m) => {
        setModels(m.models)
        setAgents(m.agents)
        setDefaults(m.defaults)
        const nextProfiles = m.profiles ?? []
        setProfiles(nextProfiles)
        const savedProfileId = localStorage.getItem('syrudas.swarmModelProfile')
        const savedProfile = nextProfiles.find((p) => p.id === savedProfileId)
        // A profile already supplied the picks; the config.json fallback below
        // must not overwrite them, or the label and the ensemble disagree.
        let profileApplied = false
        if (savedProfile) {
          setAgentModels({ ...savedProfile.agent_models })
          setCoderModels([...savedProfile.coder_models])
          profileApplied = true
        } else if (savedProfileId) {
          setProfileId('custom')
        } else if (
          !localStorage.getItem('syrudas.swarmAgentModels') &&
          !localStorage.getItem('syrudas.swarmCoderModels')
        ) {
          // First visit: the swarm's own config.json is the Everyday preset,
          // so show those picks instead of a blank set of selects.
          const everyday = nextProfiles.find((p) => p.id === 'everyday')
          if (everyday) {
            setProfileId(everyday.id)
            setAgentModels({ ...everyday.agent_models })
            setCoderModels([...everyday.coder_models])
            profileApplied = true
          }
        }
        // First visit with no profile (older backend): seed the ensemble picks
        // from the engine config's own coder_models so the UI matches what the
        // swarm would do anyway.
        if (!profileApplied &&
          !localStorage.getItem('syrudas.swarmCoderModels') && m.coder_models?.length) {
          setCoderModels(m.coder_models)
        }
        // Prune saved picks the endpoint no longer serves - a stale model id
        // (renamed/removed in LM Studio) silently fails every run with a 400.
        if (m.models.length) {
          setAgentModels((prev) => {
            const pruned = Object.fromEntries(
              Object.entries(prev).filter(([, v]) => m.models.includes(v)),
            )
            if (Object.keys(pruned).length !== Object.keys(prev).length) {
              localStorage.setItem('syrudas.swarmAgentModels', JSON.stringify(pruned))
            }
            return pruned
          })
          setCoderModels((prev) => {
            const pruned = prev.filter((v) => m.models.includes(v))
            if (pruned.length !== prev.length) {
              localStorage.setItem('syrudas.swarmCoderModels', JSON.stringify(pruned))
            }
            return pruned
          })
        }
      })
      .catch(() => {})
    setModelsFetched(true)
  }, [])

  // Restore a running orchestrator session after a reload/navigation, and
  // collect recent project folders for quick reuse.
  useEffect(() => {
    let cancelled = false
    Promise.allSettled([orchestratorRuns(), swarmRuns()]).then(([orchRes, runRes]) => {
      if (cancelled) return
      const sessions = orchRes.status === 'fulfilled' ? orchRes.value : []
      const runs = runRes.status === 'fulfilled' ? runRes.value : []
      const projects = Array.from(new Set(
        [...sessions.map((s) => s.workspace), ...runs.map((r) => r.workspace)]
          .filter((w): w is string => Boolean(w && w.trim())),
      )).slice(0, 6)
      setRecentProjects(projects)
      const active = !orchestratorId && !runId
        ? sessions.find((s) => s.status === 'running')
        : undefined
      if (active) {
        applySession(active)
        onOrchestratorStarted?.(active.id)
        if (active.current_run_id) onRunStarted?.(active.current_run_id)
      }
    }).catch(() => {})
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Preview the resolved project folder before starting.
  useEffect(() => {
    const proj = project.trim()
    const ws = workspace.trim()
    if (!proj && !ws) {
      setResolvedProject(null)
      return
    }
    const timer = window.setTimeout(() => {
      orchestratorResolve(proj || undefined, ws || undefined)
        .then((info) => setResolvedProject(info.workspace ? info : null))
        .catch(() => setResolvedProject(null))
    }, 250)
    return () => window.clearTimeout(timer)
  }, [project, workspace])

  // Load the project's remembered notes / prior sessions for display.
  useEffect(() => {
    if (!resolvedProject?.workspace) {
      setMemoryInfo(null)
      return
    }
    let cancelled = false
    orchestratorMemory(project.trim() || undefined, workspace.trim() || undefined)
      .then((m) => {
        if (!cancelled) setMemoryInfo(m)
      })
      .catch(() => {
        if (!cancelled) setMemoryInfo(null)
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resolvedProject?.workspace, memoryTick])

  useEffect(() => {
    if (memoryInfo) {
      setMemoryDraft(memoryInfo.project_md || '')
      setLessonsDraft(memoryInfo.global_lessons || '')
    }
  }, [memoryInfo?.project_md, memoryInfo?.global_lessons])

  useEffect(() => {
    loaderStatus().then(setLoader).catch(() => setLoader(null))
  }, [])

  useEffect(() => {
    const proj = project.trim()
    if (!proj || profiles.length === 0) return
    try {
      const map = JSON.parse(localStorage.getItem('syrudas.projectProfiles') ?? '{}') as Record<string, string>
      const saved = map[proj]
      if (saved && saved !== profileId && profiles.some((p) => p.id === saved)) {
        const profile = profiles.find((p) => p.id === saved)
        if (profile) {
          setProfileId(saved)
          setAgentModels({ ...profile.agent_models })
          setCoderModels([...profile.coder_models])
          localStorage.setItem('syrudas.swarmModelProfile', saved)
          localStorage.setItem('syrudas.swarmAgentModels', JSON.stringify(profile.agent_models))
          localStorage.setItem('syrudas.swarmCoderModels', JSON.stringify(profile.coder_models))
        }
      }
    } catch {
      // ignore malformed local settings
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project, profiles])

  // Load the selected run's report (review issues, tests, evidence, artifacts).
  useEffect(() => {
    if (!runId) {
      setReport(null)
      return
    }
    let cancelled = false
    swarmReport(runId)
      .then((res) => {
        if (!cancelled) setReport((res.report || null) as unknown as RunReport | null)
      })
      .catch(() => {
        if (!cancelled) setReport(null)
      })
    return () => {
      cancelled = true
    }
  }, [runId, reportTick])

  // Load a persisted orchestrator session selected in the sidebar.
  useEffect(() => {
    if (!orchestratorId) return
    let cancelled = false
    orchestratorRun(orchestratorId)
      .then((s) => {
        if (cancelled) return
        applySession(s)
        if (s.current_run_id) onRunStarted?.(s.current_run_id)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orchestratorId])

  // Selecting a plain swarm run clears any orchestrator task context.
  useEffect(() => {
    if (!orchestratorId && runId) {
      setOrchTasks([])
      setOrchNote('')
    }
  }, [runId, orchestratorId])

  // keep the newest event in view as the stream grows (unless the user scrolled up)
  useEffect(() => {
    const el = listRef.current
    if (el && autoScroll) el.scrollTop = el.scrollHeight
  }, [rows, autoScroll])

  useEffect(() => {
    return () => abortRef.current?.abort()
  }, [])

  function agentFor(ev: SwarmEvent): string | undefined {
    const stage = String(ev.stage ?? '')
    if (STAGE_TO_AGENT[stage]) return STAGE_TO_AGENT[stage]
    const agent = String(ev.agent ?? '')
    return AGENT_LABELS[agent] ? agent : undefined
  }

  // Route each event to the console row plus the card/stat it affects.
  function handleEvent(ev: SwarmEvent) {
    setRows((r) => [...r, { id: crypto.randomUUID(), ...toRow(ev) }])
    const type = ev.type ?? ''
    const agent = agentFor(ev)
    const stageName = String(pick(ev, 'stage', 'name', 'label') ?? '')
    if (type === 'stage_start') {
      if (stageName) {
        setStages((prev) => {
          const idx = prev.findIndex((s) => s.name === stageName)
          if (idx >= 0) {
            return prev.map((s, i) => (i === idx ? { ...s, status: 'running' } : s))
          }
          return [...prev, { name: stageName, status: 'running' }]
        })
      }
      if (agent) {
        const detail = pick(ev, 'detail')
        setAgentInfos((prev) => ({
          ...prev,
          [agent]: { state: 'running', detail: detail !== undefined ? String(detail) : '' },
        }))
      }
    } else if (type === 'stage_end') {
      const st = String(pick(ev, 'status', 'state') ?? '')
      const failed = /fail|error/i.test(st)
      if (stageName) {
        setStages((prev) => {
          const idx = prev.findIndex((s) => s.name === stageName)
          const status = failed ? 'failed' : 'done'
          if (idx >= 0) {
            return prev.map((s, i) => (i === idx ? { ...s, status } : s))
          }
          return [...prev, { name: stageName, status }]
        })
      }
      if (agent) {
        setAgentInfos((prev) => ({
          ...prev,
          [agent]: { state: failed ? 'failed' : 'done', detail: st },
        }))
      }
    } else if (type === 'file_written') {
      setStats((s) => ({ ...s, files: s.files + 1 }))
    } else if (type === 'test_result') {
      const st = pick(ev, 'status')
      if (st !== undefined) setStats((s) => ({ ...s, tests: String(st) }))
    } else if (type === 'run_end') {
      const ok = pick(ev, 'success', 'ok', 'status')
      const success = ok === true || ok === 'success' || ok === 'ok'
      const duration = pick(ev, 'duration', 'duration_s', 'elapsed')
      setStats((s) => ({
        ...s,
        result: success ? '✅ PASS' : '❌ FAIL',
        duration: duration !== undefined ? `${duration}s` : s.duration,
      }))
      setReportTick((n) => n + 1)
      if (!notifiedRef.current.has('run')) {
        notifiedRef.current.add('run')
        notifyDone(
          success ? 'Swarm run finished' : 'Swarm run failed',
          success ? 'The run completed successfully.'
            : String(pick(ev, 'error') || 'The run ended with an error.'),
          success,
        )
      }
    } else if (type === 'result') {
      // the CLI's final summary event is the authoritative source
      const res = ev as {
        success?: boolean
        duration_s?: number
        review?: { status?: string }
        tests?: { status?: string }
      }
      setStats((s) => ({
        ...s,
        result: res.success ? '✅ PASS' : '❌ FAIL',
        duration: res.duration_s !== undefined ? `${res.duration_s}s` : s.duration,
        review: res.review?.status ?? s.review,
        tests: res.tests?.status ?? s.tests,
      }))
      setReportTick((n) => n + 1)
      if (!notifiedRef.current.has('run')) {
        notifiedRef.current.add('run')
        notifyDone(
          res.success ? 'Swarm run finished' : 'Swarm run failed',
          res.success ? 'The run completed successfully.' : 'The run ended with an error.',
          Boolean(res.success),
        )
      }
    }
  }

  function resetBoard() {
    setRows([])
    setStages([])
    setLogFilter('all')
    setLogQuery('')
    setAutoScroll(true)
    setCopiedLog(false)
    setAgentInfos(idleAgents())
    setStats(EMPTY_STATS)
    setError('')
    setReport(null)
    setRunWorkspace('')
  }

  // Load a persisted run selected in the sidebar. Completed runs replay once;
  // a run that is still going gets polled until it settles, so you can leave
  // the page mid-run and come back to a live, updating board.
  useEffect(() => {
    if (!runId) {
      // fresh panel - but don't wipe a run that is streaming right now
      if (!runningRef.current) {
        resetBoard()
        liveRunRef.current = null
      }
      return
    }
    if (runId === liveRunRef.current) return // already streaming it live
    let cancelled = false
    let timer: number | undefined
    let replayed = 0
    const load = async () => {
      try {
        const run = await swarmRun(runId)
        if (cancelled) return
        if (replayed === 0) resetBoard()
        setRunWorkspace(run.workspace || '')
        const lines = run.events.split('\n').filter(Boolean)
        for (; replayed < lines.length; replayed++) {
          try {
            handleEvent(JSON.parse(lines[replayed]) as SwarmEvent)
          } catch {
            // DB appends are whole lines, so a parse failure means corrupt
            // data, not a torn write - skip it rather than stall the replay
          }
        }
        if (run.status === 'running') {
          timer = window.setTimeout(() => void load(), 2500)
        } else {
          onRunsChanged?.()
        }
      } catch (e) {
        if (!cancelled) setError(String(e))
      }
    }
    void load()
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId])

  // A handoff from the main chat arrives as a prop: fire it as a task once
  // availability is known; if the swarm is busy or down, just prefill the
  // composer so the text isn't lost. The ref guard absorbs StrictMode's
  // double effect run, which would otherwise send the task twice.
  const handoffRef = useRef<string | null>(null)
  useEffect(() => {
    if (!handoff) {
      handoffRef.current = null
      return
    }
    if (status === null || handoffRef.current === handoff) return
    handoffRef.current = handoff
    onHandoffConsumed?.()
    if (status.available && !running) {
      void send(handoff)
    } else {
      setMessage(handoff)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handoff, status])

  function markCustom() {
    setProfileId('custom')
    localStorage.removeItem('syrudas.swarmModelProfile')
  }

  function selectProfile(id: string) {
    const profile = profiles.find((p) => p.id === id)
    if (!profile) return
    const nextAgents = { ...profile.agent_models }
    const nextCoders = [...profile.coder_models]
    setProfileId(id)
    setAgentModels(nextAgents)
    setCoderModels(nextCoders)
    localStorage.setItem('syrudas.swarmModelProfile', id)
    localStorage.setItem('syrudas.swarmAgentModels', JSON.stringify(nextAgents))
    localStorage.setItem('syrudas.swarmCoderModels', JSON.stringify(nextCoders))
    const proj = project.trim()
    if (proj) {
      try {
        const map = JSON.parse(localStorage.getItem('syrudas.projectProfiles') ?? '{}') as Record<string, string>
        map[proj] = id
        localStorage.setItem('syrudas.projectProfiles', JSON.stringify(map))
      } catch {
        // ignore malformed local settings
      }
    }
  }

  async function send(override?: string) {
    const msg = (override ?? message).trim()
    if (!msg || running) return
    setError('')
    setRunning(true)
    runningRef.current = true
    rememberGoal(msg)
    requestNotifyPermission()
    startedAtRef.current = Date.now()
    notifiedRef.current.delete('run')
    // each run is its own persisted entity - the board shows exactly this run
    resetBoard()
    const controller = new AbortController()
    abortRef.current = controller
    try {
      const resp = await swarmChat(
        msg,
        workspace.trim() || project.trim() || undefined,
        agentModels,
        coderModels,
      )
      if (!resp.ok || !resp.body) {
        const body = await resp.text()
        throw new Error(`${resp.status}: ${body.slice(0, 300)}`)
      }
      const reader = resp.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        // NDJSON: each complete line is one event; hold the trailing partial
        let idx: number
        while ((idx = buffer.indexOf('\n')) !== -1) {
          const line = buffer.slice(0, idx).trim()
          buffer = buffer.slice(idx + 1)
          if (!line) continue
          let ev: SwarmEvent
          try {
            ev = JSON.parse(line) as SwarmEvent
          } catch {
            continue
          }
          // server-injected first line: the run's sidebar identity
          if (ev.type === 'run_meta' && typeof ev.run_id === 'string') {
            liveRunRef.current = ev.run_id
            onRunStarted?.(ev.run_id)
            continue
          }
          handleEvent(ev)
        }
      }
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError(String(e))
    } finally {
      setRunning(false)
      runningRef.current = false
      abortRef.current = null
      onRunsChanged?.()
    }
  }

  async function browseFolder() {
    try {
      const res = await swarmPickFolder(resolvedProject?.workspace || project.trim() || undefined)
      if (res.path) {
        setProject(res.path)
        localStorage.setItem('syrudas.project', res.path)
      }
    } catch (e) {
      setError(String(e))
    }
  }

  async function openFolder() {
    if (!resolvedProject?.workspace) return
    try {
      await swarmOpenFolder(resolvedProject.workspace)
    } catch (e) {
      setError(String(e))
    }
  }

  function copyLog() {
    const text = filteredRows.map((r) => r.text).join('\n')
    try {
      navigator.clipboard?.writeText(text).then(() => {
        setCopiedLog(true)
        window.setTimeout(() => setCopiedLog(false), 1500)
      }).catch(() => {})
    } catch {
      // clipboard may be unavailable
    }
  }

  function downloadLog() {
    const text = rows.map((r) => r.text).join('\n')
    const blob = new Blob([text], { type: 'text/plain' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `swarm-events-${Date.now()}.log`
    a.click()
    URL.revokeObjectURL(url)
  }

  async function submitBugReport() {
    const desc = bugText.trim()
    const ws = runWorkspace || resolvedProject?.workspace || project.trim()
    if (!desc || !ws || bugBusy) return
    setBugBusy(true)
    setError('')
    try {
      const res = await orchestratorReportBug(
        ws, desc, project.trim() || undefined, profileId,
      )
      applySession(res.session)
      onOrchestratorStarted?.(res.session.id)
      if (res.session.current_run_id) onRunStarted?.(res.session.current_run_id)
      onRunsChanged?.()
      setBugOpen(false)
      setBugText('')
      showToast(
        `✓ Bug reported — fix task started${res.regression_test ? ` (${res.regression_test})` : ''}`,
      )
    } catch (e) {
      setError(String(e))
    } finally {
      setBugBusy(false)
    }
  }

  async function taskAction(taskId: string, action: 'skip' | 'retry' | 'cancel') {
    const sid = orchDetails?.id || orchSessionId || orchestratorId
    if (!sid || taskBusy) return
    setTaskBusy(taskId)
    setError('')
    try {
      const session = await orchestratorTaskAction(sid, taskId, action)
      applySession(session)
      onOrchestratorStarted?.(session.id)
      if (session.current_run_id) onRunStarted?.(session.current_run_id)
      onRunsChanged?.()
    } catch (e) {
      setError(String(e))
    } finally {
      setTaskBusy(null)
    }
  }

  async function openPath(path: string) {
    try {
      await swarmOpenPath(path)
    } catch (e) {
      setError(String(e))
    }
  }

  async function saveProjectMemory() {
    if (memoryBusy) return
    setMemoryBusy(true)
    try {
      const m = await orchestratorSaveMemory(
        project.trim() || undefined,
        workspace.trim() || undefined,
        memoryDraft,
      )
      setMemoryInfo(m)
      setMemoryTick((n) => n + 1)
      setEditingMemory(false)
      showToast('✓ Project memory saved')
    } catch (e) {
      setError(String(e))
    } finally {
      setMemoryBusy(false)
    }
  }

  async function clearProjectMemory() {
    if (memoryBusy) return
    if (!confirm('Clear PROJECT.md memory for this project?')) return
    setMemoryBusy(true)
    try {
      const m = await orchestratorSaveMemory(
        project.trim() || undefined,
        workspace.trim() || undefined,
        '',
      )
      setMemoryInfo(m)
      setMemoryDraft('')
      setMemoryTick((n) => n + 1)
      showToast('✓ Project memory cleared')
    } catch (e) {
      setError(String(e))
    } finally {
      setMemoryBusy(false)
    }
  }

  async function saveLessons() {
    if (memoryBusy) return
    setMemoryBusy(true)
    try {
      const res = await orchestratorSaveLessons(lessonsDraft)
      setMemoryInfo((prev) => prev ? { ...prev, global_lessons: res.content } : prev)
      showToast('✓ Global lessons saved')
    } catch (e) {
      setError(String(e))
    } finally {
      setMemoryBusy(false)
    }
  }

  async function preloadModels() {
    if (preloading) return
    setPreloading(true)
    setLoaderNote('Checking model loader…')
    try {
      const st = await loaderStatus()
      setLoader(st)
      const targets = missingProfileModels.filter((m) =>
        (st.backends || []).some((b) => b.id === m))
      if (targets.length === 0) {
        setLoaderNote(st.state === 'ok'
          ? 'All selected models are already served.'
          : `Loader state: ${st.state}${st.error ? ` (${st.error})` : ''}`)
        return
      }
      for (const id of targets) {
        try {
          await startBackend(id)
        } catch {
          // one failed backend must not block the others
        }
      }
      setLoaderNote(`Requested start for ${targets.length} model(s); they load in the background.`)
      try {
        const m = await swarmModels()
        setModels(m.models)
        setModelsFetched(true)
      } catch {
        // keep previous model list
      }
      setLoader(await loaderStatus().catch(() => st))
    } catch (e) {
      setLoaderNote(String(e))
    } finally {
      setPreloading(false)
    }
  }

  async function orchestrate() {
    const msg = message.trim()
    const proj = project.trim()
    if (!msg || running) return
    if (!proj) {
      setError('Enter a project folder or name first.')
      return
    }
    setError('')
    setOrchNote('')
    setPlanPreview(null)
    setRunning(true)
    rememberGoal(msg)
    requestNotifyPermission()
    startedAtRef.current = Date.now()
    notifiedRef.current.delete('run')
    try {
      const session = await orchestratorLaunch(
        msg,
        proj,
        workspace.trim() || undefined,
        profileId,
        agentModels,
        coderModels,
        plannerModel,
      )
      notifiedRef.current.delete(session.id)
      applySession(session)
      onOrchestratorStarted?.(session.id)
      if (session.current_run_id) onRunStarted?.(session.current_run_id)
      onRunsChanged?.()
    } catch (e) {
      setError(String(e))
    } finally {
      setRunning(false)
    }
  }

  async function previewPlan() {
    const msg = message.trim()
    const proj = project.trim()
    if (!msg || running || planBusy) return
    if (!proj) {
      setError('Enter a project folder or name first.')
      return
    }
    setError('')
    setOrchNote('Planning…')
    setPlanBusy(true)
    try {
      const plan = await orchestratorPlan(
        msg,
        workspace.trim() || undefined,
        profileId,
        agentModels,
        coderModels,
        plannerModel,
        proj,
      )
      setPlanPreview(plan)
      setOrchTasks(plan.tasks)
      setOrchNote(
        plan.planned
          ? `Plan ready — ${plan.tasks.length} task(s); edit and approve.`
          : 'Planner unavailable — single-task plan; edit and approve.',
      )
    } catch (e) {
      setError(String(e))
      setOrchNote('')
    } finally {
      setPlanBusy(false)
    }
  }

  function editPreviewTask(id: string, patch: Partial<OrchestratorTask>) {
    setPlanPreview((prev) => prev
      ? { ...prev, tasks: prev.tasks.map((t) => (t.id === id ? { ...t, ...patch } : t)) }
      : prev)
  }

  function addPreviewTask() {
    setPlanPreview((prev) => {
      if (!prev) return prev
      const ids = new Set(prev.tasks.map((t) => t.id))
      let n = prev.tasks.length + 1
      while (ids.has(`t${n}`)) n += 1
      const id = `t${n}`
      return {
        ...prev,
        tasks: [...prev.tasks, {
          id,
          title: 'New task',
          workspace: prev.workspace,
          profile_id: prev.profile_id,
          task: '',
          original_task: '',
          depends_on: [],
          agents: [],
          status: 'pending',
          run_id: null,
          attempts: 0,
          error: '',
        }],
      }
    })
  }

  function removePreviewTask(id: string) {
    setPlanPreview((prev) => prev ? {
      ...prev,
      tasks: prev.tasks
        .filter((t) => t.id !== id)
        .map((t) => ({ ...t, depends_on: (t.depends_on || []).filter((d) => d !== id) })),
    } : prev)
  }

  function movePreviewTask(id: string, delta: number) {
    setPlanPreview((prev) => {
      if (!prev) return prev
      const idx = prev.tasks.findIndex((t) => t.id === id)
      const next = idx + delta
      if (idx < 0 || next < 0 || next >= prev.tasks.length) return prev
      const tasks = [...prev.tasks]
      ;[tasks[idx], tasks[next]] = [tasks[next], tasks[idx]]
      return { ...prev, tasks }
    })
  }

  function togglePreviewDep(id: string, depId: string) {
    setPlanPreview((prev) => prev ? {
      ...prev,
      tasks: prev.tasks.map((t) => {
        if (t.id !== id) return t
        const deps = t.depends_on || []
        return {
          ...t,
          depends_on: deps.includes(depId)
            ? deps.filter((d) => d !== depId)
            : [...deps, depId],
        }
      }),
    } : prev)
  }

  function togglePreviewAgent(id: string, agent: string) {
    if (!ORCH_OPTIONAL_AGENTS.has(agent)) return
    setPlanPreview((prev) => prev ? {
      ...prev,
      tasks: prev.tasks.map((t) => {
        if (t.id !== id) return t
        const current = t.agents && t.agents.length ? t.agents : [...ORCH_AGENTS]
        const next = current.includes(agent)
          ? current.filter((a) => a !== agent)
          : [...current, agent]
        return { ...t, agents: next }
      }),
    } : prev)
  }

  async function approvePlan() {
    const plan = planPreview
    const msg = message.trim()
    const proj = project.trim()
    if (!plan || !msg || running || planBusy) return
    setError('')
    setPlanBusy(true)
    rememberGoal(msg)
    requestNotifyPermission()
    startedAtRef.current = Date.now()
    notifiedRef.current.delete('run')
    try {
      const session = await orchestratorStart(
        msg,
        workspace.trim() || undefined,
        profileId,
        agentModels,
        coderModels,
        true,
        plannerModel,
        { summary: plan.summary, tasks: plan.tasks },
        proj || undefined,
      )
      setPlanPreview(null)
      notifiedRef.current.delete(session.id)
      applySession(session)
      onOrchestratorStarted?.(session.id)
      if (session.current_run_id) onRunStarted?.(session.current_run_id)
      onRunsChanged?.()
    } catch (e) {
      setError(String(e))
    } finally {
      setPlanBusy(false)
    }
  }

  // Follow an orchestrator session: when it starts a retry (a new child run),
  // select that run so the board shows the active attempt, and refresh the
  // sidebar when the session settles.
  useEffect(() => {
    if (!orchSessionId) return
    const sid = orchSessionId
    let cancelled = false
    const poll = async () => {
      try {
        const s = await orchestratorRun(sid)
        if (cancelled) return
        applySession(s)
        if (s.current_run_id) onRunStarted?.(s.current_run_id)
        onRunsChanged?.()
        if (s.status === 'running') {
          window.setTimeout(() => void poll(), 3000)
        } else {
          if (!notifiedRef.current.has(s.id)) {
            notifiedRef.current.add(s.id)
            notifyDone(
              `Orchestrator ${s.status}`,
              s.goal + (s.error ? ` — ${s.error}` : ''),
              s.status === 'success',
            )
            setMemoryTick((n) => n + 1)
            setReportTick((n) => n + 1)
          }
          setOrchSessionId(null)
        }
      } catch {
        if (!cancelled) window.setTimeout(() => void poll(), 5000)
      }
    }
    void poll()
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orchSessionId])

  function stop() {
    if (orchSessionId) {
      const sid = orchSessionId
      setOrchNote('Stopping orchestrator…')
      orchestratorStop(sid)
        .catch((e) => setError(String(e)))
        .finally(() => {
          setOrchSessionId(null)
          onRunsChanged?.()
        })
      return
    }
    // detach the live stream, then tell the server to actually terminate the
    // CLI - closing the stream alone no longer stops the run (by design, so
    // navigation can't kill it)
    abortRef.current?.abort()
    const id = liveRunRef.current
    if (id) {
      swarmStopRun(id)
        .catch((e) => setError(String(e)))
        .finally(() => onRunsChanged?.())
    }
  }

  const unavailable = status !== null && !status.available
  const shownAgents = agents.length ? agents : AGENT_ORDER
  const selectedProfile = profiles.find((p) => p.id === profileId)
  const missingProfileModels = selectedProfile && models.length > 0
    ? Array.from(new Set([
        ...Object.values(selectedProfile.agent_models),
        ...selectedProfile.coder_models,
      ])).filter((m) => m && !models.includes(m))
    : []
  const statItems: [string, string][] = [
    [String(stats.files), 'Files written'],
    [stats.duration, 'Duration'],
    [stats.review, 'Review'],
    [stats.tests, 'Tests'],
    [stats.result, 'Result'],
  ]

  const logQ = logQuery.trim().toLowerCase()
  const filteredRows = rows.filter((r) => {
    const matchesFilter =
      logFilter === 'all' ? true
        : logFilter === 'stages'
          ? (r.kind === 'stage_start' || r.kind === 'stage_end' || r.kind === 'run_end')
          : logFilter === 'files'
            ? r.kind === 'file_written'
            : logFilter === 'errors'
              ? Boolean(r.error)
              : r.kind === 'other'
    return matchesFilter && (!logQ || r.text.toLowerCase().includes(logQ))
  })
  const taskTotal = orchTasks.length
  const taskDone = orchTasks.filter((t) => t.status === 'success').length
  const totalSteps = taskTotal || stages.length
  const doneSteps = taskTotal ? taskDone : stages.filter((s) => s.status !== 'running').length
  const progressPercent = totalSteps
    ? Math.round((doneSteps / totalSteps) * 100)
    : (running ? 8 : 0)
  const activeTask = orchTasks.find((t) => t.status === 'running')
  const activeStage = [...stages].reverse().find((s) => s.status === 'running')
  const currentLabel = activeTask
    ? `Task: ${activeTask.title}`
    : activeStage ? `Stage: ${STAGE_LABELS[activeStage.name] ?? activeStage.name}` : ''


  return (
    <div className="swarm">
      <div className="swarm-head">
        <h1>Swarm</h1>
        <p className="hint">
          Tell the orchestrator the project and goal. It plans the work, starts the agent swarm
          in that project folder, and retries failed runs automatically. Runs persist in the
          sidebar, so leaving this page loses nothing.
        </p>
      </div>

      {unavailable && (
        <div className="swarm-banner">
          ⚠ Swarm unavailable. Set <code>SYRUDAS_SWARM_PATH</code> to a directory containing{' '}
          <code>main.py</code>{status?.path ? ` (currently ${status.path})` : ''}.
        </div>
      )}

      <section className="swarm-launch">
        <div className="swarm-launch-row">
          <label>
            Project
            <div className="swarm-project-row">
              <input
                value={project}
                list="swarm-recent-projects"
                placeholder="project folder path or name (e.g. D:/projects/cube-game or cube-game)"
                onChange={(e) => {
                  setProject(e.target.value)
                  localStorage.setItem('syrudas.project', e.target.value)
                }}
              />
              <button
                type="button"
                className="btn"
                disabled={unavailable}
                onClick={() => void browseFolder()}
                title="Pick a project folder"
              >
                Browse…
              </button>
            </div>
            <span className="swarm-field-hint">
              Folder path, or a name created under the app's data/projects folder.
            </span>
            {resolvedProject && (
              <div className="swarm-resolved-row">
                <span className="swarm-field-hint swarm-resolved">
                  Will use: <code>{resolvedProject.workspace}</code>{' '}
                  {resolvedProject.is_new
                    ? '(new folder)'
                    : resolvedProject.is_empty
                      ? '(empty folder)'
                      : `(existing folder · ${resolvedProject.entries} item${resolvedProject.entries === 1 ? '' : 's'})`}
                </span>
                {resolvedProject.exists && (
                  <button
                    type="button"
                    className="btn btn-compact"
                    onClick={() => void openFolder()}
                    title="Open the project folder"
                  >
                    Open folder
                  </button>
                )}
              </div>
            )}
          </label>
          <datalist id="swarm-recent-projects">
            {recentProjects.map((p) => <option key={p} value={p} />)}
          </datalist>
          {recentProjects.length > 0 && (
            <div className="swarm-recent-projects">
              <span>Recent:</span>
              {recentProjects.slice(0, 4).map((p) => (
                <button
                  key={p}
                  type="button"
                  className="chip"
                  title={p}
                  onClick={() => {
                    setProject(p)
                    localStorage.setItem('syrudas.project', p)
                  }}
                >
                  {p.split(/[\\/]/).filter(Boolean).slice(-1)[0] || p}
                </button>
              ))}
            </div>
          )}
        </div>

        {(memoryInfo || resolvedProject?.workspace) && (
          <details className="swarm-memory">
            <summary>
              Project memory{memoryInfo ? ` — ${memoryInfo.sessions.length} prior session(s)` : ''}
              {memoryInfo?.project_md ? ' · PROJECT.md' : ''}
            </summary>
            {memoryInfo && memoryInfo.sessions.length > 0 && (
              <ul className="swarm-memory-sessions">
                {memoryInfo.sessions.map((s) => (
                  <li key={s.id}>
                    {s.status} · {s.goal} ({s.tasks_done}/{s.tasks_total} tasks)
                  </li>
                ))}
              </ul>
            )}
            {editingMemory ? (
              <div className="swarm-memory-edit">
                <textarea
                  value={memoryDraft}
                  rows={8}
                  placeholder="PROJECT.md — project notes, decisions, gotchas…"
                  onChange={(e) => setMemoryDraft(e.target.value)}
                />
                <div className="swarm-launch-actions">
                  <button className="btn btn-primary" disabled={memoryBusy} onClick={() => void saveProjectMemory()}>
                    Save memory
                  </button>
                  <button
                    className="btn"
                    disabled={memoryBusy}
                    onClick={() => {
                      setEditingMemory(false)
                      setMemoryDraft(memoryInfo?.project_md || '')
                    }}
                  >
                    Cancel
                  </button>
                  <button className="btn btn-danger" disabled={memoryBusy} onClick={() => void clearProjectMemory()}>
                    Clear
                  </button>
                </div>
              </div>
            ) : (
              <>
                {memoryInfo?.project_md ? (
                  <pre className="swarm-memory-md">{memoryInfo.project_md.slice(0, 1500)}</pre>
                ) : (
                  <div className="swarm-field-hint">
                    No PROJECT.md yet — agents will start writing it after the first run.
                  </div>
                )}
                <button type="button" className="btn btn-compact" onClick={() => setEditingMemory(true)}>
                  Edit memory
                </button>
              </>
            )}
            <div className="swarm-lessons">
              <label>
                Global lessons (applied to all projects)
                <textarea
                  value={lessonsDraft}
                  rows={3}
                  placeholder="Lessons that should guide every orchestrator plan…"
                  onChange={(e) => setLessonsDraft(e.target.value)}
                />
              </label>
              <button type="button" className="btn btn-compact" disabled={memoryBusy} onClick={() => void saveLessons()}>
                Save lessons
              </button>
            </div>
          </details>
        )}

        <div className="swarm-launch-goal">
          <label>
            Goal
            <textarea
              value={message}
              placeholder={unavailable
                ? 'Swarm unavailable — check SYRUDAS_SWARM_PATH'
                : 'Describe the goal for this project…  (Enter to start, Shift+Enter for newline)'}
              disabled={unavailable}
              rows={Math.min(8, Math.max(2, message.split('\n').length))}
              onChange={(e) => setMessage(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  if (!planPreview) void orchestrate()
                }
              }}
            />
            <span className="swarm-field-hint">
              Enter to start · Shift+Enter for newline · Esc to stop
            </span>
            {recentGoals.length > 0 && (
              <div className="swarm-recent-projects">
                <span>Recent goals:</span>
                {recentGoals.map((g) => (
                  <button
                    key={g}
                    type="button"
                    className="chip"
                    title={g}
                    onClick={() => setMessage(g)}
                  >
                    {g.length > 30 ? `${g.slice(0, 30)}…` : g}
                  </button>
                ))}
              </div>
            )}
            {message.trim() === '' && (
              <div className="swarm-recent-projects">
                <span>Examples:</span>
                {GOAL_TEMPLATES.map((t) => (
                  <button
                    key={t.label}
                    type="button"
                    className="chip"
                    title={t.text}
                    onClick={() => setMessage(t.text)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            )}
          </label>
        </div>

        <div className="swarm-launch-actions">
          {running || orchSessionId ? (
            <button className="btn btn-danger" onClick={stop}>
              Stop
            </button>
          ) : (
            <button
              className="btn btn-primary"
              disabled={!message.trim() || !project.trim() || unavailable || !!planPreview}
              onClick={() => void orchestrate()}
              title="Plan the goal and start the agent swarm in this project folder"
            >
              Start swarm
            </button>
          )}
          {!running && !orchSessionId && !planPreview && (
            <>
              <button
                className="btn"
                disabled={!message.trim() || !project.trim() || unavailable || planBusy}
                onClick={() => void previewPlan()}
                title="Ask the planner for tasks, preview and edit them before starting"
              >
                Preview plan
              </button>
              <button
                className="btn"
                disabled={!message.trim() || unavailable || planBusy}
                onClick={() => void send()}
                title="Send one task straight to the swarm without the orchestrator"
              >
                Direct run
              </button>
            </>
          )}
          {error && <span className="form-error">⚠ {error}</span>}
        </div>

        {status?.available && (
          (modelsFetched && models.length === 0)
          || missingProfileModels.length > 0
          || Boolean(loaderNote)
          || Boolean(loader && loader.state !== 'ok' && loader.state !== 'starting')
        ) && (
          <div className="swarm-note swarm-warn">
            {modelsFetched && models.length === 0
              ? 'No models reported by the swarm backend — start the model loader before running.'
              : missingProfileModels.length > 0
                ? `Models not currently served: ${missingProfileModels.join(', ')}.`
                : `Model loader: ${loader?.state ?? 'unknown'}.`}
            {missingProfileModels.length > 0 && (
              <button
                type="button"
                className="btn btn-compact"
                disabled={preloading}
                onClick={() => void preloadModels()}
                title="Start the loader backends for the selected profile"
              >
                {preloading ? 'Starting…' : 'Preload models'}
              </button>
            )}
            {loaderNote && <span> {loaderNote}</span>}
          </div>
        )}

        {(orchNote || activeRun) && (
          <div className="swarm-note">
            {orchNote}
            {activeRun && (
              <span>
                {orchNote ? ' · ' : ''}
                {currentLabel ? `${currentLabel} · ` : ''}
                {formatDuration(elapsed)}
              </span>
            )}
          </div>
        )}
        {orchDetails?.status === 'failed' && /restart/i.test(orchDetails.error || '') && (
          <div className="swarm-note swarm-warn">
            This session was interrupted by an app restart and resumes automatically.
          </div>
        )}

        {planPreview ? (
          <div className="swarm-plan-preview">
            <div className="swarm-plan-title">Plan: {planPreview.summary}</div>
            {planPreview.tasks.map((t, idx) => (
              <div key={t.id} className="swarm-plan-task">
                <div className="swarm-plan-task-head">
                  <input
                    className="swarm-plan-title-input"
                    value={t.title}
                    aria-label="Task title"
                    onChange={(e) => editPreviewTask(t.id, { title: e.target.value })}
                  />
                  <button type="button" className="chip" title="Move up" disabled={idx === 0} onClick={() => movePreviewTask(t.id, -1)}>↑</button>
                  <button type="button" className="chip" title="Move down" disabled={idx === planPreview.tasks.length - 1} onClick={() => movePreviewTask(t.id, 1)}>↓</button>
                  <button type="button" className="chip" title="Remove task" onClick={() => removePreviewTask(t.id)}>✕</button>
                </div>
                <div className="swarm-plan-meta">
                  <label>
                    Profile
                    <select
                      value={t.profile_id}
                      onChange={(e) => editPreviewTask(t.id, { profile_id: e.target.value })}
                    >
                      {profiles.map((p) => (
                        <option key={p.id} value={p.id}>{p.name}</option>
                      ))}
                      {!profiles.some((p) => p.id === t.profile_id) && (
                        <option value={t.profile_id}>{t.profile_id}</option>
                      )}
                    </select>
                  </label>
                  <label>
                    Workspace
                    <input
                      value={t.workspace}
                      onChange={(e) => editPreviewTask(t.id, { workspace: e.target.value })}
                    />
                  </label>
                </div>
                <div className="swarm-plan-agents">
                  <span>Agents:</span>
                  {ORCH_AGENTS.map((agent) => {
                    const mandatory = !ORCH_OPTIONAL_AGENTS.has(agent)
                    const on = agentIsOn(t.agents, agent)
                    return (
                      <button
                        key={agent}
                        type="button"
                        className={`chip agent-chip${on ? ' on' : ' off'}${mandatory ? ' mandatory' : ''}`}
                        disabled={mandatory}
                        title={mandatory
                          ? 'Always on (implementation / self-review / memory)'
                          : on
                            ? 'Click to skip this optional agent for this task'
                            : 'Click to include this optional agent'}
                        onClick={() => togglePreviewAgent(t.id, agent)}
                      >
                        {agent}
                      </button>
                    )
                  })}
                </div>
                <textarea
                  value={t.task ?? t.original_task ?? ''}
                  rows={2}
                  placeholder="What should this task do?"
                  onChange={(e) => editPreviewTask(t.id, { task: e.target.value })}
                />
                {planPreview.tasks.length > 1 && (
                  <div className="swarm-plan-deps">
                    <span>Depends on:</span>
                    {planPreview.tasks.filter((other) => other.id !== t.id).map((other) => (
                      <label key={other.id} className="swarm-plan-dep">
                        <input
                          type="checkbox"
                          checked={(t.depends_on || []).includes(other.id)}
                          onChange={() => togglePreviewDep(t.id, other.id)}
                        />
                        {other.title || other.id}
                      </label>
                    ))}
                  </div>
                )}
              </div>
            ))}
            <div className="swarm-launch-actions">
              <button type="button" className="btn" disabled={planBusy} onClick={addPreviewTask}>+ Add task</button>
              <button className="btn btn-primary" disabled={planBusy} onClick={() => void approvePlan()}>
                Approve &amp; run
              </button>
              <button className="btn" disabled={planBusy} onClick={() => { setPlanPreview(null); setOrchNote('') }}>
                Cancel
              </button>
            </div>
          </div>
        ) : orchTasks.length > 0 && (
          <div className="swarm-task-list">
            {orchTasks.map((t) => (
              <div
                key={t.id}
                className={t.run_id ? 'swarm-task-row clickable' : 'swarm-task-row'}
                title={t.workspace}
                onClick={() => { if (t.run_id) onRunStarted?.(t.run_id) }}
              >
                <span>
                  {t.status === 'success' ? '✓' : t.status === 'failed' ? '✗' : t.status === 'running' ? '●' : '○'}{' '}
                  {t.title}
                  {t.attempts > 1 ? ` (try ${t.attempts})` : ''}
                  {t.agents && t.agents.length > 0 && (
                    <span className="swarm-task-agents"> · agents: {t.agents.join(', ')}</span>
                  )}
                  {t.status === 'failed' && t.error ? ` — ${t.error}` : ''}
                  {t.run_id ? ' ↗' : ''}
                </span>
                {t.status === 'pending' && (
                  <button type="button" className="chip swarm-task-action" disabled={taskBusy === t.id} onClick={(e) => { e.stopPropagation(); void taskAction(t.id, 'skip') }} title="Skip this task">Skip</button>
                )}
                {(t.status === 'failed' || t.status === 'stopped' || t.status === 'skipped') && (
                  <button type="button" className="chip swarm-task-action" disabled={taskBusy === t.id} onClick={(e) => { e.stopPropagation(); void taskAction(t.id, 'retry') }} title="Retry this task">Retry</button>
                )}
                {(t.status === 'running' || t.status === 'pending') && (
                  <button type="button" className="chip swarm-task-action" disabled={taskBusy === t.id} onClick={(e) => { e.stopPropagation(); void taskAction(t.id, 'cancel') }} title="Cancel this task">Cancel</button>
                )}
              </div>
            ))}
          </div>
        )}

        {orchDetails && (
          <div className="swarm-session-details">
            <span>Workspace: <code>{orchDetails.workspace}</code></span>
            <span>Profile: {orchDetails.profile_id || 'auto'}</span>
            <span>Attempts: {orchDetails.attempts}</span>
            <span>Runs: {orchDetails.run_ids.length}</span>
            {orchDetails.run_ids.length > 0 && (
              <span className="swarm-child-runs">
                {orchDetails.run_ids.slice(-6).map((rid, i) => (
                  <button
                    key={rid}
                    type="button"
                    className="chip"
                    title={rid}
                    onClick={() => onRunStarted?.(rid)}
                  >
                    Run {i + 1}
                  </button>
                ))}
              </span>
            )}
          </div>
        )}

        {(runWorkspace || resolvedProject?.workspace) && (
          <div className="swarm-bug-report">
            {!bugOpen ? (
              <button
                type="button"
                className="btn btn-compact"
                onClick={() => setBugOpen(true)}
                title="Report a bug found in this project and reopen a fix task"
              >
                Report bug
              </button>
            ) : (
              <div className="swarm-memory-edit">
                <textarea
                  value={bugText}
                  rows={2}
                  placeholder="Describe the bug you found…"
                  onChange={(e) => setBugText(e.target.value)}
                />
                <div className="swarm-launch-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={bugBusy || !bugText.trim()}
                    onClick={() => void submitBugReport()}
                  >
                    {bugBusy ? 'Reporting…' : 'Report & reopen fix'}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setBugOpen(false)
                      setBugText('')
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {report && (
          <details className="swarm-report">
            <summary>
              Run report — {report.success === false ? 'failed' : report.success === true ? 'success' : 'summary'}
            </summary>
            {report.error && <div className="swarm-warn">{report.error}</div>}
            {report.review && (
              <div className="swarm-report-section">
                <strong>Review:</strong> {report.review.status ?? '—'}
                {report.review.issues && report.review.issues.length > 0 && (
                  <ul>
                    {report.review.issues.map((issue, i) => (
                      <li key={i}>
                        [{issue.severity ?? '?'}] {issue.file ?? ''}: {issue.description ?? ''}
                        {issue.suggestion ? ` — Fix: ${issue.suggestion}` : ''}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            {report.tests && (
              <div className="swarm-report-section">
                <strong>Tests:</strong> {report.tests.status ?? '—'}
                {report.tests.command && <code> {report.tests.command}</code>}
                {report.tests.output && (
                  <pre className="swarm-memory-md">{report.tests.output.slice(-2000)}</pre>
                )}
              </div>
            )}
            {report.evidence?.unresolved_risks && report.evidence.unresolved_risks.length > 0 && (
              <div className="swarm-report-section">
                <strong>Unresolved risks:</strong>
                <ul>
                  {report.evidence.unresolved_risks.map((r, i) => <li key={i}>{r}</li>)}
                </ul>
              </div>
            )}
            {report.files_written && report.files_written.length > 0 && (
              <div className="swarm-report-section">
                <strong>Files written:</strong>
                <div className="swarm-report-files">
                  {report.files_written.map((f, i) => f.path ? (
                    <button
                      key={i}
                      type="button"
                      className="chip"
                      title="Open file"
                      onClick={() => void openPath(`${runWorkspace.replace(/[\\/]+$/, '')}/${f.path}`)}
                    >
                      {f.path}{f.action ? ` (${f.action})` : ''}
                    </button>
                  ) : null)}
                </div>
              </div>
            )}
            {report.build?.artifact && (
              <div className="swarm-report-section">
                <strong>Build:</strong> {report.build.status ?? '—'}{' '}
                <button
                  type="button"
                  className="btn btn-compact"
                  onClick={() => void openPath(report.build?.artifact || '')}
                >
                  Open artifact
                </button>
              </div>
            )}
          </details>
        )}

        <details className="swarm-advanced">
          <summary>Advanced model settings</summary>
          <div className="swarm-advanced-body">
            <div className="swarm-workspace-row">
              <label>
                Workspace override (optional)
                <input
                  value={workspace}
                  placeholder="leave blank to use the project folder"
                  onChange={(e) => setWorkspace(e.target.value)}
                />
              </label>
            </div>

            <div className="swarm-advanced-row">
              {agents.length > 0 && (
                <label>
                  Model profile
                  <select value={profileId} onChange={(e) => selectProfile(e.target.value)}>
                    {profileId === 'custom' && <option value="custom" disabled>Custom</option>}
                    {profiles.map((profile) => (
                      <option key={profile.id} value={profile.id}>{profile.name}</option>
                    ))}
                  </select>
                </label>
              )}
              <label>
                Orchestrator planner
                <select
                  value={plannerModel}
                  disabled={unavailable || planBusy}
                  title="Model that splits your goal into tasks before the swarm starts"
                  onChange={(e) => {
                    setPlannerModel(e.target.value)
                    localStorage.setItem('syrudas.plannerModel', e.target.value)
                  }}
                >
                  {Array.from(new Set([plannerModel, ...models])).map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </label>
              <label className="swarm-check-label">
                <input
                  type="checkbox"
                  checked={soundEnabled}
                  onChange={(e) => {
                    setSoundEnabled(e.target.checked)
                    localStorage.setItem('syrudas.notifySound', e.target.checked ? '1' : '0')
                  }}
                />
                Sound on finish
              </label>
            </div>
            {agents.length > 0 && (
              <div className="swarm-profile-description">
                {selectedProfile?.description ?? 'Individual role overrides are active.'}
                {missingProfileModels.length > 0 && (
                  <span className="swarm-warn">
                    {' '}· Not currently served: {missingProfileModels.join(', ')}
                  </span>
                )}
              </div>
            )}

            {agents.length > 0 && (
              <details className="swarm-subadvanced">
                <summary>Per-agent models &amp; coder team</summary>
                <div className="swarm-models">
                  {agents.filter((a) => a !== 'coder').map((agent) => (
                    <label key={agent}>
                      {agent === 'planner' ? 'Swarm planner' : (AGENT_LABELS[agent] ?? agent)}
                      <select
                        value={agentModels[agent] ?? ''}
                        title={agent === 'planner'
                          ? "Model the swarm's PlannerAgent uses inside each run"
                          : undefined}
                        onChange={(e) => {
                          markCustom()
                          const next = { ...agentModels, [agent]: e.target.value }
                          if (!e.target.value) delete next[agent]
                          setAgentModels(next)
                          localStorage.setItem('syrudas.swarmAgentModels', JSON.stringify(next))
                        }}
                      >
                        <option value="">
                          default{defaults[agent] ? ` (${defaults[agent]})` : ''}
                        </option>
                        {models.map((m) => (
                          <option key={m} value={m}>
                            {m}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                  <div className="swarm-coder-team">
                    <span className="swarm-coder-team-label">
                      Coder team ({coderModels.length || 1}) — takes turns per task,
                      escalates on failure
                    </span>
                    <div className="swarm-coder-team-picks">
                      {models.map((m) => {
                        const active = coderModels.includes(m)
                        return (
                          <button
                            key={m}
                            type="button"
                            className={active ? 'chip chip-active' : 'chip'}
                            onClick={() => {
                              markCustom()
                              const next = active
                                ? coderModels.filter((v) => v !== m)
                                : [...coderModels, m]
                              setCoderModels(next)
                              localStorage.setItem(
                                'syrudas.swarmCoderModels',
                                JSON.stringify(next),
                              )
                            }}
                          >
                            {m}
                          </button>
                        )
                      })}
                    </div>
                  </div>
                </div>
              </details>
            )}
          </div>
        </details>
      </section>

      <div className="swarm-activity-head">
        <div className="swarm-section-head">Agent activity</div>
        {(running || stages.length > 0 || orchTasks.length > 0) && (
          <div className="swarm-progress-wrap">
            <div className="swarm-progress">
              <div
                className={`swarm-progress-bar${totalSteps ? '' : ' indeterminate'}`}
                style={{ width: `${progressPercent}%` }}
              />
            </div>
            <span className="swarm-progress-label">
              {totalSteps ? `${doneSteps}/${totalSteps} · ${progressPercent}%` : 'starting…'}
            </span>
          </div>
        )}
      </div>
      {stages.length > 0 && (
        <div className="swarm-timeline">
          {stages.map((s) => (
            <span key={s.name} className={`swarm-stage-chip ${s.status}`} title={s.name}>
              {s.status === 'running' ? '●' : s.status === 'done' ? '✓' : '✗'}{' '}
              {STAGE_LABELS[s.name] ?? s.name}
            </span>
          ))}
        </div>
      )}
      <div className="swarm-cards">
        {shownAgents.map((a) => {
          const info = agentInfos[a] ?? { state: 'idle' as AgentState, detail: '' }
          const label =
            info.state === 'running'
              ? '● Running'
              : info.state === 'done'
                ? '✓ Done'
                : info.state === 'failed'
                  ? '✗ Failed'
                  : 'Idle'
          return (
            <div key={a} className={`swarm-card ${info.state}`}>
              <div className="swarm-card-head">
                <span className="swarm-card-title">{AGENT_LABELS[a] ?? a}</span>
                <span className="swarm-card-icon">{AGENT_ICONS[a] ?? '🤖'}</span>
              </div>
              <div className="swarm-card-status">{label}</div>
              <div className="swarm-card-detail" title={info.detail}>
                {info.detail}
              </div>
            </div>
          )
        })}
      </div>

      <div className="swarm-stats">
        {statItems.map(([value, label]) => (
          <div key={label} className="swarm-stat">
            <div className="swarm-stat-num">{value}</div>
            <div className="swarm-stat-label">{label}</div>
          </div>
        ))}
      </div>

      <div className="swarm-log-head">
        <div className="swarm-section-head">Event log</div>
        <div className="swarm-log-tools">
          <input
            className="swarm-log-search"
            type="search"
            placeholder="Search log…"
            aria-label="Search event log"
            value={logQuery}
            onChange={(e) => setLogQuery(e.target.value)}
          />
          <div className="swarm-log-filters">
            {(['all', 'stages', 'files', 'errors', 'other'] as const).map((f) => (
              <button
                key={f}
                type="button"
                className={`chip ${logFilter === f ? 'chip-active' : ''}`}
                onClick={() => setLogFilter(f)}
              >
                {f === 'all' ? 'All' : f === 'stages' ? 'Stages' : f === 'files' ? 'Files' : f === 'errors' ? 'Errors' : 'Other'}
              </button>
            ))}
          </div>
          <button type="button" className="chip" onClick={copyLog} title="Copy visible log lines">
            {copiedLog ? 'Copied' : 'Copy'}
          </button>
          <button type="button" className="chip" onClick={downloadLog} title="Download full event log">
            Download
          </button>
          {!autoScroll && (
            <button
              type="button"
              className="chip chip-active"
              onClick={() => {
                setAutoScroll(true)
                listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: 'smooth' })
              }}
            >
              Jump to latest
            </button>
          )}
        </div>
      </div>
      <div
        className="swarm-list"
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget
          setAutoScroll(el.scrollHeight - el.scrollTop - el.clientHeight < 24)
        }}
      >
        {rows.length === 0 && !running && (
          <div className="muted swarm-empty">No run selected — start a project above, or pick a past run in the sidebar.</div>
        )}
        {rows.length > 0 && filteredRows.length === 0 && (
          <div className="muted swarm-empty">No events match this filter.</div>
        )}
        {filteredRows.map((r) => (
          <div key={r.id} className={`${rowClass(r.kind)}${r.error ? ' swarm-error' : ''}`}>
            {r.kind === 'file_written' ? (
              <span className="swarm-chip">{r.text}</span>
            ) : (
              r.text
            )}
          </div>
        ))}
        {running && <div className="swarm-row swarm-dim">streaming…</div>}
      </div>
      {toast && (
        <div className={`swarm-toast ${toast.kind}`} role="status">
          {toast.text}
        </div>
      )}
    </div>
  )
}
