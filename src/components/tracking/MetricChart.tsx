// One tracked metric, for one run or several: lines on a shared step axis, a band for a
// downsampled bucket's min–max, and wandb-style smoothing (a debiased exponential moving
// average, so the start of the curve isn't dragged towards zero). With onZoom, drag across
// it to pick a range of steps.

import { useMemo, useState } from 'react';
import { Area, CartesianGrid, ComposedChart, Line, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { fmtStep, fmtValue, smooth, useZoom, type Series, type StepRange } from '../../lib/tracking';

export interface ChartLine { key: string; label: string; color: string; series: Series; runId?: string; metric?: string; factor?: number }

const TICK = { fill: '#6a6878', fontSize: 10.5, fontFamily: 'JetBrains Mono, ui-monospace' };

export function MetricChart({ lines, smoothing = 0, seconds = false, height = 180, log = false, range = null, onZoom }: {
  lines: ChartLine[]; smoothing?: number; seconds?: boolean; height?: number; log?: boolean;
  range?: StepRange | null; onZoom?: (range: StepRange) => void;
}) {
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  // Recharts wants one row per x value: merge every line's steps.
  const data = useMemo(() => {
    const rows = new Map<number, Record<string, number | [number, number]>>();
    for (const l of lines) {
      const sm = smooth(l.series.value, smoothing);
      l.series.step.forEach((step, i) => {
        const row = rows.get(step) ?? { step };
        const v = sm[i];
        row[l.key] = log && v <= 0 ? NaN : v;
        if (smoothing > 0) row[`${l.key}__raw`] = l.series.value[i];
        if (l.series.min && l.series.max) row[`${l.key}__band`] = [l.series.min[i], l.series.max[i]];
        rows.set(step, row);
      });
    }
    const all = [...rows.values()].sort((a, b) => (a.step as number) - (b.step as number));
    if (!range) return all;
    // Just the rows in range (the y axis scales to what it's given), and one each side so lines reach the edges.
    const first = all.findIndex((r) => (r.step as number) >= range[0]);
    if (first < 0) return all.slice(-1);
    let last = first;
    while (last < all.length && (all[last].step as number) <= range[1]) last += 1;
    return all.slice(Math.max(0, first - 1), last + 1);
  }, [lines, smoothing, log, range]);

  const stepAt = (e: unknown) => {
    const label = (e as { activeLabel?: string | number } | null)?.activeLabel;
    return label === undefined || label === null ? null : Number(label);
  };

  const single = lines.length === 1;
  return (
    <div style={{ height }} className={`[&_svg]:outline-none [&_.recharts-surface]:outline-none ${onZoom ? 'select-none cursor-crosshair' : ''}`}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 10, bottom: 0, left: 0 }}
          onMouseDown={onZoom ? (e) => { const at = stepAt(e); if (at !== null) setDrag({ from: at, to: at }); } : undefined}
          onMouseMove={onZoom ? (e) => { const at = stepAt(e); if (drag && at !== null) setDrag({ ...drag, to: at }); } : undefined}
          onMouseUp={onZoom ? () => {
            if (drag && drag.from !== drag.to) onZoom([Math.min(drag.from, drag.to), Math.max(drag.from, drag.to)]);
            setDrag(null);
          } : undefined}
          onMouseLeave={onZoom ? () => setDrag(null) : undefined}>
          <CartesianGrid stroke="rgba(255,255,255,0.05)" strokeDasharray="1 6" strokeLinecap="round" vertical={false} />
          <XAxis dataKey="step" type="number" domain={range ?? ['dataMin', 'dataMax']} allowDataOverflow={!!range} tick={TICK} axisLine={false} tickLine={false}
                 minTickGap={40} tickFormatter={(v: number) => fmtStep(v, seconds)} />
          <YAxis width={46} tick={TICK} axisLine={false} tickLine={false} domain={['auto', 'auto']} scale={log ? 'log' : 'auto'}
                 allowDataOverflow={log} tickFormatter={(v: number) => fmtValue(v)} />
          <Tooltip
            cursor={{ stroke: 'rgba(255,255,255,0.12)', strokeDasharray: '1 5', strokeLinecap: 'round' }}
            contentStyle={{ background: 'rgba(30,30,40,0.94)', border: 'none', borderRadius: 14, fontSize: 11.5,
                            boxShadow: '0 12px 30px -12px rgba(0,0,0,0.9)', padding: '8px 12px' }}
            labelStyle={{ color: '#9c9aab' }}
            labelFormatter={(v) => (seconds ? fmtStep(Number(v), true) : `step ${v}`)}
            formatter={(v, name) => {
              const key = String(name);
              if (key.endsWith('__band') || key.endsWith('__raw')) return [null, null];
              const l = lines.find((x) => x.key === key);
              return [typeof v === 'number' ? fmtValue(v) : String(v), l?.label ?? key];
            }}
          />
          {lines.map((l) => l.series.min && (
            <Area key={`${l.key}-band`} dataKey={`${l.key}__band`} stroke="none" fill={l.color} fillOpacity={single ? 0.14 : 0.07}
                  isAnimationActive={false} connectNulls activeDot={false} />
          ))}
          {smoothing > 0 && lines.map((l) => (
            <Line key={`${l.key}-raw`} dataKey={`${l.key}__raw`} stroke={l.color} strokeOpacity={0.22} strokeWidth={1}
                  dot={false} isAnimationActive={false} connectNulls activeDot={false} />
          ))}
          {lines.map((l) => (
            <Line key={l.key} dataKey={l.key} name={l.key} stroke={l.color} strokeWidth={single ? 2 : 1.6} dot={false}
                  isAnimationActive={false} connectNulls activeDot={{ r: 3.5, fill: '#fff', stroke: l.color, strokeWidth: 2 }} />
          ))}
          {drag && drag.from !== drag.to && <ReferenceArea x1={drag.from} x2={drag.to} fill="rgba(255,255,255,0.1)" stroke="none" ifOverflow="hidden" />}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

const fmtCount = (n: number) => n.toLocaleString();

/** MetricChart that zooms: drag across it for a range of steps, and a thinned series gives way to the real points
 *  from the coordinator's record. Double-click or Reset goes back to the whole run. */
export function ZoomChart({ lines, ...rest }: { lines: ChartLine[]; smoothing?: number; seconds?: boolean; height?: number; log?: boolean }) {
  const { range, setRange, shown, status } = useZoom(lines);
  return (
    <div className="relative" onDoubleClick={() => setRange(null)} title={range ? undefined : 'Drag across the chart to zoom in'}>
      <MetricChart lines={shown} range={range} onZoom={setRange} {...rest} />
      {status && (
        <div className="absolute top-0 right-2 flex items-center gap-2 h-[22px] pl-2.5 pr-1 rounded-full bg-[rgba(20,20,28,0.9)] text-[10.5px] text-[var(--v-dim)] whitespace-nowrap">
          <span>{status.kind === 'loading' ? 'Loading the points…'
            : status.kind === 'every' ? `every point · ${fmtCount(status.points)}`
            : status.kind === 'thinned' ? `${fmtCount(status.points)} of ${fmtCount(status.total)} points · zoom in for all`
            : 'published copy · thinned'}</span>
          <button type="button" onClick={() => setRange(null)} className="h-[18px] px-2 rounded-full bg-white/[0.06] text-oracle-muted hover:text-oracle-text">Reset</button>
        </div>
      )}
    </div>
  );
}
