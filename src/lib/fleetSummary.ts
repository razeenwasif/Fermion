// Fleet-wide aggregates for the shell (title bar pulse, status bar) and
// the Fleet map. Everything is derived from the live /pods subscription;
// the utilisation history is a client-side ring buffer, so it starts
// empty on load and fills while the console is open.

import { useEffect, useRef, useState } from 'react';
import type { Pod } from './fleet';

export interface FleetSummary {
  podsTotal: number;
  podsUp: number;            // anything not offline
  devicesTotal: number;
  devicesBusy: number;       // devices on pods currently running a job
  avgUtil: number | null;    // mean gpu_util_pct across reporting pods
}

export const summariseFleet = (pods: Pod[]): FleetSummary => {
  const up = pods.filter((p) => p.status !== 'offline');
  const reporting = up.map((p) => p.utilisation).filter((u): u is NonNullable<typeof u> => !!u);
  return {
    podsTotal: pods.length,
    podsUp: up.length,
    devicesTotal: pods.reduce((s, p) => s + (p.accelerator.device_count || 0), 0),
    devicesBusy: up.filter((p) => p.status === 'busy').reduce((s, p) => s + (p.accelerator.device_count || 0), 0),
    avgUtil: reporting.length ? reporting.reduce((s, u) => s + u.gpu_util_pct, 0) / reporting.length : null,
  };
};

const SAMPLE_EVERY_MS = 10_000;
const MAX_POINTS = 90;            // 15 minutes at one sample per 10 s

/** Average fleet GPU utilisation, sampled every 10 s while mounted. */
export const useUtilHistory = (avgUtil: number | null): number[] => {
  const latest = useRef(avgUtil);
  useEffect(() => { latest.current = avgUtil; }, [avgUtil]);
  const [history, setHistory] = useState<number[]>(() => (avgUtil === null ? [] : [avgUtil]));

  useEffect(() => {
    const t = setInterval(() => {
      const v = latest.current;
      if (v === null) return;
      setHistory((h) => [...h.slice(-(MAX_POINTS - 1)), v]);
    }, SAMPLE_EVERY_MS);
    return () => clearInterval(t);
  }, []);

  return history;
};
