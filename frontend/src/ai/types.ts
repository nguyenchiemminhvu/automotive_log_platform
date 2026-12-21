export interface EndpointConfig {
  name: string;
  base_url: string;
  model: string;
  vision: boolean;
  verify_tls: boolean;
  temperature: number;
  max_tokens: number;
  timeout: number;
  system_prompt: string;
}

export interface Endpoint extends EndpointConfig { id: string }

export type AuthType = 'none' | 'bearer' | 'basic' | 'header' | 'cookie';

export interface LinkAuth { type: AuthType; username: string; secret: string; header: string }

export interface Source { url: string; ok: boolean; content: string; error: string }

export interface AttachmentImage {
  name: string;
  width: number;
  height: number;
  data_url: string;
}

export interface Attachment {
  name: string;
  format: string;
  size_bytes: number;
  chars: number;
  truncated: boolean;
  ok: boolean;
  content: string;
  error: string;
  images: AttachmentImage[];
  images_truncated: boolean;
}

export interface InsightAttachment {
  name: string;
  format: string;
  size_bytes: number;
  chars: number;
  truncated: boolean;
  ok: boolean;
  error: string;
  /** Number of images extracted from the attachment, if available. */
  images?: number;
}

export interface InsightWindow {
  title: string;
  view: string;
  source: string;
  details: string;
  notes: string[];
  image: string;
  summary?: string;
}

export interface InsightFollowUp {
  question: string;
  requested_at: string;
  completed_at: string;
  model: string;
  endpoint: string;
  content: string;
  reasoning: string;
  truncated: boolean;
}

export interface Insight {
  requested_at: string;
  completed_at: string;
  model: string;
  endpoint: string;
  description: string;
  sources: Array<Omit<Source, 'content'>>;
  attachments?: InsightAttachment[];
  windows: InsightWindow[];
  content: string;
  reasoning: string;
  truncated: boolean;
  include_images?: boolean;
  followups?: InsightFollowUp[];
}

export interface AnalyzeRequest {
  connection: EndpointConfig & { api_key: string };
  description: string;
  windows: Array<InsightWindow & { profile_id: string; fields: string[]; raw_text: boolean; search: string }>;
  sources: Source[];
  attachments: Attachment[];
  include_images: boolean;
  include_data: boolean;
  include_notes: boolean;
}

export interface FollowUpRequest {
  connection: EndpointConfig & { api_key: string };
  question: string;
  base_requested_at: string;
}

export type AnalyzeEvent =
  | { type: 'status'; message: string }
  | { type: 'content' | 'reasoning'; text: string }
  | { type: 'done'; insight: Insight; saved: boolean }
  | { type: 'error'; message: string };
