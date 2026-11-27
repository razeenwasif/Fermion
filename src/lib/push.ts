// Browser push for notifications (docs/PHASE5.md, 5d): Firebase Cloud Messaging web
// push, free and with no third party. Enabling it registers public/nexus-push-sw.js,
// asks the browser for permission, and saves this browser's FCM token in
// /push_tokens/{token}; the coordinator pushes each notification to the owner's
// tokens and drops the ones FCM says are gone. The Mac app shows notifications
// natively instead (lib/notifications.ts), so push is for browsers only.

import { useEffect, useState } from 'react';
import { deleteDoc, doc, serverTimestamp, setDoc } from 'firebase/firestore';
import { deleteToken, getMessaging, getToken, isSupported } from 'firebase/messaging';
import { db, firebaseApp } from '../firebase';
import { isDirectMode } from './mode';

const SW_URL = '/nexus-push-sw.js';
const TOKEN_KEY = 'nexus.pushToken';
// Optional: a project's own web push key (Firebase Console → Cloud Messaging → Web push
// certificates). Without one, FCM uses Firebase's default key, which works the same.
const VAPID_KEY = import.meta.env.VITE_FIREBASE_VAPID_KEY as string | undefined;

export type PushState = 'unsupported' | 'blocked' | 'off' | 'on' | 'busy';

const stored = (): string | null => { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } };
const store = (t: string | null) => { try { if (t) localStorage.setItem(TOKEN_KEY, t); else localStorage.removeItem(TOKEN_KEY); } catch { /* blocked */ } };

async function supported(): Promise<boolean> {
  if (isDirectMode() || window.nexusDesktop || typeof Notification === 'undefined' || !('serviceWorker' in navigator)) return false;
  try { return await isSupported(); } catch { return false; }
}

const register = () => navigator.serviceWorker.register(SW_URL, { scope: '/nexus-push/' });

/** Turn push on for this browser. Resolves to the new state; 'blocked' when the browser said no. */
export async function enablePush(uid: string): Promise<PushState> {
  if (!(await supported())) return 'unsupported';
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') return permission === 'denied' ? 'blocked' : 'off';
  const registration = await register();
  const token = await getToken(getMessaging(firebaseApp), { serviceWorkerRegistration: registration, ...(VAPID_KEY ? { vapidKey: VAPID_KEY } : {}) });
  await setDoc(doc(db, 'push_tokens', token), { uid, created_at: serverTimestamp(), user_agent: navigator.userAgent.slice(0, 200) });
  store(token);
  return 'on';
}

export async function disablePush(): Promise<PushState> {
  const token = stored();
  store(null);
  if (token) await deleteDoc(doc(db, 'push_tokens', token)).catch(() => {});
  try { await deleteToken(getMessaging(firebaseApp)); } catch { /* already gone */ }
  return 'off';
}

/** Whether push is on in this browser, and a setter for the toggle. */
export function usePushState(): [PushState, (s: PushState) => void] {
  const [state, setState] = useState<PushState>('busy');
  useEffect(() => {
    let live = true;
    supported().then((ok) => {
      if (!live) return;
      if (!ok) setState('unsupported');
      else if (Notification.permission === 'denied') setState('blocked');
      else setState(stored() && Notification.permission === 'granted' ? 'on' : 'off');
    });
    return () => { live = false; };
  }, []);
  return [state, setState];
}
