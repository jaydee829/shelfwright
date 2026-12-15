import { PolarAngleAxis, PolarGrid, PolarRadiusAxis, Radar, RadarChart, ResponsiveContainer } from 'recharts'
import type { StyleAxis, StyleRadar as RadarData } from '../api/client'
import { AXIS_LABEL, drawnAxes, hasShape, type MarkerShape, OVERLAY_STYLES, type RadarOverlay } from './radarSeries'
import './StyleRadar.css'

export function Marker({ shape, cx, cy, r = 3.5 }: { shape: MarkerShape; cx: number; cy: number; r?: number }) {
  if (shape === 'square') return <rect x={cx - r} y={cy - r} width={r * 2} height={r * 2} fill="currentColor" />
  if (shape === 'triangle') {
    const h = r * 1.25
    return <polygon points={`${cx},${cy - h} ${cx + h},${cy + h * 0.8} ${cx - h},${cy + h * 0.8}`} fill="currentColor" />
  }
  return <circle cx={cx} cy={cy} r={r} fill="currentColor" />
}

function describe(label: string, scores: RadarData, axes: StyleAxis[]) {
  return `${label}: ` + axes.map((a) => `${AXIS_LABEL[a]} ${Math.round((scores[a] ?? 0) * 100)}%`).join(', ')
}

export default function StyleRadar({
  radar,
  overlays = [],
  showReader = true,
}: {
  radar?: RadarData
  overlays?: RadarOverlay[]
  showReader?: boolean
}) {
  const axes = drawnAxes(radar)

  if (!radar || !hasShape(radar)) {
    return <p className="radar-empty muted">Gathering your style… read a few more books and your shape will appear.</p>
  }

  const points = axes.map((a) => {
    const point: Record<string, string | number | null> = { axis: AXIS_LABEL[a], reader: radar[a] }
    for (const o of overlays) point[o.key] = o.scores[a]
    return point
  })

  const parts = [
    ...(showReader ? [describe('Your reading', radar, axes)] : []),
    ...overlays.map((o) => describe(o.label, o.scores, axes)),
  ]
  const summary = 'Style radar, the shape of your reading. ' + parts.join('. ')

  return (
    <div className="style-radar" role="img" aria-label={summary}>
      <ResponsiveContainer width="100%" height={280}>
        <RadarChart data={points} outerRadius="72%">
          <PolarGrid className="radar-grid" />
          <PolarAngleAxis dataKey="axis" className="radar-axis" tick={{ fontSize: 12 }} />
          {/* One fixed 0-1 domain, so every series is drawn against the same bounds. */}
          <PolarRadiusAxis domain={[0, 1]} tick={false} axisLine={false} />
          {showReader && (
            <Radar className="radar-shape" dataKey="reader" fillOpacity={0.3} isAnimationActive={false} />
          )}
          {overlays.map((o) => {
            const style = OVERLAY_STYLES[o.slot]
            return (
              <Radar
                key={o.key}
                className={`radar-overlay ${style.className}`}
                dataKey={o.key}
                fill="none"
                stroke="currentColor"
                strokeWidth={2}
                strokeDasharray={style.dash}
                dot={(p: { cx?: number; cy?: number; index?: number }) => (
                  // Recharts draws dots outside the element that carries the series class.
                  <g key={`${o.key}-${p.index}`} className={style.className}>
                    <Marker shape={style.marker} cx={p.cx ?? 0} cy={p.cy ?? 0} />
                  </g>
                )}
                isAnimationActive={false}
              />
            )
          })}
        </RadarChart>
      </ResponsiveContainer>
    </div>
  )
}
