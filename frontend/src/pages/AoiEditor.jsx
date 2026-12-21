import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client.js";

// match the instrument recording's native resolution
const NATIVE_W = 1920;
const NATIVE_H = 1080;

// keep in step with backend/app/aoi_roles.py ROLE_LABELS
const ROLE_LABELS = {
  outside: "Outside view", instruments: "Instrument panel", attitude: "Attitude indicator",
  airspeed: "Airspeed indicator", altimeter: "Altimeter", vsi: "Vertical speed indicator",
  heading: "Heading indicator", turn: "Turn coordinator", engine: "Engine instruments",
};
// the instruments a layout should normally have a zone for (the "six pack" + engine)
const CORE_ROLES = ["attitude", "airspeed", "altimeter", "vsi", "heading", "turn", "engine"];

// a layout = the zones of one simulator + aircraft (backend app/aoi_layouts.py);
// sim and aircraft both empty = the default layout
const keyOf = (o) => ({ sim: o?.sim || null, aircraft: o?.aircraft || null });
const sameKey = (a, b) => !!a && !!b && (a.sim || null) === (b.sim || null)
  && (a.aircraft || "").toLowerCase() === (b.aircraft || "").toLowerCase();
const isDefault = (k) => !!k && !k.sim && !k.aircraft;

export default function AoiEditor() {
  const [sessions, setSessions] = useState([]);
  const [layouts, setLayouts] = useState([]);
  const [sessionId, setSessionId] = useState("");
  const [sessionKey, setSessionKey] = useState(null);   // the layout the picked flight belongs to
  const [target, setTarget] = useState(null);           // the layout being edited {sim, aircraft, label}
  const [videoUrl, setVideoUrl] = useState(null);
  const [duration, setDuration] = useState(0);
  const [previewTime, setPreviewTime] = useState(0);
  const [frameReady, setFrameReady] = useState(false);
  const [zones, setZones] = useState([]);
  const [defaultZones, setDefaultZones] = useState([]);
  const [copyFrom, setCopyFrom] = useState("");
  const [dragBox, setDragBox] = useState(null);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState(null);
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const dragStart = useRef(null);

  useEffect(() => {
    api.listSessions().then(setSessions).catch((e) => setErr(e.message));
    reloadLayouts();
  }, []);

  useEffect(() => { reloadZones(); }, [target?.sim, target?.aircraft]);   // eslint-disable-line react-hooks/exhaustive-deps

  function reloadLayouts() {
    api.aoiLayouts().then(setLayouts).catch((e) => setErr(e.message));
    api.layoutAoiZones({}).then(setDefaultZones).catch(() => setDefaultZones([]));
  }

  function reloadZones() {
    if (!target) return setZones([]);
    api.layoutAoiZones(keyOf(target)).then(setZones).catch((e) => setErr(e.message));
  }

  function afterChange() {
    reloadZones();
    reloadLayouts();
  }

  const targetInfo = useMemo(
    () => (target && layouts.find((l) => sameKey(l, target))) || null, [layouts, target]);

  // a plane with no layout yet: show the default layout's zones faintly, as a starting point
  const ghostZones = target && !isDefault(target) && zones.length === 0 ? defaultZones : [];
  const copySources = layouts.filter((l) => l.zones > 0 && !sameKey(l, target));
  const missingRoles = CORE_ROLES.filter((r) => !zones.some((z) => z.role === r));

  async function loadVideo(id) {
    setFrameReady(false);
    setDuration(0);
    setPreviewTime(0);
    if (!id) return setVideoUrl(null);
    const s = await api.summary(id);
    const url = s.session.instrument_video_url;
    if (!url) setErr("This session has no instrument recording linked.");
    setVideoUrl(url || null);
  }

  // picking a flight: edit the layout of the plane it was flown in
  async function pickSession(id) {
    setSessionId(id);
    setErr(null);
    setNote(null);
    setSessionKey(null);
    if (!id) return setVideoUrl(null);
    try {
      const info = await api.sessionAoiLayout(id);
      setSessionKey(keyOf(info));
      setTarget({ ...keyOf(info), label: info.label });
      await loadVideo(id);
    } catch (e) {
      setErr(e.message);
    }
  }

  // picking a plane in the table: edit its layout, on its latest flight with an instrument recording
  async function pickLayout(l) {
    setErr(null);
    setNote(null);
    setTarget({ ...keyOf(l), label: l.label });
    if (l.video_session_id && l.video_session_id !== sessionId) {
      setSessionId(l.video_session_id);
      setSessionKey(keyOf(l));
      try { await loadVideo(l.video_session_id); } catch (e) { setErr(e.message); }
    } else if (!l.video_session_id) {
      setNote(videoUrl
        ? "No flight in this plane has an instrument recording yet, so the frame below is from another flight."
        : "No flight in this plane has an instrument recording yet: pick any flight above to draw on.");
    }
  }

  function onLoadedMetadata() {
    const video = videoRef.current;
    if (!video) return;
    setDuration(video.duration || 0);
    // skip a possible black lead-in frame at t=0 by seeking a little in before the first capture
    const t = Math.min(1, (video.duration || 2) / 2);
    setPreviewTime(t);
    video.currentTime = t;
  }

  function captureFrame() {
    const video = videoRef.current, canvas = canvasRef.current;
    if (!video || !canvas) return;
    canvas.width = NATIVE_W;
    canvas.height = NATIVE_H;
    try {
      canvas.getContext("2d").drawImage(video, 0, 0, NATIVE_W, NATIVE_H);
      setFrameReady(true);
      setErr(null);
    } catch {
      setErr("Couldn't capture a frame from this video (likely a cross-origin issue).");
    }
  }

  function scrubTo(t) {
    const video = videoRef.current;
    setPreviewTime(t);
    if (video) video.currentTime = t;
  }

  function toNative(clientX, clientY) {
    const rect = canvasRef.current.getBoundingClientRect();
    const x = ((clientX - rect.left) / rect.width) * NATIVE_W;
    const y = ((clientY - rect.top) / rect.height) * NATIVE_H;
    return [Math.max(0, Math.min(NATIVE_W, x)), Math.max(0, Math.min(NATIVE_H, y))];
  }

  function onMouseDown(e) {
    if (!frameReady || !target) return;
    const [x, y] = toNative(e.clientX, e.clientY);
    dragStart.current = { x1: x, y1: y };
    setDragBox({ x1: x, y1: y, x2: x, y2: y });
  }

  function onMouseMove(e) {
    if (!dragStart.current) return;
    const [x, y] = toNative(e.clientX, e.clientY);
    setDragBox({ ...dragStart.current, x2: x, y2: y });
  }

  async function onMouseUp() {
    const box = dragBox;
    dragStart.current = null;
    setDragBox(null);
    if (!box || !target) return;
    if (Math.abs(box.x2 - box.x1) < 8 || Math.abs(box.y2 - box.y1) < 8) return; // ignore accidental clicks
    const hint = missingRoles.length ? ` Still to draw: ${missingRoles.map((r) => ROLE_LABELS[r]).join(", ")}.` : "";
    const name = window.prompt(`Name this zone (e.g. Airspeed, Altimeter).${hint}`);
    if (!name) return;
    try {
      await api.createAoiZone({ ...box, name, ...keyOf(target) });
      afterChange();
    } catch (e) {
      setErr(e.message);
    }
  }

  async function renameZone(z) {
    const name = window.prompt("Rename zone:", z.name);
    if (!name || name === z.name) return;
    try {
      await api.renameAoiZone(z.id, name);
      afterChange();
    } catch (e) {
      setErr(e.message);
    }
  }

  async function removeZone(id) {
    try {
      await api.deleteAoiZone(id);
      afterChange();
    } catch (e) {
      setErr(e.message);
    }
  }

  async function copyLayout(source) {
    if (!source || !target) return;
    if (zones.length && !window.confirm(
      `Replace the ${zones.length} zone(s) of ${target.label} with the zones of ${source.label}?`)) return;
    try {
      await api.copyAoiLayout(keyOf(source), keyOf(target), true);
      setCopyFrom("");
      afterChange();
    } catch (e) {
      setErr(e.detail || e.message);
    }
  }

  async function deleteLayout() {
    if (!target || !zones.length) return;
    const after = isDefault(target) ? "Planes without a layout of their own will have no instrument zones."
      : "Its flights will use the default layout instead.";
    if (!window.confirm(`Delete all ${zones.length} zone(s) of ${target.label}? ${after}`)) return;
    try {
      await api.deleteAoiLayout(keyOf(target));
      afterChange();
    } catch (e) {
      setErr(e.message);
    }
  }

  const defaultLayout = layouts.find((l) => l.is_default);
  const frameFromOtherPlane = target && sessionKey && !sameKey(sessionKey, target);

  return (
    <div className="card">
      <h2>Instrument AOI zones</h2>
      <p className="muted">
        Zones are saved per <b>simulator and aircraft</b>: draw them once for a plane, on any flight in it,
        and every flight in that plane (past and future) uses them. A plane with no layout of its own yet uses
        the <i>default layout</i>.
      </p>

      <div className="card" style={{ marginBottom: 16 }} data-tour="aoi-layouts">
        <h3>Planes</h3>
        {layouts.length === 0 ? <p className="muted">Loading…</p> : (
          <table>
            <thead>
              <tr><th style={{ textAlign: "left" }}>Simulator · aircraft</th><th>Zones</th><th>Flights</th><th style={{ textAlign: "left" }}>Status</th><th /></tr>
            </thead>
            <tbody>
              {layouts.map((l) => {
                const selected = sameKey(l, target);
                const status = l.is_default ? "Used by planes without their own layout"
                  : l.zones > 0 ? "Own layout"
                    : l.uses_default ? "Not drawn yet: using the default layout" : "Not drawn yet: no instrument zones";
                return (
                  <tr key={`${l.sim}|${l.aircraft}`} style={selected ? { background: "var(--accent-dim)" } : undefined}>
                    <td>{l.is_default ? <i>{l.label}</i> : l.label}</td>
                    <td style={{ textAlign: "center" }}>{l.zones}</td>
                    <td style={{ textAlign: "center" }}>{l.flights}</td>
                    <td style={{ color: !l.is_default && l.zones === 0 && l.flights > 0 ? "var(--warn)" : undefined }}
                      className={l.is_default || l.zones > 0 ? "muted" : ""}>{status}</td>
                    <td style={{ textAlign: "right" }}>
                      <button className={selected ? "" : "secondary"} onClick={() => pickLayout(l)}>
                        {l.zones > 0 ? "Edit" : "Draw"}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <div className="row" data-tour="aoi-session">
        <div className="col">
          <label>Flight to draw on</label>
          <select value={sessionId} onChange={(e) => pickSession(e.target.value)}>
            <option value="">— pick a session —</option>
            {sessions.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}{s.aircraft || s.sim_source ? ` (${[s.sim_source, s.aircraft].filter(Boolean).join(" · ")})` : ""}
              </option>
            ))}
          </select>
        </div>
      </div>

      {target && (
        <div style={{ margin: "12px 0", padding: "10px 14px", borderRadius: 8, background: "var(--panel-2)", border: "1px solid var(--border)" }}>
          Editing <b>{target.label}</b>
          <span className="muted">
            {isDefault(target)
              ? " — used by every flight whose plane has no layout of its own."
              : ` — zones drawn here are used by every flight in this plane${targetInfo?.flights ? ` (${targetInfo.flights} so far)` : ""}.`}
          </span>
          {frameFromOtherPlane && (
            <div style={{ color: "var(--warn)", marginTop: 6 }}>
              The frame shown is from a flight in a different plane, so the panel may not line up.
            </div>
          )}
          {ghostZones.length > 0 && (
            <div style={{ marginTop: 6 }}>
              <span className="muted">This plane has no zones yet, so its flights use the default layout (dashed). </span>
              <button className="secondary" onClick={() => copyLayout(defaultLayout || { sim: null, aircraft: null, label: "the default layout" })}>
                Start from the default layout
              </button>
            </div>
          )}
        </div>
      )}
      {note && <p className="muted">{note}</p>}

      {videoUrl && (
        <>
          <video ref={videoRef} src={videoUrl} style={{ display: "none" }}
            crossOrigin="anonymous" muted playsInline
            onLoadedMetadata={onLoadedMetadata} onSeeked={captureFrame} />
          <div className="row" style={{ alignItems: "center", margin: "10px 0" }} data-tour="aoi-frame">
            <div className="col" style={{ flex: 1 }}>
              <label>Frame ({previewTime.toFixed(1)}s / {duration.toFixed(1)}s)</label>
              <input type="range" min={0} max={duration || 0} step={0.1} value={previewTime}
                onChange={(e) => scrubTo(+e.target.value)} disabled={!duration} />
            </div>
            <button onClick={captureFrame}>Recapture current frame</button>
          </div>
        </>
      )}

      {videoUrl && (
        <div data-tour="aoi-canvas"
          style={{ position: "relative", width: "100%", maxWidth: 960, aspectRatio: "16 / 9", cursor: target ? "crosshair" : "default" }}
          onMouseDown={onMouseDown} onMouseMove={onMouseMove} onMouseUp={onMouseUp} onMouseLeave={onMouseUp}
        >
          <canvas ref={canvasRef} style={{ width: "100%", height: "100%", display: "block", borderRadius: 8, background: "#06100f" }} />
          <svg viewBox={`0 0 ${NATIVE_W} ${NATIVE_H}`} preserveAspectRatio="none"
            style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}>
            {ghostZones.map((z) => (
              <g key={`ghost-${z.id}`} opacity="0.6">
                <rect x={Math.min(z.x1, z.x2)} y={Math.min(z.y1, z.y2)}
                  width={Math.abs(z.x2 - z.x1)} height={Math.abs(z.y2 - z.y1)}
                  fill="none" stroke="#8194a6" strokeWidth="2" strokeDasharray="10 6" />
                <text x={Math.min(z.x1, z.x2) + 6} y={Math.min(z.y1, z.y2) + 26}
                  fill="#8194a6" fontSize="24">{z.name}</text>
              </g>
            ))}
            {zones.map((z) => (
              <g key={z.id}>
                <rect x={Math.min(z.x1, z.x2)} y={Math.min(z.y1, z.y2)}
                  width={Math.abs(z.x2 - z.x1)} height={Math.abs(z.y2 - z.y1)}
                  fill="rgba(56,189,248,0.15)" stroke="#38bdf8" strokeWidth="3" />
                <text x={Math.min(z.x1, z.x2) + 6} y={Math.min(z.y1, z.y2) + 26}
                  fill="#38bdf8" fontSize="26">{z.name}</text>
              </g>
            ))}
            {dragBox && (
              <rect x={Math.min(dragBox.x1, dragBox.x2)} y={Math.min(dragBox.y1, dragBox.y2)}
                width={Math.abs(dragBox.x2 - dragBox.x1)} height={Math.abs(dragBox.y2 - dragBox.y1)}
                fill="rgba(255,255,255,0.15)" stroke="#fff" strokeWidth="2" strokeDasharray="6 4" />
            )}
          </svg>
          {!frameReady && (
            <div style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center", color: "#8194a6", pointerEvents: "none" }}>
              Loading frame…
            </div>
          )}
        </div>
      )}

      <div className="card" style={{ marginTop: 16 }} data-tour="aoi-zones">
        <h3>{target ? `Zones of ${target.label} (${zones.length})` : "Zones"}</h3>
        {!target ? (
          <p className="muted">Pick a plane above, or a flight, to see and draw its zones.</p>
        ) : zones.length === 0 ? (
          <p className="muted">No zones drawn for this plane yet.</p>
        ) : (
          <table>
            <tbody>
              {zones.map((z) => (
                <tr key={z.id}>
                  <td>{z.name}</td>
                  {/* which instrument the analysis takes this zone to be (backend app/aoi_roles.py) */}
                  <td className={z.role ? "" : "muted"}
                    title={z.role ? "Used to check whether the pilot looked at the instrument a rule is about"
                      : "Not recognised as an instrument: name it e.g. Airspeed, Altimeter, Attitude, VSI, Heading, Turn coordinator, Engine"}>
                    {z.role ? `→ ${ROLE_LABELS[z.role] || z.role}` : "→ not recognised"}
                  </td>
                  <td className="muted">
                    ({z.x1.toFixed(0)}, {z.y1.toFixed(0)}) – ({z.x2.toFixed(0)}, {z.y2.toFixed(0)})
                  </td>
                  <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                    <button className="ghost" onClick={() => renameZone(z)}>Rename</button>{" "}
                    <button onClick={() => removeZone(z.id)}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {target && zones.length > 0 && missingRoles.length > 0 && (
          <p className="muted" style={{ marginTop: 10 }}>
            No zone yet for: {missingRoles.map((r) => ROLE_LABELS[r]).join(", ")}.
          </p>
        )}

        {target && (
          <div className="row" style={{ alignItems: "flex-end", marginTop: 12 }}>
            <div className="col">
              <label>Copy zones from another plane (same cockpit, e.g. another livery)</label>
              <select value={copyFrom} onChange={(e) => setCopyFrom(e.target.value)} disabled={!copySources.length}>
                <option value="">{copySources.length ? "— pick a layout —" : "— no other layouts —"}</option>
                {copySources.map((l, i) => (
                  <option key={i} value={i}>{l.label} ({l.zones} zones)</option>
                ))}
              </select>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button className="secondary" disabled={copyFrom === ""} onClick={() => copyLayout(copySources[+copyFrom])}>
                Copy into {target.label}
              </button>
              <button className="danger" disabled={!zones.length} onClick={deleteLayout}>Delete this layout</button>
            </div>
          </div>
        )}
      </div>

      {err && <p className="err">{err}</p>}
    </div>
  );
}
