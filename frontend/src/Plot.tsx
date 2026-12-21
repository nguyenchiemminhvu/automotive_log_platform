import { useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { init, use, type ECharts } from 'echarts/core'
import type { EChartsOption } from 'echarts'
import { BarChart, BoxplotChart, CustomChart, HeatmapChart, LineChart, PieChart, ScatterChart } from 'echarts/charts'
import {
  BrushComponent, DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent,
  MarkLineComponent, MarkPointComponent, ToolboxComponent, TooltipComponent, VisualMapComponent,
} from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import { BookmarkPlus, Download, LineChart as ChartIcon, RotateCcw, ScanLine } from 'lucide-react'
import { api } from './api'
import { CopyLogs, copyShortcut } from './CopyLogs'
import { downloadBlob, svgToPng } from './download'
import { formatPinAnchor, PinOverlay, type PinDraft, type PinTarget, type PlacedPin } from './chartPins'
import { buildPlot, format, numeric, seconds, type Model, type PlotProps } from './plotOptions'
import { applyPlotPlayback, buildPlaybackView, playbackAxisBounds } from './plotPlayback'
import { RoutePlayback } from './RoutePlayback'
import { mappedBounds, TimeRangeContext } from './timeRange'
import './Plot.css'

export type { PlotProps } from './plotOptions'

use([SVGRenderer, BarChart, BoxplotChart, CustomChart, HeatmapChart, LineChart, PieChart,
  ScatterChart, BrushComponent, DataZoomComponent, GridComponent, LegendComponent,
  MarkAreaComponent, MarkLineComponent, MarkPointComponent, ToolboxComponent, TooltipComponent, VisualMapComponent])

type Hit = { point: number[]; time: number | null; line: number; id: number; profileId: string; series: string; row: Record<string, number | string | null> }
type Legend = Record<string, boolean>
const grid = { gridIndex: 0 }
// Pie, histogram, box, density and heatmap summarize a whole recording rather
// than a moment in time, so they never get a time slider.
const TIME_SLIDER_TYPES = new Set(['line', 'area', 'step', 'bar', 'scatter', 'timeline', 'jitter'])

function sourceHit(trace: Model['traces'][number], i: number): Hit {
  const row = trace.rows[i]
  return {
    point: trace.data[i], time: numeric(row.time), line: Number(row.line), id: Number(row['@id']),
    profileId: trace.profileId, series: trace.name, row,
  }
}

function pieSlicePixel(model: Model, visible: Legend, width: number, height: number, series: string): [number, number] | null {
  const ring = model.pie?.[0]
  if (!ring || !width || !height) return null
  const active = ring.slices.filter(s => s.value > 0 && visible[s.name] !== false)
  const total = active.reduce((sum, s) => sum + s.value, 0)
  if (!total) return null
  let acc = 0
  for (const slice of active) {
    if (slice.name === series) {
      const theta = -Math.PI / 2 + ((acc + slice.value / 2) / total) * Math.PI * 2
      const radius = ((ring.inner + ring.outer) / 2) * (Math.min(width, height) / 2)
      return [width * 0.5 + radius * Math.cos(theta), height * 0.56 + radius * Math.sin(theta)]
    }
    acc += slice.value
  }
  return null
}

function pinPixel(ec: ECharts, model: Model, visible: Legend, type: string, pin: NonNullable<PlacedPin['bookmark']['pin']>): [number, number] | null {
  const w = ec.getWidth(), h = ec.getHeight()
  if (!w || !h) return null
  if (type === 'pie') return pieSlicePixel(model, visible, w, h, pin.series)
  if (type === 'box') {
    const idx = model.boxNames?.indexOf(pin.series) ?? -1
    if (idx < 0 || !model.boxMedians) return null
    const coord = ec.convertToPixel(grid, [idx, model.boxMedians[idx]])
    return ec.containPixel(grid, coord) ? [coord[0], coord[1]] : null
  }
  if (model.traces.length) {
    const exactTrace = model.traces.find(t => t.name === pin.series)
    if (exactTrace && visible[exactTrace.name] === false) return null
    if (pin.row_id != null) {
      const search = exactTrace ? [exactTrace] : model.traces.filter(t => visible[t.name] !== false)
      for (const trace of search) {
        const idx = trace.rows.findIndex(r => Number(r['@id']) === pin.row_id)
        if (idx >= 0) {
          const point = trace.data[idx]
          const coord = ec.convertToPixel(grid, type === 'timeline' ? [(point[0] + point[2]) / 2, point[1]] : [point[0], point[1]])
          return ec.containPixel(grid, coord) ? [coord[0], coord[1]] : null
        }
      }
      if (type === 'map') return null
    }
    if (!exactTrace && type !== 'heatmap' && type !== 'map') return null
    const coord = ec.convertToPixel(grid, [pin.x, pin.y])
    return ec.containPixel(grid, coord) ? [coord[0], coord[1]] : null
  }
  if (model.curves?.length) {
    const curve = model.curves.find(c => c.name === pin.series)
    if (!curve || visible[curve.name] === false) return null
    const coord = ec.convertToPixel(grid, [pin.x, pin.y])
    return ec.containPixel(grid, coord) ? [coord[0], coord[1]] : null
  }
  return null
}

function nearestCurve(ec: ECharts, curves: NonNullable<Model['curves']>, visible: Legend, pixel: [number, number]) {
  if (!ec.containPixel(grid, pixel)) return
  const [x, y] = ec.convertFromPixel(grid, pixel)
  let best: { series: string; point: number[] } | undefined, dist = Infinity, tie = Infinity
  for (const curve of curves) {
    if (visible[curve.name] === false) continue
    for (const point of curve.data) {
      const d = Math.abs(point[0] - x), sec = Math.abs(point[1] - y)
      if (d < dist || (d === dist && sec < tie)) {
        dist = d; tie = sec; best = { series: curve.name, point }
      }
    }
  }
  return best
}

function inRange(traces: Model['traces'], visible: Legend, [left, right]: number[], vertical?: number[]) {
  const hits = new Map<number, Hit>()
  for (const trace of traces) {
    if (visible[trace.name] === false) continue
    trace.data.forEach(([x, y], i) => {
      if (x < left || x > right || (vertical && (y < vertical[0] || y > vertical[1]))) return
      // Multiple fields from one log row can fall inside the same brush or heatmap cell.
      const id = Number(trace.rows[i]['@id'])
      if (!hits.has(id)) hits.set(id, sourceHit(trace, i))
    })
  }
  return Array.from(hits.values()).sort((a, b) => a.id - b.id)
}

async function selectedText(selection: Hit[]) {
  const profiles = new Map<string, number[]>()
  for (const { profileId, id } of selection) {
    const ids = profiles.get(profileId)
    if (ids) ids.push(id)
    else profiles.set(profileId, [id])
  }
  const logs = await Promise.all(Array.from(profiles, ([pid, ids]) => api.getLogText(pid, ids)))
  return logs.join('\n')
}

// Hover in screen space, but match incoming cursors in seconds. Neither lookup
// assumes monotonic timestamps (clock resets and repeated times are common).
function nearest(chart: ECharts, traces: Model['traces'], visible: Legend, query: number | number[], type: string) {
  let best: Model['traces'][number] | undefined, index = 0, distance = Infinity, tie = Infinity
  let x = 0, y = 0, dx = 1, dy = 1
  if (typeof query !== 'number') {
    if (!chart.containPixel(grid, query)) return
    ;[x, y] = chart.convertFromPixel(grid, query)
    if (type === 'scatter' || type === 'map') {
      const [a, b] = chart.convertFromPixel(grid, [query[0] + 1, query[1] + 1])
      dx = a - x || 1; dy = b - y || 1
    }
  }
  for (const trace of traces) {
    if (visible[trace.name] === false) continue
    for (let i = 0; i < trace.data.length; i++) {
      const point = trace.data[i]
      let d: number, secondary = 0
      if (typeof query === 'number') {
        const time = numeric(trace.rows[i].time)
        if (time == null || time > query + 1e-9) continue
        d = Math.max(0, query - time)
      } else if (type === 'map' || type === 'scatter') {
        d = ((point[0] - x) / dx) ** 2 + ((point[1] - y) / dy) ** 2
      } else if (type === 'heatmap') {
        if (point[0] !== x || point[1] !== y) continue
        d = 0
      } else if (type === 'timeline') {
        if (point[1] !== y) continue
        d = Math.max(0, point[0] - x, x - point[2])
      } else {
        d = Math.abs(point[0] - x)
        secondary = Math.abs(point[1] - y)
      }
      if (d < distance || (d === distance && secondary < tie)) {
        distance = d; tie = secondary
        best = trace; index = i
      }
    }
  }
  if (best) return sourceHit(best, index)
}

export default function Plot({ type, sets, dark, cursor, onCursor, playhead, onPlayhead, tolerance, mean, clampJitter, onBookmark, plotKey, pinController }: PlotProps) {
  // Parents may recreate field descriptors for each shared cursor update. The
  // underlying bounded rows are immutable; don't restart zoom for that case.
  const cache = useRef(sets)
  if (cache.current.length !== sets.length || sets.some(({ name, profileId, rows, x, ys }, i) => {
    const old = cache.current[i]
    return old.profileId !== profileId || old.rows !== rows || old.name !== name || old.x !== x || old.ys.length !== ys.length ||
      ys.some((key, j) => key !== old.ys[j])
  })) cache.current = sets
  const stable = cache.current
  const model = useMemo(() => buildPlot(type, stable, dark, tolerance, mean, clampJitter), [type, stable, dark, tolerance, mean, clampJitter])
  const sliderEligible = typeof model !== 'string' && TIME_SLIDER_TYPES.has(type) && stable.length > 0
  const playbackView = useMemo(
    () => typeof model === 'string' || !sliderEligible ? null : buildPlaybackView(model),
    [model, sliderEligible],
  )
  const [localPlayhead, setLocalPlayhead] = useState<number | null>(null)
  const activePlayhead = playhead !== undefined ? playhead : localPlayhead
  const sliderTimes = playbackView?.times ?? []
  const sliderLast = Math.max(0, sliderTimes.length - 1)
  let sliderIndex = sliderLast
  if (sliderTimes.length && activePlayhead != null) {
    let low = 0, high = sliderLast, found = 0
    while (low <= high) {
      const mid = (low + high) >> 1
      if (sliderTimes[mid] <= activePlayhead + 1e-9) { found = mid; low = mid + 1 }
      else high = mid - 1
    }
    sliderIndex = found
  }
  const snapshotTime = sliderTimes[sliderIndex]
  const host = useRef<HTMLDivElement>(null), marker = useRef<HTMLDivElement>(null), guide = useRef<HTMLDivElement>(null)
  const chart = useRef<ECharts>(), legend = useRef<Legend>({}), localHit = useRef<Hit>()
  const pointerDown = useRef<number[]>(), repaint = useRef<() => void>()
  const current = useRef(cursor)
  const appliedSnapshotTime = useRef<number | undefined>(undefined)
  const axisPinned = useRef(false)
  const playbackId = useId()
  const [localBrushing, setLocalBrushing] = useState(false), [range, setRange] = useState('')
  const [error, setError] = useState('')
  const [selection, setSelection] = useState<Hit[]>([])
  const shared = useContext(TimeRangeContext)
  const sharedRef = useRef(shared)
  sharedRef.current = shared
  const sharedBrush = shared !== null
  const brushing = sharedBrush ? Boolean(shared.enabled && typeof model !== 'string' && model.brush) : localBrushing
  const brushingRef = useRef(brushing)
  brushingRef.current = brushing
  const owner = useRef(Symbol('plot'))
  const mirroring = useRef(false)
  const mirrored = useRef(false)
  const single = selection.length === 1 ? selection[0] : undefined
  const pinned = useRef<Hit>()
  const [placedPins, setPlacedPins] = useState<PlacedPin[]>([])
  const [stageSize, setStageSize] = useState<[number, number]>([0, 0])
  const [draft, setDraft] = useState<PinDraft | null>(null)
  const pinCtrlRef = useRef(pinController)
  pinCtrlRef.current = pinController
  const plotKeyRef = useRef(plotKey)
  plotKeyRef.current = plotKey
  const activePins = useMemo(
    () => (pinController && plotKey ? pinController.pins.filter(b => b.pin?.plot === plotKey) : []),
    [pinController, plotKey],
  )
  const activePinsRef = useRef(activePins)
  activePinsRef.current = activePins
  const paintPinsRef = useRef<() => void>()

  useLayoutEffect(() => {
    if (typeof model === 'string' || !host.current) return
    const element = host.current
    appliedSnapshotTime.current = undefined
    axisPinned.current = false
    setLocalBrushing(false); setRange(''); setError(''); setSelection([]); setDraft(null)
    legend.current = {}; localHit.current = undefined
    function paintPins() {
      const ec = chart.current
      if (!ec || typeof model === 'string') return
      const w = ec.getWidth(), h = ec.getHeight()
      setStageSize(prev => (prev[0] === w && prev[1] === h ? prev : [w, h]))
      const list = activePinsRef.current
      if (!list.length) {
        setPlacedPins(prev => (prev.length ? [] : prev))
        return
      }
      const next: PlacedPin[] = []
      list.forEach((bookmark, idx) => {
        if (!bookmark.pin) return
        const px = pinPixel(ec, model, legend.current, type, bookmark.pin)
        if (!px) return
        const meta = bookmark.pin.plot === 'map'
          ? (bookmark.time_val != null ? seconds(bookmark.time_val).slice(11, -1) : `${bookmark.pin.x.toFixed(4)}°`)
          : bookmark.pin.plot.startsWith('pie:')
            ? `${bookmark.pin.series} · ${format(bookmark.pin.y)}%`
            : model.timeAxis
              ? `${bookmark.pin.series} · ${model.formatX(bookmark.pin.x).replace(/^\d{4}-\d{2}-\d{2} /, '')}`
              : `${bookmark.pin.series} · ${format(bookmark.pin.y)}`
        next.push({ bookmark, number: idx + 1, x: px[0], y: px[1], meta })
      })
      setPlacedPins(next)
    }
    paintPinsRef.current = paintPins
    function paint() {
      const dot = marker.current, line = guide.current, ec = chart.current
      if (!dot || !line || !ec || typeof model === 'string') return
      dot.hidden = true; line.hidden = true
      if (!model.traces.length) return
      if (current.current != null && model.timeAxis) {
        const x = ec.convertToPixel({ xAxisIndex: 0 }, current.current)
        if (!ec.containPixel(grid, [x, ec.getHeight() / 2])) return
        line.style.transform = `translateX(${x}px)`
        line.hidden = false
      }
      const hit = current.current == null ? localHit.current ?? pinned.current
        : localHit.current?.time === current.current ? localHit.current
        : nearest(ec, model.traces, legend.current, current.current, type)
      if (!hit) return
      const [x, y] = ec.convertToPixel(grid, hit.point)
      if (!ec.containPixel(grid, [x, y])) return
      dot.style.transform = `translate(${x}px, ${y}px)`
      dot.hidden = false
    }
    repaint.current = paint
    function resize() {
      const w = element.clientWidth, h = element.clientHeight
      if (!w || !h || typeof model === 'string') return
      let ec = chart.current
      if (!ec) {
        ec = init(element, undefined, { renderer: 'svg', locale: 'EN' })
        chart.current = ec
        ec.setOption(model.option)
        if (brushingRef.current && model.brush) {
          ec.dispatchAction({ type: 'takeGlobalCursor', key: 'brush', brushOption: { brushType: model.brush } })
        }
        ec.on('datazoom', () => { paint(); paintPins() })
        ec.on('legendselectchanged', event => {
          // ECharts types non-pointer action payloads as unknown.
          const { selected } = event as { selected: Legend }
          legend.current = selected
          setSelection([])
          localHit.current = undefined; paint(); paintPins()
        })
        ec.on('click', event => {
          const ctrl = pinCtrlRef.current
          if (!ctrl?.enabled || ctrl.readOnly || !plotKeyRef.current || typeof model === 'string') return
          if (type === 'pie') {
            const p = event as { name?: string; value?: number; percent?: number }
            if (!p.name || typeof p.value !== 'number') return
            const px = pieSlicePixel(model, legend.current, ec!.getWidth(), ec!.getHeight(), p.name)
            if (!px) return
            const pct = typeof p.percent === 'number' ? p.percent : 0
            setDraft({
              mode: 'create', x: px[0], y: px[1], initialNote: '',
              summary: `${p.name} · ${format(p.value)} (${format(pct)}%)`,
              target: { series: p.name, row_id: null, line_no: null, time_val: null, x: p.value, y: pct, summary: `${p.name} · ${format(p.value)} (${format(pct)}%)` },
            })
          } else if (type === 'box' && model.boxNames && model.boxMedians) {
            const p = event as { dataIndex?: number }
            if (typeof p.dataIndex !== 'number' || !model.boxNames[p.dataIndex]) return
            const name = model.boxNames[p.dataIndex], median = model.boxMedians[p.dataIndex]
            const px = ec!.convertToPixel(grid, [p.dataIndex, median])
            setDraft({
              mode: 'create', x: px[0], y: px[1], initialNote: '',
              summary: `${name} · Median ${format(median)}`,
              target: { series: name, row_id: null, line_no: null, time_val: null, x: p.dataIndex, y: median, summary: `${name} · Median ${format(median)}` },
            })
          }
        })
        ec.on('brushEnd', event => {
          if (mirroring.current) return
          // BrushView returns one Cartesian range in single-brush mode.
          const { areas } = event as { areas: { coordRange: number[] | number[][] }[] }
          const area = areas[0]
          const ctx = sharedRef.current
          mirrored.current = false
          if (!area) {
            setRange(''); setSelection([])
            if (ctx) ctx.setRange(cur => (cur?.owner === owner.current ? null : cur))
            return
          }
          if (model.brush === 'rect') {
            const [[a, b], [c, d]] = area.coordRange as number[][]
            const [start, end] = a <= b ? [a, b] : [b, a]
            const [low, high] = c <= d ? [c, d] : [d, c]
            setSelection(inRange(model.traces, legend.current, [start, end], [low, high]))
            setRange(type === 'heatmap' ? `${end - start + 1} × ${high - low + 1} bins`
              : `ΔX ${format(end - start)}  ·  ΔY ${format(high - low)}${type === 'map' ? ' m' : ''}`)
            if (ctx && model.sharedTimeAxis) {
              ctx.setRange({ owner: owner.current, start, end, axis: model.sharedTimeAxis, origin: ctx.origin })
            }
          } else {
            const [a, b] = area.coordRange as number[]
            const [start, end] = a <= b ? [a, b] : [b, a]
            setSelection(inRange(model.traces, legend.current, [start, end]))
            setRange(`${model.formatX(start)} → ${model.formatX(end)}  ·  Δ ${format(end - start)}`)
            if (ctx && model.sharedTimeAxis) {
              ctx.setRange({ owner: owner.current, start, end, axis: model.sharedTimeAxis, origin: ctx.origin })
            }
          }
        })
      } else ec.resize()
      if (model.fit) ec.setOption(model.fit(w, h))
      paint()
      paintPins()
    }
    resize()
    const observer = new ResizeObserver(resize)
    observer.observe(element)
    return () => {
      observer.disconnect(); chart.current?.dispose()
      chart.current = undefined; repaint.current = undefined; paintPinsRef.current = undefined
    }
  }, [model, type])
  useLayoutEffect(() => {
    const ec = chart.current
    // A time-axis plot already shows the full recording. The playhead only
    // moves its synchronized cursor; never reveal a growing history prefix.
    // Non-time X axes instead show all rows at the selected timestamp.
    if (!ec || !playbackView || typeof model === 'string' || model.timeAxis || snapshotTime == null) return
    if (appliedSnapshotTime.current === snapshotTime) return
    appliedSnapshotTime.current = snapshotTime
    const seriesData = applyPlotPlayback(playbackView, snapshotTime)
    const option: Record<string, unknown> = {
      series: seriesData.map(data => ({ data })),
    }
    if (!axisPinned.current) {
      const bounds = playbackAxisBounds(playbackView, type, model)
      if (bounds.x) option.xAxis = bounds.x
      if (bounds.y) option.yAxis = bounds.y
      axisPinned.current = true
    }
    ec.setOption(option as EChartsOption)
    repaint.current?.()
    paintPinsRef.current?.()
  }, [snapshotTime, playbackView, model, type])
  useEffect(() => () => {
    sharedRef.current?.setRange(cur => (cur?.owner === owner.current ? null : cur))
  }, [])
  useLayoutEffect(() => {
    const ec = chart.current
    if (!ec || typeof model === 'string') return
    const active = shared?.range
    if (active?.owner === owner.current) return
    const clearMirror = () => {
      if (!mirrored.current) return
      mirrored.current = false
      mirroring.current = true
      try { ec.dispatchAction({ type: 'brush', areas: [] }) } finally { mirroring.current = false }
      setRange(''); setSelection([])
    }
    if (!active || !model.sharedTimeAxis || active.axis !== model.sharedTimeAxis) {
      clearMirror()
      return
    }
    const bounds = mappedBounds(active, shared?.origin)
    if (!bounds || (model.xDomain && (bounds[1] < model.xDomain[0] || bounds[0] > model.xDomain[1]))) {
      clearMirror()
      return
    }
    const [start, end] = bounds
    mirrored.current = true
    mirroring.current = true
    try {
      ec.dispatchAction({
        type: 'brush',
        areas: [{ brushType: 'lineX', xAxisIndex: 0, coordRange: [start, end] }],
      })
    } finally {
      mirroring.current = false
    }
    setSelection(inRange(model.traces, legend.current, [start, end]))
    setRange(`${model.formatX(start)} → ${model.formatX(end)}  ·  Δ ${format(end - start)}`)
  }, [shared?.range, shared?.origin, model])
  useLayoutEffect(() => { current.current = cursor; repaint.current?.() }, [cursor])
  useLayoutEffect(() => { pinned.current = single; repaint.current?.() }, [single])
  useLayoutEffect(() => { paintPinsRef.current?.() }, [activePins])
  useLayoutEffect(() => {
    if (!sharedBrush) return
    const ec = chart.current
    if (!ec || typeof model === 'string' || !model.brush) return
    ec.dispatchAction({
      type: 'takeGlobalCursor',
      key: 'brush',
      brushOption: { brushType: brushing ? model.brush : false },
    })
    if (!brushing) {
      mirrored.current = false
      mirroring.current = true
      try { ec.dispatchAction({ type: 'brush', areas: [] }) } finally { mirroring.current = false }
      setRange(''); setSelection([])
    }
  }, [sharedBrush, brushing, model])
  useLayoutEffect(() => {
    if (!sharedBrush && pinController?.enabled && localBrushing) brush(false)
    if (!pinController?.enabled) setDraft(d => (d?.mode === 'create' ? null : d))
  }, [pinController?.enabled])

  if (typeof model === 'string') return <div className="plot-empty" role="status"><ChartIcon size={23} />{model}</div>

  function hitAt(event: PointerEvent<HTMLDivElement>) {
    if (!chart.current || typeof model === 'string' || brushing || !model.traces.length) return
    if (event.target instanceof Element && event.target.closest('.observation-tooltip')) return
    const rect = event.currentTarget.getBoundingClientRect()
    return nearest(chart.current, model.traces, legend.current,
      [event.clientX - rect.left, event.clientY - rect.top], type)
  }
  function hoverReadout(event: PointerEvent<HTMLDivElement>) {
    const row = event.target instanceof Element && event.target.closest<HTMLElement>('[data-track-index]')
    if (!row || (event.relatedTarget instanceof Node && row.contains(event.relatedTarget))) return
    chart.current?.dispatchAction({ type: event.type === 'pointerover' ? 'highlight' : 'downplay',
      seriesIndex: Number(row.dataset.trackIndex) })
  }
  function hover(hit?: Hit) {
    if (localHit.current?.point === hit?.point) return
    localHit.current = hit
    onCursor(hit?.time ?? null)
    repaint.current?.()
  }
  function brush(active: boolean) {
    if (typeof model === 'string') return
    chart.current?.dispatchAction({ type: 'takeGlobalCursor', key: 'brush',
      brushOption: { brushType: active ? model.brush : false } })
    if (!active) {
      mirrored.current = false
      chart.current?.dispatchAction({ type: 'brush', areas: [] })
      setRange('')
      sharedRef.current?.setRange(cur => (cur?.owner === owner.current ? null : cur))
    }
    setSelection([])
    setLocalBrushing(active)
  }
  async function save(extension: 'svg' | 'png') {
    if (!chart.current) return
    setError('')
    const ec = chart.current
    const svg = new Blob([ec.renderToSVGString({ useViewBox: true })], { type: 'image/svg+xml;charset=utf-8' })
    if (extension === 'svg') return downloadBlob(svg, `trace-${type}.svg`)
    try {
      const png = await svgToPng(
        svg, ec.getWidth(), ec.getHeight(), 2,
        'Could not encode this plot. Resize the window and try again.',
      )
      downloadBlob(png, `trace-${type}.png`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not export this plot.')
    }
  }
  const observations = type === 'line' && stable[0].rows[0]?.['@track'] != null
  const pinActive = Boolean(pinController?.enabled && !pinController.readOnly && plotKey)
  const showSlider = sliderTimes.length > 0
  const sliderTime = activePlayhead ?? sliderTimes[sliderIndex] ?? 0
  const sliderTimestamp = showSlider ? seconds(sliderTime) : ''
  const hint = range || (pinActive ? 'Pin mode · Click a data point to add a note · Click a pin to edit'
    : single ? `${observations ? 'Sample' : 'Line'} ${single.line}` : brushing ? 'Drag to select a range' : type === 'pie' ? 'Select categories in the legend'
    : showSlider ? sliderTimestamp
    : model.focusSeries ? `${observations ? `${model.traces.length} tracks · ` : ''}Hover a series or legend to focus · Click legend to hide or show`
    : `${model.traces.length ? 'Click to select · ' : ''}Scroll to zoom · Drag to pan`)

  function openPinAtHit(hit: Hit) {
    if (!chart.current || typeof model === 'string') return
    const [x, y] = hit.point
    const px = chart.current.convertToPixel(grid, type === 'timeline' ? [(x + hit.point[2]) / 2, y] : [x, y])
    let pinX = x, pinY = y
    if (type === 'map' && sets[0]?.ys.length >= 2) {
      const lat = numeric(hit.row[sets[0].ys[0]]), lon = numeric(hit.row[sets[0].ys[1]])
      if (lat != null && lon != null) { pinX = lat; pinY = lon }
    }
    const summary = formatPinAnchor(
      { window_id: '', plot: plotKey || type, series: hit.series, row_id: hit.id, x: pinX, y: pinY },
      hit.time, hit.line, model.timeAxis,
    )
    const target: PinTarget = { series: hit.series, row_id: hit.id, line_no: hit.line, time_val: hit.time, x: pinX, y: pinY, summary }
    setDraft({ mode: 'create', x: px[0], y: px[1], summary, initialNote: '', target })
  }
  function seekSlider(next: number) {
    if (!sliderTimes.length) return
    const clamped = Math.max(0, Math.min(sliderLast, next))
    onCursor(null)
    ;(onPlayhead ?? setLocalPlayhead)(sliderTimes[clamped])
  }
  return <div className="trace-plot" onKeyDown={copyShortcut}>
    <div className="plot-tools">
      <span title={error || hint} role={error ? 'alert' : undefined}>{error || hint}</span>
      {selection.length > 0 && <CopyLogs unit={observations ? 'sample' : 'log'} key={single?.id} count={selection.length} read={() => selectedText(selection)} />}
      {single && onBookmark && <button type="button" title="Bookmark selected log" aria-label="Bookmark selected log"
        onClick={() => onBookmark(single.time, single.line)}><BookmarkPlus size={14} /></button>}
      {!sharedBrush && model.brush && <button type="button" title="Select range" aria-label="Select range" aria-pressed={brushing}
        onClick={() => brush(!brushing)}><ScanLine size={15} /></button>}
      {type !== 'pie' && <button type="button" title="Reset zoom and selection" aria-label="Reset zoom and selection"
        onClick={() => {
          if (!sharedBrush && brushing) brush(false)
          else {
            mirrored.current = false
            mirroring.current = true
            try { chart.current?.dispatchAction({ type: 'brush', areas: [] }) } finally { mirroring.current = false }
            setRange(''); setSelection([])
            sharedRef.current?.setRange(cur => (cur?.owner === owner.current ? null : cur))
          }
          chart.current?.dispatchAction({ type: 'dataZoom', start: 0, end: 100 })
        }}>
        <RotateCcw size={14} /></button>}
      <button type="button" title="Download SVG" onClick={() => save('svg')}><Download size={13} />SVG</button>
      <button type="button" title="Download PNG" onClick={() => save('png')}>PNG</button>
    </div>
    <div className="plot-stage" data-plot-key={plotKey || undefined}>
      <div ref={host} className={`plot-surface${pinActive ? ' pin-active' : ''}`} role="img" tabIndex={-1} aria-label={`Interactive ${type} plot`}
        onPointerOver={observations ? hoverReadout : undefined}
        onPointerOut={observations ? hoverReadout : undefined}
        onPointerMoveCapture={event => { if (!event.buttons) hover(hitAt(event)) }}
        onPointerLeave={() => { pointerDown.current = undefined; hover() }}
        onPointerDownCapture={event => { pointerDown.current = [event.clientX, event.clientY] }}
        onPointerUpCapture={event => {
          const start = pointerDown.current
          pointerDown.current = undefined
          if (!start || event.button !== 0 || Math.hypot(event.clientX - start[0], event.clientY - start[1]) > 4) return
          if (brushing) return
          if (pinActive) {
            const hit = hitAt(event)
            if (hit) {
              hover(hit)
              openPinAtHit(hit)
              return
            }
            if (model.curves?.length && chart.current) {
              const rect = event.currentTarget.getBoundingClientRect()
              const picked = nearestCurve(chart.current, model.curves, legend.current,
                [event.clientX - rect.left, event.clientY - rect.top])
              if (picked) {
                const px = chart.current.convertToPixel(grid, picked.point)
                const [cx, cy] = picked.point
                const summary = `${picked.series} · x=${format(cx)} · y=${format(cy)}`
                setDraft({
                  mode: 'create', x: px[0], y: px[1], summary, initialNote: '',
                  target: { series: picked.series, row_id: null, line_no: null, time_val: null, x: cx, y: cy, summary },
                })
              }
            }
            return
          }
          const hit = hitAt(event)
          hover(hit)
          if (!hit) return
          event.currentTarget.focus({ preventScroll: true })
          const [x, y] = hit.point
          setSelection(type === 'heatmap'
            ? inRange(model.traces, legend.current, [x, x], [y, y]) : [hit])
        }} />
      <div hidden className="plot-guide" ref={guide} />
      <div hidden className="plot-cursor" ref={marker} />
      {pinController && plotKey && (
        <PinOverlay
          pins={placedPins}
          width={stageSize[0]}
          height={stageSize[1]}
          readOnly={pinController.readOnly}
          draft={draft}
          onSelectPin={placed => setDraft({
            mode: 'edit', x: placed.x, y: placed.y, bookmarkId: placed.bookmark.id,
            summary: formatPinAnchor(placed.bookmark.pin!, placed.bookmark.time_val, placed.bookmark.line_no, model.timeAxis),
            initialNote: placed.bookmark.note,
          })}
          onSaveDraft={async note => {
            if (!draft) return
            if (draft.mode === 'create' && draft.target) await pinController.onCreate(plotKey, draft.target, note)
            else if (draft.mode === 'edit' && draft.bookmarkId) await pinController.onEdit(draft.bookmarkId, note)
          }}
          onDeleteDraft={id => pinController.onDelete(id)}
          onCloseDraft={() => setDraft(null)}
        />
      )}
    </div>
    {showSlider && (
      <RoutePlayback
        playbackId={playbackId}
        noun="plot"
        sliderLabel="Timestamp"
        index={sliderIndex}
        last={sliderLast}
        details={sliderTimestamp}
        onSeek={seekSlider}
      />
    )}
  </div>
}
