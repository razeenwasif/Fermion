// The live log of a coordinator job. Mounting it asks the coordinator to
// mirror the job's log (lib/jobs.ts watchLog); it follows the end unless
// you scroll up, and dims the DUET_PROGRESS / DUET_METRIC protocol lines.

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Run } from '../../lib/runs';
import { watchLog, type LogTail as Tail } from '../../lib/jobs';

const ago = (ms: number) => { const s = Math.max(0, Math.round((Date.now() - ms) / 1000)); return s < 60 ? `${s} s` : `${Math.round(s / 60)} min`; };

export function LogTail({ run }: { run: Run }) {
  const [tail, setTail] = useState<Tail | null>(null);
  const [waited, setWaited] = useState(false);
  const [, tick] = useState(0);
  const box = useRef<HTMLDivElement>(null), follow = useRef(true);

  useEffect(() => {
    const reset = setTimeout(() => { setTail(null); setWaited(false); }, 0);
    const slow = setTimeout(() => setWaited(true), 8000);
    const stop = watchLog(run.id, setTail);
    return () => { clearTimeout(reset); clearTimeout(slow); stop(); };
  }, [run.id]);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 5000); return () => clearInterval(t); }, []);
  useLayoutEffect(() => { const el = box.current; if (el && follow.current) el.scrollTop = el.scrollHeight; }, [tail?.text]);

  const lines = tail?.text ? tail.text.replace(/\n$/, '').split('\n') : [];
  const state = !tail ? (waited ? 'no answer from the coordinator yet' : 'connecting…')
    : tail.done ? `ended · ${(tail.text.length / 1024).toFixed(0)} KB` : `live · ${ago(tail.updatedMs)} ago`;

  return (
    <div className="panel flex flex-col min-h-0">
      <div className="flex items-center gap-2.5 px-[18px] pt-4 pb-1.5">
        <h4 className="text-[13px] font-medium">Log</h4>
        {tail && !tail.done && <span className="w-1.5 h-1.5 rounded-full bg-[var(--v-ok)] animate-pulse" />}
        <span className="ml-auto text-[11.5px] text-[var(--v-dim)]">{state}{tail?.truncated ? ' · last 200 KB' : ''}</span>
      </div>
      <div ref={box} onScroll={(e) => { const el = e.currentTarget; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
           className="flex-1 min-h-0 overflow-auto no-scrollbar mx-2.5 mb-2.5 rounded-xl bg-black/25 shadow-[var(--v-sink)] px-3.5 py-2.5 font-mono text-[11.5px] leading-[1.7] whitespace-pre">
        {lines.length === 0
          ? <span className="text-[var(--v-dim)]">{tail ? 'Nothing printed yet.' : 'Asking the coordinator for this job’s log…'}</span>
          : lines.map((l, i) => (
            <div key={i} className={l.startsWith('DUET_PROGRESS') || l.startsWith('DUET_METRIC') ? 'text-[var(--v-faint)]' : l.startsWith('#') ? 'text-[var(--v-dim)] italic' : /error|traceback|exception/i.test(l) ? 'text-[var(--v-err)]' : 'text-oracle-muted'}>{l || ' '}</div>
          ))}
      </div>
    </div>
  );
}
