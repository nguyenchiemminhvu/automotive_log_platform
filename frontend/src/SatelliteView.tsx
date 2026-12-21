import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Download, RotateCcw } from 'lucide-react'
import { downloadBlob, svgToPng } from './download'
import { RoutePlayback } from './RoutePlayback'
import { usePlaybackControl } from './playback'
import {
  AZIMUTH_SPOKES, DOP_COLORS, DOP_METRICS, ELEVATION_MAX_DEG, ELEVATION_RINGS,
  TRAIL_BASE_OPACITY, TRAIL_EPOCHS, TRAIL_MIN_OPACITY,
  constellationColor, dopTone, epochTimeLabel, polarPoint, satelliteRadius, satelliteTheme, textColorFor,
} from './satellite'
import type { SatelliteObservation, SatelliteResponse } from './types'

export interface SatelliteViewProps {
  data: SatelliteResponse
  dark: boolean
  onCursor: (time: number | null) => void
  playhead?: number | null
  onPlayhead?: (time: number | null) => void
}

const STAGE_PADDING = 36
const HOVER_RING_WIDTH = 3
const AXIS_LABEL_GAP = 15

function satelliteKey(satellite: SatelliteObservation) {
  return `${satellite.constellation}\u0000${String(satellite.sv_id)}`
}

function numberText(value: number | null | undefined, digits = 1, suffix = '') {
  return value != null && Number.isFinite(value) ? `${value.toFixed(digits)}${suffix}` : 'N/A'
}

export function SatelliteView({ data, dark, onCursor, playhead, onPlayhead }: SatelliteViewProps) {
  const playbackId = useId()
  const playback = usePlaybackControl(playbackId)
  const stopPlayback = useRef(playback.stop)
  const ownerRef = useRef(playback.owner)
  stopPlayback.current = playback.stop
  ownerRef.current = playback.owner

  const epochs = data.epochs
  const hasEpochs = epochs.length > 0
  const last = Math.max(0, epochs.length - 1)
  const [index, setIndex] = useState(0)
  const [hidden, setHidden] = useState<Set<string>>(() => new Set<string>())
  const [hovered, setHovered] = useState<string | null>(null)
  const [trailsOn, setTrailsOn] = useState(true)
  const [exportError, setExportError] = useState('')
  const [size, setSize] = useState<[number, number]>([0, 0])
  const stageRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)

  const safeIndex = Math.min(index, last)
  const current = epochs[safeIndex]

  useLayoutEffect(() => {
    if (ownerRef.current === playbackId) stopPlayback.current()
    setIndex(0)
    setHovered(null)
    setHidden(new Set<string>())
  }, [data, playbackId])

  useLayoutEffect(() => {
    const element = stageRef.current
    if (!element) return
    const update = () => {
      const width = element.clientWidth, height = element.clientHeight
      setSize(prev => (prev[0] === width && prev[1] === height ? prev : [width, height]))
    }
    update()
    const observer = new ResizeObserver(update)
    observer.observe(element)
    return () => observer.disconnect()
  }, [hasEpochs])

  // Follow the shared playback clock: select the last epoch at or before it.
  // Transient cursor hovers from other windows must not move this chart.
  useLayoutEffect(() => {
    if (playhead == null || !epochs.length) return
    const currentTime = epochs[Math.min(index, epochs.length - 1)]?.timestamp
    if (currentTime != null && Math.abs(currentTime - playhead) <= 1e-9) return
    let target = -1, best = -Infinity
    for (let i = 0; i < epochs.length; i++) {
      const time = epochs[i].timestamp
      if (time == null || time > playhead + 1e-9) continue
      if (time >= best) { target = i; best = time }
    }
    if (target >= 0 && target !== index) setIndex(target)
  }, [playhead, epochs, index])

  const visibleSatellites = useMemo(
    () => (current?.satellites ?? []).filter(satellite =>
      !hidden.has(satellite.constellation)
      && satellite.elevation_deg != null && satellite.azimuth_deg != null
      && Number.isFinite(satellite.elevation_deg) && Number.isFinite(satellite.azimuth_deg)),
    [current, hidden],
  )

  if (!current || !hasEpochs) {
    return <div className="plot-empty" role="status">
      No satellite sky positions were found. For NMEA logs, look for GSV sentences with elevation and azimuth; for other logs, map the satellite columns.
    </div>
  }

  const [width, height] = size
  const centerX = width / 2, centerY = height / 2
  const radius = Math.max(24, Math.min(width, height) / 2 - STAGE_PADDING)
  const theme = satelliteTheme(dark)

  const markers = visibleSatellites.map(satellite => {
    const point = polarPoint(centerX, centerY, radius, satellite.elevation_deg!, satellite.azimuth_deg!)
    return {
      satellite,
      key: satelliteKey(satellite),
      color: constellationColor(satellite.constellation),
      x: point.x, y: point.y,
      markerRadius: satelliteRadius(satellite.cn0_dbhz),
    }
  })
  // Hollow markers first; solid (used-in-fix) markers on top.
  const ordered = [...markers].sort((a, b) =>
    Number(a.satellite.used_in_fix) - Number(b.satellite.used_in_fix) || a.markerRadius - b.markerRadius)
  const hoveredMarker = markers.find(marker => marker.key === hovered)

  const trailSegments: Array<{ id: string; color: string; opacity: number; x1: number; y1: number; x2: number; y2: number }> = []
  if (trailsOn) {
    for (const marker of markers) {
      const points = [{ x: marker.x, y: marker.y }]
      for (let lag = 1; lag <= TRAIL_EPOCHS; lag++) {
        const previous = epochs[safeIndex - lag]
        if (!previous) break
        const match = previous.satellites.find(satellite =>
          satellite.constellation === marker.satellite.constellation
          && String(satellite.sv_id) === String(marker.satellite.sv_id))
        if (!match || match.elevation_deg == null || match.azimuth_deg == null
          || !Number.isFinite(match.elevation_deg) || !Number.isFinite(match.azimuth_deg)) break
        points.push(polarPoint(centerX, centerY, radius, match.elevation_deg, match.azimuth_deg))
      }
      for (let step = 1; step < points.length; step++) {
        const opacity = Math.max(TRAIL_MIN_OPACITY, TRAIL_BASE_OPACITY * (1 - (step - 1) / TRAIL_EPOCHS))
        trailSegments.push({
          id: `${marker.key}-${step}`, color: marker.color, opacity,
          x1: points[step - 1].x, y1: points[step - 1].y, x2: points[step].x, y2: points[step].y,
        })
      }
    }
  }

  const usedCount = current.satellites.filter(satellite => satellite.used_in_fix).length
  const incompleteCount = current.satellites.filter(satellite =>
    satellite.elevation_deg == null || satellite.azimuth_deg == null || satellite.cn0_dbhz == null).length
  const timestampLabel = epochTimeLabel(current.timestamp, safeIndex)
  const details = [
    timestampLabel,
    `${usedCount} used / ${current.satellites.length} tracked`,
    incompleteCount ? `${incompleteCount} incomplete` : '',
    current.complete ? '' : 'partial GSV',
    current.fix_flags ? '' : 'tracked-only DOP',
  ].filter(Boolean).join(' · ')
  const hint = `${details} · Drag the timeline or press Play to animate satellite motion`

  const dopMetrics = DOP_METRICS.map(({ key, label }) => ({ key, label, value: current.dop?.[key] ?? null }))
  const dopUnavailable = dopMetrics.every(metric => metric.value == null)
  const dopAria = dopUnavailable
    ? 'DOP: N/A'
    : `DOP: ${dopMetrics.map(metric => `${metric.label} ${numberText(metric.value, 2)}`).join(', ')}`

  function selectPoint(next: number) {
    const target = epochs[next]
    if (!target) return
    setIndex(next)
    setHovered(null)
    onCursor(target.timestamp)
    // Emit null too so a stale shared playhead cannot pull this chart back.
    onPlayhead?.(target.timestamp)
  }

  function toggleConstellation(name: string) {
    setHidden(previous => {
      const next = new Set(previous)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  function reset() {
    playback.stop()
    setHidden(new Set<string>())
    setTrailsOn(true)
    setHovered(null)
    setExportError('')
    selectPoint(0)
  }

  async function save(extension: 'svg' | 'png') {
    const svg = svgRef.current
    if (!svg) return
    setExportError('')
    const markup = new XMLSerializer().serializeToString(svg)
    const blob = new Blob([markup], { type: 'image/svg+xml;charset=utf-8' })
    if (extension === 'svg') {
      downloadBlob(blob, 'trace-satellite.svg')
      return
    }
    try {
      const png = await svgToPng(blob, Math.max(1, width), Math.max(1, height))
      downloadBlob(png, 'trace-satellite.png')
    } catch (reason) {
      setExportError(reason instanceof Error ? reason.message : 'Could not export this plot.')
    }
  }

  return <div className="trace-plot">
    <div className="plot-tools">
      <span title={exportError || hint} role={exportError ? 'alert' : undefined}>{exportError || details}</span>
      <button type="button" title="Show faded trails for recent epochs" aria-pressed={trailsOn}
        onClick={() => setTrailsOn(value => !value)}>Trails</button>
      <button type="button" title="Reset epoch, legend and trails" aria-label="Reset satellite view" onClick={reset}>
        <RotateCcw size={14} />
      </button>
      <button type="button" title="Download SVG" onClick={() => save('svg')}><Download size={13} />SVG</button>
      <button type="button" title="Download PNG" onClick={() => save('png')}>PNG</button>
    </div>
    <div ref={stageRef} className="plot-stage satellite-stage">
      <svg
        ref={svgRef}
        xmlns="http://www.w3.org/2000/svg"
        className="satellite-svg"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`GNSS satellite sky view. ${epochs.length} epochs; azimuth 0 degrees is north, 90 east, elevation 90 degrees is the centre. ${details}`}
      >
        <rect width={width} height={height} fill={theme.panel} />
        <g aria-hidden="true">
          {ELEVATION_RINGS.map(elevation => {
            const ringRadius = radius * (1 - elevation / ELEVATION_MAX_DEG)
            return <circle key={`ring-${elevation}`} cx={centerX} cy={centerY} r={ringRadius}
              fill="none" stroke={elevation === 0 ? theme.gridStrong : theme.grid}
              strokeWidth={elevation === 0 ? 1.2 : 0.8} />
          })}
          {AZIMUTH_SPOKES.map(({ deg }) => {
            const radians = deg * Math.PI / 180
            return <line key={`spoke-${deg}`} x1={centerX} y1={centerY}
              x2={centerX + radius * Math.sin(radians)} y2={centerY - radius * Math.cos(radians)}
              stroke={theme.grid} strokeWidth={0.8} />
          })}
          {ELEVATION_RINGS.map(elevation => {
            const ringRadius = radius * (1 - elevation / ELEVATION_MAX_DEG)
            return <text key={`elevation-${elevation}`} x={centerX + 4} y={centerY - ringRadius + 11}
              fontSize={9} fill={theme.muted} pointerEvents="none">{elevation}°</text>
          })}
          <text x={centerX + 4} y={centerY + 11} fontSize={9} fill={theme.muted} pointerEvents="none">90°</text>
          {AZIMUTH_SPOKES.map(({ deg, label }) => {
            const radians = deg * Math.PI / 180
            const labelRadius = radius + AXIS_LABEL_GAP
            const x = centerX + labelRadius * Math.sin(radians)
            const y = centerY - labelRadius * Math.cos(radians) + 3
            const anchor = Math.abs(x - centerX) < 2 ? 'middle' : x > centerX ? 'start' : 'end'
            return <text key={`azimuth-${deg}`} x={x} y={y} textAnchor={anchor}
              fontSize={10} fontWeight={600} fill={theme.muted} pointerEvents="none">{label}</text>
          })}
        </g>
        {trailSegments.length > 0 && <g aria-hidden="true">
          {trailSegments.map(segment => <line key={segment.id}
            x1={segment.x1} y1={segment.y1} x2={segment.x2} y2={segment.y2}
            stroke={segment.color} strokeWidth={1.6} strokeLinecap="round"
            opacity={segment.opacity} pointerEvents="none" />)}
        </g>}
        {ordered.map(marker => {
          const { satellite, color, x, y, markerRadius, key } = marker
          const solid = satellite.used_in_fix
          return <g key={key}
            onPointerEnter={() => setHovered(key)}
            onPointerLeave={() => setHovered(previous => (previous === key ? null : previous))}>
            <circle cx={x} cy={y} r={markerRadius}
              fill={solid ? color : 'none'}
              stroke={solid ? (dark ? 'rgba(255,255,255,0.85)' : 'rgba(13,25,40,0.78)') : color}
              strokeWidth={solid ? 1.2 : 1.8}
              pointerEvents="all" />
            <text x={x} y={y} textAnchor="middle" dominantBaseline="central"
              fontSize={Math.max(7, Math.min(11, markerRadius * 0.95))} fontWeight={700}
              fill={solid ? textColorFor(color) : color} pointerEvents="none">{satellite.sv_id}</text>
          </g>
        })}
        {hoveredMarker && <circle cx={hoveredMarker.x} cy={hoveredMarker.y} r={hoveredMarker.markerRadius + HOVER_RING_WIDTH}
          fill="none" stroke={theme.text} strokeWidth={1} strokeDasharray="3 2" pointerEvents="none" />}
      </svg>

      <div className="satellite-legend" role="group" aria-label="Constellations">
        {data.constellations.map(name => {
          const active = !hidden.has(name)
          const color = constellationColor(name)
          return <button key={name} type="button" className={active ? 'active' : ''} aria-pressed={active}
            title={`${active ? 'Hide' : 'Show'} ${name} satellites`} onClick={() => toggleConstellation(name)}>
            <i style={{ backgroundColor: color }} />{name}
          </button>
        })}
      </div>

      <div className={`satellite-dop${dopUnavailable ? ' unavailable' : ''}`} role="status" aria-label={dopAria} title={dopAria}>
        <span className="satellite-dop-title">DOP</span>
        {dopUnavailable ? <b style={{ color: DOP_COLORS.na }}>N/A</b> : dopMetrics.map(metric => (
          <span key={metric.key} className="satellite-dop-metric">
            <em>{metric.label}</em>
            <b style={{ color: DOP_COLORS[dopTone(metric.value)] }}>{numberText(metric.value, 2)}</b>
          </span>
        ))}
        {current.dop_source && <small>{current.dop_source === 'reported' ? 'reported' : 'computed'}</small>}
      </div>

      {hoveredMarker && <div className="satellite-tip"
        style={{
          left: Math.max(8, Math.min(Math.max(8, width - 200), hoveredMarker.x + 14)),
          top: Math.max(8, Math.min(Math.max(8, height - 150), hoveredMarker.y - 24)),
        }}>
        <strong style={{ color: hoveredMarker.color }}>
          {hoveredMarker.satellite.constellation} · SV {hoveredMarker.satellite.sv_id}
        </strong>
        <div><span>Elevation</span><b>{numberText(hoveredMarker.satellite.elevation_deg, 1, '°')}</b></div>
        <div><span>Azimuth</span><b>{numberText(hoveredMarker.satellite.azimuth_deg, 1, '°')}</b></div>
        <div><span>C/N₀</span><b>{hoveredMarker.satellite.cn0_dbhz == null ? 'N/A' : `${numberText(hoveredMarker.satellite.cn0_dbhz, 1)} dB-Hz`}</b></div>
        <div><span>Fix status</span><b>{hoveredMarker.satellite.used_in_fix ? 'Used' : 'Tracked'}</b></div>
      </div>}
    </div>
    <RoutePlayback playbackId={playbackId} noun="satellite epoch" sliderLabel="Satellite epoch"
      index={safeIndex} last={last} details={details} onSeek={selectPoint} />
  </div>
}
