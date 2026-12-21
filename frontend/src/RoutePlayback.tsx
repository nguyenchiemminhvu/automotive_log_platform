import { useLayoutEffect, useRef, useState } from 'react'
import { Pause, Play } from 'lucide-react'
import type { PinController } from './chartPins'
import type { FlatRow } from './types'

export interface RouteProps {
  profileId: string
  unit: 'log' | 'epoch' | 'sample'
  rows: FlatRow[]
  fields: string[]
  cursor: number | null
  onCursor: (time: number | null) => void
  onBookmark: (time: number | null, line: number) => void
  pinController?: PinController
}

interface PlaybackProps {
  index: number
  last: number
  details: string
  playing: boolean
  setPlaying: (playing: boolean) => void
  onSeek: (index: number) => void
}

export function RoutePlayback({ index, last, details, playing, setPlaying, onSeek }: PlaybackProps) {
  const [rate, setRate] = useState(5)
  const seek = useRef(onSeek)
  useLayoutEffect(() => { seek.current = onSeek }, [onSeek])
  useLayoutEffect(() => {
    if (!playing) return
    // Manual seeks pause playback. Read the start index once per run or speed change.
    let next = index
    const timer = window.setInterval(() => {
      next++
      seek.current(next)
      if (next === last) {
        window.clearInterval(timer)
        setPlaying(false)
      }
    }, 1000 / rate)
    return () => window.clearInterval(timer)
  }, [playing, last, rate, setPlaying])

  const action = playing ? 'Pause route' : last && index === last ? 'Replay route' : 'Play route'
  return <div className="plot-tools geo-playback">
    <button type="button" title={action} aria-label={action} disabled={!last} onClick={() => {
      if (!playing) onSeek(index === last ? 0 : index)
      setPlaying(!playing)
    }}>
      {playing ? <Pause size={15} /> : <Play size={15} />}
    </button>
    <input type="range" min={1} max={last + 1} step={1} value={index + 1} disabled={!last}
      aria-label="Route point" aria-valuetext={`Point ${index + 1} of ${last + 1} · ${details}`}
      onPointerDown={() => setPlaying(false)}
      onChange={event => {
        setPlaying(false)
        onSeek(event.currentTarget.valueAsNumber - 1)
      }} />
    <output>{index + 1} / {last + 1}</output>
    <select className="select" aria-label="Playback speed" title="Route points per second" disabled={!last}
      value={rate} onChange={event => setRate(Number(event.target.value))}>
      {[1, 2, 5, 10, 20].map(speed => <option key={speed} value={speed}>{speed} pts/s</option>)}
    </select>
  </div>
}
