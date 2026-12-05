import { useEffect, useState, useCallback } from 'react';
import type { ReactNode } from 'react';
import {
  onAuthStateChanged,
  signInWithEmailAndPassword,
  createUserWithEmailAndPassword,
  signInWithRedirect,
  signInWithCredential,
  GoogleAuthProvider,
  getRedirectResult,
  signOut as fbSignOut,
  updateProfile,
} from 'firebase/auth';
import type { User } from 'firebase/auth';
import { doc, onSnapshot, setDoc, updateDoc, serverTimestamp, getDoc } from 'firebase/firestore';
import { auth, googleProvider, db } from '../firebase';
import { AuthContext } from './auth';
import type { AuthState, Tier } from './auth';
import { apiFetch, getNexusMode, onDirectAuthChange, setDirectToken } from './mode';

const ADMIN_EMAILS = String(import.meta.env.VITE_ADMIN_EMAILS ?? '')
  .split(',')
  .map((s) => s.trim().toLowerCase())
  .filter(Boolean);

const viewAsStorageKey = 'oracle.viewAs';

const isAdminEmail = (email: string | null | undefined): boolean =>
  !!email && ADMIN_EMAILS.includes(email.toLowerCase());

const makeLocalUser = (role: string | null): User => ({
  uid: 'local',
  email: 'local@fermion',
  displayName: role === 'admin' ? 'Local Coordinator' : 'Requester',
} as User);

/**
 * Ensure a users/{uid} doc exists. Self-create runs through the strict
 * `tier == 'free'` rule; the admin promotion happens as a separate write
 * with a custom code path that the rules allow because the email matches
 * `ADMIN_EMAILS` (rules check `request.auth.token.email`).
 */
const ensureUserDoc = async (user: User): Promise<void> => {
  const ref = doc(db, 'users', user.uid);
  const snap = await getDoc(ref);
  if (!snap.exists()) {
    await setDoc(ref, {
      email:       user.email ?? '',
      displayName: user.displayName ?? '',
      tier:        'free',
      createdAt:   serverTimestamp(),
      updatedAt:   serverTimestamp(),
    });
  }
  // Admin grant: if email is in the allow-list and current tier isn't admin,
  // bump to admin. Allowed by rules because the caller is an admin email.
  if (isAdminEmail(user.email)) {
    const current = (await getDoc(ref)).data();
    if (current?.tier !== 'admin') {
      await updateDoc(ref, { tier: 'admin', updatedAt: serverTimestamp() });
    }
  }
};

export const AuthProvider = ({ children }: { children: ReactNode }) => {
  const mode = getNexusMode();
  const direct = mode === 'direct';
  const [authRequired, setAuthRequired] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(() => direct || Boolean(auth));
  const [realTier, setRealTier] = useState<Tier>('free');
  const [viewingAs, setViewingAs] = useState<Tier | null>(() => {
    const stored = localStorage.getItem(viewAsStorageKey);
    return (stored === 'free' || stored === 'pro' || stored === 'field' || stored === 'admin') ? stored : null;
  });

  // Complete a Google redirect sign-in when the app reloads after the bounce
  // back from Google (the fallback path used inside embedded webviews like
  // Flux). The signed-in user itself arrives via onAuthStateChanged below; this
  // call drives the resolver to completion and surfaces any redirect error.
  useEffect(() => {
    if (direct || !auth) return;
    getRedirectResult(auth).catch((err) => {
      console.warn('Google redirect sign-in failed', err);
    });
  }, [direct]);

  // Track auth state, and the signed-in user's /users doc (one subscription, replaced when the user changes).
  useEffect(() => {
    if (direct) {
      let alive = true;
      const refresh = async () => {
        try {
          const res = await apiFetch('/v1/ui/auth');
          const d = (await res.json()) as { auth_required?: boolean; authenticated?: boolean; role?: string | null };
          if (!alive) return;
          setAuthRequired(Boolean(d.auth_required));
          if (d.authenticated) {
            setUser(makeLocalUser(d.role ?? null));
            setRealTier(d.role === 'admin' ? 'admin' : 'free');
          } else {
            setUser(null);
            setRealTier('free');
          }
        } catch {
          if (!alive) return;
          setUser(null);
          setRealTier('free');
        } finally {
          if (alive) setLoading(false);
        }
      };
      void refresh();
      const unsubDirect = onDirectAuthChange(() => { void refresh(); });
      return () => { alive = false; unsubDirect(); };
    }
    if (!auth) {
      return;
    }
    let unsubDoc: (() => void) | null = null;
    const unsub = onAuthStateChanged(auth, async (u) => {
      unsubDoc?.();
      unsubDoc = null;
      setUser(u);
      if (!u) {
        setRealTier('free');
        setLoading(false);
        return;
      }
      try {
        await ensureUserDoc(u);
      } catch (err) {
        console.warn('ensureUserDoc failed', err);
      }
      if (auth.currentUser?.uid !== u.uid) return;   // signed out or switched while ensureUserDoc ran
      // setLoading(false) after the first snapshot
      unsubDoc = onSnapshot(
        doc(db, 'users', u.uid),
        (snap) => {
          const data = snap.data();
          const t = (data?.tier ?? 'free') as Tier;
          setRealTier(t);
          setLoading(false);
        },
        (err) => {
          console.warn('users doc snapshot error', err);
          setLoading(false);
        }
      );
    });
    return () => { unsub(); unsubDoc?.(); };
  }, [direct]);

  const isAdmin = realTier === 'admin';
  const effectiveTier = isAdmin && viewingAs ? viewingAs : realTier;

  const signIn = useCallback(async (email: string, password: string) => {
    if (direct) {
      const tok = password.trim();
      const res = await apiFetch('/v1/ui/session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: tok }),
      });
      const d = (await res.json()) as { auth_required?: boolean; role?: string | null };
      setAuthRequired(Boolean(d.auth_required));
      setUser(makeLocalUser(d.role ?? null));
      setRealTier(d.role === 'admin' ? 'admin' : 'free');
      setLoading(false);
      setDirectToken(tok || null);
      return;
    }
    await signInWithEmailAndPassword(auth, email, password);
  }, [direct]);

  const signUp = useCallback(async (email: string, password: string, displayName?: string) => {
    if (direct) throw new Error('Use your coordinator token to sign in.');
    const cred = await createUserWithEmailAndPassword(auth, email, password);
    if (displayName) await updateProfile(cred.user, { displayName });
  }, [direct]);

  const signInWithGoogle = useCallback(async () => {
    if (direct) throw new Error('Use your coordinator token to sign in.');
    // Desktop app: Google blocks OAuth inside embedded browsers, so the
    // shell runs the Google step in the system browser and hands back the
    // credential (electron/main.cjs). Resolves once signed in; the auth
    // modal stays open, showing its busy state, until then.
    const desktop = window.nexusDesktop;
    if (desktop?.googleSignIn) {
      const cred = await new Promise<{ idToken: string | null; accessToken: string | null }>((resolve, reject) => {
        const timer = setTimeout(() => { off(); reject(new Error('Google sign-in timed out — try again.')); }, 5 * 60_000);
        const off = desktop.onGoogleCredential((c) => { clearTimeout(timer); off(); resolve(c); });
        desktop.googleSignIn().then((ok) => {
          if (!ok) { clearTimeout(timer); off(); reject(new Error('Could not open the browser for Google sign-in.')); }
        }, (e) => { clearTimeout(timer); off(); reject(e); });
      });
      await signInWithCredential(auth, GoogleAuthProvider.credential(cred.idToken, cred.accessToken));
      return;
    }
    // Full-page redirect rather than a popup: OAuth popups don't work inside
    // embedded webviews (e.g. the Flux browser) — the popup either never opens
    // or hangs with no error. Redirect is a plain top-level navigation, so it
    // works in both normal browsers and webviews. onAuthStateChanged picks up
    // the signed-in user on return; getRedirectResult (effect above) surfaces
    // any error.
    await signInWithRedirect(auth, googleProvider);
  }, [direct]);

  const signOut = useCallback(async () => {
    localStorage.removeItem(viewAsStorageKey);
    setViewingAs(null);
    if (direct) {
      await apiFetch('/v1/ui/session', { method: 'DELETE' }).catch(() => {});
      setDirectToken(null);
      setUser(null);
      setRealTier('free');
      return;
    }
    await fbSignOut(auth);
  }, [direct]);

  const viewAsTier = useCallback((tier: Tier | null) => {
    if (!isAdmin) return;
    setViewingAs(tier);
    if (tier) localStorage.setItem(viewAsStorageKey, tier);
    else      localStorage.removeItem(viewAsStorageKey);
  }, [isAdmin]);

  const upgradeTier = useCallback(async (tier: Exclude<Tier, 'admin'>) => {
    if (direct || !user || realTier === 'admin') return;
    try {
      await updateDoc(doc(db, 'users', user.uid), {
        tier,
        updatedAt: serverTimestamp(),
      });
      // realTier will refresh via onSnapshot
    } catch (err) {
      console.warn('upgradeTier failed', err);
    }
  }, [direct, user, realTier]);

  /**
   * Cancel an active Pro / Field subscription. Drops the user back to
   * 'free' immediately (no end-of-period semantics — there is no billing
   * backend yet). Also records `previous_tier` and `cancelled_at` for the
   * audit trail; both are written self-attributed and accepted by the
   * existing /users/{uid} self-update rule because `tier='free'` satisfies
   * isAllowedTier() and `createdAt` is left untouched.
   *
   * No-ops if the user is already on free or is an admin.
   */
  const cancelSubscription = useCallback(async () => {
    if (direct || !user) return;
    if (realTier === 'admin' || realTier === 'free') return;
    try {
      await updateDoc(doc(db, 'users', user.uid), {
        tier: 'free',
        previous_tier: realTier,
        cancelled_at: serverTimestamp(),
        updatedAt: serverTimestamp(),
      });
      // realTier refreshes via onSnapshot
    } catch (err) {
      console.warn('cancelSubscription failed', err);
      throw err;   // let the caller surface the rules error
    }
  }, [direct, user, realTier]);

  const value: AuthState = {
    mode, authRequired, user, loading, realTier, effectiveTier, isAdmin, viewingAs,
    signIn, signUp, signInWithGoogle, signOut, viewAsTier, upgradeTier, cancelSubscription,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};
