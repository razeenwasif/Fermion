import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { AnimatePresence, motion } from 'framer-motion';
import { Search } from 'lucide-react';
import { NAV_GROUPS } from '../../lib/nav';
import type { FleetSummary } from '../../lib/fleetSummary';
import { SITE_HOSTNAME } from '../../lib/site';
import { HAS_WINDOW_BUTTONS } from '../../lib/desktop';
import { NexusMark } from '../NexusMark';
import { AccountMenu } from '../AccountMenu';

// The app's navigation, laid out like its sibling apps': the app and its cluster
// at the top, ⌘K search, grouped pages, then the connection and the account at the bottom. Wide
// windows show it as a collapsible column; narrow ones as a drawer with the same contents.

const SIDEBAR_WIDTH = 228;

interface SidebarProps {
  activeTab: string;
  onSelect: (tab: string) => void;
  /** A count beside a page's name (Mission: runs in flight). */
  counts?: Partial<Record<string, number>>;
  fleet: FleetSummary;
  fleetLoading: boolean;
  fleetError: string | null;
  activeRuns: number;
  onOpenPalette: () => void;
  onCancelSubscription: () => void;
}

/** Where the desktop app puts the window buttons: the shell (Fermion-Pro, electron/main.cjs) finds this by
 *  `data-app-titlebar` and centres them on it. It stays mounted at the window's top-left whether or not
 *  the sidebar shows, so the buttons never move. */
export const WindowStrip = () => <div data-app-titlebar data-app-drag aria-hidden className="absolute left-0 top-0 z-40 w-[92px] h-[46px] max-w-full" />;

const SidebarBody = ({ activeTab, onSelect, counts = {}, fleet, fleetLoading, fleetError, activeRuns, onOpenPalette, onCancelSubscription }: SidebarProps) => {
  const conn = fleetError
    ? { color: 'var(--v-err)', live: false, label: /permission|sign in/i.test(fleetError) ? 'Sign in to see the fleet' : 'Fleet unavailable', title: fleetError }
    : fleetLoading
      ? { color: 'var(--v-warn)', live: true, label: 'Connecting…', title: 'Waiting for the coordinator' }
      : { color: 'var(--v-ok)', live: true, label: 'Live', title: 'Receiving updates from the coordinator' };
  const nodes = fleetError || fleetLoading ? 'cluster' : fleet.podsTotal === 0 ? 'no nodes yet' : `${fleet.podsUp} of ${fleet.podsTotal} nodes up`;
  return (
    <>
      <div className="flex items-center gap-2.5 px-2.5 pb-3">
        <span className="w-[26px] h-[26px] rounded-[7px] grid place-items-center flex-none bg-oracle-accent text-[var(--v-on-accent)]"><NexusMark size={15} /></span>
        <span className="min-w-0 leading-tight">
          <span className="block text-[13px] font-semibold tracking-[-0.01em]">Fermion</span>
          <span className="block font-mono text-[10.5px] text-[var(--v-faint)] truncate">{nodes}</span>
        </span>
      </div>

      <button type="button" onClick={onOpenPalette} className="mx-0.5 mb-3 flex items-center gap-2 h-[30px] px-2.5 rounded-lg bg-[var(--v-s1)] hover:bg-[var(--v-s2)] text-[12px] text-[var(--v-faint)] transition-colors duration-100">
        <Search size={13} className="flex-none" />
        <span className="flex-1 text-left">Search</span>
        <kbd className="font-mono text-[10px]">⌘K</kbd>
      </button>

      <nav aria-label="Primary" className="flex-1 min-h-0 overflow-y-auto no-scrollbar">
        {NAV_GROUPS.map((group) => (
          <div key={group.label} className="pb-3.5">
            <div className="section-label px-2.5 pb-1.5">{group.label}</div>
            {group.items.map((it) => {
              const on = it.id === activeTab, n = counts[it.id] ?? 0;
              return (
                <button key={it.id} type="button" onClick={() => onSelect(it.id)} aria-label={it.label} aria-current={on ? 'page' : undefined} title={it.description}
                        className={`w-full flex items-center gap-2.5 h-[30px] px-2.5 my-px rounded-lg text-[13px] text-left transition-colors duration-100 ${
                          on ? 'bg-[var(--v-active)] text-oracle-text font-medium' : 'text-oracle-muted hover:bg-[var(--v-s2)] hover:text-oracle-text'}`}>
                  <it.icon size={14} strokeWidth={1.8} className={`flex-none ${on ? 'text-oracle-accent' : 'text-[var(--v-dim)]'}`} />
                  <span className="flex-1 truncate">{it.label}</span>
                  {n > 0 && <span className="font-mono text-[10.5px] text-[var(--v-dim)] tabular-nums" aria-label={`${n} in flight`}>{n}</span>}
                </button>
              );
            })}
          </div>
        ))}
      </nav>

      <div className="grid grid-cols-1 gap-1.5 pt-2">
        <div className="rounded-[9px] bg-[var(--v-s1)] px-2.5 py-2" title={conn.title}>
          <div className="flex items-center gap-2 text-[12px] font-medium">
            <span className={`w-1.5 h-1.5 rounded-full flex-none ${conn.live ? 'animate-nexus-breathe' : ''}`} style={{ background: conn.color }} />
            <span className="truncate">{conn.label}</span>
          </div>
          {!fleetError && !fleetLoading && (
            <div className="mt-1 pl-3.5 text-[11px] text-[var(--v-faint)] tabular-nums">
              {fleet.devicesBusy} of {fleet.devicesTotal} GPUs busy · {activeRuns} run{activeRuns === 1 ? '' : 's'}
            </div>
          )}
          <div className="mt-1 pl-3.5 font-mono text-[10px] text-[var(--v-faint)] truncate"
               title={window.nexusDesktop ? `Built ${new Date(__BUILD__.at).toLocaleString()} on ${__BUILD__.host}` : undefined}>
            {window.nexusDesktop ? `build ${__BUILD__.commit} · ${__BUILD__.host}` : SITE_HOSTNAME}
          </div>
        </div>
        <AccountMenu onCancelSubscription={onCancelSubscription} />
      </div>
    </>
  );
};

/** The column. Collapsing slides it shut; its contents keep their width so nothing reflows on the way. */
export const Sidebar = ({ open, ...body }: SidebarProps & { open: boolean }) => (
  <aside className="hidden md:block flex-none overflow-hidden bg-[var(--v-side)] transition-[width] duration-[180ms] ease-out motion-reduce:transition-none"
         style={{ width: open ? SIDEBAR_WIDTH : 0 }} inert={!open}>
    <div className="h-full flex flex-col px-2.5 pb-2.5" style={{ width: SIDEBAR_WIDTH }}>
      <div data-app-drag className={`flex-none ${HAS_WINDOW_BUTTONS ? 'h-[48px]' : 'h-3'}`} />
      <SidebarBody {...body} />
    </div>
  </aside>
);

/** The same contents as a drawer, for narrow windows and phones. */
export const SidebarDrawer = ({ open, onClose, ...body }: SidebarProps & { open: boolean; onClose: () => void }) => {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  return createPortal(
    <AnimatePresence>
      {open && (
        <>
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.16 }}
                      onClick={onClose} className="fixed inset-0 z-[180] bg-black/60" aria-hidden />
          <motion.aside initial={{ x: '-100%' }} animate={{ x: 0 }} exit={{ x: '-100%' }} transition={{ duration: 0.18, ease: 'easeOut' }}
                        className={`fixed left-0 top-0 bottom-0 w-[min(280px,86vw)] z-[190] flex flex-col px-2.5 pb-2.5 bg-[var(--v-side)] shadow-[var(--v-float)] ${HAS_WINDOW_BUTTONS ? 'pt-[50px]' : 'pt-3.5'}`}>
            <SidebarBody {...body}
                         onSelect={(t) => { body.onSelect(t); onClose(); }}
                         onOpenPalette={() => { onClose(); body.onOpenPalette(); }} />
          </motion.aside>
        </>
      )}
    </AnimatePresence>,
    document.body,
  );
};
