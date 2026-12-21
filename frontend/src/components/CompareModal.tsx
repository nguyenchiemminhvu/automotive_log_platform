import React, { useEffect, useMemo, useState } from 'react';
import { GitCompare, X } from 'lucide-react';
import { api } from '../api';
import { ANALYSIS_DEFAULTS, ANALYSIS_LIMITS } from '../analysisDefaults';
import Plot from '../Plot';
import type { ChartKind, CompareResult, ProfileRecord, SessionSummary } from '../types';

const MAX_COMPARISON_COLUMNS = 12;
const MIN_COMPARE_PERIOD_MS = 1;

type ComparisonRow = Record<string, unknown>;

function formatComparisonValue(value: unknown, fractionDigits: number): string {
  if (typeof value === 'number') {
    return Number.isInteger(value) ? value.toLocaleString() : value.toFixed(fractionDigits);
  }
  return String(value ?? '—');
}

const ComparisonTable: React.FC<{
  title: string;
  rows: ComparisonRow[];
  fractionDigits: number;
}> = ({ title, rows, fractionDigits }) => {
  if (!rows.length) return null;
  const columns = Object.keys(rows[0]).slice(0, MAX_COMPARISON_COLUMNS);
  return (
    <div>
      <div style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)', marginBottom: 4 }}>
        {title}
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="mini-table">
          <thead>
            <tr>
              {columns.map((key) => (
                <th key={key}>{key}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, idx) => (
              <tr key={idx}>
                {columns.map((key) => (
                  <td key={key}>{formatComparisonValue(row[key], fractionDigits)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

interface Props {
  sessionId: string;
  sessions: SessionSummary[];
  currentProfiles: ProfileRecord[];
  dark: boolean;
  cursor: number | null;
  playhead?: number | null;
  onCursor: (seconds: number | null) => void;
  onPlayhead?: (seconds: number | null) => void;
  onClose: () => void;
}

export const CompareModal: React.FC<Props> = ({
  sessionId,
  sessions,
  currentProfiles,
  dark,
  cursor,
  playhead,
  onCursor,
  onPlayhead,
  onClose,
}) => {
  const [otherSessionId, setOtherSessionId] = useState<string>('');
  const [otherProfiles, setOtherProfiles] = useState<ProfileRecord[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>(() =>
    currentProfiles.filter((p) => p.status === 'ready').slice(0, 2).map((p) => p.id),
  );
  const [chartType, setChartType] = useState<ChartKind>('line');
  const timeline = chartType === 'timeline';
  const [xField, setXField] = useState('time');
  const [yField, setYField] = useState('');
  const [period, setPeriod] = useState<number>(ANALYSIS_DEFAULTS.jitterPeriod);
  const [tolerance, setTolerance] = useState<number>(ANALYSIS_DEFAULTS.jitterTolerance);
  const [result, setResult] = useState<CompareResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!otherSessionId) {
      setOtherProfiles([]);
      return;
    }
    api
      .getSession(otherSessionId)
      .then((s) => setOtherProfiles(s.profiles.filter((p) => p.status === 'ready')))
      .catch(() => setOtherProfiles([]));
  }, [otherSessionId]);

  const available = useMemo(() => {
    const map = new Map<string, ProfileRecord & { sessionLabel: string }>();
    for (const p of currentProfiles) {
      if (p.status === 'ready') map.set(p.id, { ...p, sessionLabel: 'Current session' });
    }
    const otherName = sessions.find((s) => s.id === otherSessionId)?.name || 'Other session';
    for (const p of otherProfiles) {
      if (p.status === 'ready' && !map.has(p.id)) map.set(p.id, { ...p, sessionLabel: otherName });
    }
    return Array.from(map.values());
  }, [currentProfiles, otherProfiles, otherSessionId, sessions]);

  const commonNumeric = useMemo(() => {
    const all = new Set<string>();
    for (const id of selectedIds) {
      const p = available.find((x) => x.id === id);
      if (p) {
        for (const f of p.numeric_fields) {
          if (f !== 'time' && f !== 'line') all.add(f);
        }
      }
    }
    return Array.from(all);
  }, [selectedIds, available]);

  const runCompare = () => {
    if (selectedIds.length < 2) {
      setError('Select at least 2 extracted profiles to compare.');
      return;
    }
    setLoading(true);
    setError('');
    api
      .compareProfiles(sessionId, {
        profile_ids: selectedIds,
        timeline,
        x: xField,
        field: yField,
        period,
        tolerance,
      })
      .then((res) => setResult(res))
      .catch((err: unknown) => {
        setResult(null);
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (selectedIds.length >= 2) runCompare();
  }, [selectedIds.join(','), timeline, xField, yField, period, tolerance]);

  const toggleProfile = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <GitCompare size={15} style={{ color: 'var(--accent)' }} />
            <span>Compare Windows & Cross-Session Overlay</span>
          </div>
          <button type="button" className="btn btn-xs btn-icon" onClick={onClose}>
            <X size={13} />
          </button>
        </div>

        <div className="modal-body">
          {/* Profile selector across current and other sessions */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <span style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)' }}>Profiles:</span>
            {available.map((p) => {
              const sel = selectedIds.includes(p.id);
              return (
                <button
                  key={p.id}
                  type="button"
                  className={`chip ${sel ? 'selected' : ''}`}
                  onClick={() => toggleProfile(p.id)}
                >
                  <span>{p.name}</span>
                  <span className="chip-sample">
                    {p.sessionLabel} · {p.match_count.toLocaleString()}
                  </span>
                </button>
              );
            })}
            <select
              className="select"
              style={{ marginLeft: 'auto' }}
              value={otherSessionId}
              onChange={(e) => setOtherSessionId(e.target.value)}
            >
              <option value="">+ Include another session…</option>
              {sessions
                .filter((s) => s.id !== sessionId)
                .map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
            </select>
          </div>

          {/* Chart & comparison controls */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Overlay chart</span>
              <select
                className="select"
                value={chartType}
                onChange={(e) => setChartType(e.target.value as ChartKind)}
              >
                <option value="line">Line overlay</option>
                <option value="area">Area overlay</option>
                <option value="scatter">Scatter overlay</option>
                <option value="box">Box comparison</option>
                <option value="density">Density overlay</option>
                <option value="timeline">Event timeline</option>
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>X</span>
              <select className="select" value={xField} onChange={(e) => setXField(e.target.value)}>
                <option value="time">time</option>
                <option value="line">line</option>
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>{timeline ? 'Statistics field' : 'Y field'}</span>
              <select className="select" value={yField} onChange={(e) => setYField(e.target.value)}>
                <option value="">Auto first numeric</option>
                {commonNumeric.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
              </select>
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>Jitter period (ms)</span>
              <input
                className="input"
                type="number"
                style={{ width: 72 }}
                value={period}
                onChange={(e) => setPeriod(Math.max(MIN_COMPARE_PERIOD_MS, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterPeriod))}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>±Tol (ms)</span>
              <input
                className="input"
                type="number"
                style={{ width: 60 }}
                value={tolerance}
                onChange={(e) => setTolerance(Math.max(ANALYSIS_LIMITS.minTolerance, Number(e.target.value) || ANALYSIS_DEFAULTS.jitterTolerance))}
              />
            </label>
            <button type="button" className="btn btn-primary btn-xs" onClick={runCompare} disabled={loading}>
              {loading ? 'Comparing…' : 'Refresh compare'}
            </button>
          </div>

          {error && <div className="pill pill-danger">{error}</div>}

          {result && result.sets.length > 0 && (
            <>
              <div style={{ height: 320, width: '100%', border: '1px solid var(--border)', borderRadius: 6, padding: 6 }}>
                <Plot
                  type={chartType}
                  sets={result.sets.map((s) => ({
                    name: s.name,
                    profileId: s.profile_id,
                    x: s.x,
                    ys: timeline ? [] : s.ys,
                    rows: s.rows,
                  }))}
                  dark={dark}
                  cursor={cursor}
                  onCursor={onCursor}
                  playhead={playhead}
                  onPlayhead={onPlayhead}
                />
              </div>

              <ComparisonTable
                title="Side-by-side Statistics Comparison"
                rows={result.statistics_comparison}
                fractionDigits={4}
              />

              <ComparisonTable
                title="Side-by-side Jitter & Timing Comparison"
                rows={result.jitter_comparison}
                fractionDigits={3}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
};
