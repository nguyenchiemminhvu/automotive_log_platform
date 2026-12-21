import { API_BASE, request, shareHeaders } from '../api';
import type { AnalyzeEvent, AnalyzeRequest, Attachment, Endpoint, EndpointConfig, FollowUpRequest, Insight, LinkAuth, Source } from './types';

const post = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) });

/** Runs one streaming AI request and reports the newline-delimited JSON events as they arrive. */
async function stream(path: string, body: unknown, onEvent: (event: AnalyzeEvent) => void, signal: AbortSignal) {
  const res = await fetch(`${API_BASE}${path}`, {
    ...post(body), signal, headers: { 'Content-Type': 'application/json', ...shareHeaders() },
  });
  if (!res.ok || !res.body) {
    const text = await res.text();
    let detail: unknown;
    try { detail = JSON.parse(text).detail; } catch { /* Not a JSON error body. */ }
    throw new Error(typeof detail === 'string' ? detail : text || `HTTP ${res.status}`);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  let finished = false;
  for (;;) {
    const { value, done } = await reader.read();
    pending += value ?? '';
    const lines = pending.split('\n');
    pending = lines.pop()!;
    for (const line of lines) {
      if (!line) continue;
      const event = JSON.parse(line) as AnalyzeEvent;
      finished ||= event.type === 'done' || event.type === 'error';
      onEvent(event);
    }
    if (done) break;
  }
  if (!finished) throw new Error('The connection closed before the analysis finished.');
}

export const aiApi = {
  endpoints: () => request<{ endpoints: Endpoint[]; dynamic_fetch: boolean }>('/ai/endpoints'),
  saveEndpoint: (id: string | null, config: EndpointConfig) =>
    request<Endpoint>(id ? `/ai/endpoints/${id}` : '/ai/endpoints', { ...post(config), method: id ? 'PUT' : 'POST' }),
  deleteEndpoint: (id: string) => request<unknown>(`/ai/endpoints/${id}`, { method: 'DELETE' }),
  test: (base_url: string, api_key: string, verify_tls: boolean) =>
    request<{ base_url: string; models: string[] }>('/ai/test', post({ base_url, api_key, verify_tls })),
  insight: (sid: string) => request<{ insight: Insight | null }>(`/sessions/${sid}/ai/insight`),
  fetchLinks: (sid: string, links: Array<{ url: string; auth: LinkAuth }>, dynamic: boolean) =>
    request<{ sources: Source[] }>(`/sessions/${sid}/ai/fetch`, post({ links, dynamic })),
  extractAttachments: (sid: string, files: File[]) => {
    const body = new FormData();
    files.forEach((file) => body.append('files', file, file.name));
    return request<{ attachments: Attachment[] }>(`/sessions/${sid}/ai/attachments`, { method: 'POST', body });
  },

  analyze: (sid: string, body: AnalyzeRequest, onEvent: (event: AnalyzeEvent) => void, signal: AbortSignal) =>
    stream(`/sessions/${sid}/ai/analyze`, body, onEvent, signal),
  followUp: (sid: string, body: FollowUpRequest, onEvent: (event: AnalyzeEvent) => void, signal: AbortSignal) =>
    stream(`/sessions/${sid}/ai/followup`, body, onEvent, signal),
};
