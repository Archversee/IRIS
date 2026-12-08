import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMavisState, useMavisStatus } from "./hooks/useMavisSocket.js";
import { useInstructorVoice } from "./hooks/useInstructorVoice.js";
import { mavisApi } from "./api/mavisApi.js";
import { api } from "../api/client.js";
import MainMenu from "./components/MainMenu.jsx";
import FreeFlightMenu from "./components/FreeFlightMenu.jsx";
import InFlightPanel from "./components/InFlightPanel.jsx";
import ReadingLesson from "./components/reading/ReadingLesson.jsx";
import ConfirmDialog from "./components/ConfirmDialog.jsx";
import "./live.css";

// After End Session, how long to wait for MAVIS's scorecard before going
// straight to the save screen anyway.
const SCORECARD_WAIT_MS = 15000;

// Slice B/C/I: main menu -> reading lesson (preflight/cockpit walk-around,
// no telemetry, shown via ?reading=<id> -- these are never selected
// server-side, see LessonTree.jsx's comment) OR in-flight HUD. Embedded
// in the shared sidebar shell, not fullscreen. See docs/LIVE_REBUILD_PLAN.md.
//
// `freeFlight` (from the /live/freeflight route) swaps the menu screen for
// FreeFlightMenu (single Start button, no visitor/trainee/pilot cards) --
// everything past that point (HUD, scoring, end-of-session flow) is
// identical, since MAVIS logs/records every session the same way now
// regardless of which menu started it.
export default function LiveCoach({ freeFlight = false }) {
  const status = useMavisStatus();
  const state = useMavisState();
  const [searchParams] = useSearchParams();
  const nav = useNavigate();
  // Purely local, deliberately -- MAVIS never nulls out session_id on
  // quit (it only mints a fresh one on the next /demo/start), so deriving
  // "in lesson" from its mere presence shows a stale scorecard/session
  // forever after ending one. The original app owns this the same way
  // (a client-side body.inlesson flag), not from server state.
  const [startedHere, setStartedHere] = useState(false);
  const [confirmingEnd, setConfirmingEnd] = useState(false);
  const [ending, setEnding] = useState(false); // End Session confirmed, waiting for MAVIS's scorecard
  const [confirmingRestart, setConfirmingRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [restartError, setRestartError] = useState(null);
  const inLesson = startedHere;
  const readingId = searchParams.get("reading");
  // startedHere is lost when this page unmounts (switching tabs) -- if MAVIS
  // says a lesson is still running, reattach to it instead of showing the
  // start menu (which would start a second session). Not on the reading
  // (walk-around/cockpit) pages, which should still open normally.
  useEffect(() => {
    if (state?.lesson_running && !readingId) setStartedHere(true);
  }, [state?.lesson_running, readingId]);
  // Instructor voice plays in this browser while flying (not over the
  // scorecard -- same rule as the original MAVIS page).
  useInstructorVoice(state?.audio, inLesson && !state?.scorecard);

  // Marks this session as no longer in progress -- Live Monitor's picker
  // (GET /sessions/running, under IRIS now) filters on ended_at is null, and
  // LiveAdapter.py polls it to stop the OBS recording. Set on End Session,
  // and also when a lesson finishes on its own (effect below). Fly again does not
  // reopen it: that is a new session.
  async function markEnded() {
    const sid = state?.session_id;
    if (!sid) return;
    try {
      await api.updateSession(sid, { ended_at: new Date().toISOString() });
    } catch {
      // best-effort -- Live Monitor just keeps listing it as running
    }
  }

  // A lesson that finishes on its own (its scorecard appears without End
  // Session being pressed) ends the session the same way End Session does:
  // ended_at set, so OBS stops recording. endedRef = the session already
  // marked; flyingAgainRef holds off until the old scorecard has cleared.
  const endedRef = useRef(null);
  const flyingAgainRef = useRef(false);
  const sid = state?.session_id;
  const hasScorecard = !!state?.scorecard;
  useEffect(() => {
    if (!hasScorecard) {
      flyingAgainRef.current = false;
      return;
    }
    if (!inLesson || !sid || flyingAgainRef.current || endedRef.current === sid) return;
    endedRef.current = sid;
    markEnded();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasScorecard, inLesson, sid]);

  // Scorecard "Fly again": a whole new cycle. The finished session stays ended (its
  // OBS recording stops) and MAVIS starts a NEW session, which gets its own recording.
  // (Restart, by contrast, stays in the same session.)
  async function flyAgain() {
    flyingAgainRef.current = true;
    if (sid && endedRef.current !== sid) {     // normally already marked when the scorecard appeared
      endedRef.current = sid;
      await markEnded();
    }
    try {
      await mavisApi.relaunchNew();
    } catch {
      // best-effort -- the HUD's own Restart button shows errors
    }
  }

  // Topbar "End Session" -- doesn't jump back to the menu immediately
  // anymore: quit() populates state.scorecard (as a practice/incomplete
  // summary if the flight wasn't finished), so this stays on the HUD long
  // enough for that scorecard-then-upload flow below to run, same as a
  // natural circuit completion.
  //
  // ended_at is set FIRST: it's what LiveAdapter.py polls to stop OBS, so
  // the recording stops the moment the trainee confirms, whatever MAVIS
  // does next. If MAVIS's quit fails, or no scorecard shows up in time
  // (see the effect below), go straight to the save screen instead of
  // silently dropping back to the start menu.
  async function confirmEndSession() {
    setConfirmingEnd(false);
    endedRef.current = state?.session_id;
    await markEnded();
    setEnding(true);
    try {
      await mavisApi.quit();
    } catch {
      goToSave();
    }
  }

  // Topbar "Restart": back to the lesson's start position and fly it again, in the
  // same session and flight (MAVIS keeps the session_id, so recording/IRIS carry on).
  async function confirmRestart() {
    setConfirmingRestart(false);
    setRestarting(true);
    setRestartError(null);
    try {
      await mavisApi.relaunch();
    } catch (e) {
      setRestartError(e.message || "Couldn't restart.");
    } finally {
      setRestarting(false);
    }
  }

  function goToSave() {
    const sid = state?.session_id;
    setEnding(false);
    setStartedHere(false);
    nav(sid ? `/sessions/${sid}/save` : "/upload");
  }

  useEffect(() => {
    if (!ending) return;
    if (state?.scorecard) {
      setEnding(false);
      return;
    }
    const t = setTimeout(goToSave, SCORECARD_WAIT_MS);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ending, state?.scorecard]);

  // From the scorecard's "Finish & save" button -- score first (already on
  // screen), then the Save Session page (name, pilot, aircraft, notes,
  // video linking -- no CSV, MAVIS already logged the flight), whose Next
  // button opens this session's review.
  async function backToDashboardHome() {
    const sid = state?.session_id;
    try {
      // post the finished run to the leaderboard now -- quit() doesn't, and
      // MAVIS would otherwise hold it until the next flight is set up
      await mavisApi.scoreSubmit();
    } catch {
      // best-effort
    }
    try {
      await mavisApi.quit();
    } catch {
      // best-effort
    }
    await markEnded();
    await closeOtherScreens();
    setStartedHere(false);
    nav(sid ? `/sessions/${sid}/save` : "/upload");
  }

  // Finish & save / discard: the other screens on this run (a second tablet,
  // the sim PC) still have it open -- MAVIS tells them it's closed.
  async function closeOtherScreens() {
    try {
      await mavisApi.close();
    } catch {
      // best-effort -- the other screens just stay on the scorecard
    }
  }

  // ...and this is the other end: another screen closed the run (state.closed
  // moved on since this page first saw it) -- leave the lesson for the menu.
  const closed = state?.closed;
  const closedSeenRef = useRef(null);
  useEffect(() => {
    if (closed == null) return;
    const seen = closedSeenRef.current;
    closedSeenRef.current = closed;
    if (seen == null || seen === closed) return;
    setEnding(false);
    setConfirmingEnd(false);
    setConfirmingRestart(false);
    setStartedHere(false);
  }, [closed]);

  // From the scorecard's "Finish & discard" button -- same quit as above,
  // but deletes the IRIS session record instead of going to Upload, then
  // drops back to this page's own start menu (Free Flight / Basic Flight).
  async function finishAndDiscard() {
    const sid = state?.session_id;
    try {
      await mavisApi.scoreDrop();   // a discarded run stays off the leaderboard
    } catch {
      // best-effort
    }
    try {
      await mavisApi.quit();
    } catch {
      // best-effort
    }
    if (sid) {
      try {
        await api.deleteSession(sid);
      } catch {
        // best-effort -- fall back to at least marking it ended
        await markEnded();
      }
    }
    await closeOtherScreens();
    setStartedHere(false);
  }

  if (readingId && !inLesson) {
    return (
      <div className="mavis-shell mavis-shell--reading">
        <ReadingLesson
          lessonId={readingId}
          data={state?.reading_lessons?.[readingId]}
        />
      </div>
    );
  }

  const toolbar = (
    <div className="mavis-topbar">
      <span
        className={"mavis-status-dot" + (status === "open" ? " is-up" : "")}
        title={status === "open" ? "MAVIS backend running" : `MAVIS backend down (${status})`}
        aria-label={status === "open" ? "MAVIS backend running" : "MAVIS backend down"}
      />
      {inLesson && !state?.scorecard && (
        <button type="button" className="secondary" disabled={ending} onClick={() => setConfirmingEnd(true)}>
          {ending ? "Ending…" : "‹ End Session"}
        </button>
      )}
      {inLesson && !state?.scorecard && (
        <button type="button" className="secondary" disabled={ending || restarting}
          title="Back to the start position and fly the lesson again"
          onClick={() => setConfirmingRestart(true)}>
          {restarting ? "Restarting…" : "↺ Restart"}
        </button>
      )}
      {restartError && <span className="mavis-topbar__error" role="alert">{restartError}</span>}
    </div>
  );

  return (
    <div className={inLesson ? "mavis-shell mavis-shell--hud" : "mavis-shell mavis-shell--menu"}>
      {!inLesson && toolbar}
      {inLesson ? (
        <InFlightPanel state={state} toolbar={toolbar} onMainMenu={backToDashboardHome}
          onDiscard={finishAndDiscard} onFlyAgain={flyAgain} />
      ) : freeFlight ? (
        <FreeFlightMenu onStarting={() => setStartedHere(true)} />
      ) : (
        <MainMenu state={state} onStarting={() => setStartedHere(true)} />
      )}
      {confirmingRestart && (
        <ConfirmDialog
          title="Restart from the start?"
          message="Your aircraft goes back to where this lesson starts and the lesson begins again. This attempt won't be scored."
          confirmLabel="Restart"
          onConfirm={confirmRestart}
          onCancel={() => setConfirmingRestart(false)}
        />
      )}
      {confirmingEnd && (
        <ConfirmDialog
          title="End session?"
          message="This will end the current lesson and take you back to the main menu."
          confirmLabel="End session"
          onConfirm={confirmEndSession}
          onCancel={() => setConfirmingEnd(false)}
        />
      )}
    </div>
  );
}
