import { useId, useLayoutEffect, useRef } from 'react'
import { Pause, Play } from 'lucide-react'
import type { PinController } from './chartPins'
import { usePlaybackControl } from './playback'
import type { FlatRow } from './types'

export interface RouteProps {
  profileId: string
  unit: 'log' | 'epoch' | 'sample'
  rows: FlatRow[]
  fields: string[]
  cursor: number | null
  onCursor: (time: number | null) => void
  playhead?: number | null
  onPlayhead?: (time: number | null) => void
  onBookmark: (time: number | null, line: number) => void
  pinController?: PinController
}

interface PlaybackProps {
  index: number
  last: number
  details: string
  playbackId?: string
  noun?: string
  sliderLabel?: string
  onSeek: (index: number) => void
}

export function RoutePlayback({
  index, last, details, playbackId, noun = 'route', sliderLabel = `${noun} point`, onSeek,
}: PlaybackProps) {
  const generatedId = useId()
  const id = playbackId ?? `playback:${generatedId}`
  const { playing, rate, owner, start, stop, setRate } = usePlaybackControl(id)
  const safeIndex = Math.max(0, Math.min(last, index))
  const seek = useRef(onSeek)
  const stopRef = useRef(stop)
  const ownerRef = useRef(owner)
  useLayoutEffect(() => { seek.current = onSeek }, [onSeek])
  useLayoutEffect(() => { stopRef.current = stop }, [stop])
  useLayoutEffect(() => { ownerRef.current = owner }, [owner])

  // Only the control that started playback runs the interval. Other windows
  // follow the shared cursor/playhead in lockstep and show the same Pause state.
  const driving = playing && owner === id
  useLayoutEffect(() => {
    if (!driving) return
    // Manual seeks pause playback. Read the start index once per run or speed change.
    let next = safeIndex
    const timer = window.setInterval(() => {
      next++
      seek.current(next)
      if (next >= last) {
        window.clearInterval(timer)
        stopRef.current()
      }
    }, 1000 / rate)
    return () => window.clearInterval(timer)
    // Deliberately omit safeIndex: advancing the playhead must not restart the interval.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [driving, last, rate])

  useLayoutEffect(() => () => {
    if (ownerRef.current === id) stopRef.current()
  }, [id])

  const action = playing ? `Pause ${noun}` : last && safeIndex === last ? `Replay ${noun}` : `Play ${noun}`
  return <div className="plot-tools geo-playback">
    <button type="button" title={action} aria-label={action} disabled={!last} onClick={() => {
      if (playing) {
        stop()
        return
      }
      onSeek(safeIndex === last ? 0 : safeIndex)
      start(id)
    }}>
      {playing ? <Pause size={15} /> : <Play size={15} />}
    </button>
    <input type="range" min={1} max={last + 1} step={1} value={safeIndex + 1} disabled={!last}
      aria-label={sliderLabel} aria-valuetext={`Point ${safeIndex + 1} of ${last + 1} · ${details}`}
      onPointerDown={() => stop()}
      onChange={event => {
        stop()
        onSeek(event.currentTarget.valueAsNumber - 1)
      }} />
    <output title={`Point ${safeIndex + 1} of ${last + 1} · ${details}`}>
      {`${safeIndex + 1} / ${last + 1}`}
    </output>
    <select className="select" aria-label="Playback speed" title={`${noun} points per second`} disabled={!last}
      value={rate} onChange={event => setRate(Number(event.target.value))}>
      {[1, 2, 5, 10, 20].map(speed => <option key={speed} value={speed}>{speed} pts/s</option>)}
    </select>
  </div>
}
