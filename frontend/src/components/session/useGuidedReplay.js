// The guided replay (docs/SIGNOFF_QUEUE.md §5.1): the whole flight at 2×, 4× or 8×, back
// to normal speed SLOW_BEFORE_S before each checklist item still to answer, through the
// moment itself, then a pause for the answer -- and on again once it's answered. Answered
// items and stretches with nothing to look at go by at the chosen speed.
//
// It only drives Review's own playback (timeline: playing, onTogglePlay, speed, setSpeed,
// seekTo); pausing, seeking or changing items by hand all still work in the middle of it.
import { useCallback, useEffect, useRef, useState } from "react";

export const REPLAY_SPEEDS = [2, 4, 8];
export const DEFAULT_REPLAY_SPEED = 4;
const SLOW_BEFORE_S = 10;      // normal speed from this long before an item
const END_MARGIN_S = 0.5;      // stop here rather than loop back to the start

// how long "the moment" runs after the item's time, before the pause for the answer
export function momentAfter(it) {
  const c = it.context || {};
  if (it.kind === "breach") return Math.min(20, Math.max(3, c.dur_s || 0));
  if (it.kind === "callout") return Math.min(15, (c.voice?.played_s || 2) + 3);
  return 3;
}

export function useGuidedReplay({ items, timeline, toT, onFocus }) {
  const { playing, onTogglePlay, speed, setSpeed, seekTo, curT, totalT } = timeline;
  const [on, setOn] = useState(false);
  const [choice, setChoice] = useState(DEFAULT_REPLAY_SPEED);
  const [status, setStatus] = useState(null);     // {kind: "fast"|"slow"|"waiting"|"done", item?}
  const target = useRef(null);                     // the item slowed down for: {id, end}
  const t = useRef({});
  t.current = { playing, onTogglePlay, speed, setSpeed };

  const pending = (items || [])
    .filter((it) => it.t != null && it.answer == null)
    .map((it) => ({ it, rel: toT(it.t), end: toT(it.t) + momentAfter(it) }))
    .sort((a, b) => a.rel - b.rel);

  const start = useCallback(() => {
    if (curT >= totalT - END_MARGIN_S - 0.1) seekTo(0);
    target.current = null;
    setOn(true);
    setStatus({ kind: "fast" });
    t.current.setSpeed(choice);
    if (!t.current.playing) t.current.onTogglePlay();
  }, [curT, totalT, seekTo, choice]);

  const stop = useCallback(() => {
    setOn(false);
    setStatus(null);
    target.current = null;
    if (t.current.playing) t.current.onTogglePlay();
    t.current.setSpeed(1);
  }, []);

  // the replay's own clock: what to do at this point of the flight
  useEffect(() => {
    if (!on || !playing) return;
    const { setSpeed: set, speed: sp, onTogglePlay: toggle } = t.current;
    if (curT >= totalT - END_MARGIN_S) {          // the end: stop (Review's own playback would loop)
      toggle();
      set(1);
      setOn(false);
      setStatus({ kind: "done" });
      return;
    }
    // answered while slowed down for it: no need to stay slow or to stop
    if (target.current && !pending.some((p) => p.it.id === target.current.id)) target.current = null;
    // the moment we slowed down for is over: pause for the answer (if it still needs one)
    const tg = target.current;
    if (tg && curT >= tg.end) {
      target.current = null;
      if (pending.some((p) => p.it.id === tg.id)) {
        toggle();
        setStatus({ kind: "waiting", item: tg.item });
        return;
      }
    }
    const next = pending.find((p) => p.end > curT);
    if (next && curT >= next.rel - SLOW_BEFORE_S) {
      if (sp !== 1) set(1);
      if (!target.current || target.current.id !== next.it.id) {
        target.current = { id: next.it.id, end: next.end, item: next.it };
        onFocus?.(next.it.id);
        setStatus({ kind: "slow", item: next.it });
      }
    } else if (!target.current) {
      if (sp !== choice) set(choice);
      setStatus((s) => (s?.kind === "fast" ? s : { kind: "fast" }));
    }
  }, [curT, on, playing, totalT, choice, pending, onFocus]);

  // waiting for an answer: once it's given (or the item's otherwise gone), carry on
  const waitingId = status?.kind === "waiting" ? status.item.id : null;
  useEffect(() => {
    if (!on || waitingId == null) return;
    if (!pending.some((p) => p.it.id === waitingId)) {
      setStatus({ kind: "fast" });
      if (!t.current.playing) t.current.onTogglePlay();
    }
  }, [on, waitingId, pending]);
  // pressed play without answering: carry on, the item stays to answer
  useEffect(() => {
    if (on && playing && status?.kind === "waiting") setStatus({ kind: "fast" });
  }, [on, playing]); // eslint-disable-line react-hooks/exhaustive-deps

  const pick = useCallback((s) => {
    setChoice(s);
    if (on && !target.current) t.current.setSpeed(s);
  }, [on]);

  return { on, start, stop, choice, setChoice: pick, status, speed };
}
