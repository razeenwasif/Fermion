// Timeline ⇄ Runs switch shared by both Mission views (lg+ only; narrow
// screens always get the stacked run cards).
export type MissionView = 'timeline' | 'runs';

export const MissionViewSwitch = ({ view, onChange }: { view: MissionView; onChange: (v: MissionView) => void }) => (
  <div className="sunk hidden lg:flex p-[3px] rounded-full" role="tablist" aria-label="Mission view">
    {([['timeline', 'Timeline'], ['runs', 'Runs']] as [MissionView, string][]).map(([v, label]) => (
      <button
        key={v}
        role="tab"
        aria-selected={view === v}
        onClick={() => onChange(v)}
        className={`h-[26px] px-3 rounded-full text-[12px] font-medium transition-colors ${view === v ? 'bg-[var(--v-s3)] text-oracle-text shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]' : 'text-[var(--v-dim)] hover:text-oracle-text'}`}
      >
        {label}
      </button>
    ))}
  </div>
);
