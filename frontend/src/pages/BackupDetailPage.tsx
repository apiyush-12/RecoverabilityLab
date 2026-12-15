import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  getBackup,
  getBackupLogs,
  getBackupManifest,
  listBackupVerifications,
} from '../api/controlPlane'
import type { Backup, BackupManifest, JobLog, VerificationRun } from '../api/types'
import { formatBytes, formatDelta, formatDuration, formatTimestamp } from '../components/format'
import { BackupRiskPanel } from '../components/BackupRiskPanel'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { StatusBadge } from '../components/StatusBadge'
import { ReadinessBadge, RunStatusBadge } from '../components/VerificationBadge'

function backupBadgeStatus(status: string): string {
  if (status === 'COMPLETED') return 'healthy'
  if (status === 'RUNNING' || status === 'QUEUED') return 'degraded'
  return 'unhealthy'
}

interface ManifestObject {
  source_key: string
  backup_key: string
  size_bytes: number
  content_type?: string
  sha256: string
}

export function BackupDetailPage() {
  const { backupId = '' } = useParams()
  const [backup, setBackup] = useState<Backup | null>(null)
  const [manifest, setManifest] = useState<BackupManifest | null>(null)
  const [manifestError, setManifestError] = useState<string | null>(null)
  const [logs, setLogs] = useState<JobLog[]>([])
  const [verifications, setVerifications] = useState<VerificationRun[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [showRawManifest, setShowRawManifest] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    setManifestError(null)
    try {
      const record = await getBackup(backupId)
      setBackup(record)
      setLogs(await getBackupLogs(backupId))
      // Full history, newest first. Earlier runs are never overwritten by a
      // later one, so a backup that verified and then stopped verifying is
      // visible as exactly that.
      setVerifications(await listBackupVerifications(backupId))
      if (record.manifest_location) {
        try {
          setManifest(await getBackupManifest(backupId))
        } catch (err) {
          setManifest(null)
          setManifestError((err as Error).message)
        }
      } else {
        setManifest(null)
      }
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [backupId])

  useEffect(() => {
    void load()
  }, [load])

  if (loading && !backup) return <Loading label="Loading backup…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (!backup) return <EmptyState message="Backup not found." />

  const objects = (manifest?.manifest?.objects as ManifestObject[] | undefined) ?? []
  const checksumObjects = (manifest?.checksums?.objects ?? {}) as Record<
    string,
    { sha256: string; size_bytes: number }
  >

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Backup {backup.backup_id}</h1>
          <p className="page-sub">
            <Link to="/backups">← Back to backups</Link>
          </p>
        </div>
        <button type="button" onClick={() => void load()} disabled={loading}>
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {backup.status === 'FAILED' && backup.error_message && (
        <ErrorState message={`This backup failed: ${backup.error_message}`} />
      )}

      <h2>Backup metadata</h2>
      <dl className="detail-list">
        <dt>Status</dt>
        <dd>
          <StatusBadge status={backupBadgeStatus(backup.status)} />
          <span className="badge-label">{backup.status}</span>
        </dd>
        <dt>Recovery readiness</dt>
        <dd>
          <ReadinessBadge status={backup.verification_status} />
          <span className="hint">
            {' '}
            {backup.verification_status === 'UNTESTED'
              ? '— this backup has not been restore-tested. Start a verification from the Backups page.'
              : backup.verification_status === 'VERIFIED'
                ? '— restored into the isolated environment and validated.'
                : backup.verification_status === 'VERIFICATION_FAILED'
                  ? '— a verification run found a real problem with this backup.'
                  : backup.verification_status === 'INCONCLUSIVE'
                    ? '— the verification environment failed, so recoverability is still unknown.'
                    : '— a verification is in progress.'}
          </span>
        </dd>
        <dt>Verification runs</dt>
        <dd>
          {backup.verification_count ?? 0}
          {backup.last_verified_at && (
            <span className="hint">
              {' '}
              — last passed {formatTimestamp(backup.last_verified_at)}
            </span>
          )}
        </dd>
        <dt>Application</dt>
        <dd>
          {backup.application_id} (criticality {backup.application_criticality})
        </dd>
        <dt>Type / trigger</dt>
        <dd>
          {backup.backup_type} / {backup.trigger_type}
        </dd>
        <dt>Consistency mode</dt>
        <dd>{backup.consistency_mode}</dd>
        <dt>Backup method</dt>
        <dd>{backup.backup_method}</dd>
        <dt>Repository location</dt>
        <dd>
          <code>
            {backup.repository_bucket}/{backup.repository_prefix}
          </code>
        </dd>
        <dt>Total size</dt>
        <dd>{formatBytes(backup.total_size_bytes)}</dd>
        <dt>File count</dt>
        <dd>{backup.file_count}</dd>
        <dt>Warnings</dt>
        <dd>{backup.warning_count}</dd>
        <dt>Started</dt>
        <dd>{formatTimestamp(backup.started_at)}</dd>
        <dt>Completed</dt>
        <dd>{formatTimestamp(backup.completed_at)}</dd>
        <dt>Duration</dt>
        <dd>{formatDuration(backup.duration_seconds)}</dd>
        <dt>Compared with</dt>
        <dd>{backup.previous_backup_id ?? 'No previous completed backup'}</dd>
        <dt>Size change</dt>
        <dd>
          {backup.size_change_bytes == null
            ? 'No previous backup'
            : `${backup.size_change_bytes > 0 ? '+' : ''}${formatBytes(Math.abs(backup.size_change_bytes))}`}
        </dd>
        <dt>File-count change</dt>
        <dd>{formatDelta(backup.file_count_change)}</dd>
        <dt>Application schema version</dt>
        <dd>{backup.application_schema_version ?? 'Unavailable'}</dd>
      </dl>

      <h2>Database archive</h2>
      <table>
        <thead>
          <tr>
            <th>Archive</th>
            <th>Database type</th>
            <th>Server version</th>
            <th>Size</th>
            <th>SHA-256</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>
              <code>database.dump</code>
            </td>
            <td>{backup.database_type}</td>
            <td>{backup.database_server_version ?? 'Unavailable'}</td>
            <td>{formatBytes(backup.database_size_bytes)}</td>
            <td className="digest">{backup.database_sha256 ?? '—'}</td>
          </tr>
        </tbody>
      </table>

      <h2>Object inventory</h2>
      {manifestError && (
        <ErrorState message={`Manifest unavailable: ${manifestError}`} />
      )}
      {!manifest && !manifestError && (
        <EmptyState message="No manifest is stored for this backup, so it is not a complete recovery point." />
      )}
      {manifest && objects.length === 0 && (
        <EmptyState message="The manifest records no objects for this backup." />
      )}
      {manifest && objects.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>Source key</th>
              <th>Backup key</th>
              <th>Size</th>
              <th>Content type</th>
              <th>SHA-256</th>
            </tr>
          </thead>
          <tbody>
            {objects.map((item) => (
              <tr key={item.source_key}>
                <td>
                  <code>{item.source_key}</code>
                </td>
                <td>
                  <code>{item.backup_key}</code>
                </td>
                <td>{formatBytes(item.size_bytes)}</td>
                <td>{item.content_type ?? '—'}</td>
                <td className="digest">{item.sha256}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {manifest?.checksums && (
        <>
          <h2>Checksums</h2>
          <p className="page-sub">
            From <code>checksums.json</code>. Checksums establish integrity, not authenticity.
          </p>
          <table>
            <thead>
              <tr>
                <th>Artifact</th>
                <th>Size</th>
                <th>SHA-256</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>
                  <code>database.dump</code>
                </td>
                <td>
                  {formatBytes(
                    (manifest.checksums.database as { size_bytes?: number })?.size_bytes ?? null,
                  )}
                </td>
                <td className="digest">
                  {(manifest.checksums.database as { sha256?: string })?.sha256 ?? '—'}
                </td>
              </tr>
              {Object.entries(checksumObjects).map(([key, value]) => (
                <tr key={key}>
                  <td>
                    <code>{key}</code>
                  </td>
                  <td>{formatBytes(value.size_bytes)}</td>
                  <td className="digest">{value.sha256}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {manifest && (
        <>
          <h2>Manifest</h2>
          <p className="page-sub">
            Stored at <code>{manifest.manifest_location}</code>
          </p>
          <button type="button" onClick={() => setShowRawManifest((value) => !value)}>
            {showRawManifest ? 'Hide raw manifest.json' : 'Show raw manifest.json'}
          </button>
          {showRawManifest && (
            <pre className="code-block">{JSON.stringify(manifest.manifest, null, 2)}</pre>
          )}
        </>
      )}

      <BackupRiskPanel backupId={backupId} />

      {/* Verification history is kept separate from the prediction above:
          one is what a model expects, the other is what happened. */}
      <h2>Verification history</h2>
      {verifications.length === 0 ? (
        <EmptyState message="This backup has never been restore-tested. Start a verification from the Backups page." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Verification</th>
              <th>Status</th>
              <th>Checks</th>
              <th>Application recovered</th>
              <th>Recovery time</th>
              <th>Completed</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {verifications.map((run) => (
              <tr key={run.verification_id}>
                <td>
                  <code>{run.verification_id}</code>
                </td>
                <td>
                  <RunStatusBadge status={run.status} />
                  {run.failure_category && (
                    <div className="hint">{run.failure_category}</div>
                  )}
                </td>
                <td>
                  {run.checks_passed}/{run.checks_total} passed
                </td>
                <td>
                  {run.application_recovered === null
                    ? 'Not reached'
                    : run.application_recovered
                      ? 'Yes'
                      : 'No'}
                </td>
                <td>{formatDuration(run.recovery_time_seconds)}</td>
                <td>{formatTimestamp(run.completed_at)}</td>
                <td>
                  <Link to={`/verifications/${run.verification_id}`}>Report</Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Backup job logs</h2>
      {logs.length === 0 ? (
        <EmptyState message="No log entries recorded for this backup." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Severity</th>
              <th>Stage</th>
              <th>Message</th>
            </tr>
          </thead>
          <tbody>
            {logs.map((entry) => (
              <tr key={entry.id}>
                <td>{formatTimestamp(entry.created_at)}</td>
                <td className={entry.severity === 'ERROR' ? 'error-text' : undefined}>
                  {entry.severity}
                </td>
                <td>{entry.stage}</td>
                <td className="detail-cell">{entry.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
