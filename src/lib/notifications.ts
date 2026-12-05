// Notifications (docs/PHASE5.md, 5d): what the coordinator thinks you should know,
// written to /notifications by cluster/nexus_cluster/server/notify.py:
//   job      failed (always) or finished (when New job's "Notify me" was on)
//   sweep    every trial ended
//   serve    a model serve failed
//   alert    fermion_track's wandb.alert(title, text)
//   node     offline for 10 minutes, and back again
// The bell in the title bar lists them. The Mac app also shows each new one as a
// macOS notification; browsers get them by push (lib/push.ts) even when closed.

import { useEffect, useMemo, useRef, useState } from 'react';
import { Timestamp, collection, doc, limit, onSnapshot, orderBy, query, updateDoc, writeBatch } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { apiFetch, isDirectMode } from './mode';
import { refreshDirectSnapshot, useDirectState } from './directStream';

export type NoticeLevel = 'info' | 'success' | 'warn' | 'error';
export interface Notice {
  id: string; kind: string; level: NoticeLevel; title: string; body: string;
  job_id: string | null; sweep_id: string | null; node: string | null;
  read: boolean; created_ms: number;
}
/** Where a notification leads: a tab, and the run to open in Mission. */
export interface NoticeTarget { tab: string; runId?: string }

const LEVELS: NoticeLevel[] = ['info', 'success', 'warn', 'error'];
const SHOWN = 50;
const FRESH_MS = 2 * 60_000;        // a native notification only for something this recent

const toNotice = (id: string, d: Record<string, unknown>): Notice => ({
  id, kind: String(d.kind ?? 'info'),
  level: LEVELS.includes(d.level as NoticeLevel) ? (d.level as NoticeLevel) : 'info',
  title: String(d.title ?? ''), body: String(d.body ?? ''),
  job_id: typeof d.job_id === 'string' ? d.job_id : null, sweep_id: typeof d.sweep_id === 'string' ? d.sweep_id : null,
  node: typeof d.node === 'string' ? d.node : null, read: d.read === true,
  created_ms: typeof d.created_at === 'number'
    ? d.created_at
    : d.created_at instanceof Timestamp
      ? d.created_at.toMillis()
      : Date.now(),
});

/** Sample data for the design preview (design/preview), which has no Firestore or sign-in. */
export const sampleNotices: Notice[] = [];

export const noticeTarget = (n: Notice): NoticeTarget =>
  n.job_id ? { tab: 'mission', runId: n.job_id } : n.sweep_id ? { tab: 'sweeps' } : { tab: 'cluster' };

/** The latest notifications (owner only), newest first. In the Mac app each new one also shows natively;
 *  clicking it calls `onOpen`. */
export function useNotifications(onOpen: (n: Notice) => void): { items: Notice[]; unread: number } {
  const { user, isAdmin } = useAuth();
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [items, setItems] = useState<Notice[]>([]);
  const open = useRef(onOpen);
  const seenDirectIds = useRef<Set<string> | null>(null);
  useEffect(() => { open.current = onOpen; }, [onOpen]);

  useEffect(() => {
    if (direct || !user || !isAdmin) return;
    let first = true;
    const q = query(collection(db, 'notifications'), orderBy('created_at', 'desc'), limit(SHOWN));
    return onSnapshot(q, (snap) => {
      setItems(snap.docs.map((d) => toNotice(d.id, d.data())));
      if (first) { first = false; return; }
      if (!window.nexusDesktop || typeof Notification === 'undefined') return;
      for (const ch of snap.docChanges()) {
        // Pending writes have no server time yet; the next snapshot carries it.
        if (ch.type !== 'added' || ch.doc.metadata.hasPendingWrites) continue;
        const n = toNotice(ch.doc.id, ch.doc.data());
        if (n.read || Date.now() - n.created_ms > FRESH_MS) continue;
        const shown = new Notification(n.title, { body: n.body, tag: n.id, silent: n.level === 'info' });
        shown.onclick = () => { window.focus(); open.current(n); };
      }
    }, () => setItems([]));
  }, [direct, user, isAdmin]);

  const directItems = useMemo(
    () => (direct ? directState.notifications.map((d) => toNotice(String(d.id ?? ''), d)) : []),
    [direct, directState.notifications],
  );

  useEffect(() => {
    if (!direct) return;
    if (seenDirectIds.current === null) {
      if (!directState.loading) {
        seenDirectIds.current = new Set(directItems.map((n) => n.id));
      }
      return;
    }
    if (!window.nexusDesktop || typeof Notification === 'undefined') return;
    for (const n of directItems) {
      if (seenDirectIds.current.has(n.id)) continue;
      seenDirectIds.current.add(n.id);
      if (n.read || Date.now() - n.created_ms > FRESH_MS) continue;
      const shown = new Notification(n.title, { body: n.body, tag: n.id, silent: n.level === 'info' });
      shown.onclick = () => { window.focus(); open.current(n); };
    }
  }, [direct, directItems, directState.loading]);

  if (direct) {
    const shown = user && isAdmin ? directItems : [];
    return { items: shown, unread: shown.filter((n) => !n.read).length };
  }
  const shown = user && isAdmin ? items : [];
  return { items: shown, unread: shown.filter((n) => !n.read).length };
}

export const markRead = (id: string) => {
  if (isDirectMode()) {
    return apiFetch(`/v1/notifications/${encodeURIComponent(id)}/read`, { method: 'POST' })
      .then(() => refreshDirectSnapshot())
      .catch(() => {});
  }
  return updateDoc(doc(db, 'notifications', id), { read: true }).catch(() => {});
};

export async function markAllRead(items: Notice[]): Promise<void> {
  if (isDirectMode()) {
    await apiFetch('/v1/notifications/read-all', { method: 'POST' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  const unread = items.filter((n) => !n.read);
  for (let i = 0; i < unread.length; i += 400) {
    const b = writeBatch(db);
    unread.slice(i, i + 400).forEach((n) => b.update(doc(db, 'notifications', n.id), { read: true }));
    await b.commit();
  }
}

export async function clearNotifications(items: Notice[]): Promise<void> {
  if (isDirectMode()) {
    await apiFetch('/v1/notifications', { method: 'DELETE' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  for (let i = 0; i < items.length; i += 400) {
    const b = writeBatch(db);
    items.slice(i, i + 400).forEach((n) => b.delete(doc(db, 'notifications', n.id)));
    await b.commit();
  }
}

/** "3 min ago", "2 h ago", "4 Oct". */
export function ago(ms: number, now = Date.now()): string {
  const s = Math.max(0, (now - ms) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ms).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}
