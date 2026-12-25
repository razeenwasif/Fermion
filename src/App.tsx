import { useState, useEffect, useRef, useMemo } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Compare } from './components/Compare';
import { ModelsView } from './components/models/ModelsView';
import { RegisterModel } from './components/models/RegisterModel';
import { FeedbackView } from './components/Feedback';
import { Architecture } from './components/Architecture';
import { Methodology } from './components/Methodology';
import { CommandPalette } from './components/CommandPalette';
import type { PaletteAction } from './components/CommandPalette';
import { AuthModal } from './components/AuthModal';
import { CancelSubscriptionDialog } from './components/CancelSubscriptionDialog';
import { findNavItem } from './lib/nav';
import { Sidebar, SidebarDrawer, WindowStrip } from './components/shell/Sidebar';
import { TopBar } from './components/shell/TopBar';
import { CardTable } from './components/fleet/CardTable';
import type { FitPreview, JobPreset } from './components/fleet/CardTable';
import { SiliconPanels } from './components/silicon/SiliconPanels';
import { NewJobSheet } from './components/jobs/NewJobSheet';
import { TicketPopup } from './components/jobs/TicketPopup';
import { InferenceView } from './components/inference/InferenceView';
import { SweepsView } from './components/sweeps/SweepsView';
import { RunsTable } from './components/tracking/RunsTable';
import { MissionTimeline } from './components/mission/MissionTimeline';
import { RunWorkbench } from './components/mission/RunWorkbench';
import { isLive } from './components/mission/runStatus';
import type { MissionView } from './components/mission/MissionViewSwitch';
import { useAuth } from './lib/auth';
import { useFleet } from './lib/fleet';
import type { Pod } from './lib/fleet';
import { useRuns } from './lib/runs';
import { noticeTarget, useNotifications, type Notice } from './lib/notifications';
import type { Run } from './lib/runs';
import { useConsoleEvents, fmtConsoleTs, severityClass } from './lib/console';
import { summariseFleet, useUtilHistory } from './lib/fleetSummary';

// ─── Types & Mock Data ────────────────────────────────────────────────────────
// Fleet and Mission are both live: see lib/fleet.ts and lib/runs.ts. The cluster
// coordinator's bridge (cluster/) projects state into Firestore at /pods and
// /runs respectively. See docs/CONTROL_PLANE.md.

// ─── Tab views ────────────────────────────────────────────────────────────────

// ── Console view — live event stream derived from /pods + /runs ──────────
const ConsoleView = ({
  pods,
  runsActive,
  runsRecent,
}: {
  pods: Pod[];
  runsActive: Run[];
  runsRecent: Run[];
}) => {
  const allRuns = useMemo(() => [...runsActive, ...runsRecent], [runsActive, runsRecent]);
  const events = useConsoleEvents(pods, allRuns);
  const logEndRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Scroll the log pane to its bottom by setting scrollTop directly on the
    // container. We deliberately don't call scrollIntoView on the sentinel —
    // if any ancestor isn't strictly scroll-constrained, scrollIntoView walks
    // up the DOM and silently shifts an overflow-hidden parent's scrollTop,
    // which the user then can't scroll back (no scrollbar to drag).
    const container = logEndRef.current?.parentElement;
    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [events.length]);
  return (
    <>
      <div className="flex items-center gap-2 px-4 pt-3.5 pb-2">
        <h2 className="text-[13px] font-semibold">Events</h2>
        {runsActive.length > 0 && <span className="w-1.5 h-1.5 rounded-full bg-oracle-accent animate-nexus-breathe" title="Runs in flight" />}
        <span className="ml-auto text-[11.5px] text-[var(--v-faint)] tabular-nums">{events.length} event{events.length === 1 ? '' : 's'}</span>
      </div>
      <div className="flex-1 min-h-0 px-2 pb-2 overflow-y-auto custom-scrollbar font-mono text-[11.5px] leading-[1.6]">
        {events.length === 0 ? (
          <div className="px-2 py-2 text-[var(--v-dim)]">Waiting for the first change…</div>
        ) : (
          events.map((e) => (
            <div
              key={e.id}
              className={`flex gap-3.5 px-2 py-[3px] rounded-md hover:bg-[var(--v-s2)] ${severityClass(e.severity)}`}
            >
              <span className="text-[var(--v-faint)] shrink-0 tabular-nums">{fmtConsoleTs(e.ts)}</span>
              <span className="text-[var(--v-faint)] shrink-0 w-12">{e.source}</span>
              <span className="min-w-0 break-words">{e.message}</span>
            </div>
          ))
        )}
        <div ref={logEndRef} />
      </div>
    </>
  );
};

// A link into the app (/?tab=mission&run=j-…), as a push notification opens: read once at load, then
// dropped from the address bar.
const LINK = (() => {
  try { const q = new URLSearchParams(window.location.search); return { tab: q.get('tab'), run: q.get('run') }; }
  catch { return { tab: null, run: null }; }
})();

// ─── Main App ─────────────────────────────────────────────────────────────────
export default function App() {
  const [activeTab, setActiveTab] = useState<string>(() =>
    LINK.run ? 'mission' : LINK.tab && findNavItem(LINK.tab) ? LINK.tab : 'cluster');
  useEffect(() => {
    if (window.location.search) window.history.replaceState(null, '', window.location.pathname + window.location.hash);
  }, []);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [authPromptOpen, setAuthPromptOpen] = useState(false);
  // The sidebar: a column you can shut (remembered) in a wide window, a drawer in a narrow one.
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(() => { try { return localStorage.getItem('nexus.sidebar') !== 'shut'; } catch { return true; } });
  useEffect(() => { try { localStorage.setItem('nexus.sidebar', sidebarOpen ? 'open' : 'shut'); } catch { /* storage blocked */ } }, [sidebarOpen]);
  const toggleSidebar = () => {
    if (window.matchMedia('(min-width: 768px)').matches) setSidebarOpen((o) => !o);
    else setDrawerOpen((o) => !o);
  };
  const [compareSweepPreselect, setCompareSweepPreselect] = useState<string | null>(null);
  const [compareIdsPreselect, setCompareIdsPreselect] = useState<string[] | null>(null);
  const [registerModelRun, setRegisterModelRun] = useState<Run | null>(null);
  const [cancelSubOpen, setCancelSubOpen] = useState(false);
  // Mission: Timeline vs Runs workbench, remembered per browser; the
  // selected run is shared so switching views keeps your place.
  const [missionView, setMissionViewState] = useState<MissionView>(() => {
    if (LINK.run) return 'runs';
    try { return localStorage.getItem('nexus.missionView') === 'runs' ? 'runs' : 'timeline'; } catch { return 'timeline'; }
  });
  const setMissionView = (v: MissionView) => {
    setMissionViewState(v);
    try { localStorage.setItem('nexus.missionView', v); } catch { /* storage blocked */ }
  };
  const [missionRunId, setMissionRunId] = useState<string | null>(LINK.run);
  const { signOut, viewAsTier, upgradeTier, user, isAdmin } = useAuth();
  // New job (cluster coordinator): a sheet over the Fleet, which shows its placement preview.
  const [newJobOpen, setNewJobOpen] = useState(false);
  const [newJobPreset, setNewJobPreset] = useState<JobPreset | null>(null);
  const [fitPreview, setFitPreview] = useState<FitPreview | null>(null);
  const openNewJob = (preset?: JobPreset) => {
    if (!user) { setAuthPromptOpen(true); return; }
    setNewJobPreset(preset ?? null);
    setNewJobOpen(true);
    setActiveTab('cluster');
  };
  const openRegisterModel = (run: Run) => {
    if (!user) { setAuthPromptOpen(true); return; }
    setRegisterModelRun(run);
  };

  // Global ⌘K (palette) and ⌘\ (sidebar)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      } else if ((e.metaKey || e.ctrlKey) && e.key === '\\') {
        e.preventDefault();
        toggleSidebar();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // Notifications (the bell, and the Mac app's native ones) open their run, sweep or Fleet.
  const [ticketFocus, setTicketFocus] = useState<{ id: string } | null>(null);
  const openNotice = (n: Notice) => {
    if (n.kind === 'ticket' && n.job_id) setTicketFocus({ id: n.job_id });
    const t = noticeTarget(n);
    setActiveTab(t.tab);
    if (t.runId) { setMissionView('runs'); setMissionRunId(t.runId); }
  };
  const notices = useNotifications(openNotice);

  const handlePaletteAction = (action: PaletteAction) => {
    switch (action.kind) {
      case 'tab':      setActiveTab(action.tab); break;
      case 'signin':   setAuthPromptOpen(true); break;
      case 'signout':  signOut(); break;
      case 'viewAs':   viewAsTier(action.tier); break;
      case 'upgrade':  upgradeTier(action.tier); break;
      case 'startRun':   openNewJob(); break;
      case 'startSweep': openNewJob({ sweep: true }); break;
      case 'cancelSubscription':
        if (!user) { setAuthPromptOpen(true); break; }
        setCancelSubOpen(true);
        break;
    }
  };

  const fleet = useFleet();
  // Sweeps and Compare need older runs than the Mission's recent few.
  const runs = useRuns(200);
  const allRuns = useMemo(() => [...runs.active, ...runs.recent], [runs.active, runs.recent]);
  // In-flight runs whose pod is still up; zombies from offline pods don't count.
  const liveRuns = useMemo(() => runs.active.filter((r) => isLive(r, fleet.pods)), [runs.active, fleet.pods]);
  const fleetEvents = useConsoleEvents(fleet.pods, allRuns);
  const summary = useMemo(() => summariseFleet(fleet.pods), [fleet.pods]);
  const utilHistory = useUtilHistory(summary.avgUtil);
  const activeNavItem = findNavItem(activeTab);
  const canAct = (run: Run) => isAdmin || (!!user && run.created_by_uid === user.uid);

  const sidebar = {
    activeTab, onSelect: setActiveTab, counts: { mission: liveRuns.length },
    fleet: summary, fleetLoading: fleet.loading, fleetError: fleet.error, activeRuns: liveRuns.length,
    onOpenPalette: () => setPaletteOpen(true), onCancelSubscription: () => setCancelSubOpen(true),
  };

  return (
    <>
      <div className="relative h-[100dvh] flex text-oracle-text overflow-hidden font-sans antialiased">
        <WindowStrip />
        <Sidebar open={sidebarOpen} {...sidebar} />

        <div className="flex-1 min-w-0 flex flex-col">
          <TopBar
            page={activeNavItem}
            sidebarOpen={sidebarOpen}
            onToggleSidebar={toggleSidebar}
            utilHistory={utilHistory}
            avgUtil={summary.avgUtil}
            notices={notices.items}
            unread={notices.unread}
            onOpenNotice={openNotice}
          />

          <main className="flex-1 min-w-0 min-h-0 flex flex-col relative px-3 pb-3">
            <AnimatePresence mode="wait">

              {/* FLEET — live cluster map */}
              {activeTab === 'cluster' && (
                <motion.div key="fleet" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <CardTable
                    pods={fleet.pods}
                    runs={allRuns}
                    loading={fleet.loading}
                    error={fleet.error}
                    canSubmit={isAdmin}
                    preview={newJobOpen ? fitPreview : null}
                    onNewJob={openNewJob}
                    onOpenMission={() => setActiveTab('mission')}
                  />
                </motion.div>
              )}

              {/* MISSION — run timeline */}
              {activeTab === 'mission' && (
                <motion.div key="mission" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  {missionView === 'runs' ? (
                    <RunWorkbench
                      runs={allRuns}
                      pods={fleet.pods}
                      events={fleetEvents}
                      selectedId={missionRunId}
                      onSelect={setMissionRunId}
                      view={missionView}
                      onViewChange={setMissionView}
                      currentUid={user?.uid ?? null}
                      canAct={canAct}
                      onRegister={openRegisterModel}
                      onStartRun={() => openNewJob()}
                      onCompare={() => setActiveTab('compare')}
                    />
                  ) : (
                    <MissionTimeline
                      runs={allRuns}
                      pods={fleet.pods}
                      loading={runs.loading}
                      error={runs.error}
                      canAct={canAct}
                      onStartRun={() => openNewJob()}
                      onCreateSweep={() => openNewJob({ sweep: true })}
                      onCompare={() => setActiveTab('compare')}
                      onRegister={openRegisterModel}
                      selectedId={missionRunId}
                      onSelect={setMissionRunId}
                      view={missionView}
                      onViewChange={setMissionView}
                    />
                  )}
                </motion.div>
              )}

              {/* CONSOLE VIEW — the fleet and run event stream */}
              {activeTab === 'terminal' && (
                <motion.div key="console" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col panel overflow-hidden">
                   <ConsoleView pods={fleet.pods} runsActive={runs.active} runsRecent={runs.recent} />
                </motion.div>
              )}

              {/* SWEEPS — the coordinator's sweeps, grouped from /runs by sweep_id */}
              {activeTab === 'sweeps' && (
                <motion.div key="sweeps" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <SweepsView
                    runs={allRuns}
                    pods={fleet.pods}
                    canAct={canAct}
                    onNewSweep={() => openNewJob({ sweep: true })}
                    onCompare={(sweepId) => { setCompareSweepPreselect(sweepId); setActiveTab('compare'); }}
                    onOpenRun={(runId) => { setMissionRunId(runId); setActiveTab('mission'); }}
                  />
                </motion.div>
              )}

              {/* MODELS — artifacts (fermion_track) and the model registry built on them */}
              {activeTab === 'models' && (
                <motion.div key="models" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <ModelsView runs={allRuns} pods={fleet.pods} onOpenRun={(id) => { setMissionRunId(id); setMissionView('runs'); setActiveTab('mission'); }} />
                </motion.div>
              )}

              {/* INFERENCE — serve a GGUF model on the cluster (phase 3) */}
              {activeTab === 'inference' && (
                <motion.div key="inference" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <InferenceView pods={fleet.pods} />
                </motion.div>
              )}

              {/* COMPARE — overlay any metric of 2–10 runs, config diff, summary */}
              {activeTab === 'compare' && (
                <motion.div key="compare" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <Compare
                    runs={allRuns}
                    preselectSweepId={compareSweepPreselect}
                    preselectIds={compareIdsPreselect}
                    onPreselectConsumed={() => { setCompareSweepPreselect(null); setCompareIdsPreselect(null); }}
                  />
                </motion.div>
              )}

              {/* EXPERIMENTS — every run's config and results: sort, filter, group (tab id kept from Analytics) */}
              {activeTab === 'analytics' && (
                <motion.div key="experiments" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                  <RunsTable
                    runs={allRuns}
                    pods={fleet.pods}
                    onCompare={(ids) => { setCompareIdsPreselect(ids); setActiveTab('compare'); }}
                    onOpenRun={(id) => { setMissionRunId(id); setMissionView('runs'); setActiveTab('mission'); }}
                  />
                </motion.div>
              )}

              {/* SILICON VIEW — live /pods utilisation */}
              {activeTab === 'hardware' && (
                <motion.div key="silicon" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                   <SiliconPanels pods={fleet.pods} runs={allRuns} />
                </motion.div>
              )}

              {/* ARCHITECTURE VIEW — Reference: how it's built */}
              {activeTab === 'architecture' && (
                <motion.div key="architecture" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                   <Architecture />
                </motion.div>
              )}

              {/* METHODOLOGY VIEW — Reference: why those choices */}
              {activeTab === 'methodology' && (
                <motion.div key="methodology" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 min-h-0 flex flex-col">
                   <Methodology />
                </motion.div>
              )}

              {/* FEEDBACK VIEW — user-submitted bugs / features / general */}
              {activeTab === 'feedback' && (
                <motion.div key="feedback" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.1 }} className="flex-1 overflow-y-auto custom-scrollbar">
                   <FeedbackView />
                </motion.div>
              )}

            </AnimatePresence>
          </main>
        </div>
      </div>

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        onAction={handlePaletteAction}
      />
      <AuthModal
        open={authPromptOpen}
        onClose={() => setAuthPromptOpen(false)}
      />
      <TicketPopup runs={allRuns} pods={fleet.pods} canAnswer={isAdmin} focusId={ticketFocus} />
      <NewJobSheet
        open={newJobOpen}
        preset={newJobPreset}
        pods={fleet.pods}
        runs={allRuns}
        onClose={() => setNewJobOpen(false)}
        onPreview={setFitPreview}
        onOpenMission={() => setActiveTab('mission')}
      />
      {registerModelRun && <RegisterModel run={registerModelRun} onClose={() => setRegisterModelRun(null)} onDone={() => setActiveTab('models')} />}
      <CancelSubscriptionDialog
        open={cancelSubOpen}
        onClose={() => setCancelSubOpen(false)}
      />
      <SidebarDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} {...sidebar} />
    </>
  );
}
