import React, { useEffect, useMemo, useState } from 'react';
import { GitCompare, X } from 'lucide-react';
import { api } from '../api';
import Plot from '../Plot';
import type { ChartKind, CompareResult, ProfileRecord, SessionSummary } from '../types';

interface Props {
  sessionId: string;
  sessions: SessionSummary[];
  currentProfiles: ProfileRecord[];
  dark: boolean;
  cursor: number | null;
  onCursor: (seconds: number | null) => void;
  onClose: () => void;
}

export const CompareModal: React.FC<Props> = ({
  sessionId,
  sessions,
  currentProfiles,
  dark,
  cursor,
  onCursor,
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
  const [period, setPeriod] = useState(1000);
  const [tolerance, setTolerance] = useState(25);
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
                onChange={(e) => setPeriod(Math.max(1, Number(e.target.value) || 1000))}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ color: 'var(--muted)' }}>±Tol (ms)</span>
              <input
                className="input"
                type="number"
                style={{ width: 60 }}
                value={tolerance}
                onChange={(e) => setTolerance(Math.max(0, Number(e.target.value) || 25))}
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
                />
              </div>

              {result.statistics_comparison.length > 0 && (
                <div>
                  <div style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)', marginBottom: 4 }}>
                    Side-by-side Statistics Comparison
                  </div>
                  <div style={{ overflowX: 'auto' }}>
                    <table className="mini-table">
                      <thead>
                        <tr>
                          {Object.keys(result.statistics_comparison[0]).slice(0, 12).map((k) => (
                            <th key={k}>{k}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {result.statistics_comparison.map((row, idx) => (
                          <tr key={idx}>
                            {Object.keys(result.statistics_comparison[0])
                              .slice(0, 12)
                              .map((k) => {
                                const v = row[k];
                                return (
                                  <td key={k}>
                                    {typeof v === 'number'
                                      ? Number.isInteger(v)
                                        ? v.toLocaleString()
                                        : v.toFixed(4)
                                      : String(v ?? '—')}
                                  </td>
                                );
                              })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {result.jitter_comparison.length > 0 && (
                <div>
                  <div style={{ fontWeight: 600, fontSize: 11.5, color: 'var(--muted)', marginBottom: 4 }}>
                    Side-by-side Jitter & Timing Comparison
                  </div>
                  <div style={{ overflowX: 'auto' }}>
                    <table className="mini-table">
                      <thead>
                        <tr>
                          {Object.keys(result.jitter_comparison[0]).slice(0, 12).map((k) => (
                            <th key={k}>{k}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {result.jitter_comparison.map((row, idx) => (
                          <tr key={idx}>
                            {Object.keys(result.jitter_comparison[0])
                              .slice(0, 12)
                              .map((k) => {
                                const v = row[k];
                                return (
                                  <td key={k}>
                                    {typeof v === 'number'
                                      ? Number.isInteger(v)
                                        ? v.toLocaleString()
                                        : v.toFixed(3)
                                      : String(v ?? '—')}
                                  </td>
                                );
                              })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
