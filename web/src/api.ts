import type {
  Conversation,
  McpServer,
  MediaRef,
  ModelInfo,
  ProviderInstance,
  ProviderType,
  StreamEvent,
} from './types'

async function json<T>(resp: Response): Promise<T> {
  if (!resp.ok) {
    const body = await resp.text()
    throw new Error(errorMessage(resp.status, body))
  }
  return resp.json() as Promise<T>
}

function errorMessage(status: number, body: string): string {
  try {
    const detail = (JSON.parse(body) as { detail?: unknown }).detail
    if (typeof detail === 'string') return detail
  } catch {
    /* not JSON */
  }
  return `${status}: ${body.slice(0, 300)}`
}

const jsonHeaders = { 'Content-Type': 'application/json' }

// --- attachments ---

export interface Attachment {
  name: string
  content: string
  chars: number
  truncated: boolean
  /** set for image/video uploads instead of extracted text */
  media?: MediaRef & { url: string }
}

export function uploadAttachment(file: File): Promise<Attachment> {
  const form = new FormData()
  form.append('file', file)
  return fetch('/api/attachments', { method: 'POST', body: form }).then((r) =>
    json<Attachment>(r),
  )
}

/** Images and videos are stored server-side; the message carries their ids. */
export function uploadMedia(file: File): Promise<MediaRef & { url: string }> {
  const form = new FormData()
  form.append('file', file)
  return fetch('/api/attachments/media', { method: 'POST', body: form }).then((r) =>
    json<MediaRef & { url: string }>(r),
  )
}

// --- settings ---

export interface AgentFolders {
  workspace: string
  folders: string[]
  missing: string[]
}

export const getAgentFolders = () =>
  fetch('/api/settings/agent-folders').then((r) => json<AgentFolders>(r))

export const setAgentFolders = (folders: string[]) =>
  fetch('/api/settings/agent-folders', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ folders }),
  }).then((r) => json<AgentFolders>(r))

export interface AutoTools {
  tools: string[]
  gated: string[]
}

export const getAutoTools = () => fetch('/api/settings/auto-tools').then((r) => json<AutoTools>(r))

export const setAutoTools = (tools: string[]) =>
  fetch('/api/settings/auto-tools', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ tools }),
  }).then((r) => json<AutoTools>(r))

// --- run control (agent pause/resume) ---

export const pauseRun = (conversationId: string) =>
  fetch(`/api/runs/${conversationId}/pause`, { method: 'POST' }).then((r) =>
    json<{ ok: boolean }>(r),
  )

export const resumeRun = (conversationId: string) =>
  fetch(`/api/runs/${conversationId}/resume`, { method: 'POST' }).then((r) =>
    json<{ ok: boolean }>(r),
  )

// --- conversations ---

export const listConversations = () =>
  fetch('/api/conversations').then((r) => json<Conversation[]>(r))

export const getConversation = (id: string) =>
  fetch(`/api/conversations/${id}`).then((r) => json<Conversation>(r))

export const deleteConversation = (id: string) =>
  fetch(`/api/conversations/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const patchConversation = (id: string, patch: Partial<Conversation>) =>
  fetch(`/api/conversations/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders,
    body: JSON.stringify(patch),
  }).then((r) => json<Conversation>(r))

export const rewindConversation = (id: string, includeLastUser: boolean) =>
  fetch(`/api/conversations/${id}/rewind`, {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ include_last_user: includeLastUser }),
  }).then((r) =>
    json<{
      ok: boolean
      removed_user_content: string | null
      removed_user_attachments: MediaRef[] | null
    }>(r),
  )

export const exportConversationUrl = (id: string) => `/api/conversations/${id}/export`

// --- agent memory ---

export interface MemoryEntry {
  id: string
  content: string
  kind: 'fact' | 'preference' | 'decision' | 'lesson'
  scope: string
  source_type: string
  source_id: string | null
  confidence: number
  importance: number
  status: 'active' | 'superseded'
  supersedes_id: string | null
  superseded_by_id: string | null
  last_used_at: string | null
  use_count: number
  created_at: string
  updated_at: string
}

export const listMemories = () => fetch('/api/memories').then((r) => json<MemoryEntry[]>(r))

export const addMemory = (content: string) =>
  fetch('/api/memories', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ content }),
  }).then((r) => json<MemoryEntry>(r))

export const updateMemory = (id: string, content: string) =>
  fetch(`/api/memories/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders,
    body: JSON.stringify({ content }),
  }).then((r) => json<MemoryEntry>(r))

export const deleteMemory = (id: string) =>
  fetch(`/api/memories/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const clearMemories = () =>
  fetch('/api/memories', { method: 'DELETE' }).then((r) => json<{ deleted: number }>(r))

export interface ConsolidationLesson {
  memory_id: string | null
  content: string
  scope: string
  signature: string
  conversations: number
  source_id?: string
  confidence?: number
}

export interface ConsolidationResult {
  episodes: number
  groups: number
  eligible: number
  created: number
  existing: number
  skipped: number
  created_success: number
  created_failure: number
  existing_success: number
  existing_failure: number
  dry_run: boolean
  lessons: ConsolidationLesson[]
}

export const consolidateMemories = (scope?: string) =>
  fetch('/api/memories/consolidate', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(scope ? { scope } : {}),
  }).then((r) => json<ConsolidationResult>(r))

export interface MemoryExport {
  format: string
  version: number
  exported_at: string
  memories: MemoryEntry[]
}

export interface MemoryImportResult {
  imported: number
  skipped: number
  invalid: Array<{ index: number; error: string }>
}

export const exportMemories = () =>
  fetch('/api/memories/export').then((r) => json<MemoryExport>(r))

export const importMemories = (memories: unknown[]) =>
  fetch('/api/memories/import', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ memories }),
  }).then((r) => json<MemoryImportResult>(r))

// --- episodic memory ---

export interface EpisodeAction {
  name: string
  ok: boolean
  error?: string
}

export interface EpisodeEntry {
  id: string
  run_id: string
  conversation_id: string
  goal: string
  summary: string
  outcome: 'success' | 'partial'
  worked: string
  failed: string
  lesson: string
  actions: EpisodeAction[]
  scope: string
  model: string
  steps: number
  tool_count: number
  duration_ms: number
  last_used_at: string | null
  use_count: number
  created_at: string
}

export const listEpisodes = () => fetch('/api/episodes').then((r) => json<EpisodeEntry[]>(r))

export const deleteEpisode = (id: string) =>
  fetch(`/api/episodes/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const clearEpisodes = () =>
  fetch('/api/episodes', { method: 'DELETE' }).then((r) => json<{ deleted: number }>(r))

// --- procedural memory (reviewed skills) ---

export interface SkillStep {
  step: number
  tool: string
  instruction: string
}

export interface SkillVersion {
  id: string
  skill_id: string
  version: number
  trigger_text: string
  procedure: SkillStep[]
  verification: string[]
  source_episode_ids: string[]
  signature: string
  created_at: string
}

export interface SkillEntry {
  id: string
  slug: string
  name: string
  scope: string
  status: 'candidate' | 'active' | 'disabled' | 'retired'
  current_version: number
  use_count: number
  success_count: number
  failure_count: number
  consecutive_failures: number
  last_outcome: 'success' | 'failure' | null
  last_outcome_at: string | null
  last_used_at: string | null
  last_tested_at: string | null
  last_test_status: 'passed' | 'failed' | null
  last_test_report: string | null
  trigger_text: string
  procedure: SkillStep[]
  verification: string[]
  source_episode_ids: string[]
  signature: string
  created_at: string
  updated_at: string
}

export interface SkillTestReport {
  passed: boolean
  errors: string[]
  checked_tools: string[]
  message: string
}

export interface SkillOutcome {
  id: string
  skill_id: string
  version: number
  outcome: 'success' | 'failure'
  note: string
  conversation_id: string | null
  run_id: string | null
  created_at: string
}

export interface SkillConsolidationReport {
  skills: number
  active: number
  candidates: number
  retired: number
  outcomes: number
}

export const listSkills = () => fetch('/api/skills').then((r) => json<SkillEntry[]>(r))
export const listSkillVersions = (id: string) =>
  fetch(`/api/skills/${id}/versions`).then((r) => json<SkillVersion[]>(r))
export const listSkillOutcomes = (id: string) =>
  fetch(`/api/skills/${id}/outcomes`).then((r) => json<SkillOutcome[]>(r))
export const consolidateSkills = () =>
  fetch('/api/skills/consolidate', { method: 'POST' }).then((r) =>
    json<SkillConsolidationReport>(r),
  )
export const testSkill = (id: string) =>
  fetch(`/api/skills/${id}/test`, { method: 'POST' }).then((r) => json<SkillTestReport>(r))
export const activateSkill = (id: string) =>
  fetch(`/api/skills/${id}/activate`, { method: 'POST' }).then((r) => json<SkillEntry>(r))
export const disableSkill = (id: string) =>
  fetch(`/api/skills/${id}/disable`, { method: 'POST' }).then((r) => json<SkillEntry>(r))
export const rollbackSkill = (id: string, version: number) =>
  fetch(`/api/skills/${id}/rollback/${version}`, { method: 'POST' }).then((r) => json<SkillEntry>(r))
export const deleteSkill = (id: string) =>
  fetch(`/api/skills/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))
export const clearSkills = () =>
  fetch('/api/skills', { method: 'DELETE' }).then((r) => json<{ deleted: number }>(r))

// --- knowledge (local RAG) ---

export interface KnowledgeSource {
  id: string
  path: string
  kind: string
  chars: number
  chunk_count: number
  indexed_at: string
}

export interface KnowledgeInfo {
  embedding: { provider_id: string; model: string } | null
  sources: KnowledgeSource[]
  chunks: number
}

export interface KnowledgeIndexResult {
  indexed: { path: string; chunks: number }[]
  skipped: string[]
}

export interface KnowledgeHit {
  path: string
  seq: number
  score: number
  content: string
}

export const getKnowledge = () => fetch('/api/knowledge').then((r) => json<KnowledgeInfo>(r))

export const setKnowledgeEmbedding = (providerId: string, model: string) =>
  fetch('/api/knowledge/embedding', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ provider_id: providerId, model }),
  }).then((r) => json<{ ok: boolean; dim: number; cleared_sources: number }>(r))

export const indexKnowledgePath = (path: string) =>
  fetch('/api/knowledge/index', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ path }),
  }).then((r) => json<KnowledgeIndexResult>(r))

export const searchKnowledge = (query: string) =>
  fetch('/api/knowledge/search', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ query }),
  }).then((r) => json<{ results: KnowledgeHit[] }>(r))

export const deleteKnowledgeSource = (id: string) =>
  fetch(`/api/knowledge/sources/${id}`, { method: 'DELETE' }).then((r) =>
    json<{ ok: boolean }>(r),
  )

export const clearKnowledge = () =>
  fetch('/api/knowledge', { method: 'DELETE' }).then((r) => json<{ deleted: number }>(r))

// --- prompt presets ---

export interface PromptPreset {
  name: string
  prompt: string
}

export const getPromptPresets = () =>
  fetch('/api/settings/prompt-presets').then((r) => json<{ presets: PromptPreset[] }>(r))

export const setPromptPresets = (presets: PromptPreset[]) =>
  fetch('/api/settings/prompt-presets', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ presets }),
  }).then((r) => json<{ presets: PromptPreset[] }>(r))

// --- providers ---

export const listProviderTypes = () =>
  fetch('/api/provider-types').then((r) => json<ProviderType[]>(r))

export const listProviders = () =>
  fetch('/api/providers').then((r) => json<ProviderInstance[]>(r))

/** Re-run local backend detection (Ollama / LM Studio) and return the result. */
export const detectProviders = () =>
  fetch('/api/providers/detect', { method: 'POST' }).then((r) =>
    json<{
      added: ProviderInstance[]
      providers: ProviderInstance[]
      state: 'ready' | 'no_models' | 'no_backend'
      hint: string
    }>(r),
  )

export const createProvider = (typeId: string, name: string, config: Record<string, string>) =>
  fetch('/api/providers', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ type_id: typeId, name, config }),
  }).then((r) => json<ProviderInstance>(r))

export const updateProvider = (id: string, name: string, config: Record<string, string>) =>
  fetch(`/api/providers/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders,
    body: JSON.stringify({ name, config }),
  }).then((r) => json<ProviderInstance>(r))

export const deleteProvider = (id: string) =>
  fetch(`/api/providers/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const checkProvider = (id: string) =>
  fetch(`/api/providers/${id}/check`, { method: 'POST' }).then((r) =>
    json<{ ok: boolean; detail: string }>(r),
  )

export const listProviderModels = (id: string) =>
  fetch(`/api/providers/${id}/models`).then((r) => json<ModelInfo[]>(r))

// --- MCP servers ---

export const listMcpServers = () =>
  fetch('/api/mcp-servers').then((r) => json<McpServer[]>(r))

export const createMcpServer = (
  name: string,
  command: string,
  args: string[],
  env: Record<string, string>,
) =>
  fetch('/api/mcp-servers', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ name, command, args, env }),
  }).then((r) => json<McpServer>(r))

export const deleteMcpServer = (id: string) =>
  fetch(`/api/mcp-servers/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const setMcpServerEnabled = (id: string, enabled: boolean) =>
  fetch(`/api/mcp-servers/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders,
    body: JSON.stringify({ enabled }),
  }).then((r) => json<McpServer>(r))

// --- approvals (agent shell gate) ---

export const resolveApproval = (approvalId: string, approve: boolean) =>
  fetch(`/api/approvals/${approvalId}`, {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ approve }),
  }).then((r) => json<{ ok: boolean }>(r))

// --- swarm (external codex-agent) ---

export interface SwarmStatus {
  available: boolean
  path: string
}

export const swarmStatus = () =>
  fetch('/api/swarm/status').then((r) => json<SwarmStatus>(r))

export interface SwarmProfile {
  id: string
  name: string
  description: string
  agent_models: Record<string, string>
  coder_models: string[]
}

export interface SwarmModels {
  models: string[]
  agents: string[]
  defaults: Record<string, string>
  coder_models: string[]
  profiles: SwarmProfile[]
}

export const swarmModels = () =>
  fetch('/api/swarm/models').then((r) => json<SwarmModels>(r))

/**
 * Start a swarm run and return the raw fetch Response so the caller can
 * stream the NDJSON body via response.body.getReader().
 */
export const swarmChat = (
  message: string,
  workspace?: string,
  agentModels?: Record<string, string>,
  coderModels?: string[],
) =>
  fetch('/api/swarm/chat', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({
      message,
      workspace,
      agent_models:
        agentModels && Object.keys(agentModels).length ? agentModels : undefined,
      coder_models: coderModels && coderModels.length ? coderModels : undefined,
    }),
  })

export interface SwarmRunSummary {
  id: string
  title: string
  task: string
  workspace: string
  status: 'running' | 'success' | 'failed' | 'stopped' | 'timeout'
  duration_s: number | null
  /** one-line reason a failed run failed; empty on success */
  error_summary?: string
  created_at: string
  updated_at: string
}

export interface SwarmRun extends SwarmRunSummary {
  /** NDJSON event log - one JSON event per line */
  events: string
}

export const swarmRuns = () => fetch('/api/swarm/runs').then((r) => json<SwarmRunSummary[]>(r))

export const swarmRun = (id: string) =>
  fetch(`/api/swarm/runs/${id}`).then((r) => json<SwarmRun>(r))

export const swarmStopRun = (id: string) =>
  fetch(`/api/swarm/runs/${id}/stop`, { method: 'POST' }).then((r) => json<{ ok: boolean }>(r))

export const swarmDeleteRun = (id: string) =>
  fetch(`/api/swarm/runs/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export const swarmPickFolder = (initial?: string) =>
  fetch('/api/swarm/pick-folder', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ initial: initial || undefined }),
  }).then((r) => json<{ path: string | null }>(r))

export const swarmOpenFolder = (path: string) =>
  fetch('/api/swarm/open-folder', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ path }),
  }).then((r) => json<{ ok: boolean }>(r))

export const swarmOpenPath = (path: string) =>
  fetch('/api/swarm/open-path', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ path }),
  }).then((r) => json<{ ok: boolean }>(r))

export const swarmReport = (id: string) =>
  fetch(`/api/swarm/runs/${id}/report`).then((r) =>
    json<{ run_id: string; report: Record<string, unknown> }>(r))

export const swarmCleanup = (days = 30) =>
  fetch('/api/swarm/history/cleanup', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ days }),
  }).then((r) => json<{ swarm_runs: number; orchestrator_sessions: number; cutoff: string }>(r))

// --- top-level orchestrator ---

export interface OrchestratorTask {
  id: string
  title: string
  workspace: string
  profile_id: string
  task?: string
  original_task?: string
  depends_on?: string[]
  /** swarm agents the orchestrator commanded for this task; empty = full pipeline */
  agents?: string[]
  status: 'pending' | 'running' | 'success' | 'failed' | 'skipped' | 'stopped'
  run_id?: string | null
  attempts: number
  error?: string
}

export interface OrchestratorPlan {
  summary: string
  planned: boolean
  profile_id: string
  profile_name: string
  workspace: string
  planner_model: string
  tasks: OrchestratorTask[]
}

export interface OrchestratorSession {
  id: string
  goal: string
  workspace: string
  profile_id: string
  status: 'running' | 'success' | 'failed' | 'stopped' | 'blocked'
  error: string
  plan: {
    summary?: string
    tasks?: OrchestratorTask[]
    [key: string]: unknown
  }
  current_run_id: string | null
  run_ids: string[]
  attempts: number
  created_at: string
  updated_at: string
}

export const orchestratorStart = (
  goal: string,
  workspace?: string,
  profileId?: string,
  agentModels?: Record<string, string>,
  coderModels?: string[],
  decompose = true,
  plannerModel?: string,
  planOverride?: { summary?: string; tasks: OrchestratorTask[] },
  project?: string,
) =>
  fetch('/api/orchestrator/start', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({
      goal,
      project,
      workspace,
      profile_id: profileId && profileId !== 'custom' ? profileId : undefined,
      agent_models:
        agentModels && Object.keys(agentModels).length ? agentModels : undefined,
      coder_models: coderModels && coderModels.length ? coderModels : undefined,
      decompose,
      planner_model: plannerModel,
      plan: planOverride,
    }),
  }).then((r) => json<OrchestratorSession>(r))

export const orchestratorLaunch = (
  goal: string,
  project: string,
  workspace?: string,
  profileId?: string,
  agentModels?: Record<string, string>,
  coderModels?: string[],
  plannerModel?: string,
) =>
  fetch('/api/orchestrator/launch', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({
      goal,
      project,
      workspace,
      profile_id: profileId && profileId !== 'custom' ? profileId : undefined,
      agent_models:
        agentModels && Object.keys(agentModels).length ? agentModels : undefined,
      coder_models: coderModels && coderModels.length ? coderModels : undefined,
      planner_model: plannerModel,
    }),
  }).then((r) => json<OrchestratorSession>(r))

export const orchestratorPlan = (
  goal: string,
  workspace?: string,
  profileId?: string,
  agentModels?: Record<string, string>,
  coderModels?: string[],
  plannerModel?: string,
  project?: string,
) =>
  fetch('/api/orchestrator/plan', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({
      goal,
      project,
      workspace,
      profile_id: profileId && profileId !== 'custom' ? profileId : undefined,
      agent_models:
        agentModels && Object.keys(agentModels).length ? agentModels : undefined,
      coder_models: coderModels && coderModels.length ? coderModels : undefined,
      planner_model: plannerModel,
    }),
  }).then((r) => json<OrchestratorPlan>(r))

export const orchestratorRuns = () =>
  fetch('/api/orchestrator/runs').then((r) => json<OrchestratorSession[]>(r))

export const orchestratorRun = (id: string) =>
  fetch(`/api/orchestrator/runs/${id}`).then((r) => json<OrchestratorSession>(r))

export const orchestratorStop = (id: string) =>
  fetch(`/api/orchestrator/runs/${id}/stop`, { method: 'POST' })
    .then((r) => json<{ ok: boolean; session: OrchestratorSession }>(r))

export const orchestratorDelete = (id: string) =>
  fetch(`/api/orchestrator/runs/${id}`, { method: 'DELETE' })
    .then((r) => json<{ ok: boolean }>(r))

export interface OrchestratorMemory {
  workspace: string
  project_md: string
  global_lessons: string
  sessions: {
    id: string
    goal: string
    status: string
    attempts: number
    tasks_done: number
    tasks_total: number
    updated_at: string
  }[]
}

export const orchestratorMemory = (project?: string, workspace?: string) => {
  const params = new URLSearchParams()
  if (project) params.set('project', project)
  if (workspace) params.set('workspace', workspace)
  return fetch(`/api/orchestrator/memory?${params.toString()}`)
    .then((r) => json<OrchestratorMemory>(r))
}

export const orchestratorSaveMemory = (
  project: string | undefined,
  workspace: string | undefined,
  content: string,
) =>
  fetch('/api/orchestrator/memory', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ project, workspace, content }),
  }).then((r) => json<OrchestratorMemory>(r))

export const orchestratorSaveLessons = (content: string) =>
  fetch('/api/orchestrator/lessons', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify({ content }),
  }).then((r) => json<{ content: string }>(r))

export const orchestratorReportBug = (
  workspace: string | undefined,
  description: string,
  project?: string,
  profileId?: string,
) =>
  fetch('/api/orchestrator/report-bug', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({
      workspace,
      description,
      project,
      profile_id: profileId && profileId !== 'custom' ? profileId : undefined,
    }),
  }).then((r) => json<{
    ok: boolean
    workspace: string
    regression_test: string | null
    session: OrchestratorSession
    lesson: string
  }>(r))

export const orchestratorTaskAction = (
  sessionId: string,
  taskId: string,
  action: 'skip' | 'retry' | 'cancel',
) =>
  fetch(`/api/orchestrator/runs/${sessionId}/tasks/${encodeURIComponent(taskId)}`, {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ action }),
  }).then((r) => json<OrchestratorSession>(r))

export const orchestratorResolve = (project?: string, workspace?: string) => {
  const params = new URLSearchParams()
  if (project) params.set('project', project)
  if (workspace) params.set('workspace', workspace)
  return fetch(`/api/orchestrator/resolve?${params.toString()}`)
    .then((r) => json<{
      workspace: string
      exists: boolean
      is_new: boolean
      entries: number
      is_empty: boolean
    }>(r))
}

// --- chat streaming ---

export interface GenParams {
  temperature?: number
  max_tokens?: number
}

export interface ChatRequest {
  conversation_id?: string
  provider_id: string
  model: string
  /** omit to continue/regenerate from existing history */
  message?: string
  agent_mode: boolean
  /** auto mode: gated tools run without the per-call approval prompt */
  auto_approve?: boolean
  system_prompt?: string
  /** server-side rewind-then-respond with rollback on empty failure */
  regenerate?: boolean
  /** wait for the active run to finish instead of being refused with a 409 */
  queue?: boolean
  /** ids of uploaded image/video attachments for this message */
  attachments?: string[]
  params?: GenParams
}

export interface ResearchRequest {
  provider_id: string
  model: string
  question: string
  params?: GenParams
}

export async function streamResearch(
  req: ResearchRequest,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamNdjson('/api/research', req, onEvent, signal)
}

// --- blind arena ---

export interface CompleteRequest {
  provider_id: string
  model: string
  message: string
  params?: GenParams
}

export async function streamComplete(
  req: CompleteRequest,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamNdjson('/api/complete', req, onEvent, signal)
}

export type ArenaWinner = 'a' | 'b' | 'tie' | 'both_bad'

export interface ArenaStanding {
  model: string
  games: number
  wins: number
  losses: number
  ties: number
  win_rate: number
}

export const recordArenaVote = (modelA: string, modelB: string, winner: ArenaWinner) =>
  fetch('/api/arena/vote', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ model_a: modelA, model_b: modelB, winner }),
  }).then((r) => json<{ ok: boolean }>(r))

export const getArenaLeaderboard = () =>
  fetch('/api/arena/leaderboard').then((r) => json<ArenaStanding[]>(r))

export const resetArenaLeaderboard = () =>
  fetch('/api/arena/leaderboard', { method: 'DELETE' }).then((r) => json<{ deleted: number }>(r))

// --- writing editor ---

export interface DocumentSummary {
  id: string
  title: string
  chars: number
  created_at: string
  updated_at: string
}

export interface Document {
  id: string
  title: string
  content: string
  created_at: string
  updated_at: string
}

export const listDocuments = () =>
  fetch('/api/documents').then((r) => json<DocumentSummary[]>(r))

export const getDocument = (id: string) =>
  fetch(`/api/documents/${id}`).then((r) => json<Document>(r))

export const createDocument = (title = 'Untitled', content = '') =>
  fetch('/api/documents', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ title, content }),
  }).then((r) => json<Document>(r))

export const updateDocument = (id: string, patch: { title?: string; content?: string }) =>
  fetch(`/api/documents/${id}`, {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify(patch),
  }).then((r) => json<Document>(r))

export const deleteDocument = (id: string) =>
  fetch(`/api/documents/${id}`, { method: 'DELETE' }).then((r) => json<{ ok: boolean }>(r))

export interface EditRequest {
  provider_id: string
  model: string
  instruction: string
  selection?: string
  context?: string
  params?: GenParams
}

export async function streamEdit(
  req: EditRequest,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamNdjson('/api/documents/edit', req, onEvent, signal)
}

// --- model cookbook ---

export interface Gpu {
  name: string
  vendor: string
  vram_total_mb: number | null
  vram_free_mb: number | null
  vram_estimated: boolean
  vram_capped?: boolean
}

export interface Hardware {
  os: string
  cpu: { name: string; cores: number | null; threads: number | null }
  ram: { total_mb: number | null; available_mb: number | null }
  gpus: Gpu[]
  notes: string[]
}

export interface CatalogModel {
  name: string
  params: string
  size_gb: number
  min_vram_gb: number
  min_ram_gb: number
  tags: string[]
  blurb: string
  fit: 'good' | 'tight' | 'cpu' | 'too_big' | 'unknown'
  fit_reason: string
  installed: boolean
}

export interface Cookbook {
  hardware: Hardware
  ollama: { configured: boolean; base_url: string | null }
  installed: string[]
  catalog: CatalogModel[]
}

export const getCookbook = () => fetch('/api/cookbook').then((r) => json<Cookbook>(r))

export async function streamPullModel(
  name: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamNdjson('/api/cookbook/pull', { name }, onEvent, signal)
}

export const deleteModel = (name: string) =>
  fetch('/api/cookbook/delete', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ name }),
  }).then((r) => json<{ ok: boolean }>(r))

async function streamNdjson(
  url: string,
  body: unknown,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(url, {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(body),
    signal,
  })
  if (!resp.ok || !resp.body) {
    const text = await resp.text()
    throw new Error(errorMessage(resp.status, text))
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (!line.trim()) continue
      onEvent(JSON.parse(line) as StreamEvent)
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as StreamEvent)
}

export async function streamChat(
  req: ChatRequest,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamNdjson('/api/chat', req, onEvent, signal)
}

// --- model loader (local GPU model hosting) ---

export interface LoaderGpu {
  index: number
  name: string
  total_mib: number
  free_mib: number | null
}

export interface LoaderBackendStatus {
  id: string
  running: boolean
  /** llama.cpp loader fields; runtimes like Ollama omit them */
  port?: number
  gpu?: number
  pid?: number | null
  restarts?: number
  last_error?: string
  uptime_s?: number
  size_gb?: number
  /** true when stopped via the dashboard; the watchdog leaves it down */
  manual_stop?: boolean
  /** lazy backends stay cold until the first request, then auto-evict */
  lazy?: boolean
  ready?: boolean
  evicted?: boolean
  idle_s?: number
}

export interface LoaderStatus {
  state: 'ok' | 'degraded' | 'starting' | 'unavailable' | 'error'
  backends: LoaderBackendStatus[]
  error?: string
}

export interface LoaderBackendConfig {
  id: string
  enabled: boolean
  /** llama.cpp loader fields; runtimes like Ollama omit them */
  path?: string
  port?: number
  gpu?: number
  size_gb?: number
  ctx_size?: number
  n_gpu_layers?: number
  tensor_split?: string
  alias?: string
  [key: string]: unknown
}

export interface LoaderConfig {
  backends: LoaderBackendConfig[]
  note?: string
}

/** What the active loader runtime can do; the dashboard renders from this. */
export interface LoaderCapabilities {
  active: string
  capabilities: {
    formats: string[]
    gpu_pin: boolean
    per_model_port: boolean
    lazy_load: boolean
    autostart: boolean
    editable_config: boolean
  }
  drivers: { type_id: string; display_name: string }[]
}

export const loaderCapabilities = () =>
  fetch('/api/loader/capabilities').then((r) => json<LoaderCapabilities>(r))

export const loaderStatus = () =>
  fetch('/api/loader/status').then((r) => json<LoaderStatus>(r))

export const loaderGpus = () =>
  fetch('/api/loader/gpus').then((r) => json<{ gpus: LoaderGpu[] }>(r))

export const loaderConfig = () =>
  fetch('/api/loader/config').then((r) => json<LoaderConfig>(r))

export const saveLoaderConfig = (config: LoaderConfig) =>
  fetch('/api/loader/config', {
    method: 'PUT',
    headers: jsonHeaders,
    body: JSON.stringify(config),
  }).then((r) => json<{ status: string; note?: string }>(r))

/** Restart all backends from the saved config; can take minutes while models load. */
export const reloadLoader = () =>
  fetch('/api/loader/reload', { method: 'POST' }).then((r) =>
    json<{ status: string; backends?: LoaderBackendStatus[] }>(r),
  )

export interface GgufFile {
  path: string
  name: string
  size_gb: number
}

export const browseGgufs = () =>
  fetch('/api/loader/browse-ggufs').then((r) =>
    json<{ root: string; files: GgufFile[] }>(r),
  )

/** Start one backend; it becomes healthy in the background. */
export const startBackend = (id: string) =>
  fetch(`/api/loader/backends/${encodeURIComponent(id)}/start`, {
    method: 'POST',
  }).then((r) => json<LoaderBackendStatus>(r))

/** Stop one backend; the loader's watchdog leaves it down. */
export const stopBackend = (id: string) =>
  fetch(`/api/loader/backends/${encodeURIComponent(id)}/stop`, {
    method: 'POST',
  }).then((r) => json<LoaderBackendStatus>(r))
