import { useState, useRef, useEffect, useLayoutEffect } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { LogIn, LogOut, ChevronsUpDown, Crown, ShieldCheck, Eye, Sparkles, User as UserIcon, Check } from 'lucide-react';
import { useAuth, tierMeta } from '../lib/auth';
import type { Tier } from '../lib/auth';
import { AuthModal } from './AuthModal';

// The account row at the foot of the sidebar; its menu opens upwards.

interface AccountMenuProps {
  onCancelSubscription?: () => void;
}

export const AccountMenu = ({ onCancelSubscription }: AccountMenuProps = {}) => {
  const { user, loading, realTier, effectiveTier, isAdmin, viewingAs, signOut, viewAsTier, upgradeTier } = useAuth();
  const [authOpen, setAuthOpen] = useState(false);
  const [authMode, setAuthMode] = useState<'signin' | 'signup'>('signin');
  const [menuOpen, setMenuOpen] = useState(false);
  const anchorRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [menuPos, setMenuPos] = useState<{ bottom: number; left: number } | null>(null);

  // Recompute the menu's position when opened, and on window resize while open
  useLayoutEffect(() => {
    if (!menuOpen) return;
    const update = () => {
      const r = anchorRef.current?.getBoundingClientRect();
      if (r) setMenuPos({ bottom: window.innerHeight - r.top + 6, left: r.left });
    };
    update();
    window.addEventListener('resize', update);
    window.addEventListener('scroll', update, true);
    return () => {
      window.removeEventListener('resize', update);
      window.removeEventListener('scroll', update, true);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (menuRef.current?.contains(target)) return;
      if (anchorRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenuOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  }, [menuOpen]);

  if (loading) return <div className="h-[42px] rounded-[9px] bg-[var(--v-s1)] animate-pulse" />;

  if (!user) {
    return (
      <>
        <button type="button" onClick={() => { setAuthMode('signin'); setAuthOpen(true); }} className="btn btn-primary w-full">
          <LogIn size={13} />
          Sign in
        </button>
        <AuthModal open={authOpen} initialMode={authMode} onClose={() => setAuthOpen(false)} />
      </>
    );
  }

  const meta = tierMeta[effectiveTier];
  const initials = (user.displayName || user.email || '?')
    .split(/[ @.]/).filter(Boolean).slice(0, 2)
    .map(s => s[0]?.toUpperCase()).join('');
  const viewing = isAdmin && !!viewingAs && viewingAs !== 'admin';
  const tierButton = (t: Tier, active: boolean, onClick: () => void) => (
    <button key={t} type="button" onClick={onClick} aria-pressed={active}
            className={`flex items-center gap-2 h-7 px-2.5 rounded-md text-[12px] transition-colors duration-100 ${active ? 'bg-[var(--v-active)] text-oracle-text' : 'text-[var(--v-dim)] hover:bg-[var(--v-s2)] hover:text-oracle-text'}`}>
      <span className="w-1.5 h-1.5 rounded-full" style={{ background: tierMeta[t].color }} />
      {tierMeta[t].label}
      {active && <Check size={11} className="ml-auto text-oracle-accent" />}
    </button>
  );
  const menuItem = 'w-full flex items-center gap-2.5 h-[30px] px-2.5 rounded-md text-left text-[12.5px] transition-colors duration-100 hover:bg-[var(--v-s2)]';

  return (
    <>
      <button
        ref={anchorRef}
        type="button"
        onClick={() => setMenuOpen((v) => !v)}
        aria-label="Account"
        aria-expanded={menuOpen}
        className={`w-full flex items-center gap-2.5 px-2 h-[42px] rounded-[9px] text-left transition-colors duration-100 ${menuOpen ? 'bg-[var(--v-active)]' : 'hover:bg-[var(--v-s2)]'}`}
      >
        <span className="w-6 h-6 rounded-full grid place-items-center text-[10px] font-semibold flex-none" style={{ background: meta.bg, color: meta.color }}>
          {initials || <UserIcon size={12} />}
        </span>
        <span className="min-w-0 flex-1 leading-tight">
          <span className="block text-[12px] text-oracle-text truncate">{user.displayName || user.email}</span>
          <span className="block text-[10.5px] text-[var(--v-faint)]">{meta.label}{viewing && ' · viewing as'}</span>
        </span>
        <ChevronsUpDown size={12} className="text-[var(--v-faint)] flex-none" />
      </button>

      {createPortal(
        <AnimatePresence>
          {menuOpen && menuPos && (
            <motion.div
              ref={menuRef}
              initial={{ opacity: 0, y: 4, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 4, scale: 0.98 }}
              transition={{ duration: 0.14, ease: 'easeOut' }}
              style={{ position: 'fixed', bottom: menuPos.bottom, left: menuPos.left, transformOrigin: 'bottom left' }}
              className="float w-[272px] p-1.5 z-[300]"
            >
              <div className="px-2.5 pt-2 pb-3">
                <p className="text-[13px] font-semibold truncate">{user.displayName || user.email}</p>
                {user.displayName && <p className="text-[11px] text-[var(--v-dim)] mt-0.5 truncate">{user.email}</p>}
                <div className="mt-2.5 flex items-center gap-2">
                  <span className="pill" style={{ color: tierMeta[realTier].color, background: tierMeta[realTier].bg }}>{tierMeta[realTier].label}</span>
                  <span className="flex-1" />
                  {realTier !== 'admin' && realTier !== 'pro' && (
                    <button type="button" onClick={() => { upgradeTier('pro'); }} className="btn btn-accent !h-6"><Crown size={11} />Upgrade</button>
                  )}
                  {(realTier === 'pro' || realTier === 'field') && onCancelSubscription && (
                    <button type="button" onClick={() => { setMenuOpen(false); onCancelSubscription(); }} className="btn btn-ghost !h-6"
                            title="Cancel your subscription and drop back to Free">Cancel plan</button>
                  )}
                </div>
                <p className="text-[11px] text-[var(--v-dim)] mt-2 leading-snug">{tierMeta[realTier].description}</p>
              </div>

              {/* Admin: see the app as another tier would */}
              {isAdmin && (
                <div className="pb-2">
                  <div className="section-label flex items-center gap-1.5 px-2.5 pb-1.5"><Eye size={11} />View as</div>
                  <div className="grid grid-cols-2 gap-0.5">
                    {(['free', 'pro', 'field', 'admin'] as Tier[]).map((t) => tierButton(t, (viewingAs ?? 'admin') === t, () => viewAsTier(t === 'admin' ? null : t)))}
                  </div>
                </div>
              )}

              {/* QA: quick tier switcher (non-admin), temporary until real billing exists */}
              {!isAdmin && (
                <div className="pb-2">
                  <div className="section-label flex items-center gap-1.5 px-2.5 pb-1.5"><Sparkles size={11} />Dev · set tier</div>
                  <div className="grid grid-cols-3 gap-0.5">
                    {(['free', 'pro', 'field'] as const).map((t) => tierButton(t, realTier === t, () => upgradeTier(t)))}
                  </div>
                </div>
              )}

              <button type="button" className={`${menuItem} text-[var(--v-dim)]`}>
                <ShieldCheck size={13} />
                Account & Billing
                <span className="ml-auto text-[10.5px] text-[var(--v-faint)]">Soon</span>
              </button>
              <button type="button" onClick={() => { setMenuOpen(false); signOut(); }} className={`${menuItem} text-[var(--v-err)]`}>
                <LogOut size={13} />
                Sign out
              </button>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body
      )}
    </>
  );
};
