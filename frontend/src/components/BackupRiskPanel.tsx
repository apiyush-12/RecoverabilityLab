import { useCallback, useEffect, useState } from 'react'
import { getBackupPredictions, predictBackup } from '../api/controlPlane'
import type { BackupPredictions } from '../api/types'
import { formatTimestamp } from './format'
import {
  PredictionUnavailable,
  RiskBadge,
  describeFlag,
  formatProbability,
  formatScore,
} from './RiskBadge'
import { EmptyState, ErrorState, Loading } from './States'

/**
 * Predicted risk for one backup, shown separately from its verification
 * history. The separation is the point: a prediction says what a model
 * expects, a verification says what actually happened when the backup was
 * restored, and the two must never be read as the same statement.
 */
export function BackupRiskPanel({ backupId }: { backupId: string }) {
  const [data, setData] = useState<BackupPredictions | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setData(await getBackupPredictions(backupId))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [backupId])

  useEffect(() => {
    void load()
  }, [load])

  const runPrediction = async () => {
    setBusy(true)
    setError(null)
    try {
      await predictBackup(backupId)
      await load()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const latest = data?.latest ?? null

  return (
    <>
      <h2>Predicted restore-failure risk</h2>
      <p className="muted">
        An estimate from metadata captured before any restore was attempted. It
        does not change this backup's verification status, and a LOW estimate is
        not a successful verification.
      </p>

      <button type="button" onClick={() => void runPrediction()} disabled={busy}>
        {busy ? 'Predicting…' : 'Predict risk now'}
      </button>

      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {loading && !data && <Loading label="Loading risk…" />}

      {data && !latest && (
        <EmptyState message={data.empty_state_message ?? 'No prediction has been recorded.'} />
      )}

      {latest && latest.prediction_status !== 'AVAILABLE' && (
        <PredictionUnavailable prediction={latest} />
      )}

      {latest && latest.prediction_status === 'AVAILABLE' && (
        <>
          <dl className="detail-grid">
            <dt>Risk level</dt>
            <dd>
              <RiskBadge level={latest.risk_level} />
            </dd>
            <dt>Failure probability</dt>
            <dd>{formatProbability(latest.failure_probability)}</dd>
            <dt>Model disagreement</dt>
            <dd>{formatScore(latest.uncertainty_score)}</dd>
            <dt>Model</dt>
            <dd>
              {latest.model_version ?? '—'}{' '}
              <span className="muted">({latest.model_id ?? '—'})</span>
            </dd>
            <dt>Feature schema</dt>
            <dd>{latest.feature_schema_version ?? '—'}</dd>
            <dt>Predicted</dt>
            <dd>{formatTimestamp(latest.predicted_at)}</dd>
          </dl>

          {latest.uncertainty_note && <p className="muted">{latest.uncertainty_note}</p>}

          {latest.input_quality_flags.length > 0 && (
            <>
              <h3>Input quality</h3>
              <ul>
                {latest.input_quality_flags.map((flag) => (
                  <li key={flag}>{describeFlag(flag)}</li>
                ))}
              </ul>
            </>
          )}

          {latest.risk_indicators.length > 0 && (
            <>
              <h3>What the model saw</h3>
              <p className="muted">
                Observations about this backup's metadata, ordered by how much the
                model weighs each feature. Not a statement of cause.
              </p>
              <table>
                <thead>
                  <tr>
                    <th>Feature</th>
                    <th>Value</th>
                    <th>Note</th>
                  </tr>
                </thead>
                <tbody>
                  {latest.risk_indicators.map((indicator) => (
                    <tr key={`${indicator.kind}-${indicator.feature}`}>
                      <td>{indicator.feature}</td>
                      <td>{String(indicator.value ?? '—')}</td>
                      <td>{indicator.description}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </>
      )}

      {data && data.history.length > 1 && (
        <>
          <h3>Prediction history</h3>
          <table>
            <thead>
              <tr>
                <th>Predicted</th>
                <th>Risk</th>
                <th>Probability</th>
                <th>Uncertainty</th>
                <th>Model</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {data.history.map((prediction) => (
                <tr key={prediction.prediction_id ?? prediction.predicted_at ?? ''}>
                  <td>{formatTimestamp(prediction.predicted_at)}</td>
                  <td>
                    <RiskBadge level={prediction.risk_level} />
                  </td>
                  <td>{formatProbability(prediction.failure_probability)}</td>
                  <td>{formatScore(prediction.uncertainty_score)}</td>
                  <td>{prediction.model_version ?? '—'}</td>
                  <td>{prediction.prediction_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  )
}
