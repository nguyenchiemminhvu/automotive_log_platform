import { SATELLITE_MAPPING } from '../fieldMapping'
import type { SatelliteColumnMap } from '../types'

interface Props {
  fields: string[]
  mapping: SatelliteColumnMap
  onChange: (mapping: SatelliteColumnMap) => void
}

/** Column mapping for logs whose satellite fields are not in the canonical model. */
export function SatelliteMappingBar({ fields, mapping, onChange }: Props) {
  return <>
    {SATELLITE_MAPPING.map(({ key, label, required }) => (
      <label key={key} className="geo-field" title={required
        ? `Map the ${label} column`
        : 'Optional: absent values are treated as tracked-only (not used in fix)'}>
        <span>{label}</span>
        <select
          className="select"
          aria-label={`${label} column`}
          value={mapping[key] || ''}
          onChange={event => {
            const next = { ...mapping }
            const value = event.target.value
            if (value) next[key] = value
            else delete next[key]
            onChange(next)
          }}
        >
          <option value="">{required ? 'Select…' : 'None (tracked only)'}</option>
          {fields.map(field => <option key={field} value={field}>{field}</option>)}
        </select>
      </label>
    ))}
  </>
}
