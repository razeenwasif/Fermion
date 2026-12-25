// Timeline ⇄ Runs switch shared by both Mission views (lg+ only; narrow
// screens always get the stacked run cards).
export type MissionView = 'timeline' | 'runs';

export const MissionViewSwitch = ({ view, onChange }: { view: MissionView; onChange: (v: MissionView) => void }) => (
  <div className="seg !hidden lg:!inline-flex" role="tablist" aria-label="Mission view">
    {([['timeline', 'Timeline'], ['runs', 'Runs']] as [MissionView, string][]).map(([v, label]) => (
      <button key={v} type="button" role="tab" aria-selected={view === v} onClick={() => onChange(v)}>{label}</button>
    ))}
  </div>
);
