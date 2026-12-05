import { Menu, Search } from 'lucide-react';
import { NexusMark } from '../NexusMark';
import { AccountMenu } from '../AccountMenu';
import { NotificationBell } from './NotificationBell';
import type { Notice } from '../../lib/notifications';

// Workbench title bar. It is also the window's title bar in the macOS
// desktop build: electron/main.cjs finds it by `data-app-titlebar`, makes
// it the drag region and parks the traffic lights in its left inset. Keep
// the attribute if this element moves.

/** Tiny smoothed sparkline — plain SVG, cheap enough to re-render on
 *  every fleet tick. */
const MiniSpark = ({ series, width = 70, height = 18 }: { series: number[]; width?: number; height?: number }) => {
  if (series.length < 2) return <div style={{ width, height }} />;
  const lo = Math.min(...series), hi = Math.max(...series);
  const span = hi - lo || 1;
  const pts = series.map((v, i) => [
    (i / (series.length - 1)) * (width - 2) + 1,
    height - 3 - ((v - lo) / span) * (height - 6),
  ]);
  // Catmull-Rom → cubic Bézier, so the line has no sharp kinks.
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] ?? p2;
    d += `C${p1[0] + (p2[0] - p0[0]) / 6},${p1[1] + (p2[1] - p0[1]) / 6} ${p2[0] - (p3[0] - p1[0]) / 6},${p2[1] - (p3[1] - p1[1]) / 6} ${p2[0]},${p2[1]}`;
  }
  return (
    <svg width={width} height={height} aria-hidden className="block">
      <path d={d} fill="none" style={{ stroke: 'rgb(var(--nexus-accent))' }} strokeWidth={1.6} strokeLinecap="round" />
    </svg>
  );
};

interface TitleBarProps {
  section: string | null;
  page: string | null;
  utilHistory: number[];
  avgUtil: number | null;
  onOpenPalette: () => void;
  onOpenNav: () => void;
  onCancelSubscription: () => void;
  notices: Notice[];
  unread: number;
  onOpenNotice: (n: Notice) => void;
}

export const TitleBar = ({ section, page, utilHistory, avgUtil, onOpenPalette, onOpenNav, onCancelSubscription, notices, unread, onOpenNotice }: TitleBarProps) => (
  <header
    data-app-titlebar
    className="relative h-[52px] flex-none flex items-center gap-3.5 pl-3 md:pl-[18px] pr-3 md:pr-[18px] z-40"
  >
    <button
      onClick={onOpenNav}
      className="md:hidden w-9 h-9 -ml-1 rounded-full flex items-center justify-center text-oracle-muted hover:text-oracle-text hover:bg-white/[0.04]"
      aria-label="Open navigation"
    >
      <Menu size={16} />
    </button>

    <div className="flex items-center gap-2.5 min-w-0">
      <div className="w-[26px] h-[26px] rounded-[9px] flex items-center justify-center text-white flex-none bg-gradient-to-b from-[#23232e] to-[#121218] shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_4px_10px_-4px_rgba(0,0,0,0.8)]">
        <NexusMark size={14} />
      </div>
      <span className="text-[13px] font-semibold tracking-tight">Fermion</span>
      {page && (
        <div className="hidden sm:flex items-center gap-2 text-[12.5px] text-[var(--v-dim)] min-w-0">
          {section && <span className="truncate">{section}</span>}
          <span className="opacity-60">·</span>
          <span className="text-oracle-text font-medium truncate">{page}</span>
        </div>
      )}
    </div>

    <button
      onClick={onOpenPalette}
      className="sunk hidden md:flex absolute left-1/2 -translate-x-1/2 w-[clamp(240px,30vw,420px)] h-[34px] items-center gap-2.5 pl-3.5 pr-2 rounded-full text-[12.5px] text-[var(--v-dim)] hover:text-oracle-muted transition-colors"
      title="Command palette"
    >
      <Search size={14} className="flex-none" />
      <span className="flex-1 text-left truncate">Search runs, pods, commands…</span>
      <kbd className="font-mono text-[10.5px] leading-none px-2 py-1 rounded-full bg-[var(--v-s2)] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]">⌘K</kbd>
    </button>

    <div className="ml-auto flex items-center gap-3">
      <button onClick={onOpenPalette} className="md:hidden w-9 h-9 rounded-full flex items-center justify-center text-oracle-muted hover:text-oracle-text hover:bg-white/[0.04]" aria-label="Search">
        <Search size={15} />
      </button>
      {avgUtil !== null && (
        <div
          className="panel !rounded-full hidden lg:flex items-center gap-2 h-[30px] pl-2.5 pr-3 text-[12px] text-oracle-muted"
          title="Average GPU utilisation across reporting pods, sampled every 10 s"
        >
          <MiniSpark series={utilHistory} />
          <span className="font-mono tabular-nums">{Math.round(avgUtil)}% util</span>
        </div>
      )}
      <NotificationBell items={notices} unread={unread} onOpen={onOpenNotice} />
      <AccountMenu onCancelSubscription={onCancelSubscription} />
    </div>
  </header>
);
