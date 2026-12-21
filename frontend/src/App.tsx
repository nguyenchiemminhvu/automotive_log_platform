import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Bookmark,
  Columns2,
  Download,
  FileText,
  FolderOpen,
  GitCompare,
  HelpCircle,
  History,
  Keyboard,
  LayoutGrid,
  Link2,
  Moon,
  Pencil,
  Pin,
  Plus,
  Rows2,
  ScanLine,
  Settings,
  Sparkles,
  Square,
  Sun,
  Trash2,
  Upload,
  Wand2,
  X,
} from 'lucide-react';
import { api, setShareToken } from './api';
import { AnalysisWindow } from './components/AnalysisWindow';
import { CompareModal } from './components/CompareModal';
import { DeleteSessionDialog } from './components/DeleteSessionDialog';
import { buildReport, captureWindows } from './report';
import { ReportShare } from './share/ReportShare';
import { useOnlineCount } from './presence';
import { PlaybackContext, type PlaybackContextValue } from './playback';
import { TimeRangeContext, type TimeRange } from './timeRange';
import type { PinTarget } from './chartPins';
import { readWorkspaceConfig, validateWorkspaceConfig } from './workspaceConfig';
import { describeConditions, isGnss } from './types';
import type {
  AuditRecord,
  ConfigSnapshotSummary,
  FileRecord,
  MatcherConfig,
  PatternRecord,
  ProfileRecord,
  SessionDetail,
  SessionSummary,
  TemplateItem,
  WindowState,
  WorkspaceLayout,
  WorkspaceMode,
} from './types';

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

function makeWindow(idx = 1, fileId = ''): WindowState {
  return {
    id: crypto.randomUUID(),
    title: `Window ${idx}`,
    fileId,
    profileId: '',
    mode: 'guided',
    criteriaMode: 'all',
    caseSensitive: false,
    leftToRight: false,
    criteria: [],
    fieldRules: [],
    binaryRules: [],
    regex: '',
    flags: 'i',
    timestampField: '',
    unit: 'auto',
    view: 'table',
    chartType: 'line',
    xField: 'time',
    yFields: [],
    sortField: '',
    sortDir: 'asc',
    search: '',
    span: 1,
    rowSpan: 1,
    rect: { x: 18 + (idx - 1) * 32, y: 18 + (idx - 1) * 28, w: 660, h: 480, z: idx },
    builderOpen: false,
  };
}

type DrawerTab = 'files' | 'templates' | 'bookmarks' | 'audit' | 'session' | null;

const AiInsightPanel = React.lazy(() => import('./ai/AiInsightPanel').then((m) => ({ default: m.AiInsightPanel })));

function WindowTimeRangeProvider({
  enabled,
  range,
  setRange,
  origin,
  children,
}: {
  enabled: boolean;
  range: TimeRange | null;
  setRange: React.Dispatch<React.SetStateAction<TimeRange | null>>;
  origin?: number | null;
  children: React.ReactNode;
}) {
  const value = useMemo(() => ({ enabled, range, setRange, origin }), [enabled, range, setRange, origin]);
  return <TimeRangeContext.Provider value={value}>{children}</TimeRangeContext.Provider>;
}

export default function App() {
  const [dark, setDark] = useState(true);
  const online = useOnlineCount();
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [openingSession, setOpeningSession] = useState(true);
  const [templates, setTemplates] = useState<TemplateItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditRecord[]>([]);
  const [windows, setWindows] = useState<WindowState[]>([]);
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>('split-h');
  const [splitRatio, setSplitRatio] = useState(0.5);
  const [rowRatio, setRowRatio] = useState(0.5);
  const [maximizedId, setMaximizedId] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<DrawerTab>('files');
  const [drawerPinned, setDrawerPinned] = useState(false);
  const [cursor, setCursor] = useState<{ time: number; utc: number | null } | null>(null);
  const [playhead, setPlayhead] = useState<{ time: number; utc: number | null } | null>(null);
  const [playing, setPlaying] = useState(false);
  const [playbackRate, setPlaybackRate] = useState(5);
  const [playbackOwner, setPlaybackOwner] = useState<string | null>(null);
  const [timeRange, setTimeRange] = useState<TimeRange | null>(null);
  const [tool, setTool] = useState<'pin' | 'range' | null>(null);
  const [compareOpen, setCompareOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [deletion, setDeletion] = useState<{ deleting: boolean; error: string } | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [renameText, setRenameText] = useState('');
  const [notesText, setNotesText] = useState('');
  const [shareLink, setShareLink] = useState('');
  const [toast, setToast] = useState('');
  const [reporting, setReporting] = useState('');
  const [aiPanel, setAiPanel] = useState<{ sessionId: string; open: boolean }>();
  const [uploadState, setUploadState] = useState<{ name: string; pct: number } | null>(null);
  const [formatHint, setFormatHint] = useState('');
  const activeJobs = useMemo(() => (session?.jobs ?? []).filter((j) => j.status === 'queued' || j.status === 'running'), [session?.jobs]);
  const [healthMemMb, setHealthMemMb] = useState<number>(0);
  const [dragWinId, setDragWinId] = useState<string | null>(null);
  const [dropActive, setDropActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const configInputRef = useRef<HTMLInputElement | null>(null);
  const [importing, setImporting] = useState(false);
  const [snapshots, setSnapshots] = useState<ConfigSnapshotSummary[]>([]);
  const [snapshotName, setSnapshotName] = useState('');
  const [savingSnapshot, setSavingSnapshot] = useState(false);
  const layoutSave = useRef<Promise<unknown>>();
  const activeSessionId = useRef<string>();
  const splitRef = useRef<HTMLDivElement | null>(null);
  const zCounterRef = useRef(10);

  const notify = useCallback((msg: string) => {
    setToast(msg);
  }, []);

  const startPlayback = useCallback((owner: string) => {
    setPlaybackOwner(owner);
    setPlaying(true);
  }, []);

  const stopPlayback = useCallback(() => {
    setPlaying(false);
    setPlaybackOwner(null);
  }, []);

  const playbackValue = useMemo<PlaybackContextValue>(
    () => ({
      playing,
      rate: playbackRate,
      owner: playbackOwner,
      start: startPlayback,
      stop: stopPlayback,
      setRate: setPlaybackRate,
    }),
    [playing, playbackRate, playbackOwner, startPlayback, stopPlayback],
  );

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(''), 4000);
    return () => window.clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
  }, [dark]);

  const restoreLayout = useCallback((detail: SessionDetail) => {
    const layout = detail.layout || {};
    const restored = Array.isArray(layout.windows) && layout.windows.length
      ? layout.windows : [makeWindow(1, detail.files[0]?.id || '')];
    setWindows(restored.map((win): WindowState => {
      // Older layouts offered Jitter as a chart as well as a dedicated tab.
      const chartType: string = win.chartType;
      if (chartType !== 'jitter') return win;
      return { ...win, chartType: 'line', view: win.view === 'chart' ? 'jitter' : win.view };
    }));
    setWorkspaceMode(layout.mode ?? 'split-h');
    setSplitRatio(layout.splitRatio ?? 0.5);
    setRowRatio(layout.rowRatio ?? 0.5);
    setMaximizedId(null);
    setCursor(null);
    setPlayhead(null);
    setPlaying(false);
    setPlaybackOwner(null);
    setPlaybackRate(5);
    setTimeRange(null);
    setTool(null);
    zCounterRef.current = restored.reduce((z, win) => Math.max(z, win.rect?.z ?? 0), 10);
  }, []);

  const openSession = useCallback((detail: SessionDetail) => {
    setSession(detail);
    setNotesText(detail.description);
    setShareLink('');
    setAuditLogs([]);
    setRenaming(false);
    setDrawer('files');
    restoreLayout(detail);
  }, [restoreLayout]);

  const refreshSnapshots = useCallback(async () => {
    try {
      setSnapshots(await api.listConfigSnapshots());
    } catch {
      setSnapshots([]);
    }
  }, []);

  useEffect(() => {
    if (session) refreshSnapshots();
    else setSnapshots([]);
  }, [session?.id, refreshSnapshots]);

  // A late response from a previous workspace must not reopen it or change share permissions.
  const updateSession = useCallback((detail: SessionDetail) => {
    setSession((current) => current?.id === detail.id
      ? { ...detail, share_permission: current.share_permission, share_token: current.share_token }
      : current);
  }, []);

  const refreshSessions = async () => setSessions(await api.listSessions());

  // Boot: only an explicit share link opens a session. Otherwise show the session picker.
  useEffect(() => {
    api.templates().then(setTemplates).catch(() => {});
    api
      .health()
      .then((h) => setHealthMemMb(Math.round(h.memory_kb / 1024)))
      .catch(() => {});

    let active = true;
    const start = async () => {
      const shareToken = new URLSearchParams(window.location.search).get('share');
      if (shareToken) {
        try {
          const shared = await api.resolveShare(shareToken);
          if (!active) return;
          setShareToken(shared.share_token);
          setSessions([{ id: shared.id, name: shared.name }]);
          openSession(shared);
          notify(`Opened shared session (${shared.share_permission || 'view'})`);
          return;
        } catch (err) {
          if (!active) return;
          notify(`Share link error: ${err instanceof Error ? err.message : String(err)}`);
        }
      }
      const list = await api.listSessions();
      if (active) setSessions(list);
    };
    start()
      .catch((err: unknown) => { if (active) notify(err instanceof Error ? err.message : String(err)); })
      .finally(() => { if (active) setOpeningSession(false); });
    return () => { active = false; };
  }, [notify, openSession]);

  // Poll active jobs & indexing/running files/profiles until settled
  useEffect(() => {
    if (!session) return;
    const hasPendingFile = session.files.some((f) => f.status === 'queued' || f.status === 'indexing' || f.status === 'uploading');
    const hasPendingProfile = session.profiles.some((p) => p.status === 'pending' || p.status === 'running');
    if (!hasPendingFile && !hasPendingProfile && activeJobs.length === 0) return;

    const timer = window.setInterval(() => {
      api
        .getSession(session.id)
        .then(updateSession)
        .catch(() => {});
      api
        .health()
        .then((h) => setHealthMemMb(Math.round(h.memory_kb / 1024)))
        .catch(() => {});
    }, 650);
    return () => window.clearInterval(timer);
  }, [session?.id, session?.files, session?.profiles, activeJobs.length, updateSession]);

  // View-only viewers never edit, so they can safely follow the session live:
  // poll the session and re-apply the layout whenever a collaborator changes
  // it. Local users keep their own unsaved window state, so this only runs
  // for share viewers. The layout is only re-applied when its serialized
  // form actually changed, so an idle poll never resets local view state.
  const lastSyncedLayout = useRef<string>('');
  useEffect(() => {
    if (!session || session.share_permission !== 'view') return;
    lastSyncedLayout.current = JSON.stringify(session.layout ?? {});
    const timer = window.setInterval(() => {
      api
        .getSession(session.id)
        .then((detail) => {
          if (activeSessionId.current !== session.id) return;
          updateSession(detail);
          const serialized = JSON.stringify(detail.layout ?? {});
          // Do not yank the layout out from under a viewer mid-drag.
          if (serialized !== lastSyncedLayout.current && !dragWinId && !dropActive) {
            lastSyncedLayout.current = serialized;
            restoreLayout(detail);
          }
        })
        .catch(() => {});
    }, 3000);
    return () => window.clearInterval(timer);
  }, [session?.id, session?.share_permission, updateSession, restoreLayout, dragWinId, dropActive]);

  // Persist workspace layout (windows, mode, split ratios) debounced
  const layout = useMemo<WorkspaceLayout>(
    () => ({ mode: workspaceMode, splitRatio, rowRatio, windows }),
    [workspaceMode, splitRatio, rowRatio, windows],
  );
  useEffect(() => {
    if (activeSessionId.current !== session?.id) {
      activeSessionId.current = session?.id;
      return; // Restoring a session is not a layout edit.
    }
    if (!session || session.share_permission === 'view' || importing) return;
    const t = window.setTimeout(() => {
      layoutSave.current = api.patchSession(session.id, { layout }).catch(() => {});
    }, 900);
    return () => window.clearTimeout(t);
  }, [session?.id, session?.share_permission, layout, importing]);

  const applyConfig = async (config: { layout?: WorkspaceLayout; patterns?: unknown[] }, label: string) => {
    if (!session || session.share_permission === 'view' || importing) return;
    const message = `Replace the window layout in "${session.name}" with "${label}"?\n`
      + `Log files and notes stay unchanged. New global patterns: ${config.patterns?.length ?? 0}.`;
    if (!window.confirm(message)) return;
    setImporting(true);
    try {
      // Finish any in-flight autosave before the server replaces the layout.
      await layoutSave.current;
      if (activeSessionId.current !== session.id) return;
      const updated = await api.importSessionConfig(session.id, config);
      if (activeSessionId.current !== session.id) return;
      setSession({ ...updated, share_permission: session.share_permission });
      restoreLayout(updated);
      notify(`Workspace configuration loaded from ${label}`);
    } catch (err: unknown) {
      notify(`Load failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setImporting(false);
    }
  };

  const importConfig = async (file: File) => {
    if (!session || session.share_permission === 'view' || importing) return;
    try {
      const config = readWorkspaceConfig(await file.text(), session);
      if (activeSessionId.current !== session.id) return;
      await applyConfig(config, file.name);
    } catch (err: unknown) {
      const reason = err instanceof SyntaxError ? 'Invalid JSON file.' : err instanceof Error ? err.message : String(err);
      notify(`Import failed: ${reason}`);
    }
  };

  const saveSnapshot = async () => {
    if (!session || session.share_permission === 'view' || savingSnapshot) return;
    setSavingSnapshot(true);
    try {
      // Finish any in-flight autosave so the snapshot matches what is on screen.
      await layoutSave.current;
      const cfg = await api.exportSessionConfig(session.id);
      const saved = await api.createConfigSnapshot({
        name: snapshotName.trim() || undefined,
        source_session_id: session.id,
        layout,
        patterns: cfg.patterns,
      });
      setSnapshotName('');
      await refreshSnapshots();
      notify(`Saved configuration "${saved.name}"`);
    } catch (err: unknown) {
      notify(`Save failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSavingSnapshot(false);
    }
  };

  const loadSnapshot = async (snapshot: ConfigSnapshotSummary) => {
    if (!session || session.share_permission === 'view' || importing) return;
    try {
      const detail = await api.getConfigSnapshot(snapshot.id);
      if (activeSessionId.current !== session.id) return;
      const config = validateWorkspaceConfig(detail.config, session);
      if (activeSessionId.current !== session.id) return;
      await applyConfig(config, `"${snapshot.name}"`);
    } catch (err: unknown) {
      notify(`Load failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const deleteSnapshot = async (snapshot: ConfigSnapshotSummary) => {
    if (!session || session.share_permission === 'view') return;
    if (!window.confirm(`Delete saved configuration "${snapshot.name}"?`)) return;
    try {
      await api.deleteConfigSnapshot(snapshot.id);
      await refreshSnapshots();
      notify(`Deleted configuration "${snapshot.name}"`);
    } catch (err: unknown) {
      notify(`Delete failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  // Keyboard shortcuts
  useEffect(() => {
    if (!session) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof Element && e.target.closest('dialog')) return;
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === 'n' || e.key === 'N') {
        e.preventDefault();
        if (session.share_permission !== 'view') addWindow();
      } else if (e.key === 'o' || e.key === 'O') {
        e.preventDefault();
        setCompareOpen((v) => !v);
      } else if (e.key === 't' || e.key === 'T') {
        e.preventDefault();
        setDark((v) => !v);
      } else if (e.key === 'b' || e.key === 'B') {
        e.preventDefault();
        setDrawer((d) => (d ? null : 'files'));
      } else if (e.key === '?') {
        e.preventDefault();
        setShortcutsOpen((v) => !v);
      } else if (e.key === 'Escape') {
        setCompareOpen(false);
        setShortcutsOpen(false);
        setAiPanel((panel) => panel && { ...panel, open: false });
        if (!drawerPinned) setDrawer(null);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [drawerPinned, windows.length, session?.files]);

  const addWindow = () => {
    const defaultFile = session?.files.find((f) => f.status === 'ready')?.id || '';
    const next = makeWindow(windows.length + 1, defaultFile);
    setWindows((prev) => [...prev, next]);
    if (workspaceMode === 'single') setWorkspaceMode('split-h');
  };

  const patchWindow = (id: string, patch: Partial<WindowState>) => {
    setWindows((prev) => prev.map((w) => (w.id === id ? { ...w, ...patch } : w)));
  };

  const duplicateWindow = (win: WindowState) => {
    const copy: WindowState = {
      ...win,
      id: crypto.randomUUID(),
      title: `${win.title} (copy)`,
      rect: win.rect
        ? { ...win.rect, x: win.rect.x + 28, y: win.rect.y + 28, z: ++zCounterRef.current }
        : undefined,
    };
    setWindows((prev) => [...prev, copy]);
  };

  const closeWindow = (id: string) => {
    setWindows((prev) => {
      const next = prev.filter((w) => w.id !== id);
      return next.length > 0 ? next : [makeWindow(1, session?.files[0]?.id || '')];
    });
    if (maximizedId === id) setMaximizedId(null);
  };

  const handleReorderDrop = (targetId: string) => {
    if (!dragWinId || dragWinId === targetId) return;
    setWindows((prev) => {
      const list = [...prev];
      const from = list.findIndex((w) => w.id === dragWinId);
      const to = list.findIndex((w) => w.id === targetId);
      if (from < 0 || to < 0) return prev;
      const [moved] = list.splice(from, 1);
      list.splice(to, 0, moved);
      return list;
    });
    setDragWinId(null);
  };

  const handleUploadFiles = async (fileList: FileList | File[]) => {
    if (!session || session.share_permission === 'view') return;
    const arr = Array.from(fileList);
    if (arr.length === 0) return;
    for (const file of arr) {
      setUploadState({ name: file.name, pct: 0 });
      try {
        const res = await api.uploadFileChunked(session.id, file, formatHint || undefined, (loaded, total) => {
          setUploadState({ name: file.name, pct: Math.round((loaded / total) * 100) });
        });
        notify(`Uploaded ${file.name} (${res.format}) — indexing started`);
        updateSession(await api.getSession(session.id));
      } catch (err: unknown) {
        notify(`Upload failed for ${file.name}: ${err instanceof Error ? err.message : String(err)}`);
      }
    }
    setUploadState(null);
  };

  const clearShareLink = () => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('share')) return;
    url.searchParams.delete('share');
    window.history.replaceState(null, '', url);
  };

  const chooseSession = async (id?: string) => {
    if (session?.share_permission === 'view') return;
    setOpeningSession(true);
    try {
      const detail = id ? await api.getSession(id) : await api.createSession(`Session ${sessions.length + 1}`);
      clearShareLink();
      openSession(detail);
      if (!id) {
        setSessions((list) => [{ id: detail.id, name: detail.name }, ...list]);
        notify(`Created ${detail.name}`);
        await refreshSessions();
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err));
    } finally {
      setOpeningSession(false);
    }
  };

  const cancelDelete = useCallback(() => setDeletion(null), []);

  const handleDeleteSession = async () => {
    if (!session || session.share_permission === 'view') return;
    setDeletion({ deleting: true, error: '' });
    setOpeningSession(true);
    try {
      // The minimum duration keeps the progress state readable when the server answers at once.
      await Promise.all([api.deleteSession(session.id), new Promise((resolve) => window.setTimeout(resolve, 600))]);
      setDeletion(null);
      clearShareLink();
      setSession(null);
      setWindows([]);
      setSessions((list) => list.filter((item) => item.id !== session.id));
      notify('Session deleted permanently');
      await refreshSessions();
    } catch (err) {
      const error = err instanceof Error ? err.message : String(err);
      // The dialog is already closed when only the list refresh failed.
      setDeletion((current) => current && { deleting: false, error });
      notify(error);
    } finally {
      setOpeningSession(false);
    }
  };

  const handleRenameSubmit = async () => {
    if (!session || session.share_permission === 'view' || !renameText.trim()) {
      setRenaming(false);
      return;
    }
    const updated = await api.patchSession(session.id, { name: renameText.trim() });
    updateSession(updated);
    await refreshSessions();
    setRenaming(false);
    notify(`Renamed session to "${updated.name}"`);
  };

  const handleRenamePattern = async (pattern: PatternRecord) => {
    if (session?.share_permission === 'view') return;
    const name = window.prompt('Rename pattern for all sessions:', pattern.name)?.trim();
    if (name === undefined || name === pattern.name) return;
    if (!name) {
      notify('Pattern name cannot be empty');
      return;
    }
    try {
      const updated = await api.renamePattern(pattern.id, name);
      setSession((current) => current && {
        ...current,
        patterns: current.patterns.map((p) => p.id === updated.id ? { ...p, name: updated.name } : p),
      });
      notify(`Renamed pattern to "${updated.name}" for all sessions`);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : String(err));
    }
  };

  const startSplitDrag = (axis: 'col' | 'row', e: React.MouseEvent) => {
    e.preventDefault();
    const box = splitRef.current?.getBoundingClientRect();
    if (!box) return;
    const onMove = (ev: MouseEvent) => {
      if (axis === 'col') {
        const ratio = (ev.clientX - box.left) / Math.max(1, box.width);
        setSplitRatio(Math.min(0.82, Math.max(0.18, ratio)));
      } else {
        const ratio = (ev.clientY - box.top) / Math.max(1, box.height);
        setRowRatio(Math.min(0.82, Math.max(0.18, ratio)));
      }
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const profileMap = useMemo(() => {
    const m = new Map<string, ProfileRecord>();
    for (const p of session?.profiles || []) m.set(p.id, p);
    return m;
  }, [session?.profiles]);

  const reportBlocker = () => {
    const configured = windows.filter((w) => w.profileId);
    if (!configured.length) return 'Extract a log in at least one window before generating a report.';
    const pending = configured.find((w) => profileMap.get(w.profileId)?.status !== 'ready');
    return pending ? `Finish extraction in "${pending.title}" before generating a report.` : null;
  };

  // Used both to download the report and to send it.
  const buildSessionReport = async () => {
    if (!session || reporting) throw new Error('Wait for the current export to finish.');
    const blocked = reportBlocker();
    if (blocked) throw new Error(blocked);
    setReporting('Preparing report…');
    try {
      // A failed lookup must not block the report, but the user needs to know the result is missing.
      let insightError = '';
      const appendix = await import('./ai/insightReport')
        .then((m) => m.loadInsightAppendix(session.id))
        .catch((err: unknown) => {
          insightError = err instanceof Error ? err.message : String(err);
          return undefined;
        });
      const file = await buildReport(session, windows.filter((w) => w.profileId), setReporting, appendix);
      return { file, warning: insightError ? `without the AI Insight result: ${insightError}` : '' };
    } finally {
      setReporting('');
    }
  };

  const captureForAi = async (targets: WindowState[]) => {
    if (!session || reporting) throw new Error('Wait for the current export to finish.');
    setReporting('Preparing captures…');
    try {
      return await captureWindows(session, targets, setReporting);
    } finally {
      setReporting('');
    }
  };

  const visibleWindows = maximizedId ? windows.filter((w) => w.id === maximizedId) : windows;
  const singleWindow = maximizedId || workspaceMode === 'single' || visibleWindows.length === 1 ? visibleWindows[0] : null;

  const timeForProfile = (value: { time: number; utc: number | null } | null, prof?: ProfileRecord): number | null => {
    if (!value) return null;
    if (prof?.config.clock === 'itow') {
      if (value.time < 1e8) return value.time;
      const utcOrigin = prof.config.ubx_clock?.utc;
      return utcOrigin != null ? value.time - utcOrigin : null;
    }
    if (value.time >= 1e8) return value.time;
    return value.utc ?? value.time;
  };

  const cursorForProfile = (prof?: ProfileRecord): number | null =>
    timeForProfile(cursor, prof) ?? timeForProfile(playhead, prof);
  const playheadForProfile = (prof?: ProfileRecord): number | null => timeForProfile(playhead, prof);

  const emitCursorForProfile = (prof: ProfileRecord | undefined, seconds: number | null) => {
    if (seconds === null) return setCursor(null);
    const utcOrigin = prof?.config.clock === 'itow' ? prof.config.ubx_clock?.utc : null;
    setCursor({
      time: seconds,
      utc: utcOrigin != null ? seconds + utcOrigin : seconds >= 1e8 ? seconds : null,
    });
  };

  const emitPlayheadForProfile = (prof: ProfileRecord | undefined, seconds: number | null) => {
    if (seconds === null) return setPlayhead(null);
    const utcOrigin = prof?.config.clock === 'itow' ? prof.config.ubx_clock?.utc : null;
    setPlayhead({
      time: seconds,
      utc: utcOrigin != null ? seconds + utcOrigin : seconds >= 1e8 ? seconds : null,
    });
  };

  const activeCursor = cursor ?? playhead;

  const renderWindow = (win: WindowState) => {
    const winProfile = profileMap.get(win.profileId);
    const origin = winProfile?.config.clock === 'itow' ? (winProfile.config.ubx_clock?.utc ?? null) : undefined;
    return (
    <WindowTimeRangeProvider key={win.id} enabled={tool === 'range'} range={timeRange} setRange={setTimeRange} origin={origin}>
    <AnalysisWindow
      pinMode={tool === 'pin'}
      reportOnly={Boolean(singleWindow && win !== singleWindow)}
      sessionId={session?.id || ''}
      win={win}
      files={session?.files || []}
      profile={winProfile}
      templates={templates}
      patterns={session?.patterns || []}
      bookmarks={session?.bookmarks || []}
      readOnly={session?.share_permission === 'view'}
      dark={dark}
      cursor={cursorForProfile(winProfile)}
      playhead={playheadForProfile(winProfile)}
      maximized={maximizedId === win.id}
      freeMode={workspaceMode === 'free' && !maximizedId}
      onPatch={(patch) => patchWindow(win.id, patch)}
      onProfileCreated={async (prof, reused) => {
        if (!session || activeSessionId.current !== session.id) return;
        if (reused) {
          notify(prof.status === 'ready' ? 'Reused extracted results' : 'Joined extraction in progress');
          if (profileMap.get(prof.id)?.status === prof.status) return;
        }
        setSession((prev) =>
          prev
            ? { ...prev, profiles: [prof, ...prev.profiles.filter((x) => x.id !== prof.id)] }
            : prev,
        );
        if (reused) return;
        const fresh = await api.getSession(session.id).catch(() => null);
        if (fresh) updateSession(fresh);
      }}
      onSavePattern={async (name, cfg: MatcherConfig, regex, flags) => {
        if (!session || session.share_permission === 'view') return;
        await api.savePattern(session.id, { name, config: cfg, regex, flags });
        updateSession(await api.getSession(session.id));
        notify(`Saved pattern "${name}" for all sessions`);
      }}
      onBookmark={async (profileId, timeVal, lineNo) => {
        if (!session || session.share_permission === 'view') return;
        const config = profileMap.get(profileId)?.config;
        const unit = config?.gnss_message ? 'sample' : config?.epoch_fields ? 'epoch' : 'line';
        const note = window.prompt(
          `Bookmark note (${unit} ${lineNo}${timeVal !== null ? `, t=${timeVal.toFixed(3)}s` : ''}):`,
          'Interesting point',
        );
        if (!note) return;
        await api.createBookmark(session.id, {
          profile_id: profileId,
          line_no: lineNo,
          time_val: timeVal,
          label: `${unit === 'sample' ? 'Sample ' : unit === 'epoch' ? 'Epoch ' : 'L'}${lineNo}`,
          note,
        });
        updateSession(await api.getSession(session.id));
        notify('Bookmark added');
      }}
      onPinCreate={async (profileId: string, plot: string, target: PinTarget, note: string) => {
        if (!session || session.share_permission === 'view') return;
        await api.createBookmark(session.id, {
          profile_id: profileId,
          line_no: target.line_no,
          time_val: target.time_val,
          label: target.summary,
          note,
          pin: {
            window_id: win.id,
            plot,
            series: target.series,
            row_id: target.row_id,
            x: target.x,
            y: target.y,
          },
        });
        updateSession(await api.getSession(session.id));
        notify('Pinned note saved');
      }}
      onPinEdit={async (id: string, note: string) => {
        if (!session || session.share_permission === 'view') return;
        await api.editBookmark(id, note);
        updateSession(await api.getSession(session.id));
        notify('Pinned note updated');
      }}
      onPinDelete={async (id: string) => {
        if (!session || session.share_permission === 'view') return;
        await api.deleteBookmark(id);
        updateSession(await api.getSession(session.id));
        notify('Pinned note deleted');
      }}
      onCursor={(seconds) => emitCursorForProfile(winProfile, seconds)}
      onPlayhead={(seconds) => emitPlayheadForProfile(winProfile, seconds)}
      onDuplicate={() => { if (session?.share_permission !== 'view') duplicateWindow(win); }}
      onMaximize={() => setMaximizedId((cur) => (cur === win.id ? null : win.id))}
      onClose={() => { if (session?.share_permission !== 'view') closeWindow(win.id); }}
      onBringFront={() =>
        patchWindow(win.id, {
          rect: { ...(win.rect || { x: 24, y: 24, w: 660, h: 480, z: 1 }), z: ++zCounterRef.current },
        })
      }
      onDragStartWindow={setDragWinId}
      onDropWindow={handleReorderDrop}
    />
    </WindowTimeRangeProvider>
    );
  };

  const viewOnly = session?.share_permission === 'view';
  const sessionPicker = (
    <select
      className="select"
      value={session?.id || ''}
      disabled={openingSession || !sessions.length || viewOnly}
      title={viewOnly ? 'View-only share links cannot switch sessions' : undefined}
      onChange={(e) => chooseSession(e.target.value)}
      aria-label="Active session"
    >
      {!session && <option value="" disabled>
        {openingSession ? 'Loading…' : sessions.length ? 'Choose a session' : 'No saved sessions'}
      </option>}
      {sessions.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
    </select>
  );

  if (!session) {
    return (
      <main className="session-start">
        <section aria-labelledby="start-title">
          <div className="brand"><span className="brand-dot" /> Tracebay</div>
          <h1 id="start-title">Start an analysis</h1>
          <button type="button" className="btn btn-primary" title="New session" disabled={openingSession} onClick={() => chooseSession()}>
            <Plus size={15} /> New session
          </button>
          <label>Open an existing session{sessionPicker}</label>
          {toast && <div role="status">{toast}</div>}
        </section>
      </main>
    );
  }

  return (
    <PlaybackContext.Provider value={playbackValue}>
    <div className="app-shell">
      {/* Slim 42px top header bar */}
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <span>Tracebay</span>
        </div>

        {/* Session switcher & actions */}
        <div className="topbar-group">
          {renaming ? (
            <>
              <input
                className="input"
                style={{ width: 170 }}
                value={renameText}
                autoFocus
                onChange={(e) => setRenameText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleRenameSubmit();
                  if (e.key === 'Escape') setRenaming(false);
                }}
              />
              <button type="button" className="btn btn-primary btn-xs" onClick={handleRenameSubmit}>
                Save
              </button>
            </>
          ) : (
            sessionPicker
          )}
          <button type="button" className="btn btn-icon" title="New session" disabled={openingSession || viewOnly} onClick={() => chooseSession()}>
            <Plus size={13} />
          </button>
          <button
            type="button"
            className="btn btn-icon"
            title="Rename session"
            disabled={viewOnly}
            onClick={() => {
              if (!session) return;
              setRenameText(session.name);
              setRenaming(true);
            }}
          >
            <Pencil size={12} />
          </button>
          <button type="button" className="btn btn-icon btn-danger" title="Delete session" disabled={openingSession || viewOnly} onClick={() => setDeletion({ deleting: false, error: '' })}>
            <Trash2 size={12} />
          </button>
        </div>

        {/* Window & flexible layout switcher */}
        <div className="topbar-group" style={{ marginLeft: 4 }}>
          <button type="button" className="btn btn-primary" onClick={addWindow} disabled={viewOnly} title={viewOnly ? 'View-only share links cannot add windows' : 'Add analysis window (N)'}>
            <Plus size={12} /> Window
          </button>
          <div className="seg" title="Workspace layout mode">
            <button
              type="button"
              className={workspaceMode === 'single' ? 'active' : ''}
              onClick={() => {
                setMaximizedId(null);
                setWorkspaceMode('single');
              }}
              title="Single full-width"
            >
              <Square size={11} />
            </button>
            <button
              type="button"
              className={workspaceMode === 'split-h' ? 'active' : ''}
              onClick={() => {
                setMaximizedId(null);
                setWorkspaceMode('split-h');
              }}
              title="Resizable left/right split"
            >
              <Columns2 size={11} />
            </button>
            <button
              type="button"
              className={workspaceMode === 'split-v' ? 'active' : ''}
              onClick={() => {
                setMaximizedId(null);
                setWorkspaceMode('split-v');
              }}
              title="Resizable top/bottom split"
            >
              <Rows2 size={11} />
            </button>
            <button
              type="button"
              className={workspaceMode === 'grid' ? 'active' : ''}
              onClick={() => {
                setMaximizedId(null);
                setWorkspaceMode('grid');
              }}
              title="Multi-window grid"
            >
              <LayoutGrid size={11} />
            </button>
            <button
              type="button"
              className={workspaceMode === 'free' ? 'active' : ''}
              onClick={() => {
                setMaximizedId(null);
                setWorkspaceMode('free');
              }}
              title="Floating draggable & 2D resizable windows"
            >
              Float
            </button>
          </div>

          <button
            type="button"
            className="btn btn-blue"
            onClick={() => setCompareOpen(true)}
            title="Compare windows or sessions side-by-side & overlay (O)"
          >
            <GitCompare size={12} /> Compare
          </button>
          <ReportShare
            key={session.id}
            sessionId={session.id}
            sessionName={session.name}
            viewOnly={viewOnly}
            disabled={Boolean(reporting)}
            blocker={reportBlocker}
            build={buildSessionReport}
            notify={notify}
          />
          <button
            type="button"
            className="btn"
            disabled={!session}
            aria-pressed={Boolean(aiPanel?.open && aiPanel.sessionId === session?.id)}
            onClick={() => session && setAiPanel((panel) => ({ sessionId: session.id, open: !(panel?.open && panel.sessionId === session.id) }))}
            title="Ask an LLM to analyze the analysis windows"
          >
            <Sparkles size={12} /> AI Insight
          </button>
        </div>

        <div className="topbar-spacer" />

        <div className="seg chart-tools" role="group" aria-label="Chart tools">
          <button type="button" aria-label="Pin notes" aria-pressed={tool === 'pin'}
            className={tool === 'pin' ? 'active' : ''} disabled={session.share_permission === 'view'}
            title={session.share_permission === 'view' ? 'View-only share cannot add notes' : 'Pin notes · Click a point in any chart'}
            onClick={() => { setTimeRange(null); setTool(tool === 'pin' ? null : 'pin'); }}>
            <Pin size={12} /><span>Pin notes</span>
          </button>
          <button type="button" aria-label="Select range" aria-pressed={tool === 'range'}
            className={tool === 'range' ? 'active' : ''} title="Select range · Drag in any chart with a range tool"
            onClick={() => { setTimeRange(null); setTool(tool === 'range' ? null : 'range'); }}>
            <ScanLine size={13} /><span>Select range</span>
          </button>
        </div>

        {/* Live synced time cursor + active job cancel + memory telemetry */}
        {activeCursor !== null && (
          <span className="pill pill-blue" title="Synchronized time cursor across all windows">
            t = {activeCursor.time.toFixed(4)} s
          </span>
        )}
        {activeJobs.length > 0 && (
          <span className="pill pill-warn">
            <Activity size={11} />
            {activeJobs[0].message || `${activeJobs[0].kind} ${Math.round(activeJobs[0].progress * 100)}%`}
            <button
              type="button"
              className="btn btn-xs btn-danger"
              style={{ height: 17, padding: '0 4px' }}
              onClick={async () => {
                await api.cancelJob(activeJobs[0].id);
                notify('Cancellation requested');
              }}
            >
              Cancel
            </button>
          </span>
        )}
        {healthMemMb > 0 && (
          <span className="pill" title="Backend process resident memory">
            {healthMemMb} MB
          </span>
        )}

        <button
          type="button"
          className="btn btn-icon"
          title="Keyboard shortcuts (?)"
          onClick={() => setShortcutsOpen(true)}
        >
          <Keyboard size={13} />
        </button>
        <button
          type="button"
          className="btn btn-icon"
          title="Toggle Dark / Light theme (T)"
          onClick={() => setDark((d) => !d)}
        >
          {dark ? <Sun size={13} /> : <Moon size={13} />}
        </button>
        {online !== null && (
          <span
            className="online-count"
            role="img"
            title={`${online} ${online === 1 ? 'person' : 'people'} currently on this site`}
            aria-label={`${online} online`}
          >
            <span className="online-dot" />
            {online}
          </span>
        )}
      </header>

      <div className="body-shell">
        {/* Compact 42px Left Icon Rail */}
        <aside className="left-rail" aria-label="Workspace tools">
          <button
            type="button"
            className={`rail-btn ${drawer === 'files' ? 'active' : ''}`}
            title="Log files & upload (B)"
            onClick={() => setDrawer((d) => (d === 'files' ? null : 'files'))}
          >
            <FolderOpen size={16} />
            {(session?.files.length || 0) > 0 && <span className="rail-badge">{session?.files.length}</span>}
          </button>
          <button
            type="button"
            className={`rail-btn ${drawer === 'templates' ? 'active' : ''}`}
            title="Extraction templates & saved pattern library"
            onClick={() => setDrawer((d) => (d === 'templates' ? null : 'templates'))}
          >
            <Wand2 size={16} />
          </button>
          <button
            type="button"
            className={`rail-btn ${drawer === 'bookmarks' ? 'active' : ''}`}
            title="Bookmarks & annotations"
            onClick={() => setDrawer((d) => (d === 'bookmarks' ? null : 'bookmarks'))}
          >
            <Bookmark size={16} />
            {(session?.bookmarks.length || 0) > 0 && <span className="rail-badge">{session?.bookmarks.length}</span>}
          </button>
          <button
            type="button"
            className={`rail-btn ${drawer === 'audit' ? 'active' : ''}`}
            title="Session audit log"
            onClick={() => {
              const next = drawer === 'audit' ? null : 'audit';
              setDrawer(next);
              if (next === 'audit' && session) api.getAudit(session.id).then(setAuditLogs).catch(() => {});
            }}
          >
            <History size={16} />
          </button>
          <button
            type="button"
            className={`rail-btn ${drawer === 'session' ? 'active' : ''}`}
            title="Session notes, sharing & config import/export"
            onClick={() => setDrawer((d) => (d === 'session' ? null : 'session'))}
          >
            <Settings size={16} />
          </button>
        </aside>

        {/* Collapsible Slide-Over Drawer (Overlay by default, optionally pinned) */}
        {drawer && session && (
          <section className={`drawer ${drawerPinned ? '' : 'overlay'}`}>
            <div className="drawer-head">
              <span>
                {drawer === 'files' && 'Log Files'}
                {drawer === 'templates' && 'Templates & Patterns'}
                {drawer === 'bookmarks' && 'Bookmarks'}
                {drawer === 'audit' && 'Audit Trail'}
                {drawer === 'session' && 'Session & Sharing'}
              </span>
              <div style={{ display: 'flex', gap: 4 }}>
                <button
                  type="button"
                  className={`btn btn-xs btn-icon ${drawerPinned ? 'btn-primary' : ''}`}
                  title={drawerPinned ? 'Unpin drawer' : 'Pin drawer'}
                  onClick={() => setDrawerPinned((p) => !p)}
                >
                  <Pin size={11} />
                </button>
                <button type="button" className="btn btn-xs btn-icon" onClick={() => setDrawer(null)}>
                  <X size={12} />
                </button>
              </div>
            </div>

            <div className="drawer-body">
              {drawer === 'files' && (
                <>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <span style={{ fontSize: 11, color: 'var(--muted)' }}>Format:</span>
                    <select
                      className="select"
                      style={{ flex: 1, height: 24 }}
                      value={formatHint}
                      disabled={viewOnly}
                      onChange={(e) => setFormatHint(e.target.value)}
                    >
                      <option value="">Auto-detect</option>
                      <option value="DLT">DLT</option>
                      <option value="PCAP">PCAP / PCAPNG (SOME/IP)</option>
                      <option value="UBX">UBX positioning</option>
                      <option value="NMEA">NMEA (.nmea only)</option>
                      <option value="CSV">CSV</option>
                      <option value="TEXT">Raw Text / Log</option>
                    </select>
                  </div>

                  <div
                    className={`dropzone ${dropActive ? 'over' : ''}`}
                    style={viewOnly ? { opacity: 0.55, pointerEvents: 'none' } : undefined}
                    title={viewOnly ? 'View-only share links cannot upload files' : undefined}
                    onClick={() => fileInputRef.current?.click()}
                    onDragOver={(e) => {
                      e.preventDefault();
                      setDropActive(true);
                    }}
                    onDragLeave={() => setDropActive(false)}
                    onDrop={(e) => {
                      e.preventDefault();
                      setDropActive(false);
                      handleUploadFiles(e.dataTransfer.files);
                    }}
                  >
                    <Upload size={18} style={{ marginBottom: 4, color: 'var(--accent)' }} />
                    <div style={{ fontWeight: 600, color: 'var(--text)' }}>
                      {viewOnly ? 'Uploading is disabled for view-only share links' : 'Drop or select log files'}
                    </div>
                    <div style={{ fontSize: 10.5 }}>DLT · PCAP/SOME/IP · UBX · .nmea · CSV · .log/.txt</div>
                    <input
                      ref={fileInputRef}
                      type="file"
                      multiple
                      style={{ display: 'none' }}
                      onChange={(e) => {
                        if (e.target.files) handleUploadFiles(e.target.files);
                        e.target.value = '';
                      }}
                    />
                  </div>

                  {uploadState && (
                    <div className="file-card">
                      <div style={{ fontSize: 11, fontWeight: 600 }}>
                        Uploading {uploadState.name} ({uploadState.pct}%)
                      </div>
                      <div className="progress-bar">
                        <div className="progress-fill" style={{ width: `${uploadState.pct}%` }} />
                      </div>
                    </div>
                  )}

                  {session.files.map((f: FileRecord) => (
                    <div key={f.id} className="file-card">
                      <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                        <FileText size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                        <span
                          style={{
                            fontWeight: 600,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                            flex: 1,
                          }}
                          title={f.name}
                        >
                          {f.name}
                        </span>
                        {session.share_permission !== 'view' && (
                          <button
                            type="button"
                            className="btn btn-xs btn-icon btn-danger"
                            title="Delete file"
                            onClick={async () => {
                              await api.deleteFile(f.id);
                              updateSession(await api.getSession(session.id));
                            }}
                          >
                            <Trash2 size={11} />
                          </button>
                        )}
                      </div>
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', fontSize: 10.5, color: 'var(--muted)' }}>
                        <select
                          className="select"
                          style={{ height: 20, fontSize: 10.5, padding: '0 4px' }}
                          value={f.format}
                          disabled={session.share_permission === 'view'}
                          title="Override file format & re-index"
                          onChange={async (e) => {
                            const format = e.target.value;
                            await api.overrideFileFormat(f.id, format);
                            if (isGnss(f.format) || isGnss(format)) {
                              setWindows(current => current.map(w => w.fileId === f.id
                                ? { ...w, profileId: '', epochFields: undefined, gnssMessage: undefined, gnssRules: undefined,
                                    someip: undefined, splitSubpackets: undefined, search: '', sortField: '', yFields: [], xField: 'time' }
                                : w));
                            }
                            updateSession(await api.getSession(session.id));
                            notify(`Re-indexing ${f.name} as ${format}`);
                          }}
                        >
                          <option value="DLT">DLT</option>
                          <option value="PCAP">PCAP</option>
                          <option value="UBX">UBX</option>
                          {f.name.toLowerCase().endsWith('.nmea') && <option value="NMEA">NMEA</option>}
                          <option value="CSV">CSV</option>
                          <option value="TEXT">TEXT</option>
                        </select>
                        <span>{formatBytes(f.size_bytes)}</span>
                        <span>{f.indexed_records.toLocaleString()} {isGnss(f.format) ? `epochs · ${Object.keys(f.message_types).length} message types` : 'lines'}</span>
                        <span className={`pill ${f.status === 'ready' ? 'pill-accent' : f.status === 'error' ? 'pill-danger' : 'pill-warn'}`}>
                          {f.status}
                        </span>
                      </div>
                      {f.status === 'indexing' && (
                        <div className="progress-bar">
                          <div className="progress-fill" style={{ width: `${Math.round(f.progress * 100)}%` }} />
                        </div>
                      )}
                      {f.error && <div style={{ color: 'var(--danger)', fontSize: 10.5 }}>{f.error}</div>}
                    </div>
                  ))}
                </>
              )}

              {drawer === 'templates' && (
                <>
                  <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--muted)' }}>
                    Built-in General Templates
                  </div>
                  {templates.map((t) => (
                    <div key={t.id} className="file-card">
                      <div style={{ fontWeight: 600 }}>{t.name}</div>
                      <div style={{ fontSize: 11, color: 'var(--muted)' }}>{t.description}</div>
                      <button
                        type="button"
                        className="btn btn-xs"
                        style={{ alignSelf: 'flex-start' }}
                        disabled={viewOnly}
                        title={viewOnly ? 'View-only share links cannot apply templates' : undefined}
                        onClick={() => {
                          const target = windows[0];
                          if (!target) return;
                          patchWindow(target.id, {
                            title: t.name,
                            mode: t.config.mode || 'guided',
                            criteriaMode: t.config.criteria_mode || 'all',
                            leftToRight: t.config.left_to_right ?? false,
                            criteria: (t.config.criteria || []).map((c) => ({ id: crypto.randomUUID(), ...c })),
                            fieldRules: (t.config.field_rules || []).map((f) => ({ id: crypto.randomUUID(), ...f })),
                            binaryRules: (t.config.binary || []).map((b) => ({ id: crypto.randomUUID(), ...b })),
                            someip: t.config.someip?.layout_id ? { layout_id: t.config.someip.layout_id } : undefined,
                            builderOpen: true,
                          });
                          notify(`Applied "${t.name}" to ${target.title}`);
                        }}
                      >
                        Apply to active window
                      </button>
                    </div>
                  ))}

                  <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--muted)', marginTop: 6 }}>
                    Global Patterns ({session.patterns.length})
                  </div>
                  {session.patterns.map((p) => (
                    <details key={p.id} className="file-card saved-pattern">
                      <summary>{p.name}</summary>
                      {describeConditions(p.config)}
                      <code>{p.regex || '(guided)'}</code>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <button
                          type="button"
                          className="btn btn-xs"
                          title={`Rename "${p.name}" for all sessions`}
                          disabled={session.share_permission === 'view'}
                          onClick={() => handleRenamePattern(p)}
                        >
                          <Pencil size={11} /> Rename
                        </button>
                        <button
                          type="button"
                          className="btn btn-xs btn-danger"
                          title={`Delete "${p.name}" from all sessions`}
                          disabled={viewOnly}
                          onClick={async () => {
                            if (!window.confirm(`Delete pattern "${p.name}" from all sessions?`)) return;
                            await api.deletePattern(p.id);
                            updateSession(await api.getSession(session.id));
                          }}
                        >
                          <Trash2 size={11} /> Delete
                        </button>
                      </div>
                    </details>
                  ))}
                </>
              )}

              {drawer === 'bookmarks' && (
                <>
                  {session.bookmarks.length === 0 ? (
                    <div style={{ color: 'var(--muted)', fontSize: 11.5 }}>
                      Enable Pin notes in the top bar, or use the bookmark button on a log row.
                    </div>
                  ) : (
                    session.bookmarks.map((b) => (
                      <div
                        key={b.id}
                        className="file-card"
                        style={{ cursor: 'pointer' }}
                        onClick={() => {
                          if (b.time_val !== null) emitCursorForProfile(profileMap.get(b.profile_id), b.time_val);
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <span className={`pill ${b.pin ? 'pill-accent' : 'pill-blue'}`} style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {b.pin && <Pin size={10} />}
                            {b.label || 'Mark'}
                            {!b.pin && b.time_val !== null ? ` · ${b.time_val.toFixed(4)}s` : ''}
                          </span>
                          {session.share_permission !== 'view' && (
                            <button
                              type="button"
                              className="btn btn-xs btn-icon btn-danger"
                              onClick={async (e) => {
                                e.stopPropagation();
                                await api.deleteBookmark(b.id);
                                updateSession(await api.getSession(session.id));
                              }}
                            >
                              <Trash2 size={11} />
                            </button>
                          )}
                        </div>
                        <div style={{ whiteSpace: 'pre-wrap' }}>{b.note}</div>
                      </div>
                    ))
                  )}
                </>
              )}

              {drawer === 'audit' && (
                <>
                  {auditLogs.map((a) => (
                    <div key={a.id} className="file-card">
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11 }}>
                        <span style={{ fontWeight: 600 }}>{a.action}</span>
                        <span style={{ color: 'var(--muted)' }}>{a.created_at.slice(11, 19)}</span>
                      </div>
                      <code style={{ fontFamily: 'var(--mono)', fontSize: 10, color: 'var(--muted)' }}>
                        {JSON.stringify(a.details)}
                      </code>
                    </div>
                  ))}
                </>
              )}

              {drawer === 'session' && (
                <>
                  <div className="pill">Retention policy: {session.retention_days} days inactive</div>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>Session notes</span>
                    <textarea
                      className="input"
                      style={{ height: 90, padding: 6, resize: 'vertical' }}
                      value={notesText}
                      disabled={viewOnly}
                      onChange={(e) => setNotesText(e.target.value)}
                      placeholder="Vehicle VIN, test route, firmware build, findings…"
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={viewOnly}
                    onClick={async () => {
                      const updated = await api.patchSession(session.id, { description: notesText });
                      updateSession(updated);
                      notify('Session notes saved');
                    }}
                  >
                    Save notes
                  </button>

                  <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>Share session link</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="btn"
                        disabled={viewOnly}
                        title={viewOnly ? 'View-only share links cannot create new share links' : undefined}
                        onClick={async () => {
                          const res = await api.createShare(session.id, 'view');
                          const url = `${window.location.origin}${window.location.pathname}?share=${res.token}`;
                          setShareLink(url);
                          notify('View-only share link created');
                        }}
                      >
                        <Link2 size={12} /> View-only
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={viewOnly}
                        title={viewOnly ? 'View-only share links cannot create new share links' : undefined}
                        onClick={async () => {
                          const res = await api.createShare(session.id, 'collaborate');
                          const url = `${window.location.origin}${window.location.pathname}?share=${res.token}`;
                          setShareLink(url);
                          notify('Collaborative share link created');
                        }}
                      >
                        <Link2 size={12} /> Collaborate
                      </button>
                    </div>
                    {shareLink && (
                      <input
                        className="input input-mono"
                        readOnly
                        value={shareLink}
                        onFocus={(e) => e.currentTarget.select()}
                      />
                    )}
                  </div>

                  <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>
                      Workspace configuration template
                    </span>
                    <button
                      type="button"
                      className="btn"
                      onClick={async () => {
                        const cfg = await api.exportSessionConfig(session.id);
                        const blob = new Blob([JSON.stringify({ ...cfg, layout }, null, 2)], { type: 'application/json' });
                        const url = URL.createObjectURL(blob);
                        const a = document.createElement('a');
                        a.href = url;
                        a.download = `${session.name.replace(/\s+/g, '_')}-template.json`;
                        a.click();
                        URL.revokeObjectURL(url);
                      }}
                    >
                      <Download size={12} /> Export config JSON
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={importing || session.share_permission === 'view'}
                      onClick={() => configInputRef.current?.click()}
                    >
                      <Upload size={12} /> {importing ? 'Importing…' : 'Import config JSON'}
                    </button>
                    <input
                      ref={configInputRef}
                      type="file"
                      accept=".json,application/json"
                      hidden
                      onChange={(e) => {
                        const file = e.currentTarget.files?.[0];
                        e.currentTarget.value = '';
                        if (file) importConfig(file);
                      }}
                    />
                  </div>

                  <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: 11, color: 'var(--muted)' }}>
                      Saved configurations (database)
                    </span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        className="input"
                        style={{ flex: 1, height: 26 }}
                        placeholder="Configuration name…"
                        value={snapshotName}
                        disabled={savingSnapshot || session.share_permission === 'view'}
                        onChange={(e) => setSnapshotName(e.target.value)}
                        onKeyDown={(e) => { if (e.key === 'Enter') saveSnapshot(); }}
                      />
                      <button
                        type="button"
                        className="btn"
                        disabled={savingSnapshot || session.share_permission === 'view'}
                        onClick={saveSnapshot}
                      >
                        {savingSnapshot ? 'Saving…' : 'Save to database'}
                      </button>
                    </div>
                    {snapshots.length === 0 ? (
                      <div style={{ color: 'var(--muted)', fontSize: 11.5 }}>
                        No saved configurations yet. Save the current windows to reuse them in any session.
                      </div>
                    ) : (
                      snapshots.map((snap) => (
                        <div key={snap.id} className="file-card">
                          <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                            <span
                              style={{
                                fontWeight: 600,
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                                whiteSpace: 'nowrap',
                                flex: 1,
                              }}
                              title={snap.name}
                            >
                              {snap.name}
                            </span>
                            <button
                              type="button"
                              className="btn btn-xs"
                              disabled={importing || session.share_permission === 'view'}
                              onClick={() => loadSnapshot(snap)}
                            >
                              Load
                            </button>
                            {session.share_permission !== 'view' && (
                              <button
                                type="button"
                                className="btn btn-xs btn-icon btn-danger"
                                title="Delete saved configuration"
                                onClick={() => deleteSnapshot(snap)}
                              >
                                <Trash2 size={11} />
                              </button>
                            )}
                          </div>
                          <div style={{ fontSize: 10.5, color: 'var(--muted)' }}>
                            {snap.has_layout ? 'Windows' : 'No windows'} · {snap.pattern_count} pattern{snap.pattern_count === 1 ? '' : 's'}
                            {' · '}Updated {snap.updated_at.slice(0, 10)}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </>
              )}
            </div>
          </section>
        )}

        {/* Flexible Multi-Window Analysis Workspace */}
        <main className="workspace" onClick={() => { if (drawer && !drawerPinned) setDrawer(null); }}>
          {singleWindow ? (
            <div className="grid-canvas single">{renderWindow(singleWindow)}</div>
          ) : workspaceMode === 'split-h' && visibleWindows.length === 2 ? (
            <div ref={splitRef} className="split-container">
              <div className="split-pane" style={{ width: `${splitRatio * 100}%` }}>
                {renderWindow(visibleWindows[0])}
              </div>
              <div
                className="split-gutter col"
                title="Drag to resize panes"
                onMouseDown={(e) => startSplitDrag('col', e)}
              />
              <div className="split-pane" style={{ flex: 1 }}>
                {renderWindow(visibleWindows[1])}
              </div>
            </div>
          ) : workspaceMode === 'split-v' && visibleWindows.length === 2 ? (
            <div ref={splitRef} className="split-container vertical">
              <div className="split-pane" style={{ height: `${rowRatio * 100}%` }}>
                {renderWindow(visibleWindows[0])}
              </div>
              <div
                className="split-gutter row"
                title="Drag to resize panes"
                onMouseDown={(e) => startSplitDrag('row', e)}
              />
              <div className="split-pane" style={{ flex: 1 }}>
                {renderWindow(visibleWindows[1])}
              </div>
            </div>
          ) : workspaceMode === 'free' ? (
            <div className="free-canvas">{visibleWindows.map(renderWindow)}</div>
          ) : (
            <div className="grid-canvas">{visibleWindows.map(renderWindow)}</div>
          )}
        </main>
      </div>

      {reporting && (
        <>
          {singleWindow && windows.length > 1 && (
            <div className="report-windows" aria-hidden="true">
              {windows.filter((w) => w.profileId && w !== singleWindow).map(renderWindow)}
            </div>
          )}
          <div className="modal-backdrop" role="status"><div className="pill">{reporting}</div></div>
        </>
      )}

      {session && aiPanel?.sessionId === session.id && (
        <React.Suspense fallback={null}>
          <AiInsightPanel
            key={session.id}
            session={session}
            windows={windows}
            timeRange={timeRange}
            open={aiPanel.open}
            onClose={() => setAiPanel({ sessionId: session.id, open: false })}
            capture={captureForAi}
          />
        </React.Suspense>
      )}

      {/* Multi-Window & Cross-Session Compare Modal */}
      {compareOpen && session && (
        <CompareModal
          sessionId={session.id}
          sessions={sessions}
          currentProfiles={session.profiles}
          dark={dark}
          cursor={activeCursor?.time ?? null}
          playhead={playhead?.time ?? null}
          onCursor={(seconds) => setCursor(seconds === null ? null : { time: seconds, utc: seconds >= 1e8 ? seconds : null })}
          onPlayhead={(seconds) => setPlayhead(seconds === null ? null : { time: seconds, utc: seconds >= 1e8 ? seconds : null })}
          onClose={() => setCompareOpen(false)}
        />
      )}

      {deletion && session && (
        <DeleteSessionDialog
          session={session}
          deleting={deletion.deleting}
          error={deletion.error}
          onConfirm={handleDeleteSession}
          onCancel={cancelDelete}
        />
      )}

      {/* Keyboard Shortcuts Modal */}
      {shortcutsOpen && (
        <div className="modal-backdrop" onClick={() => setShortcutsOpen(false)}>
          <div className="modal modal-sm" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <HelpCircle size={14} /> Keyboard Shortcuts
              </span>
              <button type="button" className="btn btn-xs btn-icon" onClick={() => setShortcutsOpen(false)}>
                <X size={12} />
              </button>
            </div>
            <div className="modal-body">
              <table className="mini-table">
                <tbody>
                  <tr><td>N</td><td>Add new analysis window</td></tr>
                  <tr><td>O</td><td>Open or close Compare &amp; Overlay</td></tr>
                  <tr><td>B</td><td>Toggle left drawer</td></tr>
                  <tr><td>T</td><td>Toggle Dark / Light theme</td></tr>
                  <tr><td>?</td><td>Show keyboard shortcuts</td></tr>
                  <tr><td>Esc</td><td>Close modal / unpinned drawer</td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {toast && (
        <div className="toast" role="status">
          <span>{toast}</span>
          <button type="button" className="btn btn-xs btn-icon" onClick={() => setToast('')}>
            <X size={11} />
          </button>
        </div>
      )}
    </div>
    </PlaybackContext.Provider>
  );
}
