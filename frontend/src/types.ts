export type CriterionOperator =
  | 'contains'
  | 'not_contains'
  | 'whole_word'
  | 'starts_with'
  | 'ends_with'
  | 'exact_line';

export interface CriterionRule {
  id: string;
  operator: CriterionOperator;
  text: string;
}

export type FieldValueType = 'number' | 'number_list' | 'text' | 'hex' | 'timestamp';

export const comparisonLabels = {
  eq: '=', ne: '≠', lt: '<', lte: '≤', gt: '>', gte: '≥', contains: 'contains',
} as const;

export interface FieldCondition {
  mode: 'require' | 'exclude';
  operator: keyof typeof comparisonLabels;
  value: string;
}

export interface FieldRule {
  id: string;
  source_label: string;
  field_name: string;
  value_type: FieldValueType;
  position?: number;
  occurrence?: number;
  condition?: FieldCondition;
}

export interface CandidateRule {
  source_label: string;
  field_name: string;
  value_type: FieldValueType;
  position?: number;
  occurrence?: number;
  sample: string;
  hits?: number;
}

export type BinaryType = 'u8' | 'i8' | 'u16' | 'i16' | 'u32' | 'i32' | 'u64' | 'i64' | 'f32' | 'f64';

export interface BinaryRule {
  id: string;
  field_name: string;
  offset: number;
  type: BinaryType;
  endian: 'big' | 'little';
  scale: number;
  values?: Record<string, string>;
  path?: string;
  condition?: FieldCondition;
}

export type SomeIpLayoutKind = 'arxml' | 'wireshark' | 'csv';

export interface SomeIpSourceSummary {
  kind: SomeIpLayoutKind;
  source: string;
  count: number;
}

export interface SomeIpLayoutField {
  path: string;
  field_name: string;
  type: BinaryType;
  offset: number;
  endian: 'big' | 'little';
  values?: Record<string, string>;
}

export interface SomeIpLayoutSummary {
  id: string;
  kind: SomeIpLayoutKind;
  source: string;
  service_id?: number;
  method_id?: number;
  interface_version?: number;
  message_type?: number;
  service: string;
  method: string;
  field_count: number;
  warning?: string;
}

export interface SomeIpLayoutDetail extends SomeIpLayoutSummary {
  fields: SomeIpLayoutField[];
}

export interface ObservedSomeIpMessage {
  service_id: number;
  method_id: number;
  interface_version: number | null;
  message_type: number | null;
  message_type_name: string;
  count: number;
}

export interface MatcherConfig {
  mode: 'guided' | 'regex';
  criteria_mode: 'all' | 'any';
  case_sensitive: boolean;
  left_to_right: boolean;
  criteria: Array<{ operator: CriterionOperator; text: string }>;
  field_rules: Omit<FieldRule, 'id'>[];
  regex: string;
  flags: string;
  timestamp_field: string;
  unit: 'auto' | 's' | 'ms' | 'us' | 'ns';
  binary: Omit<BinaryRule, 'id' | 'path'>[];
  // SOME/IP layout selection: the backend resolves layout_id into an identity
  // filter and expands layout fields into binary rules.
  someip?: { layout_id?: string };
}

export function describeConditions(config: Partial<MatcherConfig>) {
  const conditions: string[] = [];
  for (const rules of [config.field_rules, config.binary]) {
    for (const { field_name, condition } of rules ?? []) {
      if (!condition) continue;
      const action = condition.mode === 'require' ? 'Require' : 'Exclude';
      conditions.push(`${action} ${field_name} ${comparisonLabels[condition.operator]} ${condition.value}`);
    }
  }
  return conditions.join(' · ');
}

export interface SessionSummary {
  id: string;
  name: string;
}

export function isGnss(format: string) {
  return format === 'UBX' || format === 'NMEA';
}

export interface FileRecord {
  id: string;
  session_id: string;
  name: string;
  format: string;
  epoch_fields: string[];
  epoch_text_fields: string[];
  message_types: Record<string, { count: number; samples: number; timed: boolean; fields: string[]; text_fields?: string[] }>;
  ubx_clock?: { week: number | null; utc: number | null } | null;
  size_bytes: number;
  uploaded_at: string;
  status: string;
  indexed_records: number;
  estimated_lines: number;
  bytes_read: number;
  progress: number;
  duration_ms: number;
  error: string;
}

export interface ProfileRecord {
  id: string;
  session_id: string;
  name: string;
  file_id: string;
  config: Partial<MatcherConfig> & {
    // Historical reports describe the filters used when the profile was extracted.
    someip?: Pick<SomeIpLayoutSummary, 'service_id' | 'method_id' | 'interface_version'>;
    epoch_fields?: string[];
    gnss_message?: string;
    clock?: string;
    ubx_clock?: { week: number | null; utc: number | null } | null;
    subpackets?: boolean;
  };
  regex: string;
  flags: string;
  fields: string[];
  numeric_fields: string[];
  status: string;
  match_count: number;
  scanned_count: number;
  progress: number;
  duration_ms: number;
  memory_kb: number;
  error: string;
  created_at: string;
}

export interface PatternRecord {
  id: string;
  session_id: string | null;
  name: string;
  category: string;
  config: Partial<MatcherConfig>;
  regex: string;
  flags: string;
  created_at: string;
}

export interface TemplateItem {
  id: string;
  name: string;
  category: string;
  description: string;
  config: Partial<MatcherConfig>;
}

export interface ChartPin {
  window_id: string;
  plot: string;
  series: string;
  row_id?: number | null;
  x: number;
  y: number;
}

export interface BookmarkRecord {
  id: string;
  session_id: string;
  profile_id: string;
  line_no: number | null;
  time_val: number | null;
  pin: ChartPin | null;
  label: string;
  note: string;
  created_at: string;
}

export interface ShareRecord {
  id: string;
  session_id: string;
  permission: 'view' | 'collaborate';
  created_at: string;
  revoked: number;
}

export interface JobRecord {
  id: string;
  session_id: string;
  kind: string;
  target_id: string;
  status: string;
  progress: number;
  message: string;
  duration_ms: number;
  memory_kb: number;
  created_at: string;
  updated_at: string;
}

export interface AuditRecord {
  id: number;
  session_id: string;
  action: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface SessionDetail extends SessionSummary {
  description: string;
  created_at: string;
  updated_at: string;
  last_activity: string;
  layout: WorkspaceLayout;
  files: FileRecord[];
  profiles: ProfileRecord[];
  patterns: PatternRecord[];
  bookmarks: BookmarkRecord[];
  shares: ShareRecord[];
  jobs: JobRecord[];
  someip_sources?: SomeIpSourceSummary[];
  retention_days: number;
  share_permission?: string;
  // Present only when the session was opened via a share link. The client
  // echoes it as X-Share-Token so the server can enforce the permission.
  share_token?: string;
}

export type ChartKind =
  | 'line'
  | 'area'
  | 'step'
  | 'bar'
  | 'scatter'
  | 'histogram'
  | 'density'
  | 'box'
  | 'heatmap'
  | 'pie'
  | 'timeline'
  | 'map'
  | 'route3d'
  | 'satellite';

/** Canonical satellite fields; also the column-mapping keys sent to the API. */
export type SatelliteColumnKey =
  | 'constellation'
  | 'sv_id'
  | 'cn0_dbhz'
  | 'azimuth_deg'
  | 'elevation_deg'
  | 'used_in_fix';

export type SatelliteColumnMap = Partial<Record<SatelliteColumnKey, string>>;

export interface SatelliteObservation {
  constellation: string;
  sv_id: number | string;
  elevation_deg: number | null;
  azimuth_deg: number | null;
  cn0_dbhz: number | null;
  used_in_fix: boolean;
}

export interface SatelliteDop {
  pdop?: number | null;
  hdop?: number | null;
  vdop?: number | null;
}

export interface SatelliteEpoch {
  timestamp: number | null;
  satellites: SatelliteObservation[];
  dop: SatelliteDop | null;
  dop_source: 'reported' | 'computed' | null;
  fix_flags: boolean;
  complete: boolean;
}

export interface SatelliteResponse {
  scope: 'source' | 'profile';
  source: string;
  epochs: SatelliteEpoch[];
  total_epochs: number;
  total_satellites: number;
  returned_epochs: number;
  returned_satellites: number;
  sampled: boolean;
  constellations: string[];
  skipped_rows: number;
  incomplete_satellites: number;
  mapping: SatelliteColumnMap | null;
  notes: string[];
}

export type WindowView = 'table' | 'chart' | 'statistics' | 'jitter' | 'sketch';

export interface FloatingRect {
  x: number;
  y: number;
  w: number;
  h: number;
  z: number;
}

export interface WindowState {
  id: string;
  title: string;
  fileId: string;
  profileId: string;
  mode: 'guided' | 'regex';
  criteriaMode: 'all' | 'any';
  caseSensitive: boolean;
  leftToRight?: boolean;
  criteria: CriterionRule[];
  fieldRules: FieldRule[];
  epochFields?: string[];
  gnssMessage?: string;
  splitSubpackets?: boolean;
  gnssRules?: MatcherConfig['field_rules'];
  binaryRules: BinaryRule[];
  someip?: { layout_id?: string };
  regex: string;
  flags: string;
  timestampField: string;
  unit: 'auto' | 's' | 'ms' | 'us' | 'ns';
  view: WindowView;
  chartType: ChartKind;
  timelineDuration?: string;
  xField: string;
  yFields: string[];
  satelliteColumns?: SatelliteColumnMap;
  sortField: string;
  sortDir: 'asc' | 'desc';
  search: string;
  span: 1 | 2;
  rowSpan?: 1 | 2;
  floating?: boolean;
  rect?: FloatingRect;
  builderOpen?: boolean;
  showCandidates?: boolean;
  // Per-window analysis settings
  statField?: string;
  statX?: string;
  statWindow?: number;
  statAlpha?: number;
  statBins?: number;
  statLow?: string;
  statHigh?: string;
  jitterField?: string;
  jitterPeriod?: number;
  jitterTolerance?: number;
  jitterDebounce?: number;
  jitterCounter?: string;
  jitterModulus?: number;
  sketchField?: string;
  sketchK?: number;
  sketchProbe?: string;
}

export type WorkspaceMode = 'single' | 'split-h' | 'split-v' | 'grid' | 'free';

export interface WorkspaceLayout {
  mode?: WorkspaceMode;
  splitRatio?: number;
  rowRatio?: number;
  windows?: WindowState[];
}

export interface WorkspaceConfig {
  version: number;
  exported_at: string;
  name: string;
  description: string;
  layout: WorkspaceLayout;
  patterns: Array<{
    name: string;
    category: string;
    config: Partial<MatcherConfig>;
    regex: string;
    flags: string;
  }>;
}

export interface ConfigSnapshotSummary {
  id: string;
  name: string;
  // Provenance only; a saved configuration is global and survives its source session.
  source_session_id: string | null;
  created_at: string;
  updated_at: string;
  has_layout: number;
  pattern_count: number;
}

export interface ConfigSnapshot extends ConfigSnapshotSummary {
  config: WorkspaceConfig;
}

export type FlatRow = Record<string, string | number | null>;

export interface AnalysisResult {
  kind: string;
  count: number;
  duration_ms: number;
  memory_kb: number;
  metrics: Record<string, number | string | null>;
  tables: Record<string, Array<Record<string, unknown>>>;
  plots: Record<string, { x: string; ys: string[]; rows: FlatRow[] }>;
}

export interface CompareResult {
  sets: Array<{
    profile_id: string;
    session_id: string;
    name: string;
    x: string;
    ys: string[];
    total: number;
    rows: FlatRow[];
  }>;
  statistics_comparison: Array<Record<string, unknown>>;
  jitter_comparison: Array<Record<string, unknown>>;
}
