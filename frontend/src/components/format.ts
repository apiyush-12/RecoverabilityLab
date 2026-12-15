// Small shared formatters. Values are always real API data.

export function formatBytes(value: number | null | undefined): string {
  if (value == null) return '—'
  if (value === 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  const exponent = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1)
  const scaled = value / 1024 ** exponent
  return `${scaled.toFixed(exponent === 0 ? 0 : 1)} ${units[exponent]}`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  const minutes = Math.floor(seconds / 60)
  return `${minutes}m ${Math.round(seconds % 60)}s`
}

export function formatTimestamp(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toISOString().replace('T', ' ').slice(0, 19) + ' UTC'
}

export function formatDelta(value: number | null | undefined, unit = ''): string {
  // null genuinely means "no previous backup to compare against".
  if (value == null) return 'No previous backup'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value}${unit}`
}
