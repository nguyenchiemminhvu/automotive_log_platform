import type {
  AnalysisResult,
  AuditRecord,
  CandidateRule,
  ChartPin,
  CompareResult,
  ConfigSnapshot,
  ConfigSnapshotSummary,
  FileRecord,
  FlatRow,
  JobRecord,
  MatcherConfig,
  ObservedSomeIpMessage,
  ProfileRecord,
  SessionDetail,
  SessionSummary,
  SomeIpLayoutDetail,
  SomeIpLayoutKind,
  SomeIpLayoutSummary,
  SomeIpSourceSummary,
  SatelliteColumnMap,
  SatelliteResponse,
  TemplateItem,
  WorkspaceConfig,
  WorkspaceLayout,
} from './types';

export const API_BASE = import.meta.env.VITE_API_BASE || '/api';

// Share token for the session opened via a share link. Sent on every request
// so the server can enforce view-only vs collaborate permissions; local users
// never set it.
let shareToken: string | undefined;
export function setShareToken(token: string | undefined) {
  shareToken = token || undefined;
}

export function shareHeaders(): Record<string, string> {
  return shareToken ? { 'X-Share-Token': shareToken } : {};
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init?.body && typeof init.body === 'string' ? { 'Content-Type': 'application/json' } : {}),
      ...shareHeaders(),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data);
    } catch {
      const txt = await res.text().catch(() => '');
      if (txt) detail = txt;
    }
    throw new Error(detail);
  }
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) return (await res.json()) as T;
  return (await res.text()) as unknown as T;
}

export const api = {
  health: () =>
    request<{
      status: string;
      retention_days: number;
      memory_kb: number;
      active_jobs: number;
      sessions: number;
    }>('/health'),

  templates: () => request<TemplateItem[]>('/templates'),

  listSessions: () => request<SessionSummary[]>('/sessions?names_only=true'),
  createSession: (name: string, description = '') =>
    request<SessionDetail>('/sessions', {
      method: 'POST',
      body: JSON.stringify({ name, description }),
    }),
  getSession: (sid: string) => request<SessionDetail>(`/sessions/${sid}`),
  patchSession: (
    sid: string,
    patch: { name?: string; description?: string; layout?: WorkspaceLayout },
  ) =>
    request<SessionDetail>(`/sessions/${sid}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  deleteSession: (sid: string) =>
    request<{ deleted: boolean }>(`/sessions/${sid}`, { method: 'DELETE' }),
  exportSessionConfig: (sid: string) =>
    request<WorkspaceConfig>(`/sessions/${sid}/export-config`),
  importSessionConfig: (sid: string, payload: { layout?: WorkspaceLayout; patterns?: unknown[] }) =>
    request<SessionDetail>(`/sessions/${sid}/import-config`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listConfigSnapshots: () =>
    request<ConfigSnapshotSummary[]>(`/config-snapshots`),
  createConfigSnapshot: (
    payload: { name?: string; source_session_id?: string; layout?: WorkspaceLayout; patterns?: unknown[] },
  ) =>
    request<ConfigSnapshot>(`/config-snapshots`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getConfigSnapshot: (snapshotId: string) =>
    request<ConfigSnapshot>(`/config-snapshots/${encodeURIComponent(snapshotId)}`),
  updateConfigSnapshot: (
    snapshotId: string,
    payload: { name?: string; layout?: WorkspaceLayout; patterns?: unknown[] },
  ) =>
    request<ConfigSnapshot>(`/config-snapshots/${encodeURIComponent(snapshotId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteConfigSnapshot: (snapshotId: string) =>
    request<{ deleted: boolean }>(`/config-snapshots/${encodeURIComponent(snapshotId)}`, {
      method: 'DELETE',
    }),
  loadConfigSnapshot: (sid: string, snapshotId: string) =>
    request<SessionDetail>(`/sessions/${sid}/config-snapshots/${encodeURIComponent(snapshotId)}/load`, {
      method: 'POST',
    }),

  async uploadFileChunked(
    sid: string,
    file: File,
    formatOverride: string | undefined,
    onProgress: (loaded: number, total: number) => void,
  ): Promise<{ file_id: string; job_id: string; format: string; status: string }> {
    const start = await request<{ upload_id: string; chunk_size: number }>(
      `/sessions/${sid}/uploads/start`,
      {
        method: 'POST',
        body: JSON.stringify({
          name: file.name,
          size_bytes: file.size,
          format: formatOverride || null,
        }),
      },
    );
    const chunkSize = Math.max(256 * 1024, start.chunk_size || 4 * 1024 * 1024);
    let offset = 0;
    const total = Math.max(1, file.size);
    while (offset < file.size || file.size === 0) {
      const slice = file.slice(offset, offset + chunkSize);
      const res = await fetch(`${API_BASE}/uploads/${start.upload_id}/chunk?offset=${offset}`, {
        method: 'PUT',
        body: slice,
        headers: { 'Content-Type': 'application/octet-stream' },
      });
      if (!res.ok) throw new Error(await res.text());
      offset += slice.size;
      onProgress(Math.min(offset, file.size), total);
      if (file.size === 0) break;
    }
    return request(`/uploads/${start.upload_id}/complete`, {
      method: 'POST',
      body: JSON.stringify({ format_override: formatOverride || null, sync: false }),
    });
  },

  getFile: (fid: string) => request<FileRecord>(`/files/${fid}`),
  overrideFileFormat: (fid: string, format: string) =>
    request<{ file: FileRecord; job_id: string }>(`/files/${fid}`, {
      method: 'PATCH',
      body: JSON.stringify({ format, sync: false }),
    }),
  deleteFile: (fid: string) => request<{ deleted: boolean }>(`/files/${fid}`, { method: 'DELETE' }),
  sampleFile: (fid: string, limit = 40) =>
    request<{ file: FileRecord; lines: Array<{ line: number; text: string }>; candidates: CandidateRule[] }>(
      `/files/${fid}/sample?limit=${limit}`,
    ),

  listFileSomeIpMessages: (fid: string, limit = 25000) =>
    request<{ file_id: string; messages: ObservedSomeIpMessage[] }>(
      `/files/${fid}/someip-messages?limit=${limit}`,
    ),

  listSomeIpLayouts: (
    sid: string,
    params?: { service_id?: string; method_id?: string; kind?: string; source?: string; q?: string },
  ) => {
    const qs = new URLSearchParams();
    if (params?.service_id) qs.set('service_id', params.service_id);
    if (params?.method_id) qs.set('method_id', params.method_id);
    if (params?.kind) qs.set('kind', params.kind);
    if (params?.source) qs.set('source', params.source);
    if (params?.q) qs.set('q', params.q);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<{ layouts: SomeIpLayoutSummary[]; sources: SomeIpSourceSummary[] }>(
      `/sessions/${sid}/someip-layouts${suffix}`,
    );
  },

  getSomeIpLayout: (sid: string, layoutId: string) =>
    request<SomeIpLayoutDetail>(`/sessions/${sid}/someip-layouts/${encodeURIComponent(layoutId)}`),

  deleteSomeIpLayouts: (
    sid: string,
    params?: { layout_id?: string; source?: string; kind?: string },
  ) => {
    const qs = new URLSearchParams();
    if (params?.layout_id) qs.set('layout_id', params.layout_id);
    if (params?.source) qs.set('source', params.source);
    if (params?.kind) qs.set('kind', params.kind);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<{ deleted: number; sources: SomeIpSourceSummary[] }>(
      `/sessions/${sid}/someip-layouts${suffix}`,
      { method: 'DELETE' },
    );
  },

  async importSomeIpLayouts(
    sid: string,
    kind: SomeIpLayoutKind,
    files: File[],
    onProgress?: (status: string) => void,
  ): Promise<{ imported: number; layouts: SomeIpLayoutSummary[]; sources: SomeIpSourceSummary[] }> {
    const maxBatchBytes = 24 * 1024 * 1024;
    const maxBatchFiles = 250;
    const batches: File[][] = [];
    let current: File[] = [];
    let currentBytes = 0;
    for (const file of files) {
      if (current.length > 0 && (current.length >= maxBatchFiles || currentBytes + file.size > maxBatchBytes)) {
        batches.push(current);
        current = [];
        currentBytes = 0;
      }
      current.push(file);
      currentBytes += file.size;
    }
    if (current.length > 0) batches.push(current);
    if (batches.length === 0) throw new Error('Select at least one definition file.');

    const useStaged = batches.length > 1;
    let batchId: string | undefined;
    for (let i = 0; i < batches.length; i += 1) {
      const isFinal = i === batches.length - 1;
      onProgress?.(
        useStaged
          ? isFinal
            ? `Uploading batch ${i + 1}/${batches.length} and parsing…`
            : `Uploading batch ${i + 1}/${batches.length}…`
          : 'Uploading and parsing definitions…',
      );
      const fd = new FormData();
      for (const f of batches[i]) {
        const rel = (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name;
        fd.append('paths', rel);
        fd.append('files', f, f.name);
      }
      const qs = new URLSearchParams({ kind, final: String(isFinal) });
      if (batchId) qs.set('batch_id', batchId);
      const res = await request<
        | { batch_id: string; received: number; staged_files: number }
        | { imported: number; layouts: SomeIpLayoutSummary[]; sources: SomeIpSourceSummary[] }
      >(`/sessions/${sid}/someip-layouts/import?${qs.toString()}`, { method: 'POST', body: fd });
      if ('batch_id' in res && !isFinal) {
        batchId = res.batch_id;
      } else if ('layouts' in res) {
        return res;
      }
    }
    throw new Error('Import did not return parsed layouts.');
  },

  compileMatcher: (config: MatcherConfig) =>
    request<{ regex: string; flags: string }>('/matcher/compile', {
      method: 'POST',
      body: JSON.stringify({ config }),
    }),

  discoverCandidates: (
    sid: string,
    body: {
      file_id: string;
      criteria: Array<{ operator: string; text: string }>;
      criteria_mode: 'all' | 'any';
      case_sensitive: boolean;
      limit?: number;
    },
  ) =>
    request<{ scanned: number; matched: number; candidates: CandidateRule[] }>(
      `/sessions/${sid}/candidates`,
      { method: 'POST', body: JSON.stringify(body) },
    ),

  previewProfile: (sid: string, file_id: string, config: MatcherConfig, limit = 60) =>
    request<{
      regex: string;
      flags: string;
      scanned: number;
      matched: number;
      fields: string[];
      numeric_fields: string[];
      candidates: CandidateRule[];
      rows: FlatRow[];
      duration_ms: number;
    }>(`/sessions/${sid}/profiles/preview`, {
      method: 'POST',
      body: JSON.stringify({ file_id, config, limit }),
    }),

  createProfile: (sid: string, name: string, file_id: string, config: MatcherConfig | {
    epoch_fields: string[]; gnss_message?: string; field_rules?: MatcherConfig['field_rules'];
  }, sync = false) =>
    request<{ profile: ProfileRecord; id: string; job_id: string; status: string; reused: boolean }>(
      `/sessions/${sid}/profiles`,
      { method: 'POST', body: JSON.stringify({ name, file_id, config, sync }) },
    ),

  getProfile: (pid: string) => request<ProfileRecord>(`/profiles/${pid}`),
  deleteProfile: (pid: string) =>
    request<{ deleted: boolean }>(`/profiles/${pid}`, { method: 'DELETE' }),

  getProfileRecords: (
    pid: string,
    params: {
      offset?: number;
      limit?: number;
      sort_field?: string;
      direction?: 'asc' | 'desc';
      contains?: string;
    },
  ) => {
    const qs = new URLSearchParams();
    if (params.offset !== undefined) qs.set('offset', String(params.offset));
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    if (params.sort_field) qs.set('sort_field', params.sort_field);
    if (params.direction) qs.set('direction', params.direction);
    if (params.contains) qs.set('contains', params.contains);
    return request<{
      status: string;
      total: number;
      offset: number;
      limit: number;
      sort_method?: string;
      records: FlatRow[];
    }>(`/profiles/${pid}/records?${qs.toString()}`);
  },

  getLogText: (pid: string, ids: number[]) =>
    request<string>(`/profiles/${pid}/log-text`, {
      method: 'POST',
      body: JSON.stringify({
        ids,
        time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        utc_offset_minutes: -new Date().getTimezoneOffset(),
      }),
    }),

  getProfileSeries: (
    pid: string,
    params: {
      chart: string;
      x: string;
      ys: string[];
      split?: boolean;
      limit?: number;
      contains?: string;
      bins?: number;
    },
  ) => {
    const qs = new URLSearchParams({
      chart: params.chart,
      x: params.x,
      ys: params.ys.join(','),
      limit: String(params.limit || 2500),
    });
    if (params.contains) qs.set('contains', params.contains);
    if (params.bins) qs.set('bins', String(params.bins));
    if (params.split === false) qs.set('split', 'false');
    return request<{
      chart: string;
      x: string;
      ys: string[];
      total: number;
      returned?: number;
      sampled: boolean;
      rows: FlatRow[];
    }>(`/profiles/${pid}/series?${qs.toString()}`);
  },

  getSatellites: (
    pid: string,
    params: { limit?: number; contains?: string; mapping?: SatelliteColumnMap } = {},
  ) => {
    const qs = new URLSearchParams({ limit: String(params.limit ?? 600) });
    if (params.contains) qs.set('contains', params.contains);
    if (params.mapping) {
      for (const [key, column] of Object.entries(params.mapping)) {
        if (column) qs.set(key, column);
      }
    }
    return request<SatelliteResponse>(`/profiles/${pid}/satellites?${qs.toString()}`);
  },

  exportProfileUrl: (pid: string, format: 'csv' | 'json', sort_field = '', direction = 'asc') => {
    const qs = new URLSearchParams({ format, sort_field, direction });
    return `${API_BASE}/profiles/${pid}/export?${qs.toString()}`;
  },

  analyzeProfile: (pid: string, body: Record<string, unknown>) =>
    request<AnalysisResult>(`/profiles/${pid}/analyze`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  compareProfiles: (
    sid: string,
    body: {
      profile_ids: string[];
      timeline?: boolean;
      x?: string;
      field?: string;
      period?: number;
      tolerance?: number;
      limit?: number;
    },
  ) =>
    request<CompareResult>(`/sessions/${sid}/compare`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getJob: (jid: string) => request<JobRecord>(`/jobs/${jid}`),
  cancelJob: (jid: string) =>
    request<{ cancelled: boolean }>(`/jobs/${jid}/cancel`, { method: 'POST' }),

  savePattern: (
    sid: string,
    body: { name: string; category?: string; config: Partial<MatcherConfig>; regex: string; flags: string },
  ) =>
    request<{ id: string; name: string }>(`/sessions/${sid}/patterns`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  renamePattern: (patId: string, name: string) =>
    request<{ id: string; name: string }>(`/patterns/${patId}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  deletePattern: (patId: string) =>
    request<{ deleted: boolean }>(`/patterns/${patId}`, { method: 'DELETE' }),

  createBookmark: (
    sid: string,
    body: { profile_id?: string; line_no?: number | null; time_val?: number | null; label?: string; note: string; pin?: ChartPin },
  ) =>
    request<{ id: string }>(`/sessions/${sid}/bookmarks`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  editBookmark: (bid: string, note: string) =>
    request<{ id: string }>(`/bookmarks/${bid}`, { method: 'PATCH', body: JSON.stringify({ note }) }),
  deleteBookmark: (bid: string) =>
    request<{ deleted: boolean }>(`/bookmarks/${bid}`, { method: 'DELETE' }),

  createShare: (sid: string, permission: 'view' | 'collaborate' = 'view') =>
    request<{ id: string; token: string; permission: string }>(`/sessions/${sid}/shares`, {
      method: 'POST',
      body: JSON.stringify({ permission }),
    }),
  resolveShare: (token: string) => request<SessionDetail>(`/share/${token}`),
  revokeShare: (shareId: string) =>
    request<{ revoked: boolean }>(`/shares/${shareId}`, { method: 'DELETE' }),

  getAudit: (sid: string) => request<AuditRecord[]>(`/sessions/${sid}/audit`),
};
