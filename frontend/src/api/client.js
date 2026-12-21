const BASE = import.meta.env.VITE_API_BASE || "/api";

// Sign-in token (see auth/AuthContext.jsx) -- sent on every request. Which
// flights it opens: backend app/access.py.
const TOKEN_KEY = "authToken";
export function getToken() {
  try { return localStorage.getItem(TOKEN_KEY); } catch { return null; }
}
export function setToken(token) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch { /* storage unavailable -- token lives for this page only */ }
}
function withAuth(opts = {}) {
  const token = getToken();
  return token ? { ...opts, headers: { ...(opts.headers || {}), Authorization: `Bearer ${token}` } } : opts;
}

// Errors carry .status and .detail (FastAPI's {"detail": ...} message) so
// forms can show the server's own wording ("Incorrect username or password").
async function httpError(res) {
  const text = await res.text();
  let detail = text;
  try { detail = JSON.parse(text).detail ?? text; } catch { /* not JSON */ }
  if (typeof detail !== "string") detail = JSON.stringify(detail);
  const err = new Error(`${res.status} ${res.statusText}: ${text}`);
  err.status = res.status;
  err.detail = detail;
  return err;
}

async function req(path, opts = {}) {
  const res = await fetch(BASE + path, withAuth(opts));
  if (!res.ok) throw await httpError(res);
  if (res.status === 204) return null;
  return res.json();
}

// ?a=1&b=2 from an object, leaving out empty values
function query(params) {
  const q = Object.entries(params).filter(([, v]) => v != null && v !== "")
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");
  return q ? `?${q}` : "";
}

const json = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// Same as req(), but reports download progress via onProgress(loadedBytes,
// totalBytes) as the body streams in -- for the large flight/eye payloads,
// where a plain fetch() gives no feedback until the whole thing lands.
// Falls back to a single 100% callback if the size is unknown (no
// Content-Length) or the browser can't stream the body.
async function reqWithProgress(path, onProgress) {
  const res = await fetch(BASE + path, withAuth());
  if (!res.ok) throw await httpError(res);
  const total = Number(res.headers.get("content-length")) || 0;
  if (!res.body || !total) {
    const data = await res.json();
    onProgress?.(1, 1);
    return data;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let loaded = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    loaded += value.length;
    onProgress?.(loaded, total);
  }
  return JSON.parse(await new Blob(chunks).text());
}

// a file from the API -> {blob, filename} (the name the server gave it)
async function download(path, fallbackName) {
  const res = await fetch(BASE + path, withAuth());
  if (!res.ok) throw await httpError(res);
  const cd = res.headers.get("content-disposition") || "";
  return { blob: await res.blob(), filename: /filename="?([^";]+)"?/.exec(cd)?.[1] || fallbackName };
}

function winQuery(win) {
  if (!win) return "";
  const q = new URLSearchParams();
  if (win.before != null) q.set("before", win.before);
  if (win.after != null) q.set("after", win.after);
  return q.toString() ? `?${q}` : "";
}

export const api = {
  // ---- accounts (backend/app/routers/accounts.py) ----
  login: (username, password) => req("/auth/login", json("POST", { username, password })),
  logout: () => req("/auth/logout", { method: "POST" }),
  me: () => req("/auth/me"),
  updateMe: (body) => req("/auth/me", json("PATCH", body)),
  // Page tours (src/tour): {tours_enabled?, tours_seen_add?: [pageId], tours_reset?} -> profile
  updatePrefs: (body) => req("/auth/me/prefs", json("PATCH", body)),
  changePassword: (current_password, new_password) =>
    req("/auth/me/password", json("POST", { current_password, new_password })),
  listUsers: () => req("/users"),
  listPilots: () => req("/users/pilots"),
  // MAVIS preset routes (planned circuits) for the ground track overlay
  listRoutes: () => req("/routes"),
  createUser: (body) => req("/users", json("POST", body)),
  updateUser: (id, body) => req(`/users/${id}`, json("PATCH", body)),
  deleteUser: (id) => req(`/users/${id}`, { method: "DELETE" }),

  listSessions: () => req("/sessions"),
  getSession: (id) => req(`/sessions/${id}`),
  createSession: (body) =>
    req("/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  deleteSession: (id) => req(`/sessions/${id}`, { method: "DELETE" }),
  updateSession: (id, body) =>
    req(`/sessions/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  // MAVIS-sourced sessions still in progress -- Live Monitor's picker.
  // MAVIS mints session_id and owns starting/stopping everything (OBS,
  // Smart Eye, flight logging); IRIS only ever views here.
  listRunningSessions: () => req(`/sessions/running`),
  // All-time leaderboard (Postgres, routers/leaderboard.py): {rows, total, page, page_size}
  leaderboard: ({ mode = "visitor", q = "", page = 1, pageSize = 20 } = {}) =>
    req(`/leaderboard?${new URLSearchParams({ mode, q, page, page_size: pageSize })}`),
  // the pilot who flew it, or an admin
  deleteLeaderboardEntry: (id) => req(`/leaderboard/${id}`, { method: "DELETE" }),
  // Live Monitor's screens, grabbed by window title on the sim PC
  // (backend routers/capture.py). `nonce` forces a fresh connection.
  captureStatus: () => req(`/capture/status`),
  captureFeedUrl: (screen, nonce) => `${BASE}/capture/${screen}.mjpg?n=${nonce}`,

  ingest: (id, kind, file) => {
    const fd = new FormData();
    fd.append("file", file);
    return req(`/sessions/${id}/ingest/${kind}`, { method: "POST", body: fd });
  },

  summary: (id) => req(`/sessions/${id}/summary`),
  // start/end of each graded event (to-do step / phase) as logged by MAVIS
  events: (id) => req(`/sessions/${id}/events`),
  // the session's flights (which curriculum each came from, or free flight)
  flights: (id) => req(`/sessions/${id}/flights`),
  // 200000 is the backend's own ceiling (see max_points in data.py).
  // onProgress(loadedBytes, totalBytes) is optional -- lets callers show a
  // real download progress bar for these (often large) payloads.
  flight: (id, maxPoints = 200000, onProgress) =>
    reqWithProgress(`/sessions/${id}/flight?max_points=${maxPoints}`, onProgress),
  eye: (id, maxPoints = 200000, onProgress) =>
    reqWithProgress(`/sessions/${id}/eye?max_points=${maxPoints}`, onProgress),
  analytics: (id) => req(`/sessions/${id}/analytics`),
  // eye-based workload index, one value per second (routers/workload.py; after the flight only)
  workload: (id) => req(`/sessions/${id}/workload`),

  // the flight's OBS recordings being added to its review, per screen
  recordings: (id) => req(`/sessions/${id}/recordings`),
  videosAvailable: () => req("/videos-available"),
  linkVideo: (id, screen, body) =>
    req(`/sessions/${id}/video/${screen}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  // Live telemetry never goes through REST -- see stream.py. This builds
  // the matching ws(s):// URL for the same origin/base the REST calls use.
  liveSocketUrl: (id) => {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${BASE}/sessions/${id}/stream/subscribe`;
  },

  // AOI zones belong to a layout: one per simulator + aircraft (backend app/aoi_layouts.py).
  // listAoiZones(sessionId): the zones that flight uses (its plane's layout, else the default)
  listAoiZones: (sessionId) => req(`/aoi-zones${query({ session_id: sessionId })}`),
  layoutAoiZones: ({ sim, aircraft } = {}) => req(`/aoi-zones${query({ sim, aircraft })}`),
  sessionAoiLayout: (sessionId) => req(`/aoi-zones/session/${sessionId}`),
  aoiLayouts: () => req("/aoi-zones/layouts"),
  createAoiZone: (body) => req("/aoi-zones", json("POST", body)),
  renameAoiZone: (id, name) => req(`/aoi-zones/${id}`, json("PATCH", { name })),
  deleteAoiZone: (id) => req(`/aoi-zones/${id}`, { method: "DELETE" }),
  copyAoiLayout: (source, target, replace = true) =>
    req("/aoi-zones/layouts/copy", json("POST", { source, target, replace })),
  deleteAoiLayout: ({ sim, aircraft } = {}) => req(`/aoi-zones/layouts${query({ sim, aircraft })}`, { method: "DELETE" }),

  // SOP / handbook rule checks of a session (backend/app/routers/rule_results.py).
  // MAVIS computes them (sopApi.evaluate); the instructor's verdicts and sign-off go here.
  ruleResults: (id) => req(`/sessions/${id}/rule-results`),
  sessionIncidents: (id) => req(`/sessions/${id}/incidents`),
  // Whole-flight AI debrief (written in the background when a flight ends / Review is opened)
  debrief: (id) => req(`/sessions/${id}/debrief`),
  debriefStatus: (id) => req(`/sessions/${id}/debrief/status`),
  runDebrief: (id, body) => req(`/sessions/${id}/debrief/run`, json("POST", body)),
  // instructor's edit of the debrief text / a broken-rule note (replaces what the trainee sees)
  editSummary: (summaryId, text) => req(`/flight-summaries/${summaryId}/text`, json("PUT", { text })),
  editExplanation: (explId, text) => req(`/incident-explanations/${explId}/text`, json("PUT", { text })),
  // Progress across flights (post-flight trends)
  progressPilots: () => req("/progress/pilots"),
  progressPilot: (name) => req(`/progress/pilot?name=${encodeURIComponent(name)}`),
  progressCohort: () => req("/progress/cohort"),
  progressExpertFlights: () => req("/progress/expert-flights"),
  setExpertFlight: (id, expert) => req(`/progress/expert-flights/${id}`, json("PUT", { expert })),
  // the 30 s before and after one broken rule (backend app/incidents.py)
  // win: {before, after} seconds (optional; the backend's default is config.yaml `debrief:`)
  incident: (resultId, index, win) => req(`/rule-results/${resultId}/incidents/${index}${winQuery(win)}`),
  // reasoning-model explanation of it (instructors)
  explainIncident: (resultId, index, win) =>
    req(`/rule-results/${resultId}/incidents/${index}/explain${winQuery(win)}`, { method: "POST" }),
  setRuleVerdict: (resultId, body) => req(`/rule-results/${resultId}`, json("PATCH", body)),
  signOffRules: (id, body) => req(`/sessions/${id}/rule-results/sign-off`, json("POST", body)),
  // Sign-off queue (backend app/routers/signoff.py): flights waiting for an instructor
  signoffQueue: (params = {}) => req(`/signoff/queue${query(params)}`),
  signoffNext: (after, days) => req(`/signoff/next${query({ after, days })}`),
  signoffCount: () => req("/signoff/count"),
  // the flight's checklist (made the first time it's opened from the queue), and one answer
  signoffItems: (id) => req(`/signoff/sessions/${id}/items`),
  // MAVIS's voice kept with the flight (backend app/voice.py): clips with when they were heard / cut off
  sessionVoice: (id) => req(`/sessions/${id}/voice`),
  // what of the flight this instructor has been shown while it played (Sign-off queue, guided replay)
  signoffViews: (id) => req(`/signoff/sessions/${id}/views`),
  // focus goals (backend app/routers/focus.py): {trainee_id} or {name}; close / reopen by hand; this flight's
  focusGoals: (params) => req(`/focus-goals${query(params)}`),
  setFocusStatus: (goalId, status) => req(`/focus-goals/${goalId}`, json("PATCH", { status })),
  sessionFocus: (id) => req(`/sessions/${id}/focus`),
  focusSuggest: (sessionId) => req(`/focus-goals/suggest${query({ session_id: sessionId })}`),
  // how the sign-offs are going (Progress → Instructor dashboard): days 7 / 30 / 90 / 0 = all time
  signoffStats: (days) => req(`/signoff/stats${query({ days })}`),
  // the silent early-warning test (backend/app/routers/ml.py): how the trend predictor would have done
  earlyWarning: (days, model) => req(`/ml/early-warning${query({ days, model })}`),
  // the ML test page (backend/app/ml_lab.py): made-up flights, kept apart from real ones
  mlLab: () => req("/ml/lab"),
  mlLabRun: (body) => req("/ml/lab/run", json("POST", body)),
  mlLabFlights: (runId) => req(`/ml/lab/runs/${runId}/flights`),
  mlLabFlight: (runId, idx) => req(`/ml/lab/runs/${runId}/flights/${idx}`),
  mlLabModel: (version) => req("/ml/lab/model", json("PUT", { version })),
  // admins: training data (dataset A) as a zip -> {blob, filename}
  mlExport: (days) => download(`/ml/export${query({ days })}`, "iris_dataset_a.zip"),
  // admins: everything recorded about the flights, anonymised (backend/app/ml_raw_export.py)
  mlRawExport: (days, eye) => download(`/ml/raw-export${query({ days, eye })}`, "iris_flights.zip"),
  addSignoffViews: (id, body) => req(`/signoff/sessions/${id}/views`, json("POST", body)),
  answerItem: (itemId, body) => req(`/signoff/items/${itemId}/answer`, json("POST", body)),
  getRuleStrictness: (userId) => req(`/users/${userId}/rule-strictness`),
  setRuleStrictness: (userId, strictness) => req(`/users/${userId}/rule-strictness`, json("PUT", { strictness })),
};
