import { useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Columns3, Filter, MapPin, Play, Satellite, X } from 'lucide-react';
import { describeConditions, type FileRecord, type MatcherConfig, type ProfileRecord } from '../types';
import { ConditionEditor } from './MatcherBar';

const groups: [string, RegExp][] = [
  ['Position', /^(lat|lon|altitude_m|height_ellipsoid_m|geoid_separation_m)$/],
  ['Motion', /^(speed(_3d)?_mps|vel_|heading(_vehicle)?_deg|roll_deg|pitch_deg|yaw_deg|magnetic_declination_deg)/],
  ['IMU', /^(gyro_|acc_)/],
  ['DOP', /dop$/],
  ['Clock', /^(time_|date_|utc_|itow_|gps_time_)/],
  ['Accuracy', /(_acc_|_sigma_|_rms_|semi_major_orientation)/],
  ['Fix & satellites', /.*/],
];

interface Props {
  file: FileRecord;
  model?: string;
  onModel: (name: string) => void;
  fields: string[];
  rules: MatcherConfig['field_rules'];
  onRules: (rules: MatcherConfig['field_rules']) => void;
  profile?: ProfileRecord;
  running: boolean;
  readOnly?: boolean;
  onFields: (fields: string[]) => void;
  onRun: () => void;
  onRoute: () => void;
}

export function GnssBar({ file, model, onModel, fields, rules, onRules, profile, running, readOnly, onFields, onRun, onRoute }: Props) {
  const [panel, setPanel] = useState<'columns' | 'conditions' | null>(profile ? null : 'columns');
  const open = panel === 'columns';
  const types = useMemo(() => Object.keys(file.message_types).sort(), [file.message_types]);
  const summary = model ? file.message_types[model] : undefined;
  const available = summary?.fields ?? file.epoch_fields;
  const grouped = useMemo(() => {
    if (model) return [{ label: model, keys: available }];
    const columns = groups.map(([label]) => ({ label, keys: [] as string[] }));
    for (const key of available) {
      columns[groups.findIndex(([, pattern]) => pattern.test(key))].keys.push(key);
    }
    return columns.filter(group => group.keys.length);
  }, [available, model]);
  const textFields = summary ? summary.text_fields : file.epoch_text_fields;
  const expectedClock = file.format === 'UBX' ? 'itow' : model ? 'positioning' : undefined;
  const changed = profile && (profile.config.epoch_fields?.join() !== fields.join()
    || JSON.stringify(profile.config.field_rules ?? []) !== JSON.stringify(rules)
    || (expectedClock && profile.config.clock !== expectedClock)
    || (summary?.fields.includes('block') && !profile.config.subpackets));
  const incomplete = rules.some(rule => !rule.condition?.value.trim());
  const count = summary?.samples ?? file.indexed_records;
  const conditionSummary = describeConditions({ field_rules: rules });
  const route = profile?.numeric_fields.includes('lat') && profile.numeric_fields.includes('lon');

  function toggle(keys: string[]) {
    const selected = new Set(fields);
    const remove = keys.every(key => selected.has(key));
    for (const key of keys) {
      if (remove) selected.delete(key);
      else selected.add(key);
    }
    onFields(available.filter(key => selected.has(key)));
  }

  return <>
    <div className="matcher-strip gnss-strip">
      <strong><Satellite size={14} /> {file.format}</strong>
      <select className="select" aria-label="GNSS data source" value={model || ''} disabled={running || readOnly}
        title={readOnly ? 'View-only share links cannot change the data source' : undefined}
        onChange={e => { setPanel('columns'); onModel(e.target.value); }}>
        <option value="" disabled={!file.indexed_records}>Positioning epochs</option>
        <optgroup label="Decoded messages">
          {types.map(name => <option key={name} value={name}>{name} ({file.message_types[name].count.toLocaleString()})</option>)}
        </optgroup>
      </select>
      <span>{profile?.status === 'ready' && profile.match_count !== count && `${profile.match_count.toLocaleString()} of `}
        {count.toLocaleString()} {model ? 'samples' : 'epochs'}</span>
      <button type="button" className="btn btn-xs" aria-expanded={open} disabled={readOnly}
        title={readOnly ? 'View-only share links cannot change columns' : undefined}
        onClick={() => setPanel(open ? null : 'columns')}>
        <Columns3 size={12} /> Columns {fields.length}/{available.length}
        {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
      </button>
      <button type="button" className="btn btn-xs" aria-expanded={panel === 'conditions'} disabled={readOnly}
        title={readOnly ? 'View-only share links cannot change conditions' : conditionSummary || 'Require or exclude rows by extracted values'}
        onClick={() => setPanel(panel === 'conditions' ? null : 'conditions')}>
        <Filter size={12} /> Conditions{rules.length ? ` (${rules.length})` : ''}
      </button>
      <button type="button" className="btn btn-primary btn-xs" disabled={running || incomplete || !fields.length || file.status !== 'ready' || readOnly}
        title={readOnly ? 'View-only share links cannot run extraction' : undefined}
        onClick={() => { setPanel(null); onRun(); }}>
        <Play size={11} /> {running ? 'Running…' : 'Extract'}
      </button>
      {changed && <span className="pill pill-warn">Extract to apply changes</span>}
      {route && !changed && <button type="button" className="btn btn-xs" onClick={() => { setPanel(null); onRoute(); }}>
        <MapPin size={12} /> Route
      </button>}
    </div>
    {panel === 'conditions' && <div className="matcher-drawer gnss-columns">
      <div>
        <select className="select" aria-label="Add column condition" value="" disabled={rules.length >= 64}
          onChange={e => {
            const name = e.target.value;
            onRules([...rules, { field_name: name, source_label: name,
              value_type: name === 'time' ? 'timestamp' : textFields?.includes(name) ? 'text' : 'number',
              condition: { mode: 'require', operator: 'eq', value: '' } }]);
          }}>
          <option value="" disabled>Add column condition…</option>
          {['time', ...fields].map(name => <option key={name} value={name}
            disabled={rules.some(rule => rule.field_name === name)}>{name}</option>)}
        </select>
        {rules.length > 0 && <button type="button" className="btn btn-xs" onClick={() => onRules([])}>Clear conditions</button>}
        <span>Rows must meet every Require and match no Exclude. Missing values fail Require only.</span>
      </div>
      {rules.map(rule => (
        <div key={rule.field_name}>
          <strong>{rule.field_name}</strong>
          <ConditionEditor field={rule} onChange={condition => condition
            ? onRules(rules.map(item => item === rule ? { ...rule, condition } : item))
            : onRules(rules.filter(item => item !== rule))} />
          <button type="button" className="btn btn-xs btn-icon" aria-label={`Remove condition for ${rule.field_name}`}
            onClick={() => onRules(rules.filter(item => item !== rule))}><X size={12} /></button>
        </div>
      ))}
      {incomplete && <span>Enter a value for each condition to extract.</span>}
    </div>}
    {open && available.length > 0 && <div className="matcher-drawer gnss-columns">
      <div>
        <button type="button" className="btn btn-xs" onClick={() => onFields(available)}>All</button>
        <button type="button" className="btn btn-xs" onClick={() => onFields([])}>Clear</button>
        <span>{summary ? (summary.timed ? (file.format === 'UBX' ? 'Shared iTOW time (s).' : 'Shared positioning time (s).')
          : 'No shared timestamp. Plot by sample number.')
          : (file.format === 'UBX' ? 'Time (s, iTOW) is always included.' : 'Time (s) is always included.')} Select a group or individual columns.</span>
      </div>
      {grouped.map(({ label, keys }) => {
        return <div key={label} role="group" aria-label={label}>
          <button type="button" className="btn btn-xs" onClick={() => toggle(keys)}>{label}</button>
          {keys.map(key => <button type="button" key={key} onClick={() => toggle([key])}
            aria-pressed={fields.includes(key)} className={`chip ${fields.includes(key) ? 'selected' : ''}`}>
            {key}
          </button>)}
        </div>;
      })}
    </div>}
  </>;
}
