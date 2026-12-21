import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client.js";
import { aoiColor, eventColor, MIN_AOI_DWELL_SEC_DEFAULT, CHART_MAX_POINTS, WL_MIN, WL_MAX } from "./constants.js";
import { bounds, norm, nearestIndexForTime, interpolatedGaze, gazeStretchAt, effectiveAoi, buildScanRuns } from "./utils.js";
import { useSyncedVideo } from "./hooks.js";
import { C } from "../../palette.js";

const SCAN_TRAIL_LEN = 5; // glances shown in the gaze trail (Instruments + OTW screens)
// While playing, the gaze dot, clock and videos follow the playhead every
// frame; the heavier panels (scan log, region pie, gaze trail, ground track)
// follow a copy of it refreshed this often, so they don't re-render 60x/s.
const SLOW_VIEW_MS = 125;
// after a flight, how long Review waits for a recording that hasn't been reported yet
const RECORDING_WAIT_MS = 120000;
// longest the playback clock waits for a buffering video before carrying on without it
const BUFFER_WAIT_MS = 3000;
const HOLD_FOR_VIDEO_MAX_SPEED = 2;   // the clock waits for a buffering video only up to this speed
const VIDEO_BEHIND_HOLD_S = 1;        // faster: it waits while a video's picture is more than this far behind

// Mean gaze point (1920x1080 space of that screen) over one glance, using
// samples whose raw area is `rawAoi` ("OTW" or "Instruments"), or null.
function meanGaze(eye, eyeTimeline, rawAoi, start, end) {
  let sx = 0, sy = 0, n = 0;
  for (let i = nearestIndexForTime(eyeTimeline, start); i < eye.length && eyeTimeline[i].t <= end; i++) {
    const e = eye[i];
    if (!e.blink && e.aoi === rawAoi && e.gaze_point_x != null && e.gaze_point_y != null) {
      sx += e.gaze_point_x; sy += e.gaze_point_y; n++;
    }
  }
  return n ? { x: sx / n, y: sy / n } : null;
}

// Ground track drawing only: each point becomes the average of its neighbours
// (SMOOTH_HALF either side, ~1 s each way at 5 Hz), which takes the jitter out
// of the line. The first and last points stay exact, and it never averages
// across a reposition (a jump of more than ~200 m between samples).
const SMOOTH_HALF = 5;
function smoothTrack(pts) {
  const jump = (i) => Math.abs(pts[i].lat - pts[i - 1].lat) + Math.abs(pts[i].lon - pts[i - 1].lon) > 0.002;
  return pts.map((p, i) => {
    let n = 0;
    while (n < SMOOTH_HALF && i - n > 0 && i + n < pts.length - 1 && !jump(i - n) && !jump(i + n + 1)) n++;
    let lat = 0, lon = 0;
    for (let k = i - n; k <= i + n; k++) { lat += pts[k].lat; lon += pts[k].lon; }
    return { ...p, lat: lat / (2 * n + 1), lon: lon / (2 * n + 1) };
  });
}

// All state, data-fetching and derived computations behind a session
// viewer (Review and Live pages both use this). `id` may be null/undefined
// -- fetching just no-ops until a real session id is supplied, which is how
// the Live page defers loading until a running MAVIS session is picked.
//
// `live` swaps the flight data source: Review does a one-shot REST fetch;
// Live opens a WebSocket to stream.py's in-memory buffer instead (no DB
// round trip while the flight is in progress -- see stream.py) and also
// turns on auto-follow-newest-sample.
//
// Returns prop groups meant to be spread straight onto the presentational
// components in components/session/, plus the guard fields (`err`,
// `summary`, `flight`) each page checks before rendering the full layout.
export function useSessionData({ id, live }) {
  const [summary, setSummary] = useState(null);
  const [flightAll, setFlight] = useState([]);   // as stored (see `flight` below)
  const [eyeAll, setEye] = useState([]);
  const [flightLoaded, setFlightLoaded] = useState(false); // distinguishes "still fetching" from "fetched, genuinely empty"
  const [loadProgress, setLoadProgress] = useState(null); // 0..1 while fetching (Review only); null = unknown/indeterminate
  const [aoiZones, setAoiZones] = useState([]);
  // MAVIS planned circuits (GET /routes); the one this session flew is drawn under its track.
  const [routes, setRoutes] = useState([]);
  const [err, setErr] = useState(null);
  // Playhead: seconds since the first flight sample. Continuous -- not
  // snapped to flight samples -- so the gaze dot and clock move smoothly
  // between samples (the flight readouts use the nearest sample, `cursor`).
  const [playhead, setPlayhead] = useState(0);
  // the playhead as the heavier panels see it while playing (see SLOW_VIEW_MS); null when not playing
  const [slowPlayhead, setSlowPlayhead] = useState(null);
  const [playing, setPlaying] = useState(false);
  const [scrubbing, setScrubbing] = useState(false);
  const [speed, setSpeed] = useState(1);
  const videoOffsets = useRef([0, 0]);
  const [filters, setFilters] = useState({ altitude: true, airspeed: true, vspeed: false, workload: true,
    events: true });   // events: the shaded event boxes on the chart
  // eye-based workload index (Review only)
  const [workloadIndex, setWorkloadIndex] = useState(null);
  const [minAoiDwellInput, setMinAoiDwellInput] = useState(MIN_AOI_DWELL_SEC_DEFAULT.toFixed(1));
  const [openPhases, setOpenPhases] = useState([]);
  const [flightEvents, setFlightEvents] = useState([]); // MAVIS-logged events (to-do steps / phases)
  const [sessionFlights, setSessionFlights] = useState([]); // which curriculum each flight came from

  // Review leaves out MAVIS's own demonstration flying (the airborne lessons'
  // "MAVIS demonstration" event, kind "demo"): it isn't the trainee's flight,
  // so its samples, gaze and timeline event are all hidden. The live view
  // shows everything as it happens, except the ground track: that only
  // starts once the demo is over, in both views.
  const allDemoSpans = useMemo(() => flightEvents
    .filter((e) => e.kind === "demo")
    .map((e) => [Date.parse(e.start_ts), e.end_ts ? Date.parse(e.end_ts) : Infinity]), [flightEvents]);
  const demoSpans = live ? [] : allDemoSpans;
  const notDemo = (rows, spans) => (spans.length
    ? rows.filter((r) => { const t = Date.parse(r.ts); return !spans.some(([a, b]) => t >= a && t < b); })
    : rows);
  const flight = useMemo(() => notDemo(flightAll, demoSpans), [flightAll, demoSpans]);
  // Live: the ground track shows only the current attempt, not what was flown
  // before it. The attempt starts at the latest flight's start or its last
  // Restart, but its track only from the first MAVIS event after that (the
  // lesson actually under way): the aircraft being put back at the start in
  // between is never drawn. Sessions without MAVIS flights show everything.
  const trackStart = useMemo(() => {
    if (!live || !sessionFlights.length) return -Infinity;
    const attempt = Math.max(...sessionFlights
      .flatMap((f) => [f.start_ts, f.restart_ts]).filter(Boolean).map(Date.parse));
    const starts = flightEvents.map((e) => Date.parse(e.start_ts)).filter((t) => t >= attempt);
    return starts.length ? Math.min(...starts) : Infinity;
  }, [live, sessionFlights, flightEvents]);
  // Live: the demo is drawn while it flies, and wiped once it has ended
  // (flown or skipped) -- only finished demos are cut out
  const doneDemoSpans = useMemo(() => allDemoSpans.filter(([, b]) => b !== Infinity), [allDemoSpans]);
  const trackFlight = useMemo(() => {
    if (!live) return flight;
    return notDemo(flightAll, doneDemoSpans).filter((r) => Date.parse(r.ts) >= trackStart);
  }, [live, flightAll, doneDemoSpans, flight, trackStart]);
  const eye = useMemo(() => {
    if (!demoSpans.length) return eyeAll;
    return eyeAll.filter((r) => { const t = Date.parse(r.ts); return !demoSpans.some(([a, b]) => t >= a && t < b); });
  }, [eyeAll, demoSpans]);
  const shownEvents = useMemo(() => (live ? flightEvents : flightEvents.filter((e) => e.kind !== "demo")),
    [flightEvents, live]);
  const [flightsLoaded, setFlightsLoaded] = useState(false);
  const zCounter = useRef(10);
  const [hiddenAois, setHiddenAois] = useState(new Set());
  const [aoiFilterOpen, setAoiFilterOpen] = useState(false);
  const aoiFilterRef = useRef(null);
  const minAoiDwellSec = Math.max(0, parseFloat(minAoiDwellInput) || 0);
  const virtualT = useRef(0);
  const instrumentVideoRef = useRef(null);
  const otwVideoRef = useRef(null);
  const [groundScrubbing, setGroundScrubbing] = useState(false);
  const groundTrackRef = useRef(null);
  const [followingLive, setFollowingLive] = useState(true); // live mode only: auto-track the newest sample until the user scrubs away

  useEffect(() => {
    if (!groundScrubbing) return;
    const stop = () => setGroundScrubbing(false);
    window.addEventListener("mouseup", stop);
    return () => window.removeEventListener("mouseup", stop);
  }, [groundScrubbing]);

  // session metadata + AOI zones: always a one-shot REST fetch either way
  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    api.summary(id).then((sm) => { if (!cancelled) setSummary(sm); })
      .catch((e) => { if (!cancelled) setErr(e.status === 403 ? e.detail : e.message); });
    api.listAoiZones(id).then(setAoiZones).catch(() => {});   // the AOI layout of the plane flown
    api.listRoutes().then(setRoutes).catch(() => setRoutes([]));
    return () => { cancelled = true; };
  }, [id]);

  // Review opened straight after the flight: its recordings may still be on
  // their way in (OBS finishing the files) -- show each one as it arrives
  const videoUrls = summary && [summary.session.instrument_video_url, summary.session.otw_video_url];
  const noVideoYet = !live && !!videoUrls && videoUrls.some((u) => !u);
  const endedMs = Date.parse(summary?.session?.ended_at);
  useEffect(() => {
    if (!id || !noVideoYet) return;
    let cancelled = false, timer;
    const opened = Date.now();
    const have = videoUrls.filter(Boolean).length;
    const poll = async () => {
      try {
        const screens = Object.values(await api.recordings(id));
        if (cancelled) return;
        if (screens.filter((s) => s.state === "linked").length > have) {
          const sm = await api.summary(id);
          if (!cancelled) setSummary(sm);
          return;                     // this effect runs again if a screen is still missing
        }
        const justEnded = Math.abs(opened - endedMs) < RECORDING_WAIT_MS && Date.now() - opened < RECORDING_WAIT_MS;
        if (!screens.some((s) => s.state === "processing" || (s.state === "waiting" && justEnded))) return;
      } catch {
        return;                       // older backend, or the session is gone
      }
      if (!cancelled) timer = setTimeout(poll, 3000);
    };
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, noVideoYet, videoUrls?.[0], videoUrls?.[1]]);

  // workload index: worked out (and cached) by the backend over the finished flight
  useEffect(() => {
    setWorkloadIndex(null);
    if (!id || live) return;
    let cancelled = false;
    api.workload(id).then((w) => { if (!cancelled) setWorkloadIndex(w); })
      .catch((e) => console.warn("workload index unavailable:", e?.message || e));
    return () => { cancelled = true; };
  }, [id, live]);

  // MAVIS event log: one fetch for a finished session; a live one is polled
  // since the newest event is still open and its end arrives when the next starts
  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    const load = () => {
      api.events(id).then((ev) => { if (!cancelled) setFlightEvents(ev); })
        .catch((e) => console.warn("flight events unavailable:", e?.message || e));
      api.flights(id).then((fl) => { if (!cancelled) setSessionFlights(fl); })
        .catch(() => {})
        .finally(() => { if (!cancelled) setFlightsLoaded(true); });
    };
    load();
    const timer = live ? setInterval(load, 3000) : null;
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, [id, live]);

  // flight (+ eye) data: Review fetches once over REST; Live streams both
  // over a WebSocket instead, since per-sample REST/DB round trips can't
  // keep up with a real flight (see stream.py) -- eye samples arrive here
  // the same way flight samples do (msg.type "eye_sample"/backlog's
  // eye_samples), which is what drives ScreensPanel's live gaze halo.
  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    setFlightLoaded(false); // reset on every id/live change so a fresh fetch shows "loading", not "empty"
    setLoadProgress(null);

    if (!live) {
      // The real bottleneck is usually the backend's own query+serialize
      // time against a remote DB, which happens before any bytes reach the
      // browser at all -- byte-download progress has nothing to show during
      // that wait and just jumps at the end. So progress here is the max of
      // that (genuinely useful if the payload itself is huge/slow to
      // transfer) and a smooth time-based estimate that fills in the rest,
      // so the bar keeps moving during the opaque server-side wait too.
      const startedAt = performance.now();
      const SIMULATED_CAP = 0.92; // never claims done on its own -- only real completion sets 100%
      const SIMULATED_TAU_SEC = 3;
      const tick = () => {
        if (cancelled) return;
        const elapsedSec = (performance.now() - startedAt) / 1000;
        const simulated = SIMULATED_CAP * (1 - Math.exp(-elapsedSec / SIMULATED_TAU_SEC));
        setLoadProgress((prev) => Math.max(prev ?? 0, simulated));
      };
      const simTimer = setInterval(tick, 150);
      tick();

      const loaded = { flight: 0, eye: 0 };
      const totals = { flight: 0, eye: 0 };
      const reportProgress = () => {
        const total = totals.flight + totals.eye;
        if (!cancelled && total > 0) {
          const real = (loaded.flight + loaded.eye) / total;
          setLoadProgress((prev) => Math.max(prev ?? 0, real));
        }
      };
      Promise.all([
        api.flight(id, undefined, (l, t) => { loaded.flight = l; totals.flight = t; reportProgress(); }),
        api.eye(id, undefined, (l, t) => { loaded.eye = l; totals.eye = t; reportProgress(); }),
      ])
        .then(([fl, ey]) => { if (!cancelled) { setFlight(fl); setEye(ey); } })
        .catch((e) => { if (!cancelled) setErr(e.status === 403 ? e.detail : e.message); })
        .finally(() => {
          clearInterval(simTimer);
          if (!cancelled) { setFlightLoaded(true); setLoadProgress(1); }
        });
      return () => { cancelled = true; clearInterval(simTimer); };
    }

    // Samples can arrive as fast as the sim polls (up to 60Hz) -- pushing
    // every single one straight into React state would re-render, and
    // recompute every heavy useMemo below over the whole (ever-growing)
    // flight array, up to 60 times a second. Batch them into a buffer and
    // flush into state on a timer instead, so the render rate is bounded
    // no matter how fast data comes in.
    let ws = null;
    let reconnectTimer = null;
    let pendingFlight = [];
    let pendingEye = [];
    const flush = () => {
      if (pendingFlight.length) {
        const batch = pendingFlight;
        pendingFlight = [];
        setFlight((prev) => prev.concat(batch));
      }
      if (pendingEye.length) {
        const batch = pendingEye;
        pendingEye = [];
        setEye((prev) => prev.concat(batch));
      }
    };
    const flushTimer = setInterval(flush, 250);

    const connect = () => {
      ws = new WebSocket(api.liveSocketUrl(id));
      ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "backlog") {
          // backlog supersedes anything still buffered from before reconnect
          pendingFlight = [];
          pendingEye = [];
          setFlight(msg.samples);
          setEye(msg.eye_samples || []);
          setFlightLoaded(true);
        } else if (msg.type === "sample") {
          pendingFlight.push(msg.sample);
        } else if (msg.type === "eye_sample") {
          pendingEye.push(msg.sample);
        }
      };
      ws.onclose = () => {
        if (!cancelled) reconnectTimer = setTimeout(connect, 2000);
      };
    };
    connect();

    return () => {
      cancelled = true;
      clearTimeout(reconnectTimer);
      clearInterval(flushTimer);
      ws.onclose = null; // don't reconnect on our own cleanup close
      ws.close();
    };
  }, [id, live]);

  const t0 = flight.length ? new Date(flight[0].ts).getTime() : 0;
  const elapsed = (ts) => (new Date(ts).getTime() - t0) / 1000;
  const totalT = flight.length ? elapsed(flight[flight.length - 1].ts) : 0;
  // live mode follows the newest sample unless the user has scrubbed into history
  const curT = live && followingLive ? totalT : Math.min(playhead, totalT);
  const viewT = slowPlayhead == null ? curT : Math.min(slowPlayhead, totalT);

  const eyeTimeline = useMemo(() => eye.map((e) => ({ t: elapsed(e.ts) })), [eye]);
  const flightTimeline = useMemo(() => flight.map((r) => ({ t: elapsed(r.ts) })), [flight]);
  const cursor = nearestIndexForTime(flightTimeline, curT);
  const gaze = eyeTimeline.length ? interpolatedGaze(eye, eyeTimeline, curT) : null;
  const gazeStretch = eyeTimeline.length ? gazeStretchAt(eye, eyeTimeline, curT) : null;
  const altMax = useMemo(() => flight.reduce((m, r) => (r.altitude_ft > m ? r.altitude_ft : m), 0), [flight]);


  // the index's point (one per second) nearest each flight sample, or null
  const indexForFlight = useMemo(() => {
    const pts = workloadIndex?.points;
    if (!pts?.length) return null;
    const first = pts[0].t, step = workloadIndex.step_s || 1;
    return flight.map((r) => {
      const k = Math.round((Date.parse(r.ts) / 1000 - first) / step);
      return k >= 0 && k < pts.length ? pts[k] : null;
    });
  }, [flight, workloadIndex]);
  const hasIndex = indexForFlight != null;

  const instrumentVideoSrc = summary?.session?.instrument_video_url || null;
  // a flight's own recording knows when it started, which lines it up exactly;
  // one linked by hand has the sync offset typed in on the Upload page
  const videoOffset = (startedAt, offsetSec) =>
    (startedAt && t0 ? (t0 - Date.parse(startedAt)) / 1000 : offsetSec ?? 0);
  const instrumentOffsetSec = videoOffset(summary?.session?.instrument_video_started_at,
    summary?.session?.instrument_video_offset_sec);
  const otwVideoSrc = summary?.session?.otw_video_url || null;
  const otwOffsetSec = videoOffset(summary?.session?.otw_video_started_at, summary?.session?.otw_video_offset_sec);

  const series = useMemo(() => {
    if (!flight.length) return [];
    const b = {
      altitude: bounds(flight, "altitude_ft"),
      airspeed: bounds(flight, "airspeed_kt"),
      vspeed: bounds(flight, "vertical_speed_fpm"),
    };
    return flight.map((r, i) => {
      const p = indexForFlight?.[i];
      const row = {
        t: +elapsed(r.ts).toFixed(1),
        altitude: norm(r.altitude_ft, b.altitude), altitudeR: r.altitude_ft,
        airspeed: norm(r.airspeed_kt, b.airspeed), airspeedR: r.airspeed_kt,
        vspeed: norm(r.vertical_speed_fpm, b.vspeed), vspeedR: r.vertical_speed_fpm,
      };
      if (!indexForFlight) return row;
      const wl = p?.wl ?? null;
      row.workload = wl == null ? null : Math.max(0, Math.min(1, norm(wl, [WL_MIN, WL_MAX])));
      row.workloadR = wl;
      row.workloadBand = p?.band ?? null;
      row.workloadIndex = true;
      row.lhipaR = p?.lhipa ?? null;     // pupil activity, shown in the tooltip only
      return row;
    });
  }, [flight, indexForFlight]);

  const chartSeries = useMemo(() => {
    if (series.length <= CHART_MAX_POINTS) return series;
    const stride = Math.ceil(series.length / CHART_MAX_POINTS);
    const out = [];
    for (let i = 0; i < series.length; i += stride) out.push(series[i]);
    const last = series[series.length - 1];
    if (out[out.length - 1] !== last) out.push(last);
    return out;
  }, [series]);

  const chartMinT = series.length ? series[0].t : 0;
  const chartMaxT = series.length ? series[series.length - 1].t : totalT;

  // "Nice" round step sizes (seconds) to pick from, smallest first -- a
  // fixed 10s step used to mean a long flight's x-axis got cluttered with
  // hundreds of ticks. Instead, pick the smallest of these that keeps the
  // total tick count within MAX_TIMELINE_TICKS, so the interval naturally
  // grows coarser (10s -> 1min -> 5min -> ...) as the flight gets longer.
  const NICE_TIMELINE_STEPS_SEC = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
  const MAX_TIMELINE_TICKS = 25;

  const timelineTicks = useMemo(() => {
    if (!series.length) return [];
    const maxT = series[series.length - 1].t;
    if (maxT <= 0) return [0];
    const step = NICE_TIMELINE_STEPS_SEC.find((s) => Math.floor(maxT / s) + 1 <= MAX_TIMELINE_TICKS)
      ?? Math.ceil(maxT / (MAX_TIMELINE_TICKS - 1) / 3600) * 3600; // longer than a full day -- fall back to a round number of hours
    const ticks = [];
    for (let t = 0; t <= maxT; t += step) ticks.push(t);
    return ticks;
  }, [series]);

  const lastEyeT = eye.length ? elapsed(eye[eye.length - 1].ts) : 0;

  // [{aoi, t}] -- see buildScanRuns() in utils.js (shared with Analytics).
  const runs = useMemo(
    () => buildScanRuns(eye, aoiZones, elapsed, minAoiDwellSec, lastEyeT),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [eye, aoiZones, minAoiDwellSec, lastEyeT, t0],
  );

  const regions = useMemo(() => {
    const durations = {};
    for (let i = 0; i < runs.length && runs[i].t <= viewT; i++) {
      const end = i + 1 < runs.length ? Math.min(runs[i + 1].t, viewT) : viewT;
      durations[runs[i].aoi] = (durations[runs[i].aoi] || 0) + Math.max(0, end - runs[i].t);
    }
    const total = Object.values(durations).reduce((a, b) => a + b, 0) || 1;
    return Object.entries(durations)
      .sort((a, b) => b[1] - a[1])
      .map(([name, d], i) => ({ name, value: d, pct: (d / total) * 100, color: aoiColor(name, i) }));
  }, [runs, viewT]);

  // The reference route is not a choice: it's the circuit this exact session
  // flew, or nothing. The session's lessons come from its flights (MAVIS logs
  // one per Start / Fly again); Free Flight flights don't count -- MAVIS only
  // has some lesson loaded underneath. A session flown before flights were
  // logged falls back to its own lesson_id. Of that lesson's circuit, the
  // runway end nearest where the flight starts (both ends are listed: MAVIS
  // flips the lesson to whichever end you take off from) -- within 3 km, so a
  // flight somewhere else entirely gets no route. Exercises (straight & level,
  // steep turns...) and Take-off / Landing have no circuit, so no route.
  const sessionLessons = useMemo(() => {
    if (!flightsLoaded) return null;
    const ids = new Set(sessionFlights.filter((f) => f.curriculum !== "free_flight")
      .map((f) => f.lesson_id).filter(Boolean));
    if (!sessionFlights.length && summary?.session?.lesson_id) ids.add(summary.session.lesson_id);
    return ids;
  }, [sessionFlights, flightsLoaded, summary]);

  const route = useMemo(() => {
    if (!sessionLessons?.size || !routes.length) return null;
    const mine = routes.filter((r) => (r.lesson_ids || [r.lesson_id]).some((id) => sessionLessons.has(id)));
    const start = flight.find((r) => r.latitude != null && r.longitude != null);
    if (!mine.length || !start) return null;
    const km = (a) => Math.hypot((a[0] - start.latitude) * 111.32,
      (a[1] - start.longitude) * 111.32 * Math.cos((start.latitude * Math.PI) / 180));
    const best = mine.map((r) => ({ r, d: km(r.runway[0]) })).sort((a, b) => a.d - b.d)[0];
    return best.d <= 3 ? best.r : null;
    // only the first flight sample matters, not every new live one
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionLessons, routes, flight.length > 0 && flight[0]]);

  // Ground track in a 100x100 box. The view fits the flown path AND the
  // reference route (if one is shown), so both use the same projection.
  const groundGeo = useMemo(() => {
    const pts = smoothTrack(trackFlight
      .map((r) => ({ lat: r.latitude, lon: r.longitude, t: elapsed(r.ts) }))
      .filter((p) => p.lat != null && p.lon != null));
    if (pts.length < 2) return { track: [], project: null };

    const extra = route ? [...route.path, ...route.runway] : [];
    const lats = [...pts.map((p) => p.lat), ...extra.map((q) => q[0])];
    const lonScale = Math.cos(((Math.min(...lats) + Math.max(...lats)) / 2) * Math.PI / 180) || 1;
    const xsAll = [...pts.map((p) => p.lon * lonScale), ...extra.map((q) => q[1] * lonScale)];
    const xMin = Math.min(...xsAll), xMax = Math.max(...xsAll);
    const yMin = Math.min(...lats), yMax = Math.max(...lats);
    const range = Math.max(xMax - xMin, yMax - yMin) || 1;
    const xOffset = (range - (xMax - xMin)) / 2;
    const yOffset = (range - (yMax - yMin)) / 2;

    const SIZE = 100, PAD = 8, inner = SIZE - PAD * 2;
    const project = (lat, lon) => ({
      x: PAD + ((lon * lonScale - xMin + xOffset) / range) * inner,
      y: PAD + inner - ((lat - yMin + yOffset) / range) * inner,
    });
    return { track: pts.map((p) => ({ ...project(p.lat, p.lon), t: p.t })), project };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trackFlight, route]);
  const groundTrack = groundGeo.track;

  const toPoints = (arr) => arr.map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" ");
  const groundRoute = useMemo(() => {
    if (!route || !groundGeo.project) return null;
    const P = (q) => groundGeo.project(q[0], q[1]);
    const [a, b] = route.runway.map(P);
    return { path: toPoints(route.path.map(P)), runway: { x1: a.x, y1: a.y, x2: b.x, y2: b.y }, ident: route.runway_ident, label: `Planned circuit · RWY ${route.runway_ident}` };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route, groundGeo]);

  const groundFullPath = useMemo(
    () => groundTrack.map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" "),
    [groundTrack]
  );
  const groundFlownIdx = groundTrack.length ? nearestIndexForTime(groundTrack, viewT) : -1;
  const groundFlownPath = useMemo(() => {
    if (groundFlownIdx < 0) return "";
    return groundTrack.slice(0, groundFlownIdx + 1).map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" ");
  }, [groundTrack, groundFlownIdx]);
  const groundCurPoint = groundFlownIdx >= 0 ? groundTrack[groundFlownIdx] : null;

  const heuristicPhases = useMemo(() => {
    const alts = flight.map((r) => r.altitude_ft).filter((v) => v != null);
    if (alts.length < 2) return [];
    if (Math.max(...alts) - Math.min(...alts) < 200) return [];

    const phases = [];
    const MARGIN = 50;

    const startAlt = flight[0].altitude_ft;
    if (startAlt != null) {
      const threshold = startAlt + MARGIN;
      const climbIdx = flight.findIndex((r) => r.altitude_ft != null && r.altitude_ft > threshold);
      if (climbIdx > 0) {
        let rollStart = 0;
        for (let i = climbIdx; i >= 0; i--) {
          if (flight[i].airspeed_kt != null && flight[i].airspeed_kt < 20) { rollStart = i; break; }
        }
        const start = +elapsed(flight[rollStart].ts).toFixed(1);
        const end = +elapsed(flight[climbIdx].ts).toFixed(1);
        if (end > start) phases.push({ key: "takeoff", label: "Takeoff", start, end, color: C.amber });
      }
    }

    const lastIdx = flight.length - 1;
    const endAlt = flight[lastIdx].altitude_ft;
    const endSpeed = flight[lastIdx].airspeed_kt;
    if (endAlt != null && endSpeed != null && endSpeed < 40) {
      const threshold = endAlt + MARGIN;
      let descentIdx = -1;
      for (let i = lastIdx; i >= 0; i--) {
        if (flight[i].altitude_ft != null && flight[i].altitude_ft > threshold) { descentIdx = i; break; }
      }
      if (descentIdx >= 0 && descentIdx < lastIdx) {
        const start = +elapsed(flight[descentIdx].ts).toFixed(1);
        const end = +elapsed(flight[lastIdx].ts).toFixed(1);
        if (end > start) phases.push({ key: "landing", label: "Landing", start, end, color: C.cyan });
      }
    }

    return phases;
  }, [flight]);

  // Events logged by MAVIS replace the altitude-based takeoff/landing guess: their
  // boundaries come from the lesson's to-do list, so each ends exactly where the
  // next starts. An event still open runs to the newest sample.
  const flightPhases = useMemo(() => {
    if (!shownEvents.length || !flight.length) return heuristicPhases;
    const multi = new Set(shownEvents.map((e) => e.flight)).size > 1;   // several flights in this session
    return shownEvents.map((e, i) => {
      const start = +elapsed(e.start_ts).toFixed(1);
      const end = +(e.end_ts ? elapsed(e.end_ts) : totalT).toFixed(1);
      const name = e.attempt > 1 ? `${e.label} (try ${e.attempt})` : e.label;
      return {
        key: `ev${e.seq}`, event: true, kind: e.kind, flight: e.flight, curriculum: e.flight_title,
        label: multi ? `F${e.flight} · ${name}` : name,
        start, end, color: eventColor(e, i), eventId: e.event_id, outcome: e.outcome,
        score: e.score, grade: e.grade, detail: e.detail,
      };
    }).filter((p) => p.end > p.start);
  }, [shownEvents, heuristicPhases, flight, totalT]);

  const scanLog = useMemo(() => {
    const out = [];
    for (let i = 0; i < runs.length; i++) {
      const start = runs[i].t;
      const end = i + 1 < runs.length ? runs[i + 1].t : lastEyeT;
      out.push({ order: i + 1, aoi: runs[i].aoi, start, end, dur: Math.max(0, end - start) });
    }
    return out;
  }, [runs, lastEyeT]);

  const scanLogColor = useMemo(() => {
    const map = new Map();
    let i = 0;
    for (const r of scanLog) {
      if (!map.has(r.aoi)) map.set(r.aoi, aoiColor(r.aoi, i++));
    }
    return map;
  }, [scanLog]);

  const allAois = useMemo(() => [...scanLogColor.keys()], [scanLogColor]);

  // Gaze trail across the Instruments and OTW screens: the last few glances
  // up to now. Steps are the named AOI zones, OTW, and plain "Instruments"
  // (on the panel but outside every zone). Unlabelled samples are skipped:
  // not a step, and a return to the same area across one stays a single
  // glance. Zone glances sit at their zone's centre; OTW and plain
  // Instruments glances where the eyes were on that screen (mean gaze
  // point, else the screen centre). Coordinates are each screen's own
  // 1920x1080 space; `screen` says which.
  const scanTrail = useMemo(() => {
    const zoneByName = new Map(aoiZones.map((z) => [z.name, z]));
    const labelled = (aoi) => aoi === "OTW" || aoi === "Instruments" || zoneByName.has(aoi);
    // Walk back from now, merging consecutive same-area runs, until enough steps.
    const steps = [];
    let latest = null; // the run the gaze is in right now (labelled or not)
    for (let i = scanLog.length - 1; i >= 0; i--) {
      const r = scanLog[i];
      if (r.start > viewT) continue;
      if (!latest) latest = r;
      if (hiddenAois.has(r.aoi) || !labelled(r.aoi)) continue;
      const end = Math.min(r.end, viewT), dur = Math.max(0, end - r.start);
      const head = steps[0];
      if (head && head.aoi === r.aoi) {          // same area again -> one glance
        head.start = r.start; head.id = r.order; head.dur += dur; continue;
      }
      if (steps.length === SCAN_TRAIL_LEN) break;
      steps.unshift({ id: r.order, aoi: r.aoi, start: r.start, end, dur, isCurrent: r === latest && viewT < r.end });
    }
    return steps.map((st) => {
      const isOtw = st.aoi === "OTW";
      const z = zoneByName.get(st.aoi);
      return {
        id: st.id, // earliest run of the glance -- stable, so the trail animates instead of re-drawing
        aoi: st.aoi, color: scanLogColor.get(st.aoi), isOtw, isPanel: !isOtw && !z,
        screen: isOtw ? "otw" : "instrument",
        ...(z
          ? { x: (z.x1 + z.x2) / 2, y: (z.y1 + z.y2) / 2 }
          : (meanGaze(eye, eyeTimeline, st.aoi, st.start, st.end) || { x: 960, y: 540 })),
        dur: st.dur, isCurrent: st.isCurrent,
      };
    });
  }, [scanLog, viewT, hiddenAois, aoiZones, scanLogColor, eye, eyeTimeline]);

  const scanLogRows = useMemo(() => {
    const rows = [];
    for (let i = scanLog.length - 1; i >= 0; i--) {
      const r = scanLog[i];
      if (r.start > viewT) continue;
      if (hiddenAois.has(r.aoi)) continue;
      const isCurrent = viewT < r.end;
      const end = isCurrent ? viewT : r.end;
      rows.push({ ...r, end, dur: Math.max(0, end - r.start), isCurrent });
    }
    return rows;
  }, [scanLog, viewT, hiddenAois]);

  useEffect(() => {
    if (!aoiFilterOpen) return;
    const onDocClick = (e) => {
      if (aoiFilterRef.current && !aoiFilterRef.current.contains(e.target)) setAoiFilterOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [aoiFilterOpen]);

  const toggleAoiHidden = useCallback((name) => {
    setHiddenAois((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name); else next.add(name);
      return next;
    });
  }, []);

  useEffect(() => {
    if (!scrubbing) return;
    const stop = () => setScrubbing(false);
    window.addEventListener("mouseup", stop);
    return () => window.removeEventListener("mouseup", stop);
  }, [scrubbing]);

  // Playback: advance the playhead once per display frame by real elapsed
  // time x speed, looping at the end. The heavier panels' copy of it
  // (slowPlayhead) only moves every SLOW_VIEW_MS.
  useEffect(() => {
    if (!playing || !flight.length) return;
    virtualT.current = curT;
    setSlowPlayhead(curT);
    let last = performance.now(), lastSlow = last, raf, stalledSince = null;
    // A linked recording that's buffering (slow connection) or still seeking:
    // hold the clock so gaze/timer don't run ahead and the video doesn't get
    // yanked forward (which makes it buffer again). Recorded files only --
    // live capture streams have no currentSrc.
    const videoBuffering = () => !live && [instrumentVideoRef, otwVideoRef].some(({ current: v }) =>
      v && v.currentSrc && !v.paused && !v.ended && !v.error && v.readyState < 3);
    // Faster than 2x the videos play at the speed by themselves; a heavy recording can't always
    // decode that fast, so the picture falls behind. Hold the clock while one is more than
    // VIDEO_BEHIND_HOLD_S behind: what the timeline (and the sign-off replay's slow-down) says is
    // what's on screen, instead of the picture catching up seconds later.
    const videoBehind = () => !live && [[instrumentVideoRef, 0], [otwVideoRef, 1]].some(([{ current: v }, k]) => {
      if (!v || !v.currentSrc || v.paused || v.ended || v.error || Number.isNaN(v.duration)) return false;
      const want = virtualT.current + videoOffsets.current[k];
      return want > 0 && want < v.duration && want - v.currentTime > VIDEO_BEHIND_HOLD_S;
    });
    const step = (now) => {
      const dt = Math.max(0, now - last);
      last = now;
      // up to 2x: wait while a video buffers. Faster, waiting for every buffering moment made 4x / 8x
      // crawl (each catch-up seek stalled the video again): wait only while one is clearly behind
      if (speed <= HOLD_FOR_VIDEO_MAX_SPEED ? videoBuffering() : videoBehind()) {
        stalledSince ??= now;
      } else {
        stalledSince = null;
      }
      // ...but never wait on a video for more than BUFFER_WAIT_MS at a time
      if (stalledSince == null || now - stalledSince > BUFFER_WAIT_MS) virtualT.current += (dt / 1000) * speed;
      if (virtualT.current >= totalT) virtualT.current = 0;
      setPlayhead(virtualT.current);
      if (now - lastSlow >= SLOW_VIEW_MS) { lastSlow = now; setSlowPlayhead(virtualT.current); }
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => { cancelAnimationFrame(raf); setSlowPlayhead(null); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, speed, flight.length, totalT]);

  videoOffsets.current = [instrumentOffsetSec, otwOffsetSec];      // the playback clock reads them (videoBehind)
  useSyncedVideo(instrumentVideoRef, instrumentVideoSrc, instrumentOffsetSec, curT, playing, speed);
  useSyncedVideo(otwVideoRef, otwVideoSrc, otwOffsetSec, curT, playing, speed);

  const ready = !err && summary && flight.length > 0;

  const cur = ready ? flight[cursor] : null;
  const curEye = ready && eyeTimeline.length ? eye[nearestIndexForTime(eyeTimeline, curT)] : null;
  const curAoi = curEye && !curEye.blink ? effectiveAoi(curEye, aoiZones) : null;
  // the scan-path card's "gaze ·" tag follows the slower view clock
  const viewEye = ready && eyeTimeline.length ? eye[nearestIndexForTime(eyeTimeline, viewT)] : null;
  const viewAoi = viewEye && !viewEye.blink ? effectiveAoi(viewEye, aoiZones) : null;
  const lookingAtOtw = !!(curEye && !curEye.blink && curEye.aoi === "OTW");
  const lookingAtInstruments = !!(curEye && !curEye.blink && curEye.aoi === "Instruments");

  // any manual jump means the user wants to look at history, not the live edge
  // stable between renders, so the memoised panels it's passed to don't re-render every frame
  const seekTo = useCallback((targetT) => {
    if (live) setFollowingLive(false);
    const clamped = Math.max(0, Math.min(totalT, targetT));
    virtualT.current = clamped;
    setPlayhead(clamped);
    setSlowPlayhead((s) => (s == null ? null : clamped));
  }, [live, totalT]);
  const seek = (deltaSec) => seekTo(curT + deltaSec);
  // "▶ Watch" buttons (SOP rule checks, the broken-rule analysis): jump there
  // and play, even if playback was paused. Stable, like seekTo.
  const playFrom = useCallback((targetT) => {
    seekTo(targetT);
    setPlaying(true);
  }, [seekTo]);

  const goLive = () => {
    setFollowingLive(true);
    setPlaying(false);
  };

  const seekToChartEvent = (chartEvent) => {
    if (!chartEvent || chartEvent.activeLabel == null) return;
    seekTo(chartEvent.activeLabel);
  };

  const seekToGroundEvent = (clientX, clientY) => {
    const el = groundTrackRef.current;
    if (!el || groundTrack.length < 2) return;
    const rect = el.getBoundingClientRect();
    const scale = Math.min(rect.width, rect.height) / 100;
    if (scale <= 0) return;
    const offsetX = (rect.width - scale * 100) / 2;
    const offsetY = (rect.height - scale * 100) / 2;
    const x = (clientX - rect.left - offsetX) / scale;
    const y = (clientY - rect.top - offsetY) / scale;

    let bestIdx = 0, bestDist = Infinity;
    for (let i = 0; i < groundTrack.length; i++) {
      const dx = groundTrack[i].x - x, dy = groundTrack[i].y - y;
      const d = dx * dx + dy * dy;
      if (d < bestDist) { bestDist = d; bestIdx = i; }
    }
    seekTo(groundTrack[bestIdx].t);
  };

  const openPhase = (p) => {
    setOpenPhases((prev) => {
      const existing = prev.find((w) => w.key === p.key);
      if (existing) {
        zCounter.current += 1;
        return prev.map((w) => (w.key === p.key ? { ...w, z: zCounter.current } : w));
      }
      zCounter.current += 1;
      const stagger = prev.length * 28;
      return [...prev, {
        ...p,
        winId: p.key,
        x: Math.max(16, window.innerWidth / 2 - 360 + stagger),
        y: Math.max(16, window.innerHeight / 2 - 220 + stagger),
        z: zCounter.current,
      }];
    });
  };

  const closePhase = (winId) => setOpenPhases((prev) => prev.filter((w) => w.winId !== winId));

  const bringToFront = (winId) => {
    zCounter.current += 1;
    const z = zCounter.current;
    setOpenPhases((prev) => prev.map((w) => (w.winId === winId ? { ...w, z } : w)));
  };

  const onPhaseDragStart = (winId, e) => {
    if (e.target.closest(".phase-modal-close")) return;
    bringToFront(winId);
    const startX = e.clientX, startY = e.clientY;
    const win = openPhases.find((w) => w.winId === winId);
    if (!win) return;
    const originX = win.x, originY = win.y;
    const onMove = (ev) => {
      const nx = originX + (ev.clientX - startX), ny = originY + (ev.clientY - startY);
      setOpenPhases((prev) => prev.map((w) => (w.winId === winId ? { ...w, x: nx, y: ny } : w)));
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  return {
    err, summary, flight, flightLoaded, loadProgress,

    screens: {
      otwVideoRef, otwVideoSrc, lookingAtOtw,
      instrumentVideoRef, instrumentVideoSrc, lookingAtInstruments,
      aoiZones, curAoi, scanTrail, scanTrailLen: SCAN_TRAIL_LEN,
      gaze, gazeStretch,
      groundTrack, groundTrackRef, groundFullPath, groundFlownPath, groundCurPoint,
      groundRoute,
      onGroundMouseDown: (e) => { setGroundScrubbing(true); seekToGroundEvent(e.clientX, e.clientY); },
      onGroundMouseMove: (e) => { if (groundScrubbing) seekToGroundEvent(e.clientX, e.clientY); },
      onGroundMouseUp: () => setGroundScrubbing(false),
    },

    timeline: {
      chartSeries, timelineTicks, filters, setFilters, hasIndex,
      workloadBands: hasIndex ? workloadIndex.bands : null,
      flightPhases, chartMinT, chartMaxT, totalT, curT,
      flightStartMs: t0,     // rule-check violations carry epoch times; t = (epoch_ms - this) / 1000
      onChartMouseDown: (e) => { setScrubbing(true); seekToChartEvent(e); },
      onChartMouseMove: (e) => { if (scrubbing) seekToChartEvent(e); },
      onChartMouseUp: () => setScrubbing(false),
      seekTo, playFrom, openPhase,
      playing,
      onTogglePlay: () => {
        setPlaying((p) => !p);
        // leaving the live edge: carry on from where it was, not from the old playhead
        if (live) { if (followingLive) setPlayhead(totalT); setFollowingLive(false); }
      },
      seek, onRestart: () => { seekTo(0); setPlaying(false); },
      speed, setSpeed,
      live, followingLive, goLive,
    },

    scanPath: {
      curEye: viewEye, curAoi: viewAoi,
      aoiFilterOpen, setAoiFilterOpen, aoiFilterRef,
      allAois, hiddenAois, toggleAoiHidden, scanLogColor,
      minAoiDwellInput, setMinAoiDwellInput,
      scanLogRows, seekTo,
    },

    liveState: { cur, altMax },
    regionPie: { regions },

    phases: {
      openPhases,
      onClose: closePhase,
      onBringToFront: bringToFront,
      onDragStart: onPhaseDragStart,
      seekTo,
    },

    followingLive, goLive,
  };
}
