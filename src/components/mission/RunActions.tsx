import { useState } from 'react';
import { Download, Loader2, Package, Trash2, X } from 'lucide-react';
import { cancelRun, deleteRun } from '../../lib/runs';
import type { Run } from '../../lib/runs';
import { downloadOutputs, type OutputsState } from '../../lib/jobs';
import { useAuth } from '../../lib/auth';

// Per-run actions — cancel, outputs (coordinator jobs), register, delete.
// Shared by the Mission timeline's run drawer and the stacked RunCard
// list used on narrow screens.

interface RunActionsProps {
  run: Run;
  canCancel: boolean;
  onRegister?: (run: Run) => void;
  /** In flight on a node that isn't reporting: a cancel can't reach it until the node is back. */
  stale?: boolean;
}

export const RunActions = ({ run, canCancel, onRegister, stale = false }: RunActionsProps) => {
  // Queued jobs can be cancelled too; the coordinator drops them from the queue.
  const isInFlight = run.status === 'held' || run.status === 'queued' || run.status === 'starting' || run.status === 'running';
  const [cancelBusy, setCancelBusy] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteArmed, setDeleteArmed] = useState(false);
  const cancelling = isInFlight && run.cancel_requested;
  // Outputs: whatever the job wrote to $DUET_OUTPUT_DIR, once it has run.
  const { user, isAdmin } = useAuth();
  const [outputs, setOutputs] = useState<OutputsState | null>(null);
  const outputsBusy = outputs?.k === 'asking' || outputs?.k === 'packing' || outputs?.k === 'downloading';
  const canOutputs = isAdmin && !!user && run.status !== 'held' && run.status !== 'queued' && run.pod_id !== 'queue';
  const error = cancelError ? `Cancel failed: ${cancelError}`
    : deleteError ? `Delete failed: ${deleteError}`
    : outputs?.k === 'failed' ? `Outputs: ${outputs.reason}`
    : null;
  const note = outputs?.k === 'saved' ? `Saved ${outputs.files} file${outputs.files === 1 ? '' : 's'} · ${(outputs.bytes / 1024).toFixed(0)} KB packed` : null;

  return (
    <div className="flex flex-col items-end gap-1.5 min-w-0">
      <div className="flex items-center gap-1.5">
        {isInFlight && canCancel && !stale && (
          <button
            onClick={async () => {
              if (cancelBusy || cancelling) return;
              setCancelBusy(true);
              setCancelError(null);
              try { await cancelRun(run.id); }
              catch (e) { setCancelError(e instanceof Error ? e.message : String(e)); }
              finally { setCancelBusy(false); }
            }}
            disabled={cancelBusy || cancelling}
            className="btn btn-danger"
            title={cancelling ? 'Cancel already requested' : 'Stop the job: SIGTERM, then SIGKILL after 10 s'}
          >
            <X size={12} />
            {cancelling ? 'Cancelling…' : cancelBusy ? 'Sending…' : 'Cancel'}
          </button>
        )}
        {canOutputs && (
          <button
            onClick={() => { if (!outputsBusy && user) downloadOutputs(run.id, user.uid, setOutputs); }}
            disabled={outputsBusy}
            className="btn"
            title="Pack what the job wrote to $DUET_OUTPUT_DIR and save it as a .tar.gz"
          >
            {outputsBusy ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />}
            {outputs?.k === 'asking' ? 'Asking…' : outputs?.k === 'packing' ? 'Packing…' : outputs?.k === 'downloading' ? `${Math.round(outputs.frac * 100)}%` : 'Outputs'}
          </button>
        )}
        {run.status === 'completed' && onRegister && (
          <button
            onClick={() => onRegister(run)}
            className="btn btn-accent"
            title="Register one of the artifacts this run logged as a model version"
          >
            <Package size={12} />
            Register model
          </button>
        )}
        {!isInFlight && canCancel && (
          <button
            onClick={async () => {
              if (deleteBusy) return;
              if (!deleteArmed) {
                setDeleteArmed(true);
                setTimeout(() => setDeleteArmed(false), 3000);
                return;
              }
              setDeleteArmed(false);
              setDeleteBusy(true);
              setDeleteError(null);
              try { await deleteRun(run.id); }
              catch (e) {
                setDeleteError(e instanceof Error ? e.message : String(e));
                setDeleteBusy(false);
              }
            }}
            disabled={deleteBusy}
            className={`btn ${deleteArmed ? '!bg-rose-500/30 !border-rose-500/60 animate-pulse' : 'btn-ghost hover:!text-rose-300'}`}
            title={deleteArmed ? 'Click again within 3s to confirm' : 'Delete this run document'}
            aria-label="Delete run"
          >
            {deleteBusy ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
            {deleteArmed && <span>Confirm?</span>}
          </button>
        )}
      </div>
      {error && (
        <p className="text-[11px] text-[#f08c8c] font-mono max-w-[360px] truncate" title={error}>{error}</p>
      )}
      {!error && note && <p className="text-[11px] text-[var(--v-ok)] max-w-[360px] truncate">{note}</p>}
    </div>
  );
};
