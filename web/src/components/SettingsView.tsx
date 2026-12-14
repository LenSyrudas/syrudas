import { useEffect, useRef, useState } from 'react'
import {
  activateSkill,
  addMemory,
  checkProvider,
  clearEpisodes,
  clearKnowledge,
  clearMemories,
  clearSkills,
  consolidateMemories,
  consolidateSkills,
  createMcpServer,
  createProvider,
  deleteEpisode,
  deleteKnowledgeSource,
  deleteMcpServer,
  deleteMemory,
  deleteProvider,
  deleteSkill,
  disableSkill,
  exportMemories,
  getAgentFolders,
  getAutoTools,
  getKnowledge,
  importMemories,
  indexKnowledgePath,
  listEpisodes,
  listMcpServers,
  listMemories,
  listProviderTypes,
  listProviders,
  listSkills,
  listSkillOutcomes,
  listSkillVersions,
  rollbackSkill,
  searchKnowledge,
  setAgentFolders,
  setAutoTools,
  setKnowledgeEmbedding,
  setMcpServerEnabled,
  testSkill,
  updateMemory,
  updateProvider,
} from '../api'
import type {
  AgentFolders,
  AutoTools,
  EpisodeEntry,
  KnowledgeIndexResult,
  KnowledgeInfo,
  MemoryEntry,
  SkillEntry,
  SkillOutcome,
  SkillTestReport,
  SkillVersion,
} from '../api'
import type { McpServer, ProviderInstance, ProviderType } from '../types'
import {
  getAppearance,
  getColorVision,
  setAppearance,
  setColorVision,
  THEME_EVENT,
} from '../theme'
import type { Appearance, ColorVision } from '../theme'

export default function SettingsView({ onProvidersChanged }: { onProvidersChanged: () => void }) {
  const [version, setVersion] = useState('')
  useEffect(() => {
    fetch('/api/health')
      .then((r) => r.json())
      .then((h) => setVersion(h.version ?? ''))
      .catch(() => {})
  }, [])

  return (
    <div className="settings">
      <h1>Settings</h1>
      <AppearanceSection />
      <ProvidersSection onChanged={onProvidersChanged} />
      <McpSection />
      <AgentAccessSection />
      <AgentAutoApproveSection />
      <KnowledgeSection />
      <MemorySection />
      <EpisodeSection />
      <SkillSection />
      <footer className="settings-footer">
        👁 Syrudas AI{version ? ` v${version}` : ''} · local-first, no telemetry
      </footer>
    </div>
  )
}

const APPEARANCES: { value: Appearance; label: string }[] = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
]

const COLOR_VISIONS: { value: ColorVision; label: string }[] = [
  { value: 'default', label: 'Default' },
  { value: 'protanopia', label: 'Protanopia (red-blind)' },
  { value: 'deuteranopia', label: 'Deuteranopia (green-blind)' },
  { value: 'tritanopia', label: 'Tritanopia (blue-blind)' },
  { value: 'achromatopsia', label: 'Achromatopsia (no color)' },
]

function AppearanceSection() {
  const [appearance, setAppr] = useState<Appearance>(getAppearance())
  const [cvd, setCvd] = useState<ColorVision>(getColorVision())

  // stay in sync if the theme changes elsewhere (e.g. the sidebar toggle)
  useEffect(() => {
    const onChange = () => {
      setAppr(getAppearance())
      setCvd(getColorVision())
    }
    window.addEventListener(THEME_EVENT, onChange)
    return () => window.removeEventListener(THEME_EVENT, onChange)
  }, [])

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Appearance</h2>
      </div>
      <p className="hint">
        Theme and colour-vision settings apply instantly and are saved on this device. Status
        colours also carry icons and labels, so meaning never depends on colour alone.
      </p>
      <div className="card form">
        <label>
          Theme
          <select
            value={appearance}
            onChange={(e) => {
              const v = e.target.value as Appearance
              setAppr(v)
              setAppearance(v)
            }}
          >
            {APPEARANCES.map((a) => (
              <option key={a.value} value={a.value}>
                {a.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Colour vision
          <select
            value={cvd}
            onChange={(e) => {
              const v = e.target.value as ColorVision
              setCvd(v)
              setColorVision(v)
            }}
          >
            {COLOR_VISIONS.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
      </div>
    </section>
  )
}

function ProvidersSection({ onChanged }: { onChanged: () => void }) {
  const [types, setTypes] = useState<ProviderType[]>([])
  const [instances, setInstances] = useState<ProviderInstance[]>([])
  const [editing, setEditing] = useState<ProviderInstance | null>(null)
  const [adding, setAdding] = useState(false)
  const [checkResults, setCheckResults] = useState<Record<string, string>>({})

  const refresh = () => {
    listProviders().then(setInstances).catch(console.error)
    onChanged()
  }

  useEffect(() => {
    listProviderTypes().then(setTypes).catch(console.error)
    listProviders().then(setInstances).catch(console.error)
  }, [])

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Model providers</h2>
        <button className="btn btn-primary" onClick={() => setAdding(true)}>
          + Add provider
        </button>
      </div>
      <p className="hint">
        A provider is a configured connection to a model backend. The OpenAI-compatible type works
        with Ollama (http://localhost:11434/v1), LM Studio (http://localhost:1234/v1), OpenRouter,
        OpenAI, vLLM and more. Drop new provider types into the <code>plugins/</code> folder.
      </p>
      {instances.map((inst) =>
        editing?.id === inst.id ? (
          <ProviderForm
            key={inst.id}
            types={types}
            initial={editing}
            onCancel={() => setEditing(null)}
            onSave={async (_typeId, name, config) => {
              await updateProvider(inst.id, name, config)
              setEditing(null)
              refresh()
            }}
          />
        ) : (
          <div key={inst.id} className="card row">
            <div className="grow">
              <strong>{inst.name}</strong>
              <div className="muted">
                {inst.type_id} · {inst.config.base_url ?? ''}
              </div>
              {checkResults[inst.id] && <div className="check-result">{checkResults[inst.id]}</div>}
            </div>
            <button
              className="btn"
              onClick={async () => {
                setCheckResults((r) => ({ ...r, [inst.id]: 'checking…' }))
                const res = await checkProvider(inst.id)
                setCheckResults((r) => ({
                  ...r,
                  [inst.id]: `${res.ok ? '✓' : '✗'} ${res.detail}`,
                }))
              }}
            >
              Test
            </button>
            <button className="btn" onClick={() => setEditing(inst)}>
              Edit
            </button>
            <button
              className="btn btn-danger"
              onClick={async () => {
                if (confirm(`Delete provider "${inst.name}"?`)) {
                  await deleteProvider(inst.id)
                  refresh()
                }
              }}
            >
              Delete
            </button>
          </div>
        ),
      )}
      {instances.length === 0 && !adding && (
        <div className="card muted">No providers configured yet.</div>
      )}
      {adding && (
        <ProviderForm
          types={types}
          onCancel={() => setAdding(false)}
          onSave={async (typeId, name, config) => {
            await createProvider(typeId, name, config)
            setAdding(false)
            refresh()
          }}
        />
      )}
    </section>
  )
}

function ProviderForm({
  types,
  initial,
  onSave,
  onCancel,
}: {
  types: ProviderType[]
  initial?: ProviderInstance
  onSave: (typeId: string, name: string, config: Record<string, string>) => Promise<void>
  onCancel: () => void
}) {
  const [typeId, setTypeId] = useState(initial?.type_id ?? types[0]?.type_id ?? '')
  const [name, setName] = useState(initial?.name ?? '')
  const [config, setConfig] = useState<Record<string, string>>(initial?.config ?? {})
  const [error, setError] = useState('')
  const type = types.find((t) => t.type_id === typeId)

  return (
    <div className="card form">
      {!initial && (
        <label>
          Type
          <select value={typeId} onChange={(e) => setTypeId(e.target.value)}>
            {types.map((t) => (
              <option key={t.type_id} value={t.type_id}>
                {t.display_name}
              </option>
            ))}
          </select>
        </label>
      )}
      <label>
        Name
        <input
          value={name}
          placeholder="e.g. Ollama local"
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      {type?.config_fields.map((f) => (
        <label key={f.key}>
          {f.label}
          {f.required ? ' *' : ''}
          <input
            type={f.type === 'password' ? 'password' : 'text'}
            value={config[f.key] ?? f.default}
            placeholder={f.placeholder}
            onChange={(e) => setConfig((c) => ({ ...c, [f.key]: e.target.value }))}
          />
        </label>
      ))}
      {error && <div className="form-error">⚠ {error}</div>}
      <div className="row">
        <button
          className="btn btn-primary"
          onClick={async () => {
            const missing = type?.config_fields.find((f) => f.required && !config[f.key])
            if (!name.trim()) return setError('Name is required')
            if (missing) return setError(`${missing.label} is required`)
            try {
              await onSave(typeId, name.trim(), config)
            } catch (e) {
              setError(String(e))
            }
          }}
        >
          Save
        </button>
        <button className="btn" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}

function AgentAccessSection() {
  const [info, setInfo] = useState<AgentFolders | null>(null)
  const [newFolder, setNewFolder] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    getAgentFolders().then(setInfo).catch(console.error)
  }, [])

  async function save(folders: string[]) {
    try {
      setInfo(await setAgentFolders(folders))
      setError('')
    } catch (e) {
      setError(String(e))
    }
  }

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Agent file access</h2>
      </div>
      <p className="hint">
        Folders the agent's file tools (<code>file_read</code>, <code>file_write</code>,{' '}
        <code>file_list</code>) may access with absolute paths, in addition to the built-in
        workspace. Shell commands are gated separately by per-call approval.
      </p>
      <div className="card row">
        <div className="grow">
          <strong>Workspace</strong>
          <div className="muted mono">{info?.workspace ?? '…'}</div>
        </div>
        <span className="muted">always on</span>
      </div>
      {info?.folders.map((f) => (
        <div key={f} className="card row">
          <div className="grow mono">
            {f}
            {info.missing.includes(f) && <span className="form-error"> (folder not found)</span>}
          </div>
          <button
            className="btn btn-danger"
            onClick={() => save(info.folders.filter((x) => x !== f))}
          >
            Remove
          </button>
        </div>
      ))}
      <div className="card row">
        <input
          className="mono grow"
          value={newFolder}
          placeholder="D:\some\folder"
          onChange={(e) => setNewFolder(e.target.value)}
        />
        <button
          className="btn btn-primary"
          disabled={!newFolder.trim() || !info}
          onClick={() => {
            save([...(info?.folders ?? []), newFolder.trim()])
            setNewFolder('')
          }}
        >
          Grant access
        </button>
      </div>
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function AgentAutoApproveSection() {
  const [info, setInfo] = useState<AutoTools | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    getAutoTools().then(setInfo).catch(console.error)
  }, [])

  async function toggle(name: string, on: boolean) {
    if (!info) return
    const next = on ? [...info.tools, name] : info.tools.filter((t) => t !== name)
    try {
      setInfo(await setAutoTools(next))
      setError('')
    } catch (e) {
      setError(String(e))
    }
  }

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Agent auto-approve</h2>
      </div>
      <p className="hint">
        Trusted tools run without the per-call approval prompt, even with the Auto
        toggle off. The "Always allow" button on an approval prompt adds a tool here.
        The Auto toggle in the top bar auto-approves <em>everything</em> — this list is
        the narrower alternative.
      </p>
      {info?.gated.length === 0 && <p className="hint">No gated tools available.</p>}
      {info?.gated.map((name) => (
        <label key={name} className="card row" style={{ cursor: 'pointer' }}>
          <input
            type="checkbox"
            checked={info.tools.includes(name)}
            onChange={(e) => toggle(name, e.target.checked)}
          />
          <span className="mono grow">{name}</span>
          <span className="muted">{info.tools.includes(name) ? 'runs without asking' : 'asks each time'}</span>
        </label>
      ))}
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function summarizeIndex(r: KnowledgeIndexResult): string {
  const chunks = r.indexed.reduce((n, f) => n + f.chunks, 0)
  const skipped = r.skipped.length ? ` - skipped: ${r.skipped.join('; ')}` : ''
  if (r.indexed.length === 0) return `Nothing indexed${skipped || ' (no matching files)'}`
  return `Indexed ${r.indexed.length} file(s), ${chunks} chunks${skipped}`
}

function KnowledgeSection() {
  const [info, setInfo] = useState<KnowledgeInfo | null>(null)
  const [providers, setProviders] = useState<ProviderInstance[]>([])
  const [embedTypes, setEmbedTypes] = useState<Set<string>>(new Set())
  const [providerId, setProviderId] = useState('')
  const [model, setModel] = useState('')
  const [newPath, setNewPath] = useState('')
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<{ path: string; content: string }[] | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const prefilled = useRef(false)

  const refreshProviders = () => listProviders().then(setProviders).catch(console.error)

  const refresh = () =>
    getKnowledge()
      .then((k) => {
        setInfo(k)
        // prefill the form from the saved config once - not on every refresh,
        // or clearing a field would refill it under the user's cursor
        if (k.embedding && !prefilled.current) {
          prefilled.current = true
          setProviderId(k.embedding.provider_id)
          setModel(k.embedding.model)
        }
      })
      .catch(console.error)

  useEffect(() => {
    refresh()
    refreshProviders()
    listProviderTypes()
      .then((types) =>
        setEmbedTypes(new Set(types.filter((t) => t.supports_embeddings).map((t) => t.type_id))),
      )
      .catch(console.error)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  async function run(action: () => Promise<string>) {
    setBusy(true)
    setHits(null) // results from a previous index state would be misleading
    try {
      setStatus(await action())
      setError('')
      refresh()
      return true
    } catch (e) {
      setError(String(e))
      setStatus('')
      return false
    } finally {
      setBusy(false)
    }
  }

  const embeddingReady = Boolean(info?.embedding)
  const candidates = providers.filter((p) => embedTypes.size === 0 || embedTypes.has(p.type_id))

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Knowledge</h2>
        {(info?.sources.length ?? 0) > 0 && (
          <button
            className="btn btn-danger"
            disabled={busy}
            onClick={() => {
              if (confirm(`Clear the whole index (${info?.sources.length} sources)?`))
                run(async () => {
                  const r = await clearKnowledge()
                  return `Cleared ${r.deleted} sources`
                })
            }}
          >
            Clear index
          </button>
        )}
      </div>
      <p className="hint">
        Index files or folders (from the agent-accessible folders above) into a local search
        index using an embedding model. The agent's <code>knowledge_search</code> tool quotes
        from them - so you can chat with documents far bigger than the context window.
        Everything stays in the local database.
      </p>
      <div className="card form">
        <label>
          Embedding provider
          <select
            value={providerId}
            onFocus={refreshProviders}
            onChange={(e) => setProviderId(e.target.value)}
          >
            <option value="">choose…</option>
            {candidates.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
            {providerId && !candidates.some((p) => p.id === providerId) && (
              <option value={providerId}>(missing provider)</option>
            )}
          </select>
        </label>
        <label>
          Embedding model
          <input
            value={model}
            placeholder="e.g. text-embedding-nomic-embed-text-v1.5"
            onChange={(e) => setModel(e.target.value)}
          />
        </label>
        <div className="row">
          <button
            className="btn btn-primary"
            disabled={!providerId || !model.trim() || busy}
            onClick={() =>
              run(async () => {
                const r = await setKnowledgeEmbedding(providerId, model.trim())
                return (
                  `✓ Embedding works (${r.dim} dimensions)` +
                  (r.cleared_sources ? ` - cleared ${r.cleared_sources} sources indexed with the old model` : '')
                )
              })
            }
          >
            Save & test
          </button>
        </div>
      </div>
      {info?.sources.map((s) => (
        <div key={s.id} className="card row">
          <div className="grow">
            <strong>{s.path.split(/[\\/]/).pop()}</strong>
            <div className="muted mono">
              {s.path} · {s.chunk_count} chunks
            </div>
          </div>
          <button
            className="btn"
            disabled={busy || !embeddingReady}
            onClick={() =>
              run(async () => summarizeIndex(await indexKnowledgePath(s.path)))
            }
          >
            Reindex
          </button>
          <button
            className="btn btn-danger"
            disabled={busy}
            onClick={() =>
              run(async () => {
                await deleteKnowledgeSource(s.id)
                return 'Removed'
              })
            }
          >
            Remove
          </button>
        </div>
      ))}
      <div className="card row">
        <input
          className="mono grow"
          value={newPath}
          placeholder={embeddingReady ? 'D:\\docs\\manual.pdf or a folder' : 'Configure an embedding model first'}
          disabled={!embeddingReady}
          onChange={(e) => setNewPath(e.target.value)}
        />
        <button
          className="btn btn-primary"
          disabled={!newPath.trim() || busy || !embeddingReady}
          onClick={async () => {
            if (await run(async () => summarizeIndex(await indexKnowledgePath(newPath.trim()))))
              setNewPath('')
          }}
        >
          {busy ? 'Indexing…' : 'Index'}
        </button>
      </div>
      {(info?.sources.length ?? 0) > 0 && (
        <div className="card row">
          <input
            className="grow"
            value={query}
            placeholder="Try a search against the index…"
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing && query.trim() && !busy) {
                run(async () => {
                  const r = await searchKnowledge(query.trim())
                  setHits(r.results.map((h) => ({ path: h.path, content: h.content.slice(0, 200) })))
                  return `${r.results.length} result(s)`
                })
              }
            }}
          />
        </div>
      )}
      {hits && hits.length > 0 && (
        <div className="card">
          {hits.slice(0, 3).map((h, i) => (
            <div key={i} className="muted" style={{ marginBottom: 6 }}>
              <span className="mono">{h.path.split(/[\\/]/).pop()}</span>: {h.content}…
            </div>
          ))}
        </div>
      )}
      {status && <div className="muted">{status}</div>}
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function MemorySection() {
  const [memories, setMemories] = useState<MemoryEntry[]>([])
  const [newMemory, setNewMemory] = useState('')
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  const refresh = () => listMemories().then(setMemories).catch(console.error)
  useEffect(() => {
    refresh()
  }, [])

  async function run(action: () => Promise<unknown>): Promise<boolean> {
    setBusy(true)
    try {
      await action()
      setError('')
      refresh()
      return true
    } catch (e) {
      setError(String(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  async function remember() {
    // clear only after the save succeeds - a 400 must not eat the typed text
    if (await run(() => addMemory(newMemory.trim()))) setNewMemory('')
  }

  async function correct(memory: MemoryEntry) {
    const corrected = window.prompt('Correct this memory. The previous version will remain as history.', memory.content)
    if (corrected !== null && corrected.trim()) await run(() => updateMemory(memory.id, corrected.trim()))
  }

  async function consolidate() {
    setBusy(true)
    try {
      const result = await consolidateMemories()
      setStatus(
        `Consolidated ${result.created} new ${result.created === 1 ? 'lesson' : 'lessons'} ` +
        (result.created ? `(${result.created_success} success, ${result.created_failure} failure) ` : '') +
        `from ${result.episodes} ${result.episodes === 1 ? 'episode' : 'episodes'}` +
        (result.existing ? `; ${result.existing} already known` : '') +
        (result.skipped ? `; ${result.skipped} group${result.skipped === 1 ? '' : 's'} skipped` : '') +
        '.',
      )
      setError('')
      await refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  async function download() {
    setBusy(true)
    try {
      const data = await exportMemories()
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `syrudas-memories-${new Date().toISOString().slice(0, 10)}.json`
      link.click()
      URL.revokeObjectURL(url)
      setStatus(`Exported ${data.memories.length} memories.`)
      setError('')
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  async function upload(file: File) {
    setBusy(true)
    try {
      const parsed: unknown = JSON.parse(await file.text())
      const memories = Array.isArray(parsed)
        ? parsed
        : (parsed as { memories?: unknown }).memories
      if (!Array.isArray(memories)) throw new Error('Not a Syrudas memory export')
      const result = await importMemories(memories)
      setStatus(
        `Imported ${result.imported}; skipped ${result.skipped}` +
        (result.invalid.length ? `; ${result.invalid.length} invalid` : '') + '.',
      )
      setError('')
      await refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Agent memory</h2>
        <button className="btn" disabled={busy} onClick={consolidate}>
          Consolidate experience
        </button>
        <button className="btn" disabled={busy} onClick={download}>
          Export
        </button>
        <button className="btn" disabled={busy} onClick={() => fileRef.current?.click()}>
          Import
        </button>
        {memories.length > 0 && (
          <button
            className="btn btn-danger"
            onClick={() => {
              if (confirm(`Forget all ${memories.length} memories?`)) run(clearMemories)
            }}
          >
            Forget all
          </button>
        )}
      </div>
      <p className="hint">
        Durable facts the agent saved with <code>memory_save</code> (or that you add here).
        Relevant active memories are recalled by meaning and keywords; normal chat never sees
        them. Corrections preserve a superseded history. Repeated success or failure
        patterns can be consolidated into durable lessons; Export/Import moves the
        store as JSON. Stored locally in the database.
      </p>
      {status && <div className="muted">{status}</div>}
      {memories.map((m) => (
        <div key={m.id} className="card row">
          <div className="grow">
            {m.content}
            <div className="muted">
              [{m.id}] · {m.kind} · {m.scope} · {m.status}
              {m.use_count > 0 ? ` · recalled ${m.use_count}×` : ''}
              {' · '}{new Date(m.created_at).toLocaleDateString()}
            </div>
          </div>
          {m.status === 'active' && (
            <button className="btn" disabled={busy} onClick={() => correct(m)}>
              Correct
            </button>
          )}
          <button
            className="btn btn-danger"
            disabled={busy}
            onClick={() => run(() => deleteMemory(m.id))}
          >
            Forget
          </button>
        </div>
      ))}
      {memories.length === 0 && (
        <div className="card muted">No memories yet - the agent saves them as you chat.</div>
      )}
      <div className="card row">
        <input
          className="grow"
          value={newMemory}
          maxLength={500}
          placeholder="Add a memory, e.g. I prefer answers in metric units"
          onChange={(e) => setNewMemory(e.target.value)}
          onKeyDown={(e) => {
            // isComposing: Enter that confirms an IME composition must not submit
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && newMemory.trim() && !busy) {
              remember()
            }
          }}
        />
        <button
          className="btn btn-primary"
          disabled={!newMemory.trim() || busy}
          onClick={remember}
        >
          Remember
        </button>
      </div>
      <input
        ref={fileRef}
        type="file"
        accept="application/json,.json"
        hidden
        onChange={(e) => {
          const file = e.target.files?.[0]
          if (file) upload(file)
        }}
      />
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function EpisodeSection() {
  const [episodes, setEpisodes] = useState<EpisodeEntry[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const refresh = () => listEpisodes().then(setEpisodes).catch(console.error)
  useEffect(() => {
    refresh()
  }, [])

  async function run(action: () => Promise<unknown>) {
    setBusy(true)
    try {
      await action()
      setError('')
      await refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Agent episodes</h2>
        {episodes.length > 0 && (
          <button
            className="btn btn-danger"
            disabled={busy}
            onClick={() => {
              if (confirm('Forget all agent episodes, including any older than this list?')) run(clearEpisodes)
            }}
          >
            Forget all
          </button>
        )}
      </div>
      <p className="hint">
        Compact lessons distilled automatically from completed agent runs that used tools.
        Relevant episodes can be recalled by meaning and keywords. Deleting a conversation also
        deletes its episodes; normal chat never sees them.
      </p>
      {episodes.map((episode) => (
        <div key={episode.id} className="card">
          <div className="row">
            <div className="grow">
              <strong>{episode.goal}</strong>
              <div className="muted">
                [{episode.id}] · {episode.outcome} · {episode.tool_count} tools
                {episode.use_count > 0 ? ` · recalled ${episode.use_count}×` : ''}
                {' · '}{new Date(episode.created_at).toLocaleString()}
              </div>
            </div>
            <button
              className="btn btn-danger"
              disabled={busy}
              onClick={() => run(() => deleteEpisode(episode.id))}
            >
              Forget
            </button>
          </div>
          <p>{episode.lesson}</p>
          <details>
            <summary>Run evidence</summary>
            {episode.worked && <p><strong>Worked:</strong> {episode.worked}</p>}
            {episode.failed && <p><strong>Failed:</strong> {episode.failed}</p>}
            <p><strong>Final summary:</strong> {episode.summary}</p>
            <p className="muted">
              {episode.actions.map((action) => `${action.name} ${action.ok ? '✓' : '✗'}`).join(' → ')}
              {' · '}Source conversation: {episode.conversation_id}
            </p>
          </details>
        </div>
      ))}
      {episodes.length === 0 && (
        <div className="card muted">No episodes yet - completed tool runs will appear here.</div>
      )}
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function SkillSection() {
  const [skills, setSkills] = useState<SkillEntry[]>([])
  const [versions, setVersions] = useState<Record<string, SkillVersion[]>>({})
  const [outcomes, setOutcomes] = useState<Record<string, SkillOutcome[]>>({})
  const [reports, setReports] = useState<Record<string, SkillTestReport>>({})
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const refresh = () => listSkills().then(setSkills).catch(console.error)
  useEffect(() => {
    refresh()
  }, [])

  async function run(action: () => Promise<unknown>): Promise<boolean> {
    setBusy(true)
    try {
      await action()
      setError('')
      await refresh()
      return true
    } catch (e) {
      setError(String(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  async function test(skill: SkillEntry) {
    setBusy(true)
    try {
      const report = await testSkill(skill.id)
      setReports((current) => ({ ...current, [skill.id]: report }))
      setError('')
      await refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  async function showVersions(skillId: string) {
    try {
      const history = await listSkillVersions(skillId)
      setVersions((current) => ({ ...current, [skillId]: history }))
      setError('')
    } catch (e) {
      setError(String(e))
    }
  }

  async function showOutcomes(skillId: string) {
    try {
      const history = await listSkillOutcomes(skillId)
      setOutcomes((current) => ({ ...current, [skillId]: history }))
      setError('')
    } catch (e) {
      setError(String(e))
    }
  }

  async function consolidate() {
    await run(async () => {
      const report = await consolidateSkills()
      setStatus(
        `Consolidated ${report.outcomes} outcomes across ${report.skills} skills: ` +
        `${report.active} active, ${report.candidates} candidates, ${report.retired} retired.`,
      )
      const refreshed = await Promise.all(
        Object.keys(outcomes).map(async (id) => [id, await listSkillOutcomes(id)] as const),
      )
      setOutcomes(Object.fromEntries(refreshed))
    })
  }

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>Agent skills</h2>
        <div className="row">
          <button className="btn" disabled={busy} onClick={consolidate}>
            Consolidate
          </button>
          {skills.length > 0 && (
            <button
              className="btn btn-danger"
              disabled={busy}
              onClick={() => {
                if (confirm('Delete all learned skills, outcome evidence, and version history?')) {
                  run(clearSkills)
                }
              }}
            >
              Delete all
            </button>
          )}
        </div>
      </div>
      <p className="hint">
        Repeated successful episodes create and consolidate candidate workflows. Candidates remain
        inactive until you test and activate them. Verified outcomes after actual use measure
        reliability; two consecutive failures on the current version retire a skill from recall.
        Skills never replay recorded commands or bypass tool approvals.
      </p>
      {status && <div className="muted">{status}</div>}
      {skills.map((skill) => (
        <div key={skill.id} className="card">
          <div className="row">
            <div className="grow">
              <strong>{skill.name}</strong>
              <div className="muted">
                [{skill.id}] · v{skill.current_version} · {skill.status} · {skill.scope}
                {skill.use_count > 0 ? ` · used ${skill.use_count}×` : ''}
              </div>
            </div>
            <button className="btn" disabled={busy} onClick={() => test(skill)}>Test</button>
            {skill.status !== 'active' ? (
              <button
                className="btn btn-primary"
                disabled={busy || skill.last_test_status !== 'passed'}
                title={skill.last_test_status === 'passed' ? 'Activate this skill' : 'Test the current version first'}
                onClick={() => run(() => activateSkill(skill.id))}
              >
                Activate
              </button>
            ) : (
              <button className="btn" disabled={busy} onClick={() => run(() => disableSkill(skill.id))}>
                Disable
              </button>
            )}
            <button className="btn btn-danger" disabled={busy} onClick={() => run(() => deleteSkill(skill.id))}>
              Delete
            </button>
          </div>
          <p>{skill.trigger_text}</p>
          <div className="muted">
            {skill.last_test_status ? `Last test: ${skill.last_test_status}` : 'Not tested'}
            {' · '}Source episodes: {skill.source_episode_ids.join(', ')}
          </div>
          <div className="muted">
            Reliability: {skill.success_count} succeeded · {skill.failure_count} failed ·{' '}
            {skill.consecutive_failures} consecutive failure(s) on this version
            {' · '}Last outcome: {skill.last_outcome ?? 'none'}
            {skill.last_outcome_at ? ` (${new Date(skill.last_outcome_at).toLocaleString()})` : ''}
          </div>
          {skill.status === 'retired' && (
            <div className="form-error">
              Retired from recall after repeated failures. Test and explicitly activate this
              version to restore it; consolidation never reactivates a skill automatically.
            </div>
          )}
          {reports[skill.id] && (
            <div className={reports[skill.id].passed ? 'muted' : 'form-error'}>
              {reports[skill.id].message}
              {reports[skill.id].errors.length > 0 ? `: ${reports[skill.id].errors.join('; ')}` : ''}
            </div>
          )}
          <details>
            <summary>Current procedure</summary>
            <ol>
              {skill.procedure.map((step) => (
                <li key={step.step}><code>{step.tool}</code> — {step.instruction}</li>
              ))}
            </ol>
            <strong>Verification</strong>
            <ul>{skill.verification.map((item) => <li key={item}>{item}</li>)}</ul>
          </details>
          <div className="row">
            <button className="btn" disabled={busy} onClick={() => showVersions(skill.id)}>
              {versions[skill.id] ? 'Refresh versions' : 'Show versions'}
            </button>
            <button className="btn" disabled={busy} onClick={() => showOutcomes(skill.id)}>
              {outcomes[skill.id] ? 'Refresh outcomes' : 'Show outcomes'}
            </button>
          </div>
          {outcomes[skill.id] && (
            <details open>
              <summary>Verified outcome history ({outcomes[skill.id].length})</summary>
              {outcomes[skill.id].length === 0 ? (
                <p className="muted">No verified outcomes recorded for this skill yet.</p>
              ) : (
                outcomes[skill.id].map((outcome) => (
                  <div key={outcome.id} className="muted">
                    <strong>{outcome.outcome}</strong> · v{outcome.version} ·{' '}
                    {new Date(outcome.created_at).toLocaleString()}
                    <div>{outcome.note || 'No outcome note provided.'}</div>
                    <div className="mono">
                      Conversation: {outcome.conversation_id ?? 'not recorded'} · Run:{' '}
                      {outcome.run_id ?? 'not recorded'}
                    </div>
                  </div>
                ))
              )}
            </details>
          )}
          {versions[skill.id]?.map((version) => (
            <div key={version.id} className="muted">
              v{version.version} · {new Date(version.created_at).toLocaleString()} · {version.signature}
              {version.version !== skill.current_version && (
                <button
                  className="btn"
                  disabled={busy}
                  onClick={async () => {
                    if (await run(() => rollbackSkill(skill.id, version.version))) await showVersions(skill.id)
                  }}
                >
                  Restore as new candidate
                </button>
              )}
            </div>
          ))}
        </div>
      ))}
      {skills.length === 0 && (
        <div className="card muted">
          No skills yet - related successful workflows in separate conversations will appear as candidates.
        </div>
      )}
      {error && <div className="form-error">⚠ {error}</div>}
    </section>
  )
}

function McpSection() {
  const [servers, setServers] = useState<McpServer[]>([])
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [command, setCommand] = useState('')
  const [error, setError] = useState('')

  const refresh = () => listMcpServers().then(setServers).catch(console.error)
  useEffect(() => {
    refresh()
  }, [])

  return (
    <section className="settings-section">
      <div className="section-head">
        <h2>MCP servers</h2>
        <button className="btn btn-primary" onClick={() => setAdding(true)}>
          + Add server
        </button>
      </div>
      <p className="hint">
        Stdio MCP servers add tools to agent mode. Example command:{' '}
        <code>npx -y @modelcontextprotocol/server-filesystem D:\somewhere</code>
      </p>
      {servers.map((s) => (
        <div key={s.id} className="card row">
          <div className="grow">
            <strong>{s.name}</strong>
            <div className="muted mono">
              {s.command} {s.args.join(' ')}
            </div>
          </div>
          <label className="agent-toggle">
            <input
              type="checkbox"
              checked={Boolean(s.enabled)}
              onChange={async (e) => {
                await setMcpServerEnabled(s.id, e.target.checked)
                refresh()
              }}
            />
            <span>enabled</span>
          </label>
          <button
            className="btn btn-danger"
            onClick={async () => {
              if (confirm(`Delete MCP server "${s.name}"?`)) {
                await deleteMcpServer(s.id)
                refresh()
              }
            }}
          >
            Delete
          </button>
        </div>
      ))}
      {servers.length === 0 && !adding && (
        <div className="card muted">No MCP servers configured.</div>
      )}
      {adding && (
        <div className="card form">
          <label>
            Name
            <input value={name} placeholder="filesystem" onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            Command line
            <input
              value={command}
              className="mono"
              placeholder="npx -y @modelcontextprotocol/server-filesystem D:\data"
              onChange={(e) => setCommand(e.target.value)}
            />
          </label>
          {error && <div className="form-error">⚠ {error}</div>}
          <div className="row">
            <button
              className="btn btn-primary"
              onClick={async () => {
                const parts = command.trim().split(/\s+/)
                if (!name.trim() || parts.length === 0 || !parts[0]) {
                  return setError('Name and command are required')
                }
                try {
                  await createMcpServer(name.trim(), parts[0], parts.slice(1), {})
                  setAdding(false)
                  setName('')
                  setCommand('')
                  setError('')
                  refresh()
                } catch (e) {
                  setError(String(e))
                }
              }}
            >
              Save
            </button>
            <button className="btn" onClick={() => setAdding(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  )
}
