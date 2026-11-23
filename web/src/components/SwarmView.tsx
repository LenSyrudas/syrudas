import { useEffect, useRef, useState } from 'react'
import { swarmChat, swarmModels, swarmStatus } from '../api'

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
}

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

export default function SwarmView({
  handoff,
  onHandoffConsumed,
}: {
  /** a task handed off from the main chat - fired once availability is known */
  handoff?: string | null
  onHandoffConsumed?: () => void
}) {
  const [status, setStatus] = useState<{ available: boolean; path: string } | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [message, setMessage] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [models, setModels] = useState<string[]>([])
  const [agents, setAgents] = useState<string[]>([])
  const [defaults, setDefaults] = useState<Record<string, string>>({})
  const [agentModels, setAgentModels] = useState<Record<string, string>>(loadAgentModels)
  const listRef = useRef<HTMLDivElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    swarmStatus().then(setStatus).catch(() => setStatus({ available: false, path: '' }))
    swarmModels()
      .then((m) => {
        setModels(m.models)
        setAgents(m.agents)
        setDefaults(m.defaults)
      })
      .catch(() => {})
  }, [])

  // keep the newest event in view as the stream grows
  useEffect(() => {
    const el = listRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [rows])

  useEffect(() => {
    return () => abortRef.current?.abort()
  }, [])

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

  async function send(override?: string) {
    const msg = (override ?? message).trim()
    if (!msg || running) return
    setError('')
    setRunning(true)
    const controller = new AbortController()
    abortRef.current = controller
    try {
      const resp = await swarmChat(msg, workspace.trim() || undefined, agentModels)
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
          // crypto.randomUUID gives a collision-free key even if the same
          // event is processed more than once (e.g. StrictMode remounts)
          setRows((r) => [...r, { id: crypto.randomUUID(), ...toRow(ev) }])
        }
      }
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError(String(e))
    } finally {
      setRunning(false)
      abortRef.current = null
    }
  }

  const unavailable = status !== null && !status.available

  return (
    <div className="swarm">
      <div className="swarm-head">
        <h1>Swarm</h1>
        <p className="hint">
          Talk to the external codex-agent swarm directly. It plans, writes files, and reports a
          final verdict — events stream in live below.
        </p>
      </div>

      {unavailable && (
        <div className="swarm-banner">
          ⚠ Swarm unavailable. Set <code>SYRUDAS_SWARM_PATH</code> to a directory containing{' '}
          <code>main.py</code>{status?.path ? ` (currently ${status.path})` : ''}.
        </div>
      )}

      <div className="swarm-list" ref={listRef}>
        {rows.length === 0 && !running && (
          <div className="muted swarm-empty">No runs yet — send a task below.</div>
        )}
        {rows.map((r) => (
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

      {error && <div className="form-error">⚠ {error}</div>}

      <div className="swarm-workspace-row">
        <label>
          Workspace
          <input
            value={workspace}
            placeholder="folder the swarm works in (optional)"
            onChange={(e) => setWorkspace(e.target.value)}
          />
        </label>
      </div>

      {agents.length > 0 && (
        <div className="swarm-models">
          {agents.map((agent) => (
            <label key={agent}>
              {AGENT_LABELS[agent] ?? agent}
              <select
                value={agentModels[agent] ?? ''}
                onChange={(e) => {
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
        </div>
      )}

      <div className="composer">
        <textarea
          value={message}
          placeholder={unavailable
            ? 'Swarm unavailable — check SYRUDAS_SWARM_PATH'
            : 'Describe the task for the swarm…  (Enter to send, Shift+Enter for newline)'}
          disabled={unavailable}
          rows={Math.min(8, Math.max(1, message.split('\n').length))}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              void send()
            }
          }}
        />
        {running ? (
          <button className="btn btn-danger" onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button
            className="btn btn-primary"
            disabled={!message.trim() || unavailable}
            onClick={() => void send()}
          >
            Send
          </button>
        )}
      </div>
    </div>
  )
}
