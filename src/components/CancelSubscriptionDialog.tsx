import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { X, Check, Loader2 } from 'lucide-react';
import { useAuth, tierMeta } from '../lib/auth';

interface Props {
  open: boolean;
  onClose: () => void;
}

type Stage = 'confirm' | 'submitting' | 'done' | 'error';

const WHAT_YOU_LOSE: Record<'pro' | 'field', string[]> = {
  pro:   [
    'Fermion-Pro Cloud Relay remote access',
    'iOS push notifications & Face ID ticket approvals',
    'Cloud artifact sync beyond 30 MB',
    'Notarized desktop auto-updates',
  ],
  field: [
    'Multi-user RBAC & per-user GPU quotas',
    'Fermion-Pro Cloud Relay remote access',
    'iOS push notifications & Face ID ticket approvals',
    'Cloud artifact sync beyond 30 MB',
  ],
};

export const CancelSubscriptionDialog = ({ open, onClose }: Props) => {
  const { realTier, cancelSubscription } = useAuth();
  const [stage, setStage] = useState<Stage>('confirm');
  const [errorMessage, setErrorMessage] = useState<string>('');
  const cancellableTier: 'pro' | 'field' | null =
    realTier === 'pro' ? 'pro' : realTier === 'field' ? 'field' : null;

  // Reset whenever opened (or whenever the user's actual tier changes
  // mid-flight to e.g. 'free' via the dev quick-switcher).
  const resetKey = `${open}:${realTier}`;
  const [lastKey, setLastKey] = useState(resetKey);
  if (resetKey !== lastKey) {
    setLastKey(resetKey);
    if (open) { setStage('confirm'); setErrorMessage(''); }
  }

  // Close on Escape.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const confirm = async () => {
    setStage('submitting');
    setErrorMessage('');
    try {
      await cancelSubscription();
      setStage('done');
      // Close the dialog after a brief acknowledgement so the menu can
      // re-render against the new tier.
      setTimeout(() => onClose(), 1600);
    } catch (e) {
      setStage('error');
      setErrorMessage(e instanceof Error ? e.message : String(e));
    }
  };

  if (!open) return null;

  return createPortal(
    <AnimatePresence>
      <motion.div
        initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
        transition={{ duration: 0.14 }}
        className="fixed inset-0 z-[320] flex items-center justify-center p-4 bg-black/60"
        onClick={onClose}
      >
        <motion.div
          role="dialog" aria-modal="true" aria-label="Cancel subscription"
          initial={{ opacity: 0, scale: 0.97 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, scale: 0.97 }}
          transition={{ duration: 0.16, ease: 'easeOut' }}
          onClick={(e) => e.stopPropagation()}
          className="float w-full max-w-[420px] p-5 grid gap-4"
        >
          <div className="flex items-start gap-3">
            <div className="min-w-0 flex-1">
              <h2 className="text-[15px] font-semibold tracking-[-0.01em]">Cancel subscription</h2>
              {stage === 'confirm' && cancellableTier && (
                <p className="text-[12.5px] text-[var(--v-dim)] mt-1 leading-relaxed">
                  Your account moves from {tierMeta[cancellableTier].label} to Free immediately. You can upgrade again at any time from the account menu or ⌘K.
                </p>
              )}
            </div>
            <button type="button" onClick={onClose} disabled={stage === 'submitting'} className="btn btn-ghost btn-icon -mt-1 -mr-1.5" aria-label="Close"><X size={14} /></button>
          </div>

          {stage === 'confirm' && cancellableTier && (
            <>
              <div className="rounded-lg bg-[var(--v-s2)] px-3.5 py-3">
                <p className="caps mb-2">You will lose access to</p>
                <ul className="grid gap-1.5">
                  {WHAT_YOU_LOSE[cancellableTier].map((line) => (
                    <li key={line} className="flex gap-2 text-[12.5px] leading-snug"><X size={12} className="flex-none mt-[2px] text-[var(--v-faint)]" />{line}</li>
                  ))}
                </ul>
              </div>
              <p className="text-[11.5px] text-[var(--v-faint)]">Your account, journal, and any saved API keys are unaffected.</p>
            </>
          )}
          {stage === 'confirm' && !cancellableTier && (
            <p className="text-[12.5px] text-[var(--v-dim)]">You're already on the Free tier, so there's nothing to cancel.</p>
          )}
          {stage === 'submitting' && (
            <div className="flex items-center gap-2.5 text-[12.5px] text-oracle-muted"><Loader2 size={14} className="animate-spin" />Updating your subscription…</div>
          )}
          {stage === 'done' && (
            <div className="flex items-center gap-2.5 text-[12.5px]"><Check size={14} className="text-[var(--v-ok)]" />Subscription cancelled. You're now on the Free tier.</div>
          )}
          {stage === 'error' && (
            <div role="alert" className="rounded-lg bg-[var(--v-err)]/10 px-3 py-2.5">
              <p className="text-[12.5px] font-medium text-[var(--v-err)]">Cancellation failed</p>
              <p className="mt-1 font-mono text-[11px] leading-relaxed text-oracle-muted break-words">{errorMessage}</p>
            </div>
          )}

          <div className="flex justify-end gap-2">
            {stage === 'confirm' && (
              <>
                <button type="button" onClick={onClose} className="btn">Keep {cancellableTier ? tierMeta[cancellableTier].label : 'subscription'}</button>
                <button type="button" onClick={confirm} disabled={!cancellableTier} className="btn btn-danger">Cancel subscription</button>
              </>
            )}
            {stage === 'submitting' && <button type="button" disabled className="btn btn-danger">Cancelling…</button>}
            {(stage === 'done' || stage === 'error') && <button type="button" onClick={onClose} className="btn">Close</button>}
          </div>
        </motion.div>
      </motion.div>
    </AnimatePresence>,
    document.body,
  );
};
