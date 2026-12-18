// How the sign-offs are going (docs/SIGNOFF_QUEUE.md step 5), at the top of Progress →
// Instructor dashboard. Backend: GET /signoff/stats (app/routers/signoff.py). An instructor sees
// their own sign-offs and checklist answers; an admin everyone's, with a row per instructor.
//
// Headline numbers are stat tiles; the breakdowns are plain bar lists in one hue (they're amounts
// per category, not identities), each bar labelled with its number and a hover title.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client.js";
import { C } from "../palette.js";

export const PERIODS = [[7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "All time"]];
const RATING = [["useful", "Useful"], ["too_late", "Too late"], ["too_early", "Too early"], ["wrong", "Wrong"],
  ["too_much", "Too much"], ["unsure", "Couldn't tell"]];
const REASON = [["sim_glitch", "Sim glitch"], ["asked_for_it", "I asked for it"], ["limit_too_tight", "Limit too tight"], ["other", "Other"]];
const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);

export function Tile({ label, value, sub, to }) {
  const body = (
    <>
      <div className="ss-tile__label">{label}</div>
      <div className="ss-tile__value">{value}</div>
      {sub && <div className="ss-tile__sub">{sub}</div>}
    </>
  );
  return to ? <Link to={to} className="ss-tile is-link">{body}</Link> : <div className="ss-tile">{body}</div>;
}

// one bar per row: length = value / max, the number written after it
export function Bars({ rows, max, unit = "", title }) {
  const top = Math.max(max ?? Math.max(0, ...rows.map((r) => r.value)), 1e-9);
  return (
    <ul className="ss-bars">
      {rows.map((r) => (
        <li key={r.key} title={title ? title(r) : `${r.label}: ${r.value}${unit}`}>
          <span className="ss-bars__label">{r.label}</span>
          <span className="ss-bars__track">
            <span className="ss-bars__bar" style={{ width: `${(r.value / top) * 100}%`, background: C.blue }} />
          </span>
          <span className="ss-bars__value">{r.text ?? `${r.value}${unit}`}</span>
        </li>
      ))}
    </ul>
  );
}

export default function SignoffStats() {
  const [days, setDays] = useState(30);
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    setErr("");
    api.signoffStats(days).then((x) => alive && setD(x)).catch((e) => alive && setErr(e.detail || e.message));
    return () => { alive = false; };
  }, [days]);

  if (err) return <div className="card"><p className="err">{err}</p></div>;
  if (!d) return <div className="card"><p className="muted">Loading sign-off stats…</p></div>;
  const s = d.signed, a = d.answers, b = a.breach, f = d.focus;
  const rated = RATING.reduce((n, [k]) => n + (a.callouts[k] || 0), 0);
  const period = PERIODS.find(([n]) => n === days)[1].toLowerCase();

  return (
    <div className="card ss" data-tour="pg-signoff">
      <div className="ss-head">
        <h3>Sign-off{d.scope === "everyone" ? ": everyone" : ""}</h3>
        <div className="ss-periods" role="group" aria-label="Period">
          {PERIODS.map(([n, label]) => (
            <button key={n} type="button" className={n === days ? "" : "secondary"} aria-pressed={n === days}
              onClick={() => setDays(n)}>{label}</button>
          ))}
        </div>
      </div>

      <div className="ss-tiles">
        <Tile label="Waiting now" to="/signoff" value={d.waiting.count}
          sub={d.waiting.count ? `oldest ${Math.round(d.waiting.oldest_days)} day${Math.round(d.waiting.oldest_days) === 1 ? "" : "s"} ›` : "nothing waiting"} />
        <Tile label="Signed off" value={s.count} sub={`${s.via_queue} from the queue · ${period}`} />
        <Tile label="Per flight" value={s.median_minutes == null ? "–" : `${s.median_minutes} min`}
          sub="median, queue sign-offs" />
        <Tile label="Seen" value={pct(s.median_seen)}
          sub={s.seen_n ? `median share of the flight shown · ${s.seen_n} flight${s.seen_n === 1 ? "" : "s"}` : "no seen data yet"} />
        <Tile label="Breaches overridden" value={pct(b.rate)} sub={`${b.overridden} of ${b.judged} marked not a breach`} />
      </div>

      <div className="ss-cols">
        <section>
          <h4>Breaches marked “not a breach”</h4>
          {b.judged === 0 ? <p className="muted">None judged in this period.</p> : (
            <>
              <Bars max={1} rows={[
                { key: "near", label: "Near misses", value: b.near_miss.rate || 0,
                  text: `${pct(b.near_miss.rate)} · ${b.near_miss.overridden} of ${b.near_miss.judged}` },
                { key: "warn", label: "Warnings", value: b.warning.rate || 0,
                  text: `${pct(b.warning.rate)} · ${b.warning.overridden} of ${b.warning.judged}` },
              ]} title={(r) => `${r.label}: ${r.text}`} />
              <p className="muted ss-note">
                Why: {REASON.map(([k, l]) => `${l} ${b.reasons[k] || 0}`).join(" · ")}.
                A high share for near misses says the 10 % margin may be too tight.
              </p>
            </>
          )}
        </section>

        <section>
          <h4>Callout ratings <span className="muted">({rated})</span></h4>
          {rated === 0 ? <p className="muted">No callouts rated in this period.</p> : (
            <Bars rows={RATING.map(([k, l]) => ({ key: k, label: l, value: a.callouts[k] || 0 }))}
              title={(r) => `${r.label}: ${r.value} of ${rated} (${Math.round((r.value / rated) * 100)}%)`} />
          )}
        </section>

        <section>
          <h4>Focus goals</h4>
          <div className="ss-mini">
            <span><b>{f.set}</b> set</span>
            <span><b>{f.achieved}</b> achieved</span>
            <span><b>{f.open}</b> open now</span>
            <span><b>{f.reopened}</b> reopened</span>
          </div>
          <p className="muted ss-note">
            Also: {a.rules_assessed} rule{a.rules_assessed === 1 ? "" : "s"} assessed by hand · AI debrief rated helpful{" "}
            {a.debrief.helpful} / not helpful {a.debrief.not_helpful}.
          </p>
        </section>
      </div>

      {d.instructors && d.instructors.length > 0 && (
        <div className="pg-grid-wrap">
          <table className="pg-table ss-table">
            <thead>
              <tr><th>Instructor</th><th>Signed off</th><th>Per flight</th><th>Seen</th><th>Breaches overridden</th>
                <th>Callouts rated</th><th>Goals set</th></tr>
            </thead>
            <tbody>
              {d.instructors.map((r) => (
                <tr key={r.id}>
                  <td>{r.name}</td>
                  <td>{r.signed.count}</td>
                  <td>{r.signed.median_minutes == null ? "–" : `${r.signed.median_minutes} min`}</td>
                  <td>{r.signed.seen_n ? pct(r.signed.median_seen) : "–"}</td>
                  <td>{r.breach.judged ? `${pct(r.breach.rate)} (${r.breach.overridden} of ${r.breach.judged})` : "–"}</td>
                  <td>{r.callouts_rated}</td>
                  <td>{r.focus_set}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
