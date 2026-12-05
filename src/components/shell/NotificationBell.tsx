import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AnimatePresence, motion } from 'framer-motion';
import { Bell, BellOff } from 'lucide-react';
import { useAuth } from '../../lib/auth';
import { ago, clearNotifications, markAllRead, markRead, sampleNotices, type Notice, type NoticeLevel } from '../../lib/notifications';
import { disablePush, enablePush, usePushState } from '../../lib/push';

// The title bar's bell (docs/PHASE5.md, 5d): the coordinator's notifications, newest
// first, with an unread count. Clicking one opens its run, sweep or Fleet. The footer
// turns on push for this browser; the Mac app shows them natively instead.

const DOT: Record<NoticeLevel, string> = {
  info: 'rgb(var(--nexus-accent))', success: 'var(--v-ok)', warn: 'var(--v-warn)', error: 'var(--v-err)',
};

interface Props { items: Notice[]; unread: number; onOpen: (n: Notice) => void }

export const NotificationBell = ({ items, unread, onOpen }: Props) => {
  const { user, isAdmin } = useAuth();
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [push, setPush] = usePushState();
  const [pushErr, setPushErr] = useState<string | null>(null);
  const anchor = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [now, setNow] = useState(0);

  useLayoutEffect(() => {
    if (!open) return;
    const update = () => {
      const r = anchor.current?.getBoundingClientRect();
      // Under the bell, but never past the screen's left edge on a phone.
      const width = Math.min(360, window.innerWidth - 24);
      if (r) setPos({ top: r.bottom + 8, right: Math.max(12, Math.min(window.innerWidth - r.right, window.innerWidth - width - 12)) });
      setNow(Date.now());
    };
    update();
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !anchor.current?.contains(t)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  }, [open]);

  if ((!user || !isAdmin) && !sampleNotices.length) return null;

  const pick = (n: Notice) => {
    if (!n.read) markRead(n.id);
    setOpen(false);
    onOpen(n);
  };
  const togglePush = async () => {
    if (!user) return;
    setPushErr(null);
    const was = push;
    setPush('busy');
    try {
      const next = was === 'on' ? await disablePush() : await enablePush(user.uid);
      setPush(next);
      if (next === 'blocked') setPushErr('This browser blocks notifications from Fermion. Allow them in its site settings, then try again.');
    } catch (e) {
      setPush(was);
      setPushErr(`Couldn't turn on push: ${e instanceof Error ? e.message : String(e)}`);
    }
  };
  const clear = async () => {
    if (!confirmClear) { setConfirmClear(true); setTimeout(() => setConfirmClear(false), 3000); return; }
    setConfirmClear(false);
    await clearNotifications(items).catch(() => {});
  };

  return (
    <>
      <button
        ref={anchor}
        onClick={() => setOpen((v) => !v)}
        className="relative w-9 h-9 rounded-full flex items-center justify-center text-oracle-muted hover:text-oracle-text hover:bg-white/[0.04]"
        aria-label={unread ? `Notifications, ${unread} unread` : 'Notifications'}
        aria-expanded={open}
      >
        <Bell size={15} />
        {unread > 0 && (
          <span className="absolute top-1 right-1 min-w-[15px] h-[15px] px-1 rounded-full text-[9.5px] font-semibold leading-[15px] text-center text-[#121218] bg-[rgb(var(--nexus-accent))] tabular-nums">
            {unread > 9 ? '9+' : unread}
          </span>
        )}
      </button>

      {createPortal(
        <AnimatePresence>
          {open && pos && (
            <motion.div
              ref={panel}
              initial={{ opacity: 0, y: -8, scale: 0.97 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -8, scale: 0.97 }}
              transition={{ duration: 0.15 }}
              style={{ position: 'fixed', top: pos.top, right: pos.right, width: 'min(360px, calc(100vw - 24px))' }}
              className="glass-panel rounded-2xl z-[300] shadow-[0_25px_60px_rgba(0,0,0,0.6)] flex flex-col max-h-[min(560px,calc(100dvh-90px))]"
              role="dialog"
              aria-label="Notifications"
            >
              <div className="flex items-center gap-2 px-4 pt-3.5 pb-2.5">
                <span className="text-[13px] font-medium">Notifications</span>
                {unread > 0 && <span className="text-[11px] text-[var(--v-dim)]">{unread} unread</span>}
                <span className="ml-auto flex items-center gap-1">
                  {unread > 0 && <button className="btn" onClick={() => markAllRead(items).catch(() => {})}>Mark all read</button>}
                  {items.length > 0 && <button className="btn" onClick={clear}>{confirmClear ? 'Click to clear all' : 'Clear'}</button>}
                </span>
              </div>

              <div className="flex-1 min-h-0 overflow-y-auto px-2 pb-2">
                {items.length === 0 ? (
                  <p className="px-3 py-8 text-center text-[12.5px] text-[var(--v-dim)]">
                    Nothing yet. A failed job, an ended sweep, a model that won't serve, a node offline for 10 minutes or a
                    <span className="font-mono"> wandb.alert</span> shows up here.
                  </p>
                ) : items.map((n) => (
                  <button
                    key={n.id}
                    onClick={() => pick(n)}
                    className={`w-full text-left grid grid-cols-[10px_minmax(0,1fr)] gap-x-2.5 gap-y-0.5 px-3 py-2.5 rounded-xl hover:bg-white/[0.04] ${n.read ? 'opacity-60' : ''}`}
                  >
                    <span className="mt-[5px] w-2 h-2 rounded-full" style={{ background: DOT[n.level] }} aria-hidden />
                    <span className="text-[12.5px] font-medium text-oracle-text leading-snug">{n.title}</span>
                    {n.body && <span className="col-start-2 text-[12px] text-[var(--v-dim)] leading-snug line-clamp-2">{n.body}</span>}
                    <span className="col-start-2 text-[10.5px] text-[var(--v-dim)]">{ago(n.created_ms, now || n.created_ms)}{n.node ? ` · ${n.node}` : ''}</span>
                  </button>
                ))}
              </div>

              <div className="border-t border-white/5 px-4 py-3 text-[11.5px] text-[var(--v-dim)] grid gap-1.5">
                {window.nexusDesktop ? (
                  <span>The Mac app also shows each new one as a macOS notification.</span>
                ) : push === 'unsupported' ? (
                  <span>This browser can't receive push notifications. The Mac app shows them natively.</span>
                ) : (
                  <span className="flex items-center gap-2">
                    {push === 'on' ? <Bell size={12} /> : <BellOff size={12} />}
                    <span className="flex-1">{push === 'on' ? 'Push is on for this browser, even with Fermion closed.' : 'Get these on this browser even with Fermion closed.'}</span>
                    <button className="btn" disabled={push === 'busy' || push === 'blocked'} onClick={togglePush}>
                      {push === 'on' ? 'Turn off' : push === 'busy' ? '…' : 'Turn on'}
                    </button>
                  </span>
                )}
                {(pushErr || push === 'blocked') && (
                  <span className="text-[var(--v-warn)]">{pushErr ?? 'This browser blocks notifications from Fermion. Allow them in its site settings.'}</span>
                )}
              </div>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  );
};
