import { seconds } from './plotOptions'
import type { SatelliteDop } from './types'

/** Colorblind-safe constellation colors (Okabe–Ito based). */
export const SATELLITE_COLORS: Readonly<Record<string, string>> = {
  GPS: '#0072B2',
  GLONASS: '#D55E00',
  Galileo: '#CC79A7',
  BeiDou: '#E69F00',
  QZSS: '#009E73',
  SBAS: '#8C8C8C',
  NavIC: '#56B4E9',
  IMES: '#B79F00',
  GNSS: '#5B6C7D',
}
const FALLBACK_COLORS = ['#56B4E9', '#E69F00', '#009E73', '#CC79A7', '#F0E442', '#8C8C8C']

export function constellationColor(name: string): string {
  const known = SATELLITE_COLORS[name]
  if (known) return known
  let hash = 0
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0
  return FALLBACK_COLORS[hash % FALLBACK_COLORS.length]
}

/** Readable text color for a solid marker filled with `background` (hex). */
export function textColorFor(background: string): string {
  const match = /^#([0-9a-f]{6})$/i.exec(background)
  if (!match) return '#ffffff'
  const value = parseInt(match[1], 16)
  const channels = [(value >> 16) & 255, (value >> 8) & 255, value & 255]
    .map(channel => {
      const s = channel / 255
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
    })
  const luminance = 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
  return luminance > 0.45 ? '#0b1118' : '#ffffff'
}

// Polar geometry: elevation 90° at the center, 0° on the outer perimeter.
export const ELEVATION_MAX_DEG = 90
export const ELEVATION_RINGS = [0, 15, 30, 45, 60, 75] as const
export const AZIMUTH_SPOKES = [
  { deg: 0, label: 'N' }, { deg: 45, label: 'NE' }, { deg: 90, label: 'E' }, { deg: 135, label: 'SE' },
  { deg: 180, label: 'S' }, { deg: 225, label: 'SW' }, { deg: 270, label: 'W' }, { deg: 315, label: 'NW' },
] as const

export function polarPoint(cx: number, cy: number, radius: number, elevationDeg: number, azimuthDeg: number) {
  const elevation = Math.max(0, Math.min(ELEVATION_MAX_DEG, elevationDeg))
  const r = radius * (1 - elevation / ELEVATION_MAX_DEG)
  const azimuth = ((azimuthDeg % 360) + 360) % 360
  const radians = azimuth * Math.PI / 180
  return { x: cx + r * Math.sin(radians), y: cy - r * Math.cos(radians), r }
}

// Signal strength (C/N0, dB-Hz) -> marker radius in pixels.
export const CN0_MIN_DBHZ = 10
export const CN0_MAX_DBHZ = 50
export const MARKER_RADIUS_MIN = 6
export const MARKER_RADIUS_MAX = 18

export function satelliteRadius(cn0: number | null): number {
  if (cn0 == null || !Number.isFinite(cn0)) return MARKER_RADIUS_MIN
  const clamped = Math.max(CN0_MIN_DBHZ, Math.min(CN0_MAX_DBHZ, cn0))
  const ratio = (clamped - CN0_MIN_DBHZ) / (CN0_MAX_DBHZ - CN0_MIN_DBHZ)
  return MARKER_RADIUS_MIN + ratio * (MARKER_RADIUS_MAX - MARKER_RADIUS_MIN)
}

// DOP color coding thresholds.
export const DOP_GOOD_MAX = 2
export const DOP_MODERATE_MAX = 5
export const DOP_COLORS = {
  good: '#1f9d6b', moderate: '#c58a00', poor: '#de5248', na: '#8a97a8',
} as const

export type DopTone = keyof typeof DOP_COLORS

export function dopTone(value: number | null | undefined): DopTone {
  if (value == null || !Number.isFinite(value)) return 'na'
  if (value <= DOP_GOOD_MAX) return 'good'
  if (value <= DOP_MODERATE_MAX) return 'moderate'
  return 'poor'
}

export const DOP_METRICS: ReadonlyArray<{ key: keyof SatelliteDop; label: string }> = [
  { key: 'pdop', label: 'PDOP' }, { key: 'hdop', label: 'HDOP' }, { key: 'vdop', label: 'VDOP' },
]

// Time playback: optional short faded trails over recent epochs.
export const TRAIL_EPOCHS = 5
export const TRAIL_BASE_OPACITY = 0.38
export const TRAIL_MIN_OPACITY = 0.06

export interface SatelliteTheme {
  panel: string
  grid: string
  gridStrong: string
  text: string
  muted: string
  border: string
}

/** Explicit colors keep exported SVG/PNG self-contained (no CSS variables). */
export function satelliteTheme(dark: boolean): SatelliteTheme {
  return dark
    ? { panel: '#151d28', grid: '#2e4055', gridStrong: '#43566e', text: '#e6edf5', muted: '#a5b5ca', border: '#2e4055' }
    : { panel: '#ffffff', grid: '#e3eaf0', gridStrong: '#c8d4e0', text: '#132030', muted: '#586c82', border: '#e3eaf0' }
}

export function epochTimeLabel(timestamp: number | null, index: number): string {
  if (timestamp == null || !Number.isFinite(timestamp)) return `Epoch ${index + 1}`
  return seconds(timestamp)
}
