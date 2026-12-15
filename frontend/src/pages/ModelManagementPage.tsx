import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  activateModel,
  compareModels,
  deactivateModel,
  getMLStatus,
  getModel,
  getModelMetrics,
} from '../api/controlPlane'
import type { MLStatus, ModelComparison, ModelDetail, ModelMetrics, ModelSummary } from '../api/types'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { formatTimestamp } from '../components/format'
import { MetricsPanel } from '../components/MetricsPanel'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { Button } from '../components/ui/button'
import { PageHeader, Pill, Section } from '../components/ui/layout'

function metric(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : value.toFixed(3)
}

function OriginPill({ model }: { model: ModelSummary }) {
  return model.origin === 'RESEARCH' ? (
    <Pill tone="info">RESEARCH</Pill>
  ) : (
    <Pill tone="warn" title="Trained on a unit-test fixture. Never operational.">FIXTURE · test only</Pill>
  )
}

/**
 * The model registry. Activation is explicit here as in the API: nothing
 * becomes operational because it scored well, and a fixture model never can.
 */
export function ModelManagementPage() {
  const [status, setStatus] = useState<MLStatus | null>(null)
  const [comparison, setComparison] = useState<ModelComparison | null>(null)
  const [selected, setSelected] = useState('')
  const [detail, setDetail] = useState<ModelDetail | null>(null)
  const [metrics, setMetrics] = useState<ModelMetrics | null>(null)
  const [pending, setPending] = useState<{ action: 'activate' | 'deactivate'; model: ModelSummary } | null>(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [s, c] = await Promise.all([getMLStatus(), compareModels()])
      setStatus(s)
      setComparison(c)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!selected) {
      setDetail(null)
      setMetrics(null)
      return
    }
    let cancelled = false
    void Promise.all([getModel(selected), getModelMetrics(selected)])
      .then(([d, m]) => {
        if (!cancelled) {
          setDetail(d)
          setMetrics(m)
        }
      })
      .catch((err: Error) => !cancelled && setActionError(err.message))
    return () => {
      cancelled = true
    }
  }, [selected])

  const confirm = async () => {
    if (!pending) return
    setBusy(true)
    setActionError(null)
    try {
      if (pending.action === 'activate') await activateModel(pending.model.model_id)
      else await deactivateModel(pending.model.model_id)
      setPending(null)
      await load()
    } catch (err) {
      setActionError((err as Error).message)
      setPending(null)
    } finally {
      setBusy(false)
    }
  }

  if (loading && !status) return <Loading label="Loading model registry…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />

  const models = comparison?.models ?? []
  const calibration = (metrics?.calibration ?? {}) as Record<string, unknown>
  const crossFitted = calibration.cross_fitted as Record<string, unknown> | null | undefined

  return (
    <div>
      <PageHeader
        title="Model management"
        description="Registered restore-failure risk models, their provenance and their recorded evaluation. Training is a CLI operation inside the backend container; activation is a deliberate act."
        actions={<Button onClick={() => void load()}><RefreshCw className="size-3.5" /> Refresh</Button>}
      />

      {status && !status.prediction_available && (
        <p className="environment-note">
          No operational model is active. {status.empty_state_message} Datasets exported: {status.dataset_version_count}.
          Research models registered: {status.research_model_count}.
        </p>
      )}
      {actionError && <ErrorState message={actionError} />}

      <Section title="Registered models" description={comparison?.note} flush>
        {models.length === 0 ? (
          <div className="p-4">
            <EmptyState message="No model has been trained. Run `python -m app.ml.cli train --dataset-version <v>` inside the backend container after exporting a research dataset.">
              <p className="m-0 mt-1"><Link to="/research">Research and datasets</Link></p>
            </EmptyState>
          </div>
        ) : (
          <table className="mb-0! border-0!">
            <thead>
              <tr>
                <th>Model</th><th>Type</th><th>Origin</th><th>Dataset</th><th>Training rows</th>
                <th>Avg precision</th><th>Recall</th><th>Brier</th><th>Calibration</th><th>Status</th><th />
              </tr>
            </thead>
            <tbody>
              {models.map((model) => (
                <tr key={model.model_id} className={model.is_active ? 'row-active' : undefined}>
                  <td>
                    <button data-ui="link" type="button" className="text-info hover:underline" onClick={() => setSelected(model.model_id)}>
                      <code>{model.model_id}</code>
                    </button>
                    <div className="text-xs text-muted-foreground">{model.model_name} {model.model_version}</div>
                  </td>
                  <td>{model.model_type}</td>
                  <td><OriginPill model={model} /></td>
                  <td>{model.dataset_version ?? '—'}</td>
                  <td>{model.training_sample_count ?? '—'}<div className="text-xs text-muted-foreground">{model.positive_sample_count ?? 0} failures</div></td>
                  <td>{metric(model.headline_metrics.average_precision)}</td>
                  <td>{metric(model.headline_metrics.recall)}</td>
                  <td>{metric(model.headline_metrics.brier_score)}</td>
                  <td>{model.calibration_method ?? '—'}</td>
                  <td>{model.is_active ? <Pill tone="ok">ACTIVE</Pill> : <Pill>{model.status}</Pill>}</td>
                  <td>
                    {model.is_active ? (
                      <Button size="sm" onClick={() => setPending({ action: 'deactivate', model })}>Deactivate</Button>
                    ) : (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={!model.activatable}
                        title={model.activatable ? 'Make this the operational model' : 'A fixture model, or one built under a different feature schema, cannot be activated'}
                        onClick={() => setPending({ action: 'activate', model })}
                      >
                        Activate
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      {detail && metrics && (
        <Section title={`Model ${detail.model_id}`} description={`${detail.model_name} ${detail.model_version} · ${detail.model_type}`}>
          {detail.origin === 'FIXTURE' && (
            <p className="environment-note">This model was trained on a unit-test fixture. Its metrics are not research results and it can never be activated.</p>
          )}
          <dl className="detail-list mt-0!">
            <dt>Dataset</dt><dd>{detail.dataset_version ?? '—'} (checksum {detail.dataset_checksum ? detail.dataset_checksum.slice(0, 12) : '—'})</dd>
            <dt>Feature schema</dt><dd>{detail.feature_schema_version} {detail.schema_compatible ? '' : '(incompatible with this build)'}</dd>
            <dt>Samples</dt><dd>{detail.training_sample_count} train · {detail.validation_sample_count ?? '—'} validation · {detail.test_sample_count ?? '—'} test · {detail.training_group_count ?? '—'} groups</dd>
            <dt>Calibration</dt><dd>{detail.calibration_method}</dd>
            <dt>Uncertainty</dt><dd>{detail.uncertainty_method} — model disagreement under group resampling, not a confidence interval</dd>
            <dt>Random seed</dt><dd>{detail.random_seed ?? '—'}</dd>
            <dt>Created / activated</dt><dd>{formatTimestamp(detail.created_at)} / {formatTimestamp(detail.activated_at)}</dd>
            <dt>Selection</dt><dd>{detail.selection_rationale ?? '—'}</dd>
          </dl>
          <p className="hint">{metrics.interpretation_note}</p>
          <div className="grid gap-3 xl:grid-cols-2">
            <MetricsPanel title="Validation (optimistic: chose and calibrated the model)" metrics={metrics.validation_metrics} />
            <MetricsPanel title="Held-out test (read once)" metrics={metrics.test_metrics} />
          </div>
          <h3>Calibration quality</h3>
          {crossFitted ? (
            <p className="hint">
              Grouped out-of-fold estimate on validation ({String(crossFitted.folds)} folds over {String(crossFitted.groups)} groups):
              Brier {metric(crossFitted.brier_score as number)}, ECE {metric(crossFitted.expected_calibration_error as number)}.
              The in-sample calibrated figures are not independent; the test split is the final estimate.
            </p>
          ) : (
            <p className="hint">No grouped out-of-fold calibration estimate was recorded (too few validation groups, calibration not applied, or a model trained before Phase 7).</p>
          )}
          <details>
            <summary>Training configuration</summary>
            <pre className="code-block">{JSON.stringify(detail.training_configuration, null, 2)}</pre>
          </details>
          <details>
            <summary>Software versions</summary>
            <pre className="code-block">{JSON.stringify(detail.software_versions, null, 2)}</pre>
          </details>
        </Section>
      )}

      {pending && (
        <ConfirmDialog
          title={pending.action === 'activate' ? `Activate ${pending.model.model_id}?` : `Deactivate ${pending.model.model_id}?`}
          message={
            pending.action === 'activate'
              ? 'This model will produce every new risk prediction and can rank verification plans. Review its held-out test metrics against the baselines first. Its predictions never change a verification status.'
              : 'Predictions will report MODEL_UNAVAILABLE and model-based plans will fall back to a non-ML strategy.'
          }
          confirmLabel={pending.action === 'activate' ? 'Activate' : 'Deactivate'}
          busy={busy}
          onConfirm={() => void confirm()}
          onCancel={() => setPending(null)}
        />
      )}
    </div>
  )
}
