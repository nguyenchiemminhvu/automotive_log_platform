import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Cpu,
  FileSpreadsheet,
  FolderUp,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../api';
import type {
  BinaryRule,
  ObservedSomeIpMessage,
  SomeIpLayoutDetail,
  SomeIpLayoutField,
  SomeIpLayoutKind,
  SomeIpLayoutSummary,
  SomeIpSourceSummary,
  WindowState,
} from '../types';

const MAX_SELECTED_FIELDS = 512;

const MSG_TYPE_NAMES: Record<number, string> = {
  0x00: 'REQUEST',
  0x01: 'REQUEST_NO_RETURN',
  0x02: 'NOTIFICATION',
  0x80: 'RESPONSE',
  0x81: 'ERROR',
};

function fmtHex16(n?: number | null): string {
  if (n == null || !Number.isFinite(n)) return '';
  return `0x${n.toString(16).toUpperCase().padStart(4, '0')}`;
}

function fmtHexOffset(n: number): string {
  return `0x${n.toString(16).toUpperCase().padStart(3, '0')}`;
}

function parseHexOrDec(raw: string, max: number): number | undefined {
  const s = raw.trim();
  if (!s) return undefined;
  let num: number;
  if (/^0x[0-9a-f]+$/i.test(s)) num = parseInt(s.slice(2), 16);
  else if (/^[0-9]+$/.test(s)) num = parseInt(s, 10);
  else if (/^[0-9a-f]+$/i.test(s)) num = parseInt(s, 16);
  else return undefined;
  return Number.isInteger(num) && num >= 0 && num <= max ? num : undefined;
}

function inferWindowIds(win: WindowState) {
  let serviceId = '';
  let methodId = '';
  for (const r of win.fieldRules) {
    if (r.condition?.mode !== 'require' || r.condition.operator !== 'eq') continue;
    const key = (r.source_label || r.field_name).toLowerCase();
    if (!serviceId && key === 'service_id') {
      serviceId = fmtHex16(parseHexOrDec(r.condition.value, 0xffff));
    }
    if (!methodId && (key === 'method_id' || key === 'event_id')) {
      methodId = fmtHex16(parseHexOrDec(r.condition.value, 0xffff));
    }
  }
  if (!serviceId || !methodId) {
    for (const c of win.criteria) {
      if (c.operator === 'not_contains') continue;
      if (!serviceId) {
        const m = c.text.match(/service_id["'\s:=]+(0x[0-9a-f]{1,4})/i);
        if (m) serviceId = fmtHex16(parseInt(m[1], 16));
      }
      if (!methodId) {
        const m = c.text.match(/(?:method_id|event_id)["'\s:=]+(0x[0-9a-f]{1,4})/i);
        if (m) methodId = fmtHex16(parseInt(m[1], 16));
      }
    }
  }
  return { serviceId, methodId };
}

function fieldKey(f: { offset: number; type: string; endian: string; field_name: string }) {
  return `${f.offset}:${f.type}:${f.endian}:${f.field_name}`;
}

interface Props {
  sessionId: string;
  win: WindowState;
  fileFormat?: string;
  readOnly?: boolean;
  onApply: (patch: Partial<WindowState>) => void;
  onClose: () => void;
}

export const SomeIpLayoutModal: React.FC<Props> = ({
  sessionId,
  win,
  fileFormat,
  readOnly,
  onApply,
  onClose,
}) => {
  const initial = useMemo(() => inferWindowIds(win), [win]);
  const [serviceInput, setServiceInput] = useState(initial.serviceId);
  const [methodInput, setMethodInput] = useState(initial.methodId);
  const [versionInput, setVersionInput] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [kindFilter, setKindFilter] = useState<'' | SomeIpLayoutKind>('');
  const [fieldQuery, setFieldQuery] = useState('');

  const [layouts, setLayouts] = useState<SomeIpLayoutSummary[]>([]);
  const [sources, setSources] = useState<SomeIpSourceSummary[]>([]);
  const [observed, setObserved] = useState<ObservedSomeIpMessage[]>([]);
  const [loadingList, setLoadingList] = useState(false);

  const [selectedId, setSelectedId] = useState<string>(win.someip?.layout_id || '');
  const [detail, setDetail] = useState<SomeIpLayoutDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [selectedFields, setSelectedFields] = useState<Set<string>>(new Set());

  const [importing, setImporting] = useState(false);
  const [importStatus, setImportStatus] = useState('');
  const [error, setError] = useState('');

  const arxmlRef = useRef<HTMLInputElement>(null);
  const wiresharkRef = useRef<HTMLInputElement>(null);
  const csvRef = useRef<HTMLInputElement>(null);

  const loadCatalog = useCallback(async (preferredId?: string) => {
    if (!sessionId) return;
    setLoadingList(true);
    try {
      const res = await api.listSomeIpLayouts(sessionId);
      setLayouts(res.layouts);
      setSources(res.sources);
      if (preferredId) {
        setSelectedId(preferredId);
      } else if (!selectedId && res.layouts.length > 0) {
        setSelectedId(res.layouts[0].id);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingList(false);
    }
  }, [sessionId, selectedId]);

  useEffect(() => {
    loadCatalog();
  }, [sessionId]);

  useEffect(() => {
    if (!win.fileId || fileFormat !== 'PCAP') {
      setObserved([]);
      return;
    }
    let active = true;
    api
      .listFileSomeIpMessages(win.fileId)
      .then((res) => {
        if (active) setObserved(res.messages);
      })
      .catch(() => {
        if (active) setObserved([]);
      });
    return () => {
      active = false;
    };
  }, [win.fileId, fileFormat]);

  const parsedSvc = parseHexOrDec(serviceInput, 0xffff);
  const parsedMth = parseHexOrDec(methodInput, 0xffff);
  const parsedVer = parseHexOrDec(versionInput, 0xff);

  const filteredLayouts = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return layouts.filter((item) => {
      if (kindFilter && item.kind !== kindFilter) return false;
      if (parsedSvc != null && item.service_id != null && item.service_id !== parsedSvc) return false;
      if (parsedMth != null && item.method_id != null && item.method_id !== parsedMth) return false;
      if (parsedVer != null && item.interface_version != null && item.interface_version !== parsedVer) return false;
      if (q) {
        const hay = `${fmtHex16(item.service_id)} ${fmtHex16(item.method_id)} ${item.service} ${item.method} ${item.source} ${item.kind}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [layouts, kindFilter, parsedSvc, parsedMth, parsedVer, searchQuery]);

  // Keep selectedId pointing to a visible layout when filters narrow the list
  useEffect(() => {
    if (filteredLayouts.length === 0) {
      if (selectedId && !layouts.some((l) => l.id === selectedId)) {
        setSelectedId('');
        setDetail(null);
      }
      return;
    }
    if (!selectedId || !filteredLayouts.some((l) => l.id === selectedId)) {
      setSelectedId(filteredLayouts[0].id);
    }
  }, [filteredLayouts, layouts, selectedId]);

  useEffect(() => {
    if (!selectedId || !sessionId) {
      setDetail(null);
      return;
    }
    let active = true;
    setLoadingDetail(true);
    api
      .getSomeIpLayout(sessionId, selectedId)
      .then((res) => {
        if (!active) return;
        setDetail(res);
        // Pre-select fields that already exist in win.binaryRules
        const existingKeys = new Set(win.binaryRules.map((b) => fieldKey(b)));
        const existingByPos = new Set(win.binaryRules.map((b) => `${b.offset}:${b.type}:${b.endian}`));
        const pre = new Set<string>();
        for (const f of res.fields) {
          const k = fieldKey(f);
          if (existingKeys.has(k) || existingByPos.has(`${f.offset}:${f.type}:${f.endian}`)) {
            pre.add(k);
          }
        }
        setSelectedFields(pre);
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (active) setLoadingDetail(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId, sessionId]);

  const observedVersionsByPair = useMemo(() => {
    const map = new Map<string, Set<number>>();
    for (const msg of observed) {
      if (msg.interface_version == null) continue;
      const key = `${msg.service_id}:${msg.method_id}`;
      const set = map.get(key) ?? new Set<number>();
      set.add(msg.interface_version);
      map.set(key, set);
    }
    return map;
  }, [observed]);

  const versionMismatch = useMemo(() => {
    if (!detail || detail.service_id == null || detail.method_id == null || detail.interface_version == null) {
      return null;
    }
    const seen = observedVersionsByPair.get(`${detail.service_id}:${detail.method_id}`);
    if (!seen || seen.size === 0 || seen.has(detail.interface_version)) return null;
    return Array.from(seen).sort((a, b) => a - b);
  }, [detail, observedVersionsByPair]);

  const visibleFields = useMemo(() => {
    if (!detail) return [];
    const q = fieldQuery.trim().toLowerCase();
    if (!q) return detail.fields;
    return detail.fields.filter((f) => {
      const hay = `${f.path} ${f.field_name} ${f.type} ${f.offset} ${fmtHexOffset(f.offset)}`.toLowerCase();
      return hay.includes(q);
    });
  }, [detail, fieldQuery]);

  const handleImport = async (kind: SomeIpLayoutKind, fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    let files = Array.from(fileList);
    if (kind === 'arxml') {
      files = files.filter((f) => f.name.toLowerCase().endsWith('.arxml'));
      if (files.length === 0) {
        setError('No .arxml files found in the selected folder.');
        return;
      }
    } else if (kind === 'wireshark') {
      const someipOnly = files.filter((f) => f.name.startsWith('SOMEIP_'));
      if (someipOnly.length > 0) files = someipOnly;
    }
    setImporting(true);
    setError('');
    setImportStatus(`Preparing ${files.length} file${files.length === 1 ? '' : 's'}…`);
    try {
      const res = await api.importSomeIpLayouts(sessionId, kind, files, setImportStatus);
      setImportStatus(`Imported ${res.imported} layout${res.imported === 1 ? '' : 's'}.`);
      const preferred = kind === 'csv' && res.layouts.length === 1 ? res.layouts[0].id : undefined;
      if (kind === 'csv' && res.layouts.length === 1) {
        const csvLayout = res.layouts[0];
        if (csvLayout.service_id != null && !serviceInput) setServiceInput(fmtHex16(csvLayout.service_id));
        if (csvLayout.method_id != null && !methodInput) setMethodInput(fmtHex16(csvLayout.method_id));
      }
      await loadCatalog(preferred);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
      setImportStatus('');
    } finally {
      setImporting(false);
    }
  };

  const handleDeleteSource = async (src: SomeIpSourceSummary) => {
    setError('');
    try {
      await api.deleteSomeIpLayouts(sessionId, { kind: src.kind, source: src.source });
      await loadCatalog();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const toggleField = (f: SomeIpLayoutField) => {
    const key = fieldKey(f);
    setSelectedFields((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const selectAllVisible = () => {
    setSelectedFields((prev) => {
      const next = new Set(prev);
      for (const f of visibleFields) next.add(fieldKey(f));
      return next;
    });
  };

  const clearSelection = () => setSelectedFields(new Set());

  const handleApply = () => {
    if (!detail) return;
    const chosen = detail.fields.filter((f) => selectedFields.has(fieldKey(f)));
    if (chosen.length === 0) {
      setError('Select at least one payload field to extract.');
      return;
    }
    if (chosen.length > MAX_SELECTED_FIELDS) {
      setError(`Select at most ${MAX_SELECTED_FIELDS} payload fields.`);
      return;
    }
    // Preserve scale and condition for rules already configured on the window
    const existingByKey = new Map<string, BinaryRule>();
    for (const b of win.binaryRules) {
      existingByKey.set(fieldKey(b), b);
      existingByKey.set(`${b.offset}:${b.type}:${b.endian}`, b);
    }
    const nextBinary: BinaryRule[] = chosen.map((f) => {
      const prev = existingByKey.get(fieldKey(f)) ?? existingByKey.get(`${f.offset}:${f.type}:${f.endian}`);
      return {
        id: prev?.id ?? crypto.randomUUID(),
        field_name: f.field_name,
        offset: f.offset,
        type: f.type,
        endian: f.endian,
        scale: prev?.scale ?? 1,
        ...(f.values ? { values: f.values } : {}),
        path: f.path,
        ...(prev?.condition ? { condition: prev.condition } : {}),
      };
    });

    onApply({ binaryRules: nextBinary, someip: { layout_id: detail.id } });
    onClose();
  };

  const folderAttrs = { webkitdirectory: '', directory: '' } as React.InputHTMLAttributes<HTMLInputElement>;

  return (
    <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal someip-modal" role="dialog" aria-modal="true" aria-label="SOME/IP Payload Layout">
        <div className="modal-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Cpu size={15} />
            <span>SOME/IP Payload Layout</span>
            <span style={{ fontSize: 11, fontWeight: 400, color: 'var(--muted)' }}>
              ARXML folder · Wireshark SOME/IP DB · CSV offset table
            </span>
          </div>
          <button type="button" className="btn btn-xs btn-icon" onClick={onClose} aria-label="Close">
            <X size={13} />
          </button>
        </div>

        <div className="modal-body" style={{ gap: 8 }}>
          {/* Hidden file inputs for Plans A, B, C */}
          <input
            ref={arxmlRef}
            type="file"
            multiple
            style={{ display: 'none' }}
            {...folderAttrs}
            onChange={(e) => {
              handleImport('arxml', e.target.files);
              e.target.value = '';
            }}
          />
          <input
            ref={wiresharkRef}
            type="file"
            multiple
            style={{ display: 'none' }}
            {...folderAttrs}
            onChange={(e) => {
              handleImport('wireshark', e.target.files);
              e.target.value = '';
            }}
          />
          <input
            ref={csvRef}
            type="file"
            accept=".csv,text/csv"
            style={{ display: 'none' }}
            onChange={(e) => {
              handleImport('csv', e.target.files);
              e.target.value = '';
            }}
          />

          {/* Import strip */}
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-xs"
              disabled={importing || readOnly}
              onClick={() => arxmlRef.current?.click()}
              title="Upload a folder of .arxml files and combine them into SOME/IP payload layouts"
            >
              <FolderUp size={12} /> Import ARXML folder
            </button>
            <button
              type="button"
              className="btn btn-xs"
              disabled={importing || readOnly}
              onClick={() => wiresharkRef.current?.click()}
              title="Upload a Wireshark SOME/IP config folder (SOMEIP_* files)"
            >
              <FolderUp size={12} /> Import Wireshark SOME/IP folder
            </button>
            <button
              type="button"
              className="btn btn-xs"
              disabled={importing || readOnly}
              onClick={() => csvRef.current?.click()}
              title="Attach a CSV offset table (field_name, data type, offset)"
            >
              <FileSpreadsheet size={12} /> Attach CSV table
            </button>
            {importStatus && <span style={{ fontSize: 11, color: 'var(--muted)' }}>{importStatus}</span>}
          </div>

          {error && (
            <div className="pill pill-danger" style={{ whiteSpace: 'normal', alignSelf: 'stretch' }}>
              {error}
            </div>
          )}

          {/* Imported sources in session */}
          {sources.length > 0 && (
            <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={{ fontSize: 11, color: 'var(--muted)' }}>Loaded:</span>
              {sources.map((src) => (
                <span key={`${src.kind}:${src.source}`} className="pill">
                  <strong>{src.kind.toUpperCase()}</strong> {src.source} ({src.count})
                  {!readOnly && (
                    <Trash2
                      size={10}
                      style={{ cursor: 'pointer', marginLeft: 2 }}
                      onClick={() => handleDeleteSource(src)}
                    />
                  )}
                </span>
              ))}
            </div>
          )}

          {/* Detected PCAP messages quick-filter */}
          {observed.length > 0 && (
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={{ fontSize: 11, color: 'var(--muted)' }}>In PCAP:</span>
              {observed.slice(0, 12).map((msg) => {
                const active = parsedSvc === msg.service_id && parsedMth === msg.method_id;
                const hasLayout = layouts.some(
                  (l) => l.service_id === msg.service_id && l.method_id === msg.method_id,
                );
                return (
                  <button
                    key={`${msg.service_id}:${msg.method_id}:${msg.interface_version}:${msg.message_type}`}
                    type="button"
                    className={`chip ${active ? 'selected' : ''}`}
                    onClick={() => {
                      if (active) {
                        setServiceInput('');
                        setMethodInput('');
                        setVersionInput('');
                      } else {
                        setServiceInput(fmtHex16(msg.service_id));
                        setMethodInput(fmtHex16(msg.method_id));
                        setVersionInput('');
                      }
                    }}
                    title={`${fmtHex16(msg.service_id)} / ${fmtHex16(msg.method_id)} ${msg.interface_version != null ? `v${msg.interface_version} ` : ''}${msg.message_type_name} · ${msg.count} packets`}
                  >
                    <span>{fmtHex16(msg.service_id)}/{fmtHex16(msg.method_id)}</span>
                    {msg.interface_version != null && <span style={{ opacity: 0.75 }}>v{msg.interface_version}</span>}
                    <span className="chip-sample">{msg.count}{hasLayout ? ' · layout' : ''}</span>
                  </button>
                );
              })}
            </div>
          )}

          {/* Filter controls */}
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)' }}>Service ID</span>
              <input
                className="input input-mono"
                style={{ width: 82, height: 24 }}
                placeholder="0x4B2D"
                value={serviceInput}
                onChange={(e) => setServiceInput(e.target.value)}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)' }}>Method ID</span>
              <input
                className="input input-mono"
                style={{ width: 82, height: 24 }}
                placeholder="0x8C37"
                value={methodInput}
                onChange={(e) => setMethodInput(e.target.value)}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
              <span style={{ color: 'var(--muted)' }}>Version</span>
              <input
                className="input input-mono"
                style={{ width: 52, height: 24 }}
                placeholder="Any"
                value={versionInput}
                onChange={(e) => setVersionInput(e.target.value)}
              />
            </label>
            <select
              className="select"
              style={{ height: 24 }}
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value as '' | SomeIpLayoutKind)}
            >
              <option value="">All sources</option>
              <option value="arxml">ARXML</option>
              <option value="wireshark">Wireshark DB</option>
              <option value="csv">CSV table</option>
            </select>
            <div style={{ position: 'relative', flex: 1, minWidth: 150 }}>
              <Search size={11} style={{ position: 'absolute', left: 7, top: 6.5, color: 'var(--muted)' }} />
              <input
                className="input"
                style={{ width: '100%', height: 24, paddingLeft: 24 }}
                placeholder="Search service, method, source…"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>
            {(serviceInput || methodInput || versionInput || searchQuery || kindFilter) && (
              <button
                type="button"
                className="btn btn-xs"
                onClick={() => {
                  setServiceInput('');
                  setMethodInput('');
                  setVersionInput('');
                  setSearchQuery('');
                  setKindFilter('');
                }}
              >
                Reset
              </button>
            )}
          </div>

          {/* Split-pane catalog + field picker */}
          <div className="someip-grid">
            <div className="someip-pane">
              <div className="someip-pane-head">
                <span>Layouts ({filteredLayouts.length})</span>
                {loadingList && <span style={{ color: 'var(--muted)' }}>Loading…</span>}
              </div>
              <div className="someip-list">
                {filteredLayouts.length === 0 ? (
                  <div style={{ padding: 14, color: 'var(--muted)', fontSize: 11.5 }}>
                    {layouts.length === 0
                      ? 'Import an ARXML folder, Wireshark SOME/IP folder, or CSV offset table above.'
                      : 'No layouts match the current Service ID / Method ID / search filter.'}
                  </div>
                ) : (
                  filteredLayouts.slice(0, 400).map((item) => {
                    const active = item.id === selectedId;
                    const seenVers = item.service_id != null && item.method_id != null
                      ? observedVersionsByPair.get(`${item.service_id}:${item.method_id}`)
                      : undefined;
                    const verDiff = seenVers && item.interface_version != null && !seenVers.has(item.interface_version);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`someip-item ${active ? 'active' : ''}`}
                        onClick={() => setSelectedId(item.id)}
                      >
                        <div style={{ display: 'flex', alignItems: 'center', gap: 5, justifyContent: 'space-between' }}>
                          <span className="input-mono" style={{ fontWeight: 600, fontSize: 11 }}>
                            {item.service_id != null ? fmtHex16(item.service_id) : 'CSV'}
                            {item.method_id != null ? ` / ${fmtHex16(item.method_id)}` : ''}
                            {item.interface_version != null ? ` v${item.interface_version}` : ''}
                          </span>
                          <span className="pill" style={{ fontSize: 9.5, padding: '0 5px' }}>
                            {item.kind} · {item.field_count}
                          </span>
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {[item.service, item.method].filter(Boolean).join('.') || item.source}
                        </div>
                        <div style={{ display: 'flex', gap: 6, fontSize: 10, color: 'var(--muted)' }}>
                          {item.message_type != null && (
                            <span>{MSG_TYPE_NAMES[item.message_type] || `0x${item.message_type.toString(16)}`}</span>
                          )}
                          {verDiff && (
                            <span style={{ color: 'var(--warn)' }}>
                              PCAP uses v{Array.from(seenVers).join('/')}
                            </span>
                          )}
                          {item.warning && <span style={{ color: 'var(--warn)' }}>partial</span>}
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
            </div>

            <div className="someip-pane">
              <div className="someip-pane-head">
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {detail
                    ? `${[detail.service, detail.method].filter(Boolean).join('.') || detail.source} (${selectedFields.size}/${detail.fields.length} selected)`
                    : 'Payload fields'}
                </span>
                {detail && (
                  <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                    <input
                      className="input"
                      style={{ height: 22, width: 150 }}
                      placeholder="Filter fields…"
                      value={fieldQuery}
                      onChange={(e) => setFieldQuery(e.target.value)}
                    />
                    <button type="button" className="btn btn-xs" onClick={selectAllVisible}>
                      Select visible
                    </button>
                    <button type="button" className="btn btn-xs" onClick={clearSelection}>
                      Clear
                    </button>
                  </div>
                )}
              </div>

              {versionMismatch && (
                <div className="someip-warn">
                  <AlertTriangle size={12} />
                  <span>
                    Selected layout is interface v{detail?.interface_version}, but this PCAP contains v{versionMismatch.join(', v')} for {fmtHex16(detail?.service_id)}/{fmtHex16(detail?.method_id)}. Byte offsets may differ across versions.
                  </span>
                </div>
              )}

              {detail?.warning && (
                <div className="someip-warn">
                  <AlertTriangle size={12} />
                  <span>{detail.warning}</span>
                </div>
              )}

              <div className="someip-fields">
                {loadingDetail ? (
                  <div style={{ padding: 14, color: 'var(--muted)', fontSize: 11.5 }}>Loading fields…</div>
                ) : !detail ? (
                  <div style={{ padding: 14, color: 'var(--muted)', fontSize: 11.5 }}>
                    Select a layout on the left to pick payload fields.
                  </div>
                ) : visibleFields.length === 0 ? (
                  <div style={{ padding: 14, color: 'var(--muted)', fontSize: 11.5 }}>
                    {detail.fields.length === 0 ? 'No fixed-offset numeric fields in this layout.' : 'No fields match your filter.'}
                  </div>
                ) : (
                  <table className="someip-table">
                    <thead>
                      <tr>
                        <th style={{ width: 26 }} />
                        <th>Field</th>
                        <th style={{ width: 58 }}>Type</th>
                        <th style={{ width: 96 }}>Offset</th>
                        <th style={{ width: 52 }}>Endian</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleFields.map((f) => {
                        const key = fieldKey(f);
                        const checked = selectedFields.has(key);
                        const enumCount = f.values ? Object.keys(f.values).length : 0;
                        const enumPreview = f.values
                          ? Object.entries(f.values).slice(0, 6).map(([k, v]) => `${k}=${v}`).join(', ')
                          : '';
                        return (
                          <tr
                            key={key}
                            className={checked ? 'selected' : ''}
                            onClick={() => toggleField(f)}
                            style={{ cursor: 'pointer' }}
                          >
                            <td>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleField(f)}
                                onClick={(e) => e.stopPropagation()}
                              />
                            </td>
                            <td>
                              <div style={{ fontWeight: 500 }}>{f.field_name}</div>
                              {f.path !== f.field_name && (
                                <div style={{ fontSize: 10, color: 'var(--muted)', wordBreak: 'break-all' }}>{f.path}</div>
                              )}
                              {enumCount > 0 && (
                                <div style={{ fontSize: 10, color: 'var(--accent)' }} title={enumPreview}>
                                  enum ({enumCount}): {enumPreview}{enumCount > 6 ? '…' : ''}
                                </div>
                              )}
                            </td>
                            <td className="input-mono">{f.type}</td>
                            <td className="input-mono">{f.offset} ({fmtHexOffset(f.offset)})</td>
                            <td className="input-mono">{f.endian}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>

          {/* Footer */}
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', paddingTop: 4 }}>
            <span style={{ fontSize: 11.5, color: 'var(--muted)' }}>
              Layouts only define payload fields. Use Guided or Regex to filter packets.
            </span>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <button type="button" className="btn btn-xs" onClick={onClose}>
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-primary btn-xs"
                disabled={!detail || selectedFields.size === 0 || selectedFields.size > MAX_SELECTED_FIELDS}
                onClick={handleApply}
              >
                Apply {selectedFields.size} field{selectedFields.size === 1 ? '' : 's'}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
