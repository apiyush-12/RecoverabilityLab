import type { ReactElement, ReactNode } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from 'recharts'

// Chart colours are the design tokens, so both themes stay consistent.
export const CHART_COLORS = [
  'var(--chart-1)',
  'var(--chart-2)',
  'var(--chart-3)',
  'var(--chart-4)',
  'var(--chart-5)',
  'var(--muted-foreground)',
]
export const TONE_COLOR: Record<string, string> = {
  ok: 'var(--ok)',
  warn: 'var(--warn)',
  bad: 'var(--bad)',
  info: 'var(--info)',
  muted: 'var(--muted-foreground)',
}

const AXIS = { stroke: 'var(--muted-foreground)', fontSize: 11 }
const TOOLTIP_STYLE = {
  background: 'var(--surface)',
  border: '1px solid var(--border)',
  borderRadius: 4,
  fontSize: 12,
  color: 'var(--foreground)',
}

export function ChartFrame({
  title,
  caption,
  height = 220,
  children,
}: {
  title: string
  caption?: ReactNode
  height?: number
  children: ReactElement
}) {
  return (
    <figure className="m-0 rounded-md border border-border bg-surface p-3">
      <figcaption className="mb-2">
        <div className="text-sm font-semibold">{title}</div>
        {caption && <div className="text-xs text-muted-foreground">{caption}</div>}
      </figcaption>
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          {children}
        </ResponsiveContainer>
      </div>
    </figure>
  )
}

export interface CategoryDatum {
  name: string
  value: number
  tone?: string
}

/** Horizontal-axis category counts, coloured by status meaning. */
export function CategoryBars({
  data,
  unit = '',
}: {
  data: CategoryDatum[]
  unit?: string
}) {
  return (
    <BarChart data={data} margin={{ top: 4, right: 8, bottom: 4, left: -16 }}>
      <CartesianGrid stroke="var(--border)" vertical={false} />
      <XAxis dataKey="name" tick={AXIS} tickLine={false} axisLine={false} interval={0} />
      <YAxis allowDecimals={false} tick={AXIS} tickLine={false} axisLine={false} unit={unit} />
      <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: 'var(--surface-3)' }} />
      <Bar dataKey="value" name="Count" radius={[2, 2, 0, 0]}>
        {data.map((entry, index) => (
          <Cell
            key={entry.name}
            fill={entry.tone ? TONE_COLOR[entry.tone] : CHART_COLORS[index % CHART_COLORS.length]}
          />
        ))}
      </Bar>
    </BarChart>
  )
}

/** Stacked daily series, e.g. backups created per day by outcome. */
export function StackedDaily({
  data,
  series,
}: {
  data: Array<Record<string, string | number>>
  series: { key: string; label: string; tone: string }[]
}) {
  return (
    <BarChart data={data} margin={{ top: 4, right: 8, bottom: 4, left: -16 }}>
      <CartesianGrid stroke="var(--border)" vertical={false} />
      <XAxis dataKey="day" tick={AXIS} tickLine={false} axisLine={false} />
      <YAxis allowDecimals={false} tick={AXIS} tickLine={false} axisLine={false} />
      <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ fill: 'var(--surface-3)' }} />
      <Legend wrapperStyle={{ fontSize: 11 }} />
      {series.map((s) => (
        <Bar key={s.key} dataKey={s.key} name={s.label} stackId="a" fill={TONE_COLOR[s.tone]} />
      ))}
    </BarChart>
  )
}

/** One line per series across a numeric x axis (for example budget fraction). */
export function MultiLine({
  data,
  xKey,
  series,
  xLabel,
  yLabel,
  yDomain,
}: {
  data: Array<Record<string, number | string | null>>
  xKey: string
  series: string[]
  xLabel: string
  yLabel: string
  yDomain?: [number, number]
}) {
  return (
    <LineChart data={data} margin={{ top: 4, right: 12, bottom: 16, left: -8 }}>
      <CartesianGrid stroke="var(--border)" />
      <XAxis dataKey={xKey} tick={AXIS} label={{ value: xLabel, position: 'insideBottom', offset: -8, ...AXIS }} />
      <YAxis tick={AXIS} domain={yDomain} label={{ value: yLabel, angle: -90, position: 'insideLeft', offset: 18, ...AXIS }} />
      <Tooltip contentStyle={TOOLTIP_STYLE} />
      <Legend wrapperStyle={{ fontSize: 11 }} verticalAlign="top" />
      {series.map((name, index) => (
        <Line key={name} type="monotone" dataKey={name} stroke={CHART_COLORS[index % CHART_COLORS.length]}
              dot={{ r: 3 }} connectNulls={false} />
      ))}
    </LineChart>
  )
}

/** Probability against uncertainty for real predictions only. */
export function ProbabilityUncertaintyScatter({
  points,
}: {
  points: { probability: number; uncertainty: number; label: string }[]
}) {
  return (
    <ScatterChart margin={{ top: 4, right: 12, bottom: 16, left: -8 }}>
      <CartesianGrid stroke="var(--border)" />
      <XAxis type="number" dataKey="probability" domain={[0, 1]} tick={AXIS} name="Failure probability"
             label={{ value: 'Failure probability', position: 'insideBottom', offset: -8, ...AXIS }} />
      <YAxis type="number" dataKey="uncertainty" domain={[0, 1]} tick={AXIS} name="Uncertainty"
             label={{ value: 'Uncertainty', angle: -90, position: 'insideLeft', offset: 18, ...AXIS }} />
      <ZAxis range={[40, 40]} />
      <Tooltip contentStyle={TOOLTIP_STYLE} cursor={{ strokeDasharray: '3 3' }} />
      <Scatter data={points} fill="var(--chart-1)" name="Backups" />
    </ScatterChart>
  )
}

/** Reliability diagram: mean predicted probability against observed rate. */
export function CalibrationCurve({
  points,
}: {
  points: { predicted: number; observed: number }[]
}) {
  const diagonal = [
    { predicted: 0, observed: 0 },
    { predicted: 1, observed: 1 },
  ]
  return (
    <ScatterChart margin={{ top: 4, right: 12, bottom: 16, left: -8 }}>
      <CartesianGrid stroke="var(--border)" />
      <XAxis type="number" dataKey="predicted" domain={[0, 1]} tick={AXIS}
             label={{ value: 'Mean predicted probability', position: 'insideBottom', offset: -8, ...AXIS }} />
      <YAxis type="number" dataKey="observed" domain={[0, 1]} tick={AXIS}
             label={{ value: 'Observed failure rate', angle: -90, position: 'insideLeft', offset: 18, ...AXIS }} />
      <Tooltip contentStyle={TOOLTIP_STYLE} />
      <Scatter data={diagonal} line={{ stroke: 'var(--muted-foreground)', strokeDasharray: '4 4' }}
               fill="transparent" name="Perfect calibration" />
      <Scatter data={points} line={{ stroke: 'var(--chart-1)' }} fill="var(--chart-1)" name="Model" />
    </ScatterChart>
  )
}
