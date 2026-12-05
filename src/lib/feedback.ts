// User-submitted feedback (bugs, feature requests, general).
// Backed by /feedback Firestore collection. Submitter sees only their own
// docs (per rules); admin sees all for triage.
// See src/components/Feedback.tsx.

import { useEffect, useState } from 'react';
import {
  addDoc, collection, onSnapshot, query, serverTimestamp, Timestamp, where,
} from 'firebase/firestore';
import type { DocumentData } from 'firebase/firestore';
import { db, auth } from '../firebase';
import { useAuth } from './auth';
import { isDirectMode } from './mode';

export type FeedbackCategory = 'bug' | 'feature' | 'general';
export type FeedbackStatus   = 'open' | 'triaged' | 'resolved';

export interface Feedback {
  id:               string;
  submitted_by_uid: string;
  submitted_at_ms:  number;
  category:         FeedbackCategory;
  title:            string;
  message:          string;
  status:           FeedbackStatus;
  user_email?:      string;
  user_agent?:      string;
}

const tsToMs = (v: unknown): number => {
  if (!v) return 0;
  if (v instanceof Timestamp) return v.toMillis();
  if (typeof v === 'object' && v && 'toMillis' in v) {
    try { return (v as Timestamp).toMillis(); } catch { return 0; }
  }
  return typeof v === 'number' ? v : 0;
};

const toFeedback = (id: string, raw: DocumentData): Feedback => ({
  id,
  submitted_by_uid: raw.submitted_by_uid ?? '',
  submitted_at_ms:  tsToMs(raw.submitted_at),
  category:         (raw.category as FeedbackCategory) ?? 'general',
  title:            raw.title ?? '',
  message:          raw.message ?? '',
  status:           (raw.status as FeedbackStatus) ?? 'open',
  user_email:       raw.user_email,
  user_agent:       raw.user_agent,
});


// ─── Submit ───────────────────────────────────────────────────────────────
export interface SubmitFeedbackInput {
  category: FeedbackCategory;
  title:    string;
  message:  string;
}

/** Submit feedback. Throws if signed out. Returns the new doc id. */
export const submitFeedback = async (input: SubmitFeedbackInput): Promise<string> => {
  if (isDirectMode()) {
    throw new Error('Feedback requires Fermion Cloud (Fermion-Pro).');
  }
  const user = auth.currentUser;
  if (!user) throw new Error('Sign in to submit feedback.');
  const docRef = await addDoc(collection(db, 'feedback'), {
    submitted_by_uid: user.uid,
    submitted_at:     serverTimestamp(),
    category:         input.category,
    title:            input.title.trim().slice(0, 120),
    message:          input.message.trim().slice(0, 4000),
    status:           'open',
    user_email:       user.email ?? null,
    user_agent:       typeof navigator !== 'undefined' ? navigator.userAgent.slice(0, 250) : null,
  });
  return docRef.id;
};


// ─── Subscriptions ────────────────────────────────────────────────────────
export interface FeedbackListSubscription {
  feedback: Feedback[];
  loading:  boolean;
  error:    string | null;
}

/** Subscribe to feedback docs. When ``mine === true`` filters to the
 *  current user's own submissions. When false (admin view), reads all
 *  docs — rules will reject for non-admin users.
 *
 *  Sorts client-side (newest first) so we don't need a composite index.
 *  Pulls `user` from useAuth() so the effect re-subscribes when auth
 *  resolves (auth.currentUser is null on first render). */
export const useFeedback = (mine: boolean = true): FeedbackListSubscription => {
  const { user } = useAuth();
  const direct = isDirectMode();
  const [state, setState] = useState<FeedbackListSubscription>({
    feedback: [], loading: true, error: null,
  });

  // Signed out, "mine" is simply empty: no subscription, nothing to hold in state.
  const uid = user?.uid ?? null;
  const signedOut = direct || (mine && !uid);

  useEffect(() => {
    if (signedOut) return;
    const q = mine && uid
      ? query(collection(db, 'feedback'), where('submitted_by_uid', '==', uid))
      : collection(db, 'feedback');
    const unsub = onSnapshot(
      q,
      (snap) => {
        const items = snap.docs.map((d) => toFeedback(d.id, d.data()));
        items.sort((a, b) => b.submitted_at_ms - a.submitted_at_ms);
        setState({ feedback: items, loading: false, error: null });
      },
      (err) => setState({ feedback: [], loading: false, error: err.message }),
    );
    return unsub;
  }, [mine, uid, signedOut]);

  return signedOut ? { feedback: [], loading: false, error: null } : state;
};
