import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  BarChart3,
  Copy,
  GripVertical,
  Hash,
  LineChart,
  Maximize2,
  Minimize2,
  Move,
  MoveHorizontal,
  MoveVertical,
  Table2,
  Timer,
  X,
} from 'lucide-react';
import { api } from '../api';
import { chartPlotKey, windowPins, type PinController, type PinTarget } from '../chartPins';
import Plot from '../Plot';
import { AnalyticsView } from './AnalyticsView';
import { GnssBar } from './GnssBar';
import { isGnss } from '../types';
import { buildMatcherConfig, MatcherBar } from './MatcherBar';
import { VirtualTable } from './VirtualTable';
import type {
  BookmarkRecord,
  ChartKind,
  FileRecord,
  FlatRow,
  MatcherConfig,
  PatternRecord,
  ProfileRecord,
  TemplateItem,
  WindowState,
  WindowView,
} from '../types';

const GeoMap = React.lazy(() => import('../GeoMap'));
const Route3D = React.lazy(() => import('../Route3D'));

const CHART_TYPES: Array<{ id: ChartKind; label: string }> = [
  { id: 'line', label: 'Line' },
  { id: 'area', label: 'Area' },
  { id: 'step', label: 'Step' },
  { id: 'bar', label: 'Bar' },
  { id: 'scatter', label: 'Scatter' },
  { id: 'histogram', label: 'Histogram' },
  { id: 'density', label: 'Density (KDE)' },
  { id: 'box', label: 'Box plot' },
  { id: 'heatmap', label: 'Heatmap' },
  { id: 'pie', label: 'Pie / Category' },
  { id: 'timeline', label: 'Event Timeline' },
  { id: 'map', label: '2D Geo Map' },
  { id: 'route3d', label: '3D Geo Route' },
];

interface Props {
  reportOnly: boolean;
  sessionId: string;
  win: WindowState;
  files: FileRecord[];
  profile: ProfileRecord | undefined;
  templates: TemplateItem[];
  patterns: PatternRecord[];
  bookmarks: BookmarkRecord[];
  readOnly: boolean;
  pinMode: boolean;
  dark: boolean;
  cursor: number | null;
  maximized: boolean;
  freeMode: boolean;
  onPatch: (patch: Partial<WindowState>) => void;
  onProfileCreated: (profile: ProfileRecord, reused: boolean) => void;
  onSavePattern: (name: string, config: MatcherConfig, regex: string, flags: string) => void;
  onBookmark: (profileId: string, time: number | null, line: number) => void;
  onPinCreate: (profileId: string, plot: string, target: PinTarget, note: string) => Promise<void>;
  onPinEdit: (id: string, note: string) => Promise<void>;
  onPinDelete: (id: string) => Promise<void>;
  onCursor: (seconds: number | null) => void;
  onDuplicate: () => void;
  onMaximize: () => void;
  onClose: () => void;
  onBringFront?: () => void;
  onDragStartWindow?: (id: string) => void;
  onDropWindow?: (targetId: string) => void;
}

function guessGeoFields(fields: string[]): string[] {
  const find = (names: string[]) =>
    fields.find((f) => names.includes(f.toLowerCase().replace(/[^a-z0-9]/g, '')));
  const lat = find(['lat', 'latitude', 'latdeg', 'gpslat', 'gnsslat', 'poslat']) || '';
  const lon = find(['lon', 'lng', 'longitude', 'londeg', 'gpslon', 'gnsslon', 'poslon']) || '';
  const alt = find(['hmsl', 'alt', 'altitude', 'height', 'altm', 'altitudem', 'mslheight'])
    || find(['heightellipsoidm', 'ellipsheight']);
  return alt ? [lat, lon, alt] : [lat, lon];
}

export const AnalysisWindow: React.FC<Props> = ({
  reportOnly,
  sessionId,
  win,
  files,
  profile,
  templates,
  patterns,
  bookmarks,
  readOnly,
  pinMode,
  dark,
  cursor,
  maximized,
  freeMode,
  onPatch,
  onProfileCreated,
  onSavePattern,
  onBookmark,
  onPinCreate,
  onPinEdit,
  onPinDelete,
  onCursor,
  onDuplicate,
  onMaximize,
  onClose,
  onBringFront,
  onDragStartWindow,
  onDropWindow,
}) => {
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState('');
  const [seriesRows, setSeriesRows] = useState<FlatRow[]>([]);
  const [seriesMeta, setSeriesMeta] = useState<{ x: string; ys: string[]; total: number; sampled: boolean }>({
    x: 'time',
    ys: [],
    total: 0,
    sampled: false,
  });
  const [seriesLoading, setSeriesLoading] = useState(false);
  const [seriesError, setSeriesError] = useState('');
  const [metricView, setMetricView] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const dragStateRef = useRef<{ kind: 'move' | 'resize'; startX: number; startY: number; origX: number; origY: number; origW: number; origH: number } | null>(null);

  const readyFiles = useMemo(() => files.filter((f) => f.status === 'ready'), [files]);
  const activePlotKey = chartPlotKey(win, seriesMeta.x || win.xField || 'time');
  const pinController = useMemo<PinController>(
    () => ({
      enabled: pinMode && !readOnly,
      readOnly,
      pins: profile ? windowPins(bookmarks, win.id, profile.id) : [],
      onCreate: (plot, target, note) => (profile ? onPinCreate(profile.id, plot, target, note) : Promise.resolve()),
      onEdit: onPinEdit,
      onDelete: onPinDelete,
    }),
    [pinMode, readOnly, bookmarks, win.id, profile, onPinCreate, onPinEdit, onPinDelete],
  );
  const source = files.find(f => f.id === win.fileId);
  const gnss = source && isGnss(source.format) ? source : undefined;
  const model = gnss && win.gnssMessage && Object.hasOwn(gnss.message_types, win.gnssMessage)
    ? win.gnssMessage : gnss && !gnss.indexed_records ? Object.keys(gnss.message_types)[0] : undefined;
  const summary = model && gnss ? gnss.message_types[model] : undefined;
  const epochFields = useMemo(() => {
    if (!gnss) return [];
    const selected = win.epochFields;
    const available = summary?.fields ?? gnss.epoch_fields;
    return selected ? available.filter(key => selected.includes(key)) : available;
  }, [gnss, summary, win.epochFields]);

  const selectSource = (fileId: string) => {
    setRunError('');
    const file = files.find(f => f.id === fileId);
    if (gnss || (file && isGnss(file.format))) {
      setMetricView(false);
      onPatch({ fileId, profileId: '', gnssMessage: undefined, epochFields: undefined, gnssRules: undefined,
        someip: undefined, splitSubpackets: undefined, timelineDuration: undefined, view: 'table', chartType: 'line',
        search: '', sortField: '', xField: 'time', yFields: [], statX: 'time', statField: undefined,
        jitterField: 'time', jitterCounter: '', sketchField: undefined });
    } else {
      onPatch({ fileId });
    }
  };

  // Auto-select first ready file if current window has none selected
  useEffect(() => {
    if (!win.fileId && readyFiles.length > 0) {
      onPatch({ fileId: readyFiles[0].id });
    }
  }, [win.fileId, readyFiles.length]);

  const numericFields = useMemo(() => {
    if (!profile) return [];
    return profile.numeric_fields || [];
  }, [profile]);

  const allFields = useMemo(() => {
    if (!profile) return [];
    return Array.from(new Set(['time', 'line', ...profile.fields]));
  }, [profile]);

  const is3D = win.chartType === 'route3d';
  const Route = is3D ? Route3D : GeoMap;
  const seriesChart = is3D ? 'map' : win.chartType;
  const isMap = seriesChart === 'map';
  const timeline = seriesChart === 'timeline';
  const duration = win.timelineDuration && numericFields.includes(win.timelineDuration) ? win.timelineDuration : '';
  const geoFields = useMemo(() => numericFields.filter((f) => f !== 'time' && f !== 'line'), [numericFields]);
  const [lat, lon, alt] = win.yFields;
  const hasCoordinates = geoFields.includes(lat) && geoFields.includes(lon) && lat !== lon;
  const geoReady = hasCoordinates && (!is3D || (geoFields.includes(alt) && alt !== lat && alt !== lon));
  const yOptions = win.chartType === 'pie' ? allFields : numericFields;
  const repeated = Boolean(profile?.config.subpackets);
  const canSplit = repeated && win.chartType === 'line';
  const split = canSplit && win.splitSubpackets !== false;
  const packetAxis = split && !numericFields.includes('time');
  const xAxis = packetAxis && win.xField === 'line' ? 'packet' : win.xField || 'time';
  const signal = useMemo(() => {
    if (repeated) {
      const preferred = ['cno_dbhz', 'snr_dbhz', 'cno', 'data_value', 'frequency_hz', 'value', 'usage',
        'rx_bytes', 'noise_per_ms', 'elev_deg', 'elevation_deg', 'health', 'state', 'sv_health'];
      const field = preferred.find(key => geoFields.includes(key));
      if (field) return field;
      const block = geoFields.indexOf('block');
      if (block >= 0 && geoFields[block + 1]) return geoFields[block + 1];
    }
    return geoFields.includes('speed_mps') ? 'speed_mps' : geoFields[0] || 'time';
  }, [repeated, geoFields]);

  // Ensure sensible default Y fields whenever a profile finishes
  useEffect(() => {
    if (!profile || profile.status !== 'ready') return;
    if (gnss) {
      const valid = win.yFields.filter(key => yOptions.includes(key));
      const patch: Partial<WindowState> = {};
      if (!profile.match_count) return;
      if (summary && !numericFields.includes('time')) patch.xField = 'line';
      else if (!allFields.includes(win.xField) || (summary && !summary.timed && win.xField === 'line')) patch.xField = 'time';
      if (model && !geoFields.length && !numericFields.includes('time')) {
        patch.chartType = 'pie';
        patch.yFields = [profile.fields.find(key => key !== 'time') || 'line'];
        onPatch(patch);
        return;
      }
      if (isMap && ((geoFields.includes('lat') && geoFields.includes('lon')) || (is3D && geoFields.length >= 3))) {
        if (!hasCoordinates || valid.length !== win.yFields.length) patch.yFields = guessGeoFields(geoFields);
      } else {
        if (isMap) patch.chartType = 'line';
        if (isMap || !valid.length) patch.yFields = [signal];
        else if (valid.length !== win.yFields.length) patch.yFields = valid;
      }
      if (Object.keys(patch).length) onPatch(patch);
      return;
    }
    if (isMap) {
      if (!hasCoordinates || win.yFields.some((f) => !geoFields.includes(f))) {
        onPatch({ yFields: guessGeoFields(geoFields) });
      }
      return;
    }
    const valid = win.yFields.filter((f) => profile.fields.includes(f) || f === 'time' || f === 'line');
    if (valid.length === 0) {
      if (geoFields.length > 0) {
        onPatch({ yFields: geoFields.slice(0, 3) });
      } else if (profile.fields.length > 0) {
        onPatch({ yFields: [profile.fields[0]] });
      }
    }
  }, [profile?.id, profile?.status, profile?.fields.join(',')]);

  const handleRun = async () => {
    if (!win.fileId) {
      setRunError('Select a log file first.');
      return;
    }
    setRunning(true);
    setRunError('');
    try {
      const cfg = gnss ? { epoch_fields: epochFields, gnss_message: model, field_rules: win.gnssRules } : buildMatcherConfig(win);
      const name = model ? `${win.title} · ${model}` : win.title || 'Analysis Window';
      const res = await api.createProfile(sessionId, name, win.fileId, cfg, false);
      const patch: Partial<WindowState> = { profileId: res.id };
      if (gnss) {
        const retained = ['time', 'line', ...epochFields];
        if (!retained.includes(win.sortField)) patch.sortField = '';
        if (!retained.includes(win.statX || 'time')) patch.statX = 'time';
        if (!retained.includes(win.jitterField || 'time')) patch.jitterField = 'time';
        if (!retained.includes(win.jitterCounter || '')) patch.jitterCounter = '';
      }
      onPatch(patch);
      onProfileCreated(res.profile, res.reused);
    } catch (err: unknown) {
      setRunError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunning(false);
    }
  };

  // Load bounded series whenever Chart view is active
  const ySig = timeline ? duration : win.yFields.join(',');
  useEffect(() => {
    if (win.view !== 'chart' || !profile || profile.status !== 'ready') return;
    if (isMap && !geoReady) return;
    if (gnss && (!profile.match_count || (!win.yFields.length && !timeline))) return;
    let active = true;
    const cancel = () => { active = false; };

    const effectiveYs = timeline ? (duration ? [duration] : []) : win.yFields;

    setSeriesLoading(true);
    setSeriesError('');
    api
      .getProfileSeries(profile.id, {
        chart: seriesChart,
        x: isMap ? 'time' : xAxis,
        ys: effectiveYs,
        split: canSplit ? split : undefined,
        contains: gnss ? '' : win.search,
        bins: win.statBins ?? 25,
      })
      .then((res) => {
        if (!active) return;
        setSeriesRows(res.rows || []);
        setSeriesMeta({
          x: res.x,
          ys: res.ys,
          total: res.total,
          sampled: res.sampled,
        });
      })
      .catch((err: unknown) => {
        if (!active) return;
        setSeriesRows([]);
        setSeriesError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => { if (active) setSeriesLoading(false); });
    return cancel;
  }, [
    win.view,
    geoReady,
    seriesChart,
    xAxis,
    split,
    ySig,
    win.search,
    win.statBins,
    profile?.id,
    profile?.status,
  ]);

  // Floating window move / resize pointer handlers
  const startPointerOp = (kind: 'move' | 'resize', e: React.MouseEvent) => {
    if (!freeMode) return;
    e.preventDefault();
    onBringFront?.();
    const rect = win.rect || { x: 24, y: 24, w: 620, h: 460, z: 1 };
    dragStateRef.current = {
      kind,
      startX: e.clientX,
      startY: e.clientY,
      origX: rect.x,
      origY: rect.y,
      origW: rect.w,
      origH: rect.h,
    };
    const onMove = (ev: MouseEvent) => {
      const st = dragStateRef.current;
      if (!st) return;
      const dx = ev.clientX - st.startX;
      const dy = ev.clientY - st.startY;
      if (st.kind === 'move') {
        onPatch({
          rect: { ...rect, x: Math.max(0, st.origX + dx), y: Math.max(0, st.origY + dy) },
        });
      } else {
        onPatch({
          rect: { ...rect, w: Math.max(360, st.origW + dx), h: Math.max(260, st.origH + dy) },
        });
      }
    };
    const onUp = () => {
      dragStateRef.current = null;
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const setGeoField = (index: number, field: string) => {
    const fields = win.yFields.slice(0, 3);
    const previous = fields.indexOf(field);
    if (field && previous >= 0) fields[previous] = fields[index] || '';
    fields[index] = field;
    if (!fields[2]) fields.length = 2;
    onPatch({ yFields: fields });
  };

  const toggleYField = (field: string) => {
    if (win.yFields.includes(field)) {
      onPatch({ yFields: win.yFields.filter((f) => f !== field) });
    } else {
      onPatch({ yFields: [...win.yFields, field] });
    }
  };

  const floatingStyle: React.CSSProperties | undefined =
    freeMode && win.rect
      ? {
          left: win.rect.x,
          top: win.rect.y,
          width: win.rect.w,
          height: win.rect.h,
          zIndex: win.rect.z,
        }
      : undefined;

  const profileBusy = profile && (profile.status === 'pending' || profile.status === 'running');

  return (
    <div
      className={`win ${win.span === 2 ? 'span-2' : ''} ${win.rowSpan === 2 ? 'row-span-2' : ''} ${freeMode ? 'floating' : ''} ${dragOver ? 'drag-over' : ''}`}
      style={floatingStyle}
      onMouseDown={() => onBringFront?.()}
      onDragOver={(e) => {
        if (!freeMode) {
          e.preventDefault();
          setDragOver(true);
        }
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={() => {
        setDragOver(false);
        if (!freeMode) onDropWindow?.(win.id);
      }}
    >
      {/* Window header bar */}
      <div
        className="win-head"
        draggable={!freeMode}
        onDragStart={() => onDragStartWindow?.(win.id)}
        onMouseDown={(e) => {
          if (freeMode && (e.target as HTMLElement).tagName !== 'INPUT' && (e.target as HTMLElement).tagName !== 'SELECT' && (e.target as HTMLElement).tagName !== 'BUTTON') {
            startPointerOp('move', e);
          }
        }}
      >
        <span className="win-drag" title={freeMode ? 'Drag window' : 'Drag to reorder window'}>
          {freeMode ? <Move size={12} /> : <GripVertical size={13} />}
        </span>
        <input
          className="win-title-input"
          value={win.title}
          onChange={(e) => onPatch({ title: e.target.value })}
          aria-label="Window title"
        />

        {/* Per-window log file selector */}
        <select
          className="select win-file"
          value={win.fileId}
          disabled={running}
          onChange={(e) => selectSource(e.target.value)}
          title="Select source log file for this window"
        >
          <option value="">Select log file…</option>
          {files.map((f) => (
            <option key={f.id} value={f.id} disabled={f.status !== 'ready'}>
              [{f.format}] {f.name} ({f.indexed_records.toLocaleString()})
            </option>
          ))}
        </select>

        {/* View switcher */}
        <div className="seg win-views" role="group" aria-label="Window view">
          {(
            [
              { id: 'table', label: 'Table', icon: <Table2 size={11} /> },
              { id: 'chart', label: 'Chart', icon: <LineChart size={11} /> },
              { id: 'statistics', label: 'Stats', icon: <BarChart3 size={11} /> },
              { id: 'jitter', label: 'Jitter', icon: <Timer size={11} /> },
              { id: 'sketch', label: 'Sketch', icon: <Hash size={11} /> },
            ] as Array<{ id: WindowView; label: string; icon: React.ReactNode }>
          ).map((tab) => (
            <button
              key={tab.id}
              type="button"
              className={win.view === tab.id ? 'active' : ''}
              aria-pressed={win.view === tab.id}
              onClick={() => onPatch({ view: tab.id })}
            >
              {tab.icon}
              <span>{tab.label}</span>
            </button>
          ))}
        </div>

        <button
          type="button"
          className="btn btn-xs win-size"
          title="Toggle window width between one and two columns"
          aria-label={win.span === 2 ? 'Set window width to 1x' : 'Set window width to 2x'}
          onClick={() => onPatch({ span: win.span === 2 ? 1 : 2 })}
        >
          <MoveHorizontal size={13} /> {win.span === 2 ? '1x' : '2x'}
        </button>
        <button
          type="button"
          className="btn btn-xs win-size"
          title="Toggle window height between one and two rows"
          aria-label={win.rowSpan === 2 ? 'Set window height to 1x' : 'Set window height to 2x'}
          onClick={() => onPatch({ rowSpan: win.rowSpan === 2 ? 1 : 2 })}
        >
          <MoveVertical size={13} /> {win.rowSpan === 2 ? '1x' : '2x'}
        </button>
        <button type="button" className="btn btn-xs btn-icon" title="Duplicate window" onClick={onDuplicate}>
          <Copy size={11} />
        </button>
        <button type="button" className="btn btn-xs btn-icon" title={maximized ? 'Restore' : 'Maximize'} onClick={onMaximize}>
          {maximized ? <Minimize2 size={11} /> : <Maximize2 size={11} />}
        </button>
        <button type="button" className="btn btn-xs btn-icon btn-danger" title="Close window" onClick={onClose}>
          <X size={12} />
        </button>
      </div>

      {/* Compact Guided / Regex / Binary Matcher Bar */}
      {!reportOnly && gnss && <GnssBar
        key={gnss.id}
        file={gnss}
        model={model}
        onModel={name => {
          setRunError('');
          const xField = name && !gnss.message_types[name].timed ? 'line' : 'time';
          onPatch({ gnssMessage: name || undefined, epochFields: undefined, gnssRules: undefined, splitSubpackets: undefined, timelineDuration: undefined, profileId: '',
            view: 'table', sortField: '', chartType: 'line', xField, yFields: [], statX: xField,
            statField: undefined, jitterField: 'time', jitterCounter: '', sketchField: undefined });
        }}
        fields={epochFields}
        profile={profile}
        running={running || Boolean(profileBusy)}
        rules={win.gnssRules ?? []}
        onRules={gnssRules => onPatch({ gnssRules })}
        onFields={fields => onPatch({ epochFields: fields,
          gnssRules: win.gnssRules?.filter(rule => rule.field_name === 'time' || fields.includes(rule.field_name)) })}
        onRun={handleRun}
        onRoute={() => onPatch({ view: 'chart', chartType: 'map', yFields: guessGeoFields(geoFields) })}
      />}
      {!reportOnly && !gnss && <MatcherBar
        sessionId={sessionId}
        win={win}
        fileFormat={source?.format}
        readOnly={readOnly}
        templates={templates}
        patterns={patterns}
        running={running || Boolean(profileBusy)}
        onPatch={onPatch}
        onRun={handleRun}
        onSavePattern={onSavePattern}
      />}

      {/* Status / Error banner */}
      {(runError || (profile && profile.status === 'error')) && (
        <div className="pill pill-danger" style={{ margin: '6px 8px 0', whiteSpace: 'normal' }}>
          {runError || profile?.error}
        </div>
      )}

      {profileBusy && profile && (
        <div style={{ padding: '6px 10px', borderBottom: '1px solid var(--border)', display: 'flex', alignItems: 'center', gap: 8 }}>
          <Activity size={13} style={{ color: 'var(--accent)' }} />
          <span style={{ fontSize: 11.5 }}>
            Extracting… {Math.round((profile.progress || 0) * 100)}% ({profile.match_count.toLocaleString()} {model ? 'samples' : gnss ? 'epochs' : 'matches'})
          </span>
          <div className="progress-bar" style={{ flex: 1 }}>
            <div className="progress-fill" style={{ width: `${Math.round((profile.progress || 0) * 100)}%` }} />
          </div>
        </div>
      )}

      {/* Main Window Body */}
      <div className="win-body" data-report-window={win.id} aria-busy={win.view === 'chart' && seriesLoading}>
        {gnss && (!profile || profile.status !== 'ready') ? (
          <div className="empty-state">
            <strong>{gnss.status !== 'ready' ? 'Waiting for indexing…' : !gnss.indexed_records && !model
              ? `No supported messages found in ${gnss.name}.`
              : profileBusy ? 'Extracting receiver data…' : 'Choose columns and click Extract.'}</strong>
            <span>{model ? `${model}: repeated observations are separate samples. Positioning epoch counts do not change.`
              : gnss.format === 'UBX'
              ? 'Messages align by GPS iTOW (with week rollover). NAV-PVT is optional; gps_time_ms sorts across weeks.'
              : 'Sentences with the same UTC time share one row. Nearby GSA, GSV and VTG sentences add untimed measurements.'}</span>
          </div>
        ) : !profile || profile.status !== 'ready' ? (
          <div className="empty-state">
            <div style={{ fontWeight: 600, color: 'var(--text)' }}>
              {readyFiles.length === 0
                ? 'Upload a DLT, PCAP, UBX, NMEA, CSV, or text log from the Files drawer on the left.'
                : 'Click Extract to filter and inspect this log file.'}
            </div>
            <div style={{ fontSize: 11.5, maxWidth: 420 }}>
              Use Guided criteria chips, pick auto-detected candidate fields or a built-in template, or switch to
              Advanced Regex &amp; Binary Payload decoding.
            </div>
          </div>
        ) : gnss && !profile.match_count ? (
          <div className="empty-state">No rows match. Adjust Conditions and click Extract.</div>
        ) : win.view === 'table' ? (
          <VirtualTable
            profileId={profile.id}
            unit={model ? 'sample' : gnss ? 'epoch' : 'log'}
            fields={profile.fields}
            sortField={win.sortField}
            sortDir={win.sortDir}
            search={gnss ? '' : win.search}
            cursor={cursor}
            onSort={(field, dir) => onPatch({ sortField: field, sortDir: dir })}
            onSearch={(q) => onPatch({ search: q })}
            onCursor={onCursor}
            onBookmark={(t, line) => onBookmark(profile.id, t, line)}
          />
        ) : win.view === 'chart' ? (
          <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
            <div className="chart-toolbar">
              <select
                className="select"
                value={win.chartType}
                onChange={(e) => {
                  const next = e.target.value as ChartKind;
                  const patch: Partial<WindowState> = { chartType: next };
                  if (next === 'map' || next === 'route3d') {
                    if (!isMap) {
                      setMetricView(false);
                      patch.yFields = guessGeoFields(geoFields);
                    } else if (next === 'route3d' && !alt) {
                      const height = guessGeoFields(geoFields)[2];
                      if (height && height !== lat && height !== lon) patch.yFields = [lat, lon, height];
                    }
                  } else if (gnss && (isMap || win.chartType === 'pie' || !win.yFields.length)) {
                    patch.yFields = [signal];
                  } else if (isMap && !geoReady) {
                    patch.yFields = geoFields.slice(0, 3);
                  }
                  onPatch(patch);
                }}
              >
                {CHART_TYPES.map((ct) => (
                  <option key={ct.id} value={ct.id}>
                    {ct.label}
                  </option>
                ))}
              </select>

              {isMap ? (
                <>
                  {['Latitude', 'Longitude', 'Altitude'].map((label, index) => (
                    <label key={label} className="geo-field">
                      {label}{is3D && index === 2 && ' (m)'}
                      <select className="select" value={win.yFields[index] || ''} onChange={(e) => setGeoField(index, e.target.value)}>
                        <option value="">{index === 2 && !is3D ? 'None' : 'Select…'}</option>
                        {geoFields.map((f) => <option key={f} value={f}>{f}</option>)}
                      </select>
                    </label>
                  ))}
                  {!is3D && <div className="seg" role="group" aria-label="Geo view">
                    <button type="button" className={!metricView ? 'active' : ''} aria-pressed={!metricView} onClick={() => setMetricView(false)}>Street map</button>
                    <button type="button" className={metricView ? 'active' : ''} aria-pressed={metricView} onClick={() => setMetricView(true)}>Meters</button>
                  </div>}
                </>
              ) : (
                <>
                  {canSplit && <label className="geo-field">
                    <input type="checkbox" checked={split} onChange={event => onPatch({ splitSubpackets: event.target.checked })} />
                    {model === 'NAV-SIG' || model === 'RXM-RAWX' ? 'By satellite & signal'
                      : summary?.fields.includes('sv_id') || summary?.fields.includes('svid') ? 'By satellite' : 'By subpacket'}
                  </label>}
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                    <span style={{ color: 'var(--muted)' }}>X</span>
                    <select
                      className="select"
                      value={win.xField || 'time'}
                      onChange={(e) => onPatch({ xField: e.target.value })}
                    >
                      {allFields.map((f) => (
                        <option key={f} value={f} disabled={packetAxis && f === 'time'}>
                          {packetAxis && f === 'line' ? 'packet' : f}
                        </option>
                      ))}
                    </select>
                  </label>

                  {timeline ? <>
                    <span className="geo-field">Y: matched filter</span>
                    <label className="geo-field" title="Optional nonnegative duration in X-axis units">
                      Duration
                      <select className="select" value={duration} onChange={e => onPatch({ timelineDuration: e.target.value })}>
                        <option value="">Instant</option>
                        {numericFields.filter(f => f !== xAxis).map(f => <option key={f} value={f}>{f}</option>)}
                      </select>
                    </label>
                  </> : <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center', maxHeight: 96, overflowY: 'auto' }}>
                    <span style={{ color: 'var(--muted)', fontSize: 11 }}>Y:</span>
                    {gnss && <select className="select" aria-label="Add Y field" value=""
                      onChange={e => onPatch({ yFields: ['pie', 'histogram'].includes(win.chartType)
                        ? [e.target.value] : [...win.yFields, e.target.value] })}>
                      <option value="" disabled>Choose field…</option>
                      {yOptions.map(f => <option key={f} value={f} disabled={win.yFields.includes(f)}>{f}</option>)}
                    </select>}
                    {(gnss ? win.yFields : yOptions).map((f) => {
                      const active = win.yFields.includes(f);
                      return (
                        <button
                          key={f}
                          type="button"
                          className={`chip ${active ? 'selected' : ''}`}
                          onClick={() => toggleYField(f)}
                        >
                          {f}
                        </button>
                      );
                    })}
                  </div>}
                </>
              )}

              {(!isMap || geoReady) && <span className="pill" style={{ marginLeft: 'auto' }}>
                {seriesMeta.total.toLocaleString()} {isMap ? 'rows' : 'pts'}{seriesMeta.sampled ? ' (sampled)' : ''}
              </span>}
            </div>

            {gnss && !isMap && !timeline && !win.yFields.length ? (
              <div className="empty-state" role="alert">Choose a Y field to plot.</div>
            ) : isMap && !geoReady ? (
              <div className="empty-state" role="alert">{is3D
                ? 'Select three distinct numeric fields: latitude and longitude in degrees, altitude in meters.'
                : 'Select separate numeric latitude and longitude fields in degrees.'}</div>
            ) : seriesError ? (
              <div className="empty-state">
                <span className="pill pill-danger" role="alert" style={{ whiteSpace: 'normal' }}>
                  {seriesError}
                </span>
              </div>
            ) : seriesLoading || (isMap && seriesMeta.ys.join(',') !== ySig) ? (
              <div className="empty-state">Rendering visualization…</div>
            ) : isMap && (is3D || !metricView) ? (
              <React.Suspense fallback={<div className="empty-state">Loading route…</div>}>
                <Route
                  profileId={profile.id}
                  unit={model ? 'sample' : gnss ? 'epoch' : 'log'}
                  rows={seriesRows}
                  fields={seriesMeta.ys}
                  cursor={cursor}
                  onCursor={onCursor}
                  onBookmark={(t, line) => onBookmark(profile.id, t, line)}
                  pinController={pinController}
                />
              </React.Suspense>
            ) : (
              <div className="chart-stage">
                <Plot
                  type={win.chartType === 'histogram' ? 'histogram' : win.chartType}
                  sets={[
                    {
                      name: win.title || profile.name,
                      profileId: profile.id,
                      x: seriesMeta.x || win.xField || 'time',
                      ys: seriesMeta.ys,
                      rows: seriesRows,
                    },
                  ]}
                  dark={dark}
                  cursor={cursor}
                  onCursor={onCursor}
                  onBookmark={(t, line) => onBookmark(profile.id, t, line)}
                  plotKey={activePlotKey}
                  pinController={pinController}
                />
              </div>
            )}
          </div>
        ) : (
          <AnalyticsView
            kind={win.view}
            profile={profile}
            win={win}
            dark={dark}
            cursor={cursor}
            onCursor={onCursor}
            onBookmark={(t, line) => onBookmark(profile.id, t, line)}
            onPatch={onPatch}
            pinController={pinController}
          />
        )}
      </div>

      {/* Bottom-right 2D resize handle in freeform floating mode */}
      {freeMode && (
        <div
          className="resize-se"
          title="Drag to resize window"
          onMouseDown={(e) => startPointerOp('resize', e)}
        />
      )}
    </div>
  );
};
