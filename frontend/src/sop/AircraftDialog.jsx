import { useEffect, useState } from "react";
import { sopApi } from "./sopApi.js";

// Add or edit an aircraft (MAVIS profiles/aircraft/<id>.yaml, sop/aircraft_files.py)
// from the SOP Rules page. editId = null: a new aircraft.
const slug = (s) => (s || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);
const list = (v) => (Array.isArray(v) ? v.join(", ") : v ?? "");

function fromProfile(p, keepIdentity) {
  const f = p.flaps || {};
  const speeds = {};
  Object.entries(p.v_speeds || {}).forEach(([k, v]) => { speeds[k] = v ?? ""; });
  return {
    ...(keepIdentity ? { name: p.name || "", sim_match: list(p.sim_match), facts: (p.facts || "").trim() } : {}),
    v_speeds: speeds,
    detents: list(f.detents_deg),
    downwind: f.downwind ?? "", base: f.base ?? "", final: f.final ?? "",
    control_style: f.control_style || "switch",
  };
}

const EMPTY = { name: "", id: "", sim_match: "", facts: "", v_speeds: {}, detents: "0, 10, 20, 30",
  downwind: "", base: "", final: "", control_style: "switch", copy_from: "" };

export default function AircraftDialog({ meta, editId, onClose, onSaved }) {
  const [form, setForm] = useState(EMPTY);
  const [idTouched, setIdTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const isNew = !editId;

  useEffect(() => {
    if (!editId) return;
    sopApi.getAircraft(editId).then((r) => setForm({ ...EMPTY, ...fromProfile(r.profile, true) }))
      .catch((e) => setErr(e.message));
  }, [editId]);

  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setSpeed = (k, v) => setForm((f) => ({ ...f, v_speeds: { ...f.v_speeds, [k]: v } }));

  // "start from": take another aircraft's speeds and flaps (and, on save, its power,
  // circuit and exercise settings) -- name, sim names and description stay this one's
  async function copyFrom(id) {
    set({ copy_from: id });
    if (!id) return;
    try {
      const r = await sopApi.getAircraft(id);
      setForm((f) => ({ ...f, ...fromProfile(r.profile, false), copy_from: id }));
    } catch (e) { setErr(e.message); }
  }

  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    const body = {
      name: form.name, sim_match: form.sim_match, facts: form.facts,
      v_speeds: Object.fromEntries(meta.speed_fields.map((s) => [s.id, form.v_speeds[s.id] ?? ""])),
      flaps: { detents_deg: form.detents, downwind: form.downwind, base: form.base, final: form.final,
        control_style: form.control_style },
    };
    try {
      const r = isNew
        ? await sopApi.addAircraft({ ...body, id: form.id || slug(form.name), copy_from: form.copy_from || undefined })
        : await sopApi.editAircraft(editId, body);
      onSaved(r.id, r.warnings || []);
    } catch (e2) {
      setErr(e2.message);
      setBusy(false);
    }
  }

  const num = (k, label, required, value, onChange) => (
    <div className="sop-field" key={k}>
      <label htmlFor={`ac-${k}`}>{label}{required ? " *" : ""}</label>
      <div className="sop-unit">
        <input id={`ac-${k}`} type="number" min="0" step="any" value={value} required={required}
          onChange={(e) => onChange(e.target.value)} />
        <em>{k.startsWith("flap") ? "°" : "kt"}</em>
      </div>
    </div>
  );

  return (
    <div className="mavis-confirm-overlay" onClick={onClose}>
      <form className="mavis-confirm-card sop-acdialog" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h3>{isNew ? "Add an aircraft" : `Edit ${form.name || editId}`}</h3>
        <p className="muted sop-small">
          {isNew
            ? "Once added, upload its SOP / POH to give it rules. MAVIS recognises it at the next lesson start when the sim's aircraft name matches one of its sim names."
            : "Changes apply from the next lesson start. The previous version is kept in MAVIS's profiles/aircraft/archive/ folder."}
        </p>

        <div className="sop-grid">
          <div className="sop-field sop-field--wide">
            <label htmlFor="ac-name">Name *</label>
            <input id="ac-name" value={form.name} required placeholder="e.g. Piper PA-28 Warrior (Prepar3D)"
              onChange={(e) => set({ name: e.target.value, ...(isNew && !idTouched ? { id: slug(e.target.value) } : {}) })} />
          </div>
          {isNew && (
            <>
              <div className="sop-field">
                <label htmlFor="ac-id">Id <span className="sop-field__hint">(file name, can't change later)</span></label>
                <input id="ac-id" value={form.id} pattern="[a-z0-9][a-z0-9_]*" placeholder="pa28_warrior"
                  onChange={(e) => { setIdTouched(true); set({ id: e.target.value.toLowerCase() }); }} />
              </div>
              <div className="sop-field">
                <label htmlFor="ac-copy">Start from <span className="sop-field__hint">(copies speeds, flaps, circuit settings)</span></label>
                <select id="ac-copy" value={form.copy_from} onChange={(e) => copyFrom(e.target.value)}>
                  <option value="">— blank —</option>
                  {meta.aircraft.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                </select>
              </div>
            </>
          )}
          <div className="sop-field sop-field--wide">
            <label htmlFor="ac-sim">Sim names * <span className="sop-field__hint">— part of the aircraft title / ATC model the sim reports, comma-separated, any case (e.g. PA-28, Warrior)</span></label>
            <input id="ac-sim" value={form.sim_match} required onChange={(e) => set({ sim_match: e.target.value })} />
          </div>
        </div>

        <h4 className="sop-acdialog__h">Speeds (KIAS) <span className="muted sop-small">* used by MAVIS's coaching and scoring in every circuit</span></h4>
        <div className="sop-grid">
          {meta.speed_fields.map((s) => num(s.id, s.label, s.required, form.v_speeds[s.id] ?? "", (v) => setSpeed(s.id, v)))}
        </div>

        <h4 className="sop-acdialog__h">Flaps</h4>
        <div className="sop-grid">
          <div className="sop-field">
            <label htmlFor="ac-detents">Settings (°) *</label>
            <input id="ac-detents" value={form.detents} required placeholder="0, 10, 20, 30"
              onChange={(e) => set({ detents: e.target.value })} />
          </div>
          {num("flaps_downwind", "On downwind", true, form.downwind, (v) => set({ downwind: v }))}
          {num("flaps_base", "On base", true, form.base, (v) => set({ base: v }))}
          {num("flaps_final", "On final", true, form.final, (v) => set({ final: v }))}
          <div className="sop-field">
            <label htmlFor="ac-style">Flap control</label>
            <select id="ac-style" value={form.control_style} onChange={(e) => set({ control_style: e.target.value })}>
              <option value="switch">Switch (up / down clicks)</option>
              <option value="notches">Lever with notches</option>
            </select>
          </div>
        </div>

        <div className="sop-grid">
          <div className="sop-field sop-field--wide">
            <label htmlFor="ac-facts">About this aircraft <span className="sop-field__hint">— what MAVIS can tell the trainee (optional)</span></label>
            <textarea id="ac-facts" rows={3} value={form.facts} onChange={(e) => set({ facts: e.target.value })}
              placeholder="Four-seat trainer, 160 hp. Vne 160 kt. Max takeoff weight 2,325 lb." />
          </div>
        </div>

        {err && <div className="sop-error">{err}</div>}
        <div className="mavis-confirm-btns">
          <button type="button" className="secondary" onClick={onClose}>Cancel</button>
          <button type="submit" disabled={busy}>{busy ? "Saving…" : isNew ? "Add aircraft" : "Save changes"}</button>
        </div>
      </form>
    </div>
  );
}
