import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { X, Loader2, AlertCircle } from 'lucide-react';
import { useAuth } from '../lib/auth';

type Mode = 'signin' | 'signup';

interface AuthModalProps {
  open: boolean;
  initialMode?: Mode;
  onClose: () => void;
}

export const AuthModal = ({ open, initialMode = 'signin', onClose }: AuthModalProps) => {
  const [mode, setMode] = useState<Mode>(initialMode);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { mode: nexusMode, signIn, signUp, signInWithGoogle } = useAuth();

  // Start fresh each time it opens (state adjusted during render, not in an effect).
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) { setMode(initialMode); setError(null); }
  }

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (nexusMode === 'direct') await signIn('', password);
      else if (mode === 'signin') await signIn(email, password);
      else                        await signUp(email, password, displayName || undefined);
      onClose();
    } catch (err) {
      const e = err as { code?: string; message?: string };
      setError(prettyError(e?.code) || e?.message || 'Authentication failed.');
    } finally {
      setSubmitting(false);
    }
  };

  // Desktop app: the Google step runs in the system browser (see
  // signInWithGoogle), so say where to look while we wait.
  const [googlePending, setGooglePending] = useState(false);
  const onGoogle = async () => {
    setError(null);
    setSubmitting(true);
    setGooglePending(true);
    try {
      await signInWithGoogle();
      onClose();
    } catch (err) {
      const e = err as { code?: string; message?: string };
      setError(prettyError(e?.code) || e?.message || 'Google sign-in failed.');
    } finally {
      setSubmitting(false);
      setGooglePending(false);
    }
  };

  const direct = nexusMode === 'direct';
  const errorBox = error && (
    <div role="alert" className="flex items-start gap-2 px-3 py-2.5 rounded-lg bg-[var(--v-err)]/10 text-[12px] leading-snug text-[var(--v-err)]">
      <AlertCircle size={14} className="flex-none mt-px" />
      <span className="min-w-0 break-words">{error}</span>
    </div>
  );
  const submit = (label: string) => (
    <button type="submit" disabled={submitting} className="btn btn-primary !h-8 w-full">
      {submitting && <Loader2 size={13} className="animate-spin" />}{label}
    </button>
  );

  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.14 }}
          className="fixed inset-0 z-[320] flex items-center justify-center p-4 bg-black/60"
          onClick={onClose}
        >
          <motion.div
            role="dialog" aria-modal="true" aria-label={direct ? 'Coordinator token' : mode === 'signin' ? 'Sign in' : 'Create account'}
            initial={{ opacity: 0, scale: 0.97 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, scale: 0.97 }}
            transition={{ duration: 0.16, ease: 'easeOut' }}
            onClick={(e) => e.stopPropagation()}
            className="float w-full max-w-[380px] p-5 grid gap-4"
          >
            <div className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <h2 className="text-[15px] font-semibold tracking-[-0.01em]">{direct ? 'Connect to the coordinator' : mode === 'signin' ? 'Sign in to Fermion' : 'Create an account'}</h2>
                <p className="text-[12px] text-[var(--v-dim)] mt-1 leading-snug">
                  {direct ? 'Paste a token from the machine that runs it.' : mode === 'signin' ? 'See your fleet and submit jobs.' : 'You can sign in on the web and in the app.'}
                </p>
              </div>
              <button type="button" onClick={onClose} className="btn btn-ghost btn-icon -mt-1 -mr-1.5" aria-label="Close"><X size={14} /></button>
            </div>

            {direct ? (
              <form onSubmit={onSubmit} className="grid gap-3.5">
                <Field label="Coordinator token" type="password" value={password} onChange={setPassword} placeholder="Paste ~/.duet/token" required autoFocus />
                <p className="text-[11.5px] text-[var(--v-dim)] leading-relaxed">
                  Use <code className="font-mono text-oracle-text">~/.duet/token</code> for full control, or <code className="font-mono text-oracle-text">~/.duet/request-token</code> for ticket-only requests.
                </p>
                {errorBox}
                {submit('Connect')}
              </form>
            ) : (
              <>
                <div className="seg !flex" role="group" aria-label="Sign in or sign up">
                  {(['signin', 'signup'] as Mode[]).map((m) => (
                    <button key={m} type="button" aria-pressed={mode === m} onClick={() => { setMode(m); setError(null); }} className="flex-1">
                      {m === 'signin' ? 'Sign in' : 'Sign up'}
                    </button>
                  ))}
                </div>
                <form onSubmit={onSubmit} className="grid gap-3">
                  {mode === 'signup' && <Field label="Display name" type="text" value={displayName} onChange={setDisplayName} placeholder="Optional" />}
                  <Field label="Email" type="email" value={email} onChange={setEmail} placeholder="you@example.com" required autoFocus />
                  <Field label="Password" type="password" value={password} onChange={setPassword} placeholder="••••••••" required minLength={6} />
                  {errorBox}
                  <div className="mt-1">{submit(mode === 'signin' ? 'Sign in' : 'Create account')}</div>
                </form>
                <button type="button" onClick={onGoogle} disabled={submitting} className="btn !h-8 w-full -mt-1.5">
                  <GoogleGlyph />
                  {googlePending && window.nexusDesktop ? 'Finish in your browser…' : 'Continue with Google'}
                </button>
              </>
            )}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  );
};

const Field = ({ label, type, value, onChange, placeholder, required, minLength, autoFocus }: {
  label: string; type: string; value: string; onChange: (v: string) => void;
  placeholder?: string; required?: boolean; minLength?: number; autoFocus?: boolean;
}) => (
  <label className="grid gap-1.5">
    <span className="caps">{label}</span>
    <input type={type} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder}
           required={required} minLength={minLength} autoFocus={autoFocus} className="field" />
  </label>
);

const GoogleGlyph = () => (
  <svg width="14" height="14" viewBox="0 0 48 48">
    <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3c-1.6 4.7-6 8-11.3 8-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/>
    <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.6 16 18.9 13 24 13c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/>
    <path fill="#4CAF50" d="M24 44c5.2 0 9.8-2 13.3-5.2l-6.1-5.2C29.1 35.2 26.7 36 24 36c-5.2 0-9.7-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/>
    <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.4-2.3 4.4-4.2 5.7l6.1 5.2C40.8 35.7 44 30.3 44 24c0-1.3-.1-2.4-.4-3.5z"/>
  </svg>
);

const prettyError = (code?: string): string | null => {
  if (!code) return null;
  const map: Record<string, string> = {
    'auth/email-already-in-use': 'That email is already registered. Try signing in.',
    'auth/invalid-email':        'That email address looks malformed.',
    'auth/weak-password':        'Password too weak — use at least 6 characters.',
    'auth/invalid-credential':   'Invalid email or password.',
    'auth/user-not-found':       'No account matches that email.',
    'auth/wrong-password':       'Incorrect password.',
    'auth/too-many-requests':    'Too many attempts — try again later.',
    'auth/popup-closed-by-user': 'Sign-in was cancelled.',
    'auth/operation-not-allowed':'This sign-in method is disabled in Firebase Console.',
  };
  return map[code] || null;
};
