/**
 * Feedback — user-submitted bug reports, feature requests, general comments.
 *
 * Two views in one component:
 *   • Form (top): everyone gets this. Category radio + title + message +
 *     submit. Validation is local; rules also enforce.
 *   • History (below): non-admin users see their own submissions. Admin
 *     sees ALL submissions (triage view), grouped by status.
 *
 * Backed by /feedback Firestore collection — see src/lib/feedback.ts.
 */

import { useState } from 'react';
import { Send, Bug, Sparkles, MessageCircle, Check, AlertTriangle, Loader2 } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import {
  submitFeedback, useFeedback,
  type FeedbackCategory, type FeedbackStatus, type Feedback,
} from '../lib/feedback';
import { useAuth } from '../lib/auth';


const CATEGORIES: { id: FeedbackCategory; label: string; icon: LucideIcon; description: string }[] = [
  { id: 'bug',     label: 'Bug',     icon: Bug,           description: 'Something broken' },
  { id: 'feature', label: 'Feature', icon: Sparkles,      description: 'Something missing' },
  { id: 'general', label: 'General', icon: MessageCircle, description: 'Anything else' },
];

const STATUS_META: Record<FeedbackStatus, { label: string; cls: string }> = {
  open:     { label: 'Open',     cls: '' },
  triaged:  { label: 'Triaged',  cls: '!text-oracle-accent !bg-oracle-accent/[0.12]' },
  resolved: { label: 'Resolved', cls: '!text-[var(--v-ok)] !bg-[var(--v-ok)]/[0.12]' },
};

const fmtRelative = (ms: number): string => {
  if (!ms) return '—';
  const diff = Math.max(0, Date.now() - ms);
  if (diff < 60_000)     return `${Math.max(1, Math.floor(diff / 1000))}s ago`;
  if (diff < 3_600_000)  return `${Math.floor(diff / 60_000)}m ago`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)}h ago`;
  return `${Math.floor(diff / 86_400_000)}d ago`;
};


// ─── form ────────────────────────────────────────────────────────────────
const FeedbackForm = ({ onSubmitted }: { onSubmitted?: () => void }) => {
  const { user } = useAuth();
  const [category, setCategory] = useState<FeedbackCategory>('general');
  const [title, setTitle]       = useState('');
  const [message, setMessage]   = useState('');
  const [busy, setBusy]         = useState(false);
  const [error, setError]       = useState<string | null>(null);
  const [success, setSuccess]   = useState(false);

  const canSubmit = !!user && title.trim().length >= 3 && message.trim().length >= 10;

  const submit = async () => {
    if (!canSubmit || busy) return;
    setBusy(true);
    setError(null);
    try {
      await submitFeedback({ category, title, message });
      setTitle(''); setMessage(''); setCategory('general');
      setSuccess(true);
      setTimeout(() => setSuccess(false), 4000);
      onSubmitted?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!user) {
    return (
      <section className="panel p-4">
        <p className="text-[13px] font-semibold">Sign in to send feedback</p>
        <p className="text-[12.5px] text-[var(--v-dim)] mt-1">Use the button at the bottom of the sidebar, or ⌘K and “Sign in”, then come back here.</p>
      </section>
    );
  }

  return (
    <section className="panel p-4 grid gap-4">
      <p className="text-[12.5px] text-[var(--v-dim)] leading-relaxed">Bugs, feature requests, anything else. Only you and the admin can see what you send.</p>

      <div className="grid gap-1.5 justify-items-start">
        <span className="caps">Category</span>
        <div className="seg" role="group" aria-label="Category">
          {CATEGORIES.map((c) => (
            <button key={c.id} type="button" aria-pressed={category === c.id} onClick={() => setCategory(c.id)} disabled={busy} title={c.description}
                    className="inline-flex items-center gap-1.5"><c.icon size={12} />{c.label}</button>
          ))}
        </div>
      </div>

      <label className="grid gap-1.5">
        <span className="caps">Title</span>
        <input type="text" value={title} onChange={(e) => setTitle(e.target.value)} disabled={busy} maxLength={120} placeholder="Short summary" className="field" />
      </label>

      <label className="grid gap-1.5">
        <span className="caps">Details</span>
        <textarea value={message} onChange={(e) => setMessage(e.target.value)} disabled={busy} maxLength={4000} rows={6}
                  placeholder="What happened? Steps to reproduce, expected vs. actual, anything that helps." className="field !resize-y" />
      </label>

      {error && (
        <p role="alert" className="flex items-start gap-2 text-[12px] text-[var(--v-err)] px-3 py-2 rounded-lg bg-[var(--v-err)]/10 break-words"><AlertTriangle size={13} className="flex-none mt-0.5" />{error}</p>
      )}

      <footer className="flex items-center gap-3">
        <span className="text-[11.5px] text-[var(--v-faint)] tabular-nums">{message.length} / 4000</span>
        {success && <span role="status" className="flex items-center gap-1.5 text-[12px] text-[var(--v-ok)]"><Check size={13} />Thanks, feedback sent.</span>}
        <button type="button" onClick={submit} disabled={!canSubmit || busy} className="btn btn-primary ml-auto">
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Send size={12} />}
          {busy ? 'Sending…' : 'Send feedback'}
        </button>
      </footer>
    </section>
  );
};


// ─── history list ────────────────────────────────────────────────────────
const FeedbackRow = ({ item, isAdminView }: { item: Feedback; isAdminView: boolean }) => {
  const Cat = CATEGORIES.find((c) => c.id === item.category)?.icon || MessageCircle;
  const status = STATUS_META[item.status];
  return (
    <article className="panel px-4 py-3.5">
      <header className="flex items-center gap-2">
        <Cat size={13} className="text-[var(--v-dim)] flex-none" />
        <h3 className="text-[13px] font-semibold truncate flex-1">{item.title}</h3>
        <span className={`pill flex-none ${status.cls}`}>{status.label}</span>
      </header>
      <p className="text-[12.5px] text-oracle-muted leading-relaxed whitespace-pre-wrap break-words mt-1.5">{item.message}</p>
      <p className="text-[11px] text-[var(--v-faint)] mt-2">{fmtRelative(item.submitted_at_ms)}{isAdminView && item.user_email && ` · ${item.user_email}`}</p>
    </article>
  );
};

const FeedbackHistory = () => {
  const { user, isAdmin } = useAuth();
  // Admin sees everyone's feedback for triage; non-admin sees only their own.
  const { feedback, loading, error } = useFeedback(!isAdmin);

  if (!user) return null;
  if (loading) return <p className="flex items-center gap-2 px-1 text-[12.5px] text-[var(--v-dim)]"><Loader2 size={13} className="animate-spin" />Loading {isAdmin ? 'all feedback' : 'your feedback'}…</p>;
  if (error) return <p role="alert" className="px-3.5 py-2.5 rounded-[9px] bg-[var(--v-err)]/10 text-[12.5px] text-[var(--v-err)]">Couldn't load feedback: {error}</p>;
  if (feedback.length === 0) return <p className="px-1 text-[12.5px] text-[var(--v-faint)]">{isAdmin ? 'No feedback yet.' : "You haven't sent any feedback yet."}</p>;

  return (
    <section className="grid gap-2.5">
      <h2 className="px-1 text-[13px] font-semibold">{isAdmin ? 'All feedback' : 'Your feedback'} <span className="font-normal text-[var(--v-faint)] tabular-nums">{feedback.length}</span></h2>
      {feedback.map((f) => <FeedbackRow key={f.id} item={f} isAdminView={!!isAdmin} />)}
    </section>
  );
};


// ─── tab entry ───────────────────────────────────────────────────────────
export const FeedbackView = () => (
  <div className="grid content-start gap-5 max-w-[640px] mx-auto pt-4 pb-10">
    <FeedbackForm />
    <FeedbackHistory />
  </div>
);
