import { useEffect, useRef, useState } from 'react'
import { swarmChat, swarmModels, swarmRun, swarmRuns, swarmStatus, swarmStopRun, swarmPickFolder, orchestratorStart, orchestratorLaunch, orchestratorPlan, orchestratorRun, orchestratorRuns, orchestratorResolve, orchestratorStop, type SwarmProfile, type OrchestratorTask, type OrchestratorPlan } from '../api'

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
}

function pick(ev: SwarmEvent, ...keys: string[]): unknown {
  for (const k of keys) {
    if (ev[k] !== undefined) return ev[k]
  }
  return undefined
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
    return { kind: 'stage_end', text: `✓ ${name ?? 'stage'} done${suffix}` }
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
    }
  }
  return { kind: 'other', text: JSON.stringify(ev) }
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
}

const AGENT_ORDER = ['planner', 'coder', 'reviewer', 'tester', 'asset', 'polisher', 'explorer', 'compiler', 'docs', 'release', 'debugger', 'archivist']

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
  const [message, setMessage] = useState('')
  const [project, setProject] = useState(() => localStorage.getItem('syrudas.project') ?? '')
  const [recentProjects, setRecentProjects] = useState<string[]>([])
  const [resolvedProject, setResolvedProject] = useState<{
    workspace: string
    exists: boolean
    is_new: boolean
  } | null>(null)
  const [stages, setStages] = useState<{ name: string; status: 'running' | 'done' | 'failed' }[]>([])
  const [logFilter, setLogFilter] = useState<'all' | 'stages' | 'files' | 'other'>('all')
  const [workspace, setWorkspace] = useState('')
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [orchNote, setOrchNote] = useState('')
  const [orchSessionId, setOrchSessionId] = useState<string | null>(null)
  const [orchTasks, setOrchTasks] = useState<OrchestratorTask[]>([])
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
        const maxRuns = Number(active.plan?.max_runs ?? 2)
        setOrchSessionId(active.id)
        setOrchTasks(active.plan?.tasks ?? [])
        setOrchNote(`Orchestrator active — attempt ${active.attempts}/${maxRuns}; failed runs are retried automatically.`)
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

  // Load a persisted orchestrator session selected in the sidebar.
  useEffect(() => {
    if (!orchestratorId) return
    let cancelled = false
    orchestratorRun(orchestratorId)
      .then((s) => {
        if (cancelled) return
        const maxRuns = Number(s.plan?.max_runs ?? 2)
        const tasks = s.plan?.tasks ?? []
        const done = tasks.filter((t) => t.status === 'success').length
        setOrchTasks(tasks)
        setOrchNote(
          `Orchestrator ${s.status} — attempt ${s.attempts}/${maxRuns}` +
            (tasks.length ? ` · ${done}/${tasks.length} tasks done` : '') +
            (s.error ? `: ${s.error}` : ''),
        )
        if (s.current_run_id) onRunStarted?.(s.current_run_id)
        setOrchSessionId(s.status === 'running' ? s.id : null)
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

  // keep the newest event in view as the stream grows
  useEffect(() => {
    const el = listRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [rows])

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
    }
  }

  function resetBoard() {
    setRows([])
    setStages([])
    setLogFilter('all')
    setAgentInfos(idleAgents())
    setStats(EMPTY_STATS)
    setError('')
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
  }

  async function send(override?: string) {
    const msg = (override ?? message).trim()
    if (!msg || running) return
    setError('')
    setRunning(true)
    runningRef.current = true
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
    try {
      const session = await orchestratorLaunch(
        msg,
        proj,
        workspace.trim() || undefined,
        profileId,
        2,
        agentModels,
        coderModels,
        plannerModel,
      )
      const maxRuns = Number(session.plan?.max_runs ?? 2)
      setOrchNote(`Orchestrator active — attempt ${session.attempts}/${maxRuns}; failed runs are retried automatically.`)
      setOrchTasks(session.plan?.tasks ?? [])
      setOrchSessionId(session.id)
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
        2,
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

  async function approvePlan() {
    const plan = planPreview
    const msg = message.trim()
    const proj = project.trim()
    if (!plan || !msg || running || planBusy) return
    setError('')
    setPlanBusy(true)
    try {
      const session = await orchestratorStart(
        msg,
        workspace.trim() || undefined,
        profileId,
        2,
        agentModels,
        coderModels,
        true,
        plannerModel,
        { summary: plan.summary, tasks: plan.tasks },
        6,
        3600,
        proj || undefined,
      )
      setPlanPreview(null)
      const maxRuns = Number(session.plan?.max_runs ?? 2)
      setOrchNote(`Orchestrator active — attempt ${session.attempts}/${maxRuns}; failed runs are retried automatically.`)
      setOrchTasks(session.plan?.tasks ?? [])
      setOrchSessionId(session.id)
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
        const maxRuns = Number(s.plan?.max_runs ?? 2)
        const tasks = s.plan?.tasks ?? []
        const done = tasks.filter((t) => t.status === 'success').length
        setOrchNote(
          `Orchestrator ${s.status} — attempt ${s.attempts}/${maxRuns}` +
            (tasks.length ? ` · ${done}/${tasks.length} tasks done` : '') +
            (s.error ? `: ${s.error}` : ''),
        )
        setOrchTasks(tasks)
        if (s.current_run_id) onRunStarted?.(s.current_run_id)
        onRunsChanged?.()
        if (s.status === 'running') {
          window.setTimeout(() => void poll(), 3000)
        } else {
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
  const statItems: [string, string][] = [
    [String(stats.files), 'Files written'],
    [stats.duration, 'Duration'],
    [stats.review, 'Review'],
    [stats.tests, 'Tests'],
    [stats.result, 'Result'],
  ]

  const filteredRows = logFilter === 'all'
    ? rows
    : rows.filter((r) =>
        logFilter === 'stages'
          ? (r.kind === 'stage_start' || r.kind === 'stage_end' || r.kind === 'run_end')
          : logFilter === 'files'
            ? r.kind === 'file_written'
            : r.kind === 'other')
  const taskTotal = orchTasks.length
  const taskDone = orchTasks.filter((t) => t.status === 'success').length
  const totalSteps = taskTotal || stages.length
  const doneSteps = taskTotal ? taskDone : stages.filter((s) => s.status !== 'running').length
  const progressPercent = totalSteps
    ? Math.round((doneSteps / totalSteps) * 100)
    : (running ? 8 : 0)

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
              <span className="swarm-field-hint swarm-resolved">
                Will use: <code>{resolvedProject.workspace}</code>
                {resolvedProject.is_new ? ' (new folder)' : ''}
              </span>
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

        {orchNote && <div className="swarm-note">{orchNote}</div>}

        {planPreview ? (
          <div className="swarm-plan-preview">
            <div className="swarm-plan-title">Plan: {planPreview.summary}</div>
            {planPreview.tasks.map((t) => (
              <div key={t.id} className="swarm-plan-task">
                <div>
                  <strong>{t.title}</strong>{' '}
                  <span style={{ opacity: 0.7 }}>{t.profile_id}{t.depends_on?.length ? ` · after ${t.depends_on.join(',')}` : ''}</span>
                </div>
                <input
                  value={t.workspace}
                  onChange={(e) => editPreviewTask(t.id, { workspace: e.target.value })}
                />
                <textarea
                  value={t.task ?? t.original_task ?? ''}
                  rows={2}
                  onChange={(e) => editPreviewTask(t.id, { task: e.target.value })}
                />
              </div>
            ))}
            <div className="swarm-launch-actions">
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
                {t.status === 'success' ? '✓' : t.status === 'failed' ? '✗' : t.status === 'running' ? '●' : '○'}{' '}
                {t.title}
                {t.attempts > 1 ? ` (try ${t.attempts})` : ''}
                {t.status === 'failed' && t.error ? ` — ${t.error}` : ''}
                {t.run_id ? ' ↗' : ''}
              </div>
            ))}
          </div>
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
            </div>
            {agents.length > 0 && (
              <div className="swarm-profile-description">
                {selectedProfile?.description ?? 'Individual role overrides are active.'}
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
        <div className="swarm-log-filters">
          {(['all', 'stages', 'files', 'other'] as const).map((f) => (
            <button
              key={f}
              type="button"
              className={`chip ${logFilter === f ? 'chip-active' : ''}`}
              onClick={() => setLogFilter(f)}
            >
              {f === 'all' ? 'All' : f === 'stages' ? 'Stages' : f === 'files' ? 'Files' : 'Other'}
            </button>
          ))}
        </div>
      </div>
      <div className="swarm-list" ref={listRef}>
        {rows.length === 0 && !running && (
          <div className="muted swarm-empty">No run selected — start a project above, or pick a past run in the sidebar.</div>
        )}
        {rows.length > 0 && filteredRows.length === 0 && (
          <div className="muted swarm-empty">No events match this filter.</div>
        )}
        {filteredRows.map((r) => (
          <div key={r.id} className={rowClass(r.kind)}>
            {r.kind === 'file_written' ? (
              <span className="swarm-chip">{r.text}</span>
            ) : (
              r.text
            )}
          </div>
        ))}
        {running && <div className="swarm-row swarm-dim">streaming…</div>}
      </div>
    </div>
  )
}
