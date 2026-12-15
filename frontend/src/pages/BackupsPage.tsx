import type { ColumnDef } from '@tanstack/react-table'
import { Plus, RefreshCw, ShieldCheck } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import {
  createBackup,
  getBackupPolicy,
  getRecoveryEnvironment,
  listApplications,
  listBackups,
  listPredictions,
  putBackupPolicy,
  verifyBackup,
} from '../api/controlPlane'
import type {
  Application,
  BackupListItem,
  BackupPolicy,
  BackupPolicyUpdate,
  BackupStatus,
  Prediction,
  RecoveryEnvironment,
  VerificationStatus,
} from '../api/types'
import { formatBytes, formatDuration, formatTimestamp } from '../components/format'
import { formatProbability } from '../components/RiskBadge'
import { EmptyState, ErrorState, Loading, SuccessState } from '../components/States'
import { Button } from '../components/ui/button'
import { DataTable } from '../components/ui/data-table'
import { PageHeader, Pill, Section } from '../components/ui/layout'
import { ReadinessBadge } from '../components/VerificationBadge'

const POLL_INTERVAL_MS = 3000
const STATUSES: (BackupStatus | 'ALL')[] = ['ALL', 'QUEUED', 'RUNNING', 'COMPLETED', 'FAILED']
const READINESS: (VerificationStatus | 'ALL')[] = [
  'ALL',
  'UNTESTED',
  'VERIFYING',
  'VERIFIED',
  'VERIFICATION_FAILED',
  'INCONCLUSIVE',
]

const DEFAULT_POLICY: BackupPolicyUpdate = {
  enabled: false,
  schedule_interval_minutes: 60,
  retention_days: 30,
  rpo_minutes: 60,
  rto_minutes: 30,
}

function statusTone(status: BackupStatus) {
  if (status === 'COMPLETED') return 'ok' as const
  if (status === 'FAILED') return 'bad' as const
  return 'info' as const
}

export function BackupsPage() {
  const [applications, setApplications] = useState<Application[]>([])
  const [selectedApp, setSelectedApp] = useState('')
  const [appFilter, setAppFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState<BackupStatus | 'ALL'>('ALL')
  const [readinessFilter, setReadinessFilter] = useState<VerificationStatus | 'ALL'>('ALL')
  const [backups, setBackups] = useState<BackupListItem[]>([])
  const [predictions, setPredictions] = useState<Record<string, Prediction>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [environment, setEnvironment] = useState<RecoveryEnvironment | null>(null)
  const [verifying, setVerifying] = useState<string | null>(null)

  const [policy, setPolicy] = useState<BackupPolicyUpdate>(DEFAULT_POLICY)
  const [savedPolicy, setSavedPolicy] = useState<BackupPolicy | null>(null)
  const [policyError, setPolicyError] = useState<string | null>(null)
  const [policyNotice, setPolicyNotice] = useState<string | null>(null)
  const [savingPolicy, setSavingPolicy] = useState(false)

  const loadApplications = useCallback(async () => {
    try {
      const apps = await listApplications()
      setApplications(apps)
      setSelectedApp((current) => current || apps[0]?.application_id || '')
    } catch (err) {
      setError((err as Error).message)
    }
  }, [])

  const loadBackups = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true)
      setError(null)
      try {
        setBackups(
          await listBackups({
            applicationId: appFilter || undefined,
            status: statusFilter === 'ALL' ? undefined : statusFilter,
          }),
        )
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
      // Predictions are advisory: their absence never blocks the inventory.
      try {
        const feed = await listPredictions()
        const latest: Record<string, Prediction> = {}
        for (const prediction of feed.predictions) {
          if (!latest[prediction.backup_id]) latest[prediction.backup_id] = prediction
        }
        setPredictions(latest)
      } catch {
        setPredictions({})
      }
    },
    [appFilter, statusFilter],
  )

  const loadPolicy = useCallback(async () => {
    if (!selectedApp) return
    setPolicyError(null)
    setPolicyNotice(null)
    try {
      const existing = await getBackupPolicy(selectedApp)
      setSavedPolicy(existing)
      setPolicy({
        enabled: existing.enabled,
        schedule_interval_minutes: existing.schedule_interval_minutes,
        retention_days: existing.retention_days,
        rpo_minutes: existing.rpo_minutes,
        rto_minutes: existing.rto_minutes,
      })
    } catch (err) {
      // 404 means no policy has been configured yet.
      setSavedPolicy(null)
      setPolicy(DEFAULT_POLICY)
      if ((err as { status?: number }).status !== 404) setPolicyError((err as Error).message)
    }
  }, [selectedApp])

  useEffect(() => {
    void loadApplications()
    void getRecoveryEnvironment()
      .then(setEnvironment)
      .catch(() => setEnvironment(null))
  }, [loadApplications])

  useEffect(() => {
    void loadBackups()
  }, [loadBackups])

  useEffect(() => {
    void loadPolicy()
  }, [loadPolicy])

  const hasActive = backups.some(
    (b) => b.status === 'QUEUED' || b.status === 'RUNNING' || b.verification_status === 'VERIFYING',
  )
  useEffect(() => {
    if (!hasActive) return
    const timer = window.setInterval(() => void loadBackups(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [hasActive, loadBackups])

  const startBackup = async () => {
    if (!selectedApp) return
    setCreating(true)
    setError(null)
    setNotice(null)
    try {
      const accepted = await createBackup(selectedApp)
      setNotice(`Backup ${accepted.backup_id} accepted (job ${accepted.job_id}). Progress updates below.`)
      await loadBackups(false)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setCreating(false)
    }
  }

  const startVerification = useCallback(
    async (backupId: string) => {
      setVerifying(backupId)
      setError(null)
      setNotice(null)
      try {
        const accepted = await verifyBackup(backupId)
        setNotice(
          `Verification ${accepted.verification_id} accepted for ${backupId}. ` +
            'The backup is being restored into the isolated recovery environment.',
        )
        await loadBackups(false)
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setVerifying(null)
      }
    },
    [loadBackups],
  )

  const savePolicy = async (event: FormEvent) => {
    event.preventDefault()
    if (!selectedApp) return
    setSavingPolicy(true)
    setPolicyError(null)
    setPolicyNotice(null)
    try {
      const saved = await putBackupPolicy(selectedApp, policy)
      setSavedPolicy(saved)
      setPolicyNotice(
        saved.enabled
          ? `Scheduled backups enabled every ${saved.schedule_interval_minutes} minutes.`
          : 'Scheduled backups disabled. The policy is saved.',
      )
    } catch (err) {
      setPolicyError((err as Error).message)
    } finally {
      setSavingPolicy(false)
    }
  }

  const lab = environment
  const rows = useMemo(
    () =>
      readinessFilter === 'ALL'
        ? backups
        : backups.filter((b) => b.verification_status === readinessFilter),
    [backups, readinessFilter],
  )

  const columns = useMemo<ColumnDef<BackupListItem, unknown>[]>(
    () => [
      {
        accessorKey: 'backup_id',
        header: 'Backup',
        cell: ({ row }) => (
          <Link to={`/backups/${row.original.backup_id}`}>
            <code>{row.original.backup_id}</code>
          </Link>
        ),
      },
      {
        id: 'application',
        accessorFn: (b) => b.application_name ?? b.application_id,
        header: 'Application',
      },
      {
        accessorKey: 'status',
        header: 'Lifecycle',
        cell: ({ row }) => (
          <span className="flex items-center gap-1">
            <Pill tone={statusTone(row.original.status)}>{row.original.status}</Pill>
            <span className="text-xs text-muted-foreground">{row.original.trigger_type.toLowerCase()}</span>
          </span>
        ),
      },
      {
        accessorKey: 'verification_status',
        header: 'Verification evidence',
        cell: ({ row }) => <ReadinessBadge status={row.original.verification_status} />,
      },
      {
        id: 'prediction',
        header: 'Predicted risk',
        accessorFn: (b) => predictions[b.backup_id]?.failure_probability ?? -1,
        cell: ({ row }) => {
          const prediction = predictions[row.original.backup_id]
          if (!prediction) return <span className="text-muted-foreground">—</span>
          if (prediction.failure_probability === null)
            return (
              <span className="text-xs text-muted-foreground" title={prediction.status_detail ?? ''}>
                {prediction.prediction_status}
              </span>
            )
          return (
            <span title={`Model ${prediction.model_version ?? ''}; an estimate, not evidence`}>
              {formatProbability(prediction.failure_probability)}
            </span>
          )
        },
      },
      {
        accessorKey: 'total_size_bytes',
        header: 'Size',
        cell: ({ row }) => formatBytes(row.original.total_size_bytes),
      },
      { accessorKey: 'file_count', header: 'Files' },
      {
        accessorKey: 'duration_seconds',
        header: 'Duration',
        cell: ({ row }) => formatDuration(row.original.duration_seconds),
      },
      {
        accessorKey: 'created_at',
        header: 'Created',
        cell: ({ row }) => formatTimestamp(row.original.created_at),
      },
      {
        id: 'actions',
        header: '',
        enableSorting: false,
        cell: ({ row }) => {
          const backup = row.original
          if (backup.status !== 'COMPLETED') return null
          const blocked = lab !== null && !lab.available
          return (
            <Button
              size="sm"
              onClick={() => void startVerification(backup.backup_id)}
              disabled={verifying !== null || backup.verification_status === 'VERIFYING' || blocked}
              title={
                blocked
                  ? 'The isolated recovery environment is not available.'
                  : 'Restore this backup into the isolated environment and validate it.'
              }
            >
              <ShieldCheck className="size-3.5" />
              {verifying === backup.backup_id ? 'Starting…' : 'Verify'}
            </Button>
          )
        },
      },
    ],
    [predictions, lab, verifying, startVerification],
  )

  return (
    <div>
      <PageHeader
        title="Backups"
        description="Coordinated full backups of each registered application's PostgreSQL database and object storage. A completed backup has not been restore-tested until a verification proves it; predicted risk is shown apart from that evidence."
        actions={
          <Button onClick={() => void loadBackups()} disabled={loading}>
            <RefreshCw className={loading ? 'size-3.5 animate-spin' : 'size-3.5'} /> Refresh
          </Button>
        }
      />

      {notice && <SuccessState>{notice}</SuccessState>}
      {error && <ErrorState message={error} onRetry={() => void loadBackups()} />}
      {lab && !lab.available && <p className="environment-note">{lab.detail}</p>}

      {applications.length === 0 ? (
        <EmptyState message="No applications are registered. Register one on the Applications page before creating a backup." />
      ) : (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
          <Section title="Create a backup" description="Runs in the background; returns immediately with a job id.">
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
                Application
                <select value={selectedApp} onChange={(e) => setSelectedApp(e.target.value)}>
                  {applications.map((app) => (
                    <option key={app.application_id} value={app.application_id}>
                      {app.application_id} — {app.name}
                    </option>
                  ))}
                </select>
              </label>
              <Button variant="primary" onClick={() => void startBackup()} disabled={creating || !selectedApp || hasActive}>
                <Plus className="size-3.5" /> {creating ? 'Requesting…' : 'Create backup'}
              </Button>
            </div>
            {hasActive && <p className="hint">A backup or verification is in progress; the table refreshes every 3 seconds.</p>}
          </Section>

          <Section
            title={`Backup policy — ${selectedApp || 'no application'}`}
            description="RPO and RTO are configured targets, not guarantees. Retention is stored only; nothing is deleted."
          >
            {policyNotice && <SuccessState>{policyNotice}</SuccessState>}
            {policyError && <ErrorState message={policyError} />}
            {!savedPolicy && !policyError && <p className="hint">No policy configured yet. Saving creates one.</p>}
            <form className="form-grid mt-0!" onSubmit={(event) => void savePolicy(event)}>
              <label className="checkbox-label span-2">
                <input
                  type="checkbox"
                  checked={policy.enabled}
                  onChange={(e) => setPolicy({ ...policy, enabled: e.target.checked })}
                />
                Enable scheduled backups
              </label>
              <label>
                Interval (minutes, min 5)
                <input type="number" min={5} max={10080} required value={policy.schedule_interval_minutes}
                       onChange={(e) => setPolicy({ ...policy, schedule_interval_minutes: Number(e.target.value) })} />
              </label>
              <label>
                Retention (days)
                <input type="number" min={1} max={3650} required value={policy.retention_days}
                       onChange={(e) => setPolicy({ ...policy, retention_days: Number(e.target.value) })} />
              </label>
              <label>
                RPO target (minutes)
                <input type="number" min={1} max={10080} required value={policy.rpo_minutes}
                       onChange={(e) => setPolicy({ ...policy, rpo_minutes: Number(e.target.value) })} />
              </label>
              <label>
                RTO target (minutes)
                <input type="number" min={1} max={10080} required value={policy.rto_minutes}
                       onChange={(e) => setPolicy({ ...policy, rto_minutes: Number(e.target.value) })} />
              </label>
              <div className="form-actions span-2 mt-0!">
                <Button type="submit" variant="primary" disabled={savingPolicy}>
                  {savingPolicy ? 'Saving…' : 'Save policy'}
                </Button>
                <Button onClick={() => void loadPolicy()} disabled={savingPolicy}>
                  Reload saved policy
                </Button>
                {savedPolicy && <span className="hint self-center">Last updated {formatTimestamp(savedPolicy.updated_at)}</span>}
              </div>
            </form>
          </Section>
        </div>
      )}

      <h2>Backup inventory</h2>
      {loading && backups.length === 0 ? (
        <Loading />
      ) : (
        <DataTable
          data={rows}
          columns={columns}
          getRowId={(b) => b.backup_id}
          searchPlaceholder="Search backups"
          empty="No backups match these filters."
          toolbar={
            <>
              <select aria-label="Filter by application" value={appFilter} onChange={(e) => setAppFilter(e.target.value)}>
                <option value="">All applications</option>
                {applications.map((app) => (
                  <option key={app.application_id} value={app.application_id}>{app.application_id}</option>
                ))}
              </select>
              <select aria-label="Filter by lifecycle status" value={statusFilter}
                      onChange={(e) => setStatusFilter(e.target.value as BackupStatus | 'ALL')}>
                {STATUSES.map((s) => <option key={s} value={s}>{s === 'ALL' ? 'All lifecycle states' : s}</option>)}
              </select>
              <select aria-label="Filter by verification status" value={readinessFilter}
                      onChange={(e) => setReadinessFilter(e.target.value as VerificationStatus | 'ALL')}>
                {READINESS.map((s) => <option key={s} value={s}>{s === 'ALL' ? 'All verification states' : s}</option>)}
              </select>
            </>
          }
        />
      )}
      <p className="hint">
        Predicted risk is the latest recorded estimate and is never evidence of recoverability. Only a
        verification run changes the verification column.
      </p>
    </div>
  )
}
