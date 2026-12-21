import { api, request } from '../api';
import type { JobRecord } from '../types';

export interface EmailMethod {
  id: 'graph' | 'smtp';
  sender?: string;
  scopes?: string[];
  allowed_domains: string[];
}

export interface TeamsDestination {
  name: string;
  kind: 'channel' | 'chat' | 'webhook';
  scopes: string[];
}

export interface DeliveryConfig {
  graph: { tenant_id: string; client_id: string } | null;
  email: EmailMethod[];
  teams: TeamsDestination[];
  link_days: number;
  max_report_bytes: number;
}

export type DeliveryRequest =
  | { channel: 'email'; method: EmailMethod['id']; to: string[]; cc: string[]; subject: string; body: string }
  | { channel: 'teams'; destination: string; message: string };

const POLL_MS = 1000;
const POLL_LIMIT_MS = 5 * 60_000;

export const deliveryApi = {
  config: () => request<DeliveryConfig>('/delivery/config'),

  send(sessionId: string, delivery: DeliveryRequest, report: File, graphToken?: string) {
    const form = new FormData();
    form.append('delivery', JSON.stringify(delivery));
    form.append('report', report);
    return request<{ job_id: string }>(`/sessions/${sessionId}/deliveries`, {
      method: 'POST',
      body: form,
      headers: graphToken ? { 'X-Graph-Token': graphToken } : undefined,
    });
  },

  /** Resolves when the job finishes, or with its last state after a few minutes. */
  async wait(jobId: string): Promise<JobRecord> {
    const deadline = Date.now() + POLL_LIMIT_MS;
    for (;;) {
      await new Promise((resolve) => window.setTimeout(resolve, POLL_MS));
      // The send carries on server-side, so a failed poll is not a failed send.
      const job = await api.getJob(jobId).catch((error: unknown) => {
        if (Date.now() >= deadline) throw error;
        return undefined;
      });
      if (job && ((job.status !== 'queued' && job.status !== 'running') || Date.now() >= deadline)) return job;
    }
  },
};
