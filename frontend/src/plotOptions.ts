import type {
  DefaultLabelFormatterCallbackParams as Item, EChartsOption, LineSeriesOption,
  SeriesOption, VisualMapComponentOption, XAXisComponentOption, YAXisComponentOption,
} from 'echarts'
import type { PinController } from './chartPins'

type Row = Record<string, number | string | null>
type DataSet = { name: string; profileId: string; rows: Row[]; x: string; ys: string[] }
export type PlotProps = {
  type: string
  sets: DataSet[]
  dark: boolean
  cursor: number | null
  onCursor: (seconds: number | null) => void
  playhead?: number | null
  onPlayhead?: (seconds: number | null) => void
  tolerance?: number
  mean?: number
  clampJitter?: boolean
  onBookmark?: (time: number | null, line: number) => void
  plotKey?: string
  pinController?: PinController
}

// Keep row references outside ECharts: the chart never needs to copy raw log text.
export type Trace = {
  name: string
  profileId: string
  data: number[][]
  rows: Row[]
  // Observation charts insert NaN gaps into their rendered series; trace.data
  // and trace.rows stay one-to-one so playback can still slice by row.
  seriesData?: number[][]
}
type Field = { set: DataSet; key: string; name: string }
type Categories = { type: 'category'; data: string[] }
export type PieRingMeta = {
  name: string
  inner: number
  outer: number
  slices: Array<{ name: string; value: number }>
}
type Layer = {
  series: SeriesOption[]
  tip: (item: Item) => string
  traces?: Trace[]
  legend?: string[]
  x?: Categories
  y?: Categories | Extract<YAXisComponentOption, { type?: 'value' }>
  visual?: VisualMapComponentOption
  fit?: (width: number, height: number) => EChartsOption
  issue?: string
  pie?: PieRingMeta[]
  boxNames?: string[]
  boxMedians?: number[]
  curves?: Array<{ name: string; data: number[][] }>
}
const TIMESTAMP_AXES: Record<string, true> = {
  time: true,
  dlt_client_time: true,
  dlt_monotonic_time: true,
  gps_time_ms: true,
}

export type Model = {
  option: EChartsOption
  focusSeries: boolean
  traces: Trace[]
  // Every trace in series order, including rows without a source-backed @id.
  seriesTraces: Trace[]
  fit?: Layer['fit']
  brush: 'rect' | 'lineX' | false
  timeAxis: boolean
  sharedTimeAxis: string | null
  xDomain?: [number, number]
  formatX: (x: number) => string
  pie?: PieRingMeta[]
  boxNames?: string[]
  boxMedians?: number[]
  curves?: Array<{ name: string; data: number[][] }>
}

export function numeric(value: Row[string] | undefined): number | null {
  if (value == null || (typeof value === 'string' && !value.trim())) return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

export const format = (n: number) => String(Number(n.toPrecision(9)))
const epoch = (n: number) => n > 1e8 && n < 1e10
export function seconds(n: number) {
  if (!epoch(n)) return `${n} s`
  // Date's millisecond resolution would collapse distinct sub-ms log samples.
  const instant = new Date(Math.floor(n) * 1000).toISOString().slice(0, 19)
  const fraction = String(n).split('.')[1] ?? ''
  return `${instant.replace('T', ' ')}.${fraction.padEnd(3, '0')}Z`
}
const shortTime = (n: number) => epoch(n) ? seconds(n).slice(11, -1) : `${format(n)} s`
const truncate = (s: string, limit = 50) => s.length > limit ? `${s.slice(0, limit - 1)}…` : s

function source(row: Row, x?: string) {
  const t = numeric(row.time), line = numeric(row.line)
  return [x !== 'line' && line != null ? `Line ${line}` : '', x !== 'time' && t != null ? seconds(t) : '']
    .filter(Boolean).join('  ·  ')
}

function extent(values: number[]) {
  let min = Infinity, max = -Infinity
  for (const n of values) { min = Math.min(min, n); max = Math.max(max, n) }
  return { min, max }
}

function column({ set, key }: Field) {
  const values: number[] = []
  for (const row of set.rows) {
    const value = numeric(row[key])
    if (value != null) values.push(value)
  }
  return values
}

function pie(sets: DataSet[]): Layer {
  const totals = new Map<string, number>()
  const rings = sets.map(set => {
    // Server aggregates contain only category + count. Raw rows have line and
    // time metadata, even when the user selected a field called "count".
    const first = set.rows[0]
    const weighted = set.ys[0] === 'count' && first && !('line' in first && 'time' in first)
    const key = weighted ? set.x : set.ys[0] || set.x, counts = new Map<string, number>()
    for (const row of set.rows) {
      const weight = weighted ? numeric(row.count) : 1
      if (weight == null || weight <= 0 || row[key] == null || row[key] === '') continue
      const name = String(row[key])
      counts.set(name, (counts.get(name) ?? 0) + weight)
      totals.set(name, (totals.get(name) ?? 0) + weight)
    }
    return { name: `${set.name} · ${key}`, counts }
  }).filter(r => r.counts.size)
  const categories = [...totals.keys()].sort((a, b) => totals.get(b)! - totals.get(a)!)
  const legend = categories.slice(0, 12)
  let other = 'Other'
  while (totals.has(other)) other += ' (grouped)'
  if (categories.length > 12) legend.push(other)
  const step = 61 / rings.length
  const pieMeta: PieRingMeta[] = rings.map(({ name, counts }, i) => ({
    name,
    inner: (16 + i * step) / 100,
    outer: (16 + (i + 0.94) * step) / 100,
    slices: legend.map(category => ({
      name: category,
      value: category === other
        ? categories.slice(12).reduce((sum, k) => sum + (counts.get(k) ?? 0), 0)
        : counts.get(category) ?? 0,
    })),
  }))
  return {
    legend,
    pie: pieMeta,
    series: pieMeta.map(({ name, inner, outer, slices }) => ({
      type: 'pie', name, center: ['50%', '56%'],
      radius: [`${inner * 100}%`, `${outer * 100}%`],
      label: { show: rings.length === 1 && legend.length <= 8, formatter: '{d}%', position: 'inside' },
      minShowLabelAngle: 18,
      emphasis: { focus: 'self' },
      data: slices,
    })),
    tip: p => `${p.seriesName}\n${truncate(p.name)}: ${p.value}  (${p.percent}%)`,
    issue: 'Choose a category field containing values to count.',
  }
}

function box(fields: Field[], colors: string[]): Layer {
  const names: string[] = [], boxes: number[][] = []
  for (const field of fields) {
    const a = column(field).sort((a, b) => a - b)
    if (!a.length) continue
    const quantile = (q: number) => {
      const i = (a.length - 1) * q, left = Math.floor(i)
      return a[left] + (i - left) * (a[Math.ceil(i)] - a[left])
    }
    boxes.push([a[0], quantile(.25), quantile(.5), quantile(.75), a[a.length - 1]])
    names.push(field.name)
  }
  return {
    series: boxes.length ? [{
      type: 'boxplot', boxWidth: [6, 54],
      data: boxes.map((value, i) => {
        const c = colors[i % colors.length]
        return { value, itemStyle: { borderColor: c, color: c + '33', borderWidth: 2 } }
      }),
    }] : [],
    x: { type: 'category', data: names }, legend: [],
    boxNames: names,
    boxMedians: boxes.map(b => b[2]),
    tip: p => [names[p.dataIndex], ...['Min', 'Q1', 'Median', 'Q3', 'Max'].map((k, i) =>
      `${k}   ${format(boxes[p.dataIndex][i])}`)].join('\n'),
  }
}

// Gaussian KDE on the bounded client sample, with Scott's bandwidth.
function density(fields: Field[]): Layer {
  const series: SeriesOption[] = []
  const curves: Array<{ name: string; data: number[][] }> = []
  for (const field of fields) {
    const values = column(field)
    if (values.length < 2) continue
    const { min, max } = extent(values)
    if (min === max) continue
    const avg = values.reduce((s, n) => s + n, 0) / values.length
    const variance = values.reduce((s, n) => s + (n - avg) ** 2, 0) / (values.length - 1)
    const h = Math.sqrt(variance) * values.length ** -.2
    if (!h || !Number.isFinite(h)) continue
    const scale = h * values.length * Math.sqrt(2 * Math.PI)
    const data = Array.from({ length: 129 }, (_, i) => {
      const x = min - 3 * h + i * (max - min + 6 * h) / 128
      let sum = 0
      for (const n of values) sum += Math.exp(-.5 * ((x - n) / h) ** 2)
      return [x, sum / scale]
    })
    series.push({ type: 'line', name: field.name, data, showSymbol: false, areaStyle: { opacity: .12 } })
    curves.push({ name: field.name, data })
  }
  return {
    series, curves, y: { type: 'value', min: 0 },
    tip: p => { const [x, y] = p.value as number[]; return `${p.seriesName}  ·  ${format(x)}\nDensity   ${format(y)}` },
    issue: 'Density needs at least two distinct numeric samples per field.',
  }
}

function scaleLegend(min: number, max: number, seriesIndex: number[], label: string): VisualMapComponentOption {
  return {
    type: 'continuous', seriesIndex, dimension: 2, min, max,
    orient: 'horizontal', left: 'center', bottom: 0, itemWidth: 10, itemHeight: 96,
    text: [`${format(max)} ${label}`, format(min)], calculable: false,
    inRange: { color: ['#527df0', '#13b9ae', '#e7c553', '#f26b45'] },
  }
}

function heatmap(traces: Trace[], time: boolean): Layer {
  const bins = (dim: number, cap: number) => {
    let min = Infinity, max = -Infinity, count = 0
    for (const trace of traces) for (const point of trace.data) {
      min = Math.min(min, point[dim]); max = Math.max(max, point[dim]); count++
    }
    const n = min === max ? 1 : Math.min(cap, Math.ceil(Math.sqrt(count)))
    const step = (max - min) / n
    return {
      index: (v: number) => step ? Math.min(n - 1, Math.floor((v - min) / step)) : 0,
      centers: Array.from({ length: n }, (_, i) => min + (i + .5) * step),
    }
  }
  const bx = bins(0, 50), by = bins(1, 28)
  const cells = new Map<number, { data: number[]; counts: Map<string, number> }>()
  let max = 0
  for (const trace of traces) for (const point of trace.data) {
    const ix = bx.index(point[0]), iy = by.index(point[1]), key = iy * bx.centers.length + ix
    // Retain each row's cell so a timestamp from a different plot can find it.
    point[0] = ix; point[1] = iy
    let cell = cells.get(key)
    if (!cell) { cell = { data: [ix, iy, 0], counts: new Map() }; cells.set(key, cell) }
    max = Math.max(max, ++cell.data[2])
    cell.counts.set(trace.name, (cell.counts.get(trace.name) ?? 0) + 1)
  }
  const points = [...cells.values()]
  return {
    series: [{ type: 'heatmap', data: points.map(cell => cell.data) }], traces, legend: [],
    x: { type: 'category', data: bx.centers.map(time ? shortTime : format) },
    y: { type: 'category', data: by.centers.map(format) }, visual: scaleLegend(0, max, [0], 'samples'),
    tip: p => {
      const { data: [a, b, count], counts } = points[p.dataIndex]
      const cx = bx.centers[a]
      return [`${time ? seconds(cx) : format(cx)}  ×  ${format(by.centers[b])}  ·  ${count} samples`,
        ...Array.from(counts, ([name, n]) => `${name}   ${n}`)].join('\n')
    },
  }
}

export function* geoFixes(rows: Row[], [latKey, lonKey, altKey]: string[], prevLon?: number) {
  if (!latKey || !lonKey || latKey === lonKey) return
  for (const row of rows) {
    const lat = numeric(row[latKey]), lon = numeric(row[lonKey])
    if (lat == null || lon == null || Math.abs(lat) >= 90 || Math.abs(lon) > 180) continue
    // Unwrap successive longitudes at the date line, without sorting fixes.
    prevLon = lon + 360 * Math.round(((prevLon ?? lon) - lon) / 360)
    yield { row, lat, lon, unwrappedLon: prevLon, alt: altKey ? numeric(row[altKey]) : null }
  }
}

// WGS84 ellipsoidal Mercator. Centre and rescale at the first fix so small
// changes retain precision and one axis unit is a metre at the reference latitude.
export interface LocalMeters {
  lon: number
  east: (unwrappedLon: number) => number
  north: (latitude: number) => number
}

export function localMeters(lat: number, lon: number): LocalMeters {
  const rad = Math.PI / 180, e = Math.sqrt(0.0066943799901413165)
  const north = (lat: number) => Math.asinh(Math.tan(lat)) - e * Math.atanh(e * Math.sin(lat))
  const phi = lat * rad, y = north(phi)
  const k = 6378137 * Math.cos(phi) / Math.sqrt(1 - (e * Math.sin(phi)) ** 2)
  return {
    lon,
    east: (unwrappedLon: number) => (unwrappedLon - lon) * rad * k,
    north: (latitude: number) => (north(latitude * rad) - y) * k,
  }
}

function trajectory(sets: DataSet[]): Layer {
  const series: SeriesOption[] = [], traces: Trace[] = [], altSeries: number[] = []
  let origin: LocalMeters | undefined
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, low = Infinity, high = -Infinity
  const tips: ((i: number) => string)[] = []
  for (const { name, profileId, rows, ys } of sets) {
    const [latKey, lonKey, altKey] = ys
    const trace: Trace = { name, profileId, data: [], rows: [] }
    for (const { row, lat, unwrappedLon: lon, alt } of geoFixes(rows, ys, origin?.lon)) {
      origin ??= localMeters(lat, lon)
      const x = origin.east(lon), y = origin.north(lat)
      x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y)
      if (alt != null) { low = Math.min(low, alt); high = Math.max(high, alt) }
      // ECharts infers dimensions from the first fix, which may lack altitude.
      trace.data.push(altKey ? [x, y, alt ?? NaN] : [x, y])
      trace.rows.push(row)
    }
    if (!trace.rows.length) continue
    traces.push(trace)
    series.push({ type: 'line', name, data: trace.data, showSymbol: false, silent: true,
      encode: { x: 0, y: 1 }, lineStyle: { width: 2, opacity: .7 } })
    if (altKey) altSeries.push(series.length)
    tips[series.length] = i => {
      const row = trace.rows[i], alt = trace.data[i][2]
      return [name, `${row[latKey]}°,  ${row[lonKey]}°`, Number.isFinite(alt) ? `${altKey}   ${alt}` : '', source(row)]
        .filter(Boolean).join('\n')
    }
    const last = trace.data.length - 1
    series.push({ type: 'scatter', name, data: trace.data, encode: { x: 0, y: 1 },
      symbolSize: trace.rows.length > 800 ? 4 : 6, itemStyle: { opacity: 1 },
      markPoint: { silent: true, symbol: 'circle', symbolSize: 13,
        label: { show: true, position: 'top', formatter: '{b}', fontSize: 10 },
        data: (last ? [0, last] : [0]).map(i => ({
          name: i === 0 ? 'Start' : 'End', coord: trace.data[i].slice(0, 2),
          itemStyle: { color: i === 0 ? '#17ac85' : '#f47950', borderColor: '#fff', borderWidth: 2 },
        })),
      },
    })
  }
  const visual = high > low ? scaleLegend(low, high, altSeries, 'alt') : undefined
  const bottom = visual ? 70 : 46
  return {
    series, traces, legend: traces.map(t => t.name), visual,
    tip: p => tips[p.seriesIndex ?? 0](p.dataIndex),
    issue: 'Choose latitude then longitude in degrees (−90 < latitude < 90, |longitude| ≤ 180). Altitude is optional.',
    fit: (width, height) => {
      const w = Math.max(1, width - 94), h = Math.max(1, height - 42 - bottom)
      const scale = Math.max((x1 - x0) / w, (y1 - y0) / h) * 1.16 || 50 / Math.min(w, h)
      const bounds = (a: number, b: number, size: number) => ({
        min: (a + b - size * scale) / 2, max: (a + b + size * scale) / 2,
      })
      return {
        grid: { left: 74, right: 20, top: 42, bottom, containLabel: false },
        xAxis: { ...bounds(x0, x1, w), name: 'East (m)', nameLocation: 'middle', nameGap: 28 },
        yAxis: { ...bounds(y0, y1, h), name: 'North (m)', nameGap: 8 },
      }
    },
  }
}

function jitter(lines: LineSeriesOption, tolerance: number, mean: number) {
  lines.markArea = { silent: true, itemStyle: { color: 'rgba(20,174,112,.11)' },
    data: [[{ yAxis: -tolerance }, { yAxis: tolerance }]] }
  lines.markLine = { silent: true, symbol: 'none', label: { position: 'insideEndTop', formatter: '{b}', fontSize: 10 },
    data: [
      { yAxis: 0, name: '0 ms', lineStyle: { color: '#ec6067', type: 'dashed' } },
      ...(tolerance ? [tolerance, -tolerance] : []).map(yAxis => ({ yAxis, name: `${yAxis > 0 ? '+' : ''}${yAxis} ms`,
        lineStyle: { color: '#e59237', type: 'dotted' as const, width: 2 } })),
      { yAxis: mean, name: `Mean ${format(mean)} ms`, label: { position: 'insideStartTop' },
        lineStyle: { color: '#15a478', type: 'dashed', width: 2 } },
    ] }
}

// A satellite or sensor can move between block positions or disappear for several epochs.
// Insert only the breaks needed for rendering. Selection still indexes real rows exclusively.
function observationLines(set: DataSet, dark: boolean): Layer {
  const traces: Trace[] = [], series: LineSeriesOption[] = []
  const groups = new Map<string, Row[]>()
  const ticks = new Map<number, number>()
  for (const row of set.rows) {
    const track = String(row['@track']), x = numeric(row[set.x])
    if (x == null) continue
    if (!ticks.has(x)) ticks.set(x, ticks.size)
    const rows = groups.get(track)
    if (rows) rows.push(row)
    else groups.set(track, [row])
  }
  const labels = Array.from(groups.keys()).sort()
  for (const key of set.ys) for (const label of labels) {
    const name = set.ys.length > 1 ? `${label} · ${key}` : label
    const trace: Trace = { name, profileId: set.profileId, data: [], rows: [] }
    const points: number[][] = []
    let previous = -1
    for (const row of groups.get(label)!) {
      const x = Number(row[set.x]), y = numeric(row[key])
      if (y == null) continue
      const index = ticks.get(x)!
      if (previous >= 0 && index > previous + 1) points.push([NaN, NaN])
      previous = index
      const point = [x, y]
      points.push(point); trace.data.push(point); trace.rows.push(row)
    }
    if (!trace.data.length) continue
    // A six-color palette repeats too quickly for a full sky view.
    const color = `hsl(${Math.round((163 + 137.508 * traces.length) % 360)}, ${dark ? '74%, 65%' : '72%, 40%'})`
    trace.seriesData = points
    traces.push(trace)
    series.push({ type: 'line', name, data: points, showSymbol: trace.data.length <= 100 || points.length > trace.data.length,
      symbol: 'circle', symbolSize: 5, itemStyle: { color }, lineStyle: { width: 1.8, color } })
  }
  return { series, traces, legend: traces.map(t => t.name), tip: p => format((p.value as number[])[1]) }
}

function observationTooltip(items: Item[], set: DataSet, layer: Layer) {
  const panel = document.createElement('div')
  panel.className = layer.fit ? 'observation-tooltip docked' : 'observation-tooltip'
  const heading = document.createElement('strong')
  const x = (items[0].value as number[])[0]
  const field = set.ys.length === 1 ? set.ys[0] : ''
  const title = field === 'snr_dbhz' ? 'SNR (dB-Hz)' : field === 'cno_dbhz' || field === 'cno' ? 'C/N₀ (dB-Hz)' : field
  heading.textContent = [set.x === 'time' ? seconds(x) : `${set.x} ${x}`, title].filter(Boolean).join(' · ')
  panel.append(heading)
  for (const item of items) {
    const [tick, value] = item.value as number[]
    if (tick !== x || !Number.isFinite(value)) continue
    const line = document.createElement('div'), dot = document.createElement('i'), number = document.createElement('b')
    if (layer.fit) line.dataset.trackIndex = String(item.seriesIndex)
    dot.style.backgroundColor = String(item.color)
    number.textContent = layer.tip(item)
    line.append(dot, String(item.seriesName), number)
    panel.append(line)
  }
  return panel
}

function timelineFields(set: DataSet, compare: boolean): Field[] {
  const key = set.ys[0]
  if (set.rows[0]?.['@lane'] == null) return [{ set, key, name: set.name }]
  const lanes = new Map<number, Row[]>()
  for (const row of set.rows) {
    const index = Number(row['@lane'])
    const lane = lanes.get(index)
    if (lane) lane.push(row)
    else lanes.set(index, [row])
  }
  return Array.from(lanes.keys()).sort((a, b) => a - b).map(index => {
    const rows = lanes.get(index)!
    const event = `${index + 1}. ${rows[0]['@event']}`
    return { set: { ...set, rows }, key, name: compare ? `${set.name} · ${event}` : event }
  })
}

function cartesian(type: string, fields: Field[], tolerance: number, mean?: number, clampJitter = true): Layer {
  const traces: Trace[] = [], series: SeriesOption[] = [], keys: string[] = []
  const timeline = type === 'timeline'
  let jitterAxis: Layer['y']
  for (const { set, name, key } of fields) {
    const data: number[][] = [], rows: Row[] = []
    for (const row of set.rows) {
      const x = numeric(row[set.x]), y = timeline && !key ? 0 : numeric(row[key])
      if (x == null || y == null || ((timeline || type === 'histogram') && y < 0)) continue
      data.push(timeline ? [x, traces.length, x + y] : [x, y])
      rows.push(row)
    }
    if (!data.length) continue
    traces.push({ name, profileId: set.profileId, data, rows }); keys.push(set.x)
    if (timeline) {
      series.push({ type: 'custom', name, data, clip: true, encode: { x: [0, 2], y: 1 },
        renderItem: (_, api) => {
          const [left, top] = api.coord([api.value(0), api.value(1)])
          const [right] = api.coord([api.value(2), api.value(1)])
          const span = right - left
          const width = Math.max(1, span)
          return { type: 'rect', shape: { x: span < width ? left - width / 2 : left, y: top - 8,
            width, height: 16, r: 1 },
            style: { fill: api.visual('color'), opacity: .88 } }
        } })
    } else if (type === 'bar' || type === 'histogram') {
      series.push({ type: 'bar', name, data, barMaxWidth: 60, barCategoryGap: type === 'histogram' ? '3%' : '18%',
        itemStyle: { opacity: .84, borderRadius: [2, 2, 0, 0] } })
    } else if (type === 'scatter') {
      series.push({ type: 'scatter', name, data, symbolSize: data.length > 800 ? 4 : 6 })
    } else if (type !== 'heatmap') {
      const line: LineSeriesOption = { type: 'line', name, data, symbol: 'circle', symbolSize: 4,
        showSymbol: data.length <= 100 || type === 'jitter' && data.length <= 1200,
        step: type === 'step' ? 'end' : false, areaStyle: type === 'area' ? { opacity: .15 } : undefined,
        lineStyle: { width: type === 'jitter' ? 1.25 : 1.8 } }
      if (type === 'jitter' && !series.length) {
        const reference = mean ?? data.reduce((sum, p) => sum + p[1], 0) / data.length
        jitter(line, tolerance, reference)
        if (clampJitter && tolerance > 0) {
          const bound = tolerance * 2
          jitterAxis = { type: 'value', min: -bound, max: bound, axisLabel: { formatter: '{value} ms' } }
        } else {
          const bound = Math.max(tolerance, Math.abs(reference)) * 1.16
          jitterAxis = { type: 'value', min: ({ min }) => Math.min(-bound, min), max: ({ max }) => Math.max(bound, max),
            axisLabel: { formatter: '{value} ms' } }
        }
      }
      series.push(line)
    }
  }
  if (type === 'heatmap' && traces.length) return heatmap(traces, keys.every(k => k === 'time'))
  return {
    traces, series, y: timeline ? { type: 'category', data: traces.map(t => t.name) } : jitterAxis,
    legend: timeline ? [] : traces.map(t => t.name),
    tip: p => {
      const i = p.seriesIndex ?? 0, t = traces[i], key = keys[i]
      const [x, y, end] = t.data[p.dataIndex]
      const label = (v: number) => key === 'time' ? seconds(v) : `${key} ${v}`
      const value = timeline ? (end > x ? ` → ${label(end)}` : '') : `  ·  ${y}${type === 'jitter' ? ' ms' : ''}`
      const row = t.rows[p.dataIndex]
      return [t.name, `${label(x)}${value}`, source(row, key), timeline && row.text ? truncate(String(row.text), 80) : '']
        .filter(Boolean).join('\n')
    },
    issue: timeline ? 'Select a valid event X field and, optionally, a nonnegative duration in X units.' : undefined,
  }
}

export function buildPlot(type: string, sets: DataSet[], dark: boolean, tolerance = 25, mean?: number, clampJitter = true): Model | string {
  if (!sets.some(s => s.rows.length)) return 'No samples to plot. Check the source and filters.'
  if (type === 'jitter' && (!Number.isFinite(tolerance) || tolerance < 0 || (mean != null && !Number.isFinite(mean))))
    return 'Use a finite mean and a nonnegative jitter tolerance in milliseconds.'
  const colors = dark ? ['#35cdb8', '#80a3ff', '#f5a455', '#b69aff', '#eb718d', '#86bf54']
    : ['#0e9384', '#4374ee', '#e78326', '#8954d5', '#d34d72', '#699834']
  const text = dark ? '#e6edf5' : '#132030', muted = dark ? '#a5b5ca' : '#586c82'
  const border = dark ? '#2e4055' : '#e3eaf0', panel = dark ? '#151d28' : '#ffffff'
  // Profiles from different sessions can have the same name. Legend selection
  // is keyed by name, so those overlays must have distinct labels.
  if (sets.length > 1 && new Set(sets.map(set => set.name)).size !== sets.length) {
    sets = sets.map((set, i) => ({ ...set, name: `${i + 1} · ${set.name}` }))
  }
  const fields = sets.flatMap(set => type === 'timeline' ? timelineFields(set, sets.length > 1)
    : set.ys.map(key => ({ set, key, name: sets.length === 1 ? key : `${set.name} · ${key}` })))
  const time = !['density', 'map', 'box', 'pie'].includes(type) && sets.every(s => s.x === 'time')
  const formatX = time ? seconds : format
  const observations = type === 'line' && sets.length === 1 && sets[0].rows[0]?.['@track'] != null
  let layer: Layer
  switch (type) {
    case 'pie': layer = pie(sets); break
    case 'map': layer = trajectory(sets); break
    case 'box': layer = box(fields, colors); break
    case 'density': layer = density(fields); break
    case 'line': layer = observations ? observationLines(sets[0], dark) : cartesian(type, fields, tolerance, mean, clampJitter); break
    case 'area': case 'step': case 'bar': case 'histogram': case 'scatter':
    case 'jitter': case 'timeline': case 'heatmap': layer = cartesian(type, fields, tolerance, mean, clampJitter); break
    default: return `Unsupported plot: ${type}`
  }
  if (!layer.series.length) return layer.issue || (time && !sets.some(s => s.rows.some(row => numeric(row.time) != null))
    ? 'No timestamps in these rows. Choose line or another numeric X field.'
    : 'Choose numeric fields with values on the same rows to plot.')
  const map = type === 'map', grid = type !== 'pie', both = map || type === 'scatter' || type === 'heatmap'
  const brush = !grid || type === 'box' ? false : both ? 'rect' : 'lineX'
  const axis = {
    axisLine: { show: true, onZero: false, lineStyle: { color: border } }, axisTick: { show: false },
    nameTextStyle: { color: muted, fontSize: 11 }, splitLine: { show: true, lineStyle: { color: border, width: .8 } },
    splitNumber: 5,
  }
  const labels = { color: muted, fontSize: 11, hideOverlap: true }
  const xAxis: XAXisComponentOption = layer.x
    ? { ...axis, ...layer.x, axisLabel: { ...labels, formatter: (s: string) => truncate(s, 22) } }
    : { ...axis, type: 'value', scale: true, axisLabel: { ...labels, formatter: time ? shortTime : format } }
  // ECharts' default padding for a single value can span decades at Unix epoch scale.
  if (time && !layer.x && layer.traces) {
    const first = layer.traces[0].data[0][0]
    if (layer.traces.every(t => t.data.every(p => p[0] === first && (p[2] ?? first) === first))) {
      xAxis.min = first - .5; xAxis.max = first + .5
    }
  }
  const yAxis: YAXisComponentOption = layer.y?.type === 'category'
    ? { ...axis, ...layer.y, inverse: type === 'timeline',
      axisLabel: { ...labels, formatter: (s: string) => truncate(s, type === 'timeline' ? 32 : 18) } }
    : { ...axis, type: 'value', scale: !['bar', 'histogram', 'area'].includes(type), ...layer.y,
      axisLabel: { ...labels, formatter: format, ...layer.y?.axisLabel } }
  const docked = observations && layer.series.length > 8
  if (docked) {
    // Leave a fixed readout beside the grid so the pointer can reach and scroll it.
    layer.fit = width => ({ grid: { right: Math.min(256, width * .36) } })
  }
  const option: EChartsOption = {
    animation: false, color: colors, backgroundColor: panel, textStyle: { color: text, fontFamily: 'system-ui, sans-serif' },
    legend: { type: 'scroll', show: !layer.legend || !!layer.legend.length, data: layer.legend, top: 3, left: 6, right: 6,
      itemHeight: 8, itemWidth: 16, textStyle: { color: text, fontSize: 11, width: 190, overflow: 'truncate' },
      pageTextStyle: { color: muted }, pageIconColor: colors[0], pageIconSize: 10 },
    tooltip: {
      renderMode: observations ? 'html' : 'richText', enterable: docked, hideDelay: docked ? 600 : 100,
      position: observations ? ([x], _items, _element, _rect, size) => {
        const [width] = size.viewSize
        if (docked) return [width - size.contentSize[0] - 4, 36]
        return [x < width / 2 ? width - size.contentSize[0] - 12 : 12, 38]
      } : undefined,
      confine: true, transitionDuration: 0, borderWidth: 1, borderColor: border,
      backgroundColor: panel, textStyle: { color: text, fontSize: 12, lineHeight: 18 },
      trigger: ['line', 'area', 'step', 'jitter', 'density'].includes(type) ? 'axis' : 'item',
      axisPointer: { lineStyle: { color: muted, type: 'dashed' } },
      formatter: params => {
        const items = Array.isArray(params) ? params : [params]
        return observations ? observationTooltip(items, sets[0], layer) : items.map(layer.tip).join('\n\n')
      },
    },
    visualMap: layer.visual ? { ...layer.visual, textStyle: { color: muted, fontSize: 10 } } : undefined,
    series: layer.series,
  }
  const focusSeries = observations || (!map && !layer.pie && type !== 'timeline' && layer.series.length > 1)
  if (focusSeries) {
    for (const series of layer.series) {
      if (series.type === 'line') {
        series.emphasis = { focus: 'series', lineStyle: { width: 3 } }
        series.blur = { lineStyle: { opacity: .15 }, itemStyle: { opacity: .15 } }
      } else if (series.type === 'bar' || series.type === 'scatter') {
        series.emphasis = { focus: 'series' }
        series.blur = { itemStyle: { opacity: .15 } }
      }
    }
    // Keep the shared tooltip without highlighting every track at the same timestamp.
    option.axisPointer = { triggerEmphasis: false }
    // ECharts disables legend hover when it switches dense charts to a separate hover layer.
    option.hoverLayerThreshold = Infinity
  }
  if (grid) {
    option.xAxis = xAxis; option.yAxis = yAxis
    option.grid = { left: 12, right: 25, top: layer.legend?.length === 0 ? 15 : 36,
      bottom: layer.visual ? 44 : 32, containLabel: true }
    option.dataZoom = [{ type: 'inside', xAxisIndex: 0, filterMode: 'none' }]
    if (both) option.dataZoom.push({ type: 'inside', yAxisIndex: 0, filterMode: 'none' })
    if (!map && !layer.visual) option.dataZoom.push({ type: 'slider', xAxisIndex: 0, filterMode: 'none',
      bottom: 5, height: 14, showDetail: false, brushSelect: false, borderColor: border,
      fillerColor: colors[0] + '21', handleStyle: { color: colors[0], borderColor: colors[0] },
      dataBackground: { lineStyle: { color: muted }, areaStyle: { color: muted } },
    })
    if (brush) option.toolbox = { show: false }
    if (brush) option.brush = { toolbox: [], xAxisIndex: 0, yAxisIndex: 0, brushMode: 'single',
      brushStyle: { borderColor: colors[0], color: colors[0] + '28', borderWidth: 1 }, outOfBrush: { opacity: .22 } }
  }
  // Only source-backed series can be selected. Aggregate bins do not identify a single record.
  const traces = layer.traces?.filter(t => typeof t.rows[0]?.['@id'] === 'number') ?? []
  const curves = layer.curves ?? (!traces.length && layer.traces?.length
    ? layer.traces.map(t => ({ name: t.name, data: t.data })) : undefined)
  const sharedAxis = !layer.x && brush && !map && !['heatmap', 'histogram', 'density', 'box', 'pie'].includes(type)
    && sets.length > 0 && Boolean(TIMESTAMP_AXES[sets[0].x]) && sets.every(s => s.x === sets[0].x) ? sets[0].x : null
  let minX = Infinity, maxX = -Infinity
  if (sharedAxis) {
    for (const trace of layer.traces ?? []) {
      for (const point of trace.data) {
        const left = point[0], right = type === 'timeline' && point.length > 2 ? point[2] : point[0]
        if (left < minX) minX = left
        if (right > maxX) maxX = right
      }
    }
  }
  return {
    option, focusSeries, fit: layer.fit, brush, traces, seriesTraces: layer.traces ?? [], formatX,
    timeAxis: time && type !== 'heatmap',
    sharedTimeAxis: sharedAxis,
    xDomain: minX <= maxX ? [minX, maxX] : undefined,
    pie: layer.pie, boxNames: layer.boxNames, boxMedians: layer.boxMedians, curves,
  }
}
