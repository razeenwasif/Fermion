// Small display formatters shared by the shell, Fleet and Mission views.

/** "12s ago" / "4m ago" / "3h ago" / "2d ago" from an epoch-ms timestamp. */
export const formatAgo = (ms: number): string => {
  if (!ms) return 'never';
  const age = Math.max(0, Date.now() - ms);
  if (age < 60_000) return `${Math.round(age / 1000)}s ago`;
  if (age < 3_600_000) return `${Math.round(age / 60_000)}m ago`;
  if (age < 86_400_000) return `${Math.round(age / 3_600_000)}h ago`;
  return `${Math.round(age / 86_400_000)}d ago`;
};

/** "3h 12m" / "45m" / "20s" from a duration in ms. */
export const formatDuration = (ms: number): string => {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, '0')}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
};

/** 41200 → "41.2k", 1_250_000 → "1.25M". */
export const formatCount = (n: number): string => {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${+(n / 1000).toFixed(n < 10_000 ? 2 : 1)}k`;
  return `${+(n / 1_000_000).toFixed(2)}M`;
};

/** HH:MM in Sydney time — the console's reference clock. */
export const formatClock = (ms: number, seconds = false): string =>
  new Date(ms).toLocaleTimeString('en-AU', {
    timeZone: 'Australia/Sydney', hour12: false, hour: '2-digit', minute: '2-digit',
    ...(seconds ? { second: '2-digit' } : {}),
  });
