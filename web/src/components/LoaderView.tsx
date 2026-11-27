import { useCallback, useEffect, useRef, useState } from 'react'
import {
  loaderConfig,
  loaderGpus,
  loaderStatus,
  reloadLoader,
  saveLoaderConfig,
} from '../api'
import type {
  LoaderBackendConfig,
  LoaderBackendStatus,
  LoaderGpu,
  LoaderStatus,
} from '../api'

function gib(mib: number | null | undefined): string {
  return mib ? `${(mib / 1024).toFixed(1)} GB` : '—'
}

function fmtUptime(s: number): string {
  if (s < 60) return `${Math.round(s)}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  return `${(s / 3600).toFixed(1)}h`
}

export default function LoaderView() {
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

  const starting = status?.state === 'starting' || reloading
  const gpuName = (i: number) =>
    gpus.find((g) => g.index === i)?.name ?? `GPU ${i}`

  return (
    <div className="cookbook loader-view">
      <div className="cookbook-head">
        <h1>🖥 Models</h1>
        <p className="muted">
          Local model hosting: which GGUF runs where, pinned to which GPU.
          Changes apply on <em>Save &amp; reload</em> — backends restart and
          take a minute or two to come back.
        </p>
      </div>

      {loadError && <div className="cookbook-banner">{loadError}</div>}
      {status?.state === 'unavailable' && (
        <div className="cookbook-banner">
          The model loader is not installed or could not be started. Set the
          loader path via <code>SYRUDAS_MODEL_LOADER</code>.
        </div>
      )}

      <div className="gpu-grid">
        {gpus.map((g) => {
          const pinned = (config ?? []).filter(
            (b) => b.enabled && b.gpu === g.index,
          )
          return (
            <div key={g.index} className="gpu-card">
              <div className="gpu-card-title">
                GPU {g.index} · {g.name}
              </div>
              <div className="gpu-card-mem">
                {gib(g.free_mib)} free / {gib(g.total_mib)}
              </div>
              <div className="gpu-card-models">
                {pinned.length === 0
                  ? 'no enabled models pinned'
                  : pinned.map((b) => <span key={b.id} className="chip">{b.id}</span>)}
              </div>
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
        {status && (
          <span className={`chip ${status.state === 'ok' ? 'chip-active' : ''}`}>
            router: {status.state}
          </span>
        )}
      </div>

      {config && (
        <table className="loader-table">
          <thead>
            <tr>
              <th>On</th>
              <th>Model</th>
              <th>GPU</th>
              <th>Ctx</th>
              <th>Port</th>
              <th>State</th>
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
                      onChange={(e) => edit(b.id, { enabled: e.target.checked })}
                    />
                  </td>
                  <td className="loader-model-cell">
                    <div>{b.id}</div>
                    {st?.last_error ? (
                      <div className="loader-err">{st.last_error}</div>
                    ) : null}
                  </td>
                  <td>
                    <select
                      value={b.gpu}
                      aria-label={`GPU for ${b.id}`}
                      onChange={(e) =>
                        edit(b.id, { gpu: Number(e.target.value) })
                      }
                    >
                      {(gpus.length ? gpus : [{ index: b.gpu, name: gpuName(b.gpu), total_mib: 0, free_mib: null }]).map(
                        (g) => (
                          <option key={g.index} value={g.index}>
                            {g.index}: {g.name}
                          </option>
                        ),
                      )}
                    </select>
                  </td>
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
                  <td className="muted">{b.port}</td>
                  <td>
                    {!b.enabled ? (
                      <span className="muted">disabled</span>
                    ) : st?.running ? (
                      <span className="loader-up">
                        ● up {fmtUptime(st.uptime_s)}
                        {st.restarts > 0 ? ` · ${st.restarts} restarts` : ''}
                      </span>
                    ) : (
                      <span className="loader-down">
                        ○ {status?.state === 'starting' || reloading ? 'loading…' : 'down'}
                      </span>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
