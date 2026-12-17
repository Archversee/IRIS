// Focus goals (docs/SIGNOFF_QUEUE.md §5.4-5.5; backend app/focus.py, app/routers/focus.py): what
// the instructor wants the trainee to work on next, set when signing a flight off.
//   FocusLine    Review: the goals that applied to this flight, and how it went for each
//   FocusEditor  the Sign off box: open goals, and new ones for the next flights
//   FocusCard    Progress: "Your focus" -- open goals with their progress, and the achieved ones
import { useEffect, useState } from "react";
import { api } from "../../api/client.js";

const when = (iso) => (iso ? new Date(iso).toLocaleDateString([], { day: "numeric", month: "short" }) : "");

// a rule-linked goal's progress: met on N flights in a row of the 3 it takes
export function Progress3({ streak, needed }) {
  return (
    <span className="fg-dots" title={`Met on ${streak} flight${streak === 1 ? "" : "s"} in a row: ${needed} in a row achieves it`}>
      {Array.from({ length: needed }, (_, i) => <i key={i} className={i < streak ? "is-on" : ""} />)}
    </span>
  );
}

function outcomeText(g) {
  switch (g.outcome) {
    case "met": return <span className="fg-out is-good">met ✓</span>;
    case "broken": return <span className="fg-out is-bad">broken{g.breaches > 1 ? ` ${g.breaches}×` : ""}</span>;
    case "not_applicable": return <span className="fg-out">didn't come up</span>;
    case "came_back": return <span className="fg-out is-bad">achieved earlier, broken again{g.breaches > 1 ? ` ${g.breaches}×` : ""}</span>;
    case "came_back_reopened": return <span className="fg-out is-bad">broken again: reopened</span>;
    case "came_back_left_closed": return <span className="fg-out">broken again: left closed</span>;
    case "still_working": return <span className="fg-out">still working on it</span>;
    case "achieved": return <span className="fg-out is-good">achieved ✓</span>;
    default: return <span className="fg-out">{g.rule_title ? "" : "the instructor judges it"}</span>;
  }
}

// Review, top of the SOP rule checks pane: shown to the trainee and the instructor alike
export function FocusLine({ sessionId, refreshKey }) {
  const [goals, setGoals] = useState(null);
  useEffect(() => {
    let alive = true;
    api.sessionFocus(sessionId).then((d) => alive && setGoals(d.goals || [])).catch(() => alive && setGoals([]));
    return () => { alive = false; };
  }, [sessionId, refreshKey]);
  if (!goals?.length) return null;
  return (
    <div className="rc-focus fg-line">
      <h3>Focus from earlier flights</h3>
      <ul>
        {goals.map((g) => (
          <li key={g.id}>
            <span className="fg-text">{g.text}</span>
            {outcomeText(g)}
            {g.rule_title && g.status === "open" && <Progress3 streak={g.streak} needed={g.needed} />}
          </li>
        ))}
      </ul>
    </div>
  );
}

// the Sign off box: the trainee's open goals (close one by hand), and new ones to set with the
// sign-off -- picked from the rules broken in this flight, or typed in
export function FocusEditor({ traineeId, results, value, onChange }) {
  const [open, setOpen] = useState(null);
  const [text, setText] = useState("");
  const [rule, setRule] = useState("");
  const load = () => api.focusGoals({ trainee_id: traineeId }).then((d) => setOpen(d.open || [])).catch(() => setOpen([]));
  useEffect(() => { if (traineeId) load(); }, [traineeId]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!traineeId) return null;
  const broken = [...new Set((results || []).filter((r) => r.final_verdict === "fail").map((r) => r.title))];
  const add = () => {
    const t = text.trim() || rule;
    if (!t) return;
    onChange([...value, { text: t, rule_title: rule || null }]);
    setText(""); setRule("");
  };
  const close = async (g) => {
    await api.setFocusStatus(g.id, "closed").catch(() => {});
    load();
  };
  return (
    <div className="fg-editor">
      <div className="fg-editor__label">Focus for the next flights <span className="rc-muted">(optional)</span></div>
      {open?.length > 0 && (
        <ul className="fg-editor__open">
          {open.map((g) => (
            <li key={g.id}>
              <span className="fg-text">{g.text}</span>
              {g.rule_title && <Progress3 streak={g.streak} needed={g.needed} />}
              <button type="button" className="rc-linkbtn" onClick={() => close(g)} title="No longer needed: close it">close</button>
            </li>
          ))}
        </ul>
      )}
      {value.length > 0 && (
        <ul className="fg-editor__new">
          {value.map((g, i) => (
            <li key={i}>
              <span className="fg-new">new</span><span className="fg-text">{g.text}</span>
              {g.rule_title && <span className="rc-muted"> · checked from “{g.rule_title}”</span>}
              <button type="button" className="rc-linkbtn" onClick={() => onChange(value.filter((_, k) => k !== i))}>remove</button>
            </li>
          ))}
        </ul>
      )}
      {value.length < 3 && (
        <div className="fg-editor__add">
          <select value={rule} onChange={(e) => { setRule(e.target.value); if (!text) setText(""); }}
            title="Link it to a rule broken in this flight: it's then checked by itself on the next flights">
            <option value="">Typed in (no rule)</option>
            {broken.map((t) => <option key={t} value={t}>Rule: {t}</option>)}
          </select>
          <input value={text} onChange={(e) => setText(e.target.value)} maxLength={200}
            placeholder={rule ? `e.g. ${rule}` : "e.g. Smooth hands on the elevator"}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); add(); } }} />
          <button type="button" className="rc-btn" onClick={add} disabled={!text.trim() && !rule}>+ Add</button>
        </div>
      )}
      <div className="rc-muted fg-editor__hint">
        A goal linked to a rule closes by itself once it's met on 3 flights in a row; a typed one is asked about on each next flight.
      </div>
    </div>
  );
}

// Progress (trainee view): "Your focus"
export function FocusCard({ name, canEdit }) {
  const [d, setD] = useState(null);
  const load = () => api.focusGoals({ name }).then(setD).catch(() => setD(null));
  useEffect(() => { load(); }, [name]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!d || !(d.open.length || d.achieved.length)) return null;
  const set = async (g, status) => { await api.setFocusStatus(g.id, status).catch(() => {}); load(); };
  return (
    <div className="card fg-card" data-tour="pg-focus">
      <h3>{canEdit ? `${d.trainee?.name || name}'s focus` : "Your focus"}</h3>
      {d.open.length === 0 && <p className="muted">Nothing open right now.</p>}
      <ul className="fg-list">
        {d.open.map((g) => (
          <li key={g.id}>
            <div className="fg-row">
              <span className="fg-text">{g.text}</span>
              {g.rule_title && <Progress3 streak={g.streak} needed={g.needed} />}
              {canEdit && (
                <span className="fg-actions">
                  <button type="button" className="ghost" onClick={() => set(g, "achieved")}>Mark achieved</button>
                  <button type="button" className="ghost" onClick={() => set(g, "closed")}>Close</button>
                </span>
              )}
            </div>
            <div className="muted fg-meta">
              {g.rule_title
                ? (g.streak >= g.needed ? "" : `${g.streak ? `met on ${g.streak} flight${g.streak === 1 ? "" : "s"} in a row · ` : ""}${g.needed - g.streak} more to go`)
                : "your instructor checks it on each flight"}
              {g.set_by && ` · set by ${g.set_by}`} · {when(g.set_at)}
              {g.reopened > 0 && ` · reopened ${g.reopened}×`}
            </div>
          </li>
        ))}
      </ul>
      {d.achieved.length > 0 && (
        <>
          <h4 className="fg-sub">Achieved</h4>
          <ul className="fg-list fg-list--done">
            {d.achieved.map((g) => (
              <li key={g.id}>
                <span className="fg-done">✓</span> <span className="fg-text">{g.text}</span>
                <span className="muted fg-meta"> · {when(g.done_at)}</span>
                {canEdit && <button type="button" className="ghost fg-reopen" onClick={() => set(g, "open")}>Reopen</button>}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
