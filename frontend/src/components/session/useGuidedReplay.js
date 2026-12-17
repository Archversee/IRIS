// Stopping at the checklist's items while the flight plays (docs/SIGNOFF_QUEUE.md §5.1), on a
// flight opened from the Sign-off queue. Whatever plays the flight -- ▶, "Replay whole flight",
// a checklist item's "Play from 5 s before" -- at whatever speed is picked in the timeline's
// speed menu: back to normal speed SLOW_BEFORE_S before each item still to answer, through
// the moment itself, then a pause for the answer. Once it's answered, on again at the speed it
// was going before. Answered items and stretches with nothing to answer go by at that speed.
//
// It changes the speed only at those two points, so picking another speed in the menu while
// it plays is kept (it's the speed it goes back to after the next item). "Stop at items" can be
// turned off (remembered per browser); then playback is just playback.
//
// Picking an item in the checklist (playItem) plays just that one, answered or not: from a few
// seconds before at the menu's speed (4x if it's on 1x), normal speed from the item itself,
// through its moment, then a pause.
import { useCallback, useEffect, useRef, useState } from "react";

export const DEFAULT_REPLAY_SPEED = 4;   // a queued flight opens at it; "Replay whole flight" / an item from 1x
const SLOW_BEFORE_S = 10;                // normal speed from this long before an item
const END_MARGIN_S = 0.5;                // stop here rather than loop back to the start
const STOP_KEY = "signoffStopAtItems";

// how long "the moment" runs after the item's time, before the pause for the answer
export function momentAfter(it) {
  const c = it.context || {};
  if (it.kind === "breach") return Math.min(20, Math.max(3, c.dur_s || 0));
  if (it.kind === "callout") return Math.min(15, (c.voice?.played_s || 2) + 3);
  return 3;
}

function loadStopAt() {
  try { return localStorage.getItem(STOP_KEY) !== "0"; } catch { return true; }
}

export function useGuidedReplay({ items, timeline, toT, onFocus, enabled }) {
  const { playing, curT, totalT, speed, seekTo } = timeline;
  const [stopAt, setStopAtState] = useState(loadStopAt);
  const [status, setStatus] = useState(null);     // {kind: "cruise"|"slow"|"waiting"|"done", item?}
  const target = useRef(null);                     // the item slowed down for: {id, end, item}
  const cruise = useRef(null);                     // the speed to go back to after it
  const t = useRef({});
  t.current = timeline;
  const statusRef = useRef(null);
  statusRef.current = status;
  // Once an item's been picked or rated, it only stops at items from there on: an earlier one still
  // to answer whose moment overlaps (a callout cut off by the one just rated, say) isn't gone back
  // to. Going back before it by hand (or "Replay whole flight") lifts that.
  const floor = useRef(-Infinity);
  const active = enabled && stopAt;

  const play = () => { if (!t.current.playing) t.current.onTogglePlay(); };
  const pause = () => { if (t.current.playing) t.current.onTogglePlay(); };

  const pending = (items || [])
    .filter((it) => it.t != null && it.answer == null)
    .map((it) => ({ it, rel: toT(it.t), end: toT(it.t) + momentAfter(it) }))
    .sort((a, b) => a.rel - b.rel);

  // back to the speed it was going before the item it slowed down for
  const resumeSpeed = () => {
    if (cruise.current != null && t.current.speed !== cruise.current) t.current.setSpeed(cruise.current);
    cruise.current = null;
  };

  const setStopAt = useCallback((v) => {
    setStopAtState(v);
    try { localStorage.setItem(STOP_KEY, v ? "1" : "0"); } catch { /* private mode */ }
    if (!v) { target.current = null; resumeSpeed(); setStatus(null); }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // "Replay whole flight": from the start, at the speed menu's speed (4x if it's on 1x or slower)
  const start = useCallback(() => {
    target.current = null;
    cruise.current = null;
    floor.current = -Infinity;
    seekTo(0);
    if (t.current.speed <= 1) t.current.setSpeed(DEFAULT_REPLAY_SPEED);
    setStatus(null);
    play();
  }, [seekTo]); // eslint-disable-line react-hooks/exhaustive-deps

  // the checklist picked an item: play just that one (see above)
  const playItem = useCallback((it, before) => {
    if (it.t == null) return;
    const rel = toT(it.t);
    cruise.current = null;
    if (t.current.speed <= 1) t.current.setSpeed(DEFAULT_REPLAY_SPEED);
    target.current = { id: it.id, rel, end: rel + momentAfter(it), item: it, slowAt: rel, picked: true };
    floor.current = rel;
    setStatus({ kind: "cruise" });
    t.current.playFrom(Math.max(0, rel - before));
  }, [toT]);

  // what to do at this point of the flight
  useEffect(() => {
    if (!active || !playing) return;
    if (curT >= totalT - END_MARGIN_S) {          // the end: stop (Review's own playback would loop)
      pause();
      target.current = null;
      resumeSpeed();
      setStatus({ kind: "done" });
      return;
    }
    if (curT < floor.current - SLOW_BEFORE_S - 1) floor.current = -Infinity;      // went back before it
    // answered while slowed down for it (rated by key or click, see answered()): carry on at speed.
    // (An already answered item picked in the checklist to look at again plays through its moment.)
    if (target.current && !target.current.picked && !pending.some((p) => p.it.id === target.current.id)) {
      target.current = null;
      resumeSpeed();
    }
    // moved away from it by hand (±10 s, a click on the strip or timeline): forget it
    if (target.current && (curT < Math.min(target.current.slowAt, target.current.rel - SLOW_BEFORE_S) - 1
        || curT > target.current.end + 1.5)) {
      target.current = null;
      resumeSpeed();
    }
    const tg = target.current;
    // a picked item: at speed up to it, normal speed from it
    if (tg && tg.picked && curT < tg.slowAt) return;
    if (tg && tg.picked && !tg.slowed) {
      tg.slowed = true;
      if (cruise.current == null) cruise.current = t.current.speed;
      if (t.current.speed !== 1) t.current.setSpeed(1);
      setStatus({ kind: "slow", item: tg.item });
      return;
    }
    // a speed picked in the menu while slowed down for an item: the one to go back to after it
    if (tg && t.current.speed !== 1) cruise.current = t.current.speed;
    // the moment slowed down for is over: pause for the answer (a picked item already answered:
    // just pause there, it was only being looked at again)
    if (tg && curT >= tg.end) {
      target.current = null;
      pause();
      setStatus({ kind: pending.some((p) => p.it.id === tg.id) ? "waiting" : "viewed", item: tg.item });
      return;
    }
    if (tg) return;
    const next = pending.find((p) => p.end > curT && p.rel >= floor.current);
    if (next && curT >= next.rel - SLOW_BEFORE_S) {
      if (cruise.current == null) cruise.current = t.current.speed;
      if (t.current.speed !== 1) t.current.setSpeed(1);
      target.current = { id: next.it.id, rel: next.rel, end: next.end, item: next.it, slowAt: next.rel - SLOW_BEFORE_S };
      onFocus?.(next.it.id);
      setStatus({ kind: "slow", item: next.it });
    } else {
      resumeSpeed();
      setStatus((s) => (s?.kind === "cruise" ? s : { kind: "cruise" }));
    }
  }, [curT, active, playing, totalT, pending, onFocus]); // eslint-disable-line react-hooks/exhaustive-deps

  // An item was rated in the checklist (key or click). If it's the one the video is on -- slowed
  // down for it, playing its moment, or paused waiting for (or after) it -- that item's done: on to
  // the next one at the speed it was going before, as the checklist has moved on too. (Rating it
  // during its moment used to leave the video playing it to the end and pausing on it.)
  const answered = useCallback((it) => {
    if (!active) return;
    const st = statusRef.current;
    const onIt = target.current?.id === it.id
      || ((st?.kind === "waiting" || st?.kind === "viewed") && st.item?.id === it.id);
    if (!onIt) return;
    if (it.t != null) floor.current = Math.max(floor.current, toT(it.t) + 0.01);
    target.current = null;
    resumeSpeed();
    setStatus({ kind: "cruise" });
    play();
  }, [active, toT]); // eslint-disable-line react-hooks/exhaustive-deps
  // played on without answering: carry on, the item stays to answer
  useEffect(() => {
    if (active && playing && ["waiting", "viewed", "done"].includes(status?.kind)) setStatus({ kind: "cruise" });
  }, [active, playing]); // eslint-disable-line react-hooks/exhaustive-deps

  return { stopAt, setStopAt, start, playItem: active ? playItem : null, answered, status: active ? status : null, speed, playing };
}
