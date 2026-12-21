import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from './api'
import { CopyLogs, copyShortcut } from './CopyLogs'
import * as L from 'leaflet'
import { RotateCcw } from 'lucide-react'
import { formatPinAnchor, PinOverlay, type PinDraft, type PlacedPin } from './chartPins'
import { usePlaybackControl } from './playback'
import { RoutePlayback, type RouteProps } from './RoutePlayback'
import { geoFixes, numeric, seconds } from './plotOptions'
import type { FlatRow } from './types'
import 'leaflet/dist/leaflet.css'

function telemetry(row: FlatRow) {
  return [row.speed_mps != null && `${Number(row.speed_mps).toFixed(2)} m/s`,
    row.heading_deg != null && `Course ${Number(row.heading_deg).toFixed(2)}°`,
    row.satellites_used != null && `${row.satellites_used} satellites used`,
    row.h_acc_m != null && `Horizontal accuracy ${Number(row.h_acc_m).toFixed(2)} m`,
    row.pdop != null && `PDOP ${row.pdop}`, row.hdop != null && `HDOP ${row.hdop}`,
  ].filter(Boolean).join(' · ')
}

export default function GeoMap({ profileId, unit, rows, fields, cursor, onCursor, playhead, onPlayhead, onBookmark, pinController }: RouteProps) {
  const epochs = unit !== 'log'
  const label = unit === 'sample' ? 'Sample' : unit === 'epoch' ? 'Epoch' : 'Line'
  const playbackId = useId()
  const playback = usePlaybackControl(playbackId)
  const host = useRef<HTMLDivElement>(null)
  const fit = useRef<() => void>()
  const seek = useRef<(index: number) => void>()
  const follow = useRef<(index: number) => void>()
  const [index, setIndex] = useState(0)
  const highlight = useRef<(time: number | null) => void>()
  const emitCursor = useRef(onCursor)
  const emitPlayhead = useRef(onPlayhead)
  const stopPlayback = useRef(playback.stop)
  const ownerRef = useRef(playback.owner)
  emitPlayhead.current = onPlayhead
  stopPlayback.current = playback.stop
  ownerRef.current = playback.owner
  const bookmark = useRef(onBookmark)
  const [tileError, setTileError] = useState(false)
  const [popup, setPopup] = useState<HTMLElement | null>(null)
  const [placedPins, setPlacedPins] = useState<PlacedPin[]>([])
  const [stageSize, setStageSize] = useState<[number, number]>([0, 0])
  const [draft, setDraft] = useState<PinDraft | null>(null)
  const pinCtrlRef = useRef(pinController)
  pinCtrlRef.current = pinController
  const mapPins = useMemo(
    () => (pinController ? pinController.pins.filter(b => b.pin?.plot === 'map') : []),
    [pinController],
  )
  const mapPinsRef = useRef(mapPins)
  mapPinsRef.current = mapPins
  const paintPinsRef = useRef<() => void>()
  const points = useMemo(() => Array.from(geoFixes(rows, fields), ({ row, lat, lon, unwrappedLon, alt }) => ({
    position: L.latLng(lat, unwrappedLon), lon, alt, time: numeric(row.time), line: numeric(row.line),
    recordId: Number(row['@id']), row,
  })), [rows, fields])
  const last = points.length - 1
  const current = points[index] ?? points[0]

  // Refresh event handlers without rebuilding Leaflet or resetting playback on cursor updates.
  useLayoutEffect(() => { emitCursor.current = onCursor }, [onCursor])
  useLayoutEffect(() => { bookmark.current = onBookmark }, [onBookmark])
  useLayoutEffect(() => {
    if (ownerRef.current === playbackId) stopPlayback.current()
    setIndex(0)
    const element = host.current
    if (!element || !points.length) return
    const map = L.map(element)
    map.on('popupclose', () => setPopup(null))
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).on('loading', () => setTileError(false)).on('tileerror', () => setTileError(true)).addTo(map)
    L.control.scale({ imperial: false }).addTo(map)

    const positions = points.map(p => p.position)
    const bounds = L.latLngBounds(positions)
    fit.current = () => {
      map.closePopup()
      if (positions.length === 1) map.setView(positions[0], 16)
      else map.fitBounds(bounds, { padding: [28, 28], maxZoom: 19 })
    }
    function paintPins() {
      if (!element) return
      const w = element.clientWidth, h = element.clientHeight
      if (!w || !h || map.getZoom() == null) return
      setStageSize(prev => (prev[0] === w && prev[1] === h ? prev : [w, h]))
      const list = mapPinsRef.current
      if (!list.length) {
        setPlacedPins(prev => (prev.length ? [] : prev))
        return
      }
      const next: PlacedPin[] = []
      list.forEach((b, idx) => {
        if (!b.pin) return
        const pt = map.latLngToContainerPoint([b.pin.x, b.pin.y])
        if (pt.x < 0 || pt.y < 0 || pt.x > w || pt.y > h) return
        const meta = b.time_val != null ? seconds(b.time_val).slice(11, -1) : `${b.pin.x.toFixed(4)}°, ${b.pin.y.toFixed(4)}°`
        next.push({ bookmark: b, number: idx + 1, x: pt.x, y: pt.y, meta })
      })
      setPlacedPins(next)
    }
    paintPinsRef.current = paintPins
    map.on('move zoom viewreset resize', paintPins)

    const observer = new ResizeObserver(() => {
      if (!element.clientWidth || !element.clientHeight) return
      map.invalidateSize()
      if (map.getZoom() == null) fit.current?.()
      paintPins()
    })
    observer.observe(element)

    if (positions.length > 1) {
      L.polyline(positions, { color: '#1469c7', weight: 4, opacity: .85, interactive: false }).addTo(map)
    }
    const vehicle = L.circleMarker(positions[0], {
      className: 'geo-vehicle', radius: 11, weight: 4, color: '#7429cf', fill: false, interactive: false,
    })
    // Use the fix index, not the timestamp: log clocks can repeat, reset or be absent.
    function moveTo(next: number) {
      const point = points[next]
      map.closePopup()
      vehicle.setLatLng(point.position)
      if (!map.getBounds().contains(point.position)) map.panTo(point.position, { animate: false })
      setIndex(next)
    }
    function selectPoint(next: number) {
      if (!points[next]) return
      moveTo(next)
      const time = points[next].time
      emitCursor.current(time)
      if (time != null) emitPlayhead.current?.(time)
    }
    seek.current = selectPoint
    // Follow a shared playhead without feeding the clock back to App.
    follow.current = moveTo

    let low = Infinity, high = -Infinity
    for (const { alt } of points) {
      if (alt != null) { low = Math.min(low, alt); high = Math.max(high, alt) }
    }
    points.forEach(({ position, lon, alt, time, line, row }, index) => {
      const start = index === 0, end = index === points.length - 1
      const ratio = alt != null && high > low ? (alt - low) / (high - low) : .5
      const fillColor = start ? '#23bc7d' : end ? '#ff674c' : `hsl(${215 - 45 * ratio}, 85%, 53%)`
      L.circleMarker(position, {
        radius: start || end ? 7 : 4, color: '#132d47', weight: 1.5, fillColor, fillOpacity: 1,
      }).on('mouseover', () => emitCursor.current(time)).on('mouseout', () => emitCursor.current(null)).on('click', () => {
        stopPlayback.current()
        selectPoint(index)
        const ctrl = pinCtrlRef.current
        if (ctrl?.enabled && !ctrl.readOnly) {
          const pt = map.latLngToContainerPoint(position)
          const recordId = Number(row['@id'])
          const summary = formatPinAnchor(
            { window_id: '', plot: 'map', series: 'Route', row_id: Number.isFinite(recordId) ? recordId : null, x: position.lat, y: lon },
            time, line, false,
          )
          setDraft({
            mode: 'create', x: pt.x, y: pt.y, summary, initialNote: '',
            target: {
              series: 'Route', row_id: Number.isFinite(recordId) ? recordId : null,
              line_no: line, time_val: time, x: position.lat, y: lon, summary,
            },
          })
          return
        }
        const content = document.createElement('div')
        content.className = 'geo-popup'
        const title = document.createElement('strong')
        title.textContent = start ? 'Start' : end ? 'End' : 'GNSS point'
        content.append(title, `\nLatitude: ${position.lat.toFixed(7)}\nLongitude: ${lon.toFixed(7)}`)
        if (alt != null) content.append(`\nAltitude: ${alt}`)
        if (time != null) content.append(`\nTime: ${seconds(time)}`)
        if (epochs) content.append(`\n${telemetry(row).replaceAll(' · ', '\n')}`)
        if (line != null) {
          const button = document.createElement('button')
          button.type = 'button'
          button.className = 'btn btn-xs btn-primary'
          button.textContent = 'Bookmark'
          button.onclick = () => bookmark.current(time, line)
          content.append(`\n${label}: ${line}\n`, button)
        }
        map.openPopup(content, position, { offset: [0, -6] })
        setPopup(content)
      }).addTo(map)
    })

    vehicle.addTo(map)
    const ring = L.circleMarker(positions[0], { radius: 10, fill: false, color: '#175ca4', interactive: false })
    highlight.current = time => {
      let nearest: L.LatLng | undefined, distance = Infinity
      if (time != null) for (const point of points) {
        if (point.time == null || point.time > time + 1e-9) continue
        const delta = Math.max(0, time - point.time)
        if (delta < distance) { nearest = point.position; distance = delta }
      }
      if (nearest) ring.setLatLng(nearest).addTo(map)
      else ring.remove()
    }
    return () => {
      observer.disconnect()
      fit.current = undefined
      seek.current = undefined
      follow.current = undefined
      highlight.current = undefined
      paintPinsRef.current = undefined
      map.remove()
    }
  }, [points, epochs, label])
  useLayoutEffect(() => { paintPinsRef.current?.() }, [mapPins])
  useLayoutEffect(() => { if (!pinController?.enabled) setDraft(d => (d?.mode === 'create' ? null : d)) }, [pinController?.enabled])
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
    if (target >= 0 && target !== index) follow.current?.(target)
  }, [playhead, points, index])
  const cursorAtPlayhead = playhead != null && cursor != null && Math.abs(cursor - playhead) <= 1e-9
  useLayoutEffect(() => {
    highlight.current?.(playback.playing || cursorAtPlayhead || current?.time === cursor ? null : cursor)
  }, [cursor, current, playback.playing, cursorAtPlayhead])

  if (!points.length) return <div className="plot-empty" role="status">
    {rows.length ? 'No valid coordinates. Check that latitude and longitude are in degrees.'
      : 'No samples to plot. Check the source and filters.'}
  </div>

  const details = [current.time != null && seconds(current.time),
    `${current.position.lat.toFixed(7)}°, ${current.lon.toFixed(7)}°`,
    current.alt != null && `Altitude: ${current.alt}`, current.line != null && `${label} ${current.line}`,
  ].filter(Boolean).join(' · ')

  const measurements = epochs && telemetry(current.row)
  const copy = <CopyLogs unit={unit} key={current.recordId} read={() => api.getLogText(profileId, [current.recordId])} />
  return <div className="trace-plot" onKeyDown={copyShortcut}>
    {popup && createPortal(copy, popup)}
    <div className="plot-tools">
      <span title={details}>{details}</span>
      {copy}
      <button type="button" title="Fit route" aria-label="Fit route" onClick={() => fit.current?.()}>
        <RotateCcw size={14} /> Fit route
      </button>
    </div>
    {measurements && <div className="plot-tools"><span title={measurements}>{measurements}</span></div>}
    <div className="plot-stage geo-stage" data-plot-key="map">
      <div ref={host} className={`geo-map${pinController?.enabled && !pinController.readOnly ? ' pin-active' : ''}`} aria-label="Interactive OpenStreetMap trajectory" />
      {tileError && <div className="geo-error" role="status">Street tiles unavailable. Check access to tile.openstreetmap.org.</div>}
      {pinController && (
        <PinOverlay
          pins={placedPins}
          width={stageSize[0]}
          height={stageSize[1]}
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
    <RoutePlayback playbackId={playbackId} index={index} last={last} details={details}
      onSeek={next => seek.current?.(next)} />
  </div>
}
