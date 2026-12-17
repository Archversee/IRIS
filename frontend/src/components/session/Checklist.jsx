// The sign-off checklist (docs/SIGNOFF_QUEUE.md §5.2, step 2): on Review opened from the
// Sign-off queue, the moments that need the instructor's answer before the flight can be
// signed off. Every item needs an answer ("Couldn't tell" counts); every answer is kept as
// a label (backend app/signoff.py, app/routers/signoff.py).
//
// Keys (not while typing): J / K next / previous item, 1-6 answer the current item,
// Space play / pause, Enter sign off (once everything is answered).
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client.js";
import IncidentView from "./IncidentView.jsx";
import { SUBMIT_EVENT } from "./queue.js";

const KIND = {
  data: "Data", focus: "Focus", rule_assess: "To assess", breach: "Breach", callout: "Callout", debrief: "Debrief",
};
const VALUE = {
  pass: "Met", fail: "Not met", not_applicable: "Didn't apply",
  agree: "Agree, a real breach", not_breach: "Not a breach",
  useful: "Useful", too_late: "Too late", too_early: "Too early", wrong: "Wrong", too_much: "Too much", unsure: "Couldn't tell",
  helpful: "Helpful", not_helpful: "Not helpful", noted: "Noted",
  still_working: "Still working on it", achieved: "Achieved", reopen: "Reopen", leave_closed: "Leave closed",
};
const FOCUS_OUT = {
  met: "met ✓", broken: "broken", not_applicable: "didn't come up in this flight",
};
const BREACH_REASON = { sim_glitch: "Sim glitch", asked_for_it: "I asked for it", limit_too_tight: "Limit too tight", other: "Other" };
const CALLOUT_WHY = {
  ignored: "no response", late: "the rule broke anyway", burst: "3+ callouts within 30 s", cut: "cut off by another line",
  random: "picked at random", few: "",
};
// picking an item (a click, J / K) plays it from 5 s before; its Play buttons from 5 or 10 s before.
// From the queue that goes through onPlayItem (useGuidedReplay.js: 4x up to the item, normal speed
// through it, a pause for the answer)
const JUMP_BEFORE_S = 5;
const PLAY_FROM_S = [5, 10];
// clicking a checklist button mustn't take the keyboard focus, so J / K / 1-6 / Space / Enter
// keep working after a mouse click (Tab + Enter on a button still works as usual)
const keepFocus = (e) => e.preventDefault();


function mmss(s) {
  if (s == null || !isFinite(s)) return "";
  const t = Math.max(0, Math.round(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

function titleOf(it) {
  const c = it.context || {};
  if (it.kind === "breach") return c.title || "Broken rule";
  if (it.kind === "rule_assess") return c.title || "Rule";
  if (it.kind === "callout") return `“${c.message || c.label || c.code}”`;
  if (it.kind === "debrief") return "The AI debrief";
  if (it.kind === "data") return c.text;
  if (it.kind === "focus") return c.title;
  return c.title || c.text || "";
}

// popoutWin: Review's dock popped out to its own window (DockPopout.jsx): the keys work there too.
// onItems: the items, every time they change (the guided replay and its strip use them).
// focusId: the guided replay reached this item: make it the current one (the video's already there).
// onAnswered: an item was rated (the replay moves on from it).
// replaying: stopping at items is driving the video (playing, or paused for this answer):
// moving on to the next item after an answer doesn't move it.
export default function Checklist({ sessionId, flightStartMs, seekTo, playFrom, onTogglePlay, onLeft, onRulesChanged,
  popoutWin = null, onItems, focusId = null, replaying = false, onPlayItem = null, onAnswered = null }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [cur, setCur] = useState(0);
  const [busy, setBusy] = useState(false);
  const [reason, setReason] = useState(null);           // breach: optional reason for "not a breach"
  const [incident, setIncident] = useState(null);       // {resultId, index}: the ±30 s view
  const shownAt = useRef(Date.now());                    // when the current item came up (seconds_open)
  const listRef = useRef(null);
  const toT = useCallback((epoch) => (flightStartMs ? epoch - flightStartMs / 1000 : 0), [flightStartMs]);

  const load = useCallback(async () => {
    try {
      const d = await api.signoffItems(sessionId);
      setData(d);
      setErr("");
      onLeft?.(d.left);
      // start on the first item still to answer
      const first = d.items.findIndex((i) => i.required && i.answer == null);
      setCur(first >= 0 ? first : 0);
    } catch (e) {
      setErr(e.detail || e.message);
      onLeft?.(null);
    }
  }, [sessionId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (data) onItems?.(data.items); }, [data]); // eslint-disable-line react-hooks/exhaustive-deps

  const items = data?.items || [];
  const item = items[cur];

  const select = useCallback((i, { play = false, seek = true } = {}) => {
    const it = items[i];
    if (!it) return;
    setCur(i);
    setReason(null);
    shownAt.current = Date.now();
    if (seek && it.t != null && flightStartMs) {
      const at = Math.max(0, toT(it.t) - JUMP_BEFORE_S);
      if (play && onPlayItem) onPlayItem(it, JUMP_BEFORE_S);
      else if (play) playFrom(at);
      else seekTo(at);
    }
    listRef.current?.querySelector(`[data-item="${it.id}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [items, flightStartMs, toT, seekTo, playFrom, onPlayItem]);

  useEffect(() => {
    if (focusId == null) return;
    const i = items.findIndex((x) => x.id === focusId);
    if (i >= 0 && i !== cur) select(i, { seek: false });
  }, [focusId]); // eslint-disable-line react-hooks/exhaustive-deps

  const answer = useCallback(async (it, value) => {
    if (busy || !it) return;
    setBusy(true);
    try {
      const r = await api.answerItem(it.id, {
        value, reason: value === "not_breach" ? reason : null,
        seconds_open: Math.round((Date.now() - shownAt.current) / 100) / 10,
      });
      const next = items.map((x) => (x.id === it.id ? r.item : x));
      setData((d) => ({ ...d, items: next, left: r.left, answered: r.answered }));
      onAnswered?.(it);          // the replay moves on from it too (useGuidedReplay.js)
      onLeft?.(r.left);
      if (r.rules_changed) onRulesChanged?.();
      // on to the next item still to answer (after this one, then from the top)
      const i = next.findIndex((x, k) => k > cur && x.required && x.answer == null);
      const j = i >= 0 ? i : next.findIndex((x) => x.required && x.answer == null);
      if (j >= 0) select(j, { seek: !replaying });
      setErr("");
    } catch (e) {
      setErr(e.detail || e.message);
    } finally {
      setBusy(false);
    }
  }, [busy, items, cur, reason, select, onLeft, onRulesChanged, replaying, onAnswered]);

  // keyboard
  useEffect(() => {
    const onKey = (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey || incident) return;
      const tag = (e.target?.tagName || "").toLowerCase();
      if (["input", "textarea", "select"].includes(tag) || e.target?.isContentEditable) return;
      if (e.key === "j" || e.key === "J") { e.preventDefault(); select(Math.min(items.length - 1, cur + 1), { play: true }); }
      else if (e.key === "k" || e.key === "K") { e.preventDefault(); select(Math.max(0, cur - 1), { play: true }); }
      else if (e.key === " ") { e.preventDefault(); onTogglePlay?.(); }
      else if (e.key === "Enter" && tag !== "button") { e.preventDefault(); window.dispatchEvent(new Event(SUBMIT_EVENT)); }
      else if (/^[1-6]$/.test(e.key) && item) {
        const v = item.answers[Number(e.key) - 1];
        if (v) { e.preventDefault(); answer(item, v); }
      }
    };
    // the checklist can be on this page or in the popped-out dock window: listen in both
    const wins = [window, popoutWin].filter((w, k, all) => w && !w.closed && all.indexOf(w) === k);
    wins.forEach((w) => w.addEventListener("keydown", onKey));
    return () => wins.forEach((w) => { try { w.removeEventListener("keydown", onKey); } catch { /* closed */ } });
  }, [items, cur, item, select, answer, onTogglePlay, incident, popoutWin]);

  // its own pane in Review's docked column, under the SOP rule checks; the title stays put while it scrolls
  const head = (count) => (
    <div className="rc-head"><h2>Checklist</h2><span className="spacer" />{count}</div>
  );
  if (err && !data) return <section className="rc-pane cl">{head()}<div className="rc-err">{err}</div></section>;
  if (!data) return <section className="rc-pane cl">{head()}<div className="rc-muted">Loading…</div></section>;
  if (!data.evaluation_id) {
    return (
      <section className="rc-pane cl">
        {head()}
        <div className="rc-muted">The checklist is made once the flight has been checked against its rules.</div>
      </section>
    );
  }

  return (
    <section className="rc-pane cl" aria-label="Sign-off checklist">
      {incident && (
        <IncidentView resultId={incident.resultId} index={incident.index} onClose={() => setIncident(null)}
          onWatch={(epoch) => playFrom(Math.max(0, toT(epoch)))} />
      )}
      {head(
        <span className={"cl-count" + (data.left ? "" : " is-done")}>
          {data.left ? `${data.answered} of ${data.total} answered` : `All ${data.total} answered ✓`}
        </span>,
      )}
      <div className="rc-muted cl-keys">J / K next / previous · 1–6 answer · Space play / pause · Enter sign off</div>
      {err && <div className="rc-err">{err}</div>}
      {items.length === 0 && <div className="rc-muted">Nothing needs an answer in this flight.</div>}
      <ol className="cl-list" ref={listRef}>
        {items.map((it, i) => (
          <li key={it.id} data-item={it.id}
            className={"cl-item is-" + it.kind + (i === cur ? " is-cur" : "") + (it.answer != null ? " is-answered" : "")}>
            <button type="button" onMouseDown={keepFocus} className="cl-item__head" onClick={() => select(i, { play: true })} aria-expanded={i === cur}>
              <span className={"cl-kind is-" + it.kind + (it.reason === "near_miss" ? " is-near" : "")
                + (it.kind === "focus" && !it.required ? " is-info" : "")}>
                {it.kind === "breach" && it.reason === "near_miss" ? "Near miss" : KIND[it.kind]}
              </span>
              {it.t != null && <span className="cl-time">{mmss(toT(it.t))}</span>}
              <span className="cl-item__title">{titleOf(it)}</span>
              {it.answer != null && <span className="cl-answer">{VALUE[it.answer] || it.answer}</span>}
              {it.kind === "focus" && it.reason === "rule" && (
                <span className={"cl-answer" + (it.context?.outcome === "broken" ? " is-bad" : "")}>
                  {FOCUS_OUT[it.context?.outcome] || ""}</span>
              )}
            </button>
            {i === cur && (
              <div className="cl-item__body">
                <Detail it={it} toT={toT} />
                <div className="cl-tools">
                  {it.t != null && (
                    <span className="cl-play">
                      ▶ Play from
                      {PLAY_FROM_S.map((s) => (
                        <button type="button" key={s} onMouseDown={keepFocus} className="rc-linkbtn"
                          onClick={() => (onPlayItem ? onPlayItem(it, s) : playFrom(Math.max(0, toT(it.t) - s)))}>
                          {s} s before</button>
                      ))}
                    </span>
                  )}
                  {it.kind === "breach" && it.rule_result_id != null && (
                    <button type="button" onMouseDown={keepFocus} className="rc-linkbtn"
                      onClick={() => setIncident({ resultId: it.rule_result_id, index: it.violation_idx })}>
                      Analyse ±30 s
                    </button>
                  )}
                </div>
                {it.kind === "breach" && (
                  <div className="cl-reasons" role="group" aria-label="Why it isn't a breach (optional)">
                    <span className="rc-muted">If not a breach, why:</span>
                    {Object.entries(BREACH_REASON).map(([k, label]) => (
                      <button type="button" onMouseDown={keepFocus} key={k} className={"cl-chip" + (reason === k ? " is-on" : "")}
                        onClick={() => setReason((r) => (r === k ? null : k))}>{label}</button>
                    ))}
                  </div>
                )}
                <div className="cl-answers">
                  {it.answers.map((v, k) => (
                    <button type="button" onMouseDown={keepFocus} key={v} disabled={busy}
                      className={"cl-ans" + (it.answer === v ? " is-on" : "") + (v === "unsure" ? " is-unsure" : "")}
                      onClick={() => answer(it, v)}>
                      <kbd>{k + 1}</kbd>{VALUE[v] || v}
                    </button>
                  ))}
                </div>
                {it.answer_reason && <div className="rc-muted">Reason: {BREACH_REASON[it.answer_reason] || it.answer_reason}</div>}
                {it.answer_note && <div className="rc-muted">{it.answer_note}</div>}
              </div>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

// How a callout was actually said (backend app/voice.py, app/signoff.py voice_of): when it was
// first heard and how much later the other devices played it; cut off, after how long, by what.
function VoiceLine({ v, toT }) {
  if (!v) return <div className="rc-muted">No recording of MAVIS's voice for this flight: timed from the transcript.</div>;
  if (v.status === "not_said") {
    return <div className="cl-near">Never heard: cut off before it started{v.cut_by_label ? ` by “${v.cut_by_label}”` : ""}.</div>;
  }
  const devs = Object.entries(v.devices || {}).sort((a, b) => a[1] - b[1]);
  const later = devs.slice(1).map(([d, t]) => `${d.split("-")[0]} ${(t - devs[0][1]).toFixed(1)} s later`);
  return (
    <>
      <div>Heard at {mmss(toT(v.heard_t))}{devs.length ? ` on the ${devs[0][0].split("-")[0]}` : ""}
        {later.length > 0 && <span className="rc-muted"> ({later.join(", ")})</span>}</div>
      {v.status === "cut" && (
        <div className="cl-near">Cut off after {v.played_s} s of {v.dur_s} s{v.cut_by_label ? ` by “${v.cut_by_label}”` : ""}.</div>
      )}
    </>
  );
}

function Detail({ it, toT }) {
  const c = it.context || {};
  if (it.kind === "focus") {
    if (it.reason === "rule") {
      return (
        <div className="cl-detail">
          <div>Set earlier, checked from “{c.rule_title}”: this flight {c.outcome === "broken" && c.breaches > 1
            ? `broken ${c.breaches}×` : FOCUS_OUT[c.outcome] || c.outcome}.</div>
          <div className="rc-muted">Met on {c.streak} of {c.needed} flights in a row so far (counted at sign-off). Nothing to answer.</div>
        </div>
      );
    }
    if (it.reason === "came_back") {
      return (
        <div className="cl-detail">
          <div className="cl-near">Achieved{c.done_at ? ` on ${new Date(c.done_at).toLocaleDateString()}` : ""}, but “{c.rule_title}” was
            broken again in this flight{c.breaches > 1 ? ` (${c.breaches}×)` : ""}.</div>
          <div className="rc-muted">Reopen it: the trainee sees it in their focus again, counting from this flight.</div>
        </div>
      );
    }
    return <div className="cl-detail"><div>A goal set earlier: how is it going in this flight?</div></div>;
  }
  if (it.kind === "breach") {
    return (
      <div className="cl-detail">
        <div>{c.requirement && <>Rule: {c.requirement} · </>}worst {c.peak_text || "–"}
          {c.dur_s != null && <> · out for {Math.round(c.dur_s)} s</>}{c.phase && <> · {String(c.phase).toLowerCase().replace(/_/g, " ")}</>}</div>
        {c.near_miss && c.tolerance != null && (
          <div className="cl-near">Near miss: {c.past} past the limit, within 10 % of the {c.tolerance} tolerance.
            The automatic verdict is most likely to be wrong here.</div>
        )}
        {c.of > 1 && <div className="rc-muted">One of {c.of} times this rule was broken. All of them “not a breach” makes the rule met.</div>}
      </div>
    );
  }
  if (it.kind === "rule_assess") {
    return (
      <div className="cl-detail">
        {c.requirement && <div>Rule: {c.requirement}</div>}
        <div className="rc-muted">{c.not_tested || c.summary || "The flight data couldn't settle this one."}</div>
      </div>
    );
  }
  if (it.kind === "callout") {
    const why = (it.reason || "").split(",").map((r) => CALLOUT_WHY[r]).filter(Boolean);
    return (
      <div className="cl-detail">
        <VoiceLine v={c.voice} toT={toT} />
        <div>
          Response: {c.reaction_s != null ? `a control input after ${c.reaction_s} s` : "no control input within 10 s"}
          {" · "}fixed it: {c.helped == null ? "can't tell" : c.helped ? "yes, within 15 s" : "no"}
        </div>
        {c.breach_followed && <div className="cl-near">“{c.breach_followed}” was broken soon after.</div>}
        {why.length > 0 && <div className="rc-muted">Asked because: {why.join(" · ")}</div>}
      </div>
    );
  }
  if (it.kind === "debrief") {
    return (
      <div className="cl-detail">
        {c.unsupported_numbers?.length
          ? <div className="cl-near">Numbers it couldn't back up: {c.unsupported_numbers.join(", ")}</div>
          : <div className="rc-muted">Not rated yet.</div>}
        <div className="rc-muted">Read it in the Debrief panel; edit it there if needed.</div>
      </div>
    );
  }
  return null;
}
