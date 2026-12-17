// The sign-off queue (docs/SIGNOFF_QUEUE.md, step 1): every flight waiting for an
// instructor's sign-off, grouped by trainee (admins: by instructor, then trainee),
// oldest first. "Start reviewing" opens the first one on Review in queue mode;
// signing it off there opens the next one by itself.
// Backend: backend/app/routers/signoff.py.
import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client.js";
import { sopApi } from "../sop/sopApi.js";
import { useAuth } from "../auth/AuthContext.jsx";
import { reviewUrl } from "../components/session/queue.js";
import "./signoff.css";

const when = (iso) => (iso ? new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
const mins = (m) => (m == null ? "" : m < 1 ? "<1 min" : `~${Math.round(m)} min`);

export default function SignOff() {
  const { user } = useAuth();
  const isAdmin = user.role === "admin";
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const status = params.get("status") === "signed_today" ? "signed_today" : "waiting";
  const trainee = params.get("trainee") || "";
  const instructor = params.get("instructor") || "";
  const allDays = params.get("days") === "0";
  const finished = params.get("done") === "1";          // back here after the last flight
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [checking, setChecking] = useState({});          // session id -> "running" | error text
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    setErr("");
    api.signoffQueue({ status, trainee, instructor, days: allDays ? 0 : undefined })
      .then((d) => alive && setData(d))
      .catch((e) => alive && setErr(e.detail || e.message));
    return () => { alive = false; };
  }, [status, trainee, instructor, allDays, tick]);

  const set = (k, v) => {
    const p = new URLSearchParams(params);
    if (v) p.set(k, v); else p.delete(k);
    p.delete("done");
    setParams(p, { replace: true });
  };

  const runCheck = async (id) => {
    setChecking((c) => ({ ...c, [id]: "running" }));
    try {
      await sopApi.evaluate(id, {});
      setChecking((c) => ({ ...c, [id]: undefined }));
      setTick((t) => t + 1);
    } catch (e) {
      setChecking((c) => ({ ...c, [id]: e.message || "The check failed" }));
    }
  };

  const first = data?.order?.[0];
  return (
    <>
      <div className="card">
        <div className="so-head">
          <h2>Sign-off</h2>
          {status === "waiting" && data && data.count > 0 && (
            <button onClick={() => nav(reviewUrl(first))}>Start reviewing ›</button>
          )}
        </div>
        <p className="muted so-sub">
          Every flight is opened and seen before it's signed off. Signing one off opens the next by itself:
          the same trainee's next flight, then the next trainee.
        </p>
        {finished && status === "waiting" && data?.count === 0 && (
          <p className="so-done">All done: no flights waiting for sign-off.</p>
        )}
        <div className="so-bar">
          <div className="so-tabs" role="tablist">
            <button role="tab" aria-selected={status === "waiting"} className={status === "waiting" ? "" : "secondary"}
              onClick={() => set("status", "")}>
              Waiting{status === "waiting" && data ? ` (${data.count})` : ""}
            </button>
            <button role="tab" aria-selected={status === "signed_today"} className={status === "signed_today" ? "" : "secondary"}
              onClick={() => set("status", "signed_today")}>
              Signed today{status === "signed_today" && data ? ` (${data.count})` : ""}
            </button>
          </div>
          {isAdmin && data?.instructors && (
            <label className="so-pick">Instructor{" "}
              <select value={instructor} onChange={(e) => set("instructor", e.target.value)}>
                <option value="">All</option>
                {data.instructors.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
              </select>
            </label>
          )}
          {data?.trainees && (
            <label className="so-pick">Trainee{" "}
              <select value={trainee} onChange={(e) => set("trainee", e.target.value)}>
                <option value="">All</option>
                {data.trainees.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </label>
          )}
          {status === "waiting" && data && data.count > 0 && (
            <span className="so-total">{data.count} flight{data.count === 1 ? "" : "s"} · {mins(data.est_minutes)}</span>
          )}
        </div>
        {err && <p className="err">{err}</p>}
        {!data && !err && <p className="muted">Loading…</p>}
        {data && data.count === 0 && !finished && (
          <p className="muted">{status === "waiting" ? "Nothing waiting for sign-off." : "No flights signed off today yet."}</p>
        )}
        {status === "waiting" && data?.older > 0 && (
          <p className="so-older">
            {allDays ? `Showing every waiting flight, including ${data.older} older than ${30} days. ` : `${data.older} older flight${data.older === 1 ? "" : "s"} (over 30 days) not signed off. `}
            <button className="ghost so-link" onClick={() => set("days", allDays ? "" : "0")}>
              {allDays ? "Only the last 30 days" : "Show them"}
            </button>
          </p>
        )}
      </div>

      {data?.groups?.map((g, gi) => {
        const newInstructor = isAdmin && (gi === 0 || data.groups[gi - 1].instructor_id !== g.instructor_id);
        return (
          <div key={`${g.instructor_id}-${g.trainee_id}`}>
            {newInstructor && <h3 className="so-instructor">{g.instructor}</h3>}
            <div className="card so-group">
              <div className="so-group__head">
                <h3>{g.trainee}</h3>
                <span className="muted">
                  {g.flights.length} flight{g.flights.length === 1 ? "" : "s"}
                  {status === "waiting" && ` · ${mins(g.est_minutes)}`}
                </span>
              </div>
              <table className="so-table">
                <tbody>
                  {g.flights.map((f) => (
                    <FlightRow key={f.id} f={f} status={status} check={checking[f.id]} onRunCheck={() => runCheck(f.id)} />
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
    </>
  );
}

function FlightRow({ f, status, check, onRunCheck }) {
  const t = f.tally;
  const needs = [];
  if (t.warnings) needs.push(`${t.warnings} warning${t.warnings === 1 ? "" : "s"}`);
  if (t.broken) needs.push(`${t.broken} rule${t.broken === 1 ? "" : "s"} broken`);
  if (t.to_assess) needs.push(`${t.to_assess} to assess`);
  return (
    <tr>
      <td className="so-lesson">
        <Link to={reviewUrl(f.id)}>{f.lesson}</Link>
        {!f.trainee && f.pilot_name && <div className="muted so-small">{f.pilot_name}</div>}
      </td>
      <td className="so-when">{when(f.at)}{f.minutes != null && <div className="muted so-small">{Math.round(f.minutes)} min flight</div>}</td>
      <td className="so-grade" title="Scorecard grade">{f.grade || "—"}</td>
      {f.checked ? (
        <>
          <td className="so-tally" title="SOP rules: broken / met / to assess">
            <span className={t.broken ? "so-bad" : "so-zero"}>✗{t.broken}</span>
            <span className="so-ok">✓{t.met}</span>
            {t.to_assess > 0 && <span className="so-todo">?{t.to_assess}</span>}
          </td>
          <td className="so-needs">
            {status === "signed_today"
              ? <span className="muted">Signed off by {f.signed_off_by} · {when(f.signed_off_at)}</span>
              : needs.length ? needs.join(" · ") : <span className="muted">no rules broken</span>}
            {status === "waiting" && f.checklist && (
              <div className={"so-small " + (f.checklist.to_answer ? "so-todo" : "so-ok")}>
                Checklist: {f.checklist.to_answer
                  ? `${f.checklist.items - f.checklist.to_answer} of ${f.checklist.items} answered`
                  : `all ${f.checklist.items} answered`}
              </div>
            )}
          </td>
        </>
      ) : (
        <td colSpan={2} className="so-needs">
          <span className="so-warn">Not checked against its rules yet</span>{" "}
          {check === "running" ? <span className="muted">Checking…</span>
            : <button className="secondary so-small-btn" onClick={onRunCheck} title="Ask MAVIS to check this flight against its SOP rules">Run check</button>}
          {check && check !== "running" && <div className="err so-small">{check}</div>}
        </td>
      )}
      <td className="so-go">
        <Link to={reviewUrl(f.id)}>{status === "signed_today" ? "Reopen" : "Review"} ›</Link>
        {status === "waiting" && <div className="muted so-small">{mins(f.est_minutes)}</div>}
      </td>
    </tr>
  );
}
