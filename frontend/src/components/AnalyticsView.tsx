import React, { useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { PinController } from '../chartPins';
import { CopyLogs } from '../CopyLogs';
import Plot from '../Plot';
import { ANALYSIS_DEFAULTS, ANALYSIS_LIMITS } from '../analysisDefaults';
import type { AnalysisResult, ProfileRecord, WindowState } from '../types';

interface Props {
  kind: 'statistics' | 'jitter' | 'sketch';
  profile: ProfileRecord;
  win: WindowState;
  dark: boolean;
  cursor: number | null;
  playhead?: number | null;
  onPlayhead?: (seconds: number | null) => void;
  onCursor: (seconds: number | null) => void;
  onBookmark: (time: number | null, line: number) => void;
  onPatch: (patch: Partial<WindowState>) => void;
  pinController?: PinController;
}

function formatMetricValue(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) return '—';
    return Number.isInteger(v) ? v.toLocaleString() : v.toFixed(4).replace(/\.?0+$/, '');
  }
  return String(v);
}

export const AnalyticsView: React.FC<Props> = ({
  kind,
  profile,
  win,
  dark,
  cursor,
  playhead,
  onPlayhead,
  onCursor,
  onBookmark,
  onPatch,
  pinController,
}) => {
  const [result, setResult] = useState<AnalysisResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const allFields = useMemo(() => {
    const base = ['time', 'line', ...profile.fields.filter((f) => f !== 'time' && f !== 'line')];
    return Array.from(new Set(base));
  }, [profile.fields]);

  const numericFields = useMemo(() => {
    const base = [...profile.numeric_fields];
    if (!base.includes('time') && profile.fields.includes('time')) base.push('time');
    return Array.from(new Set(base));
  }, [profile.numeric_fields, profile.fields]);

  const defaultStatField = useMemo(() => {
    const nonTime = numericFields.filter((f) => f !== 'time' && f !== 'line');
    if (profile.config.epoch_fields && nonTime.includes('speed_mps')) return 'speed_mps';
    return nonTime[0] || numericFields[0] || 'time';
  }, [numericFields, profile.config.epoch_fields]);

  const statField = win.statField && numericFields.includes(win.statField) ? win.statField : defaultStatField;
  const statX = win.statX || 'time';
  const statWindow = win.statWindow ?? ANALYSIS_DEFAULTS.statWindow;
  const statAlpha = win.statAlpha ?? ANALYSIS_DEFAULTS.statAlpha;
  const statBins = win.statBins ?? ANALYSIS_DEFAULTS.statBins;
  const statLow = win.statLow ?? '';
  const statHigh = win.statHigh ?? '';

  const jitterField = win.jitterField || 'time';
  const jitterPeriod = win.jitterPeriod ?? ANALYSIS_DEFAULTS.jitterPeriod;
  const jitterTolerance = win.jitterTolerance ?? ANALYSIS_DEFAULTS.jitterTolerance;
  const jitterDebounce = win.jitterDebounce ?? ANALYSIS_DEFAULTS.jitterDebounce;
  const jitterCounter = win.jitterCounter ?? '';
  const jitterModulus = win.jitterModulus ?? ANALYSIS_DEFAULTS.jitterModulus;

  const sketchField = win.sketchField && allFields.includes(win.sketchField)
    ? win.sketchField
    : (profile.fields.find((f) => f !== 'time' && f !== 'line') || allFields[0] || 'text');
  const sketchK = win.sketchK ?? ANALYSIS_DEFAULTS.sketchK;
  const sketchProbe = win.sketchProbe ?? '';

  const payload = useMemo(() => {
    if (kind === 'statistics') {
      return {
        kind: 'statistics',
        field: statField,
        x: statX,
        window: statWindow,
        alpha: statAlpha,
        bins: statBins,
        low: statLow !== '' && Number.isFinite(Number(statLow)) ? Number(statLow) : null,
        high: statHigh !== '' && Number.isFinite(Number(statHigh)) ? Number(statHigh) : null,
      };
    }
    if (kind === 'jitter') {
      return {
        kind: 'jitter',
        field: jitterField,
        period: jitterPeriod,
        tolerance: jitterTolerance,
        debounce: jitterDebounce,
        counter: jitterCounter,
        modulus: jitterModulus,
      };
    }
    return {
      kind: 'sketch',
      field: sketchField,
      k: sketchK,
      probe: sketchProbe,
    };
  }, [
    kind,
    statField,
    statX,
    statWindow,
    statAlpha,
    statBins,
    statLow,
    statHigh,
    jitterField,
    jitterPeriod,
    jitterTolerance,
    jitterDebounce,
    jitterCounter,
    jitterModulus,
    sketchField,
    sketchK,
    sketchProbe,
  ]);

  const payloadKey = JSON.stringify(payload);

  const runAnalysis = () => {
    if (!profile.id || profile.status !== 'ready') return;
    setLoading(true);
    setError('');
    api
      .analyzeProfile(profile.id, payload)
      .then((res) => setResult(res))
      .catch((err: unknown) => {
        setResult(null);
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    const t = window.setTimeout(runAnalysis, 120);
    return () => window.clearTimeout(t);
  }, [profile.id, profile.status, payloadKey]);

  const metricEntries = result ? Object.entries(result.metrics || {}) : [];
  const plotEntries = result ? Object.entries(result.plots || {}) : [];
  const tableEntries = result ? Object.entries(result.tables || {}) : [];

  const [showFullJitterRange, setShowFullJitterRange] = useState(false);

  const meanJitterNum = useMemo(() => {
    if (!result || kind !== 'jitter') return undefined;
    for (const [k, v] of Object.entries(result.metrics || {})) {
      if (k.toLowerCase().includes('mean jitter') && typeof v === 'number' && Number.isFinite(v)) {
        return v;
      }
    }
    return undefined;
  }, [result, kind]);

  const jitterBound = jitterTolerance * 2;
  const hasJitterOutliers = useMemo(() => {
    if (!result || kind !== 'jitter' || jitterBound <= 0) return false;
    const maxJ = Number(result.metrics?.['Maximum jitter (ms)']);
    const minJ = Number(result.metrics?.['Minimum jitter (ms)']);
    return (Number.isFinite(maxJ) && maxJ > jitterBound) || (Number.isFinite(minJ) && minJ < -jitterBound);
  }, [result, kind, jitterBound]);

  return (
    <div className="analytics-wrap" aria-busy={loading || (!result && !error)}>
      {/* Compact analysis parameter toolbar */}
      <div className="chart-toolbar">
        {kind === 'statistics' && (
          <>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Field</span>
              <select
                className="select"
                value={statField}
                onChange={(e) => onPatch({ statField: e.target.value })}
              >
                {numericFields.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>X / CEP pair</span>
              <select className="select" value={statX} onChange={(e) => onPatch({ statX: e.target.value })}>
                <option value="time">time</option>
                <option value="line">line</option>
                {numericFields
                  .filter((f) => f !== 'time' && f !== 'line')
                  .map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Window</span>
              <input
                className="input"
                type="number"
                style={{ width: 62 }}
                min={1}
                value={statWindow}
                onChange={(e) => onPatch({ statWindow: Math.max(ANALYSIS_LIMITS.minWindow, Number(e.target.value) || ANALYSIS_DEFAULTS.statWindow) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>EWMA α</span>
              <input
                className="input"
                type="number"
                step="0.05"
                min={0.01}
                max={1}
                style={{ width: 62 }}
                value={statAlpha}
                onChange={(e) => onPatch({ statAlpha: Math.min(ANALYSIS_LIMITS.maxAlpha, Math.max(ANALYSIS_LIMITS.minAlpha, Number(e.target.value) || ANALYSIS_DEFAULTS.statAlpha)) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Bounds</span>
              <input
                className="input"
                style={{ width: 60 }}
                placeholder="min"
                value={statLow}
                onChange={(e) => onPatch({ statLow: e.target.value })}
              />
              <input
                className="input"
                style={{ width: 60 }}
                placeholder="max"
                value={statHigh}
                onChange={(e) => onPatch({ statHigh: e.target.value })}
              />
            </label>
          </>
        )}

        {kind === 'jitter' && (
          <>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Timestamp</span>
              <select
                className="select"
                value={jitterField}
                onChange={(e) => onPatch({ jitterField: e.target.value })}
              >
                <option value="time">time</option>
                {numericFields
                  .filter((f) => f !== 'time')
                  .map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Period (ms)</span>
              <input
                className="input"
                type="number"
                step="any"
                style={{ width: 74 }}
                value={jitterPeriod}
                onChange={(e) => onPatch({ jitterPeriod: Math.max(ANALYSIS_LIMITS.minPeriod, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterPeriod) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>±Tol (ms)</span>
              <input
                className="input"
                type="number"
                step="any"
                style={{ width: 64 }}
                value={jitterTolerance}
                onChange={(e) => onPatch({ jitterTolerance: Math.max(ANALYSIS_LIMITS.minTolerance, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterTolerance) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Debounce (ms)</span>
              <input
                className="input"
                type="number"
                step="any"
                style={{ width: 64 }}
                value={jitterDebounce}
                onChange={(e) => onPatch({ jitterDebounce: Math.max(ANALYSIS_LIMITS.minDebounce, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterDebounce) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Counter</span>
              <select
                className="select"
                value={jitterCounter}
                onChange={(e) => onPatch({ jitterCounter: e.target.value })}
              >
                <option value="">None</option>
                {numericFields
                  .filter((f) => f !== 'time' && f !== 'line')
                  .map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
              </select>
            </label>
            {jitterCounter && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <span style={{ color: 'var(--muted)' }}>Mod</span>
                <input
                  className="input"
                  type="number"
                  style={{ width: 76 }}
                  value={jitterModulus}
                  onChange={(e) => onPatch({ jitterModulus: Math.max(ANALYSIS_LIMITS.minModulus, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterModulus) })}
                />
              </label>
            )}
          </>
        )}

        {kind === 'sketch' && (
          <>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Field</span>
              <select
                className="select"
                value={sketchField}
                onChange={(e) => onPatch({ sketchField: e.target.value })}
              >
                {allFields.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
                {!profile.config.epoch_fields && <option value="text">text</option>}
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Top-K</span>
              <input
                className="input"
                type="number"
                min={1}
                max={100}
                style={{ width: 58 }}
                value={sketchK}
                onChange={(e) => onPatch({ sketchK: Math.min(ANALYSIS_LIMITS.maxSketchK, Math.max(ANALYSIS_LIMITS.minSketchK, Number(e.target.value) || ANALYSIS_DEFAULTS.sketchK)) })}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Membership probe</span>
              <input
                className="input input-mono"
                style={{ width: 150 }}
                placeholder="Bloom / Cuckoo / CMS query"
                value={sketchProbe}
                onChange={(e) => onPatch({ sketchProbe: e.target.value })}
              />
            </label>
          </>
        )}

        <button type="button" className="btn btn-xs" style={{ marginLeft: 'auto' }} onClick={runAnalysis} disabled={loading}>
          <RefreshCw size={11} /> {loading ? 'Computing…' : 'Recompute'}
        </button>
        {result && <span className="pill">{result.duration_ms} ms</span>}
      </div>

      <div className="analytics-scroll">
        {error && (
          <div className="pill pill-danger" role="alert" style={{ padding: '6px 10px', whiteSpace: 'normal' }}>
            {error}
          </div>
        )}

        {metricEntries.length > 0 && (
          <div className="kpi-grid">
            {metricEntries.map(([label, val]) => (
              <div key={label} className="kpi-card">
                <div className="kpi-label">{label}</div>
                <div className="kpi-val">{formatMetricValue(val)}</div>
              </div>
            ))}
          </div>
        )}

        {plotEntries.map(([name, spec]) => {
          const lower = name.toLowerCase();
          const plotType = lower.includes('jitter')
            ? 'jitter'
            : lower.includes('histogram')
            ? 'bar'
            : lower.includes('density')
            ? 'area'
            : 'line';
          return (
            <div
              key={name}
              style={{
                border: '1px solid var(--border)',
                borderRadius: 6,
                background: 'var(--panel)',
                padding: 6,
                display: 'flex',
                flexDirection: 'column',
                gap: 4,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                <div style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)' }}>{name}</div>
                {plotType === 'jitter' && jitterBound > 0 && (
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--muted)' }}>
                    <span>
                      {showFullJitterRange
                        ? 'Y-axis: full range'
                        : `Y-axis: ±${jitterBound} ms${hasJitterOutliers ? ' (outliers in KPIs & tables)' : ''}`}
                    </span>
                    {hasJitterOutliers && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ padding: '1px 6px', fontSize: 10.5 }}
                        onClick={() => setShowFullJitterRange((v) => !v)}
                      >
                        {showFullJitterRange ? `Clamp ±${jitterBound} ms` : 'Full range'}
                      </button>
                    )}
                  </div>
                )}
              </div>
              <div style={{ height: 240, width: '100%' }}>
                <Plot
                  type={plotType}
                  sets={[{ name, profileId: profile.id, x: spec.x, ys: spec.ys, rows: spec.rows }]}
                  dark={dark}
                  cursor={cursor}
                  onCursor={onCursor}
                  playhead={playhead}
                  onPlayhead={onPlayhead}
                  tolerance={plotType === 'jitter' ? jitterTolerance : undefined}
                  mean={plotType === 'jitter' ? meanJitterNum : undefined}
                  clampJitter={plotType === 'jitter' ? !showFullJitterRange : undefined}
                  onBookmark={onBookmark}
                  plotKey={`analytics:${kind}:${name}`}
                  pinController={pinController}
                />
              </div>
            </div>
          );
        })}

        {tableEntries.map(([name, trows]) => {
          if (!trows || trows.length === 0) return null;
          const cols = Object.keys(trows[0]).filter(key => key !== '@id');
          const hasLogs = typeof trows[0]['@id'] === 'number';
          return (
            <div key={name} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)' }}>
                {name} ({trows.length})
              </div>
              <div style={{ overflowX: 'auto' }}>
                <table className="mini-table">
                  <thead>
                    <tr>
                      {hasLogs && <th>Source</th>}
                      {cols.map((c) => (
                        <th key={c}>{c}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {trows.slice(0, 60).map((r, i) => (
                      <tr key={i}>
                        {hasLogs && <td><CopyLogs read={() => api.getLogText(profile.id, [Number(r['@id'])])} /></td>}
                        {cols.map((c) => (
                          <td key={c}>{String(r[c] ?? '')}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
