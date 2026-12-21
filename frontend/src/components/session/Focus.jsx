// Focus goals (docs/SIGNOFF_QUEUE.md §5.4-5.5; backend app/focus.py, app/routers/focus.py): what
// the instructor wants the trainee to work on next, set when signing a flight off.
//   FocusLine    Review: the goals that applied to this flight, and how it went for each
//   FocusEditor  the Sign off box: open goals, and new ones for the next flights
//   FocusCard    Progress: "Your focus" -- open goals with their progress, and the achieved ones
import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client.js";

const when = (iso) => (iso ? new Date(iso).toLocaleDateString([], { day: "numeric", month: "short" }) : "");

// a rule-linked goal's progress: met on N flights in a row of the 3 it takes
export function Progress3({ streak, needed, label = false }) {
  const n = Math.min(streak, needed);
  return (
    <span className="fg-dots" title={`Met on ${streak} flight${streak === 1 ? "" : "s"} in a row: ${needed} in a row achieves it`}>
      {Array.from({ length: needed }, (_, i) => <i key={i} className={i < n ? "is-on" : ""} />)}
      {label && <b>{n}/{needed}</b>}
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
    <div className="fg-line">
      <div className="fg-line__head">🎯 Focus from earlier flights</div>
      <ul>
        {goals.map((g) => (
          <li key={g.id} className={"fg-line__item is-" + (g.outcome || "none")}>
            <span className="fg-text">{g.text}</span>
            {outcomeText(g)}
            {g.rule_title && g.status === "open" && <Progress3 streak={g.streak} needed={g.needed} />}
          </li>
        ))}
      </ul>
    </div>
  );
}

// a rule's title for matching: case, spacing and a trailing full stop don't matter (the aircraft
// SOP and the training handbook can word the same rule slightly differently; app/focus.py title_key)
export const titleKey = (t) => (t || "").split(/\s+/).filter(Boolean).join(" ").replace(/\.$/, "").toLowerCase();

// why a broken rule is suggested (app/focus.py rank_suggestions), in a few words (its tag says which kind)
function why(c) {
  if (c.reason === "came_back") {
    const was = c.goal?.status === "closed" ? "closed" : "achieved";
    return `${was}${c.goal?.done_at ? ` ${when(c.goal.done_at)}` : ""}, broken again ${c.times}× here · keeping it reopens that goal`;
  }
  if (c.reason === "keeps_happening") return `broken on ${c.flights_broken} of the last ${c.of_flights} flights · ${c.times}× here`;
  return `broken ${c.times}× here`;
}
const REASON_TAG = { came_back: "came back", keeps_happening: "keeps happening" };
const entryOf = (c, suggested = false) => ({
  text: c.text, rule_title: c.title, reason: c.reason, why: why(c), suggested,
  reopen_goal_id: c.reason === "came_back" ? c.goal?.id : null,
});

// The Sign off box: the new goals to set with the sign-off, and the ones the trainee is already
// working on (each can be closed). Pre-filled with the top suggestions (backend app/focus.py
// suggest: a goal that came back, then a rule that keeps being broken, then the most broken); the
// instructor removes them, adds another broken rule (same order, with why), or types one in.
export function FocusEditor({ sessionId, traineeId, value, onChange, signedOff }) {
  const [open, setOpen] = useState(null);
  const [sugg, setSugg] = useState(null);
  const [text, setText] = useState("");
  const prefilled = useRef(false);
  const load = () => {
    api.focusGoals({ trainee_id: traineeId }).then((d) => setOpen(d.open || [])).catch(() => setOpen([]));
    api.focusSuggest(sessionId).then((d) => setSugg(d.suggestions || [])).catch(() => setSugg([]));
  };
  useEffect(() => { if (traineeId) load(); }, [traineeId, sessionId]); // eslint-disable-line react-hooks/exhaustive-deps

  const covered = new Set([...(open || []), ...value].map((g) => titleKey(g.rule_title)).filter(Boolean));
  const free = (sugg || []).filter((c) => !covered.has(titleKey(c.title)));

  // pre-fill once, when the suggestions are in (not when a flight is signed off again)
  useEffect(() => {
    if (prefilled.current || sugg == null || signedOff) return;
    prefilled.current = true;
    const pick = sugg.filter((c) => c.suggested).map((c) => entryOf(c, true));
    if (pick.length && !value.length) onChange(pick);
  }, [sugg, signedOff]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!traineeId) return null;
  const addRule = (k) => {
    const c = free.find((x) => titleKey(x.title) === k);
    if (c) onChange([...value, entryOf(c)]);
  };
  const addText = () => {
    const t = text.trim();
    if (!t) return;
    onChange([...value, { text: t, rule_title: null }]);
    setText("");
  };
  const close = async (g) => { await api.setFocusStatus(g.id, "closed").catch(() => {}); load(); };
  const full = value.length >= 3;

  return (
    <div className="fg-editor">
      <div className="fg-editor__head">
        <span className="fg-editor__label">🎯 Focus for the next flights</span>
        <span className="rc-muted">optional · up to 3 new</span>
      </div>

      {value.length > 0 && (
        <ul className="fg-goals">
          {value.map((g, i) => (
            <li key={`${g.text}-${i}`} className={"fg-goal" + (g.rule_title ? " is-rule" : " is-typed")
              + (g.reason ? ` is-${g.reason}` : "")}>
              <span className="fg-goal__icon" aria-hidden>{g.reason === "came_back" ? "↩" : g.rule_title ? "📏" : "✍"}</span>
              <span className="fg-goal__body">
                <span className="fg-text">{g.text}</span>
                <span className="fg-goal__sub">
                  {REASON_TAG[g.reason] && <span className={`fg-tag is-${g.reason}`}>{REASON_TAG[g.reason]}</span>}
                  {g.suggested && <span className="fg-tag">suggested</span>}
                  <span>{g.rule_title ? (g.why || "checked by itself from this rule") : "asked about on each next flight"}</span>
                </span>
              </span>
              <button type="button" className="fg-x" title="Don't set this goal"
                onClick={() => onChange(value.filter((_, k) => k !== i))}>✕</button>
            </li>
          ))}
        </ul>
      )}

      {!full && (
        <div className="fg-add">
          {free.length > 0 && (
            <select value="" onChange={(e) => addRule(e.target.value)} title="Add a goal followed from a rule broken in this flight">
              <option value="">＋ Add a broken rule…</option>
              {free.map((c) => (
                <option key={titleKey(c.title)} value={titleKey(c.title)}>
                  {c.title} · {c.reason === "came_back" ? "came back" : c.reason === "keeps_happening"
                    ? `${c.flights_broken} of the last ${c.of_flights} flights` : `broken ${c.times}×`}
                </option>
              ))}
            </select>
          )}
          <div className="fg-add__text">
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={200}
              placeholder="…or type a goal, e.g. Smooth hands on the elevator"
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addText(); } }} />
            <button type="button" className="rc-btn" onClick={addText} disabled={!text.trim()}>Add</button>
          </div>
        </div>
      )}

      {open?.length > 0 && (
        <div className="fg-open">
          <div className="fg-open__label">Already working on</div>
          <ul>
            {open.map((g) => (
              <li key={g.id}>
                <span className="fg-text">{g.text}</span>
                {g.rule_title && <Progress3 streak={g.streak} needed={g.needed} />}
                <button type="button" className="rc-linkbtn fg-open__close" onClick={() => close(g)}
                  title="No longer needed: close it">close</button>
              </li>
            ))}
          </ul>
        </div>
      )}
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
      <h3>🎯 {canEdit ? `${d.trainee?.name || name}'s focus` : "Your focus"}</h3>
      {d.open.length === 0 && <p className="muted">Nothing open right now.</p>}
      <ul className="fg-list">
        {d.open.map((g) => (
          <li key={g.id} className={"fg-card__goal" + (g.rule_title ? " is-rule" : " is-typed")}>
            <div className="fg-row">
              <span className="fg-goal__icon" aria-hidden>{g.rule_title ? "📏" : "✍"}</span>
              <span className="fg-text">{g.text}</span>
              {g.rule_title && <Progress3 streak={g.streak} needed={g.needed} label />}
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
