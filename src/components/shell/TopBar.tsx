import { PanelLeft } from 'lucide-react';
import { NotificationBell } from './NotificationBell';
import { HAS_WINDOW_BUTTONS } from '../../lib/desktop';
import type { Notice } from '../../lib/notifications';
import type { NavItem } from '../../lib/nav';

// The bar over the page: the sidebar's toggle, where you are, how hard the GPUs are working, and the bell. It drags the
// window in the desktop app.

/** Tiny smoothed sparkline: plain SVG, cheap enough to re-render on every fleet tick. */
const MiniSpark = ({ series, width = 64, height = 16 }: { series: number[]; width?: number; height?: number }) => {
  if (series.length < 2) return null;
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
      <path d={d} fill="none" style={{ stroke: 'rgb(var(--nexus-accent))' }} strokeWidth={1.5} strokeLinecap="round" />
    </svg>
  );
};

interface TopBarProps {
  page: NavItem | null;
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
  utilHistory: number[];
  avgUtil: number | null;
  notices: Notice[];
  unread: number;
  onOpenNotice: (n: Notice) => void;
}

export const TopBar = ({ page, sidebarOpen, onToggleSidebar, utilHistory, avgUtil, notices, unread, onOpenNotice }: TopBarProps) => {
  // Clear the window buttons wherever the sidebar isn't under them: shut, or a narrow window.
  const inset = HAS_WINDOW_BUTTONS ? `pl-[84px] ${sidebarOpen ? 'md:pl-3' : ''}` : 'pl-3';
  return (
    <header data-app-drag className={`h-[46px] flex-none flex items-center gap-2.5 pr-3 transition-[padding] duration-[180ms] ease-out motion-reduce:transition-none ${inset}`}>
      <button type="button" onClick={onToggleSidebar} className="btn btn-ghost btn-icon" aria-label="Toggle sidebar" title="Toggle sidebar (⌘\\)"><PanelLeft size={15} /></button>
      <h1 className="text-[13px] font-semibold tracking-[-0.01em] whitespace-nowrap">{page?.label ?? 'Fermion'}</h1>
      {page && <span className="hidden sm:block text-[12px] text-[var(--v-faint)] truncate">{page.description}</span>}
      <div className="ml-auto flex items-center gap-2.5 flex-none">
        {avgUtil !== null && (
          <div className="hidden sm:flex items-center gap-2 text-[11.5px] text-[var(--v-dim)]" title="Average GPU load across the nodes that are reporting, sampled every 10 s">
            <MiniSpark series={utilHistory} />
            <span className="tabular-nums">GPU {Math.round(avgUtil)}%</span>
          </div>
        )}
        <NotificationBell items={notices} unread={unread} onOpen={onOpenNotice} />
      </div>
    </header>
  );
};
