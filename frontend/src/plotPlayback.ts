import { numeric, type Model, type Trace } from './plotOptions'

type Row = Trace['rows'][number]

interface TraceSnapshot {
  trace: Trace
  fullData: number[][]
  fullRows: Row[]
  seriesData: number[][] | null
  indicesByTime: Map<number, number[]>
}

export interface PlotPlaybackView {
  times: number[]
  snapshots: TraceSnapshot[]
}

export interface PlotAxisBounds {
  x?: { min: number; max: number }
  y?: { min: number; max: number }
}

/**
 * Precompute the full-data references and timestamp buckets once. A non-time
 * X-axis chart can then show the complete snapshot for one timestamp without
 * scanning the recording or rebuilding its chart model on every slider tick.
 */
export function buildPlaybackView(model: Model): PlotPlaybackView | null {
  if (!model.seriesTraces.length) return null
  const timeSet = new Set<number>()
  const snapshots = model.seriesTraces.map(trace => {
    const fullData = trace.data
    const fullRows = trace.rows
    const indicesByTime = new Map<number, number[]>()
    for (let i = 0; i < fullRows.length; i++) {
      const time = numeric(fullRows[i].time)
      if (time == null) continue
      timeSet.add(time)
      const indices = indicesByTime.get(time)
      if (indices) indices.push(i)
      else indicesByTime.set(time, [i])
    }
    return {
      trace,
      fullData,
      fullRows,
      seriesData: trace.seriesData ?? null,
      indicesByTime,
    }
  })
  const times = Array.from(timeSet).sort((a, b) => a - b)
  return { times, snapshots }
}

function observationSeries(snapshot: TraceSnapshot, timestamp: number) {
  const source = snapshot.seriesData
  if (!source) return null
  const out: number[][] = []
  let rowIndex = -1
  for (const point of source) {
    if (Number.isNaN(point[0])) {
      if (out.length) out.push(point)
      continue
    }
    rowIndex++
    if (numeric(snapshot.fullRows[rowIndex]?.time) === timestamp) out.push(point)
  }
  while (out.length && Number.isNaN(out[out.length - 1][0])) out.pop()
  return out
}

/**
 * Select rows from exactly one timestamp. This is used for charts whose X-axis
 * is not time (for example satellite ID vs. C/N₀), so one slider position
 * renders the full instantaneous state rather than a cumulative prefix.
 */
export function applyPlotPlayback(view: PlotPlaybackView, timestamp: number): number[][][] {
  return view.snapshots.map(snapshot => {
    const indices = snapshot.indicesByTime.get(timestamp) ?? []
    const { trace, fullData, fullRows } = snapshot
    if (indices.length === fullRows.length) {
      trace.data = fullData
      trace.rows = fullRows
      return observationSeries(snapshot, timestamp) ?? snapshot.seriesData ?? fullData
    }
    const data = indices.map(index => fullData[index])
    const rows = indices.map(index => fullRows[index])
    trace.data = data
    trace.rows = rows
    return observationSeries(snapshot, timestamp) ?? data
  })
}

function padBounds(min: number, max: number, ratio: number, single: number) {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return undefined
  if (min === max) {
    const delta = single || 1
    return { min: min - delta, max: max + delta }
  }
  const delta = (max - min) * ratio
  return { min: min - delta, max: max + delta }
}

/**
 * Keep a non-time chart's axes stable while switching between timestamp
 * snapshots, avoiding repeated rescaling during playback.
 */
export function playbackAxisBounds(view: PlotPlaybackView, type: string, model: Model): PlotAxisBounds {
  if (!view.snapshots.length) return {}
  let xMin = Infinity
  let xMax = -Infinity
  let yMin = Infinity
  let yMax = -Infinity
  for (const snapshot of view.snapshots) {
    for (const point of snapshot.fullData) {
      const left = point[0]
      const right = type === 'timeline' && point.length > 2 ? point[2] : left
      if (Number.isFinite(left)) {
        if (left < xMin) xMin = left
        if (left > xMax) xMax = left
      }
      if (Number.isFinite(right)) {
        if (right < xMin) xMin = right
        if (right > xMax) xMax = right
      }
      const y = point[1]
      if (Number.isFinite(y)) {
        if (y < yMin) yMin = y
        if (y > yMax) yMax = y
      }
    }
  }
  const rawX = Array.isArray(model.option.xAxis) ? model.option.xAxis[0] : model.option.xAxis
  const rawY = Array.isArray(model.option.yAxis) ? model.option.yAxis[0] : model.option.yAxis
  const xAxis = rawX as { type?: string } | undefined
  const yAxis = rawY as { type?: string; scale?: boolean } | undefined
  const bounds: PlotAxisBounds = {}
  if (xAxis?.type !== 'category') {
    bounds.x = padBounds(xMin, xMax, 0.02, 0.5)
  }
  if (yAxis && yAxis.type !== 'category') {
    if (yAxis.scale === false) {
      yMin = Math.min(0, yMin)
      yMax = Math.max(0, yMax)
    }
    bounds.y = padBounds(yMin, yMax, 0.05, Math.max(Math.abs(yMin) * 0.05, Math.abs(yMax) * 0.05, 1))
  }
  return bounds
}
