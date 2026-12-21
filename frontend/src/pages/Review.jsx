import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client.js";
import { useSessionData } from "../components/session/useSessionData.js";
import LoadingBar from "../components/session/LoadingBar.jsx";
import ScreensPanel from "../components/session/ScreensPanel.jsx";
import SessionTimeline from "../components/session/SessionTimeline.jsx";
import ScanPathCard from "../components/session/ScanPathCard.jsx";
import FlightTelemetryCard from "../components/session/FlightTelemetryCard.jsx";
import RegionPieCard from "../components/session/RegionPieCard.jsx";
import RuleChecksPanel, { RuleChecksChip } from "../components/session/RuleChecksPanel.jsx";
import Checklist from "../components/session/Checklist.jsx";
import DebriefPanel, { DebriefChip, useDebriefJob } from "../components/session/DebriefPanel.jsx";
import { PopoutPortal, popOut, putBack, usePopout } from "../components/session/DockPopout.jsx";
import { reviewUrl } from "../components/session/queue.js";
import { useMavisVoice } from "../components/session/useMavisVoice.js";
import ReplayStrip from "../components/session/ReplayStrip.jsx";
import { DEFAULT_REPLAY_SPEED, useGuidedReplay } from "../components/session/useGuidedReplay.js";
import { useSeenTracker } from "../components/session/useSeenTracker.js";
import { useAuth } from "../auth/AuthContext.jsx";
import "./review.css";

// The docked column's width, as a share of the page (the CSS clamps it, see
// .rev--docked in review.css). Dragged like the sidebar; null = the default.
const DOCK_KEY = "reviewDockWidth";
function loadDockFrac() {
  try {
    const f = Number(localStorage.getItem(DOCK_KEY));
    return f > 0 && f < 1 ? f : null;
  } catch {
    return null;
  }
}

export default function Review() {
  const { id } = useParams();
  const nav = useNavigate();
  const { user } = useAuth() || {};
  const isInstructor = user && (user.role === "instructor" || user.role === "admin");
  // opened from the Sign-off queue: where this flight is in it, and sign-off opens the next one
  const [searchParams] = useSearchParams();
  const inQueue = searchParams.get("queue") === "1" && isInstructor;
  const queue = useQueuePosition(inQueue ? id : null);
  // checklist items still to answer (null = no checklist / not loaded): sign-off waits for 0
  const [checklistLeft, setChecklistLeft] = useState(null);
  const { err, summary, flight, flightLoaded, loadProgress, screens, timeline, scanPath, liveState, regionPie } =
    useSessionData({ id, live: false });
  // MAVIS's voice, played in step with the playhead, and its captions over the OTW view
  const voice = useMavisVoice({ id, flightStartMs: timeline.flightStartMs, curT: timeline.curT,
    playing: timeline.playing, speed: timeline.speed });
  // from the queue: the checklist's items, what's been shown of the flight, and the guided replay
  const [items, setItems] = useState([]);
  const [focusId, setFocusId] = useState(null);
  const toT = useCallback((epoch) => (timeline.flightStartMs ? epoch - timeline.flightStartMs / 1000 : 0),
    [timeline.flightStartMs]);
  const seen = useSeenTracker({ id, enabled: inQueue, curT: timeline.curT, playing: timeline.playing,
    speed: timeline.speed, flightStartMs: timeline.flightStartMs, totalT: timeline.totalT });
  const replay = useGuidedReplay({ items, timeline, toT, onFocus: setFocusId, enabled: inQueue });
  // a queued flight opens at 4x: the replay's speed between items (the speed menu changes it)
  useEffect(() => { if (inQueue && timeline.speed === 1) timeline.setSpeed(DEFAULT_REPLAY_SPEED); }, [inQueue]); // eslint-disable-line react-hooks/exhaustive-deps
  // SOP rule checks, the AI debrief and the incidents sit in a column docked
  // beside the videos -- always on screen, nothing to open. The title-bar
  // chips still summarise them; clicking one points at its section.
  const [rules, setRules] = useState({ evaluation: null, missing: false });
  // starts writing the AI debrief + every broken-rule note in the background if any are missing
  const debriefJob = useDebriefJob(id);
  const [flash, setFlash] = useState(null);
  const flashTimer = useRef(null);
  // The column can be popped out to its own window (another monitor); then the
  // videos and timeline take the whole page, until that window is closed.
  const popout = usePopout();
  const popTitleRef = useRef("");
  const onPop = useCallback(() => popOut(popTitleRef.current), []);
  const showDock = (which) => {
    if (popout) popout.focus();
    (popout?.document || document).getElementById(`rev-dock-${which}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    setFlash(which);
    clearTimeout(flashTimer.current);
    flashTimer.current = setTimeout(() => setFlash(null), 1200);
  };
  useEffect(() => () => clearTimeout(flashTimer.current), []);

  // Drag the dock's left edge to resize it; double-click puts it back.
  // Widening it squeezes the ground track away first (ScreensPanel fitGround).
  const revRef = useRef(null), dockRef = useRef(null);
  const [dockFrac, setDockFrac] = useState(loadDockFrac);
  const [dockDragging, setDockDragging] = useState(false);
  useEffect(() => {
    if (dockDragging) return;
    try {
      if (dockFrac == null) localStorage.removeItem(DOCK_KEY);
      else localStorage.setItem(DOCK_KEY, String(dockFrac));
    } catch { /* storage unavailable -- fine */ }
  }, [dockFrac, dockDragging]);
  function startDockDrag(e) {
    e.preventDefault();
    setDockDragging(true);
    // a share of the page, so it holds whatever the window/zoom
    const fracAt = (x) => {
      const r = revRef.current.getBoundingClientRect();
      return Math.min(0.95, Math.max(0.05, (r.right - x) / r.width));
    };
    const onMove = (ev) => setDockFrac(fracAt(ev.clientX));
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      // keep what the CSS limits actually allowed, so the edge stays under the pointer next time
      const r = revRef.current.getBoundingClientRect();
      setDockFrac(dockRef.current.getBoundingClientRect().width / r.width);
      setDockDragging(false);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }
  const loadRules = useCallback(async () => {
    try {
      setRules({ evaluation: await api.ruleResults(id), missing: false });
    } catch (e) {
      setRules({ evaluation: null, missing: e.status === 404 });
    }
  }, [id]);
  useEffect(() => { loadRules(); }, [loadRules]);

  // Opened from the queue: the checklist, in its own pane at the bottom of the docked column.
  // Made once (not on every playback frame), so it isn't redrawn while the video plays.
  const togglePlayRef = useRef(null);
  togglePlayRef.current = timeline.onTogglePlay;
  const togglePlay = useCallback(() => togglePlayRef.current?.(), []);
  const checklist = useMemo(() => (inQueue ? (
    <Checklist sessionId={id} flightStartMs={timeline.flightStartMs} seekTo={timeline.seekTo}
      playFrom={timeline.playFrom} onTogglePlay={togglePlay} popoutWin={popout}
      onLeft={setChecklistLeft} onRulesChanged={loadRules} onItems={setItems} focusId={focusId}
      replaying={replay.stopAt && (timeline.playing || ["waiting", "viewed"].includes(replay.status?.kind))} onPlayItem={replay.playItem}
      onAnswered={replay.answered} />
  ) : null), [inQueue, id, timeline.flightStartMs, timeline.seekTo, timeline.playFrom, togglePlay, popout, loadRules, focusId,
    replay.stopAt, timeline.playing, replay.status?.kind, replay.playItem, replay.answered]);

  if (err) return <div className="rev-error">Couldn't load this session.<br />{err}</div>;
  if (!summary || !flightLoaded)
    return <div className="rev-loading"><LoadingBar label="Loading session…" progress={loadProgress} /></div>;
  if (!flight.length)
    return (
      <div className="rev-error">
        No flight data in this session yet.
        <br />
        <button className="rail-btn" style={{ width: "auto", padding: "6px 14px", marginTop: 12 }}
          onClick={() => nav("/upload")}>
          Upload data
        </button>
      </div>
    );

  const curriculum = [...new Set((summary.flights || []).map((f) => f.title).filter(Boolean))].join(" · ");
  const popTitle = `Debrief & SOP checks · ${summary.session.name}`;
  popTitleRef.current = popTitle;
  const dockSlots = (
    <>
      <div id="rev-dock-debrief" className={"rev-dock__slot" + (flash === "debrief" ? " is-flash" : "")}>
        {/* the Pop out / Pop back button sits on the Debrief pane, so it's clear what moves */}
        <DebriefPanel sessionId={id} popped={!!popout} onPop={onPop} onPutBack={putBack} />
      </div>
      <div id="rev-dock-rules" className={"rev-dock__slot" + (flash === "rules" ? " is-flash" : "")}>
        <RuleChecksPanel sessionId={id} evaluation={rules.evaluation} missing={rules.missing} reload={loadRules}
          seekTo={timeline.seekTo} playFrom={timeline.playFrom} flightStartMs={timeline.flightStartMs}
          queueOpenedAt={inQueue ? queue.openedAt : null} checklistLeft={inQueue ? checklistLeft : null}
          seenShare={inQueue ? seen.share : null} flushSeen={inQueue ? seen.flush : null}
          traineeId={summary?.session?.pilot_user_id || null} />
      </div>
      {inQueue && (
        <div id="rev-dock-checklist" className={"rev-dock__slot" + (flash === "checklist" ? " is-flash" : "")}>
          {checklist}
        </div>
      )}
    </>
  );

  return (
    <div ref={revRef} className={"rev rev--embedded rev--no-rail rev--docked rev--zoom" + (popout ? " rev--popped" : "")
      + (dockDragging ? " is-dock-dragging" : "")}
      style={dockFrac != null ? { "--dock-w": `${(dockFrac * 100).toFixed(2)}%` } : undefined}>
      {/* No rail here -- the sidebar (outside .rev) already covers
          Sessions/Analytics/AOI Zones now that this view is embedded. */}
      <div className="rev-main">
        <div className="rev-titlebar">
          {inQueue && <QueueBar id={id} queue={queue} />}
          <h1>{summary.session.name}</h1>
          <span className="sub">{summary.session.aircraft || "aircraft n/a"} · {summary.session.sim_source || "sim n/a"}</span>
          <span className="spacer" />
          {/* which curriculum the session came from: top right, inside the title bar so the
              page grid keeps its four rows (an extra row squeezes the video screens) */}
          {/* pilot, score, grade, curriculum -- left to right */}
          {summary.pilot && <span className="rev-curriculum" title="Pilot"><small>Pilot</small> {summary.pilot}</span>}
          {summary.score?.total != null && (
            <span className="rev-curriculum" title="Score"><small>Score</small> {summary.score.total}</span>
          )}
          {summary.score?.grade && (
            <span className="rev-curriculum" title="Grade"><small>Grade</small> {summary.score.grade}</span>
          )}
          {curriculum && <span className="rev-curriculum" title="Curriculum"><small>Curriculum</small> {curriculum}</span>}
          {inQueue && checklistLeft != null && (
            <button type="button" className={"rc-chip" + (checklistLeft ? " has-warn" : "")} style={{ whiteSpace: "nowrap" }}
              onClick={() => showDock("checklist")}
              title="Sign-off checklist: the moments that need your answer">
              Checklist {checklistLeft ? `${checklistLeft} left` : "✓"}
            </button>
          )}
          {voice.hasAudio && (
            <button type="button" className={"rc-chip" + (voice.on ? "" : " is-off")} style={{ whiteSpace: "nowrap" }}
              onClick={() => voice.setOn((v) => !v)} aria-pressed={voice.on}
              title={voice.silentForSpeed ? "MAVIS's voice is silent above 2× (captions still show)"
                : voice.on ? "MAVIS's voice plays with the flight: click to mute" : "Click to hear MAVIS's voice with the flight"}>
              {voice.on ? "🔊" : "🔇"} Voice{voice.silentForSpeed ? " (captions above 2×)" : ""}
            </button>
          )}
          <RuleChecksChip evaluation={rules.evaluation} missing={rules.missing}
            onClick={() => showDock("rules")} />
          <DebriefChip job={debriefJob} onClick={() => showDock("debrief")} />
          {/* popped out: the Debrief pane (and its button) is in the other window, so offer the way back here */}
          {popout && (
            <button type="button" className="rc-chip rev-putback" onClick={putBack}
              title="Close the other window and pop Debrief and SOP rule checks back on this page">⇲ Pop back Debrief &amp; SOP</button>
          )}
        </div>

        <ScreensPanel {...screens} fitGround caption={voice.caption} />
        <SessionTimeline {...timeline} strip={inQueue ? (
          <ReplayStrip minT={timeline.chartMinT} maxT={timeline.chartMaxT} items={items}
            breaches={(rules.evaluation?.results || []).filter((r) => (r.final_verdict || r.verdict) === "fail")
              .flatMap((r) => (r.violations || []).filter((v) => v.t0 != null)
                .map((v) => ({ a: toT(v.t0), b: toT(v.t1 ?? v.t0), title: r.title })))}
            seen={seen.seen} share={seen.share} toT={toT} onSeek={timeline.seekTo} replay={replay} />
        ) : null} />

        <div className="rev-bottom rev-bottom--telemetry">
          <ScanPathCard {...scanPath} />
          <RegionPieCard {...regionPie} />
          <FlightTelemetryCard {...liveState} />
        </div>
      </div>

      {popout ? (
        <PopoutPortal title={popTitle}>
          <div className="rev rev--popout">
            {/* which flight this is, at a glance from across the room */}
            <header className="rev-popout__head">
              <h1>{summary.session.name}</h1>
              <span className="rev-popout__meta">
                {summary.pilot && <span><small>Pilot</small> {summary.pilot}</span>}
                {summary.score?.grade && <span><small>Grade</small> {summary.score.grade}</span>}
                {curriculum && <span><small>Curriculum</small> {curriculum}</span>}
              </span>
            </header>
            <div className={"rev-dock rev-dock--popout" + (inQueue ? " rev-dock--queue" : "")}>{dockSlots}</div>
          </div>
        </PopoutPortal>
      ) : (
        <aside className={"rev-dock" + (inQueue ? " rev-dock--queue" : "")} ref={dockRef}
          aria-label={inQueue ? "Debrief, SOP rule checks and checklist" : "Debrief and SOP rule checks"}>
          <div className="rev-dock__resizer" role="separator" aria-orientation="vertical"
            title="Drag to resize · double-click to reset"
            onPointerDown={startDockDrag} onDoubleClick={() => setDockFrac(null)} />
          {dockSlots}
        </aside>
      )}

    </div>
  );
}

// Where this flight is in the Sign-off queue (the waiting flights, in the order
// they're reviewed), and when it was opened (saved with the sign-off).
function useQueuePosition(id) {
  const [order, setOrder] = useState(null);
  const openedAt = useRef(Date.now()).current;
  useEffect(() => {
    if (!id) return undefined;
    let alive = true;
    api.signoffQueue().then((q) => alive && setOrder(q.order || [])).catch(() => alive && setOrder([]));
    return () => { alive = false; };
  }, [id]);
  const i = order ? order.indexOf(id) : -1;
  return {
    openedAt, loaded: order != null, total: order?.length || 0, index: i,
    prev: i > 0 ? order[i - 1] : null,
    next: order && i >= 0 && i < order.length - 1 ? order[i + 1] : null,
  };
}

function QueueBar({ queue }) {
  const nav = useNavigate();
  return (
    <span className="rev-queue" aria-label="Sign-off queue">
      <Link to="/signoff" className="rev-queue__back" title="Back to the Sign-off queue">← Queue</Link>
      {queue.loaded && (
        <span className="rev-queue__pos">
          {queue.index >= 0 ? `${queue.index + 1} of ${queue.total}` : "not in the queue"}
        </span>
      )}
      <button type="button" className="secondary rev-queue__nav" disabled={!queue.prev}
        onClick={() => nav(reviewUrl(queue.prev))} title="The flight before this one in the queue">‹</button>
      <button type="button" className="secondary rev-queue__nav" disabled={!queue.next}
        onClick={() => nav(reviewUrl(queue.next))} title="Skip to the next flight in the queue without signing this one off">›</button>
    </span>
  );
}
