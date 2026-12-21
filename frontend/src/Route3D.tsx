import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { BookmarkPlus, RotateCcw } from 'lucide-react'
import { api } from './api'
import { CopyLogs, copyShortcut } from './CopyLogs'
import { formatPinAnchor, PinOverlay, type PinDraft, type PlacedPin } from './chartPins'
import { format, geoFixes, localMeters, numeric, seconds, type LocalMeters } from './plotOptions'
import { usePlaybackControl } from './playback'
import { RoutePlayback, type RouteProps } from './RoutePlayback'
import type { FlatRow } from './types'

interface Point3D {
  x: number
  y: number
  lat: number
  lon: number
  alt: number
  time: number | null
  line: number | null
  recordId: number
  row: FlatRow
}

interface Camera {
  yaw: number
  pitch: number
  zoom: number
  panX: number
  panY: number
}

const DEFAULT_CAMERA: Camera = { yaw: 0.62, pitch: 0.52, zoom: 1, panX: 0, panY: 0 }
const Z_SCALES = [1, 2, 5, 10, 20]

function niceStep(rough: number) {
  const safe = Math.max(rough, 1e-6)
  const exp = Math.pow(10, Math.floor(Math.log10(safe)))
  const frac = safe / exp
  const step = frac <= 1.5 ? 1 : frac <= 3 ? 2 : frac <= 7 ? 5 : 10
  return step * exp
}

function ticks(min: number, max: number, count = 4) {
  const span = max - min
  if (span < 1e-6) return [min]
  const step = niceStep(span / count)
  const start = Math.ceil(min / step - 1e-9) * step
  const values: number[] = []
  for (let v = start; v <= max + step * 1e-6 && values.length < 16; v += step) {
    values.push(Math.abs(v) < step * 1e-9 ? 0 : Number(v.toPrecision(12)))
  }
  return values
}

function degrees(value: number, axis: 'lon' | 'lat') {
  // Keep the grid continuous across the date line; wrap only the displayed longitude.
  const n = Number((axis === 'lon' ? value - 360 * Math.round(value / 360) : value).toFixed(7))
  const abs = Math.abs(n)
  const direction = abs === 0 || (axis === 'lon' && abs === 180) ? '' : axis === 'lon' ? (n < 0 ? 'W' : 'E') : (n < 0 ? 'S' : 'N')
  return `${abs}°${direction}`
}

function meters(n: number) {
  return `${format(Math.abs(n) < 1e-9 ? 0 : n)} m`
}

function altitudeColor(ratio: number) {
  return `hsl(${215 - 175 * ratio}, 82%, 48%)`
}

export default function Route3D({ profileId, unit, rows, fields, cursor, onCursor, playhead, onPlayhead, onBookmark, pinController }: RouteProps) {
  const label = unit === 'sample' ? 'Sample' : unit === 'epoch' ? 'Epoch' : 'Line'
  const gradId = useId()
  const playbackId = useId()
  const playback = usePlaybackControl(playbackId)
  const stageRef = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState<[number, number]>([0, 0])
  const [camera, setCamera] = useState<Camera>(DEFAULT_CAMERA)
  const [zScale, setZScale] = useState(1)
  const [index, setIndex] = useState(0)
  const [hovered, setHovered] = useState<number | null>(null)
  const [draft, setDraft] = useState<PinDraft | null>(null)
  const dragRef = useRef<{
    mode: 'orbit' | 'pan'
    startX: number
    startY: number
    moved: boolean
    origin: Camera
  } | null>(null)
  const emitCursor = useRef(onCursor)
  const emitPlayhead = useRef(onPlayhead)
  const stopPlayback = useRef(playback.stop)
  const ownerRef = useRef(playback.owner)
  useLayoutEffect(() => { emitCursor.current = onCursor }, [onCursor])
  emitPlayhead.current = onPlayhead
  stopPlayback.current = playback.stop
  ownerRef.current = playback.owner

  const route = useMemo(() => {
    const points: Point3D[] = []
    let origin: LocalMeters | undefined
    let minLon = Infinity, maxLon = -Infinity
    let minLat = Infinity, maxLat = -Infinity
    let minAlt = Infinity, maxAlt = -Infinity
    for (const { row, lat, lon, unwrappedLon, alt } of geoFixes(rows, fields)) {
      if (alt == null) continue
      origin ??= localMeters(lat, unwrappedLon)
      minLon = Math.min(minLon, unwrappedLon); maxLon = Math.max(maxLon, unwrappedLon)
      minLat = Math.min(minLat, lat); maxLat = Math.max(maxLat, lat)
      minAlt = Math.min(minAlt, alt); maxAlt = Math.max(maxAlt, alt)
      points.push({
        x: origin.east(unwrappedLon), y: origin.north(lat), lat, lon, alt,
        time: numeric(row.time), line: numeric(row.line), recordId: Number(row['@id']), row,
      })
    }
    if (!origin) return null
    // Project degree ticks just like fixes, keeping horizontal distances proportional to height.
    const minX = origin.east(minLon), maxX = origin.east(maxLon)
    const minY = origin.north(minLat), maxY = origin.north(maxLat)
    const padXY = Math.max(maxX - minX, maxY - minY, 10) * 0.08
    const xTicks = ticks(minLon, maxLon).map(lon => ({ x: origin.east(lon), label: degrees(lon, 'lon') }))
    const yTicks = ticks(minLat, maxLat).map(lat => ({ y: origin.north(lat), label: degrees(lat, 'lat') }))
    // Include the zero plane in the camera bounds, not in the route's color range.
    const minZ = Math.min(0, minAlt), maxZ = Math.max(0, maxAlt)
    const box = {
      minX: minX - padXY, maxX: maxX + padXY,
      minY: minY - padXY, maxY: maxY + padXY,
      minZ, maxZ,
      cx: (minX + maxX) / 2, cy: (minY + maxY) / 2, cz: (minZ + maxZ) / 2,
    }
    return { points, box, xTicks, yTicks, minAlt, maxAlt }
  }, [rows, fields])

  const points = route?.points ?? []
  const last = Math.max(0, points.length - 1)
  const current = points[index] ?? points[0]

  useLayoutEffect(() => {
    if (ownerRef.current === playbackId) stopPlayback.current()
    setIndex(0)
    setHovered(null)
    setDraft(null)
    setCamera(DEFAULT_CAMERA)
  }, [route])

  useLayoutEffect(() => {
    if (!pinController?.enabled) setDraft(d => (d?.mode === 'create' ? null : d))
  }, [pinController?.enabled])

  useLayoutEffect(() => {
    const el = stageRef.current
    if (!el) return
    const update = () => {
      const w = el.clientWidth, h = el.clientHeight
      setSize(prev => (prev[0] === w && prev[1] === h ? prev : [w, h]))
    }
    update()
    const observer = new ResizeObserver(update)
    observer.observe(el)
    return () => observer.disconnect()
  }, [Boolean(route)])

  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      const factor = Math.exp(-event.deltaY * 0.0014)
      setCamera(prev => ({ ...prev, zoom: Math.min(20, Math.max(0.25, prev.zoom * factor)) }))
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [Boolean(route)])

  const linkedIndex = useMemo(() => {
    if (cursor == null || playback.playing || current?.time === cursor || !points.length) return -1
    if (playhead != null && Math.abs(cursor - playhead) <= 1e-9) return -1
    let best = -1, distance = Infinity
    for (let i = 0; i < points.length; i++) {
      const t = points[i].time
      if (t == null || t > cursor + 1e-9) continue
      const delta = Math.max(0, cursor - t)
      if (delta < distance) { best = i; distance = delta }
    }
    return best
  }, [cursor, playback.playing, current, points, playhead])

  useLayoutEffect(() => {
    if (playhead == null || !points.length) return
    const currentTime = points[index]?.time
    if (currentTime != null && Math.abs(currentTime - playhead) <= 1e-9) return
    let target = -1, targetTime = -Infinity
    for (let i = 0; i < points.length; i++) {
      const time = points[i].time
      if (time == null || time > playhead + 1e-9) continue
      if (time >= targetTime) { target = i; targetTime = time }
    }
    if (target >= 0 && target !== index) setIndex(target)
  }, [playhead, points, index])

  const projection = useMemo(() => {
    const [w, h] = size
    if (!route || w < 20 || h < 20) return null
    const { box } = route
    const cosY = Math.cos(camera.yaw), sinY = Math.sin(camera.yaw)
    const cosP = Math.cos(camera.pitch), sinP = Math.sin(camera.pitch)
    const halfX = Math.max((box.maxX - box.minX) / 2, 1)
    const halfY = Math.max((box.maxY - box.minY) / 2, 1)
    const halfZ = (box.maxZ - box.minZ) * zScale / 2
    // In top view the height above the plane should not shrink the route.
    const radius = Math.min(Math.hypot(halfX, halfY, halfZ), Math.hypot(halfX, halfY) + halfZ * cosP)
    const scale = (Math.min(w, h) * 0.38 / radius) * camera.zoom
    const ox = w / 2 + camera.panX
    const oy = h / 2 + camera.panY

    const project = (x: number, y: number, z: number) => {
      const dx = x - box.cx, dy = y - box.cy, dz = (z - box.cz) * zScale
      const rx = dx * cosY - dy * sinY
      const ry = dx * sinY + dy * cosY
      const sx = rx
      const sy = dz * cosP + ry * sinP
      return { x: ox + sx * scale, y: oy - sy * scale, depth: ry * cosP - dz * sinP }
    }

    const projected = points.map(p => project(p.x, p.y, p.alt))
    const floorZ = 0
    const floorProjected = points.map(p => project(p.x, p.y, floorZ))
    const routePath = projected.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join('')
    const floorPath = floorProjected.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join('')

    const zHeight = 2 * halfZ * scale * cosP
    const zTicks = zHeight < 14 ? [] : ticks(box.minZ, box.maxZ, Math.min(4, zHeight / 22))

    const corners = [
      { x: box.minX, y: box.minY, p: project(box.minX, box.minY, floorZ) },
      { x: box.maxX, y: box.minY, p: project(box.maxX, box.minY, floorZ) },
      { x: box.maxX, y: box.maxY, p: project(box.maxX, box.maxY, floorZ) },
      { x: box.minX, y: box.maxY, p: project(box.minX, box.maxY, floorZ) },
    ]
    // Place altitude axis on the leftmost floor corner so labels stay outside the route.
    let zCorner = corners[0]
    for (const c of corners) if (c.p.x < zCorner.p.x) zCorner = c

    // Place degree tick labels outside the two floor edges nearest the camera.
    const yFront = cosY >= 0 ? box.minY : box.maxY
    const xFront = sinY >= 0 ? box.minX : box.maxX
    const floorCenter = project(box.cx, box.cy, floorZ)
    const boxes: { left: number; right: number; y: number }[] = zTicks.map(zv => {
      const p = project(zCorner.x, zCorner.y, zv)
      const width = meters(zv).length * 6.2
      return { left: p.x - 7 - width, right: p.x - 7, y: p.y + 3 }
    })
    const labels: { x: number; y: number; anchor: 'start' | 'middle' | 'end'; text: string }[] = []
    function placeEdgeLabels(mid: { x: number; y: number }, items: { p: { x: number; y: number }; text: string }[]) {
      const dx = mid.x - floorCenter.x, dy = mid.y - floorCenter.y
      const len = Math.hypot(dx, dy)
      const nx = len > 1e-6 ? dx / len : 0, ny = len > 1e-6 ? dy / len : 1
      const anchor: 'start' | 'middle' | 'end' = nx > 0.35 ? 'start' : nx < -0.35 ? 'end' : 'middle'
      const yOffset = ny > 0.35 ? ny * 10 + 5 : ny < -0.35 ? ny * 10 - 1 : 3.5
      const xOffset = nx * 8
      for (const { p, text } of items) {
        const x = p.x + xOffset, y = p.y + yOffset
        const width = text.length * 6.2
        const left = anchor === 'start' ? x : anchor === 'end' ? x - width : x - width / 2
        const right = left + width
        if (boxes.some(b => left < b.right + 6 && right + 6 > b.left && Math.abs(b.y - y) < 13)) continue
        boxes.push({ left, right, y })
        labels.push({ x, y, anchor, text })
      }
    }
    placeEdgeLabels(
      project(box.cx, yFront, floorZ),
      route.xTicks.map(t => ({ p: project(t.x, yFront, floorZ), text: t.label })),
    )
    placeEdgeLabels(
      project(xFront, box.cy, floorZ),
      route.yTicks.map(t => ({ p: project(xFront, t.y, floorZ), text: t.label })),
    )

    const markerStride = points.length > 500 ? Math.ceil(points.length / 400) : 1
    const stemStride = Math.max(1, Math.floor(points.length / 24))

    // Orientation triad in bottom-left corner.
    const triadLen = 28
    const triadOrigin = { x: 46, y: h - 42 }
    const triadVec = (vx: number, vy: number, vz: number) => {
      const rx = vx * cosY - vy * sinY
      const ry = vx * sinY + vy * cosY
      return { x: triadOrigin.x + rx * triadLen, y: triadOrigin.y - (vz * cosP + ry * sinP) * triadLen }
    }
    const triad = {
      origin: triadOrigin,
      east: triadVec(1, 0, 0),
      north: triadVec(0, 1, 0),
      up: triadVec(0, 0, 1),
    }

    return {
      project, projected, floorProjected, routePath, floorPath, floorZ,
      labels, zTicks, zCorner,
      markerStride, stemStride, triad,
    }
  }, [route, points, size, camera, zScale])

  const mapPins = useMemo(
    () => (pinController ? pinController.pins.filter(b => b.pin?.plot === 'map') : []),
    [pinController],
  )

  const placedPins = useMemo<PlacedPin[]>(() => {
    if (!projection || !mapPins.length || !points.length) return []
    const [w, h] = size
    const next: PlacedPin[] = []
    mapPins.forEach((b, idx) => {
      const pin = b.pin
      if (!pin) return
      let ptIdx = pin.row_id != null ? points.findIndex(p => p.recordId === pin.row_id) : -1
      if (ptIdx < 0) {
        let bestDist = Infinity
        for (let i = 0; i < points.length; i++) {
          const d = Math.hypot(points[i].lat - pin.x, points[i].lon - pin.y)
          if (d < bestDist) { bestDist = d; ptIdx = i }
        }
      }
      if (ptIdx < 0) return
      const px = projection.projected[ptIdx]
      if (px.x < 0 || px.y < 0 || px.x > w || px.y > h) return
      const meta = b.time_val != null ? seconds(b.time_val).slice(11, -1) : `${pin.x.toFixed(4)}°, ${pin.y.toFixed(4)}°`
      next.push({ bookmark: b, number: idx + 1, x: px.x, y: px.y, meta })
    })
    return next
  }, [projection, mapPins, points, size])

  if (!route) return <div className="plot-empty" role="status">
    {rows.length ? 'No valid 3D fixes. Check that latitude, longitude (degrees) and altitude (meters) have numeric values on the same rows.'
      : 'No samples to plot. Check the source and filters.'}
  </div>

  const { box, minAlt, maxAlt } = route
  const pinActive = Boolean(pinController?.enabled && !pinController.readOnly)

  function selectPoint(next: number) {
    if (!points[next]) return
    setIndex(next)
    const time = points[next].time
    emitCursor.current(time)
    if (time != null) emitPlayhead.current?.(time)
  }

  function nearestPoint(clientX: number, clientY: number) {
    if (!projection || !stageRef.current) return null
    const rect = stageRef.current.getBoundingClientRect()
    const x = clientX - rect.left, y = clientY - rect.top
    let best = -1, bestDist = 18
    for (let i = 0; i < projection.projected.length; i++) {
      const p = projection.projected[i]
      const d = Math.hypot(p.x - x, p.y - y)
      if (d < bestDist) { bestDist = d; best = i }
    }
    return best >= 0 ? best : null
  }

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 && event.button !== 2) return
    event.currentTarget.setPointerCapture(event.pointerId)
    dragRef.current = {
      mode: event.button === 2 || event.shiftKey ? 'pan' : 'orbit',
      startX: event.clientX,
      startY: event.clientY,
      moved: false,
      origin: camera,
    }
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    if (drag) {
      const dx = event.clientX - drag.startX
      const dy = event.clientY - drag.startY
      if (!drag.moved && Math.hypot(dx, dy) > 4) drag.moved = true
      if (!drag.moved) return
      if (drag.mode === 'pan') {
        setCamera({ ...drag.origin, panX: drag.origin.panX + dx, panY: drag.origin.panY + dy })
      } else {
        const pitch = Math.max(-Math.PI / 2 + 0.04, Math.min(Math.PI / 2 - 0.04, drag.origin.pitch + dy * 0.008))
        setCamera({ ...drag.origin, yaw: drag.origin.yaw + dx * 0.008, pitch })
      }
      return
    }
    const hit = nearestPoint(event.clientX, event.clientY)
    setHovered(hit)
    emitCursor.current(hit != null ? points[hit].time : null)
  }

  function onPointerUp(event: PointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    dragRef.current = null
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    if (!drag || drag.moved || event.button !== 0) return
    const hit = nearestPoint(event.clientX, event.clientY)
    if (hit == null) return
    stopPlayback.current()
    selectPoint(hit)
    if (pinActive && projection) {
      const pt = points[hit], px = projection.projected[hit]
      const summary = formatPinAnchor(
        { window_id: '', plot: 'map', series: 'Route', row_id: Number.isFinite(pt.recordId) ? pt.recordId : null, x: pt.lat, y: pt.lon },
        pt.time, pt.line, false,
      )
      setDraft({
        mode: 'create', x: px.x, y: px.y, summary, initialNote: '',
        target: {
          series: 'Route', row_id: Number.isFinite(pt.recordId) ? pt.recordId : null,
          line_no: pt.line, time_val: pt.time, x: pt.lat, y: pt.lon, summary,
        },
      })
    }
  }

  const active = hovered != null ? points[hovered] : current
  const details = [
    active.time != null && seconds(active.time),
    `Lat ${active.lat.toFixed(7)}°`,
    `Lon ${active.lon.toFixed(7)}°`,
    `Alt ${meters(active.alt)}`,
    active.line != null && `${label} ${active.line}`,
  ].filter(Boolean).join(' · ')
  const altRatio = (alt: number) => (maxAlt > minAlt ? (alt - minAlt) / (maxAlt - minAlt) : 0.5)
  const copy = <CopyLogs unit={unit} key={current.recordId} read={() => api.getLogText(profileId, [current.recordId])} />
  const [w, h] = size
  const tipIdx = hovered ?? null
  const tipPt = tipIdx != null ? points[tipIdx] : null
  const tipPx = tipIdx != null && projection ? projection.projected[tipIdx] : null

  return <div className="trace-plot" onKeyDown={copyShortcut}>
    <div className="plot-tools">
      <span title={details}>{details}</span>
      {copy}
      {current.line != null && (
        <button type="button" title="Bookmark selected point" aria-label="Bookmark selected point"
          onClick={() => onBookmark(current.time, current.line!)}>
          <BookmarkPlus size={14} />
        </button>
      )}
      <label className="geo-field" title="Vertical exaggeration (1× keeps distances to scale)">
        Z
        <select className="select" aria-label="Vertical scale" value={zScale} onChange={e => setZScale(Number(e.target.value))}>
          {Z_SCALES.map(s => <option key={s} value={s}>{s}×</option>)}
        </select>
      </label>
      <button type="button" title="Top-down view" onClick={() => setCamera({ yaw: 0, pitch: Math.PI / 2, zoom: 1, panX: 0, panY: 0 })}>
        Top
      </button>
      <button type="button" title="Reset 3D view" aria-label="Reset 3D view" onClick={() => setCamera(DEFAULT_CAMERA)}>
        <RotateCcw size={14} /> Reset
      </button>
    </div>
    <div ref={stageRef} className="plot-stage geo-stage" data-plot-key="map">
      <div
        className={`route-3d${pinActive ? ' pin-active' : ''}`}
        role="img"
        aria-label={`Interactive 3D route: longitude and latitude in degrees, recorded altitude in meters, grid at 0 m (${points.length} points)`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => { setHovered(null); emitCursor.current(null) }}
        onContextMenu={event => event.preventDefault()}
      >
        {projection && <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} style={{ display: 'block' }}>
          {/* Longitude and latitude grid at 0 m altitude */}
          <g stroke="var(--border)" strokeWidth={1} opacity={0.85}>
            {route.xTicks.map(({ x }) => {
              const a = projection.project(x, box.minY, projection.floorZ)
              const b = projection.project(x, box.maxY, projection.floorZ)
              return <line key={`gx-${x}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />
            })}
            {route.yTicks.map(({ y }) => {
              const a = projection.project(box.minX, y, projection.floorZ)
              const b = projection.project(box.maxX, y, projection.floorZ)
              return <line key={`gy-${y}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />
            })}
          </g>

          {/* Ground-plane outer border */}
          <polygon
            fill="var(--bg-subtle)"
            fillOpacity={0.22}
            stroke="var(--border-strong)"
            strokeWidth={1}
            points={[
              projection.project(box.minX, box.minY, projection.floorZ),
              projection.project(box.maxX, box.minY, projection.floorZ),
              projection.project(box.maxX, box.maxY, projection.floorZ),
              projection.project(box.minX, box.maxY, projection.floorZ),
            ].map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')}
          />

          {/* Altitude axis at leftmost floor corner */}
          {projection.zTicks.length > 0 && (() => {
            const zBase = projection.project(projection.zCorner.x, projection.zCorner.y, box.minZ)
            const zTop = projection.project(projection.zCorner.x, projection.zCorner.y, box.maxZ)
            return <g>
              <line x1={zBase.x} y1={zBase.y} x2={zTop.x} y2={zTop.y} stroke="var(--border-strong)" strokeWidth={1.3} />
              {projection.zTicks.map(zv => {
                const p = projection.project(projection.zCorner.x, projection.zCorner.y, zv)
                return <g key={`zt-${zv}`}>
                  <line x1={p.x - 4} y1={p.y} x2={p.x} y2={p.y} stroke="var(--border-strong)" strokeWidth={1} />
                  <text x={p.x - 7} y={p.y + 3} textAnchor="end" fontSize={10} fill="var(--muted)">{meters(zv)}</text>
                </g>
              })}
              <text x={zTop.x - 6} y={zTop.y - 11} textAnchor="end" fontSize={10} fontWeight={600} fill="var(--muted)">
                Alt{zScale > 1 ? ` (${zScale}×)` : ''}
              </text>
            </g>
          })()}

          {/* Longitude and latitude tick labels */}
          <g fontSize={10} fill="var(--muted)">
            {projection.labels.map(({ x, y, anchor, text }, i) => (
              <text key={i} x={x} y={y} textAnchor={anchor}>{text}</text>
            ))}
          </g>

          {/* Ground shadow polyline and sampled vertical drop-lines */}
          {points.length > 1 && <path d={projection.floorPath} fill="none" stroke="var(--muted)" strokeWidth={1.4} strokeDasharray="3 3" opacity={0.45} />}
          <g stroke="var(--muted)" strokeWidth={0.9} opacity={0.3}>
            {points.map((_, i) => {
              if (i !== 0 && i !== last && i % projection.stemStride !== 0) return null
              const top = projection.projected[i], bot = projection.floorProjected[i]
              return <line key={`st-${i}`} x1={bot.x} y1={bot.y} x2={top.x} y2={top.y} />
            })}
          </g>

          {/* 3D route polyline */}
          {points.length > 1 && <path d={projection.routePath} fill="none" stroke="#1469c7" strokeWidth={2.5} strokeLinejoin="round" strokeLinecap="round" opacity={0.9} />}

          {/* Route points colored by altitude */}
          <g>
            {points.map((pt, i) => {
              const start = i === 0, end = i === last
              if (!start && !end && i % projection.markerStride !== 0) return null
              const p = projection.projected[i]
              const fill = start ? '#23bc7d' : end ? '#ff674c' : altitudeColor(altRatio(pt.alt))
              return <circle key={i} cx={p.x} cy={p.y} r={start || end ? 5.5 : 3} fill={fill} stroke="#132d47" strokeWidth={1} />
            })}
          </g>

          {/* Start / End labels */}
          {(() => {
            const s = projection.projected[0], e = projection.projected[last]
            return <g fontSize={10} fontWeight={600} fill="var(--text)">
              <text x={s.x + 8} y={s.y - 6}>Start</text>
              {last > 0 && <text x={e.x + 8} y={e.y - 6}>End</text>}
            </g>
          })()}

          {/* Linked external cursor ring */}
          {linkedIndex >= 0 && (() => {
            const p = projection.projected[linkedIndex]
            return <circle cx={p.x} cy={p.y} r={10} fill="none" stroke="#175ca4" strokeWidth={2.5} />
          })()}

          {/* Active selected vehicle marker + drop-line */}
          {(() => {
            const top = projection.projected[index], bot = projection.floorProjected[index]
            return <g>
              <line x1={bot.x} y1={bot.y} x2={top.x} y2={top.y} stroke="#7429cf" strokeWidth={1.6} strokeDasharray="3 2" />
              <circle cx={bot.x} cy={bot.y} r={3} fill="#7429cf" opacity={0.6} />
              <circle cx={top.x} cy={top.y} r={9} fill="none" stroke="#7429cf" strokeWidth={3} className="geo-vehicle" />
            </g>
          })()}

          {/* Hover point highlight */}
          {tipPx && tipIdx != null && (() => {
            const bot = projection.floorProjected[tipIdx]
            return <g>
              <line x1={bot.x} y1={bot.y} x2={tipPx.x} y2={tipPx.y} stroke="var(--accent)" strokeWidth={1.3} strokeDasharray="2 2" />
              <circle cx={tipPx.x} cy={tipPx.y} r={6} fill="none" stroke="var(--accent)" strokeWidth={2} />
            </g>
          })()}

          {/* Orientation triad (Lon, Lat, Alt) */}
          <g fontSize={10} fontWeight={700}>
            <line x1={projection.triad.origin.x} y1={projection.triad.origin.y} x2={projection.triad.east.x} y2={projection.triad.east.y} stroke="#e05252" strokeWidth={2} />
            <text x={projection.triad.east.x + 3} y={projection.triad.east.y + 3} fill="#e05252">Lon</text>
            <line x1={projection.triad.origin.x} y1={projection.triad.origin.y} x2={projection.triad.north.x} y2={projection.triad.north.y} stroke="#23bc7d" strokeWidth={2} />
            <text x={projection.triad.north.x + 3} y={projection.triad.north.y + 3} fill="#23bc7d">Lat</text>
            <line x1={projection.triad.origin.x} y1={projection.triad.origin.y} x2={projection.triad.up.x} y2={projection.triad.up.y} stroke="#4374ee" strokeWidth={2} />
            <text x={projection.triad.up.x + 3} y={projection.triad.up.y - 2} fill="#4374ee">Alt</text>
          </g>

          {/* Compact hint and altitude scale */}
          <text x={w - 10} y={18} textAnchor="end" fontSize={10} fill="var(--muted)">
            Drag orbit · Shift/Right-drag pan · Scroll zoom · Grid: 0 m
          </text>
          {maxAlt > minAlt && <g transform={`translate(${w - 134}, ${h - 24})`}>
            <defs>
              <linearGradient id={gradId} x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stopColor={altitudeColor(0)} />
                <stop offset="50%" stopColor={altitudeColor(0.5)} />
                <stop offset="100%" stopColor={altitudeColor(1)} />
              </linearGradient>
            </defs>
            <rect x={0} y={0} width={120} height={6} rx={3} fill={`url(#${gradId})`} />
            <text x={0} y={-4} fontSize={9.5} fill="var(--muted)">{meters(minAlt)}</text>
            <text x={120} y={-4} textAnchor="end" fontSize={9.5} fill="var(--muted)">{meters(maxAlt)}</text>
          </g>}
        </svg>}

        {/* Hover readout */}
        {tipPt && tipPx && (
          <div
            className="route-3d-tip"
            style={{
              left: Math.max(8, Math.min(w - 190, tipPx.x + 14)),
              top: Math.max(8, Math.min(h - 125, tipPx.y - 16)),
            }}
          >
            <strong>{tipIdx === 0 ? 'Start' : tipIdx === last ? 'End' : `Point ${(tipIdx ?? 0) + 1}`}</strong>
            <div><span>Latitude</span><b>{tipPt.lat.toFixed(7)}°</b></div>
            <div><span>Longitude</span><b>{tipPt.lon.toFixed(7)}°</b></div>
            <div><span>Altitude</span><b>{meters(tipPt.alt)}</b></div>
            {tipPt.time != null && <div><span>Time</span><b>{seconds(tipPt.time).slice(11, -1)}</b></div>}
          </div>
        )}
      </div>

      {pinController && (
        <PinOverlay
          pins={placedPins}
          width={w}
          height={h}
          readOnly={pinController.readOnly}
          draft={draft}
          onSelectPin={placed => setDraft({
            mode: 'edit', x: placed.x, y: placed.y, bookmarkId: placed.bookmark.id,
            summary: formatPinAnchor(placed.bookmark.pin!, placed.bookmark.time_val, placed.bookmark.line_no, false),
            initialNote: placed.bookmark.note,
          })}
          onSaveDraft={async note => {
            if (!draft) return
            if (draft.mode === 'create' && draft.target) await pinController.onCreate('map', draft.target, note)
            else if (draft.mode === 'edit' && draft.bookmarkId) await pinController.onEdit(draft.bookmarkId, note)
          }}
          onDeleteDraft={id => pinController.onDelete(id)}
          onCloseDraft={() => setDraft(null)}
        />
      )}
    </div>
    <RoutePlayback playbackId={playbackId} index={index} last={last} details={details} onSeek={selectPoint} />
  </div>
}
