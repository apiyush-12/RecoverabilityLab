import { CalibrationCurve, ChartFrame } from './charts'

type Metrics = Record<string, unknown>

function num(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(3) : '—'
}

function group(metrics: Metrics, key: string): Metrics {
  const value = metrics[key]
  return value && typeof value === 'object' ? (value as Metrics) : {}
}

/**
 * One partition's stored evaluation metrics, exactly as the training run
 * recorded them. Undefined metrics stay '—'; nothing is recomputed here.
 */
export function MetricsPanel({ title, metrics }: { title: string; metrics: Metrics | null | undefined }) {
  if (!metrics || Object.keys(metrics).length === 0) {
    return (
      <div className="rounded-md border border-border bg-surface p-3 text-sm text-muted-foreground">
        {title}: no metrics recorded for this partition.
      </div>
    )
  }
  const classification = group(metrics, 'classification')
  const ranking = group(metrics, 'ranking')
  const calibration = group(metrics, 'calibration')
  const confusion = group(metrics, 'confusion_matrix')
  const curve = Array.isArray(calibration.curve) ? (calibration.curve as Metrics[]) : []

  const rows: [string, unknown][] = [
    ['Precision', classification.precision],
    ['Recall', classification.recall],
    ['F1 score', classification.f1],
    ['Balanced accuracy', classification.balanced_accuracy],
    ['ROC-AUC', ranking.roc_auc],
    ['Average precision', ranking.average_precision],
    ['Brier score', calibration.brier_score],
    ['Log loss', calibration.log_loss],
    ['Expected calibration error', calibration.expected_calibration_error],
  ]

  return (
    <div className="rounded-md border border-border bg-surface p-3">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <div className="text-sm font-semibold">{title}</div>
        <div className="text-xs text-muted-foreground">
          {String(metrics.sample_count ?? '—')} samples, {String(metrics.positive_count ?? '—')} confirmed failures
        </div>
      </div>
      <div className="grid gap-3 lg:grid-cols-[1fr_auto]">
        <table className="mb-0!">
          <tbody>
            {rows.map(([label, value]) => (
              <tr key={label}>
                <td className="text-muted-foreground">{label}</td>
                <td className="text-right tabular-nums">{num(value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div>
          <div className="mb-1 text-xs uppercase tracking-wide text-muted-foreground">Confusion matrix</div>
          <table className="mb-0! w-auto! text-center">
            <thead>
              <tr><th /><th>Pred. recoverable</th><th>Pred. failure</th></tr>
            </thead>
            <tbody>
              <tr>
                <th>Actual recoverable</th>
                <td>{String(confusion.true_negative ?? '—')}</td>
                <td>{String(confusion.false_positive ?? '—')}</td>
              </tr>
              <tr>
                <th>Actual failure</th>
                <td>{String(confusion.false_negative ?? '—')}</td>
                <td>{String(confusion.true_positive ?? '—')}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      {curve.length > 0 && (
        <div className="mt-3">
          <ChartFrame title="Reliability diagram" caption="Empty probability bins are omitted, not zero-filled." height={200}>
            <CalibrationCurve
              points={curve.map((point) => ({
                predicted: Number(point.mean_predicted),
                observed: Number(point.observed_rate),
              }))}
            />
          </ChartFrame>
        </div>
      )}
    </div>
  )
}
