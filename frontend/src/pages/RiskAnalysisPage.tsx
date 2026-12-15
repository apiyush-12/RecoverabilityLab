import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { getMLStatus, listBackups, listPredictions } from '../api/controlPlane'
import type { BackupListItem, MLStatus, Prediction, PredictionFeed } from '../api/types'
import { CategoryBars, ChartFrame, ProbabilityUncertaintyScatter } from '../components/charts'
import { formatTimestamp } from '../components/format'
import { RiskBadge, describeFlag, formatProbability, formatScore } from '../components/RiskBadge'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { Button } from '../components/ui/button'
import { PageHeader, Pill, Section, StatStrip } from '../components/ui/layout'
import { ReadinessBadge } from '../components/VerificationBadge'

export function RiskAnalysisPage() {
  const [status, setStatus] = useState<MLStatus | null>(null)
  const [feed, setFeed] = useState<PredictionFeed | null>(null)
  const [backups, setBackups] = useState<Record<string, BackupListItem>>({})
  const [selected, setSelected] = useState<Prediction | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [s, f] = await Promise.all([getMLStatus(), listPredictions()])
      setStatus(s)
      setFeed(f)
      const list = await listBackups().catch(() => [] as BackupListItem[])
      setBackups(Object.fromEntries(list.map((b) => [b.backup_id, b])))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const available = useMemo(
    () => (feed?.predictions ?? []).filter((p) => p.prediction_status === 'AVAILABLE' && p.failure_probability !== null),
    [feed],
  )

  if (loading && !status) return <Loading label="Loading risk analysis…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (!status) return <EmptyState message="Risk prediction status is unavailable." />

  const thresholds = status.risk_thresholds
  const scatter = available
    .filter((p) => p.uncertainty_score !== null)
    .map((p) => ({ probability: p.failure_probability as number, uncertainty: p.uncertainty_score as number, label: p.backup_id }))

  return (
    <div>
      <PageHeader
        title="AI risk analysis"
        description="Estimated probability that a backup would fail to restore, from metadata available before any restore. A prediction is not proof of recoverability and never changes a verification result."
        actions={<Button onClick={() => void load()}><RefreshCw className="size-3.5" /> Refresh</Button>}
      />

      {!status.prediction_available && (
        <p className="environment-note">
          MODEL_UNAVAILABLE — {status.empty_state_message} Manage models on the{' '}
          <Link to="/models">Model management</Link> page; generate data on{' '}
          <Link to="/research">Research and datasets</Link>.
        </p>
      )}

      <StatStrip
        items={[
          {
            label: 'Operational model',
            value: status.active_model ? `${status.active_model.model_name} ${status.active_model.model_version}` : 'none',
            tone: status.active_model ? 'ok' : 'warn',
          },
          { label: 'Feature schema', value: status.feature_schema_version },
          { label: 'Predictions recorded', value: status.prediction_count },
          { label: 'Usable in feed', value: available.length, hint: `of ${feed?.count ?? 0} most recent` },
          {
            label: 'Risk bands',
            value: <span className="text-sm">≥{formatProbability(thresholds.medium)} / {formatProbability(thresholds.high)} / {formatProbability(thresholds.critical)}</span>,
            hint: thresholds.provisional ? 'development defaults (provisional)' : 'from validation evidence',
          },
          { label: 'ML enabled', value: status.ml_enabled ? 'yes' : 'no' },
        ]}
      />

      {available.length > 0 ? (
        <div className="mb-4 grid gap-4 lg:grid-cols-2">
          <ChartFrame title="Predicted risk bands" caption={`${available.length} available predictions in the recent feed.`}>
            <CategoryBars
              data={[
                { name: 'Low', value: feed?.risk_distribution.LOW ?? 0, tone: 'ok' },
                { name: 'Medium', value: feed?.risk_distribution.MEDIUM ?? 0, tone: 'warn' },
                { name: 'High', value: feed?.risk_distribution.HIGH ?? 0, tone: 'bad' },
                { name: 'Critical', value: feed?.risk_distribution.CRITICAL ?? 0, tone: 'bad' },
              ]}
            />
          </ChartFrame>
          {scatter.length > 0 ? (
            <ChartFrame title="Probability against uncertainty" caption="Uncertainty is disagreement between group-resampled models, not a confidence interval.">
              <ProbabilityUncertaintyScatter points={scatter} />
            </ChartFrame>
          ) : (
            <Section title="Probability against uncertainty">
              <EmptyState message="The active model records no uncertainty estimate for these predictions." />
            </Section>
          )}
        </div>
      ) : (
        <Section title="Visualisations">
          <EmptyState message="Charts appear only when real, available predictions exist. None has been recorded." />
        </Section>
      )}

      <Section title="Recent predictions" description={feed?.note} flush>
        {!feed || feed.count === 0 ? (
          <div className="p-4"><EmptyState message="No prediction has been recorded yet." /></div>
        ) : (
          <table className="mb-0! border-0!">
            <thead>
              <tr>
                <th>Backup</th><th>Risk</th><th>Probability</th><th>Uncertainty</th><th>Input quality</th>
                <th>Prediction status</th><th>Model</th><th>Predicted</th><th>Actual verification</th>
              </tr>
            </thead>
            <tbody>
              {feed.predictions.map((p) => {
                const backup = backups[p.backup_id]
                return (
                  <tr key={p.prediction_id ?? `${p.backup_id}-${p.predicted_at}`}
                      className={selected?.prediction_id === p.prediction_id ? 'row-active' : undefined}>
                    <td>
                      <button data-ui="link" type="button" className="text-info hover:underline" onClick={() => setSelected(p)}>
                        <code>{p.backup_id}</code>
                      </button>
                    </td>
                    <td><RiskBadge level={p.risk_level} /></td>
                    <td>{formatProbability(p.failure_probability)}</td>
                    <td>{formatScore(p.uncertainty_score)}</td>
                    <td>{p.input_quality_flags.length ? <Pill tone="warn">{p.input_quality_flags.length} flag(s)</Pill> : '—'}</td>
                    <td>{p.prediction_status === 'AVAILABLE' ? <Pill tone="ok">AVAILABLE</Pill> : <Pill title={p.status_detail ?? ''}>{p.prediction_status}</Pill>}</td>
                    <td>{p.model_version ?? '—'}</td>
                    <td>{formatTimestamp(p.predicted_at)}</td>
                    <td>{backup ? <ReadinessBadge status={backup.verification_status} /> : '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </Section>

      {selected && (
        <Section title={`Prediction for ${selected.backup_id}`} description={<Link to={`/backups/${selected.backup_id}`}>Open backup detail</Link>}>
          {selected.failure_probability === null ? (
            <p className="m-0">No risk estimate: {selected.status_detail}</p>
          ) : (
            <dl className="detail-list mt-0!">
              <dt>Failure probability</dt><dd>{formatProbability(selected.failure_probability)} (<RiskBadge level={selected.risk_level} />)</dd>
              <dt>Uncertainty</dt><dd>{formatScore(selected.uncertainty_score)}</dd>
              <dt>Model</dt><dd>{selected.model_version} · schema {selected.feature_schema_version}</dd>
            </dl>
          )}
          <h3>Input-quality indicators</h3>
          {selected.input_quality_flags.length === 0 ? (
            <p className="hint">None raised.</p>
          ) : (
            <ul className="plain-list">{selected.input_quality_flags.map((flag) => <li key={flag}>{flag}: {describeFlag(flag)}</li>)}</ul>
          )}
          <h3>Risk indicators</h3>
          {selected.risk_indicators.length === 0 ? (
            <p className="hint">None recorded.</p>
          ) : (
            <ul className="plain-list">
              {selected.risk_indicators.map((indicator) => (
                <li key={indicator.feature}><code>{indicator.feature}</code> = {String(indicator.value)} — {indicator.description}</li>
              ))}
            </ul>
          )}
          {selected.uncertainty_note && <p className="hint">{selected.uncertainty_note}</p>}
        </Section>
      )}
    </div>
  )
}
