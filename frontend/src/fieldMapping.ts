import type { SatelliteColumnKey, SatelliteColumnMap } from './types'

export interface FieldGuess {
  key: SatelliteColumnKey
  label: string
  required: boolean
  candidates: readonly string[]
}

/** Normalize a column label so `sv_id`, `SV ID` and `svId` compare equal. */
export function normalizeFieldName(value: string) {
  return value.toLowerCase().replace(/[^a-z0-9]/g, '')
}

/** First field whose normalized name is one of the candidate names. */
export function findField(fields: readonly string[], candidates: readonly string[]) {
  const allowed = new Set(candidates)
  return fields.find(field => allowed.has(normalizeFieldName(field)))
}

export const SATELLITE_MAPPING: readonly FieldGuess[] = [
  {
    key: 'constellation', label: 'Constellation', required: true,
    candidates: ['constellation', 'constellationname', 'satelliteconstellation', 'talker', 'talkerid',
      'gnss', 'gnssid', 'gnsssystem', 'system', 'systemid', 'const', 'satsystem', 'satellitesystem', 'sys'],
  },
  {
    key: 'sv_id', label: 'SV ID', required: true,
    candidates: ['svid', 'sv', 'prn', 'satelliteid', 'satellite', 'sat', 'satid', 'svnumber',
      'satelliteprn', 'spacevehicle', 'spacevehicleid'],
  },
  {
    key: 'cn0_dbhz', label: 'C/N₀', required: true,
    candidates: ['cn0dbhz', 'cn0', 'cnodbhz', 'cno', 'snrdbhz', 'snr', 'signalstrength', 'signallevel',
      'cn0db', 'ss', 'rssi'],
  },
  {
    key: 'azimuth_deg', label: 'Azimuth', required: true,
    candidates: ['azimuthdeg', 'azimuth', 'azimdeg', 'azim', 'azdeg', 'az', 'azimuthangle'],
  },
  {
    key: 'elevation_deg', label: 'Elevation', required: true,
    candidates: ['elevationdeg', 'elevation', 'elevdeg', 'elev', 'eldeg', 'el', 'elevationangle'],
  },
  {
    key: 'used_in_fix', label: 'Used in fix (optional)', required: false,
    candidates: ['usedinfix', 'svused', 'usedinsolution', 'fixused', 'used', 'usedflag', 'fixstatus', 'insolution'],
  },
] as const

export const SATELLITE_MAPPING_KEYS = SATELLITE_MAPPING.map(item => item.key)
export const SATELLITE_REQUIRED_KEYS = SATELLITE_MAPPING.filter(item => item.required).map(item => item.key)

/** Guess the satellite column mapping from profile fields; users may override each select. */
export function guessSatelliteColumns(fields: readonly string[]): SatelliteColumnMap {
  const mapping: SatelliteColumnMap = {}
  for (const item of SATELLITE_MAPPING) {
    const field = findField(fields, item.candidates)
    if (field) mapping[item.key] = field
  }
  return mapping
}

export function satelliteMappingComplete(mapping: SatelliteColumnMap | undefined): boolean {
  return SATELLITE_REQUIRED_KEYS.every(key => Boolean(mapping?.[key]))
}

/** Latitude, longitude and optional altitude columns of a GNSS profile. */
export function guessGeoFields(fields: readonly string[]): string[] {
  const lat = findField(fields, ['lat', 'latitude', 'latdeg', 'gpslat', 'gnsslat', 'poslat']) || ''
  const lon = findField(fields, ['lon', 'lng', 'longitude', 'londeg', 'gpslon', 'gnsslon', 'poslon']) || ''
  const alt = findField(fields, ['hmsl', 'alt', 'altitude', 'height', 'altm', 'altitudem', 'mslheight'])
    || findField(fields, ['heightellipsoidm', 'ellipsheight'])
  return alt ? [lat, lon, alt] : [lat, lon]
}

/** Preferred signal fields for repeated GNSS observations. */
export const GNSS_SIGNAL_CANDIDATES = [
  'cno_dbhz', 'snr_dbhz', 'cno', 'data_value', 'frequency_hz', 'value', 'usage',
  'rx_bytes', 'noise_per_ms', 'elev_deg', 'elevation_deg', 'health', 'state', 'sv_health',
] as const
