import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, Copy, Download, FileText, Loader2, Send, Settings, Sparkles, Square, Upload, X } from 'lucide-react';
import { writeClipboard } from '../CopyLogs';
import type { WindowCapture } from '../report';
import type { TimeRange } from '../timeRange';
import type { ProfileRecord, SessionDetail, WindowState } from '../types';
import { aiApi } from './api';
import { EndpointDialog } from './EndpointDialog';
import { downloadInsightReport } from './insightReport';
import { Markdown } from './Markdown';
import { readableResponse, splitSections } from './sections';
import { apiKeyFor, isKeyOutdated, lastEndpoint, linkAuth, rememberEndpoint } from './storage';
import type { AnalyzeRequest, Attachment, AuthType, Endpoint, Insight, LinkAuth, Source } from './types';
import './ai.css';

const MAX_WINDOWS = 16;
const MAX_PNG_CHARS = 800_000;
const MAX_ATTACHMENTS = 8;
const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;
const MAX_ATTACHMENT_CHARS = 30_000;
const MAX_ATTACHMENT_IMAGES = 4;
const MAX_ATTACHMENT_IMAGES_TOTAL = 12;
const ATTACHMENT_ACCEPT = '.md,.markdown,.txt,.text,.html,.htm,.docx,.pdf';
const ATTACHMENT_EXTENSIONS = /\.(md|markdown|txt|text|html?|docx|pdf)$/i;
const NO_AUTH: LinkAuth = { type: 'none', username: '', secret: '', header: '' };

interface AttachmentEntry extends Attachment {
  id: string;
  include: boolean;
  loading: boolean;
}

let attachmentSeq = 0;
const nextAttachmentId = () => `attachment-${++attachmentSeq}`;

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

const formatBytes = (bytes: number) => {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10240 ? 1 : 0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
};

const toRequestAttachment = (a: AttachmentEntry): Attachment => ({
  name: a.name, format: a.format, size_bytes: a.size_bytes, chars: a.chars,
  truncated: a.truncated, ok: a.ok, content: a.content, error: a.error,
  images: a.images, images_truncated: a.images_truncated,
});

const attachmentSummary = (item: AttachmentEntry) => {
  if (item.loading) return 'Extracting text and images…';
  const base = `${item.format} · ${formatBytes(item.size_bytes)}`;
  if (!item.ok) return base;
  const text = `${item.chars.toLocaleString()} chars${item.truncated ? ' · truncated' : ''}`;
  const count = item.images.length;
  const images = count
    ? `${count} image${count === 1 ? '' : 's'}${item.images_truncated ? ' (more omitted)' : ''}`
    : item.images_truncated ? 'images omitted' : '';
  return `${base} · ${text}${images ? ` · ${images}` : ''}`;
};

const originOf = (url: string) => {
  try {
    return new URL(url).origin;
  } catch {
    return url;
  }
};

const extractLinks = (text: string) => [...new Set(
  (text.match(/https?:\/\/[^\s<>"'`\]]+/g) ?? []).map((url) => url.replace(/[.,;:!?)}*]+$/, '')),
)].slice(0, 10);

/** Keep captures legible while bounding the upload and the model's image tokens. */
async function shrink(dataUrl: string) {
  const image = new Image();
  image.src = dataUrl;
  await image.decode();
  const scale = Math.min(1, 1600 / image.width, Math.sqrt(2_500_000 / (image.width * image.height)));
  if (scale === 1 && dataUrl.length <= MAX_PNG_CHARS) return dataUrl;
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(image.width * scale);
  canvas.height = Math.round(image.height * scale);
  canvas.getContext('2d')!.drawImage(image, 0, 0, canvas.width, canvas.height);
  const png = canvas.toDataURL('image/png');
  // Map tiles compress poorly as PNG.
  return png.length <= MAX_PNG_CHARS ? png : canvas.toDataURL('image/jpeg', 0.9);
}

async function windowRequest(
  capture: WindowCapture, win: WindowState, profile: ProfileRecord, timeRange: TimeRange | null,
): Promise<AnalyzeRequest['windows'][number]> {
  const epoch = profile.config.epoch_fields;
  const plotted = win.view === 'chart' && !['satellite', 'pie', 'timeline'].includes(win.chartType);
  const fields = plotted
    ? [...new Set([...(profile.numeric_fields.includes(win.xField) ? [win.xField] : []), ...win.yFields])]
    : (epoch ?? profile.fields);
  const highlighted = timeRange
    && `Highlighted by the user: ${timeRange.axis} ${timeRange.start.toFixed(3)} to ${timeRange.end.toFixed(3)}`;
  return {
    title: capture.name.slice(0, 300),
    view: capture.view,
    source: capture.source,
    details: [capture.subtitle, capture.details, highlighted].filter(Boolean).join(' · ').slice(0, 8000),
    notes: capture.notes.slice(0, 200).map((n) =>
      `${n.label ? `${n.label} · ` : ''}${n.series} at ${n.x} = ${n.value} (line ${n.line}): ${n.note}`),
    image: await shrink(capture.image),
    profile_id: profile.id,
    fields: fields.slice(0, 200),
    raw_text: win.view === 'table' && !epoch,
    search: (win.view === 'table' || win.view === 'chart') && !epoch ? win.search : '',
  };
}

interface Props {
  session: SessionDetail;
  windows: WindowState[];
  timeRange: TimeRange | null;
  /** The panel stays mounted while hidden so a running analysis is not lost. */
  open: boolean;
  onClose: () => void;
  capture: (windows: WindowState[]) => Promise<WindowCapture[]>;
}

export function AiInsightPanel({ session, windows, timeRange, open, onClose, capture }: Props) {
  const viewOnly = session.share_permission === 'view';
  const [endpoints, setEndpoints] = useState<Endpoint[]>([]);
  const [endpointId, setEndpointId] = useState('');
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dynamicAvailable, setDynamicAvailable] = useState(false);
  const [insight, setInsight] = useState<Insight | null>(null);
  const [view, setView] = useState<'compose' | 'result'>(viewOnly ? 'result' : 'compose');
  const [deselected, setDeselected] = useState<ReadonlySet<string>>(new Set());
  const [include, setInclude] = useState({ images: true, data: true, notes: true });
  const [description, setDescription] = useState('');
  const [preview, setPreview] = useState(false);
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(new Set());
  const [auth, setAuth] = useState<Record<string, LinkAuth>>(() => Object.fromEntries(linkAuth));
  const [dynamic, setDynamic] = useState(false);
  const [fetched, setFetched] = useState<Record<string, { signature: string; source: Source }>>({});
  const [attachments, setAttachments] = useState<AttachmentEntry[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<'' | 'attaching' | 'fetching' | 'capturing' | 'analyzing' | 'followup'>('');
  const [status, setStatus] = useState('');
  const [live, setLive] = useState<{ content: string; reasoning: string; titles: string[]; images: string[] } | null>(null);
  const [followText, setFollowText] = useState('');
  const [followLive, setFollowLive] = useState<{ question: string; content: string; reasoning: string } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [tab, setTab] = useState<number | null>(null);
  const [copied, setCopied] = useState('');
  const abort = useRef<AbortController>();
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const loaded = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const previousFollowups = useRef<number | null>(null);

  const endpoint = endpoints.find((e) => e.id === endpointId);
  const followups = insight?.followups ?? [];

  // Reload on every opening: a teammate may have changed an endpoint or replaced the session's result.
  useEffect(() => {
    if (!open || busyRef.current) return;
    let active = true;
    const firstLoad = !loaded.current;
    aiApi.insight(session.id).then((data) => {
      if (!active || busyRef.current) return;
      setInsight(data.insight);
      // Later openings keep the view, so a half-written description is not swept away.
      if (data.insight && firstLoad) setView('result');
      loaded.current = true;
    }).catch((err) => active && setError(message(err)));
    if (!viewOnly) {
      aiApi.endpoints().then((data) => {
        if (!active) return;
        setEndpoints(data.endpoints);
        setDynamicAvailable(data.dynamic_fetch);
        const chosen = data.endpoints.find((e) => e.id === lastEndpoint());
        setEndpointId((current) => (data.endpoints.some((e) => e.id === current) ? current
          : (chosen ?? data.endpoints[0])?.id ?? ''));
        // First use in this browser: ask for the connection before anything else.
        if (firstLoad && !chosen) setDialogOpen(true);
      }).catch((err) => active && setError(message(err)));
    }
    return () => { active = false; };
  }, [open, session.id, viewOnly]);

  useEffect(() => () => abort.current?.abort(), []);

  // Keep the newest follow-up in view, both while it streams and once it is saved.
  useEffect(() => {
    if (view !== 'result' || live) return;
    const count = followups.length;
    const previous = previousFollowups.current;
    previousFollowups.current = count;
    if (previous === null) return;
    if (followLive || count > previous) {
      const el = bodyRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, [view, live, followups.length, followLive]);

  const profiles = new Map(session.profiles.map((p) => [p.id, p]));
  const candidates = windows.map((win) => {
    const profile = profiles.get(win.profileId);
    return { win, profile, ready: profile?.status === 'ready' };
  });
  const checked = candidates.filter((c) => c.ready && !deselected.has(c.win.id));
  const selected = checked.slice(0, MAX_WINDOWS);
  const includedAttachments = attachments.filter((a) => a.ok && a.include && !a.loading);
  const includedImages = includedAttachments.reduce((total, item) => total + item.images.length, 0);
  const withImages = include.images && Boolean(endpoint?.vision);
  const tooManyImages = withImages && includedImages > MAX_ATTACHMENT_IMAGES_TOTAL;
  const sendableAttachments = includedAttachments.filter((a) => a.content.trim() || (withImages && a.images.length > 0));

  const links = useMemo(() => extractLinks(description), [description]);
  const chosenLinks = links.filter((url) => !skipped.has(url));
  const authFor = (url: string) => auth[originOf(url)] ?? NO_AUTH;
  const signature = (url: string) => JSON.stringify([dynamic, authFor(url)]);
  const sourceFor = (url: string) => (fetched[url]?.signature === signature(url) ? fetched[url].source : undefined);

  const setLinkAuth = (url: string, patch: Partial<LinkAuth>) => {
    const origin = originOf(url);
    const next = { ...authFor(url), ...patch };
    linkAuth.set(origin, next);
    setAuth((all) => ({ ...all, [origin]: next }));
  };

  const toggle = (set: ReadonlySet<string>, value: string) => {
    const next = new Set(set);
    if (!next.delete(value)) next.add(value);
    return next;
  };

  const updateAttachment = (id: string, patch: Partial<AttachmentEntry>) => {
    setAttachments((all) => all.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)));
  };

  const addFiles = async (fileList: FileList | File[]) => {
    const incoming = Array.from(fileList);
    if (!incoming.length || busyRef.current) return;
    setError('');
    const room = Math.max(0, MAX_ATTACHMENTS - attachments.length);
    if (!room) {
      setError(`You can attach up to ${MAX_ATTACHMENTS} files. Remove one before adding more.`);
      return;
    }
    if (incoming.length > room) {
      setError(`Only ${room} more file${room === 1 ? '' : 's'} can be attached (limit ${MAX_ATTACHMENTS}).`);
    }
    const selectedFiles = incoming.slice(0, room);
    const entries: AttachmentEntry[] = selectedFiles.map((file) => {
      const extension = file.name.includes('.') ? file.name.split('.').pop()!.toLowerCase() : '';
      const supported = ATTACHMENT_EXTENSIONS.test(file.name);
      const tooBig = file.size > MAX_ATTACHMENT_BYTES;
      const problem = extension === 'doc'
        ? 'Legacy .doc files are not supported; save the document as .docx or PDF.'
        : !supported
          ? 'Unsupported file type. Attach Markdown, Word (.docx), PDF, TXT or HTML.'
          : tooBig ? `File is larger than ${MAX_ATTACHMENT_BYTES / 1024 / 1024} MB.` : '';
      return {
        id: nextAttachmentId(), name: file.name || 'document', format: extension.toUpperCase() || 'File',
        size_bytes: file.size, chars: 0, truncated: false, ok: false, content: '',
        error: problem, images: [], images_truncated: false, include: false, loading: !problem,
      };
    });
    setAttachments((all) => [...all, ...entries]);
    const pending = entries.flatMap((entry, index) => (entry.loading ? [{ entry, file: selectedFiles[index] }] : []));
    if (!pending.length) return;
    busyRef.current = 'attaching';
    setBusy('attaching');
    try {
      for (const { entry, file } of pending) {
        try {
          const { attachments: results } = await aiApi.extractAttachments(session.id, [file]);
          const result = results[0];
          setAttachments((all) => all.map((item) => {
            if (item.id !== entry.id) return item;
            if (!result) {
              return { ...item, loading: false, ok: false, error: 'The server returned no result for this file.', include: false };
            }
            const images = result.images ?? [];
            return {
              ...item, ...result, images, images_truncated: Boolean(result.images_truncated),
              loading: false, include: result.ok && (Boolean(result.content) || images.length > 0),
            };
          }));
        } catch (err) {
          setAttachments((all) => all.map((item) => (item.id === entry.id
            ? { ...item, loading: false, ok: false, error: message(err), include: false }
            : item)));
        }
      }
    } finally {
      busyRef.current = '';
      setBusy('');
    }
  };

  const fetchLinks = async (urls: string[]) => {
    const { sources } = await aiApi.fetchLinks(session.id, urls.map((url) => ({ url, auth: authFor(url) })), dynamic);
    const entries = sources.map((source, i) => [urls[i], { signature: signature(urls[i]), source }] as const);
    setFetched((all) => ({ ...all, ...Object.fromEntries(entries) }));
    return sources;
  };

  const runFetch = async () => {
    setError('');
    setBusy('fetching');
    try {
      await fetchLinks(chosenLinks);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy('');
    }
  };

  const analyze = async () => {
    if (!endpoint) return setDialogOpen(true);
    if (!selected.length) return setError('Select at least one extracted window.');
    if (tooManyImages) {
      return setError(`Selected files contain ${includedImages} images; at most ${MAX_ATTACHMENT_IMAGES_TOTAL} attached images can be sent. Uncheck or remove a file to continue.`);
    }
    if (isKeyOutdated(endpoint)) {
      setDialogOpen(true);
      return setError('This endpoint’s address changed since you saved its key. Check the address, then enter the key again.');
    }
    const controller = new AbortController();
    abort.current = controller;
    setError('');
    setNotice('');
    try {
      const sources = new Map(chosenLinks.flatMap((url) => {
        const source = sourceFor(url);
        return source ? [[url, source] as const] : [];
      }));
      const missing = chosenLinks.filter((url) => !sources.has(url));
      if (missing.length) {
        setBusy('fetching');
        const results = await fetchLinks(missing);
        results.forEach((source, i) => sources.set(missing[i], source));
        if (results.some((source) => !source.ok)) {
          throw new Error('Some linked pages could not be fetched. Fix their authentication, or select Analyze again to continue without them.');
        }
      }
      if (controller.signal.aborted) return;
      setBusy('capturing');
      const captures = await capture(selected.map((c) => c.win));
      const requestWindows = await Promise.all(captures.map((c, i) =>
        windowRequest(c, selected[i].win, selected[i].profile!, timeRange)));
      if (controller.signal.aborted) return;

      setBusy('analyzing');
      setView('result');
      setTab(null);
      setLive({ content: '', reasoning: '', titles: requestWindows.map((w) => w.title), images: requestWindows.map((w) => w.image) });
      const apiKey = apiKeyFor(endpoint);
      await aiApi.analyze(session.id, {
        connection: { ...endpoint, api_key: apiKey },
        description,
        windows: requestWindows,
        sources: chosenLinks.map((url) => sources.get(url)!),
        attachments: sendableAttachments.map(toRequestAttachment),
        include_images: include.images,
        include_data: include.data,
        include_notes: include.notes,
      }, (event) => {
        if (event.type === 'status') setStatus(event.message);
        else if (event.type === 'content' || event.type === 'reasoning') {
          setStatus('Receiving the answer…');
          setLive((prev) => prev && { ...prev, [event.type]: prev[event.type] + event.text });
        } else if (event.type === 'done') {
          setInsight(event.insight);
          setLive(null);
          setTab(null);
          if (!event.saved) setNotice('A newer request already saved its result for this session. This answer is shown to you only.');
        } else if (event.type === 'error') setError(event.message);
      }, controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err));
    } finally {
      setBusy('');
      setStatus('');
    }
  };

  const askFollowUp = async () => {
    const question = followText.trim();
    if (!question || busyRef.current || !insight) return;
    if (!endpoint) {
      setDialogOpen(true);
      return;
    }
    if (isKeyOutdated(endpoint)) {
      setDialogOpen(true);
      setError('This endpoint’s address changed since you saved its key. Check the address, then enter the key again.');
      return;
    }
    const controller = new AbortController();
    abort.current = controller;
    setError('');
    setNotice('');
    setFollowText('');
    setFollowLive({ question, content: '', reasoning: '' });
    setStatus('Sending follow-up…');
    busyRef.current = 'followup';
    setBusy('followup');
    try {
      const apiKey = apiKeyFor(endpoint);
      await aiApi.followUp(session.id, {
        connection: { ...endpoint, api_key: apiKey },
        question,
        base_requested_at: insight.requested_at,
      }, (event) => {
        if (event.type === 'status') setStatus(event.message);
        else if (event.type === 'content' || event.type === 'reasoning') {
          setStatus('Receiving the answer…');
          setFollowLive((prev) => prev && { ...prev, [event.type]: prev[event.type] + event.text });
        } else if (event.type === 'done') {
          setInsight(event.insight);
          setFollowLive(null);
          setTab(null);
          if (!event.saved) {
            setNotice('The conversation changed while the model was answering. This answer is shown to you only; reopen AI Insight to see the saved conversation.');
          }
        } else if (event.type === 'error') {
          setError(event.message);
          setFollowLive(null);
          setFollowText(question);
        }
      }, controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(message(err));
        setFollowText(question);
      }
    } finally {
      setFollowLive(null);
      if (controller.signal.aborted) setFollowText(question);
      busyRef.current = '';
      setBusy('');
      setStatus('');
    }
  };

  const stop = () => {
    abort.current?.abort();
    setNotice(busy === 'followup'
      ? 'Stopped. The saved conversation is unchanged.'
      : 'Stopped. The previously saved result, if any, is unchanged.');
  };

  const shown = live ?? (insight && {
    content: insight.content,
    reasoning: insight.reasoning,
    titles: insight.windows.map((w) => w.title),
    images: insight.windows.map((w) => w.image),
  });
  const sections = shown ? splitSections(shown.content, shown.titles.length) : null;
  // While streaming, follow the section being written until the user picks a tab.
  const writing = sections && !sections.summary ? sections.windows.reduce((last, text, i) => (text ? i + 1 : last), 0) : 0;
  const active = tab ?? (live ? writing : 0);

  const copyText = async (key: string, text: string) => {
    try {
      await writeClipboard(text);
      setCopied(key);
      window.setTimeout(() => setCopied(''), 2000);
    } catch (err) {
      setError(message(err));
    }
  };

  const copy = async (kind: 'response' | 'reasoning') => {
    if (!shown) return;
    await copyText(kind, kind === 'response' ? readableResponse(shown.content, shown.titles) : shown.reasoning);
  };

  return (
    <aside className="ai-panel" aria-label="AI Insight" hidden={!open}
      onKeyDown={(e) => {
        // Keep the workspace's single-key shortcuts away from this panel.
        e.stopPropagation();
        if (e.key === 'Escape' && !dialogOpen) onClose();
      }}>
      <div className="ai-head">
        <Sparkles size={13} />
        <b>AI Insight</b>
        <span className="topbar-spacer" />
        {!viewOnly && (
          <>
            <select className="select ai-endpoint" aria-label="LLM endpoint" value={endpointId} disabled={Boolean(busy)}
              onChange={(e) => {
                setEndpointId(e.target.value);
                rememberEndpoint(e.target.value);
              }}>
              {!endpoints.length && <option value="">No endpoint</option>}
              {endpoints.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
            </select>
            <button type="button" className="btn btn-icon" title="LLM connection settings" disabled={Boolean(busy)} onClick={() => setDialogOpen(true)}>
              <Settings size={12} />
            </button>
          </>
        )}
        <button type="button" className="btn btn-icon" aria-label="Close AI Insight" onClick={onClose}><X size={12} /></button>
      </div>

      {view === 'compose' ? (
        <>
          <div className="ai-body">
            <h4>1. Windows</h4>
            {candidates.map(({ win, profile, ready }) => (
              <label key={win.id} className="ai-check">
                <input type="checkbox" disabled={!ready || Boolean(busy)} checked={ready && !deselected.has(win.id)}
                  onChange={() => setDeselected(toggle(deselected, win.id))} />
                {win.title || profile?.name}
                <span className="ai-hint">
                  {ready ? `${win.view === 'chart' ? win.chartType : win.view} · ${session.files.find((f) => f.id === profile!.file_id)?.name ?? 'all files'}`
                    : profile ? 'still extracting' : 'not extracted'}
                </span>
              </label>
            ))}
            {checked.length > MAX_WINDOWS && <p className="ai-hint">Only the first {MAX_WINDOWS} selected windows are sent.</p>}
            <div className="ai-attach">
              <span>Attach:</span>
              {([['images', 'Screenshots & images'], ['data', 'Data summary'], ['notes', 'Pinned notes']] as const).map(([key, label]) => (
                <label key={key} className="ai-check">
                  <input type="checkbox" checked={include[key]} onChange={() => setInclude({ ...include, [key]: !include[key] })} />
                  {label}
                </label>
              ))}
            </div>
            {include.images && endpoint && !endpoint.vision && (
              <p className="ai-hint">This model does not accept images. Screenshots are kept for the exported report only; images inside attached files are not sent.</p>
            )}

            <div className="ai-title">
              <h4>2. Describe the issue</h4>
              <div className="seg">
                <button type="button" className={preview ? '' : 'active'} onClick={() => setPreview(false)}>Write</button>
                <button type="button" className={preview ? 'active' : ''} onClick={() => setPreview(true)}>Preview</button>
              </div>
            </div>
            {preview
              ? <div className="ai-preview"><Markdown text={description || '*Nothing to preview.*'} /></div>
              : <textarea className="input ai-description" aria-label="Issue description" maxLength={100000} value={description}
                  placeholder="Markdown supported. Links you paste here can be fetched as extra context."
                  onChange={(e) => setDescription(e.target.value)} />}

            <h4>3. Attached files</h4>
            <div
              className={`dropzone ai-drop${dragActive ? ' over' : ''}`}
              role="button"
              tabIndex={busy || attachments.length >= MAX_ATTACHMENTS ? -1 : 0}
              aria-disabled={Boolean(busy) || attachments.length >= MAX_ATTACHMENTS}
              title={attachments.length >= MAX_ATTACHMENTS ? `Remove a file to attach more (limit ${MAX_ATTACHMENTS})` : undefined}
              onClick={() => {
                if (!busy && attachments.length < MAX_ATTACHMENTS) fileInput.current?.click();
              }}
              onKeyDown={(e) => {
                if ((e.key === 'Enter' || e.key === ' ') && !busy && attachments.length < MAX_ATTACHMENTS) {
                  e.preventDefault();
                  fileInput.current?.click();
                }
              }}
              onDragOver={(e) => {
                e.preventDefault();
                if (!busy && attachments.length < MAX_ATTACHMENTS) setDragActive(true);
              }}
              onDragLeave={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragActive(false);
              }}
              onDrop={(e) => {
                e.preventDefault();
                setDragActive(false);
                if (!busy && attachments.length < MAX_ATTACHMENTS) void addFiles(e.dataTransfer.files);
              }}
            >
              {busy === 'attaching'
                ? <Loader2 size={18} className="ai-spin ai-drop-icon" />
                : <Upload size={18} className="ai-drop-icon" />}
              <div className="ai-drop-title">
                {attachments.length >= MAX_ATTACHMENTS
                  ? `${MAX_ATTACHMENTS} files attached`
                  : busy === 'attaching' ? 'Extracting text and images…' : 'Drop files here or click to browse'}
              </div>
              <div className="ai-drop-hint">Markdown · Word (.docx) · PDF · TXT · HTML</div>
              <input
                ref={fileInput}
                type="file"
                multiple
                accept={ATTACHMENT_ACCEPT}
                hidden
                onChange={(e) => {
                  void addFiles(e.target.files ?? []);
                  e.target.value = '';
                }}
              />
            </div>
            {attachments.length > 0 && (
              <div className="ai-attachment-list">
                {attachments.map((item) => (
                  <div key={item.id} className={`ai-attachment${item.ok ? '' : ' failed'}`}>
                    <div className="ai-attachment-row">
                      {item.loading
                        ? <Loader2 size={13} className="ai-spin ai-attachment-icon" aria-label="Extracting text and images" />
                        : (
                          <input
                            type="checkbox"
                            checked={item.ok && item.include}
                            disabled={!item.ok || Boolean(busy)}
                            aria-label={`Include ${item.name}`}
                            onChange={() => updateAttachment(item.id, { include: !item.include })}
                          />
                        )}
                      <FileText size={13} className="ai-attachment-icon" />
                      <div className="ai-attachment-meta">
                        <span className="ai-attachment-name" title={item.name}>{item.name}</span>
                        <span className="ai-hint">{attachmentSummary(item)}</span>
                      </div>
                      <button type="button" className="btn btn-icon btn-xs" aria-label={`Remove ${item.name}`} title="Remove file"
                        disabled={Boolean(busy)} onClick={() => setAttachments((all) => all.filter((a) => a.id !== item.id))}>
                        <X size={11} />
                      </button>
                    </div>
                    {!item.loading && !item.ok && <p className="ai-error" role="alert">{item.error}</p>}
                    {!item.loading && item.ok && (
                      <details className="ai-attachment-preview">
                        <summary>
                          {item.images.length
                            ? `Preview ${item.content ? 'text & ' : ''}${item.images.length} image${item.images.length === 1 ? '' : 's'}`
                            : 'Preview extracted text'}
                        </summary>
                        {item.images.length > 0 && (
                          <div className="ai-attachment-images">
                            {item.images.map((image, index) => (
                              <figure key={`${item.id}-image-${index}`}>
                                <img src={image.data_url} alt={`${image.name} from ${item.name}`} loading="lazy" />
                                <figcaption title={image.name}>
                                  {image.name} · {image.width}×{image.height}
                                </figcaption>
                              </figure>
                            ))}
                          </div>
                        )}
                        {item.images_truncated && (
                          <p className="ai-hint">
                            {item.images.length
                              ? 'More or unsupported images were omitted.'
                              : 'Images in this file could not be included.'}
                          </p>
                        )}
                        {item.content
                          ? <pre>{item.content}</pre>
                          : <p className="ai-hint">No readable text was found in this file.</p>}
                      </details>
                    )}
                  </div>
                ))}
              </div>
            )}
            {tooManyImages && (
              <p className="ai-error" role="alert">
                Selected files contain {includedImages} images; at most {MAX_ATTACHMENT_IMAGES_TOTAL} attached images can be sent.
                Uncheck or remove a file to continue.
              </p>
            )}
            <p className="ai-hint">
              Up to {MAX_ATTACHMENTS} files, {MAX_ATTACHMENT_BYTES / 1024 / 1024} MB each; long documents keep their first{' '}
              {MAX_ATTACHMENT_CHARS.toLocaleString()} characters. Up to {MAX_ATTACHMENT_IMAGES} images per Word or PDF file
              (embedded pictures and scanned pages) are extracted, with at most {MAX_ATTACHMENT_IMAGES_TOTAL} attached images
              sent per request when images are enabled. Content is extracted on the server and sent only to the selected model
              when you analyze.
            </p>

            {links.length > 0 && (
              <>
                <h4>4. Linked pages</h4>
                {links.map((url) => {
                  const value = authFor(url);
                  const source = sourceFor(url);
                  return (
                    <div key={url} className="ai-link">
                      <label className="ai-check" title={url}>
                        <input type="checkbox" checked={!skipped.has(url)} onChange={() => setSkipped(toggle(skipped, url))} />
                        <span className="ai-url">{url}</span>
                      </label>
                      <div className="ai-row">
                        <select className="select" aria-label="Authentication" value={value.type}
                          onChange={(e) => setLinkAuth(url, { type: e.target.value as AuthType })}>
                          <option value="none">No authentication</option>
                          <option value="bearer">Bearer token</option>
                          <option value="basic">User and password</option>
                          <option value="header">Custom header</option>
                          <option value="cookie">Session cookie</option>
                        </select>
                        {value.type === 'basic' && <input className="input" placeholder="User name" autoComplete="off" value={value.username}
                          onChange={(e) => setLinkAuth(url, { username: e.target.value })} />}
                        {value.type === 'header' && <input className="input" placeholder="Header name" value={value.header}
                          onChange={(e) => setLinkAuth(url, { header: e.target.value })} />}
                        {value.type !== 'none' && <input className="input" type="password" autoComplete="off" value={value.secret}
                          placeholder={value.type === 'basic' ? 'Password' : value.type === 'cookie' ? 'Cookie header from your browser' : 'Token'}
                          onChange={(e) => setLinkAuth(url, { secret: e.target.value })} />}
                      </div>
                      {source && (source.ok
                        ? <details><summary className="ai-ok">Fetched {source.content.length.toLocaleString()} characters</summary><pre>{source.content}</pre></details>
                        : <p className="ai-error">{source.error}</p>)}
                    </div>
                  );
                })}
                <div className="ai-row">
                  <label className="ai-check" title={dynamicAvailable ? '' : 'crawl4ai is not installed on the server'}>
                    <input type="checkbox" disabled={!dynamicAvailable} checked={dynamic} onChange={(e) => setDynamic(e.target.checked)} />
                    Render JavaScript pages (crawl4ai)
                  </label>
                  <span className="topbar-spacer" />
                  <button type="button" className="btn btn-xs" disabled={Boolean(busy) || !chosenLinks.length} onClick={runFetch}>
                    {busy === 'fetching' ? 'Fetching…' : 'Fetch'}
                  </button>
                </div>
                <p className="ai-hint">Credentials are used for fetching only and are forgotten when this tab closes.</p>
              </>
            )}
          </div>
          <div className="ai-foot">
            {error && <p className="ai-error" role="alert">{error}</p>}
            <div className="ai-row">
              <span className="ai-hint">
                {endpoint
                  ? `Sends ${[
                      withImages && `${selected.length} screenshot(s)`,
                      include.data && 'data summaries',
                      chosenLinks.length && `${chosenLinks.length} page(s)`,
                      sendableAttachments.length && `${sendableAttachments.length} attached file(s)${withImages && includedImages ? ` with ${includedImages} image(s)` : ''}`,
                      'your description',
                    ].filter(Boolean).join(', ')} to ${endpoint.base_url}. Replaces the session's saved result.`
                  : 'Add an LLM connection to continue.'}
              </span>
              <span className="topbar-spacer" />
              {shown && <button type="button" className="btn" onClick={() => { setError(''); setView('result'); }}>Last result</button>}
              <button type="button" className="btn btn-primary" disabled={Boolean(busy)} onClick={analyze}>
                <Sparkles size={12} /> {busy === 'fetching' ? 'Fetching…' : busy === 'capturing' ? 'Capturing…'
                  : busy === 'attaching' ? 'Extracting…' : 'Analyze'}
              </button>
            </div>
          </div>
        </>
      ) : (
        <>
          <div className="ai-toolbar">
            {!viewOnly && (
              <button type="button" className="btn btn-xs" disabled={Boolean(busy)}
                onClick={() => { setError(''); setNotice(''); setLive(null); setView('compose'); }}>
                <ArrowLeft size={11} /> New analysis
              </button>
            )}
            <span className="ai-hint">
              {busy ? status : live ? 'Incomplete answer' : insight
                ? `${insight.model} · ${new Date(insight.completed_at).toLocaleString()}${followups.length ? ` · ${followups.length} follow-up${followups.length === 1 ? '' : 's'}` : ''}` : ''}
            </span>
            <span className="topbar-spacer" />
            {(busy === 'analyzing' || busy === 'followup') && (
              <button type="button" className="btn btn-xs btn-danger" onClick={stop}><Square size={10} /> Stop</button>
            )}
          </div>
          {sections?.split && (
            <div className="ai-tabs" role="tablist">
              {['Summary', ...shown!.titles].map((title, i) => (
                <button key={i} type="button" role="tab" aria-selected={active === i} className={active === i ? 'active' : ''} onClick={() => setTab(i)}>
                  {title}
                </button>
              ))}
            </div>
          )}
          <div className="ai-body" ref={bodyRef}>
            {error && <p className="ai-error" role="alert">{error}</p>}
            {notice && <p className="ai-hint">{notice}</p>}
            {!shown && !error && <p className="ai-hint">No analysis has been saved for this session yet.</p>}
            {shown?.reasoning && (
              <details className="ai-reasoning"><summary>Reasoning</summary><pre>{shown.reasoning}</pre></details>
            )}
            {sections?.split && active > 0 && shown!.images[active - 1] && (
              <img className="ai-capture" src={shown!.images[active - 1]} alt={`${shown!.titles[active - 1]} capture`} />
            )}
            {sections && (
              <Markdown text={!sections.split ? sections.summary
                : (active ? sections.windows[active - 1] : sections.summary) || (busy ? '…' : '*No comment for this section.*')} />
            )}
            {!live && insight?.truncated && <p className="ai-error">The answer was cut off. Raise Max output tokens and run it again.</p>}
            {!live && insight && (
              <section className="ai-chat" aria-label="Follow-up conversation">
                <div className="ai-chat-head">
                  <h4>Follow-up conversation</h4>
                  {followups.length > 0 && (
                    <span className="ai-hint">
                      {followups.length} {followups.length === 1 ? 'question' : 'questions'}
                    </span>
                  )}
                </div>
                {followups.length === 0 && !followLive && (
                  <p className="ai-hint">Ask a follow-up question below to dig deeper into this answer.</p>
                )}
                {followups.map((turn, index) => (
                  <div key={`${turn.requested_at}-${index}`} className="ai-turn">
                    <div className="ai-msg ai-msg-user">
                      <div className="ai-msg-role">You</div>
                      <Markdown text={turn.question} />
                    </div>
                    <div className="ai-msg ai-msg-ai">
                      <div className="ai-msg-head">
                        <span className="ai-msg-role">AI</span>
                        <span className="ai-hint">{turn.model} · {new Date(turn.completed_at).toLocaleString()}</span>
                        <span className="topbar-spacer" />
                        <button type="button" className="btn btn-xs" title="Copy answer"
                          onClick={() => copyText(`followup-${index}`, turn.content)}>
                          <Copy size={10} /> {copied === `followup-${index}` ? 'Copied' : 'Copy'}
                        </button>
                      </div>
                      {turn.reasoning && (
                        <details className="ai-reasoning"><summary>Reasoning</summary><pre>{turn.reasoning}</pre></details>
                      )}
                      <Markdown text={turn.content} />
                      {turn.truncated && (
                        <p className="ai-error">The answer was cut off at the output limit. Raise Max output tokens and ask again.</p>
                      )}
                    </div>
                  </div>
                ))}
                {followLive && (
                  <div className="ai-turn">
                    <div className="ai-msg ai-msg-user">
                      <div className="ai-msg-role">You</div>
                      <Markdown text={followLive.question} />
                    </div>
                    <div className="ai-msg ai-msg-ai">
                      <div className="ai-msg-head">
                        <span className="ai-msg-role">AI</span>
                        {busy === 'followup' && <Loader2 size={12} className="ai-spin" aria-label="Waiting for the model" />}
                      </div>
                      {followLive.reasoning && (
                        <details className="ai-reasoning"><summary>Reasoning</summary><pre>{followLive.reasoning}</pre></details>
                      )}
                      {followLive.content
                        ? <Markdown text={followLive.content} />
                        : <p className="ai-hint">{status || 'Waiting for the model…'}</p>}
                    </div>
                  </div>
                )}
              </section>
            )}
          </div>
          {!live && insight && !viewOnly && (
            <div className="ai-follow">
              <textarea
                className="input ai-follow-input"
                rows={2}
                maxLength={20000}
                aria-label="Follow-up question"
                placeholder={endpoint ? 'Ask a follow-up about this analysis…' : 'Add an LLM connection to ask follow-ups…'}
                value={followText}
                disabled={Boolean(busy)}
                onChange={(e) => setFollowText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    void askFollowUp();
                  }
                }}
              />
              <div className="ai-follow-bar">
                <span className="ai-hint">Enter to send · Shift+Enter for a new line</span>
                <span className="topbar-spacer" />
                <button type="button" className="btn btn-primary" disabled={Boolean(busy) || !followText.trim()} onClick={askFollowUp}>
                  {busy === 'followup' ? <Loader2 size={12} className="ai-spin" /> : <Send size={12} />}
                  {busy === 'followup' ? 'Waiting…' : 'Ask'}
                </button>
              </div>
            </div>
          )}
          {shown && (
            <div className="ai-foot ai-row">
              <button type="button" className="btn btn-xs" disabled={!shown.content} onClick={() => copy('response')}>
                <Copy size={11} /> {copied === 'response' ? 'Copied' : 'Copy response'}
              </button>
              <button type="button" className="btn btn-xs" disabled={!shown.reasoning} title={shown.reasoning ? '' : 'The model returned no reasoning'}
                onClick={() => copy('reasoning')}>
                <Copy size={11} /> {copied === 'reasoning' ? 'Copied' : 'Copy reasoning'}
              </button>
              <span className="topbar-spacer" />
              <button type="button" className="btn btn-primary" disabled={Boolean(live) || !insight}
                title="Download the analysis and conversation as an HTML report"
                onClick={() => downloadInsightReport(session.name, insight!)}>
                <Download size={12} /> AI Insight Report
              </button>
            </div>
          )}
        </>
      )}

      {open && dialogOpen && !viewOnly && (
        <EndpointDialog
          endpoints={endpoints}
          selectedId={endpointId}
          canManage={!session.share_permission}
          onSaved={(saved) => {
            setEndpoints((all) => (all.some((e) => e.id === saved.id) ? all.map((e) => (e.id === saved.id ? saved : e)) : [...all, saved]));
            setEndpointId(saved.id);
            rememberEndpoint(saved.id);
            setDialogOpen(false);
          }}
          onDeleted={(id) => {
            const rest = endpoints.filter((e) => e.id !== id);
            setEndpoints(rest);
            if (id === endpointId) setEndpointId(rest[0]?.id ?? '');
          }}
          onClose={() => setDialogOpen(false)}
        />
      )}
    </aside>
  );
}
