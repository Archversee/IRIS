import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../../api/client.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import IncidentView from "./IncidentView.jsx";
import { sopApi } from "../../sop/sopApi.js";
import { QUEUE_DONE_URL, SUBMIT_EVENT, reviewUrl } from "./queue.js";
import { FocusEditor, FocusLine } from "./Focus.jsx";

// SOP / handbook rule checks of one session (MAVIS sop/evaluate.py, stored by
// sop/results.py; instructor verdicts via backend/app/routers/rule_results.py).
// Instructors see every rule, mark each rule Met / Not met with one click, and sign the results off (which takes them back to Sessions for
// the next flight). Trainees see what to work on first, and whether their
// instructor has reviewed it yet. No strictness or re-check controls here
// (MAVIS checks every flight itself), and rules that didn't apply aren't listed.

const VERDICT = {
  fail: { label: "Not met", cls: "fail" },
  pass: { label: "Met", cls: "pass" },
  instructor: { label: "Instructor to assess", cls: "assess" },
  not_applicable: { label: "Didn't apply", cls: "na" },
  insufficient_data: { label: "No data", cls: "na" },
  not_evaluated: { label: "Not checked yet", cls: "na" },
};
// why a rule on the flight's list has no Met / Not met / To assess (shown under the tiles)
const UNJUDGED = {
  not_applicable: "Didn't apply",
  insufficient_data: "No data",
  not_evaluated: "Not checked yet",
};
const SEVERITY_ORDER = { warning: 0, caution: 1, advisory: 2 };
const GROUPS = [
  { key: "fail", title: "Not met" },
  { key: "instructor", title: "For the instructor to assess" },
  { key: "pass", title: "Met" },
  { key: "other", title: "Didn't apply / no data" },
];
// the count tiles, which are also the tabs ("didn't apply / no data" isn't listed)
const TALLY = [
  { key: "fail", label: "broken", title: "Broken" },
  { key: "pass", label: "met", title: "Met" },
  { key: "instructor", label: "to assess", title: "Left for the instructor to assess" },
];
// "Not tested – flaps never extended" etc.: a conditional rule (a flap speed, say) whose
// condition never held in this flight. MAVIS stores the label in metrics.not_tested;
// flights checked before that are recognised by their summary.
function notTestedLabel(r, computed = false) {
  const v = computed ? r.verdict : r.final_verdict;
  if (v !== "not_applicable" || (!computed && r.instructor_verdict)) return null;
  if (r.metrics?.not_tested) return r.metrics.not_tested;
  if (/condition \(.*\) never held/.test(r.summary || "")) {
    return /flap angle/i.test(r.summary) ? "Not tested – flap condition never met" : "Not tested – condition never met";
  }
  return null;
}
// What the flight data said about the rule, in words (before any instructor verdict).
const computedLabel = (r) => notTestedLabel(r, true) || VERDICT[r.verdict]?.label;
// rules under To assess that can't be measured at all (radio calls, checklists...)
const nUnmeasurableOf = (g) => g.instructor.filter((r) => r.final_verdict === "instructor").length;
// The flight couldn't settle these on its own (no data, or not tested), so they go to
// "To assess" -- under their own label -- for the instructor to mark Met / Not met.
// Rules whose phase was never flown still just "didn't apply".
const groupOf = (r) => {
  const v = r.final_verdict;
  if (v === "fail" || v === "pass" || v === "instructor") return v;
  return v === "insufficient_data" || notTestedLabel(r) ? "instructor" : "other";
};

export function RuleChecksChip({ evaluation, missing, onClick }) {
  if (missing) return <button className="rc-chip" onClick={onClick}>SOP checks: not run</button>;
  if (!evaluation) return null;
  const b = { ...(evaluation.summary?.by_verdict || {}) };
  if (evaluation.results) {          // count "no data" / "not tested" rules as to assess, like the panel
    b.instructor = evaluation.results.filter((r) => groupOf(r) === "instructor").length;
  }
  if (!evaluation.summary?.total || !(b.pass || b.fail || b.instructor)) {
    return (
      <button className="rc-chip has-warn" onClick={onClick} title="Open to see why">
        SOP: {evaluation.summary?.total ? "nothing could be judged" : "no rules checked"}
      </button>
    );
  }
  return (
    <button className={"rc-chip" + (b.fail ? " has-fail" : "")} onClick={onClick}
      title="SOP / handbook rule checks of this flight">
      SOP <span className="ok">{b.pass || 0} ✓</span>
      <span className="bad">{b.fail || 0} ✗</span>
      {b.instructor ? <span className="todo">{b.instructor} ?</span> : null}
      {evaluation.signed_off_at ? <span className="signed">signed off</span> : null}
    </button>
  );
}

// queueOpenedAt: set when the flight was opened from the Sign-off queue (Review ?queue=1):
// when it was opened (ms). Signing off then opens the next waiting flight, and the
// flight is checked against its rules by itself if it hasn't been yet.
// checklistLeft: in the queue, checklist items still to answer -- signing off waits for 0.
// seenShare / flushSeen: in the queue, how much of the flight has been shown (useSeenTracker.js);
// what's been shown is sent before signing off, so the saved share is up to date.
function RuleChecksPanel({ sessionId, evaluation, missing, reload, seekTo, playFrom, flightStartMs, queueOpenedAt = null,
  checklistLeft = null, seenShare = null, flushSeen = null, traineeId = null }) {
  const { user } = useAuth() || {};
  const nav = useNavigate();
  const isInstructor = user && (user.role === "instructor" || user.role === "admin");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [comment, setComment] = useState("");
  const [focus, setFocus] = useState([]);      // new focus goals, set with the sign-off (Focus.jsx)

  useEffect(() => {
    setComment(evaluation?.instructor_comment || "");
  }, [evaluation?.id, evaluation?.instructor_comment]);

  const inQueue = queueOpenedAt != null;
  // Signing off finishes this flight's review. From the Sign-off queue: straight on to the
  // next waiting flight (or back to the queue when none is left); otherwise back to Sessions.
  const signOff = async () => {
    setBusy("Signing…"); setErr("");
    try {
      await flushSeen?.();
      await api.signOffRules(sessionId, {
        signed_off: true, comment, via: inQueue ? "queue" : "review", focus,
        review_seconds: inQueue ? Math.round((Date.now() - queueOpenedAt) / 1000) : null,
      });
      await goOn();
    } catch (e) {
      setErr(e.detail || e.message || String(e));
      setBusy("");
    }
  };
  const blocked = inQueue && !!checklistLeft;
  // Enter in the checklist signs off (Checklist.jsx), once everything is answered
  const signOffRef = useRef(null);
  signOffRef.current = () => { if (evaluation && !blocked && !busy) signOff(); };
  useEffect(() => {
    if (!inQueue) return undefined;
    const go = () => signOffRef.current?.();
    window.addEventListener(SUBMIT_EVENT, go);
    return () => window.removeEventListener(SUBMIT_EVENT, go);
  }, [inQueue]);
  const goOn = async () => {
    if (!inQueue) { nav("/sessions"); return; }
    const { next } = await api.signoffNext(sessionId).catch(() => ({ next: null }));
    nav(next ? reviewUrl(next.id) : QUEUE_DONE_URL);
  };

  // Not checked against its rules yet: ask MAVIS to check it (the queue does it by itself, once)
  const [checking, setChecking] = useState("");
  const autoChecked = useRef(false);
  const runCheck = async () => {
    setChecking("Checking…"); setErr("");
    try {
      await sopApi.evaluate(sessionId, {});
      setChecking("");
      await reload();
    } catch (e) {
      setChecking("");
      setErr(`Couldn't check this flight: ${e.message || e}`);
    }
  };
  useEffect(() => {
    if (inQueue && missing && !evaluation && isInstructor && !autoChecked.current) {
      autoChecked.current = true;
      runCheck();
    }
  }, [inQueue, missing, evaluation, isInstructor]); // eslint-disable-line react-hooks/exhaustive-deps

  const toT = (epoch) => (flightStartMs ? epoch - flightStartMs / 1000 : 0);
  const [incident, setIncident] = useState(null);     // {resultId, index}: the ±30 s view
  const results = evaluation?.results || [];
  const grouped = useMemo(() => {
    const g = { fail: [], instructor: [], pass: [], other: [] };
    for (const r of results) g[groupOf(r)].push(r);
    // most serious first, then the rule broken most often
    g.fail.sort((a, b) => ((SEVERITY_ORDER[a.severity] ?? 3) - (SEVERITY_ORDER[b.severity] ?? 3))
      || ((b.violations || []).length - (a.violations || []).length));
    return g;
  }, [results]);
  const timesBroken = grouped.fail.reduce((n, r) => n + (r.violations || []).length, 0);
  // The count tiles double as tabs: the broken rules by default, and a click
  // on Met / To assess / Didn't apply lists those instead (again: back to broken).
  const [view, setView] = useState("fail");
  const [showUnjudged, setShowUnjudged] = useState(false);
  const pick = (key) => setView((cur) => (cur === key && key !== "fail" ? "fail" : key));
  const ruleRow = (r) => (
    <RuleRow key={r.id} r={r} isInstructor={isInstructor} toT={toT}
      watch={(epoch) => playFrom(Math.max(0, toT(epoch)))} onSaved={reload}
      onAnalyse={(index) => {          // the video jumps there too, a few seconds early
        const v = r.violations?.[index];
        if (v?.t0 != null) seekTo(Math.max(0, toT(v.t0) - 5));
        setIncident({ resultId: r.id, index });
      }} />
  );

  return (
    <>
    {incident && (
      <IncidentView resultId={incident.resultId} index={incident.index} onClose={() => setIncident(null)}
        onWatch={(epoch) => playFrom(Math.max(0, toT(epoch)))} />
    )}
    <div className="rc-pane" role="region" aria-label="SOP rule checks">
      <div className="rc-head">
        <h2>SOP rule checks</h2>
      </div>
      <FocusLine sessionId={sessionId} refreshKey={`${evaluation?.signed_off_at}|${results.map((r) => r.final_verdict).join("")}`} />

      {missing && !evaluation && (
        <div className="rc-empty">
          This flight hasn't been checked against its rules yet.
          <div className="rc-muted">The results show here once MAVIS has checked it.</div>
          {isInstructor && (
            <button className="rc-btn" style={{ marginTop: 8 }} disabled={!!checking} onClick={runCheck}
              title="Ask MAVIS to check this flight against its SOP rules (MAVIS must be running)">
              {checking || "Run check"}
            </button>
          )}
        </div>
      )}

      {evaluation && (
        <div className="rc-meta">
          <div className="rc-muted">
            {evaluation.source === "live" ? "Checked live during the flight" : "Checked from the recorded flight"}
            {" · "}{new Date(evaluation.created_at).toLocaleString()}
            {evaluation.aircraft_profile ? ` · ${evaluation.aircraft_profile}` : ""}
            {evaluation.n_evaluations > 1 ? ` · check ${evaluation.n_evaluations}` : ""}
          </div>
          {evaluation.signed_off_at ? (
            <div className="rc-signed">
              Reviewed by {evaluation.signed_off_by} · {new Date(evaluation.signed_off_at).toLocaleString()}
              {evaluation.instructor_comment && <div className="rc-comment">“{evaluation.instructor_comment}”</div>}
            </div>
          ) : (
            <div className="rc-provisional">
              {isInstructor ? "Not signed off yet." : "Provisional: your instructor hasn't reviewed these results yet."}
            </div>
          )}
        </div>
      )}

      {evaluation?.aircraft_note && <div className="rc-why">{evaluation.aircraft_note}</div>}
      {evaluation && results.length === 0 && (
        <div className="rc-why">
          <b>No rules were checked.</b> When this flight was checked, {evaluation.aircraft_profile || "the aircraft"} had
          no active rule set with rules for {evaluation.lesson_type || "normal"} lessons, and no training handbook
          was active. {isInstructor
            ? <>Activate a rule set on the <a href="/sop/rules">SOP Rules</a> page; flights after that are checked against it.</>
            : "Your instructor can activate a rule set for the next flights."}
        </div>
      )}
      {evaluation && results.length > 0 && !(grouped.fail.length || grouped.pass.length) && (
        <div className="rc-why">
          <b>No rule could be marked met or not met from the flight data.</b>{" "}
          Of {results.length} rules, {nUnmeasurableOf(grouped)} can't be measured from flight data
          {grouped.instructor.length > nUnmeasurableOf(grouped) && <> and {grouped.instructor.length - nUnmeasurableOf(grouped)} had
            no data or weren't tested in this flight (e.g. a flap speed with the flaps never extended)</>}; the
          instructor judges those under To assess. The rest didn't apply, e.g. their phase was never flown in
          this lesson.{" "}
          {isInstructor && nUnmeasurableOf(grouped) > 0 && (
            <>Rules about heights, speeds, bank or descent rate can be made measurable on the{" "}
              <a href="/sop/rules">SOP Rules</a> page (as a band, limit, event or capture rule).</>
          )}
        </div>
      )}

      {err && <div className="rc-err">{err}</div>}

      {evaluation && results.length > 0 && (
        <>
          <div className="rc-tally" role="tablist" aria-label="Which rules to list">
            {TALLY.map((t) => {
              const n = grouped[t.key].length;
              return (
                <button key={t.key} type="button" role="tab" aria-selected={view === t.key}
                  className={"rc-tally__item is-" + t.key + (n ? "" : " is-zero") + (view === t.key ? " is-on" : "")}
                  disabled={!n && t.key !== "fail"} onClick={() => pick(t.key)}
                  title={n ? `List the rules that were ${t.title.toLowerCase()}` : undefined}>
                  <b>{n}</b><span>{t.label}</span>
                </button>
              );
            })}
          </div>

          {/* rules that were checked but couldn't be judged in this flight -- no tile of their
              own (they need no action), but counted and explained so the totals add up */}
          {grouped.other.length > 0 && (
            <div className="rc-unjudged">
              <button type="button" className="rc-unjudged__toggle" aria-expanded={showUnjudged}
                onClick={() => setShowUnjudged((x) => !x)}>
                {grouped.other.length} more couldn't be judged in this flight · {showUnjudged ? "hide" : "show why"}
              </button>
              {showUnjudged && (
                <ul className="rc-unjudged__list">
                  {grouped.other.map((r) => (
                    <li key={r.id}>
                      <span className="rc-unjudged__what">{UNJUDGED[r.final_verdict] || "Not judged"}</span>
                      <b>{r.title}</b>
                      <span className="rc-muted">{r.summary}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <section className="rc-group">
            {view === "fail" ? (
              <>
                <h3>
                  Rules broken
                  {timesBroken > 0 && <span className="rc-muted"> · {timesBroken} time{timesBroken === 1 ? "" : "s"} in total</span>}
                </h3>
                {grouped.fail.length ? grouped.fail.map(ruleRow)
                  : <div className="rc-allmet">✓ No rules broken{grouped.pass.length ? `: all ${grouped.pass.length} measured rules were met` : ""}. Nice flying.</div>}
              </>
            ) : (
              <>
                <h3>
                  {GROUPS.find((g) => g.key === view).title} <span className="rc-muted">({grouped[view].length})</span>
                  <button type="button" className="rc-linkbtn rc-back" onClick={() => setView("fail")}>← Back to rules broken</button>
                </h3>
                {grouped[view].length ? grouped[view].map(ruleRow) : <div className="rc-muted">None.</div>}
              </>
            )}
          </section>
        </>
      )}

      {evaluation && isInstructor && (
        <div className="rc-signoff">
          <h3>Sign off</h3>
          <textarea rows={3} placeholder="Comment for the trainee (optional)" value={comment}
            onChange={(e) => setComment(e.target.value)} />
          {isInstructor && <FocusEditor sessionId={sessionId} traineeId={traineeId} value={focus} onChange={setFocus}
            signedOff={!!evaluation.signed_off_at} />}
          {inQueue && seenShare != null && (
            <div className="rc-muted rc-seen">Seen: {Math.round(seenShare * 100)} % of the flight while it played</div>
          )}
          <div className="rc-row">
            <button className="rc-btn primary" disabled={!!busy || blocked} onClick={signOff}
              title={inQueue ? "Save the sign-off and open the next flight waiting for sign-off"
                : "Save the sign-off and go back to Sessions to review the next flight"}>
              {busy === "Signing…" ? busy
                : blocked ? `Answer the checklist first (${checklistLeft} left)`
                : inQueue ? (evaluation.signed_off_at ? "Update sign-off & next ›" : "Sign off & next ›")
                : evaluation.signed_off_at ? "Update sign-off" : "Sign off results"}
            </button>
            {evaluation.signed_off_at && (
              <button className="rc-btn" disabled={!!busy} onClick={() => (inQueue ? goOn() : nav("/sessions"))}
                title={inQueue ? "The next flight waiting for sign-off, without changing this sign-off"
                  : "Back to Sessions without changing the sign-off"}>
                {inQueue ? "Next ›" : "Go back"}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
    </>
  );
}

function mmss(s) {
  if (s == null || !isFinite(s)) return "–";
  const t = Math.max(0, Math.round(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}
const MAX_SHOWN = 12;

function RuleRow({ r, isInstructor, toT, watch, onSaved, onAnalyse }) {
  const [open, setOpen] = useState(false);
  const [showEvery, setShowEvery] = useState(false);
  const nt = notTestedLabel(r);
  const v = nt ? { label: nt, cls: "na" } : VERDICT[r.final_verdict] || VERDICT.not_evaluated;
  const viol = r.violations || [];

  const detail = open && (
    <div className="rc-detail">
      {r.source_quote && (
        <blockquote>“{r.source_quote}”{r.source_page ? <span className="rc-muted"> p. {r.source_page}</span> : null}</blockquote>
      )}
      {r.layer && <div className="rc-muted">{r.layer === "general" ? "Training handbook rule" : "Aircraft SOP rule"}</div>}
    </div>
  );
  const note = r.instructor_note && !isInstructor && <div className="rc-note">Instructor: {r.instructor_note}</div>;
  const judge = isInstructor && <Judge r={r} onSaved={onSaved} />;

  if (r.final_verdict !== "fail") {
    return (
      <div className={"rc-rule sev-" + (r.severity || "caution")}>
        <div className="rc-rule-head" onClick={() => setOpen((o) => !o)}>
          <span className={"rc-pill " + v.cls}>{v.label}</span>
          <span className="rc-title">{r.title}</span>
          {r.severity && <span className={"rc-sev " + r.severity}>{r.severity}</span>}
          {r.instructor_verdict && <span className="rc-overruled" title={`Computed: ${computedLabel(r)}`}>instructor</span>}
        </div>
        <div className="rc-sum">
          {r.requirement && <span className="rc-req">{r.requirement}</span>} {r.summary}
        </div>
        {note}{detail}{judge}
      </div>
    );
  }

  // Broken: the count up front, then each time it happened.
  const outFor = viol.reduce((t, x) => t + (x.dur_s || 0), 0);
  const shown = showEvery ? viol : viol.slice(0, MAX_SHOWN);
  return (
    <div className={"rc-brk sev-" + (r.severity || "caution")}>
      <div className="rc-brk__top" onClick={() => setOpen((o) => !o)} title="Show where this rule comes from">
        <div className="rc-brk__count">
          {viol.length ? <><b>{viol.length}×</b><span>{viol.length === 1 ? "once" : "times"}</span></>
            : <><b>✗</b><span>judged</span></>}
        </div>
        <div className="rc-brk__what">
          <div className="rc-brk__title">
            <span className="rc-title">{r.title}</span>
            {r.severity && <span className={"rc-sev " + r.severity}>{r.severity}</span>}
          </div>
          {r.requirement && <div className="rc-brk__req">Limit: <b>{r.requirement}</b></div>}
          <div className="rc-brk__sum">
            {r.summary}
            {outFor > 0 && <span className="rc-muted"> · {r.kind === "gaze" && r.summary?.includes("without looking")
              ? `${outFor.toFixed(0)} s without a look in total`
              : `outside the limit for ${outFor.toFixed(0)} s in total`}</span>}
          </div>
          {r.instructor_verdict && (
            <div className="rc-muted rc-brk__by">Marked not met by the instructor{r.verdict !== "fail" ? ` (computed: ${computedLabel(r)})` : ""}</div>
          )}
        </div>
      </div>
      {viol.length > 0 && (
        <ol className="rc-times">
          {shown.map((x, i) => (
            <li key={i} className="rc-time">
              <span className="rc-time__n">{i + 1}</span>
              <span className="rc-time__at" title="Time into the flight">{x.t0 != null ? mmss(toT(x.t0)) : "–"}</span>
              <span className="rc-time__what">
                {x.phase && <span className="rc-time__phase">{x.phase.toLowerCase().replace(/_/g, " ")}</span>}
                <b>{x.peak_text}</b>
                {x.dur_s != null && <span className="rc-muted"> · {x.dur_s.toFixed(0)} s</span>}
              </span>
              {/* Analyse opens the close-up, whose Watch buttons play the moment; eye-tracking
                  rules have no flight value to analyse, so they keep a plain Watch */}
              {r.kind !== "gaze" ? (
                <button className="rc-vbtn rc-vbtn--why" onClick={() => onAnalyse(i)}
                  title="The 30 s before and after: what led to it and how it was corrected">Analyse</button>
              ) : (
                <button className="rc-vbtn" onClick={() => watch(x.t0)} title="Jump to this moment and play">▶ Watch</button>
              )}
            </li>
          ))}
          {viol.length > MAX_SHOWN && (
            <li className="rc-time rc-time--more">
              <button className="rc-linkbtn" onClick={() => setShowEvery((x) => !x)}>
                {showEvery ? "Show fewer" : `Show all ${viol.length}`}
              </button>
            </li>
          )}
        </ol>
      )}
      {note}{detail}{judge}
    </div>
  );
}

// Instructor: one click on Met or Not met saves it (no dropdown, no Save).
// Clicking what was computed anyway stores "agree" (null), so a later
// re-check can still change it; "Undo" puts back the computed result. The
// optional note is saved with the click, or when you leave the box.
function Judge({ r, onSaved }) {
  const [note, setNote] = useState(r.instructor_note || "");
  const [saving, setSaving] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => { setNote(r.instructor_note || ""); }, [r.id, r.instructor_note]);

  const save = async (label, instructor_verdict) => {
    setSaving(label); setErr("");
    try {
      await api.setRuleVerdict(r.id, { instructor_verdict, instructor_note: note.trim() || null });
      await onSaved();
    } catch (e) { setErr(e.detail || e.message); }
    finally { setSaving(""); }
  };
  const mark = (v) => save(v, v === r.verdict ? null : v);
  const saveNote = () => {
    if (note.trim() !== (r.instructor_note || "")) save("note", r.instructor_verdict || null);
  };
  const now = r.final_verdict;           // pass | fail | instructor (not judged yet) | ...
  const overruled = !!r.instructor_verdict && r.instructor_verdict !== r.verdict;

  return (
    <div className="rc-judge">
      <div className="rc-judge__btns" role="group" aria-label="Instructor's verdict">
        <button type="button" className={"rc-btn rc-judge__met" + (now === "pass" ? " is-on" : "")}
          aria-pressed={now === "pass"} disabled={!!saving || now === "pass"} onClick={() => mark("pass")}>
          {saving === "pass" ? "Saving…" : "✓ Met"}
        </button>
        <button type="button" className={"rc-btn rc-judge__notmet" + (now === "fail" ? " is-on" : "")}
          aria-pressed={now === "fail"} disabled={!!saving || now === "fail"} onClick={() => mark("fail")}>
          {saving === "fail" ? "Saving…" : "✗ Not met"}
        </button>
        {overruled && (
          <button type="button" className="rc-linkbtn" disabled={!!saving} onClick={() => save("undo", null)}
            title={`Go back to the computed result (${computedLabel(r)})`}>Undo</button>
        )}
      </div>
      <input placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)}
        onBlur={saveNote} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()} />
      {r.reviewed_by && <span className="rc-muted">by {r.reviewed_by}</span>}
      {err && <span className="rc-err">{err}</span>}
    </div>
  );
}

// Memoised: Review re-renders every playback frame; this doesn't depend on the playhead.
export default memo(RuleChecksPanel);
