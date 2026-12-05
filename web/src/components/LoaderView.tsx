import { useCallback, useEffect, useRef, useState } from 'react'
import {
  browseGgufs,
  loaderCapabilities,
  loaderConfig,
  loaderGpus,
  loaderStatus,
  reloadLoader,
  saveLoaderConfig,
  startBackend,
  stopBackend,
} from '../api'
import type {
  GgufFile,
  LoaderBackendConfig,
  LoaderBackendStatus,
  LoaderCapabilities,
  LoaderGpu,
  LoaderStatus,
} from '../api'

function gib(mib: number | null | undefined): string {
  return mib ? `${(mib / 1024).toFixed(1)} GB` : '—'
}

/** "Qwen3.8-27B-Q4_K_M.gguf" → "qwen3.8-27b" (quant/shard suffix stripped) */
function deriveId(filename: string): string {
  return filename
    .replace(/\.gguf$/i, '')
    .replace(/-\d{5}-of-\d{5}$/i, '')
    .replace(/-(q[0-9][a-z0-9_]*|iq[0-9][a-z0-9_]*|f16|f32|bf16)$/i, '')
    .toLowerCase()
    .replace(/[\s_]+/g, '-')
}

function fmtUptime(s: number): string {
  if (s < 60) return `${Math.round(s)}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  return `${(s / 3600).toFixed(1)}h`
}

export default function LoaderView() {
  const [caps, setCaps] = useState<LoaderCapabilities | null>(null)
  const [gpus, setGpus] = useState<LoaderGpu[]>([])
  const [status, setStatus] = useState<LoaderStatus | null>(null)
  const [config, setConfig] = useState<LoaderBackendConfig[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [notice, setNotice] = useState('')
  const [reloading, setReloading] = useState(false)
  // local edits, keyed by backend id; merged into `config` on save
  const edits = useRef<Map<string, Partial<LoaderBackendConfig>>>(new Map())
  const [dirty, setDirty] = useState(false)
  // add-model picker: lazily loaded GGUF listing + filter
  const [pickerOpen, setPickerOpen] = useState(false)
  const [ggufs, setGgufs] = useState<GgufFile[] | null>(null)
  const [ggufRoot, setGgufRoot] = useState('')
  const [ggufFilter, setGgufFilter] = useState('')
  // ids with a start/stop call in flight — buttons disable and show progress
  const [pending, setPending] = useState<Set<string>>(new Set())

  // What the active runtime can do. Until the capabilities call lands, assume
  // the llama.cpp loader's full surface so its controls never flash hidden.
  const c = caps?.capabilities
  const gpuPin = c?.gpu_pin ?? true
  const perPort = c?.per_model_port ?? true
  const editable = c?.editable_config ?? true
  const canAdd = (c?.formats.length ?? 1) > 0
  const driverName = caps?.drivers.find(
    (d) => d.type_id === caps.active,
  )?.display_name

  const refreshStatus = useCallback(() => {
    loaderStatus()
      .then((s) => {
        setStatus(s)
        setLoadError('')
      })
      .catch((e) => setLoadError(String(e)))
  }, [])

  useEffect(() => {
    refreshStatus()
    loaderCapabilities()
      .then(setCaps)
      .catch(() => {})
    loaderGpus()
      .then((d) => setGpus(d.gpus))
      .catch(() => {})
    loaderConfig()
      .then((c) => setConfig(c.backends))
      .catch((e) => setLoadError(String(e)))
    const t = window.setInterval(refreshStatus, 5000)
    return () => window.clearInterval(t)
  }, [refreshStatus])

  function statusOf(id: string): LoaderBackendStatus | undefined {
    return status?.backends.find((b) => b.id === id)
  }

  function edit(id: string, patch: Partial<LoaderBackendConfig>) {
    edits.current.set(id, { ...edits.current.get(id), ...patch })
    setConfig(
      (prev) =>
        prev?.map((b) => (b.id === id ? { ...b, ...patch } : b)) ?? prev,
    )
    setDirty(true)
    setNotice('')
  }

  async function saveAndReload() {
    if (!config) return
    setActionError('')
    setNotice('')
    setReloading(true)
    try {
      const saved = await saveLoaderConfig({ backends: config })
      setNotice(saved.note ?? 'Saved. Restarting backends…')
      const res = await reloadLoader()
      if (res.status === 'starting' || res.status === 'unavailable') {
        setNotice(
          res.status === 'starting'
            ? 'Loader was down — it is starting; models load in the background.'
            : 'Loader is unavailable — check the install.',
        )
      } else {
        setNotice('Reloaded. Models finish loading in the background.')
      }
      setDirty(false)
      edits.current.clear()
      refreshStatus()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setReloading(false)
    }
  }

  function openPicker() {
    setPickerOpen(true)
    if (ggufs === null) {
      browseGgufs()
        .then((d) => {
          setGgufs(d.files)
          setGgufRoot(d.root)
        })
        .catch((e) => setActionError(String(e)))
    }
  }

  function addModel(f: GgufFile) {
    if (!config) return
    if (config.some((b) => b.path === f.path)) {
      setNotice(`${f.name} is already in the config`)
      return
    }
    // unique id: derive from the filename, then -2, -3… on collision
    let id = deriveId(f.name) || 'model'
    for (let n = 2; config.some((b) => b.id === id); n += 1) {
      id = `${deriveId(f.name)}-${n}`
    }
    // next free port above the highest in use (router itself sits on 1240)
    const port = Math.max(1250, ...config.map((b) => b.port || 0)) + 1
    // pin to whichever GPU currently has the most free VRAM
    const gpu = gpus.length
      ? gpus.reduce((a, b) => ((b.free_mib ?? 0) > (a.free_mib ?? 0) ? b : a))
          .index
      : 0
    setConfig([
      ...config,
      { id, path: f.path, port, gpu, enabled: true, n_gpu_layers: 99 },
    ])
    setDirty(true)
    setNotice(`Added ${id} — Save & reload to start it`)
    setPickerOpen(false)
  }

  function removeModel(b: LoaderBackendConfig) {
    if (!config) return
    const running = statusOf(b.id)?.running
    const msg = running
      ? `${b.id} is currently running — it stops on the next reload. Remove it from the config?`
      : `Remove ${b.id} from the config?`
    if (!confirm(msg)) return
    setConfig(config.filter((x) => x.id !== b.id))
    edits.current.delete(b.id)
    setDirty(true)
    setNotice(`Removed ${b.id} — Save & reload to apply`)
  }

  async function toggleBackend(b: LoaderBackendConfig) {
    const st = statusOf(b.id)
    setActionError('')
    setPending((p) => new Set(p).add(b.id))
    try {
      if (st?.running) {
        await stopBackend(b.id)
      } else {
        await startBackend(b.id)
      }
      refreshStatus()
    } catch (e) {
      setActionError(String(e))
    } finally {
      setPending((p) => {
        const next = new Set(p)
        next.delete(b.id)
        return next
      })
    }
  }

  const starting = status?.state === 'starting' || reloading
  const gpuName = (i: number) =>
    gpus.find((g) => g.index === i)?.name ?? `GPU ${i}`

  return (
    <div className="cookbook loader-view">
      <div className="cookbook-head">
        <h1>🖥 Models</h1>
        <p className="muted">
          {editable ? (
            <>
              Local model hosting: which GGUF runs where, pinned to which GPU.
              Changes apply on <em>Save &amp; reload</em> — backends restart
              and take a minute or two to come back.
            </>
          ) : (
            <>
              Local model hosting: which models are available and which are
              loaded. This runtime manages its own model store, so the list is
              read-only here.
            </>
          )}
        </p>
      </div>

      {loadError && <div className="cookbook-banner">{loadError}</div>}
      {status?.state === 'unavailable' && (
        <div className="cookbook-banner">
          The model loader is not installed or could not be started.
        </div>
      )}

      <div className="gpu-grid">
        {gpus.map((g) => {
          const pinned = gpuPin
            ? (config ?? []).filter((b) => b.enabled && b.gpu === g.index)
            : []
          return (
            <div key={g.index} className="gpu-card">
              <div className="gpu-card-title">
                GPU {g.index} · {g.name}
              </div>
              <div className="gpu-card-mem">
                {gib(g.free_mib)} free / {gib(g.total_mib)}
              </div>
              {gpuPin && (
                <div className="gpu-card-models">
                  {pinned.length === 0
                    ? 'no enabled models pinned'
                    : pinned.map((b) => (
                        <span key={b.id} className="chip">{b.id}</span>
                      ))}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {starting && (
        <div className="cookbook-banner">
          ⏳ {reloading ? 'Restarting backends…' : 'Loader starting…'} models
          load in the background; status refreshes automatically.
        </div>
      )}
      {notice && !starting && <div className="loader-notice">{notice}</div>}
      {actionError && <div className="cookbook-banner">{actionError}</div>}

      <div className="loader-actions">
        {editable ? (
          <>
            <button
              className="btn btn-primary"
              disabled={!dirty || reloading || !config}
              onClick={saveAndReload}
            >
              {reloading ? 'Reloading…' : 'Save & reload'}
            </button>
            <button
              className="btn"
              disabled={reloading}
              onClick={() => {
                edits.current.clear()
                setDirty(false)
                loaderConfig()
                  .then((c) => setConfig(c.backends))
                  .catch((e) => setActionError(String(e)))
              }}
            >
              Discard changes
            </button>
          </>
        ) : (
          <span className="muted">
            Read-only: this runtime manages its own model store.
          </span>
        )}
        {status && (
          <span className={`chip ${status.state === 'ok' ? 'chip-active' : ''}`}>
            router: {status.state}
          </span>
        )}
        {driverName && <span className="chip">{driverName}</span>}
        <div className="topbar-spacer" />
        {editable && canAdd && (
          <button
            className="btn"
            disabled={!config}
            onClick={() => (pickerOpen ? setPickerOpen(false) : openPicker())}
          >
            {pickerOpen ? 'Close picker' : '＋ Add model'}
          </button>
        )}
      </div>

      {pickerOpen && editable && canAdd && (
        <div className="gguf-picker">
          <div className="gguf-picker-head">
            <input
              type="search"
              placeholder="Filter GGUFs…"
              aria-label="Filter GGUF files"
              value={ggufFilter}
              onChange={(e) => setGgufFilter(e.target.value)}
            />
            <span className="muted">{ggufRoot}</span>
          </div>
          {ggufs === null ? (
            <div className="muted gguf-picker-empty">Scanning…</div>
          ) : (
            <div className="gguf-picker-list">
              {ggufs
                .filter((f) =>
                  f.path.toLowerCase().includes(ggufFilter.toLowerCase()),
                )
                .map((f) => (
                  <button
                    key={f.path}
                    className="gguf-row"
                    onClick={() => addModel(f)}
                    title={f.path}
                  >
                    <span className="gguf-row-name">{f.name}</span>
                    <span className="gguf-row-size">{f.size_gb} GB</span>
                  </button>
                ))}
              {ggufs.length === 0 && (
                <div className="muted gguf-picker-empty">
                  No .gguf files found under {ggufRoot}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {config && (
        <table className="loader-table">
          <thead>
            <tr>
              <th>On</th>
              <th>Model</th>
              {gpuPin && <th>GPU</th>}
              {editable && <th>Ctx</th>}
              {perPort && <th>Port</th>}
              <th>State</th>
              {editable && <th />}
            </tr>
          </thead>
          <tbody>
            {config.map((b) => {
              const st = statusOf(b.id)
              return (
                <tr key={b.id} className={b.enabled ? '' : 'loader-off'}>
                  <td>
                    <input
                      type="checkbox"
                      checked={b.enabled}
                      aria-label={`Enable ${b.id}`}
                      disabled={!editable}
                      onChange={(e) => edit(b.id, { enabled: e.target.checked })}
                    />
                  </td>
                  <td className="loader-model-cell">
                    <div>{b.id}</div>
                    {st?.last_error ? (
                      <div className="loader-err">{st.last_error}</div>
                    ) : null}
                  </td>
                  {gpuPin && (
                    <td>
                      <select
                        value={b.gpu ?? 0}
                        aria-label={`GPU for ${b.id}`}
                        disabled={!editable}
                        onChange={(e) =>
                          edit(b.id, { gpu: Number(e.target.value) })
                        }
                      >
                        {(gpus.length
                          ? gpus
                          : [
                              {
                                index: b.gpu ?? 0,
                                name: gpuName(b.gpu ?? 0),
                                total_mib: 0,
                                free_mib: null,
                              },
                            ]
                        ).map((g) => (
                          <option key={g.index} value={g.index}>
                            {g.index}: {g.name}
                          </option>
                        ))}
                      </select>
                    </td>
                  )}
                  {editable && (
                    <td>
                      <input
                        className="loader-ctx"
                        type="number"
                        min={512}
                        step={1024}
                        value={b.ctx_size ?? ''}
                        placeholder="default"
                        aria-label={`Context size for ${b.id}`}
                        onChange={(e) =>
                          edit(b.id, {
                            ctx_size: e.target.value
                              ? Number(e.target.value)
                              : undefined,
                          })
                        }
                      />
                    </td>
                  )}
                  {perPort && <td className="muted">{b.port}</td>}
                  <td>
                    <div className="loader-state-cell">
                      {!b.enabled ? (
                        <span className="muted">disabled</span>
                      ) : st?.running ? (
                        <span className="loader-up">
                          ● up
                          {st.uptime_s != null ? ` ${fmtUptime(st.uptime_s)}` : ''}
                          {st.restarts ? ` · ${st.restarts} restarts` : ''}
                        </span>
                      ) : (
                        <span className="loader-down">
                          ○{' '}
                          {pending.has(b.id) || status?.state === 'starting' || reloading
                            ? 'loading…'
                            : st?.manual_stop
                              ? 'stopped'
                              : st?.lazy
                                ? 'standby'
                                : 'down'}
                        </span>
                      )}
                      {b.enabled && status?.state !== 'unavailable' && (
                        <button
                          className="btn btn-compact"
                          disabled={pending.has(b.id) || reloading}
                          title={st?.running ? `Stop ${b.id}` : `Start ${b.id}`}
                          onClick={() => toggleBackend(b)}
                        >
                          {pending.has(b.id) ? '…' : st?.running ? 'Stop' : 'Start'}
                        </button>
                      )}
                    </div>
                  </td>
                  {editable && (
                    <td>
                      <button
                        className="icon-btn"
                        title={`Remove ${b.id}`}
                        aria-label={`Remove ${b.id}`}
                        disabled={reloading}
                        onClick={() => removeModel(b)}
                      >
                        ✕
                      </button>
                    </td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
