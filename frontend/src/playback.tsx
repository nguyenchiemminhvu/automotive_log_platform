import { createContext, useContext, useState } from 'react'

export type PlaybackContextValue = {
  playing: boolean
  rate: number
  owner: string | null
  start: (owner: string) => void
  stop: () => void
  setRate: (rate: number) => void
}

export const PlaybackContext = createContext<PlaybackContextValue | null>(null)

/**
 * One playback clock is shared by every synchronized window. The window that
 * started playback drives the shared time cursor; the others follow it.
 * A local fallback keeps standalone controls usable outside App.
 */
export function usePlaybackControl(id: string): PlaybackContextValue {
  const shared = useContext(PlaybackContext)
  const [localPlaying, setLocalPlaying] = useState(false)
  const [localRate, setLocalRate] = useState(5)
  if (shared) return shared
  return {
    playing: localPlaying,
    rate: localRate,
    owner: localPlaying ? id : null,
    start: (owner) => {
      if (owner === id) setLocalPlaying(true)
    },
    stop: () => setLocalPlaying(false),
    setRate: setLocalRate,
  }
}
