import { SATELLITE_MAPPING_KEYS } from './fieldMapping';
import { comparisonLabels, type FieldCondition, type MatcherConfig, type PatternRecord, type SessionDetail, type WindowState, type WorkspaceLayout } from './types';

type SavedPattern = Pick<PatternRecord, 'name' | 'category' | 'config' | 'regex' | 'flags'>;

const isString = (value: unknown) => typeof value === 'string';
const isObject = (value: unknown) => value !== null && typeof value === 'object' && !Array.isArray(value);
const SATELLITE_KEYS = new Set<string>(SATELLITE_MAPPING_KEYS);

function validSatelliteColumns(columns: unknown) {
  if (columns === undefined) return true;
  if (!isObject(columns)) return false;
  return Object.entries(columns as Record<string, unknown>).every(([key, value]) =>
    SATELLITE_KEYS.has(key) && isString(value));
}

function validCondition(rule?: FieldCondition, text = false) {
  if (rule === undefined) return true;
  return isObject(rule) && (rule.mode === 'require' || rule.mode === 'exclude')
    && isString(rule.operator) && Object.hasOwn(comparisonLabels, rule.operator)
    && (text ? ['eq', 'ne', 'contains'].includes(rule.operator) : rule.operator !== 'contains')
    && isString(rule.value) && rule.value.length <= 500;
}

function validEnumValues(values: unknown) {
  if (values === undefined) return true;
  return isObject(values) && Object.values(values as Record<string, unknown>).every(isString);
}

function validRules(criteria: MatcherConfig['criteria'], fields: MatcherConfig['field_rules'], binary: MatcherConfig['binary']) {
  if (!Array.isArray(criteria) || !Array.isArray(fields) || !Array.isArray(binary)) return false;
  return criteria.every(c => isString(c?.text) && isString(c.operator))
    && fields.every(f => isString(f?.field_name) && isString(f.source_label) && isString(f.value_type)
      && validCondition(f.condition, f.value_type === 'text')
      && (f.position == null || Number.isInteger(f.position)) && (f.occurrence == null || Number.isInteger(f.occurrence)))
    && binary.every(b => isString(b?.field_name) && isString(b.type) && isString(b.endian)
      && Number.isFinite(b.offset) && Number.isFinite(b.scale) && validEnumValues(b.values) && validCondition(b.condition));
}

function validWindow(win: WindowState) {
  if (!isObject(win) || !isString(win.id) || !win.id) return false;
  if (win.rowSpan !== undefined && win.rowSpan !== 1 && win.rowSpan !== 2) return false;
  const { rect } = win;
  if (rect && (![rect.x, rect.y, rect.w, rect.h, rect.z].every(Number.isFinite) || rect.w <= 0 || rect.h <= 0)) return false;
  return ['guided', 'regex'].includes(win.mode) && ['all', 'any'].includes(win.criteriaMode)
    && ['table', 'chart', 'statistics', 'jitter', 'sketch'].includes(win.view)
    && [win.title, win.fileId, win.profileId, win.regex, win.flags, win.timestampField, win.unit,
      win.chartType, win.xField, win.sortField, win.sortDir, win.search].every(isString)
    && Array.isArray(win.yFields) && win.yFields.every(isString)
    && (win.epochFields === undefined || (Array.isArray(win.epochFields) && win.epochFields.every(isString)))
    && (win.gnssMessage === undefined || isString(win.gnssMessage))
    && (win.splitSubpackets === undefined || typeof win.splitSubpackets === 'boolean')
    && (win.leftToRight === undefined || typeof win.leftToRight === 'boolean')
    && (win.timelineDuration === undefined || isString(win.timelineDuration))
    && (win.gnssRules === undefined || validRules([], win.gnssRules, []))
    && validSatelliteColumns(win.satelliteColumns)
    && (win.someip === undefined || (isObject(win.someip) && (win.someip.layout_id === undefined || isString(win.someip.layout_id))))
    && validRules(win.criteria, win.fieldRules, win.binaryRules);
}

function patternKey({ name, category, config, regex, flags }: SavedPattern) {
  return JSON.stringify([name, category, config, regex, flags]);
}

export function readWorkspaceConfig(text: string, session: SessionDetail) {
  return validateWorkspaceConfig(JSON.parse(text), session);
}

/** Validate a parsed config object (file download or database snapshot). */
export function validateWorkspaceConfig(
  data: { version: number; layout: WorkspaceLayout; patterns?: SavedPattern[] },
  session: SessionDetail,
) {
  if (!isObject(data) || !isObject(data.layout)) throw new Error('Choose an exported workspace configuration.');
  if (data.version !== 1) throw new Error('Unsupported workspace configuration version.');

  const { layout, patterns = [] } = data;
  const { mode, splitRatio, rowRatio, windows } = layout;
  if ((mode !== undefined && !['single', 'split-h', 'split-v', 'grid', 'free'].includes(mode))
    || ![splitRatio, rowRatio].every(r => r === undefined || (Number.isFinite(r) && r > 0 && r < 1))
    || (windows !== undefined && (!Array.isArray(windows) || !windows.length || !windows.every(validWindow)
      || new Set(windows.map(w => w.id)).size !== windows.length))) {
    throw new Error('Invalid workspace layout.');
  }
  if (!Array.isArray(patterns) || !patterns.every(p => isString(p?.name) && isObject(p.config)
    && [p.category, p.regex, p.flags].every(isString)
    && (p.config.left_to_right === undefined || typeof p.config.left_to_right === 'boolean')
    && validRules(p.config.criteria ?? [], p.config.field_rules ?? [], p.config.binary ?? []))) {
    throw new Error('Invalid saved patterns.');
  }

  // Log files and extracted results are not part of the template.
  for (const win of windows ?? []) {
    const chartType: string = win.chartType;
    if (chartType === 'jitter') {
      win.chartType = 'line';
      if (win.view === 'chart') win.view = 'jitter';
    }
    if (!session.files.some(file => file.id === win.fileId)) win.fileId = '';
    if (!win.fileId || !session.profiles.some(p => p.id === win.profileId && p.file_id === win.fileId)) win.profileId = '';
  }

  // The pattern library is global, including patterns from the exporting session.
  if (!patterns.length) return { layout, patterns };
  const existing = new Set(session.patterns.map(patternKey));
  const additions = patterns.filter(pattern => {
    const key = patternKey(pattern);
    if (existing.has(key)) return false;
    existing.add(key);
    return true;
  });
  return { layout, patterns: additions };
}
