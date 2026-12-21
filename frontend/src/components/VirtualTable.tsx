import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, BookmarkPlus, Download, Search } from 'lucide-react';
import { api } from '../api';
import { CopyLogs, copyShortcut } from '../CopyLogs';
import type { FlatRow } from '../types';

const ROW_HEIGHT = 26;
const PAGE_SIZE = 200;

interface Props {
  profileId: string;
  unit: 'log' | 'epoch' | 'sample';
  fields: string[];
  sortField: string;
  sortDir: 'asc' | 'desc';
  search: string;
  cursor: number | null;
  onSort: (field: string, dir: 'asc' | 'desc') => void;
  onSearch: (q: string) => void;
  onCursor: (seconds: number | null) => void;
  onBookmark: (time: number | null, line: number) => void;
}

function formatCell(val: string | number | null | undefined): string {
  if (val === null || val === undefined) return '';
  if (typeof val === 'number') return Number.isInteger(val) ? String(val) : val.toFixed(6).replace(/\.?0+$/, '');
  return String(val);
}

export const VirtualTable: React.FC<Props> = ({
  profileId,
  unit,
  fields,
  sortField,
  sortDir,
  search,
  cursor,
  onSort,
  onSearch,
  onCursor,
  onBookmark,
}) => {
  const epochs = unit !== 'log';
  const [rows, setRows] = useState<FlatRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [sortMethod, setSortMethod] = useState<string>('');
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportH, setViewportH] = useState(360);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // Positions are relative to the filtered sort order, not the recycled DOM rows or source line numbers.
  const [selected, setSelected] = useState(() => new Map<number, number>());
  const pageStart = page * PAGE_SIZE;
  const pageSelected = rows.length > 0 && rows.every((_, i) => selected.has(pageStart + i));

  function selectRows(start: number, end: number, checked: boolean) {
    const next = new Map(selected);
    for (let i = start; i < end; i++) {
      if (checked) next.set(pageStart + i, Number(rows[i]['@id']));
      else next.delete(pageStart + i);
    }
    setSelected(next);
  }

  const columns = useMemo(() => {
    const extra = fields.filter((f) => f !== 'line' && f !== 'time' && f !== 'text');
    return epochs ? ['line', 'time', ...extra] : ['line', 'time', ...extra, 'text'];
  }, [fields, epochs]);

  useEffect(() => {
    setPage(0);
    setSelected(new Map());
  }, [profileId, sortField, sortDir, search]);

  useEffect(() => {
    if (!profileId) {
      setRows([]);
      setTotal(0);
      return;
    }
    let active = true;
    setLoading(true);
    setError('');
    api
      .getProfileRecords(profileId, {
        offset: page * PAGE_SIZE,
        limit: PAGE_SIZE,
        sort_field: sortField,
        direction: sortDir,
        contains: search,
      })
      .then((res) => {
        if (!active) return;
        if (scrollRef.current) scrollRef.current.scrollTop = 0;
        setRows(res.records || []);
        setTotal(res.total || 0);
        setSortMethod(res.sort_method || '');
      })
      .catch((err: unknown) => {
        if (!active) return;
        setRows([]);
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [profileId, page, sortField, sortDir, search]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setViewportH(el.clientHeight || 360));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const startIdx = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - 4);
  const visibleCount = Math.ceil(viewportH / ROW_HEIGHT) + 10;
  const endIdx = Math.min(rows.length, startIdx + visibleCount);
  const activeCursorTime = useMemo(() => {
    if (cursor === null) return null;
    let best: number | null = null;
    let hasAfter = false;
    for (const row of rows) {
      const t = typeof row.time === 'number' ? row.time : null;
      if (t === null) continue;
      if (t <= cursor + 1e-9) {
        if (best === null || t > best) best = t;
      } else {
        hasAfter = true;
      }
    }
    if (best === null) return null;
    if (Math.abs(cursor - best) <= 1e-9 || hasAfter || page + 1 >= totalPages) return best;
    return null;
  }, [rows, cursor, page, totalPages]);

  const colWidth = (col: string) => {
    if (col === 'line') return 68;
    if (col === 'time') return epochs ? 165 : 138;
    if (epochs) return Math.max(118, col.length * 7 + 32);
    if (col === 'text') return 460;
    return 118;
  };

  return (
    <div className="table-wrap" aria-busy={loading} onKeyDown={copyShortcut}>
      <div className="table-bar">
        {!epochs && <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flex: 1, maxWidth: 260 }}>
          <Search size={12} style={{ color: 'var(--muted)' }} />
          <input
            className="input"
            style={{ height: 22, flex: 1 }}
            placeholder="Filter extracted rows…"
            value={search}
            onChange={(e) => onSearch(e.target.value)}
          />
        </div>}
        <span className="pill">
          {total.toLocaleString()} {epochs ? `${unit}s` : 'rows'}{sortMethod === 'external_merge_sort' ? ' · ext-sort' : ''}
        </span>
        {selected.size > 0 && (
          <>
            <CopyLogs unit={unit} count={selected.size} read={() => api.getLogText(profileId,
              Array.from(selected).sort(([a], [b]) => a - b).map(([, id]) => id))} />
            <button type="button" className="btn btn-xs" onClick={() => setSelected(new Map())}>Clear selection</button>
          </>
        )}
        {loading && <span style={{ fontSize: 11, color: 'var(--muted)' }}>Loading…</span>}
        {error && <span className="pill pill-danger" role="alert">{error}</span>}
        <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 4 }}>
          <button
            type="button"
            className="btn btn-xs"
            disabled={page <= 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            Prev
          </button>
          <span style={{ fontSize: 11, color: 'var(--muted)' }}>
            {page + 1}/{totalPages}
          </span>
          <button
            type="button"
            className="btn btn-xs"
            disabled={page + 1 >= totalPages}
            onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
          >
            Next
          </button>
          <a
            className="btn btn-xs"
            href={api.exportProfileUrl(profileId, 'csv', sortField, sortDir)}
            style={{ textDecoration: 'none' }}
          >
            <Download size={11} /> CSV
          </a>
          <a
            className="btn btn-xs"
            href={api.exportProfileUrl(profileId, 'json', sortField, sortDir)}
            style={{ textDecoration: 'none' }}
          >
            JSON
          </a>
        </div>
      </div>

      <div
        ref={scrollRef}
        className="vtable-scroll"
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
      >
        <div className="vtable-head">
          <div className="vtable-th log-select">
            <input type="checkbox" aria-label={`Select all ${unit}s on this page`} title="Select all rows on this page"
              disabled={loading || !rows.length} checked={pageSelected}
              onChange={e => selectRows(0, rows.length, e.target.checked)} />
          </div>
          <div className="vtable-th" style={{ width: 32, justifyContent: 'center' }} title="Bookmark">
            ★
          </div>
          {columns.map((col) => {
            const active = sortField === col;
            const label = epochs && col === 'line' ? unit : epochs && col === 'time' ? 'time (s)' : col;
            return (
              <div
                key={col}
                className="vtable-th"
                style={{ width: colWidth(col) }}
                onClick={() => onSort(col, active && sortDir === 'asc' ? 'desc' : 'asc')}
                title={`Sort by ${label}`}
              >
                <span>{label}</span>
                {active && (sortDir === 'asc' ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}
              </div>
            );
          })}
        </div>

        <div style={{ position: 'relative', height: Math.max(rows.length * ROW_HEIGHT, 26) }}>
          {rows.slice(startIdx, endIdx).map((row, offset) => {
            const idx = startIdx + offset;
            const tVal = typeof row.time === 'number' ? row.time : null;
            const lineNo = typeof row.line === 'number' ? row.line : idx + 1;
            const isNearCursor = activeCursorTime !== null && tVal !== null && Math.abs(tVal - activeCursorTime) <= 1e-9;
            const checked = selected.has(pageStart + idx);
            return (
              <div
                key={`${lineNo}-${idx}`}
                className={`vtable-row ${isNearCursor ? 'cursor-hit' : ''} ${checked ? 'selected' : ''}`}
                style={{ top: idx * ROW_HEIGHT }}
                tabIndex={-1}
                onClick={event => {
                  if (loading || !window.getSelection()?.isCollapsed || (event.target as Element).closest('button, input')) return;
                  event.currentTarget.focus({ preventScroll: true });
                  selectRows(idx, idx + 1, !checked);
                }}
                onMouseEnter={() => {
                  if (tVal !== null) onCursor(tVal);
                }}
              >
                <div className="vtable-td log-select">
                  <input type="checkbox" aria-label={`Select ${epochs ? unit : 'log line'} ${lineNo}`} checked={checked} disabled={loading}
                    onChange={e => selectRows(idx, idx + 1, e.target.checked)} />
                </div>
                <div className="vtable-td" style={{ width: 32, textAlign: 'center', padding: 0 }}>
                  <button
                    type="button"
                    className="btn btn-xs btn-icon"
                    style={{ border: 'none', background: 'transparent', height: 22 }}
                    title={epochs ? `Bookmark ${unit}` : 'Bookmark timestamp/line'}
                    onClick={() => onBookmark(tVal, lineNo)}
                  >
                    <BookmarkPlus size={11} />
                  </button>
                </div>
                {columns.map((col) => {
                  const value = row[col];
                  const coordinate = epochs && (col === 'lat' || col === 'lon');
                  const cell = coordinate && typeof value === 'number' ? String(Number(value.toFixed(9)))
                    : epochs && col === 'time' && value != null ? String(value) : formatCell(value);
                  return <div key={col} className="vtable-td" style={{ width: colWidth(col) }}
                    title={epochs && typeof value === 'number' ? String(value) : cell}>{cell}</div>;
                })}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};
