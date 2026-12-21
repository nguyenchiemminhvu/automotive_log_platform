import { useEffect, useState } from 'react';
import { API_BASE } from './api';

const HEARTBEAT_MS = 5000;

// Not crypto.randomUUID: it is unavailable over plain HTTP on a LAN address.
const randomId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;

// Shared by every tab of a browser, so one person with several tabs counts once.
function visitorId(): string {
  const key = 'tracebay.visitor';
  try {
    const saved = localStorage.getItem(key);
    if (saved) return saved;
    const created = randomId();
    localStorage.setItem(key, created);
    return created;
  } catch {
    return randomId();
  }
}

/** Number of people with the app open, or null while the server is unreachable. */
export function useOnlineCount(): number | null {
  const [online, setOnline] = useState<number | null>(null);

  useEffect(() => {
    const visitor = visitorId();
    const tab = randomId();
    // These calls carry no share token, so view-only viewers are counted too.
    const post = (path: string, init?: RequestInit) =>
      fetch(`${API_BASE}${path}`, { ...init, method: 'POST' });
    const beat = async () => {
      try {
        const res = await post(`/presence?visitor_id=${visitor}&tab_id=${tab}`);
        setOnline(res.ok ? (await res.json()).online : null);
      } catch {
        setOnline(null);
      }
    };
    // keepalive lets the request finish after the tab is gone.
    const leave = () => {
      post(`/presence/leave?tab_id=${tab}`, { keepalive: true }).catch(() => {});
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') beat();
    };

    beat();
    const timer = window.setInterval(beat, HEARTBEAT_MS);
    window.addEventListener('pagehide', leave);
    window.addEventListener('pageshow', beat);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('pagehide', leave);
      window.removeEventListener('pageshow', beat);
      document.removeEventListener('visibilitychange', onVisible);
      leave();
    };
  }, []);

  return online;
}
