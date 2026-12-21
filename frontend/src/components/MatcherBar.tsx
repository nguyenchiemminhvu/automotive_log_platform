import React, { useEffect, useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronUp,
  Code2,
  Cpu,
  Filter,
  Play,
  Plus,
  Save,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../api';
import { comparisonLabels } from '../types';
import { SomeIpLayoutModal } from './SomeIpLayoutModal';
import type {
  BinaryRule,
  BinaryType,
  CandidateRule,
  CriterionOperator,
  CriterionRule,
  FieldCondition,
  FieldRule,
  FieldValueType,
  MatcherConfig,
  PatternRecord,
  TemplateItem,
  WindowState,
} from '../types';

export function buildMatcherConfig(win: WindowState): MatcherConfig {
  return {
    mode: win.mode,
    criteria_mode: win.criteriaMode,
    case_sensitive: win.caseSensitive,
    left_to_right: win.leftToRight ?? false,
    criteria: win.criteria
      .filter((c) => c.text.trim().length > 0)
      .map((c) => ({ operator: c.operator, text: c.text.trim() })),
    field_rules: win.fieldRules
      .filter((f) => f.field_name.trim().length > 0 && (f.source_label.trim().length > 0 || f.position != null || f.value_type === 'timestamp'))
      .map((f) => ({
        source_label: f.source_label.trim(),
        field_name: f.field_name.trim(),
        value_type: f.value_type,
        ...(f.condition && { condition: f.condition }),
        ...(f.position != null ? { position: f.position } : {}),
        ...(f.occurrence != null ? { occurrence: f.occurrence } : {}),
      })),
    regex: win.regex,
    flags: win.flags,
    timestamp_field: win.timestampField,
    unit: win.unit,
    binary: win.binaryRules
      .filter((b) => b.field_name.trim().length > 0)
      .map((b) => ({
        field_name: b.field_name.trim(),
        offset: Number(b.offset) || 0,
        type: b.type,
        endian: b.endian,
        scale: Number(b.scale) || 1,
        ...(b.values && Object.keys(b.values).length > 0 ? { values: b.values } : {}),
        ...(b.condition && { condition: b.condition }),
      })),
    ...(win.someip?.layout_id ? { someip: { layout_id: win.someip.layout_id } } : {}),
  };
}

interface Props {
  sessionId: string;
  win: WindowState;
  fileFormat?: string;
  readOnly?: boolean;
  templates: TemplateItem[];
  patterns: PatternRecord[];
  running: boolean;
  onPatch: (patch: Partial<WindowState>) => void;
  onRun: () => void;
  onSavePattern: (name: string, config: MatcherConfig, regex: string, flags: string) => void;
}

const OPERATORS: Array<{ value: CriterionOperator; label: string }> = [
  { value: 'contains', label: 'contains' },
  { value: 'not_contains', label: 'not contains' },
  { value: 'whole_word', label: 'whole word' },
  { value: 'starts_with', label: 'starts with' },
  { value: 'ends_with', label: 'ends with' },
  { value: 'exact_line', label: 'exact line' },
];

const VALUE_TYPES: FieldValueType[] = ['number', 'number_list', 'text', 'hex', 'timestamp'];
const BINARY_TYPES: BinaryType[] = ['u8', 'i8', 'u16', 'i16', 'u32', 'i32', 'u64', 'i64', 'f32', 'f64'];
const TEXT_OPERATORS: FieldCondition['operator'][] = ['eq', 'ne', 'contains'];
const NUMBER_OPERATORS: FieldCondition['operator'][] = ['eq', 'ne', 'lt', 'lte', 'gt', 'gte'];
const COMPILE_DEBOUNCE_MS = 180;
const CANDIDATE_DEBOUNCE_MS = 250;
const PREVIEW_DEBOUNCE_MS = 300;
const DISCOVER_LIMIT = 120;
const PREVIEW_LIMIT = 12;

export function ConditionEditor({ field, onChange }: {
  field: Omit<FieldRule, 'id'> | BinaryRule;
  onChange: (next?: FieldCondition) => void;
}) {
  const { field_name: name, condition } = field;
  const kind = 'value_type' in field ? field.value_type : 'number';
  const operators = kind === 'text' ? TEXT_OPERATORS : NUMBER_OPERATORS;
  return (
    <div className="field-condition">
      <select
        className="select"
        aria-label={`Line condition for ${name}`}
        title={kind === 'number_list' ? 'A list matches if any item satisfies the condition' : 'Filter lines by this extracted value'}
        value={condition?.mode ?? ''}
        onChange={e => {
          const mode = e.target.value as FieldCondition['mode'] | '';
          onChange(mode ? { mode, operator: condition?.operator ?? 'eq', value: condition?.value ?? '' } : undefined);
        }}
      >
        <option value="">No filter</option>
        <option value="require">Require</option>
        <option value="exclude">Exclude</option>
      </select>
      {condition && <>
        <select className="select" aria-label={`Comparison for ${name}`} value={condition.operator}
          onChange={e => onChange({ ...condition, operator: e.target.value as FieldCondition['operator'] })}>
          {operators.map(op => <option key={op} value={op}>{comparisonLabels[op]}</option>)}
        </select>
        <input className="input" aria-label={`Condition value for ${name}`}
          placeholder={kind === 'hex' ? '0x00' : kind === 'timestamp' ? 'Time' : 'Value'}
          maxLength={500} value={condition.value}
          onChange={e => onChange({ ...condition, value: e.target.value })} />
      </>}
    </div>
  );
}

function candidateKey(c: {
  source_label: string;
  field_name: string;
  value_type: string;
  position?: number;
  occurrence?: number;
}) {
  return `${c.field_name}|${c.source_label}|${c.value_type}|${c.position ?? ''}|${c.occurrence ?? ''}`;
}

export const MatcherBar: React.FC<Props> = ({
  sessionId,
  win,
  fileFormat,
  readOnly,
  templates,
  patterns,
  running,
  onPatch,
  onRun,
  onSavePattern,
}) => {
  const [candidates, setCandidates] = useState<CandidateRule[]>([]);
  const [candLoading, setCandLoading] = useState(false);
  const [candidateRefresh, setCandidateRefresh] = useState(0);
  const [compiled, setCompiled] = useState<{ regex: string; flags: string; signature?: string; error?: string }>({
    regex: win.regex,
    flags: win.flags,
  });
  const [quickFilter, setQuickFilter] = useState('');
  const [previewInfo, setPreviewInfo] = useState<string>('');
  const [showBinary, setShowBinary] = useState(false);
  const [layoutModalOpen, setLayoutModalOpen] = useState(false);
  const [saveName, setSaveName] = useState('');
  const [savingOpen, setSavingOpen] = useState(false);

  const open = Boolean(win.builderOpen);
  const showCandidates = win.mode === 'guided' && Boolean(win.showCandidates);
  const config = useMemo(() => buildMatcherConfig(win), [win]);
  const configSig = useMemo(() => JSON.stringify(config), [config]);
  const compileReady = compiled.signature === configSig && !compiled.error;
  const updateCondition = (field: FieldRule, condition?: FieldCondition) => {
    onPatch({ fieldRules: win.fieldRules.map(f => f.id === field.id ? { ...f, condition } : f) });
  };

  // Continuously compile guided rules into visible editable regex
  useEffect(() => {
    let active = true;
    const t = window.setTimeout(() => {
      api
        .compileMatcher(config)
        .then((res) => {
          if (active) setCompiled({ regex: res.regex, flags: res.flags, signature: configSig });
        })
        .catch((err: unknown) => {
          if (active) setCompiled({ regex: '', flags: '', error: err instanceof Error ? err.message : String(err) });
        });
    }, COMPILE_DEBOUNCE_MS);
    return () => {
      active = false;
      window.clearTimeout(t);
    };
  }, [configSig]);

  // Auto-discover candidate fields from the selected file + active criteria
  const criteriaSig = useMemo(
    () => JSON.stringify({ fileId: win.fileId, criteria: win.criteria, criteriaMode: win.criteriaMode, caseSensitive: win.caseSensitive }),
    [win.fileId, win.criteria, win.criteriaMode, win.caseSensitive],
  );

  useEffect(() => {
    if (!open || !showCandidates || !sessionId || !win.fileId) {
      setCandidates([]);
      setCandLoading(false);
      return;
    }
    let active = true;
    setCandLoading(true);
    const t = window.setTimeout(() => {
      api
        .discoverCandidates(sessionId, {
          file_id: win.fileId,
          criteria: config.criteria,
          criteria_mode: win.criteriaMode,
          case_sensitive: win.caseSensitive,
          limit: DISCOVER_LIMIT,
        })
        .then((res) => { if (active) setCandidates(res.candidates); })
        .catch(() => { if (active) setCandidates([]); })
        .finally(() => { if (active) setCandLoading(false); });
    }, CANDIDATE_DEBOUNCE_MS);
    return () => {
      active = false;
      window.clearTimeout(t);
    };
  }, [open, showCandidates, sessionId, criteriaSig, candidateRefresh]);

  // Lightweight live preview count when drawer is open
  useEffect(() => {
    if (!open || !sessionId || !win.fileId) return;
    let active = true;
    const t = window.setTimeout(() => {
      api
        .previewProfile(sessionId, win.fileId, config, PREVIEW_LIMIT)
        .then((res) => {
          if (active) setPreviewInfo(`Preview: ${res.matched}/${res.scanned} lines matched (${res.duration_ms} ms)`);
        })
        .catch((err: unknown) => {
          if (active) setPreviewInfo(err instanceof Error ? err.message : String(err));
        });
    }, PREVIEW_DEBOUNCE_MS);
    return () => {
      active = false;
      window.clearTimeout(t);
    };
  }, [open, sessionId, win.fileId, configSig]);

  const selectedKeys = useMemo(
    () => new Set(win.fieldRules.map((f) => candidateKey(f))),
    [win.fieldRules],
  );

  const toggleCandidate = (c: CandidateRule) => {
    const key = candidateKey(c);
    if (selectedKeys.has(key)) {
      onPatch({ fieldRules: win.fieldRules.filter((f) => candidateKey(f) !== key) });
    } else {
      const next: FieldRule = {
        id: crypto.randomUUID(),
        source_label: c.source_label,
        field_name: c.field_name,
        value_type: c.value_type,
        ...(c.position != null ? { position: c.position } : {}),
        ...(c.occurrence != null ? { occurrence: c.occurrence } : {}),
      };
      onPatch({ fieldRules: [...win.fieldRules, next] });
    }
  };

  const addQuickCriterion = () => {
    const text = quickFilter.trim();
    if (!text) return;
    const next: CriterionRule = { id: crypto.randomUUID(), operator: 'contains', text };
    onPatch({ criteria: [...win.criteria, next] });
    setQuickFilter('');
  };

  const applyTemplateConfig = (cfg: Partial<MatcherConfig>, label?: string) => {
    const nextCriteria: CriterionRule[] = (cfg.criteria || []).map((c) => ({
      id: crypto.randomUUID(),
      operator: c.operator,
      text: c.text,
    }));
    const nextFields: FieldRule[] = (cfg.field_rules || []).map((f) => ({
      id: crypto.randomUUID(),
      source_label: f.source_label || '',
      field_name: f.field_name || f.source_label || '',
      value_type: f.value_type || 'number',
      condition: f.condition,
      ...(f.position != null ? { position: f.position } : {}),
      ...(f.occurrence != null ? { occurrence: f.occurrence } : {}),
    }));
    const nextBinary: BinaryRule[] = (cfg.binary || []).map((b) => ({
      id: crypto.randomUUID(),
      field_name: b.field_name,
      offset: b.offset,
      type: b.type,
      endian: b.endian,
      scale: b.scale ?? 1,
      ...(b.values ? { values: b.values } : {}),
      condition: b.condition,
    }));
    onPatch({
      mode: cfg.mode || 'guided',
      criteriaMode: cfg.criteria_mode || 'all',
      caseSensitive: Boolean(cfg.case_sensitive),
      leftToRight: cfg.left_to_right ?? false,
      criteria: nextCriteria,
      fieldRules: nextFields,
      binaryRules: nextBinary,
      // Preserve the SOME/IP layout selection: without it the backend
      // cannot re-apply the identity filter and field expansion, so the
      // re-applied pattern would extract a different (unfiltered) profile.
      someip: cfg.someip?.layout_id ? { layout_id: cfg.someip.layout_id } : undefined,
      regex: cfg.regex || '',
      flags: cfg.flags ?? 'i',
      timestampField: cfg.timestamp_field || '',
      unit: cfg.unit || 'auto',
      ...(label ? { title: label } : {}),
    });
  };

  return (
    <div>
      {/* Ultra-compact 1-row matcher strip */}
      <div className="matcher-strip">
        <div className="seg" title="Switch between Guided Matching and Advanced Regex">
          <button
            type="button"
            className={win.mode === 'guided' ? 'active' : ''}
            onClick={() => onPatch({ mode: 'guided' })}
          >
            <Filter size={11} /> Guided
          </button>
          <button
            type="button"
            className={win.mode === 'regex' ? 'active' : ''}
            onClick={() =>
              onPatch({
                mode: 'regex',
                regex: win.regex || compiled.regex,
                flags: win.regex ? win.flags : compiled.flags,
                builderOpen: true,
              })
            }
          >
            <Code2 size={11} /> Regex
          </button>
        </div>

        {win.mode === 'guided' ? (
          <>
            <input
              className="input"
              style={{ width: 138 }}
              placeholder="+ filter text (Enter)"
              value={quickFilter}
              onChange={(e) => setQuickFilter(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  addQuickCriterion();
                }
              }}
            />
            {win.criteria.map((c) => (
              <span key={c.id} className="pill pill-blue">
                {c.operator !== 'contains' ? `${c.operator}: ` : ''}
                {c.text}
                <X
                  size={10}
                  style={{ cursor: 'pointer' }}
                  onClick={() => onPatch({ criteria: win.criteria.filter((x) => x.id !== c.id) })}
                />
              </span>
            ))}
            {win.fieldRules.map((f) => (
              <span key={f.id} className="pill pill-accent">
                {f.field_name}
                {f.condition && ` · ${f.condition.mode} ${comparisonLabels[f.condition.operator]} ${f.condition.value}`}
                <X
                  size={10}
                  style={{ cursor: 'pointer' }}
                  onClick={() => onPatch({ fieldRules: win.fieldRules.filter((x) => x.id !== f.id) })}
                />
              </span>
            ))}
          </>
        ) : (
          <input
            className="input input-mono"
            style={{ flex: 1, minWidth: 160 }}
            placeholder="Python regex with (?P<name>...) or ($1) capture groups"
            value={win.regex}
            onChange={(e) => onPatch({ regex: e.target.value })}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onRun();
            }}
          />
        )}

        {win.binaryRules.length > 0 && (
          <span
            className="pill"
            style={{ cursor: 'pointer' }}
            title="Click to pick SOME/IP payload fields"
            onClick={() => setLayoutModalOpen(true)}
          >
            <Cpu size={10} /> {win.binaryRules.length} bin
          </span>
        )}

        {win.binaryRules.map(b => b.condition && (
          <span className="pill pill-accent" key={b.id}>
            {b.field_name} · {b.condition.mode} {comparisonLabels[b.condition.operator]} {b.condition.value}
          </span>
        ))}
        {win.mode === 'regex' && win.fieldRules.map(f => f.condition && (
          <span className="pill pill-accent" key={f.id}>
            {f.field_name} · {f.condition.mode} {comparisonLabels[f.condition.operator]} {f.condition.value}
          </span>
        ))}

        <select
          className="select"
          style={{ maxWidth: 140 }}
          value=""
          disabled={readOnly}
          title={readOnly ? 'View-only share links cannot load templates' : 'Load built-in template or saved pattern'}
          onChange={(e) => {
            const val = e.target.value;
            if (!val) return;
            const tpl = templates.find((t) => t.id === val);
            if (tpl) {
              applyTemplateConfig(tpl.config, tpl.name);
              return;
            }
            const pat = patterns.find((p) => p.id === val);
            if (pat) {
              applyTemplateConfig(
                { ...pat.config, regex: pat.regex || pat.config.regex, flags: pat.flags || pat.config.flags },
                pat.name,
              );
            }
          }}
        >
          <option value="">Templates…</option>
          <optgroup label="Built-in General Templates">
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </optgroup>
          {patterns.length > 0 && (
            <optgroup label="Global Patterns">
              {patterns.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </optgroup>
          )}
        </select>

        {fileFormat === 'PCAP' && (
          <button
            type="button"
            className="btn btn-xs"
            disabled={readOnly}
            onClick={() => setLayoutModalOpen(true)}
            title={readOnly ? 'View-only share links cannot change payload layouts' : 'Import ARXML folder, Wireshark SOME/IP DB, or CSV offset table and select payload fields'}
          >
            <Cpu size={11} /> Payload layout
          </button>
        )}

        <button
          type="button"
          className="btn btn-xs"
          disabled={readOnly}
          onClick={() => onPatch({ builderOpen: !open })}
          aria-expanded={open}
          title={readOnly ? 'View-only share links cannot edit fields' : 'Toggle fields, auto-detected candidates, binary payload decoder & regex editor'}
        >
          <Sparkles size={11} />
          {showCandidates && candidates.length > 0 ? `Fields (${candidates.length})` : 'Fields'}
          {open ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
        </button>

        <button
          type="button"
          className="btn btn-primary btn-xs"
          disabled={running || !win.fileId || readOnly}
          onClick={onRun}
          title={readOnly ? 'View-only share links cannot run extraction' : 'Run extraction on selected file'}
        >
          <Play size={11} /> {running ? 'Running…' : 'Extract'}
        </button>
      </div>

      {/* Expandable detailed matcher drawer */}
      {open && (
        <div className="matcher-drawer">
          {win.mode === 'guided' ? (
            <>
              {/* Auto-detected candidates */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 11 }}>
                    <input
                      type="checkbox"
                      checked={showCandidates}
                      onChange={(e) => onPatch({ showCandidates: e.target.checked })}
                    />
                    Show auto-detected candidates
                  </label>
                  <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                    <select
                      className="select"
                      style={{ height: 22, fontSize: 11 }}
                      value={win.criteriaMode}
                      onChange={(e) => onPatch({ criteriaMode: e.target.value as 'all' | 'any' })}
                    >
                      <option value="all">Match ALL criteria (AND)</option>
                      <option value="any">Match ANY criterion (OR)</option>
                    </select>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 11 }}>
                      <input
                        type="checkbox"
                        checked={win.caseSensitive}
                        onChange={(e) => onPatch({ caseSensitive: e.target.checked })}
                      />
                      Case
                    </label>
                  </div>
                </div>
                {showCandidates && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                      {candLoading ? 'Scanning…' : 'Click a candidate to extract a column.'}
                    </span>
                    <button type="button" className="btn btn-xs" disabled={candLoading || !win.fileId}
                      onClick={() => setCandidateRefresh((n) => n + 1)}>
                      Refresh
                    </button>
                  </div>
                )}
                {showCandidates && !candLoading && <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {candidates.length === 0 ? (
                    <span style={{ color: 'var(--muted)', fontSize: 11 }}>
                      {win.fileId
                        ? 'No candidates detected on sample lines yet.'
                        : 'Select a log file in this window first.'}
                    </span>
                  ) : (
                    candidates.slice(0, 28).map((c) => {
                      const key = candidateKey(c);
                      const isSel = selectedKeys.has(key);
                      return (
                        <button
                          key={key}
                          type="button"
                          className={`chip ${isSel ? 'selected' : ''}`}
                          onClick={() => toggleCandidate(c)}
                          title={`${c.field_name} (${c.value_type}) · sample: ${c.sample}`}
                        >
                          <span>{c.field_name}</span>
                          <span style={{ fontSize: 9.5, opacity: 0.7 }}>{c.value_type}</span>
                          <span className="chip-sample">{c.sample}</span>
                        </button>
                      );
                    })
                  )}
                </div>}
              </div>

              {/* Line Criteria editor */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>Line criteria</span>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() =>
                      onPatch({
                        criteria: [...win.criteria, { id: crypto.randomUUID(), operator: 'contains', text: '' }],
                      })
                    }
                  >
                    <Plus size={10} /> Criterion
                  </button>
                </div>
                {win.criteria.map((c) => (
                  <div key={c.id} style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                    <select
                      className="select"
                      style={{ height: 24, width: 115 }}
                      value={c.operator}
                      onChange={(e) =>
                        onPatch({
                          criteria: win.criteria.map((x) =>
                            x.id === c.id ? { ...x, operator: e.target.value as CriterionOperator } : x,
                          ),
                        })
                      }
                    >
                      {OPERATORS.map((op) => (
                        <option key={op.value} value={op.value}>
                          {op.label}
                        </option>
                      ))}
                    </select>
                    <input
                      className="input"
                      style={{ height: 24, flex: 1 }}
                      placeholder="Text to match…"
                      value={c.text}
                      onChange={(e) =>
                        onPatch({
                          criteria: win.criteria.map((x) => (x.id === c.id ? { ...x, text: e.target.value } : x)),
                        })
                      }
                    />
                    <button
                      type="button"
                      className="btn btn-xs btn-icon btn-danger"
                      onClick={() => onPatch({ criteria: win.criteria.filter((x) => x.id !== c.id) })}
                    >
                      <Trash2 size={11} />
                    </button>
                  </div>
                ))}
              </div>

              {/* Manual / selected field rules */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>
                    Extracted columns ({win.fieldRules.length})
                  </span>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() =>
                      onPatch({
                        fieldRules: [
                          ...win.fieldRules,
                          { id: crypto.randomUUID(), source_label: '', field_name: '', value_type: 'number' },
                        ],
                      })
                    }
                  >
                    <Plus size={10} /> Field
                  </button>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 11 }}>
                    <input
                      type="checkbox"
                      checked={win.leftToRight ?? false}
                      onChange={(e) => onPatch({ leftToRight: e.target.checked })}
                    />
                    Match left to right
                  </label>
                </div>
                {win.leftToRight && (
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                    Add fields in log order. Each search starts after the last match. Give repeated labels different column names.
                  </span>
                )}
                {win.fieldRules.length > 0 && (
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                    Lines must meet every Require condition and match no Exclude condition. Missing values fail Require only.
                  </span>
                )}
                {win.fieldRules.map((f) => (
                  <div key={f.id} style={{ display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
                    <input
                      className="input"
                      style={{ height: 24, width: 120 }}
                      placeholder="Log label (or empty)"
                      value={f.source_label}
                      onChange={(e) => {
                        const val = e.target.value;
                        onPatch({
                          fieldRules: win.fieldRules.map((x) =>
                            x.id === f.id
                              ? { ...x, source_label: val, field_name: x.field_name || val.replace(/[^A-Za-z0-9_]/g, '_') }
                              : x,
                          ),
                        });
                      }}
                    />
                    <input
                      className="input"
                      style={{ height: 24, width: 120 }}
                      placeholder="Column name"
                      value={f.field_name}
                      onChange={(e) =>
                        onPatch({
                          fieldRules: win.fieldRules.map((x) => (x.id === f.id ? { ...x, field_name: e.target.value } : x)),
                        })
                      }
                    />
                    <select
                      className="select"
                      style={{ height: 24, width: 105 }}
                      value={f.value_type}
                      onChange={(e) =>
                        onPatch({
                          fieldRules: win.fieldRules.map((x) =>
                            x.id === f.id ? { ...x, value_type: e.target.value as FieldValueType, condition: undefined } : x,
                          ),
                        })
                      }
                    >
                      {VALUE_TYPES.map((vt) => (
                        <option key={vt} value={vt}>
                          {vt}
                        </option>
                      ))}
                    </select>
                    {f.position != null && <span className="pill">pos #{f.position}{win.leftToRight && ' from last match'}</span>}
                    {f.occurrence != null && f.occurrence > 1 && (
                      <span className="pill">{win.leftToRight ? 'next match' : `occ #${f.occurrence}`}</span>
                    )}
                    <ConditionEditor field={f} onChange={condition => updateCondition(f, condition)} />
                    <button
                      type="button"
                      className="btn btn-xs btn-icon btn-danger"
                      onClick={() => onPatch({ fieldRules: win.fieldRules.filter((x) => x.id !== f.id) })}
                    >
                      <Trash2 size={11} />
                    </button>
                  </div>
                ))}
              </div>
            </>
          ) : (
            /* Advanced Regex editor */
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
              <input
                className="input input-mono"
                style={{ flex: 1, minWidth: 260 }}
                value={win.regex}
                placeholder="e.g. (?P<timestamp>\d+).*?\[GNSS\].*?lat:\s*(?P<lat>[-+\d.]+).*?lon:\s*(?P<lon>[-+\d.]+)"
                onChange={(e) => onPatch({ regex: e.target.value })}
              />
              <input
                className="input input-mono"
                style={{ width: 64 }}
                placeholder="flags"
                title="Regex flags (i, m, s, x)"
                value={win.flags}
                onChange={(e) => onPatch({ flags: e.target.value })}
              />
            </div>
          )}

          {win.mode === 'regex' && win.fieldRules.map(f => (
            <div key={f.id} className="field-condition">
              <span>{f.field_name}</span>
              <ConditionEditor field={f} onChange={condition => updateCondition(f, condition)} />
            </div>
          ))}
          {win.mode === 'regex' && compiled.error && <span className="pill pill-danger">{compiled.error}</span>}
          {(win.fieldRules.some(f => f.condition) || win.binaryRules.some(b => b.condition)) && (
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>
              Click Extract to update results. Field conditions are saved with patterns and layouts, not in regex text.
            </span>
          )}

          {/* Timestamp override + Binary payload template rules */}
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', borderTop: '1px solid var(--border)', paddingTop: 6 }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)' }}>Timestamp field:</span>
              <input
                className="input input-mono"
                style={{ height: 22, width: 110 }}
                placeholder="auto (or $1)"
                value={win.timestampField}
                onChange={(e) => onPatch({ timestampField: e.target.value })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)' }}>Unit:</span>
              <select
                className="select"
                style={{ height: 22 }}
                value={win.unit}
                onChange={(e) => onPatch({ unit: e.target.value as WindowState['unit'] })}
              >
                <option value="auto">auto</option>
                <option value="s">seconds (s)</option>
                <option value="ms">milliseconds (ms)</option>
                <option value="us">microseconds (us)</option>
                <option value="ns">nanoseconds (ns)</option>
              </select>
            </label>
            <button type="button" className="btn btn-xs" onClick={() => setShowBinary((v) => !v)}>
              <Cpu size={11} /> Binary payload rules ({win.binaryRules.length})
            </button>
            <button type="button" className="btn btn-xs" disabled={readOnly} onClick={() => setSavingOpen((v) => !v)}>
              <Save size={11} /> Save pattern
            </button>
            {previewInfo && <span style={{ fontSize: 11, color: 'var(--muted)', marginLeft: 'auto' }}>{previewInfo}</span>}
          </div>

          {savingOpen && (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input
                className="input"
                style={{ height: 24, width: 200 }}
                placeholder="Pattern name…"
                value={saveName}
                onChange={(e) => setSaveName(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={!compileReady || !saveName.trim()}
                onClick={() => {
                  const pattern = win.mode === 'regex' ? win : compiled;
                  onSavePattern(saveName.trim(), config, pattern.regex, pattern.flags);
                  setSaveName('');
                  setSavingOpen(false);
                }}
              >
                Save for all sessions
              </button>
            </div>
          )}

          {showBinary && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, paddingTop: 4 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                  Decode structured fields from <code>payload_hex</code> at arbitrary byte offsets:
                </span>
                <button
                  type="button"
                  className="btn btn-xs"
                  onClick={() => setLayoutModalOpen(true)}
                >
                  <Cpu size={10} /> Payload layout…
                </button>
                <button
                  type="button"
                  className="btn btn-xs"
                  onClick={() =>
                    onPatch({
                      binaryRules: [
                        ...win.binaryRules,
                        { id: crypto.randomUUID(), field_name: `sig_${win.binaryRules.length}`, offset: 0, type: 'u16', endian: 'big', scale: 1 },
                      ],
                    })
                  }
                >
                  <Plus size={10} /> Binary field
                </button>
              </div>
              {win.binaryRules.map((b) => (
                <div key={b.id} style={{ display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
                  <input
                    className="input"
                    style={{ height: 24, width: 115 }}
                    placeholder="Field name"
                    value={b.field_name}
                    onChange={(e) =>
                      onPatch({
                        binaryRules: win.binaryRules.map((x) => (x.id === b.id ? { ...x, field_name: e.target.value } : x)),
                      })
                    }
                  />
                  <input
                    className="input"
                    type="number"
                    style={{ height: 24, width: 68 }}
                    placeholder="Offset"
                    title="Byte offset"
                    value={b.offset}
                    onChange={(e) =>
                      onPatch({
                        binaryRules: win.binaryRules.map((x) =>
                          x.id === b.id ? { ...x, offset: Math.max(0, Number(e.target.value) || 0) } : x,
                        ),
                      })
                    }
                  />
                  <select
                    className="select"
                    style={{ height: 24, width: 72 }}
                    value={b.type}
                    onChange={(e) =>
                      onPatch({
                        binaryRules: win.binaryRules.map((x) =>
                          x.id === b.id ? { ...x, type: e.target.value as BinaryType } : x,
                        ),
                      })
                    }
                  >
                    {BINARY_TYPES.map((bt) => (
                      <option key={bt} value={bt}>
                        {bt}
                      </option>
                    ))}
                  </select>
                  <select
                    className="select"
                    style={{ height: 24, width: 78 }}
                    value={b.endian}
                    onChange={(e) =>
                      onPatch({
                        binaryRules: win.binaryRules.map((x) =>
                          x.id === b.id ? { ...x, endian: e.target.value as 'big' | 'little' } : x,
                        ),
                      })
                    }
                  >
                    <option value="big">big</option>
                    <option value="little">little</option>
                  </select>
                  <input
                    className="input"
                    type="number"
                    step="any"
                    style={{ height: 24, width: 78 }}
                    placeholder="Scale"
                    title="Scale multiplier"
                    value={b.scale}
                    onChange={(e) =>
                      onPatch({
                        binaryRules: win.binaryRules.map((x) =>
                          x.id === b.id ? { ...x, scale: Number(e.target.value) || 1 } : x,
                        ),
                      })
                    }
                  />
                  <ConditionEditor field={b} onChange={condition => onPatch({
                    binaryRules: win.binaryRules.map(x => x.id === b.id ? { ...x, condition } : x),
                  })} />
                  <button
                    type="button"
                    className="btn btn-xs btn-icon btn-danger"
                    onClick={() => onPatch({ binaryRules: win.binaryRules.filter((x) => x.id !== b.id) })}
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Live compiled regex footer */}
          {win.mode === 'guided' && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)', whiteSpace: 'nowrap' }}>Compiled regex:</span>
              <code
                style={{
                  flex: 1,
                  fontFamily: 'var(--mono)',
                  fontSize: 10.5,
                  color: compiled.error ? 'var(--danger)' : 'var(--text)',
                  background: 'var(--panel)',
                  padding: '2px 6px',
                  borderRadius: 4,
                  border: '1px solid var(--border)',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
                title={compiled.error || compiled.regex}
              >
                {compiled.error || compiled.regex || '(matches all lines)'}
              </code>
              {compileReady && compiled.regex && (
                <button
                  type="button"
                  className="btn btn-xs"
                  onClick={() =>
                    onPatch({ mode: 'regex', regex: compiled.regex, flags: compiled.flags })
                  }
                >
                  Edit in Regex
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {layoutModalOpen && (
        <SomeIpLayoutModal
          sessionId={sessionId}
          win={win}
          fileFormat={fileFormat}
          readOnly={readOnly}
          onApply={(patch) => onPatch(patch)}
          onClose={() => setLayoutModalOpen(false)}
        />
      )}
    </div>
  );
};
