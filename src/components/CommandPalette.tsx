import { useState, useEffect, useMemo, useRef } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { Sparkles,
  Search, ArrowUp, ArrowDown, CornerDownLeft,
  LayoutGrid, Play, BarChart3, Cpu, Terminal, GitCompareArrows,
  FlaskConical, Package, Network, BookOpen, MessageSquare,
  LogIn, LogOut, Eye, Crown,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useAuth, tierMeta } from '../lib/auth';
import type { Tier } from '../lib/auth';

export type PaletteAction =
  | { kind: 'tab'; tab: string }
  | { kind: 'signin' }
  | { kind: 'signout' }
  | { kind: 'viewAs'; tier: Tier | null }
  | { kind: 'upgrade'; tier: Exclude<Tier, 'admin'> }
  | { kind: 'startRun'; podId: string | null }
  | { kind: 'startSweep' }
  | { kind: 'cancelSubscription' };

interface CommandItem {
  id: string;
  group: string;
  label: string;
  description?: string;
  icon: LucideIcon;
  keywords?: string[];
  rightHint?: string;
  action: PaletteAction;
  danger?: boolean;
}

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onAction: (action: PaletteAction) => void;
}

export const CommandPalette = ({ open, onClose, onAction }: CommandPaletteProps) => {
  const { user, isAdmin, realTier, viewingAs } = useAuth();
  const [query, setQuery] = useState('');
  const [rawIdx, setSelectedIdx] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  // Build the canonical action list (depends on auth state)
  const items: CommandItem[] = useMemo(() => {
    const tabs: CommandItem[] = [
      { id: 't:cluster',      group: 'Go to', label: 'Fleet',        icon: LayoutGrid, keywords: ['gpu', 'cluster', 'silicon', 'fleet'], action: { kind: 'tab', tab: 'cluster' }, rightHint: 'G F' },
      { id: 't:mission',      group: 'Go to', label: 'Mission',      icon: Play,       keywords: ['training', 'jobs', 'queue'], action: { kind: 'tab', tab: 'mission' }, rightHint: 'G M' },
      { id: 't:sweeps',       group: 'Go to', label: 'Sweeps',       icon: FlaskConical, keywords: ['hyperparameter', 'sweep', 'grid', 'trials', 'tune', 'tuning'], action: { kind: 'tab', tab: 'sweeps' }, rightHint: 'G S' },
      { id: 't:compare',      group: 'Go to', label: 'Compare runs', icon: GitCompareArrows, keywords: ['compare', 'diff', 'overlay', 'side by side'], action: { kind: 'tab', tab: 'compare' }, rightHint: 'G C' },
      { id: 't:models',       group: 'Go to', label: 'Models',       icon: Package,    keywords: ['model', 'registry', 'artifact', 'artifacts', 'checkpoint', 'version', 'staging', 'production', 'promote'], action: { kind: 'tab', tab: 'models' } },
      { id: 't:analytics',    group: 'Go to', label: 'Experiments',  icon: BarChart3,  keywords: ['runs table', 'table', 'metrics', 'config', 'hyperparameters', 'analytics'], action: { kind: 'tab', tab: 'analytics' } },
      { id: 't:hardware',     group: 'Go to', label: 'Silicon',      icon: Cpu,        keywords: ['vitals', 'gpu', 'load', 'temperature'], action: { kind: 'tab', tab: 'hardware' } },
      { id: 't:inference',    group: 'Go to', label: 'Inference',    icon: Sparkles,   keywords: ['serve', 'llm', 'llama', 'gguf', 'endpoint', 'chat', 'model'], action: { kind: 'tab', tab: 'inference' } },
      { id: 't:terminal',     group: 'Go to', label: 'Console',      icon: Terminal,   keywords: ['logs', 'terminal'], action: { kind: 'tab', tab: 'terminal' } },
      { id: 't:architecture', group: 'Go to', label: 'Architecture', icon: Network,    keywords: ['engineering', 'control plane', 'agent', 'firestore', 'schema', 'how built'], action: { kind: 'tab', tab: 'architecture' } },
      { id: 't:methodology',  group: 'Go to', label: 'Methodology',  icon: BookOpen,   keywords: ['design', 'rationale', 'why', 'rollout', 'slices', 'decisions'], action: { kind: 'tab', tab: 'methodology' } },
      { id: 't:feedback',     group: 'Go to', label: 'Feedback',     icon: MessageSquare, keywords: ['bug', 'feature', 'feedback', 'report', 'request'], action: { kind: 'tab', tab: 'feedback' } },
    ];

    const actions: CommandItem[] = [
      {
        id: 'a:startrun',
        group: 'Actions',
        label: 'Start a Training Run…',
        description: 'Submit a request to one of the online pods',
        icon: Play,
        keywords: ['train', 'run', 'launch', 'job', 'start', 'mission', 'spawn', 'request'],
        action: { kind: 'startRun', podId: null },
      },
      {
        id: 'a:startsweep',
        group: 'Actions',
        label: 'New sweep…',
        description: 'One trial per combination of parameter values, on the cluster',
        icon: FlaskConical,
        keywords: ['hyperparameter', 'sweep', 'grid', 'trials', 'tune', 'tuning', 'search'],
        action: { kind: 'startSweep' },
      },
    ];

    const account: CommandItem[] = user
      ? [
          { id: 'a:signout', group: 'Account', label: 'Sign Out', icon: LogOut, action: { kind: 'signout' }, danger: true },
        ]
      : [
          { id: 'a:signin', group: 'Account', label: 'Sign In', description: 'Email / password or Google', icon: LogIn, action: { kind: 'signin' } },
        ];

    if (user && realTier !== 'pro' && realTier !== 'admin') {
      account.push({ id: 'a:upgrade', group: 'Account', label: 'Upgrade to Pro', description: 'Cloud Relay, iOS push & Face ID tickets', icon: Crown, action: { kind: 'upgrade', tier: 'pro' } });
    }
    if (user && (realTier === 'pro' || realTier === 'field')) {
      account.push({
        id: 'a:cancelSubscription',
        group: 'Account',
        label: 'Cancel Subscription…',
        description: `Drop from ${realTier === 'pro' ? 'Pro' : 'Team'} back to Core`,
        icon: LogOut,
        keywords: ['cancel', 'unsubscribe', 'downgrade', 'subscription', 'plan', 'billing'],
        action: { kind: 'cancelSubscription' },
        danger: true,
      });
    }

    const adminItems: CommandItem[] = isAdmin
      ? (['free', 'pro', 'field', 'admin'] as Tier[]).map((t) => {
          const tm = tierMeta[t];
          const current = (viewingAs ?? 'admin') === t;
          return {
            id: `va:${t}`,
            group: 'Admin · View as',
            label: `${tm.label}${current ? '  (current)' : ''}`,
            description: tm.description,
            icon: Eye,
            keywords: ['view', 'impersonate', 'tier', t],
            action: { kind: 'viewAs', tier: t === 'admin' ? null : t },
          };
        })
      : [];

    return [...tabs, ...actions, ...account, ...adminItems];
  }, [user, isAdmin, realTier, viewingAs]);

  // Filter by query
  const filtered = useMemo(() => {
    const q = query.toLowerCase().trim();
    if (!q) return items;
    return items.filter((i) => {
      if (i.label.toLowerCase().includes(q)) return true;
      if (i.group.toLowerCase().includes(q)) return true;
      if (i.description?.toLowerCase().includes(q)) return true;
      if (i.keywords?.some((k) => k.toLowerCase().includes(q))) return true;
      return false;
    });
  }, [items, query]);

  // Group filtered items preserving order
  const grouped = useMemo(() => {
    const map = new Map<string, CommandItem[]>();
    filtered.forEach((i) => {
      const arr = map.get(i.group) ?? [];
      arr.push(i);
      map.set(i.group, arr);
    });
    return [...map.entries()];
  }, [filtered]);

  // Reset state on open (adjusted during render), then focus the input once the animation kicks in.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) { setQuery(''); setSelectedIdx(0); }
  }
  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => inputRef.current?.focus(), 60);
    return () => clearTimeout(t);
  }, [open]);

  // The selection, kept inside the list when it shrinks.
  const selectedIdx = Math.min(rawIdx, Math.max(0, filtered.length - 1));

  // Keyboard navigation while open
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); return; }
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIdx((i) => Math.min(i + 1, filtered.length - 1));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIdx((i) => Math.max(i - 1, 0));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const item = filtered[selectedIdx];
        if (item) { onAction(item.action); onClose(); }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, filtered, selectedIdx, onAction, onClose]);

  // Auto-scroll selected item into view
  useEffect(() => {
    const el = document.querySelector<HTMLDivElement>(`[data-palette-idx="${selectedIdx}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [selectedIdx]);

  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
          transition={{ duration: 0.12 }}
          className="fixed inset-0 z-[400] flex items-start justify-center px-4 pt-24 bg-black/55"
          onClick={onClose}
        >
          <motion.div
            role="dialog" aria-modal="true" aria-label="Command palette"
            initial={{ opacity: 0, scale: 0.97 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0, scale: 0.97 }}
            transition={{ duration: 0.14, ease: 'easeOut' }}
            onClick={(e) => e.stopPropagation()}
            className="float w-full max-w-[580px] overflow-hidden"
          >
            <div className="flex items-center gap-2.5 h-[46px] px-4">
              <Search size={14} className="text-[var(--v-dim)] flex-none" />
              <input
                ref={inputRef}
                type="text"
                value={query}
                onChange={(e) => { setQuery(e.target.value); setSelectedIdx(0); }}
                placeholder="Search pages and actions…"
                className="flex-1 min-w-0 bg-transparent outline-none text-[14px] text-oracle-text placeholder:text-[var(--v-faint)]"
              />
            </div>

            <div className="max-h-[min(50vh,420px)] overflow-y-auto custom-scrollbar px-1.5 pb-1.5">
              {filtered.length === 0 && (
                <p className="px-4 py-10 text-center text-[13px] text-[var(--v-dim)]">Nothing matches “<span className="text-oracle-text">{query}</span>”</p>
              )}
              {grouped.map(([group, groupItems]) => (
                <div key={group} className="pb-1.5">
                  <div className="section-label px-2.5 pt-2 pb-1.5">{group}</div>
                  {groupItems.map((item) => {
                    const idx = filtered.indexOf(item);
                    const selected = idx === selectedIdx;
                    return (
                      <div
                        key={item.id}
                        data-palette-idx={idx}
                        onMouseEnter={() => setSelectedIdx(idx)}
                        onClick={() => { onAction(item.action); onClose(); }}
                        className={`flex items-center gap-2.5 h-[34px] px-2.5 rounded-lg ${selected ? 'bg-[var(--v-active)]' : ''}`}
                      >
                        <item.icon size={14} strokeWidth={1.8} className={`flex-none ${item.danger ? 'text-[var(--v-err)]' : selected ? 'text-oracle-accent' : 'text-[var(--v-dim)]'}`} />
                        <span className="text-[13px] text-oracle-text whitespace-nowrap">{item.label}</span>
                        <span className="flex-1 min-w-0 truncate text-[12px] text-[var(--v-faint)]">{item.description}</span>
                        {item.rightHint && <kbd className="key">{item.rightHint}</kbd>}
                      </div>
                    );
                  })}
                </div>
              ))}
            </div>

            <div className="flex items-center gap-4 h-9 px-4 bg-[var(--v-sunk)] text-[11px] text-[var(--v-faint)]">
              <Hint label="Navigate"><ArrowUp size={10} /><ArrowDown size={10} /></Hint>
              <Hint label="Select"><CornerDownLeft size={10} /></Hint>
              <Hint label="Close">esc</Hint>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body
  );
};

const Hint = ({ label, children }: { label: string; children: React.ReactNode }) => (
  <span className="flex items-center gap-1.5"><kbd className="key">{children}</kbd>{label}</span>
);
