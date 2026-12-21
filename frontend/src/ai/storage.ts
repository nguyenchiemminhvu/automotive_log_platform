import type { Endpoint, LinkAuth } from './types';

const KEYS = 'tracebay-ai-keys';
const LAST = 'tracebay-ai-endpoint';

// Keys the user chose not to remember, and link credentials, live only as long as the tab.
const sessionKeys = new Map<string, { url: string; key: string }>();
export const linkAuth = new Map<string, LinkAuth>();

function stored(): Record<string, { url: string; key: string }> {
  try {
    return JSON.parse(localStorage.getItem(KEYS) || '{}');
  } catch {
    return {};
  }
}

function entryFor(id: string) {
  return sessionKeys.get(id) ?? stored()[id];
}

/**
 * A key is bound to the address it was entered for. Endpoints are shared, so an
 * edited address must never receive a key that was saved for the old one.
 */
export function apiKeyFor(endpoint: Pick<Endpoint, 'id' | 'base_url'>) {
  const entry = entryFor(endpoint.id);
  return entry?.url === endpoint.base_url ? entry.key : '';
}

export function isKeyOutdated(endpoint: Pick<Endpoint, 'id' | 'base_url'>) {
  const entry = entryFor(endpoint.id);
  return Boolean(entry) && entry.url !== endpoint.base_url;
}

export const isKeyRemembered = (id: string) => !sessionKeys.has(id);

export function saveApiKey(endpoint: Pick<Endpoint, 'id' | 'base_url'>, key: string, remember: boolean) {
  const all = stored();
  delete all[endpoint.id];
  sessionKeys.delete(endpoint.id);
  const entry = { url: endpoint.base_url, key };
  if (key && remember) all[endpoint.id] = entry;
  else if (key) sessionKeys.set(endpoint.id, entry);
  try {
    localStorage.setItem(KEYS, JSON.stringify(all));
  } catch {
    sessionKeys.set(endpoint.id, entry);
  }
}

export function lastEndpoint() {
  try {
    return localStorage.getItem(LAST) || '';
  } catch {
    return '';
  }
}

export function rememberEndpoint(id: string) {
  try {
    localStorage.setItem(LAST, id);
  } catch {
    // Private browsing: the choice simply is not restored next time.
  }
}
