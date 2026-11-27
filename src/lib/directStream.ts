// Shared Direct-Mode SSE stream (/v1/ui/stream) + snapshot store.
// One EventSource connection serves every Direct Mode hook (useFleet, useRuns,
// useInference, useArtifacts, useNotifications, useModels, useModelVersions).

import { useSyncExternalStore } from 'react';
import { apiFetch, coordinatorUrl, onDirectAuthChange } from './mode';

export interface DirectState {
  pods: Record<string, unknown>[];
  runs: Record<string, unknown>[];
  inference: Record<string, unknown> | null;
  artifacts: Record<string, unknown>[];
  notifications: Record<string, unknown>[];
  models: Record<string, unknown>[];
  model_versions: Record<string, unknown>[];
  loading: boolean;
  error: string | null;
}

const INITIAL: DirectState = {
  pods: [],
  runs: [],
  inference: null,
  artifacts: [],
  notifications: [],
  models: [],
  model_versions: [],
  loading: true,
  error: null,
};

let state: DirectState = INITIAL;
const subscribers = new Set<() => void>();
let source: EventSource | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let retryMs = 1000;
let unsubAuth: (() => void) | null = null;

function notify(): void {
  for (const cb of subscribers) cb();
}

function setState(patch: Partial<DirectState>): void {
  state = { ...state, ...patch };
  notify();
}

function applySnapshot(d: Record<string, unknown>): void {
  setState({
    pods: Array.isArray(d.pods) ? (d.pods as Record<string, unknown>[]) : [],
    runs: Array.isArray(d.runs) ? (d.runs as Record<string, unknown>[]) : [],
    inference: d.inference && typeof d.inference === 'object' ? (d.inference as Record<string, unknown>) : null,
    artifacts: Array.isArray(d.artifacts) ? (d.artifacts as Record<string, unknown>[]) : [],
    notifications: Array.isArray(d.notifications) ? (d.notifications as Record<string, unknown>[]) : [],
    models: Array.isArray(d.models) ? (d.models as Record<string, unknown>[]) : [],
    model_versions: Array.isArray(d.model_versions) ? (d.model_versions as Record<string, unknown>[]) : [],
    loading: false,
    error: null,
  });
}

function closeStream(): void {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (source) {
    source.close();
    source = null;
  }
}

async function openStream(): Promise<void> {
  closeStream();
  if (subscribers.size === 0) return;

  // Verify auth first so an unauthenticated browser doesn't spin on 401 SSE retries.
  try {
    const authRes = await apiFetch('/v1/ui/auth');
    const authInfo = (await authRes.json()) as { authenticated?: boolean };
    if (!authInfo.authenticated) {
      setState({ loading: false, error: 'Sign in with your coordinator token.' });
      return;
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    setState({ loading: false, error: msg });
    scheduleReconnect();
    return;
  }

  if (subscribers.size === 0) return;
  const es = new EventSource(coordinatorUrl('/v1/ui/stream'), { withCredentials: true });
  source = es;

  es.addEventListener('snapshot', (ev) => {
    retryMs = 1000;
    try {
      applySnapshot(JSON.parse((ev as MessageEvent).data));
    } catch { /* ignore malformed frame */ }
  });
  es.addEventListener('pods', (ev) => {
    try { setState({ pods: JSON.parse((ev as MessageEvent).data), loading: false, error: null }); } catch { /* ignore */ }
  });
  es.addEventListener('runs', (ev) => {
    try { setState({ runs: JSON.parse((ev as MessageEvent).data), loading: false, error: null }); } catch { /* ignore */ }
  });
  es.addEventListener('inference', (ev) => {
    try { setState({ inference: JSON.parse((ev as MessageEvent).data), loading: false, error: null }); } catch { /* ignore */ }
  });
  es.addEventListener('artifacts', (ev) => {
    try { setState({ artifacts: JSON.parse((ev as MessageEvent).data), loading: false, error: null }); } catch { /* ignore */ }
  });
  es.addEventListener('notifications', (ev) => {
    try { setState({ notifications: JSON.parse((ev as MessageEvent).data), loading: false, error: null }); } catch { /* ignore */ }
  });
  es.addEventListener('models', (ev) => {
    try {
      const d = JSON.parse((ev as MessageEvent).data) as { models?: Record<string, unknown>[]; model_versions?: Record<string, unknown>[] };
      setState({
        models: Array.isArray(d.models) ? d.models : state.models,
        model_versions: Array.isArray(d.model_versions) ? d.model_versions : state.model_versions,
        loading: false,
        error: null,
      });
    } catch { /* ignore */ }
  });
  es.onerror = () => {
    if (source !== es) return;
    closeStream();
    setState({ error: 'Disconnected from coordinator — reconnecting…' });
    scheduleReconnect();
  };
}

function scheduleReconnect(): void {
  if (reconnectTimer || subscribers.size === 0) return;
  const delay = retryMs;
  retryMs = Math.min(10_000, retryMs * 2);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    void openStream();
  }, delay);
}

export function subscribeDirect(cb: () => void): () => void {
  subscribers.add(cb);
  if (subscribers.size === 1) {
    unsubAuth = onDirectAuthChange(() => {
      retryMs = 1000;
      setState({ loading: true, error: null });
      void openStream();
    });
    void openStream();
  }
  return () => {
    subscribers.delete(cb);
    if (subscribers.size === 0) {
      closeStream();
      unsubAuth?.();
      unsubAuth = null;
    }
  };
}

export function getDirectState(): DirectState {
  return state;
}

export async function refreshDirectSnapshot(): Promise<void> {
  const res = await apiFetch('/v1/ui/snapshot');
  const d = (await res.json()) as Record<string, unknown>;
  applySnapshot(d);
}

const noopUnsub = () => {};
const subscribeNoop = () => noopUnsub;
const getInitial = () => INITIAL;

export function useDirectState(enabled: boolean): DirectState {
  return useSyncExternalStore(
    enabled ? subscribeDirect : subscribeNoop,
    enabled ? getDirectState : getInitial,
    getInitial,
  );
}
