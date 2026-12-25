import { useCallback, useEffect, useRef, useState } from 'react'
import { exportConversationUrl, listConversations, listProviders, orchestratorRuns, patchConversation, swarmRuns } from './api'
import type { GenParams, OrchestratorSession, SwarmRunSummary } from './api'
import ArenaView from './components/ArenaView'
import { PersonaPanel, TuningPopover } from './components/ChatControls'
import ChatView from './components/ChatView'
import CookbookView from './components/CookbookView'
import EditorView from './components/EditorView'
import LoaderView from './components/LoaderView'
import ModelPicker from './components/ModelPicker'
import SettingsView from './components/SettingsView'
import Sidebar from './components/Sidebar'
import SwarmView from './components/SwarmView'
import type { Draft } from './components/ChatView'
import type { Conversation, ProviderInstance } from './types'

function loadGenParams(): GenParams {
  try {
    return JSON.parse(localStorage.getItem('syrudas.genParams') ?? '{}') as GenParams
  } catch {
    return {}
  }
}

type View = 'chat' | 'settings' | 'arena' | 'editor' | 'cookbook' | 'swarm' | 'models'
const VIEWS: View[] = ['chat', 'settings', 'arena', 'editor', 'cookbook', 'swarm', 'models']

function App() {
  // restore where the user left off: the last view and open conversation
  const [view, setView] = useState<View>(() => {
    const v = localStorage.getItem('syrudas.view') as View | null
    return v && VIEWS.includes(v) ? v : 'chat'
  })
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [convsLoaded, setConvsLoaded] = useState(false)
  const [activeId, setActiveId] = useState<string | null>(
    () => localStorage.getItem('syrudas.activeId') || null,
  )
  // Remount ChatView only when the user switches chats — NOT when a new
  // conversation gets its id mid-stream, or the live stream display is lost.
  const [chatKey, setChatKey] = useState(() => localStorage.getItem('syrudas.activeId') || 'new')
  // unsent composer state per conversation, so remounting ChatView on a switch
  // does not discard a typed prompt or an uploaded attachment
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [providers, setProviders] = useState<ProviderInstance[]>([])
  const [providerId, setProviderId] = useState<string>(
    () => localStorage.getItem('syrudas.providerId') ?? '',
  )
  const [model, setModel] = useState<string>(() => localStorage.getItem('syrudas.model') ?? '')
  const [agentMode, setAgentMode] = useState(
    () => localStorage.getItem('syrudas.agentMode') === '1',
  )
  // auto mode only means anything alongside agent mode; stored separately so
  // turning agent mode off and on doesn't lose the choice
  const [autoMode, setAutoMode] = useState(
    () => localStorage.getItem('syrudas.autoMode') === '1',
  )
  const [genParams, setGenParams] = useState<GenParams>(loadGenParams)
  const [systemPrompt, setSystemPrompt] = useState('')
  const [personaOpen, setPersonaOpen] = useState(false)
  // a task handed from the main chat to the swarm; SwarmView consumes it once
  const [swarmHandoff, setSwarmHandoff] = useState<string | null>(null)
  // persisted swarm runs for the sidebar; the selected one loads in SwarmView
  const [swarmRunList, setSwarmRunList] = useState<SwarmRunSummary[]>([])
  const [activeSwarmRunId, setActiveSwarmRunId] = useState<string | null>(null)
  const [orchestratorList, setOrchestratorList] = useState<OrchestratorSession[]>([])
  const [activeOrchestratorId, setActiveOrchestratorId] = useState<string | null>(null)
  // The just-opened conversation's stored provider/model, applied to the picker
  // once providers have loaded (see the reconcile effect below). Decoupled from
  // the load callback so a cold-reload restore isn't lost to an empty providers
  // list, and set only on a genuine open — not editLast/regenerate resyncs — so
  // a manual mid-conversation model switch stands.
  const [restoreTarget, setRestoreTarget] = useState<{
    provider_id: string | null
    model: string | null
  } | null>(null)

  const refreshConversations = useCallback(() => {
    listConversations()
      .then((list) => {
        setConversations(list)
        setConvsLoaded(true)
      })
      .catch(console.error)
  }, [])

  const refreshProviders = useCallback(() => {
    listProviders()
      .then((list) => {
        setProviders(list)
        setProviderId((current) =>
          list.some((p) => p.id === current) ? current : (list[0]?.id ?? ''),
        )
      })
      .catch(console.error)
  }, [])

  useEffect(() => {
    refreshConversations()
    refreshProviders()
  }, [refreshConversations, refreshProviders])

  const refreshSwarmRuns = useCallback(() => {
    swarmRuns()
      .then(setSwarmRunList)
      .catch(() => {}) // swarm route may be unavailable; the panel shows why
  }, [])
  const refreshOrchestratorRuns = useCallback(() => {
    orchestratorRuns()
      .then(setOrchestratorList)
      .catch(() => {})
  }, [])
  const refreshSwarmData = useCallback(() => {
    refreshSwarmRuns()
    refreshOrchestratorRuns()
  }, [refreshSwarmRuns, refreshOrchestratorRuns])
  useEffect(() => {
    refreshSwarmData()
  }, [refreshSwarmData])
  // Keep sidebar statuses fresh while a run/orchestrator is active even when
  // the user is on another view.
  const hasActiveRuns = swarmRunList.some((r) => r.status === 'running')
    || orchestratorList.some((s) => s.status === 'running')
  useEffect(() => {
    if (!hasActiveRuns) return
    const timer = window.setInterval(refreshSwarmData, 4000)
    return () => window.clearInterval(timer)
  }, [hasActiveRuns, refreshSwarmData])

  useEffect(() => {
    localStorage.setItem('syrudas.view', view)
  }, [view])
  useEffect(() => {
    if (activeId) localStorage.setItem('syrudas.activeId', activeId)
    else localStorage.removeItem('syrudas.activeId')
  }, [activeId])
  // once conversations have loaded, drop a restored activeId whose conversation
  // was deleted in a previous session (otherwise ChatView 404s on load)
  const restoreChecked = useRef(false)
  useEffect(() => {
    if (!convsLoaded || restoreChecked.current) return
    restoreChecked.current = true
    if (activeId && !conversations.some((c) => c.id === activeId)) {
      setActiveId(null)
      setChatKey(`new-${Date.now()}`)
    }
  }, [convsLoaded, conversations, activeId])

  useEffect(() => {
    localStorage.setItem('syrudas.providerId', providerId)
  }, [providerId])
  useEffect(() => {
    localStorage.setItem('syrudas.model', model)
  }, [model])
  // apply a pending conversation model-restore once providers are available;
  // re-runs when providers arrive (cold reload) and consumes the target once.
  // Skips silently if the conversation's provider no longer exists.
  useEffect(() => {
    if (!restoreTarget || providers.length === 0) return
    const { provider_id, model: storedModel } = restoreTarget
    setRestoreTarget(null)
    if (provider_id && providers.some((p) => p.id === provider_id)) {
      setProviderId(provider_id)
      if (storedModel) setModel(storedModel)
    }
  }, [restoreTarget, providers])
  useEffect(() => {
    localStorage.setItem('syrudas.agentMode', agentMode ? '1' : '0')
  }, [agentMode])
  useEffect(() => {
    localStorage.setItem('syrudas.autoMode', autoMode ? '1' : '0')
  }, [autoMode])
  // The agent loop re-reads the conversation row before each gated tool call,
  // so PATCHing here makes flipping Auto mid-run take effect at the next
  // gated call instead of the next message. Only fire on a genuine toggle -
  // not on every conversation switch, which would also bump updated_at and
  // reorder the sidebar.
  const autoApplied = useRef<boolean | null>(null)
  useEffect(() => {
    const value = agentMode && autoMode
    if (autoApplied.current === value) return
    autoApplied.current = value
    if (activeId)
      patchConversation(activeId, { auto_approve: value ? 1 : 0 }).catch(console.error)
  }, [autoMode, agentMode, activeId])
  useEffect(() => {
    localStorage.setItem('syrudas.genParams', JSON.stringify(genParams))
  }, [genParams])

  const patchTimer = useRef<number | null>(null)
  function changeSystemPrompt(prompt: string) {
    setSystemPrompt(prompt)
    // debounce the PATCH: this fires per keystroke, and each write also bumps
    // the conversation's updated_at (sidebar order)
    if (!activeId) return // new chat: the prompt travels with the first message
    const id = activeId
    if (patchTimer.current) window.clearTimeout(patchTimer.current)
    patchTimer.current = window.setTimeout(() => {
      patchConversation(id, { system_prompt: prompt }).catch(console.error)
    }, 600)
  }

  return (
    <div className="app">
      <Sidebar
        conversations={conversations}
        activeId={activeId}
        onSelect={(id) => {
          setActiveId(id)
          setChatKey(id)
          setView('chat')
        }}
        onNew={() => {
          setActiveId(null)
          setChatKey(`new-${Date.now()}`)
          setSystemPrompt('')
          setView('chat')
        }}
        onDeleted={(id) => {
          if (id === activeId) setActiveId(null)
          refreshConversations()
        }}
        onRenamed={refreshConversations}
        onSettings={() => setView('settings')}
        onArena={() => setView('arena')}
        onEditor={() => setView('editor')}
        onCookbook={() => setView('cookbook')}
        onSwarm={() => {
          // the nav button opens a fresh panel; existing runs open below
          setActiveSwarmRunId(null)
          setActiveOrchestratorId(null)
          setView('swarm')
        }}
        onModels={() => setView('models')}
        settingsActive={view === 'settings'}
        arenaActive={view === 'arena'}
        editorActive={view === 'editor'}
        cookbookActive={view === 'cookbook'}
        swarmActive={view === 'swarm'}
        modelsActive={view === 'models'}
        swarmRuns={swarmRunList}
        activeSwarmRunId={activeSwarmRunId}
        onSelectSwarmRun={(id) => {
          setActiveSwarmRunId(id)
          setActiveOrchestratorId(null)
          setView('swarm')
        }}
        onSwarmRunDeleted={(id) => {
          if (id === activeSwarmRunId) setActiveSwarmRunId(null)
          refreshSwarmData()
        }}
        orchestratorRuns={orchestratorList}
        activeOrchestratorId={activeOrchestratorId}
        onSelectOrchestratorRun={(id) => {
          setActiveOrchestratorId(id)
          setActiveSwarmRunId(null)
          setView('swarm')
        }}
        onOrchestratorRunDeleted={(id) => {
          if (id === activeOrchestratorId) setActiveOrchestratorId(null)
          refreshSwarmData()
        }}
        onHistoryCleaned={refreshSwarmData}
      />
      <main className="main">
        {view === 'settings' ? (
          <SettingsView onProvidersChanged={refreshProviders} />
        ) : view === 'arena' ? (
          <ArenaView providers={providers} />
        ) : view === 'editor' ? (
          <EditorView providerId={providerId} model={model} />
        ) : view === 'cookbook' ? (
          <CookbookView />
        ) : view === 'models' ? (
          <LoaderView />
        ) : view === 'swarm' ? (
          <SwarmView
            handoff={swarmHandoff}
            onHandoffConsumed={() => setSwarmHandoff(null)}
            runId={activeSwarmRunId}
            orchestratorId={activeOrchestratorId}
            onRunStarted={(id) => {
              setActiveSwarmRunId(id)
              refreshSwarmRuns()
            }}
            onOrchestratorStarted={(id) => {
              setActiveOrchestratorId(id)
              refreshOrchestratorRuns()
            }}
            onRunsChanged={refreshSwarmData}
          />
        ) : (
          <>
            <header className="topbar">
              <ModelPicker
                providers={providers}
                providerId={providerId}
                model={model}
                onProviderChange={setProviderId}
                onModelChange={setModel}
              />
              <label className="agent-toggle" title="Let the model plan and call tools">
                <input
                  type="checkbox"
                  checked={agentMode}
                  onChange={(e) => setAgentMode(e.target.checked)}
                />
                <span>Agent mode</span>
              </label>
              <label
                className="agent-toggle"
                title={
                  agentMode
                    ? 'Auto mode: shell commands, web fetches and writes outside the workspace run without asking each time'
                    : 'Auto mode runs gated tools without approval prompts - turn Agent mode on first'
                }
              >
                <input
                  type="checkbox"
                  checked={autoMode}
                  disabled={!agentMode}
                  onChange={(e) => setAutoMode(e.target.checked)}
                />
                <span>Auto</span>
              </label>
              <div className="topbar-spacer" />
              <TuningPopover params={genParams} onChange={setGenParams} />
              <button
                className={`btn btn-compact ${systemPrompt ? 'active-control' : ''}`}
                title="System prompt / persona"
                aria-label="System prompt / persona"
                aria-pressed={personaOpen}
                onClick={() => setPersonaOpen(!personaOpen)}
              >
                🎭{systemPrompt ? '•' : ''}
              </button>
              {activeId && (
                <a
                  className="btn btn-compact"
                  title="Export conversation as Markdown"
                  aria-label="Export conversation as Markdown"
                  href={exportConversationUrl(activeId)}
                  download
                >
                  ⤓
                </a>
              )}
            </header>
            {personaOpen && (
              <PersonaPanel
                systemPrompt={systemPrompt}
                onChange={changeSystemPrompt}
                onClose={() => setPersonaOpen(false)}
              />
            )}
            <ChatView
              key={chatKey}
              // ChatView is remounted on every chat switch, which used to throw
              // away a half-written prompt and any files already uploaded. The
              // draft lives here instead, keyed by conversation, so switching
              // away and back returns it.
              draft={drafts[chatKey] ?? { input: '', pending: [] }}
              onDraftChange={(d) => setDrafts((prev) => ({ ...prev, [chatKey]: d }))}
              conversationId={activeId}
              providerId={providerId}
              model={model}
              agentMode={agentMode}
              autoMode={agentMode && autoMode}
              genParams={genParams}
              systemPrompt={systemPrompt}
              onConversationCreated={(id) => {
                setActiveId(id)
                refreshConversations()
              }}
              onConversationLoaded={(conv, initial) => {
                setSystemPrompt(conv.system_prompt ?? '')
                // On a genuine open, queue the conversation's model/provider for
                // restore so a reply can't silently come from a different model
                // than the rest of the thread. The reconcile effect applies it
                // once providers load. Skip on editLast/regenerate resyncs so a
                // manual model switch before editing isn't reverted.
                if (initial) {
                  setRestoreTarget({ provider_id: conv.provider_id, model: conv.model })
                }
              }}
              onStreamEnd={refreshConversations}
              onProvidersChanged={refreshProviders}
              onOpenSettings={() => setView('settings')}
              onSendToSwarm={(text) => {
                setSwarmHandoff(text)
                setView('swarm')
              }}
            />
          </>
        )}
      </main>
    </div>
  )
}

export default App
