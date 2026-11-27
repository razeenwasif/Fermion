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
import {
  MessageSquare, Send, Bug, Sparkles, MessageCircle,
  Check, CircleDashed, Activity, AlertTriangle, Loader2,
} from 'lucide-react';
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

const STATUS_META: Record<FeedbackStatus, { label: string; icon: LucideIcon; cls: string }> = {
  open:     { label: 'Open',     icon: CircleDashed, cls: 'text-zinc-400 bg-zinc-500/10 ring-zinc-500/20' },
  triaged:  { label: 'Triaged',  icon: Activity,     cls: 'text-cyan-300 bg-cyan-500/10 ring-cyan-500/30' },
  resolved: { label: 'Resolved', icon: Check,        cls: 'text-emerald-300 bg-emerald-500/10 ring-emerald-500/30' },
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
      <section className="glass-panel rounded-2xl p-6 text-[12px] text-oracle-muted leading-relaxed">
        <p className="text-sm text-white font-medium mb-1">Sign in to submit feedback</p>
        <p>Use the Sign in command (⌘K → Sign in) to authenticate, then come back here.</p>
      </section>
    );
  }

  return (
    <section className="glass-panel rounded-2xl p-5 sm:p-6 flex flex-col gap-4">
      <header>
        <h2 className="text-base font-semibold text-white">Send feedback</h2>
        <p className="text-[11px] text-oracle-muted mt-0.5">
          Bugs, feature requests, anything else. Submissions are private to you and admin; you can see your own history below.
        </p>
      </header>

      {/* category radio */}
      <div>
        <label className="text-[10px] font-semibold uppercase tracking-[0.18em] text-oracle-muted mb-2 block">Category</label>
        <div className="grid grid-cols-3 gap-2">
          {CATEGORIES.map((c) => {
            const Icon = c.icon;
            const active = category === c.id;
            return (
              <button
                key={c.id}
                type="button"
                onClick={() => setCategory(c.id)}
                disabled={busy}
                className={`flex flex-col items-center gap-1.5 px-3 py-2.5 rounded-lg border transition-colors ${
                  active
                    ? 'bg-oracle-accent/15 border-oracle-accent/40 text-white'
                    : 'bg-white/[0.03] border-white/10 text-oracle-muted hover:text-white hover:border-white/20'
                }`}
                title={c.description}
              >
                <Icon size={14} />
                <span className="text-[11px] font-bold uppercase tracking-widest">{c.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* title */}
      <div>
        <label className="text-[10px] font-semibold uppercase tracking-[0.18em] text-oracle-muted mb-2 block">Title</label>
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          disabled={busy}
          maxLength={120}
          placeholder="Short summary"
          className="w-full px-3 py-2 rounded-lg bg-white/[0.04] border border-white/10 text-sm text-white outline-none focus:border-oracle-accent/60"
        />
      </div>

      {/* message */}
      <div>
        <label className="text-[10px] font-semibold uppercase tracking-[0.18em] text-oracle-muted mb-2 block">Details</label>
        <textarea
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          disabled={busy}
          maxLength={4000}
          rows={6}
          placeholder="What happened? Steps to reproduce, expected vs. actual, anything that helps."
          className="w-full px-3 py-2 rounded-lg bg-white/[0.04] border border-white/10 text-sm text-white outline-none focus:border-oracle-accent/60 font-mono leading-relaxed resize-y"
        />
        <p className="text-[10px] text-oracle-muted/60 mt-1 text-right">{message.length} / 4000</p>
      </div>

      {error && (
        <p className="text-[12px] text-rose-300 px-3 py-2 rounded-lg bg-rose-500/10 border border-rose-500/20 break-words">
          <AlertTriangle size={12} className="inline mr-1" />
          {error}
        </p>
      )}
      {success && (
        <p className="text-[12px] text-emerald-300 px-3 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/20">
          <Check size={12} className="inline mr-1" />
          Thanks — feedback submitted.
        </p>
      )}

      <footer className="flex items-center justify-end gap-2">
        <button
          onClick={submit}
          disabled={!canSubmit || busy}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-[11px] font-bold uppercase tracking-widest bg-oracle-accent text-white hover:bg-oracle-accent/90 disabled:bg-white/[0.05] disabled:text-oracle-muted disabled:cursor-not-allowed transition-colors"
        >
          {busy ? <Loader2 size={11} className="animate-spin" /> : <Send size={11} />}
          {busy ? 'Sending…' : 'Submit feedback'}
        </button>
      </footer>
    </section>
  );
};


// ─── history list ────────────────────────────────────────────────────────
const FeedbackRow = ({ item, isAdminView }: { item: Feedback; isAdminView: boolean }) => {
  const Cat = CATEGORIES.find((c) => c.id === item.category)?.icon || MessageCircle;
  const status = STATUS_META[item.status];
  const StatusIcon = status.icon;
  return (
    <article className="glass-panel rounded-xl p-4 flex flex-col gap-2">
      <header className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 mb-1">
            <Cat size={12} className="text-oracle-muted shrink-0" />
            <h3 className="text-sm font-semibold text-white truncate">{item.title}</h3>
          </div>
          <p className="text-[10px] text-oracle-muted">
            {fmtRelative(item.submitted_at_ms)}
            {isAdminView && item.user_email && <> · <span className="font-mono">{item.user_email}</span></>}
          </p>
        </div>
        <span className={`inline-flex items-center gap-1 text-[10px] uppercase tracking-[0.18em] font-medium rounded-full px-2 py-0.5 ring-1 shrink-0 ${status.cls}`}>
          <StatusIcon size={10} />
          {status.label}
        </span>
      </header>
      <p className="text-[12px] text-oracle-muted leading-relaxed whitespace-pre-wrap break-words">{item.message}</p>
    </article>
  );
};

const FeedbackHistory = () => {
  const { user, isAdmin } = useAuth();
  // Admin sees everyone's feedback for triage; non-admin sees only their own.
  const { feedback, loading, error } = useFeedback(!isAdmin);

  if (!user) return null;
  if (loading) {
    return (
      <section className="glass-panel rounded-2xl p-6 text-[12px] text-oracle-muted flex items-center gap-2">
        <Loader2 size={14} className="animate-spin" />
        Loading {isAdmin ? 'all feedback' : 'your feedback'}…
      </section>
    );
  }
  if (error) {
    return (
      <section className="glass-panel rounded-2xl p-5 text-rose-300 text-[12px]">
        Failed to load feedback: {error}
      </section>
    );
  }
  if (feedback.length === 0) {
    return (
      <section className="text-[12px] text-oracle-muted text-center py-6 opacity-70">
        {isAdmin ? 'No feedback submitted yet.' : 'You haven\'t submitted any feedback yet.'}
      </section>
    );
  }

  return (
    <section className="flex flex-col gap-3">
      <header className="flex items-center gap-2 text-[11px] uppercase tracking-[0.22em] text-oracle-muted">
        <MessageSquare size={12} className="text-oracle-accent opacity-80" />
        {isAdmin ? <>All feedback <span className="text-oracle-muted/60">· {feedback.length}</span></> : <>Your history <span className="text-oracle-muted/60">· {feedback.length}</span></>}
      </header>
      <div className="grid grid-cols-1 gap-3">
        {feedback.map((f) => <FeedbackRow key={f.id} item={f} isAdminView={!!isAdmin} />)}
      </div>
    </section>
  );
};


// ─── tab entry ───────────────────────────────────────────────────────────
export const FeedbackView = () => (
  <div className="flex flex-col gap-8 max-w-3xl">
    <header>
      <h1 className="text-2xl font-extralight text-white mb-1 italic tracking-tight">Feedback</h1>
      <p className="text-[10px] text-oracle-muted uppercase tracking-[0.3em] font-black opacity-40">
        Bugs · feature requests · anything else
      </p>
    </header>
    <FeedbackForm />
    <FeedbackHistory />
  </div>
);
