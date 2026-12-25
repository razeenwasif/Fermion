// A run's logged images (fermion_track.Image), one panel per key with a step slider. Their bytes
// stay on the node; each image is fetched the first time it is shown (owner only, like outputs).

import { useEffect, useState } from 'react';
import { ImageOff, Loader2 } from 'lucide-react';
import { fetchMedia } from '../../lib/jobs';
import type { MediaItem } from '../../lib/tracking';
import { useAuth } from '../../lib/auth';

function Picture({ jobId, mediaKey, item }: { jobId: string; mediaKey: string; item: MediaItem }) {
  const { user, isAdmin } = useAuth();
  const [state, setState] = useState<{ id: string; url?: string; error?: string } | null>(null);
  const id = `${jobId}|${mediaKey}|${item.step}|${item.index}`;
  useEffect(() => {
    if (!user || !isAdmin) return;
    let live = true;
    fetchMedia(jobId, mediaKey, item.step, item.index, user.uid)
      .then((url) => live && setState({ id, url }))
      .catch((e: Error) => live && setState({ id, error: e.message }));
    return () => { live = false; };
  }, [id, jobId, mediaKey, item.step, item.index, user, isAdmin]);
  const shown = state?.id === id ? state : null;
  return (
    <figure className="min-w-0">
      <div className="rounded-lg bg-[var(--v-sunk)] grid place-items-center overflow-hidden" style={{ aspectRatio: item.width && item.height ? `${item.width} / ${item.height}` : '1' }}>
        {!isAdmin ? <span className="text-[11px] text-[var(--v-dim)] px-3 text-center">Images are shown to the cluster's owner</span>
          : shown?.url ? <img src={shown.url} alt={item.caption ?? mediaKey} className="w-full h-full object-contain [image-rendering:pixelated]" />
          : shown?.error ? <span className="flex items-center gap-1.5 text-[11px] text-[var(--v-dim)]"><ImageOff size={13} />{shown.error}</span>
          : <Loader2 size={14} className="animate-spin text-[var(--v-dim)]" />}
      </div>
      {item.caption && <figcaption className="text-[11px] text-[var(--v-dim)] mt-1 truncate" title={item.caption}>{item.caption}</figcaption>}
    </figure>
  );
}

export function MediaPanel({ jobId, mediaKey, items }: { jobId: string; mediaKey: string; items: MediaItem[] }) {
  const steps = [...new Set(items.map((i) => i.step))].sort((a, b) => a - b);
  const [at, setAt] = useState<number | null>(null);
  const step = at !== null && steps.includes(at) ? at : steps[steps.length - 1];
  const shown = items.filter((i) => i.step === step);
  return (
    <div className="panel px-3.5 pt-3 pb-3 min-w-0">
      <div className="flex items-center gap-2.5 px-1 pb-2">
        <span className="text-[12.5px] font-medium truncate" title={mediaKey}>{mediaKey}</span>
        <span className="text-[11px] text-[var(--v-dim)]">{shown.length} at step {step}</span>
        {steps.length > 1 && (
          <input type="range" min={0} max={steps.length - 1} value={steps.indexOf(step)} onChange={(e) => setAt(steps[Number(e.target.value)])}
                 className="ml-auto w-40" aria-label={`Step of ${mediaKey}`} />
        )}
      </div>
      <div className="grid gap-2.5 grid-cols-[repeat(auto-fill,minmax(120px,1fr))]">
        {shown.map((item) => <Picture key={`${item.step}-${item.index}`} jobId={jobId} mediaKey={mediaKey} item={item} />)}
      </div>
    </div>
  );
}
