import { useEffect, useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { format, seconds } from './plotOptions';
import type { BookmarkRecord, ChartPin, WindowState } from './types';

export interface PinTarget {
  series: string;
  row_id: number | null;
  line_no: number | null;
  time_val: number | null;
  x: number;
  y: number;
  summary: string;
}

export interface PinController {
  enabled: boolean;
  readOnly: boolean;
  pins: BookmarkRecord[];
  onCreate: (plot: string, target: PinTarget, note: string) => Promise<void>;
  onEdit: (id: string, note: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}

export interface PlacedPin {
  bookmark: BookmarkRecord;
  number: number;
  x: number;
  y: number;
  meta: string;
}

export interface PinDraft {
  mode: 'create' | 'edit';
  x: number;
  y: number;
  summary: string;
  initialNote: string;
  bookmarkId?: string;
  target?: PinTarget;
}

const PIN_COLORS = ['#e59326', '#e05252', '#0e9384', '#4374ee', '#8954d5', '#d34d72'];

export function chartPlotKey(win: Pick<WindowState, 'chartType' | 'xField' | 'yFields'>, xAxis?: string) {
  const x = xAxis || win.xField || 'time';
  if (win.chartType === 'route3d') return 'map';
  if (win.chartType === 'map' || win.chartType === 'box' || win.chartType === 'density') {
    return win.chartType;
  }
  if (win.chartType === 'pie') return `pie:${win.yFields[0] || x}`;
  if (win.chartType === 'histogram') return `histogram:${win.yFields[0] || ''}`;
  if (win.chartType === 'heatmap') return `heatmap:${x}:${win.yFields.join(',')}`;
  return `${win.chartType}:${x}`;
}

export function windowPins(bookmarks: BookmarkRecord[], windowId: string, profileId: string, plot?: string) {
  return bookmarks
    .filter(
      (b) =>
        b.pin !== null &&
        b.profile_id === profileId &&
        b.pin.window_id === windowId &&
        (plot === undefined || b.pin.plot === plot),
    )
    .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
}

export function formatPinAnchor(pin: ChartPin, timeVal: number | null, lineNo: number | null, isTimeAxis = false) {
  const parts: string[] = [];
  if (pin.series) parts.push(pin.series);
  if (pin.plot === 'map') {
    parts.push(`${pin.x.toFixed(6)}°, ${pin.y.toFixed(6)}°`);
  } else if (pin.plot.startsWith('pie:')) {
    parts.push(`${format(pin.x)} (${format(pin.y)}%)`);
  } else if (pin.plot.startsWith('box:')) {
    parts.push(`Median ${format(pin.y)}`);
  } else if (pin.plot.startsWith('heatmap:')) {
    if (timeVal != null) parts.push(seconds(timeVal));
  } else {
    if (isTimeAxis || (timeVal != null && Math.abs(pin.x - timeVal) < 1e-6)) parts.push(seconds(pin.x));
    else parts.push(`x=${format(pin.x)}`);
    parts.push(`y=${format(pin.y)}`);
  }
  if (lineNo != null) parts.push(`L${lineNo}`);
  return parts.join(' · ');
}

interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

function layoutCallouts(pins: PlacedPin[], width: number, height: number) {
  const placed: Box[] = [];
  const boxW = Math.min(196, Math.max(132, Math.floor(width * 0.28)));
  const boxH = 44;
  const pad = 8;
  const collides = (a: Box) => placed.some(
    (b) => a.left < b.left + b.width + 6 && a.left + a.width + 6 > b.left &&
      a.top < b.top + b.height + 6 && a.top + a.height + 6 > b.top,
  );

  return pins.map((pin) => {
    const candidates: Array<[number, number]> = [
      [pin.x - boxW / 2, pin.y - boxH - 18],
      [pin.x + 16, pin.y - boxH - 10],
      [pin.x - boxW - 16, pin.y - boxH - 10],
      [pin.x - boxW / 2, pin.y + 18],
      [pin.x + 16, pin.y + 14],
      [pin.x - boxW - 16, pin.y + 14],
      [pin.x - boxW / 2, pin.y - boxH * 2 - 26],
      [pin.x - boxW / 2, pin.y + boxH + 26],
    ];
    let chosen: Box | undefined;
    for (const [cx, cy] of candidates) {
      const box = {
        left: Math.max(pad, Math.min(width - boxW - pad, cx)),
        top: Math.max(pad, Math.min(height - boxH - pad, cy)),
        width: boxW,
        height: boxH,
      };
      if (!collides(box)) {
        chosen = box;
        break;
      }
    }
    if (!chosen) {
      const base = {
        left: Math.max(pad, Math.min(width - boxW - pad, pin.x - boxW / 2)),
        top: Math.max(pad, Math.min(height - boxH - pad, pin.y - boxH - 18)),
        width: boxW,
        height: boxH,
      };
      while (collides(base) && base.top + boxH + pad < height) {
        base.top = Math.min(height - boxH - pad, base.top + boxH + 6);
      }
      chosen = base;
    }
    placed.push(chosen);
    const anchorX = Math.max(chosen.left, Math.min(chosen.left + chosen.width, pin.x));
    const anchorY = Math.max(chosen.top, Math.min(chosen.top + chosen.height, pin.y));
    return { pin, box: chosen, anchorX, anchorY };
  });
}

export function PinOverlay({
  pins,
  width,
  height,
  readOnly,
  draft,
  onSelectPin,
  onSaveDraft,
  onDeleteDraft,
  onCloseDraft,
}: {
  pins: PlacedPin[];
  width: number;
  height: number;
  readOnly: boolean;
  draft: PinDraft | null;
  onSelectPin: (pin: PlacedPin) => void;
  onSaveDraft: (note: string) => Promise<void>;
  onDeleteDraft: (id: string) => Promise<void>;
  onCloseDraft: () => void;
}) {
  const [text, setText] = useState(draft?.initialNote ?? '');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setText(draft?.initialNote ?? '');
    setErr('');
    setBusy(false);
    if (draft) {
      window.requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [draft]);

  const cards = width > 0 && height > 0 ? layoutCallouts(pins, width, height) : [];
  const editorW = Math.min(256, Math.max(190, width - 16));
  const editorH = 148;
  const editorLeft = draft ? Math.max(8, Math.min(width - editorW - 8, draft.x + 14 > width - editorW ? draft.x - editorW - 14 : draft.x + 14)) : 0;
  const editorTop = draft ? Math.max(8, Math.min(height - editorH - 8, draft.y - 24)) : 0;

  async function submit() {
    const trimmed = text.trim();
    if (!trimmed) {
      setErr('Enter a note before saving.');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await onSaveDraft(trimmed);
      onCloseDraft();
    } catch (reason) {
      setErr(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }

  async function remove() {
    if (!draft?.bookmarkId) return;
    setBusy(true);
    setErr('');
    try {
      await onDeleteDraft(draft.bookmarkId);
      onCloseDraft();
    } catch (reason) {
      setErr(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }

  return (
    <div className="pin-layer" aria-label="Pinned chart notes">
      {cards.length > 0 && (
        <svg className="pin-leaders" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
          {cards.map(({ pin, anchorX, anchorY }) => (
            <line
              key={pin.bookmark.id}
              x1={pin.x}
              y1={pin.y}
              x2={anchorX}
              y2={anchorY}
              stroke={PIN_COLORS[(pin.number - 1) % PIN_COLORS.length]}
              strokeWidth={1.5}
              strokeOpacity={0.9}
            />
          ))}
        </svg>
      )}
      {cards.map(({ pin, box }) => {
        const color = PIN_COLORS[(pin.number - 1) % PIN_COLORS.length];
        return (
          <div key={pin.bookmark.id} className="pin-item" data-pin-id={pin.bookmark.id}>
            <button
              type="button"
              className="pin-dot"
              style={{ left: pin.x, top: pin.y, background: color }}
              title={`#${pin.number} ${pin.meta}\n${pin.bookmark.note}`}
              aria-label={`Pinned note ${pin.number}: ${pin.bookmark.note}`}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onSelectPin(pin);
              }}
            >
              {pin.number}
            </button>
            <button
              type="button"
              className="pin-card"
              style={{ left: box.left, top: box.top, width: box.width, borderColor: color }}
              title={`#${pin.number} ${pin.meta}\n${pin.bookmark.note}`}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onSelectPin(pin);
              }}
            >
              <span className="pin-card-head" style={{ color }}>
                {pin.number} · {pin.meta}
              </span>
              <span className="pin-card-body">{pin.bookmark.note}</span>
            </button>
          </div>
        );
      })}
      {draft && (
        <div
          className="pin-editor"
          role="dialog"
          aria-label={draft.mode === 'create' ? 'Add pinned note' : 'Edit pinned note'}
          style={{ left: editorLeft, top: editorTop, width: editorW }}
          onPointerDown={(e) => e.stopPropagation()}
          onPointerUp={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
          onWheel={(e) => e.stopPropagation()}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              onCloseDraft();
            } else if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !readOnly) {
              e.preventDefault();
              void submit();
            }
          }}
        >
          <div className="pin-editor-head">
            <strong title={draft.summary}>{draft.summary}</strong>
          </div>
          {readOnly ? (
            <div className="pin-editor-readonly">{draft.initialNote}</div>
          ) : (
            <textarea
              ref={inputRef}
              className="pin-editor-input"
              rows={3}
              placeholder="Write a note for this point…"
              value={text}
              disabled={busy}
              onChange={(e) => setText(e.target.value)}
            />
          )}
          {err && <div className="pin-editor-error" role="alert">{err}</div>}
          <div className="pin-editor-actions">
            {draft.mode === 'edit' && draft.bookmarkId && !readOnly && (
              <button type="button" className="btn btn-xs btn-danger" disabled={busy} onClick={() => void remove()}>
                <Trash2 size={11} /> Delete
              </button>
            )}
            <span style={{ flex: 1 }} />
            <button type="button" className="btn btn-xs" disabled={busy} onClick={onCloseDraft}>
              {readOnly ? 'Close' : 'Cancel'}
            </button>
            {!readOnly && (
              <button type="button" className="btn btn-xs btn-primary" disabled={busy} onClick={() => void submit()}>
                {busy ? 'Saving…' : 'Save'}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
