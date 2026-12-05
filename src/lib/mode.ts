// Runtime mode detection + direct coordinator HTTP helpers.
// In Direct Mode (Fermion Core), the web UI talks directly to nexus-coordinator (:7420)
// with zero Firebase config or credentials.

export type NexusMode = 'direct' | 'firebase';

declare global {
  interface Window {
    __NEXUS_MODE__?: NexusMode;
    __NEXUS_COORDINATOR_URL__?: string;
  }
}

export const hasFirebaseConfig = (): boolean =>
  Boolean(import.meta.env.VITE_FIREBASE_API_KEY && import.meta.env.VITE_FIREBASE_PROJECT_ID);

export function getNexusMode(): NexusMode {
  const envMode = import.meta.env.VITE_NEXUS_MODE;
  if (envMode === 'direct' || envMode === 'firebase') return envMode;
  if (typeof window !== 'undefined') {
    const winMode = window.__NEXUS_MODE__;
    if (winMode === 'direct' || winMode === 'firebase') return winMode;
  }
  if (import.meta.env.VITE_COORDINATOR_URL) return 'direct';
  if (!hasFirebaseConfig()) return 'direct';
  return 'firebase';
}

export const isDirectMode = (): boolean => getNexusMode() === 'direct';

export function coordinatorUrl(path: string): string {
  const envBase = import.meta.env.VITE_COORDINATOR_URL as string | undefined;
  const winBase = typeof window !== 'undefined' ? window.__NEXUS_COORDINATOR_URL__ : undefined;
  const base = (envBase ?? winBase ?? '').replace(/\/+$/, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return `${base}${cleanPath}`;
}

const TOKEN_KEY = 'nexus.coordinatorToken';
const authListeners = new Set<() => void>();

export function getDirectToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setDirectToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage blocked */
  }
  for (const cb of authListeners) cb();
}

export function onDirectAuthChange(cb: () => void): () => void {
  authListeners.add(cb);
  return () => { authListeners.delete(cb); };
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getDirectToken();
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const res = await fetch(coordinatorUrl(path), {
    ...init,
    credentials: 'include',
    headers,
  });
  if (!res.ok) {
    let message = res.statusText || `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') message = body.detail;
      else if (typeof body?.message === 'string') message = body.message;
      else if (typeof body?.error?.message === 'string') message = body.error.message;
    } catch {
      const text = await res.text().catch(() => '');
      if (text) message = text.slice(0, 300);
    }
    throw new Error(message);
  }
  return res;
}
