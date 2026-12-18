// Which parts of the flight the instructor has been shown while reviewing it from the
// Sign-off queue (docs/SIGNOFF_QUEUE.md §5.1): every stretch the playhead runs through
// while playing, at any speed. Merged here for the replay strip's shading and the
// "Seen 63 %" figure, and sent to the backend in batches (review_views), where the share
// seen is saved with the sign-off. Earlier visits to the same flight count too.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client.js";

const FLUSH_MS = 5000;          // send what's been shown this often (and when leaving)
// A step of the playhead is watching if it's about as far as the time that passed x the speed;
// a seek (a click on the strip / timeline, ±10 s) moves it much further than that. (Going by the
// step's size alone, a stutter at 8x looked like a seek.)
const STEP_SLACK = 1.25;        // x the expected distance
const STEP_EXTRA_S = 0.3;       // + this much

export function mergeIntervals(list) {
  const out = [];
  for (const [a, b] of [...list].filter(([x, y]) => y > x).sort((p, q) => p[0] - q[0])) {
    if (out.length && a <= out[out.length - 1][1] + 0.05) out[out.length - 1][1] = Math.max(out[out.length - 1][1], b);
    else out.push([a, b]);
  }
  return out;
}

export function useSeenTracker({ id, enabled, curT, playing, speed, flightStartMs, totalT }) {
  const [seen, setSeen] = useState([]);          // flight-relative [t0, t1], merged
  const pending = useRef([]);                     // [t0, t1, speed] not sent yet (relative)
  const seg = useRef(null);                       // the stretch being watched now: [t0, t1, speed]
  const last = useRef(null);
  const lastSpeed = useRef(1);                    // the speed the previous frame played at
  const lastAt = useRef(0);                       // when the previous frame was (performance.now)
  const t0s = flightStartMs ? flightStartMs / 1000 : null;

  // earlier visits
  useEffect(() => {
    if (!enabled || !t0s) return undefined;
    let alive = true;
    api.signoffViews(id).then((d) => {
      if (alive) setSeen((s) => mergeIntervals([...s, ...(d.intervals || []).map(([a, b]) => [a - t0s, b - t0s])]));
    }).catch(() => {});
    return () => { alive = false; };
  }, [id, enabled, t0s]);

  const close = useCallback(() => {
    if (seg.current && seg.current[1] > seg.current[0]) pending.current.push(seg.current);
    seg.current = null;
  }, []);

  // follow the playhead
  useEffect(() => {
    if (!enabled) return;
    const prev = last.current;
    const prevSpeed = lastSpeed.current;
    const now = performance.now();
    const elapsed = (now - lastAt.current) / 1000;
    last.current = curT;
    lastSpeed.current = speed;
    lastAt.current = now;
    if (!playing || prev == null) { close(); return; }
    // at the faster of the two speeds: a frame right before the replay dropped from 8x to 1x ran at 8x
    const step = curT - prev;
    if (step <= 0 || step > elapsed * Math.max(speed, prevSpeed) * STEP_SLACK + STEP_EXTRA_S) { close(); return; }
    if (seg.current && seg.current[2] === speed && Math.abs(seg.current[1] - prev) < 0.01) seg.current[1] = curT;
    else { close(); seg.current = [prev, curT, speed]; }
  }, [curT, playing, speed, enabled, close]);

  // send in batches; the shading updates as they go
  const flush = useCallback(() => {
    close();
    const batch = pending.current;
    pending.current = [];
    if (!batch.length || !t0s) return Promise.resolve();
    setSeen((s) => mergeIntervals([...s, ...batch.map(([a, b]) => [a, b])]));
    return api.addSignoffViews(id, { views: batch.map(([a, b, sp]) => ({ t0: a + t0s, t1: b + t0s, speed: sp })) })
      .catch(() => { pending.current.push(...batch); });
  }, [id, t0s, close]);
  useEffect(() => {
    if (!enabled) return undefined;
    const t = setInterval(flush, FLUSH_MS);
    return () => { clearInterval(t); flush(); };
  }, [enabled, flush]);
  // stopped (paused, waiting for an answer, the end): send it now, so the figure is up to date
  useEffect(() => { if (enabled && !playing) flush(); }, [enabled, playing, flush]);

  const share = useMemo(() => {
    if (!totalT) return null;
    const all = mergeIntervals([...seen, ...(seg.current ? [[seg.current[0], seg.current[1]]] : [])]);
    return Math.min(1, all.reduce((n, [a, b]) => n + Math.max(0, Math.min(b, totalT) - Math.max(a, 0)), 0) / totalT);
  }, [seen, totalT, Math.floor(curT)]); // eslint-disable-line react-hooks/exhaustive-deps

  return { seen, share, flush };
}
