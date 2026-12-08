// Instructor's edit of AI-written text (the flight debrief, a broken-rule note).
// Save stores it on the backend in place of the model's text; the trainee then sees the edit.
import { useState } from "react";

export default function EditText({ initial, rows = 6, hint, onSave, onCancel }) {
  const [text, setText] = useState(initial || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  async function save() {
    if (!text.trim()) { setErr("It can't be empty."); return; }
    setBusy(true); setErr("");
    try { await onSave(text); }
    catch (e) { setErr(e.detail || e.message || String(e)); setBusy(false); }
  }

  return (
    <div className="db-edit">
      {hint && <div className="rc-muted">{hint}</div>}
      <textarea rows={rows} value={text} disabled={busy} autoFocus
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } }} />
      {err && <div className="rc-err">{err}</div>}
      <div className="rc-row">
        <button className="rc-btn primary" disabled={busy} onClick={save}>{busy ? "Saving…" : "Save"}</button>
        <button className="rc-btn" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}
