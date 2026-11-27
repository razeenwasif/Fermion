import { useEffect, useState } from 'react';
import type { FleetSummary } from '../../lib/fleetSummary';
import { formatClock } from '../../lib/format';
import { SITE_HOSTNAME } from '../../lib/site';

// Bottom status bar: connection state and fleet-wide counts, which used
// to live in the header and the (placeholder-filled) left column.

interface StatusBarProps {
  fleet: FleetSummary;
  fleetLoading: boolean;
  fleetError: string | null;
  activeRuns: number;
  onOpenPalette: () => void;
}

const Clock = () => {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(t);
  }, []);
  return <span>{formatClock(now)} AEST</span>;
};

export const StatusBar = ({ fleet, fleetLoading, fleetError, activeRuns, onOpenPalette }: StatusBarProps) => {
  const conn = fleetError
    ? { dot: 'bg-[var(--v-err)]', label: /permission/i.test(fleetError) ? 'Sign in to see the fleet' : 'Fleet unavailable', title: fleetError }
    : fleetLoading
      ? { dot: 'bg-amber-300 animate-pulse', label: 'Connecting…', title: 'Subscribing to /pods' }
      : { dot: 'bg-[var(--v-ok)] shadow-[0_0_8px_var(--v-ok)]', label: 'Live', title: 'Firestore subscription active' };

  return (
    <footer className="hidden md:flex h-8 flex-none items-center gap-5 px-6 text-[11px] font-mono text-[var(--v-dim)] z-30">
      <span className="flex items-center gap-1.5" title={conn.title}>
        <span className={`w-[7px] h-[7px] rounded-full ${conn.dot}`} />
        {conn.label}
      </span>
      {!fleetError && (
        <>
          <span>{fleet.podsUp}/{fleet.podsTotal} pods up</span>
          <span>{fleet.devicesBusy}/{fleet.devicesTotal} GPUs busy</span>
          <span>{activeRuns} run{activeRuns === 1 ? '' : 's'} in flight</span>
        </>
      )}
      <div className="ml-auto flex items-center gap-4">
        <button onClick={onOpenPalette} className="hover:text-oracle-muted">⌘K commands</button>
        {window.nexusDesktop && <span title={`Built ${new Date(__BUILD__.at).toLocaleString()}`}>build {__BUILD__.commit} · {__BUILD__.host}</span>}
        <span className="hidden lg:inline">{SITE_HOSTNAME}</span>
        <Clock />
      </div>
    </footer>
  );
};
