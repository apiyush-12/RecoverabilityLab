import type { Prediction, RiskLevel } from '../api/types'

/** Shown whenever no operational model exists. Wording fixed by the backend. */
export const NO_MODEL_MESSAGE =
  'No trained operational model is available. Generate a validated research ' +
  'dataset and train a model before enabling risk prediction.'

export function riskClass(level: RiskLevel): string {
  if (level === 'CRITICAL') return 'badge badge-danger'
  if (level === 'HIGH') return 'badge badge-danger'
  if (level === 'MEDIUM') return 'badge badge-warning'
  if (level === 'LOW') return 'badge badge-success'
  return 'badge badge-muted'
}

export function RiskBadge({ level }: { level: RiskLevel }) {
  return <span className={riskClass(level)}>{level}</span>
}

/** A probability, or an em dash. Never a placeholder number. */
export function formatProbability(value: number | null): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(1)}%`
}

export function formatScore(value: number | null): string {
  if (value === null || value === undefined) return '—'
  return value.toFixed(3)
}

const FLAG_LABELS: Record<string, string> = {
  UNSEEN_CATEGORY: 'A category value the model never saw during training',
  OUT_OF_RANGE: 'A measurement outside the range the model was trained on',
  MANY_MISSING: 'Most predictors are missing, so imputed values dominate',
  NO_HISTORY: 'No earlier backup or verification history for this workload',
}

export function describeFlag(flag: string): string {
  return FLAG_LABELS[flag] ?? flag
}

/**
 * The reason a prediction is unavailable. Rendered instead of a figure, so
 * an absent estimate is never mistaken for a low one.
 */
export function PredictionUnavailable({ prediction }: { prediction: Prediction }) {
  return (
    <div className="state state-empty">
      <p>
        <strong>No risk estimate.</strong> {prediction.status_detail ?? NO_MODEL_MESSAGE}
      </p>
      <p className="muted">Status: {prediction.prediction_status}</p>
    </div>
  )
}
