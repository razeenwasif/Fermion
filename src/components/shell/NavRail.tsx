import { NAV_GROUPS } from '../../lib/nav';

// Icon rail — the md+ replacement for the slide-out SidePanel (which
// stays as the phone navigation). Driven by the same NAV_GROUPS so the
// two can't drift. A floating card: Operations at the top, Reference
// pinned to the bottom; the active item is a lit, rounded tile.

interface NavRailProps {
  activeTab: string;
  onSelect: (tab: string) => void;
  /** Tabs that get a small live-activity dot (e.g. Mission while runs are in flight). */
  badges?: Partial<Record<string, boolean>>;
}

export const NavRail = ({ activeTab, onSelect, badges = {} }: NavRailProps) => {
  const [ops, ...rest] = NAV_GROUPS;
  const item = (it: (typeof ops.items)[number]) => {
    const on = it.id === activeTab;
    const Icon = it.icon;
    return (
      <button
        key={it.id}
        onClick={() => onSelect(it.id)}
        aria-label={it.label}
        aria-current={on ? 'page' : undefined}
        className={`group relative w-[42px] h-[42px] rounded-[14px] flex items-center justify-center transition-colors duration-200 ${
          on
            ? 'text-[#0c0c11] bg-gradient-to-br from-white to-oracle-accent shadow-[0_8px_22px_-8px_rgb(var(--nexus-accent)/0.7),inset_0_1px_0_rgba(255,255,255,0.6)]'
            : 'text-[var(--v-dim)] hover:text-oracle-text hover:bg-white/[0.03]'
        }`}
      >
        <Icon size={17} strokeWidth={1.7} />
        {badges[it.id] && !on && (
          <span className="absolute top-[9px] right-[9px] w-1.5 h-1.5 rounded-full bg-oracle-accent shadow-[0_0_8px_rgb(var(--nexus-accent))]" />
        )}
        <span className="pointer-events-none absolute left-[54px] top-1/2 -translate-y-1/2 whitespace-nowrap rounded-full bg-[var(--v-s3)] px-3 py-1.5 text-[11.5px] text-oracle-text opacity-0 group-hover:opacity-100 transition-opacity shadow-[0_10px_24px_-10px_rgba(0,0,0,0.9)] z-50">
          {it.label}
          <span className="text-[var(--v-dim)]"> · {it.description}</span>
        </span>
      </button>
    );
  };

  return (
    <nav aria-label="Primary" className="panel !overflow-visible hidden md:flex w-16 flex-none flex-col items-center gap-1.5 py-3 z-30">
      {ops.items.map(item)}
      <div className="flex-1" />
      {rest.map((g) => (
        <div key={g.label} className="flex flex-col items-center gap-1.5">
          {g.items.map(item)}
        </div>
      ))}
    </nav>
  );
};
