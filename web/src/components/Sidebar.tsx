import { useEffect, useRef, useState } from 'react'
import { deleteConversation, orchestratorDelete, patchConversation, swarmCleanup, swarmDeleteRun } from '../api'
import type { OrchestratorSession, SwarmRunSummary } from '../api'
import type { Conversation } from '../types'
import { setAppearance, THEME_EVENT } from '../theme'

function ThemeToggle() {
  const isDark = () => document.documentElement.getAttribute('data-theme') !== 'light'
  const [dark, setDark] = useState(isDark)
  // re-sync if the theme is changed elsewhere (Settings, OS in system mode)
  useEffect(() => {
    const onChange = () => setDark(isDark())
    window.addEventListener(THEME_EVENT, onChange)
    return () => window.removeEventListener(THEME_EVENT, onChange)
  }, [])
  return (
    <button
      className="btn btn-ghost theme-toggle"
      title={dark ? 'Switch to light theme' : 'Switch to dark theme'}
      aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'}
      // read the live attribute (not lagged state) so rapid clicks stay correct
      onClick={() => setAppearance(isDark() ? 'light' : 'dark')}
    >
      {dark ? '☀' : '🌙'}
    </button>
  )
}

interface Props {
  conversations: Conversation[]
  activeId: string | null
  onSelect: (id: string) => void
  onNew: () => void
  onDeleted: (id: string) => void
  onRenamed: () => void
  onSettings: () => void
  onArena: () => void
  onEditor: () => void
  onCookbook: () => void
  onSwarm?: () => void
  onModels?: () => void
  settingsActive: boolean
  arenaActive: boolean
  editorActive: boolean
  cookbookActive: boolean
  swarmActive?: boolean
  modelsActive?: boolean
  /** persisted swarm runs, listed under the conversations */
  swarmRuns?: SwarmRunSummary[]
  activeSwarmRunId?: string | null
  onSelectSwarmRun?: (id: string) => void
  onSwarmRunDeleted?: (id: string) => void
  /** top-level orchestrator sessions */
  orchestratorRuns?: OrchestratorSession[]
  activeOrchestratorId?: string | null
  onSelectOrchestratorRun?: (id: string) => void
  onOrchestratorRunDeleted?: (id: string) => void
  onHistoryCleaned?: () => void
}

export default function Sidebar({
  conversations,
  activeId,
  onSelect,
  onNew,
  onDeleted,
  onRenamed,
  onSettings,
  onArena,
  onEditor,
  onCookbook,
  onSwarm,
  onModels,
  settingsActive,
  arenaActive,
  editorActive,
  cookbookActive,
  swarmActive,
  modelsActive,
  swarmRuns,
  activeSwarmRunId,
  onSelectSwarmRun,
  onSwarmRunDeleted,
  orchestratorRuns,
  activeOrchestratorId,
  onSelectOrchestratorRun,
  onOrchestratorRunDeleted,
  onHistoryCleaned,
}: Props) {
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'running' | 'success' | 'failed'>('all')
  const [projectFilter, setProjectFilter] = useState('')
  const [cleaning, setCleaning] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  // Escape cancels via a flag the shared blur-commit handler reads, so both
  // Enter/blur (save) and Esc (discard) funnel through one commit path.
  const cancelRef = useRef(false)

  const q = query.trim().toLowerCase()
  const shown = q
    ? conversations.filter((c) => c.title.toLowerCase().includes(q))
    : conversations
  const projects = Array.from(new Set([
    ...(orchestratorRuns ?? []).map((s) => s.workspace),
    ...(swarmRuns ?? []).map((r) => r.workspace),
  ].filter(Boolean)))
  const matchesStatus = (status: string) => {
    if (statusFilter === 'all') return true
    if (statusFilter === 'running') return status === 'running'
    if (statusFilter === 'success') return status === 'success'
    return ['failed', 'stopped', 'timeout', 'blocked'].includes(status)
  }
  const matchesProject = (workspace: string) =>
    !projectFilter || workspace === projectFilter
  const baseRuns = (swarmRuns ?? []).filter(
    (r) => matchesStatus(r.status) && matchesProject(r.workspace))
  const shownRuns = q
    ? baseRuns.filter((r) => r.title.toLowerCase().includes(q))
    : baseRuns
  const baseOrch = (orchestratorRuns ?? []).filter(
    (s) => matchesStatus(s.status) && matchesProject(s.workspace))
  const shownOrch = q
    ? baseOrch.filter((s) =>
        s.goal.toLowerCase().includes(q)
        || s.workspace.toLowerCase().includes(q)
        || (s.run_ids || []).some((id) =>
          baseRuns.some((r) => r.id === id && r.title.toLowerCase().includes(q))))
    : baseOrch

  function cleanupHistory() {
    if (cleaning) return
    if (!confirm('Delete finished swarm runs and orchestrator sessions older than 30 days?')) return
    setCleaning(true)
    swarmCleanup(30)
      .then(() => onHistoryCleaned?.())
      .catch((err) => alert(String(err)))
      .finally(() => setCleaning(false))
  }
  const shownRunIds = new Set(shownRuns.map((r) => r.id))
  const runsById = new Map((swarmRuns ?? []).map((r) => [r.id, r]))
  const childRunIds = new Set((orchestratorRuns ?? []).flatMap((s) => s.run_ids || []))
  const standaloneRuns = shownRuns.filter((r) => !childRunIds.has(r.id))

  function renderSwarmRun(r: SwarmRunSummary, child = false) {
    return (
      <div
        key={r.id}
        className={`conv-item ${child ? 'conv-child' : ''} ${r.id === activeSwarmRunId && swarmActive ? 'active' : ''}`}
        role="button"
        tabIndex={0}
        aria-current={r.id === activeSwarmRunId && swarmActive}
        onClick={() => onSelectSwarmRun?.(r.id)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            onSelectSwarmRun?.(r.id)
          }
        }}
      >
        <span className="conv-title" title={r.error_summary || r.title}>
          🐝 <span className={`swarm-run-glyph ${r.status}`}>
            {r.status === 'running' ? '●'
              : r.status === 'success' ? '✓'
              : r.status === 'failed' ? '✗'
              : r.status === 'timeout' ? '⏱' : '■'}
          </span>{' '}
          {r.title}
          {r.error_summary && r.status !== 'success' && r.status !== 'stopped' && (
            <span className="conv-error-sub">{r.error_summary}</span>
          )}
        </span>
        <button
          className="icon-btn conv-delete"
          title="Delete swarm run"
          aria-label={`Delete swarm run ${r.title}`}
          onClick={(e) => {
            e.stopPropagation()
            if (confirm(`Delete "${r.title}"?`)) {
              swarmDeleteRun(r.id)
                .then(() => onSwarmRunDeleted?.(r.id))
                .catch((err) => alert(String(err)))
            }
          }}
        >
          ✕
        </button>
      </div>
    )
  }

  function startRename(c: Conversation) {
    cancelRef.current = false
    setDraft(c.title)
    setEditingId(c.id)
  }

  function commitRename(c: Conversation) {
    const cancelled = cancelRef.current
    cancelRef.current = false
    setEditingId(null)
    if (cancelled) return
    const title = draft.trim()
    if (!title || title === c.title) return
    patchConversation(c.id, { title })
      .then(onRenamed)
      .catch((err) => alert(String(err)))
  }

  return (
    <aside className="sidebar">
      <div className="sidebar-head">
        <span className="logo">👁 Syrudas AI</span>
        <button className="btn btn-primary" onClick={onNew}>
          + New chat
        </button>
        {conversations.length > 0 && (
          <input
            className="conv-search"
            type="search"
            placeholder="Search conversations…"
            aria-label="Search conversations"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        )}
        {((swarmRuns?.length ?? 0) > 0 || (orchestratorRuns?.length ?? 0) > 0) && (
          <div className="sidebar-run-filters">
            <div className="sidebar-status-filter">
              {(['all', 'running', 'success', 'failed'] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  className={`chip ${statusFilter === f ? 'chip-active' : ''}`}
                  onClick={() => setStatusFilter(f)}
                >
                  {f === 'all' ? 'All' : f === 'running' ? 'Running' : f === 'success' ? 'Done' : 'Failed'}
                </button>
              ))}
            </div>
            <div className="sidebar-filter-row">
              <select
                value={projectFilter}
                aria-label="Filter runs by project"
                onChange={(e) => setProjectFilter(e.target.value)}
              >
                <option value="">All projects</option>
                {projects.map((p) => (
                  <option key={p} value={p}>
                    {p.split(/[\\/]/).filter(Boolean).slice(-1)[0] || p}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-compact"
                disabled={cleaning}
                onClick={cleanupHistory}
                title="Delete finished runs and sessions older than 30 days"
              >
                {cleaning ? '…' : 'Clean old'}
              </button>
            </div>
          </div>
        )}
      </div>
      <nav className="conv-list">
        {shown.map((c) => (
          <div
            key={c.id}
            className={`conv-item ${c.id === activeId && !settingsActive ? 'active' : ''}`}
            role="button"
            tabIndex={0}
            aria-current={c.id === activeId && !settingsActive}
            onClick={() => onSelect(c.id)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                onSelect(c.id)
              }
            }}
          >
            {editingId === c.id ? (
              <input
                className="conv-rename-input"
                value={draft}
                autoFocus
                aria-label={`Rename conversation ${c.title}`}
                onFocus={(e) => e.currentTarget.select()}
                onChange={(e) => setDraft(e.target.value)}
                onClick={(e) => e.stopPropagation()}
                onKeyDown={(e) => {
                  e.stopPropagation()
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    e.currentTarget.blur()
                  } else if (e.key === 'Escape') {
                    e.preventDefault()
                    cancelRef.current = true
                    e.currentTarget.blur()
                  }
                }}
                onBlur={() => commitRename(c)}
              />
            ) : (
              <>
                <span className="conv-title" title={c.title}>
                  {c.agent_mode ? '🛠 ' : ''}
                  {c.title}
                </span>
                <button
                  className="icon-btn conv-rename"
                  title="Rename conversation"
                  aria-label={`Rename conversation ${c.title}`}
                  onClick={(e) => {
                    e.stopPropagation()
                    startRename(c)
                  }}
                >
                  ✎
                </button>
                <button
                  className="icon-btn conv-delete"
                  title="Delete conversation"
                  aria-label={`Delete conversation ${c.title}`}
                  onClick={(e) => {
                    e.stopPropagation()
                    if (confirm(`Delete "${c.title}"?`)) {
                      deleteConversation(c.id)
                        .then(() => onDeleted(c.id))
                        .catch((err) => alert(String(err)))
                    }
                  }}
                >
                  ✕
                </button>
              </>
            )}
          </div>
        ))}
        {conversations.length === 0 && <div className="conv-empty">No conversations yet</div>}
        {conversations.length > 0 && shown.length === 0 && (
          <div className="conv-empty">No conversations match “{query.trim()}”</div>
        )}
        {shownOrch.length > 0 && (
          <>
            <div className="conv-section">Orchestrator sessions</div>
            {shownOrch.map((s) => {
              const children = (s.run_ids || [])
                .map((id) => runsById.get(id))
                .filter((r): r is SwarmRunSummary => Boolean(r) && shownRunIds.has(r!.id))
              return (
                <div key={s.id}>
                  <div
                    className={`conv-item ${s.id === activeOrchestratorId && swarmActive ? 'active' : ''}`}
                    role="button"
                    tabIndex={0}
                    aria-current={s.id === activeOrchestratorId && swarmActive}
                    onClick={() => onSelectOrchestratorRun?.(s.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelectOrchestratorRun?.(s.id)
                      }
                    }}
                  >
                    <span className="conv-title" title={s.error || `${s.goal} — ${s.workspace}`}>
                      🎯 <span className={`swarm-run-glyph ${s.status}`}>
                        {s.status === 'running' ? '●'
                          : s.status === 'success' ? '✓'
                          : s.status === 'failed' ? '✗'
                          : s.status === 'blocked' ? '⛔' : '■'}
                      </span>{' '}
                      {s.goal}
                      {s.error && s.status !== 'success' && s.status !== 'stopped' && (
                        <span className="conv-error-sub">{s.error}</span>
                      )}
                    </span>
                    <button
                      className="icon-btn conv-delete"
                      title="Delete orchestrator session"
                      aria-label={`Delete orchestrator session ${s.goal}`}
                      onClick={(e) => {
                        e.stopPropagation()
                        if (confirm(`Delete orchestrator session "${s.goal}"?`)) {
                          orchestratorDelete(s.id)
                            .then(() => onOrchestratorRunDeleted?.(s.id))
                            .catch((err) => alert(String(err)))
                        }
                      }}
                    >
                      ✕
                    </button>
                  </div>
                  {children.map((r) => renderSwarmRun(r, true))}
                </div>
              )
            })}
          </>
        )}
        {standaloneRuns.length > 0 && (
          <>
            <div className="conv-section">Swarm runs</div>
            {standaloneRuns.map((r) => renderSwarmRun(r))}
          </>
        )}
      </nav>
      <div className="sidebar-foot">
        <button className={`btn btn-ghost ${cookbookActive ? 'active' : ''}`} onClick={onCookbook}>
          📖 Cookbook
        </button>
        <button className={`btn btn-ghost ${editorActive ? 'active' : ''}`} onClick={onEditor}>
          ✍ Editor
        </button>
        <button className={`btn btn-ghost ${arenaActive ? 'active' : ''}`} onClick={onArena}>
          ⚔ Arena
        </button>
        <button className={`btn btn-ghost ${swarmActive ? 'active' : ''}`} onClick={onSwarm}>
          🐝 Swarm
        </button>
        <button className={`btn btn-ghost ${modelsActive ? 'active' : ''}`} onClick={onModels}>
          🖥 Models
        </button>
        <button className={`btn btn-ghost ${settingsActive ? 'active' : ''}`} onClick={onSettings}>
          ⚙ Settings
        </button>
        <ThemeToggle />
      </div>
    </aside>
  )
}
