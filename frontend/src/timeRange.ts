import { createContext, type Dispatch, type SetStateAction } from 'react'

export type TimeRange = {
  owner: symbol
  start: number
  end: number
  axis: string
  origin?: number | null
}

export const TimeRangeContext = createContext<{
  enabled: boolean
  range: TimeRange | null
  setRange: Dispatch<SetStateAction<TimeRange | null>>
  // undefined: ordinary seconds; null: iTOW without a known UTC origin.
  origin?: number | null
} | null>(null)

export function mappedBounds(range: TimeRange, origin?: number | null): [number, number] | null {
  let offset = 0
  if (range.axis === 'time') {
    if (range.origin !== undefined && origin === undefined && range.origin != null) offset = range.origin
    if (range.origin === undefined && origin !== undefined && range.start >= 1e8) {
      if (origin == null) return null
      offset = -origin
    }
  }
  return [range.start + offset, range.end + offset]
}
