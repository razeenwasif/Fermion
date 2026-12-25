// A sweep's analysis, as in wandb: parallel coordinates (each trial a line through its parameter
// values to its result) and parameter importance. Importance is |Pearson r| between a numeric
// parameter (log-scaled when it spans orders of magnitude) and the metric, or the correlation
// ratio η for a categorical one: a first cut, to be refined (docs/PHASE5.md, "For the LE").

import { fmtValue } from '../../lib/tracking';

export interface TrialPoint { id: string; params: Record<string, string>; value: number | null }

interface Axis { name: string; numeric: boolean; log: boolean; lo: number; hi: number; cats: string[] }

const num = (s: string | undefined) => (s === undefined || s.trim() === '' ? NaN : Number(s));

function axisFor(name: string, values: string[]): Axis {
  const nums = values.map(num);
  const numeric = nums.every(Number.isFinite);
  if (!numeric) return { name, numeric, log: false, lo: 0, hi: 1, cats: [...new Set(values)].sort() };
  const lo = Math.min(...nums), hi = Math.max(...nums);
  const log = lo > 0 && hi / lo >= 100;
  return { name, numeric, log, lo, hi, cats: [] };
}

/** Where a value sits on its axis, 0 (bottom) to 1 (top). */
function place(a: Axis, raw: string | number): number {
  if (!a.numeric) return a.cats.length <= 1 ? 0.5 : a.cats.indexOf(String(raw)) / (a.cats.length - 1);
  const v = typeof raw === 'number' ? raw : num(raw);
  if (a.hi === a.lo) return 0.5;
  return a.log ? (Math.log(v) - Math.log(a.lo)) / (Math.log(a.hi) - Math.log(a.lo)) : (v - a.lo) / (a.hi - a.lo);
}

function pearson(x: number[], y: number[]): number {
  const n = x.length, mx = x.reduce((a, b) => a + b, 0) / n, my = y.reduce((a, b) => a + b, 0) / n;
  let sxy = 0, sxx = 0, syy = 0;
  for (let i = 0; i < n; i++) { sxy += (x[i] - mx) * (y[i] - my); sxx += (x[i] - mx) ** 2; syy += (y[i] - my) ** 2; }
  return sxx && syy ? sxy / Math.sqrt(sxx * syy) : 0;
}

/** Correlation ratio η: how much of the metric's variance the category explains (0..1). */
function eta(cats: string[], y: number[]): number {
  const my = y.reduce((a, b) => a + b, 0) / y.length;
  const by = new Map<string, number[]>();
  cats.forEach((c, i) => by.set(c, [...(by.get(c) ?? []), y[i]]));
  let between = 0;
  for (const ys of by.values()) { const m = ys.reduce((a, b) => a + b, 0) / ys.length; between += ys.length * (m - my) ** 2; }
  const total = y.reduce((a, v) => a + (v - my) ** 2, 0);
  return total ? Math.sqrt(between / total) : 0;
}

export function SweepAnalysis({ trials, params, metric, lowerIsBetter }: {
  trials: TrialPoint[]; params: string[]; metric: string; lowerIsBetter: boolean;
}) {
  const scored = trials.filter((t): t is TrialPoint & { value: number } => t.value !== null && Number.isFinite(t.value));
  const axes = params.map((p) => axisFor(p, trials.map((t) => t.params[p] ?? '')));
  const vlo = scored.length ? Math.min(...scored.map((t) => t.value)) : 0, vhi = scored.length ? Math.max(...scored.map((t) => t.value)) : 1;
  const metricAxis: Axis = { name: metric, numeric: true, log: false, lo: vlo, hi: vhi, cats: [] };

  const importance = (() => {
    if (scored.length < 3) return [];
    const y = scored.map((t) => t.value);
    return axes.map((a) => {
      if (a.numeric) {
        const x = scored.map((t) => (a.log ? Math.log(num(t.params[a.name])) : num(t.params[a.name])));
        const r = pearson(x, y);
        return { name: a.name, score: Math.abs(r), r };
      }
      return { name: a.name, score: eta(scored.map((t) => t.params[a.name] ?? ''), y), r: null as number | null };
    }).sort((p, q) => q.score - p.score);
  })();

  if (!params.length) return null;
  const W = 640, H = 220, top = 26, bottom = 28, left = 30, right = 60;
  const all = [...axes, metricAxis];
  const x = (i: number) => left + (i * (W - left - right)) / Math.max(1, all.length - 1);
  const y = (f: number) => top + (1 - f) * (H - top - bottom);
  // Colour by result: good results bright, poor ones faint.
  const goodness = (v: number) => (vhi === vlo ? 1 : lowerIsBetter ? (vhi - v) / (vhi - vlo) : (v - vlo) / (vhi - vlo));
  const ticks = (a: Axis): [number, string][] => a.numeric
    ? [[0, fmtValue(a.lo)], [1, fmtValue(a.hi)]]
    : a.cats.map((c, i) => [a.cats.length <= 1 ? 0.5 : i / (a.cats.length - 1), c]);

  return (
    <div className="grid gap-3 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
      <div className="panel px-4 pt-3.5 pb-2 min-w-0">
        <div className="flex items-baseline gap-2"><h4 className="text-[13px] font-semibold">Parallel coordinates</h4>
          <span className="text-[11.5px] text-[var(--v-dim)]">each trial, from its parameters to {metric}</span></div>
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto mt-1" role="img" aria-label={`Parallel coordinates of ${params.join(', ')} against ${metric}`}>
          {trials.map((t) => {
            const pts = all.map((a, i) => {
              const raw = i === all.length - 1 ? t.value : t.params[a.name];
              return raw === null || raw === undefined ? null : `${x(i)},${y(place(a, raw as string | number))}`;
            });
            const g = t.value !== null && Number.isFinite(t.value) ? goodness(t.value) : 0;
            const done = pts.every(Boolean);
            return <polyline key={t.id} points={pts.filter(Boolean).join(' ')} fill="none" strokeLinejoin="round"
                             stroke={done ? `rgba(52,211,153,${0.18 + 0.82 * g})` : 'rgba(255,255,255,0.18)'} strokeWidth={done ? 1.4 + 1.4 * g : 1}
                             strokeDasharray={done ? undefined : '3 4'} />;
          })}
          {all.map((a, i) => (
            <g key={a.name}>
              <line x1={x(i)} x2={x(i)} y1={top} y2={H - bottom} stroke="rgba(255,255,255,0.16)" />
              <text x={x(i)} y={14} textAnchor="middle" fontSize="11" fill="#D4D4DC" fontFamily="ui-monospace, SF Mono, Menlo, monospace">{a.name}{a.log ? ' (log)' : ''}</text>
              {ticks(a).map(([f, label]) => (
                <text key={label + f} x={x(i) + 5} y={y(f) + 3.5} fontSize="9.5" fill="#6E6E77" fontFamily="ui-monospace, SF Mono, Menlo, monospace">{label}</text>
              ))}
            </g>
          ))}
        </svg>
      </div>
      <div className="panel px-4 pt-3.5 pb-3.5 min-w-0">
        <div className="flex items-baseline gap-2"><h4 className="text-[13px] font-semibold">Parameter importance</h4>
          <span className="text-[11.5px] text-[var(--v-dim)]">for {metric}</span></div>
        {importance.length === 0 ? <p className="text-[12px] text-[var(--v-dim)] mt-2">Needs three or more finished trials with a result.</p> : (
          <div className="grid gap-2.5 mt-3">
            {importance.map((p) => {
              const helps = p.r === null ? null : (p.r < 0) === lowerIsBetter;   // raising it improves the result
              return (
                <div key={p.name}>
                  <div className="flex items-baseline gap-2 text-[12px]">
                    <span className="font-mono">{p.name}</span>
                    <span className="text-[11px] text-[var(--v-dim)]">{p.r === null ? 'which value matters' : helps ? 'higher is better' : 'lower is better'}</span>
                    <span className="ml-auto font-mono text-[11.5px]">{p.score.toFixed(2)}</span>
                  </div>
                  <div className="slash-bar mt-1.5"><i style={{ width: `${p.score * 100}%` }} /></div>
                </div>
              );
            })}
            <p className="text-[11px] text-[var(--v-faint)] leading-snug mt-1">
              |correlation| for numbers (log scale when a parameter spans 100× or more), η for categories. With few trials, treat it as a hint.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
