import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  createApplication,
  deleteApplication,
  getApplicationHealth,
  getBackupPolicy,
  getConnectionOptions,
  listApplications,
  listBackups,
  testConnection,
  updateApplication,
} from '../api/controlPlane'
import type {
  Application,
  ApplicationCreate,
  BackupListItem,
  BackupPolicy,
  ConnectionOptions,
  ConnectionTestResult,
  Criticality,
  Environment,
} from '../api/types'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { formatTimestamp } from '../components/format'
import { EmptyState, ErrorState, Loading, SuccessState } from '../components/States'
import { StatusBadge } from '../components/StatusBadge'
import { ReadinessBadge } from '../components/VerificationBadge'

const ENVIRONMENTS: Environment[] = ['development', 'staging', 'production']
const CRITICALITIES: Criticality[] = ['low', 'medium', 'high', 'critical']

type FormState = ApplicationCreate

function emptyForm(options: ConnectionOptions | null): FormState {
  return {
    application_id: '',
    name: '',
    description: '',
    environment: 'development',
    criticality: 'medium',
    database_type: 'postgresql',
    database_connection_ref: options?.database_connections[0]?.ref ?? '',
    storage_type: 's3_compatible',
    storage_connection_ref: options?.storage_connections[0]?.ref ?? '',
    storage_bucket: options?.storage_connections[0]?.default_bucket ?? '',
    health_check_ref: options?.health_check_refs[0] ?? '',
  }
}

export function ApplicationsPage() {
  const [applications, setApplications] = useState<Application[]>([])
  const [options, setOptions] = useState<ConnectionOptions | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [mode, setMode] = useState<'none' | 'create' | 'edit'>('none')
  const [form, setForm] = useState<FormState>(emptyForm(null))
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const [testResults, setTestResults] = useState<Record<string, ConnectionTestResult>>({})
  const [testing, setTesting] = useState<string | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Application | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [backups, setBackups] = useState<BackupListItem[]>([])
  const [policies, setPolicies] = useState<Record<string, BackupPolicy | null>>({})

  const selected = useMemo(
    () => applications.find((app) => app.application_id === selectedId) ?? null,
    [applications, selectedId],
  )

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [apps, opts] = await Promise.all([listApplications(), getConnectionOptions()])
      setApplications(apps)
      setOptions(opts)
      // Supplementary columns; their absence never hides the registrations.
      setBackups(await listBackups().catch(() => [] as BackupListItem[]))
      const settled = await Promise.allSettled(apps.map((app) => getBackupPolicy(app.application_id)))
      setPolicies(
        Object.fromEntries(
          apps.map((app, index) => {
            const result = settled[index]
            return [app.application_id, result.status === 'fulfilled' ? result.value : null]
          }),
        ),
      )
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const startCreate = () => {
    setForm(emptyForm(options))
    setFormError(null)
    setMode('create')
  }

  const startEdit = (app: Application) => {
    setForm({
      application_id: app.application_id,
      name: app.name,
      description: app.description ?? '',
      environment: app.environment,
      criticality: app.criticality,
      database_type: app.database_type,
      database_connection_ref: app.database_connection_ref,
      storage_type: app.storage_type,
      storage_connection_ref: app.storage_connection_ref,
      storage_bucket: app.storage_bucket,
      health_check_ref: app.health_check_ref,
    })
    setFormError(null)
    setSelectedId(app.application_id)
    setMode('edit')
  }

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setSubmitting(true)
    setFormError(null)
    try {
      if (mode === 'create') {
        const created = await createApplication({
          ...form,
          description: form.description?.trim() ? form.description : null,
        })
        setNotice(`Application "${created.name}" registered.`)
        setSelectedId(created.application_id)
      } else if (mode === 'edit' && selected) {
        const { application_id: _ignored, ...rest } = form
        const updated = await updateApplication(selected.application_id, {
          ...rest,
          description: rest.description?.trim() ? rest.description : null,
        })
        setNotice(`Application "${updated.name}" updated.`)
      }
      setMode('none')
      await load()
    } catch (err) {
      setFormError((err as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  const runConnectionTest = async (app: Application) => {
    setTesting(app.application_id)
    setNotice(null)
    try {
      const result = await testConnection(app.application_id)
      setTestResults((prev) => ({ ...prev, [app.application_id]: result }))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setTesting(null)
    }
  }

  const runHealthCheck = async (app: Application) => {
    setTesting(app.application_id)
    setNotice(null)
    try {
      const result = await getApplicationHealth(app.application_id)
      setTestResults((prev) => ({ ...prev, [app.application_id]: result }))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setTesting(null)
    }
  }

  const confirmDelete = async () => {
    if (!pendingDelete) return
    setDeleting(true)
    try {
      await deleteApplication(pendingDelete.application_id)
      setNotice(
        `Registration "${pendingDelete.application_id}" removed. The company database and files were not touched.`,
      )
      if (selectedId === pendingDelete.application_id) setSelectedId(null)
      setPendingDelete(null)
      await load()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setDeleting(false)
    }
  }

  const storageForRef = (ref: string) =>
    options?.storage_connections.find((connection) => connection.ref === ref)

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Applications</h1>
          <p className="page-sub">
            Protected application registrations held in the control plane. Credentials stay in
            server-side configuration; only connection references are stored.
          </p>
        </div>
        <div className="header-actions">
          <button type="button" onClick={() => void load()} disabled={loading}>
            Refresh
          </button>
          <button type="button" className="primary" onClick={startCreate} disabled={!options}>
            Register application
          </button>
        </div>
      </div>

      {notice && <SuccessState>{notice}</SuccessState>}
      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {loading && applications.length === 0 && <Loading />}

      {!loading && applications.length === 0 && !error && (
        <EmptyState message="No applications registered yet. Use “Register application” to add the demo invoice workload." />
      )}

      {applications.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>Name</th>
              <th>Environment</th>
              <th>Criticality</th>
              <th>Database</th>
              <th>Object storage</th>
              <th>Backup policy</th>
              <th>Latest backup</th>
              <th>Recovery readiness</th>
              <th>Connection</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {applications.map((app) => {
              const result = testResults[app.application_id]
              const owned = backups.filter((b) => b.application_id === app.application_id)
              const latest = owned[0]
              const verified = owned.filter((b) => b.verification_status === 'VERIFIED').length
              const policy = policies[app.application_id]
              return (
                <tr key={app.application_id}>
                  <td>
                    <code>{app.application_id}</code>
                  </td>
                  <td>{app.name}</td>
                  <td>{app.environment}</td>
                  <td>{app.criticality}</td>
                  <td>
                    {app.database_type}
                    <div className="hint">{app.database_connection_ref}</div>
                  </td>
                  <td>
                    {app.storage_bucket}
                    <div className="hint">{app.storage_connection_ref}</div>
                  </td>
                  <td>
                    {policy ? (policy.enabled ? `every ${policy.schedule_interval_minutes} min` : 'saved, disabled') : 'none'}
                  </td>
                  <td>
                    {latest ? (
                      <>
                        <code>{latest.backup_id}</code>
                        <div className="hint">{latest.status} · {formatTimestamp(latest.created_at)}</div>
                      </>
                    ) : '—'}
                  </td>
                  <td>
                    {latest ? <ReadinessBadge status={latest.verification_status} /> : '—'}
                    {owned.length > 0 && <div className="hint">{verified} of {owned.length} verified</div>}
                  </td>
                  <td>{result ? <StatusBadge status={result.overall_status} /> : <span className="hint">not tested</span>}</td>
                  <td className="actions">
                    <button type="button" onClick={() => setSelectedId(app.application_id)}>
                      Details
                    </button>
                    <button type="button" onClick={() => startEdit(app)}>
                      Edit
                    </button>
                    <button
                      type="button"
                      onClick={() => void runConnectionTest(app)}
                      disabled={testing === app.application_id}
                    >
                      {testing === app.application_id ? 'Testing…' : 'Test connection'}
                    </button>
                    <button
                      type="button"
                      onClick={() => void runHealthCheck(app)}
                      disabled={testing === app.application_id}
                    >
                      App health
                    </button>
                    <button type="button" className="danger" onClick={() => setPendingDelete(app)}>
                      Remove
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}

      {selected && (
        <div className="panel">
          <h2>Details — {selected.name}</h2>
          <dl className="detail-list">
            <dt>Application ID</dt>
            <dd>
              <code>{selected.application_id}</code>
            </dd>
            <dt>Description</dt>
            <dd>{selected.description || '—'}</dd>
            <dt>Database</dt>
            <dd>
              {selected.database_type} via <code>{selected.database_connection_ref}</code>
              {selected.database_connection && (
                <>
                  {' '}
                  — {selected.database_connection.host}:{selected.database_connection.port}/
                  {selected.database_connection.database} (user{' '}
                  {selected.database_connection.username})
                </>
              )}
            </dd>
            <dt>Object storage</dt>
            <dd>
              {selected.storage_connection?.endpoint_url ?? selected.storage_connection_ref} — bucket{' '}
              <code>{selected.storage_bucket}</code>
            </dd>
            <dt>Health check</dt>
            <dd>
              <code>{selected.health_check_ref}</code>
              {selected.health_check_url ? ` → ${selected.health_check_url}` : ''}
            </dd>
            <dt>Created (UTC)</dt>
            <dd>{selected.created_at}</dd>
            <dt>Updated (UTC)</dt>
            <dd>{selected.updated_at}</dd>
          </dl>

          {testResults[selected.application_id] && (
            <>
              <h3>Latest check results</h3>
              <table>
                <thead>
                  <tr>
                    <th>Check</th>
                    <th>Status</th>
                    <th>Latency</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {testResults[selected.application_id].checks.map((check) => (
                    <tr key={check.name}>
                      <td>{check.name}</td>
                      <td>
                        <StatusBadge status={check.status} />
                      </td>
                      <td>{check.latency_ms != null ? `${check.latency_ms} ms` : '—'}</td>
                      <td className="detail-cell">{check.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
          <button type="button" onClick={() => setSelectedId(null)}>
            Close details
          </button>
        </div>
      )}

      {mode !== 'none' && options && (
        <div className="panel">
          <h2>{mode === 'create' ? 'Register application' : `Edit ${form.application_id}`}</h2>
          <form onSubmit={(event) => void submit(event)} className="form-grid">
            <label>
              Application ID
              <input
                value={form.application_id}
                onChange={(e) => setForm({ ...form, application_id: e.target.value })}
                disabled={mode === 'edit'}
                required
                placeholder="invoice-management"
              />
            </label>
            <label>
              Name
              <input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                required
              />
            </label>
            <label className="span-2">
              Description
              <textarea
                value={form.description ?? ''}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                rows={2}
              />
            </label>
            <label>
              Environment
              <select
                value={form.environment}
                onChange={(e) => setForm({ ...form, environment: e.target.value as Environment })}
              >
                {ENVIRONMENTS.map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Criticality
              <select
                value={form.criticality}
                onChange={(e) => setForm({ ...form, criticality: e.target.value as Criticality })}
              >
                {CRITICALITIES.map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Database type
              <select value={form.database_type} disabled>
                <option value="postgresql">postgresql</option>
              </select>
            </label>
            <label>
              Database connection
              <select
                value={form.database_connection_ref}
                onChange={(e) => setForm({ ...form, database_connection_ref: e.target.value })}
              >
                {options.database_connections.map((connection) => (
                  <option key={connection.ref} value={connection.ref}>
                    {connection.ref} — {connection.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Storage connection
              <select
                value={form.storage_connection_ref}
                onChange={(e) =>
                  setForm({
                    ...form,
                    storage_connection_ref: e.target.value,
                    storage_bucket: storageForRef(e.target.value)?.default_bucket ?? '',
                  })
                }
              >
                {options.storage_connections.map((connection) => (
                  <option key={connection.ref} value={connection.ref}>
                    {connection.ref} — {connection.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Storage bucket
              <input
                value={form.storage_bucket}
                onChange={(e) => setForm({ ...form, storage_bucket: e.target.value })}
                required
              />
            </label>
            <label>
              Health check reference
              <select
                value={form.health_check_ref}
                onChange={(e) => setForm({ ...form, health_check_ref: e.target.value })}
              >
                {options.health_check_refs.map((ref) => (
                  <option key={ref} value={ref}>
                    {ref}
                  </option>
                ))}
              </select>
            </label>

            {formError && <p className="form-error span-2">{formError}</p>}

            <div className="form-actions span-2">
              <button type="submit" className="primary" disabled={submitting}>
                {submitting ? 'Saving…' : mode === 'create' ? 'Register' : 'Save changes'}
              </button>
              <button type="button" onClick={() => setMode('none')} disabled={submitting}>
                Cancel
              </button>
            </div>
          </form>
        </div>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="Remove application registration"
          message={`Remove the registration "${pendingDelete.application_id}" from RecoverabilityLab? This deletes only the control plane configuration. The company PostgreSQL database and stored invoice files are not affected.`}
          confirmLabel="Remove registration"
          busy={deleting}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </section>
  )
}
