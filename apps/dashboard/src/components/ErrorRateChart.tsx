// Small SVG line chart: 5xx rate per minute, one line per revision. Points come straight
// from revision_metrics evidence as [minute relative to the alert, requests, errors].

// Theme tokens, so the chart follows light and dark (see index.css).
const PALETTE = [1, 2, 3, 4, 5].map((n) => `var(--color-chart-${n})`)

export interface Series {
  label: string
  points: [number, number, number][]
}

export function ErrorRateChart({
  series,
  title,
  threshold,
}: {
  series: Series[]
  title: string
  threshold?: number
}) {
  const W = 640
  const H = 180
  const pad = { l: 40, r: 12, t: 12, b: 26 }
  const all = series.flatMap((s) => s.points)
  if (all.length === 0) return null
  const xs = all.map((p) => p[0])
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs, minX + 1)
  const rate = (p: [number, number, number]) => (p[1] > 0 ? (p[2] / p[1]) * 100 : 0)
  const maxY = Math.max(5, Math.ceil(Math.max(...all.map(rate)) / 5) * 5)
  const x = (v: number) => pad.l + ((v - minX) / (maxX - minX)) * (W - pad.l - pad.r)
  const y = (v: number) => H - pad.b - (v / maxY) * (H - pad.t - pad.b)
  const ticksY = [0, maxY / 2, maxY]
  const ticksX = [minX, (minX + maxX) / 2, maxX]
  const summary = series
    .map((s) => {
      const req = s.points.reduce((a, p) => a + p[1], 0)
      const err = s.points.reduce((a, p) => a + p[2], 0)
      return `${s.label}: ${req ? ((err / req) * 100).toFixed(2) : '0.00'}% over ${s.points.length} minutes`
    })
    .join('; ')

  return (
    <figure className="space-y-2">
      <figcaption className="text-xs font-medium text-faint">{title}</figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`${title}. ${summary}`}>
        {ticksY.map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} stroke="var(--color-line)" />
            <text x={pad.l - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--color-faint)">
              {t}%
            </text>
          </g>
        ))}
        {ticksX.map((t) => (
          <text key={t} x={x(t)} y={H - 6} textAnchor="middle" fontSize="11" fill="var(--color-faint)">
            {Math.round(t)}m
          </text>
        ))}
        {minX < 0 && maxX > 0 && (
          <g>
            <line x1={x(0)} x2={x(0)} y1={pad.t} y2={H - pad.b} stroke="var(--color-muted)" strokeDasharray="3 3" />
            <text x={x(0) + 4} y={pad.t + 10} fontSize="11" fill="var(--color-muted)">alert</text>
          </g>
        )}
        {threshold !== undefined && threshold <= maxY && (
          <line x1={pad.l} x2={W - pad.r} y1={y(threshold)} y2={y(threshold)} stroke="var(--color-warn)" strokeDasharray="4 3" />
        )}
        {series.map((s, i) => (
          <polyline
            key={s.label}
            fill="none"
            stroke={PALETTE[i % PALETTE.length]}
            strokeWidth="2"
            strokeLinejoin="round"
            points={[...s.points].sort((a, b) => a[0] - b[0]).map((p) => `${x(p[0])},${y(rate(p))}`).join(' ')}
          />
        ))}
      </svg>
      {series.length > 1 && (
        <ul className="flex flex-wrap gap-4 text-xs text-muted">
          {series.map((s, i) => (
            <li key={s.label} className="flex items-center gap-1.5">
              <span className="h-0.5 w-4 rounded" style={{ background: PALETTE[i % PALETTE.length] }} aria-hidden />
              <span className="font-mono">{s.label}</span>
            </li>
          ))}
        </ul>
      )}
    </figure>
  )
}
