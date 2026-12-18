// The silent early-warning test (docs/ML_DATA_FORMAT.md §11 step 4), on Progress → Instructor
// dashboard under the sign-off card. Backend: GET /ml/early-warning (app/routers/ml.py).
//
// MAVIS doesn't say any of this: a simple trend predictor ("at this rate the limit is N s away")
// runs silently on every checked flight, and this shows how it would have done against the
// breaches the rule check found. It's the score a trained model will have to beat.
import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import { Bars, PERIODS, Tile } from "./SignoffStats.jsx";

const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export default function EarlyWarning({ isAdmin }) {
  const [days, setDays] = useState(30);
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");          // which download is being prepared
  const [withEye, setWithEye] = useState(true);
  const [exportMsg, setExportMsg] = useState("");
  useEffect(() => {
    let alive = true;
    setErr("");
    api.earlyWarning(days).then((x) => alive && setD(x)).catch((e) => alive && setErr(e.detail || e.message));
    return () => { alive = false; };
  }, [days]);

  async function download(which) {
    setBusy(which);
    setExportMsg("");
    try {
      const { blob, filename } = which === "all" ? await api.mlRawExport(days, withEye) : await api.mlExport(days);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      a.click();
      URL.revokeObjectURL(a.href);
      setExportMsg(`Saved ${filename}`);
    } catch (e) {
      setExportMsg(e.detail || e.message);
    } finally {
      setBusy("");
    }
  }

  if (err) return <div className="card"><p className="err">{err}</p></div>;
  if (!d) return <div className="card"><p className="muted">Running the silent early-warning test…</p></div>;
  const s = d.summary, f = d.flights;
  const period = PERIODS.find(([n]) => n === days)[1].toLowerCase();
  const none = s.breaches === 0 && s.warnings === 0;

  return (
    <div className="card ss ew" data-tour="pg-early-warning">
      <div className="ss-head">
        <h3>Early warning: silent test</h3>
        <div className="ss-periods" role="group" aria-label="Period">
          {PERIODS.map(([n, label]) => (
            <button key={n} type="button" className={n === days ? "" : "secondary"} aria-pressed={n === days}
              onClick={() => setDays(n)}>{label}</button>
          ))}
        </div>
      </div>
      <p className="muted ew-what">
        MAVIS doesn't say these. A simple trend check (“at this rate the limit is N seconds away”) runs
        silently on every checked flight; here is what it would have warned about, against the breaches
        the rule check found. A trained model will have to beat it before MAVIS speaks up.
      </p>

      <div className="ss-tiles">
        <Tile label="Seen coming" value={pct(s.recall)}
          sub={s.breaches ? `${s.caught} of ${plural(s.breaches, "breach", "breaches")} warned of` : "no breaches"} />
        <Tile label="Warned early by" value={s.median_lead_s == null ? "–" : `${s.median_lead_s} s`}
          sub="median, before the breach" />
        <Tile label="Warnings right" value={pct(s.precision)}
          sub={s.warnings ? `${s.right} of ${plural(s.warnings, "warning")}` : "no warnings"} />
        <Tile label="False alarms" value={s.false_alarms_per_hour == null ? "–" : s.false_alarms_per_hour}
          sub={`per hour a rule applied · ${s.false_alarms} in ${s.rule_hours} h`} />
        <Tile label="Training rows" value={s.rows.toLocaleString()}
          sub={`labelled rows (a second of one rule) · ${plural(f.run, "flight")}`} />
      </div>

      {none ? <p className="muted">No breaches or warnings in this period.</p> : (
        <div className="ss-cols">
          <section>
            <h4>Breaches seen coming, by value</h4>
            <Bars max={1} rows={d.by_metric.filter((g) => g.breaches).map((g) => ({
              key: g.key, label: g.label, value: g.caught / g.breaches,
              text: `${pct(g.caught / g.breaches)} · ${g.caught} of ${g.breaches}`,
            }))} title={(r) => `${r.label}: ${r.text}`} />
            <p className="muted ss-note">
              Sudden changes (a gust, a jerk on the controls) can't be seen coming from the trend alone.
            </p>
          </section>
          <section className="ew-rules">
            <h4>By rule</h4>
            <table className="pg-table ss-table ew-table">
              <thead><tr><th>Rule</th><th>Breaches</th><th>Warned of</th><th>Warnings</th><th>Right</th></tr></thead>
              <tbody>
                {d.by_rule.map((r) => (
                  <tr key={r.key}>
                    <td>{r.label}</td><td>{r.breaches}</td><td>{r.caught}</td><td>{r.warnings}</td><td>{r.right}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </div>
      )}

      <div className="ew-foot">
        <span className="muted">
          {plural(f.run, "flight")} tested
          {f.not_checked ? ` · ${plural(f.not_checked, "flight")} not rule-checked yet` : ""}
          {f.no_data ? ` · ${f.no_data} without flight data` : ""}
          {f.pending ? ` · ${f.pending} still to run (open this again)` : ""}
          {" · "}{d.model.name}, {period}
        </span>
        {isAdmin && (
          <span className="ew-export">
            {exportMsg && <span className="muted">{exportMsg}</span>}
            <button type="button" className="secondary" onClick={() => download("rows")} disabled={!!busy}
              title="Dataset A: one row per second per rule, with labels (CSV + data card)">
              {busy === "rows" ? "Preparing…" : "Download training data"}
            </button>
            <label className="ew-eye" title="Eye-tracker samples are most of the file's size">
              <input type="checkbox" checked={withEye} onChange={(e) => setWithEye(e.target.checked)} /> with eye data
            </label>
            <button type="button" className="secondary" onClick={() => download("all")} disabled={!!busy}
              title="Everything recorded about these flights, anonymised: flight and eye data, rule checks, sign-off answers, the silent test">
              {busy === "all" ? "Preparing… (can take a minute)" : "Download all flight data"}
            </button>
          </span>
        )}
      </div>
    </div>
  );
}
