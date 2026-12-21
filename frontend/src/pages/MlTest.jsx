// The ML test page (Review → ML test; instructors and admins). Backend: app/ml_lab.py, routers/ml.py.
//
// Made-up flights, kept APART from real ones: they're generated in memory and only their results are
// kept (ml_lab_runs / ml_lab_flights), so they never appear in Sessions, Review, Progress, Sign-off or an
// export. They train and test the early-warning model; the model then runs silently on every real flight
// next to the trend check (the "Early warning: silent test" card on Progress), until there are enough
// real flights to train it on them.
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CartesianGrid, ComposedChart, Legend, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Scatter, Tooltip,
  XAxis, YAxis,
} from "recharts";
import { api } from "../api/client.js";
import { useAuth } from "../auth/AuthContext.jsx";
import { Bars, Tile } from "../components/SignoffStats.jsx";
import { C, UI } from "../palette.js";
import "./progress.css";
import "./mltest.css";

const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const f3 = (v) => (v == null ? "–" : v.toFixed(3));
const NAMES = { base: "Trend check (baseline)", trend: "Model: flight state", full: "Model: + gaze and workload" };
const LESSON = { basic04_steep: "Steep Turns", basic06_takeoff: "Take-off" };
const COLOR = { base: C.amber, model: C.blue };
const METRICS = [["ias", "Airspeed (kt)"], ["rpm", "RPM"], ["bank", "Bank (°)"], ["alt", "Altitude (ft)"]];
const RULE_METRIC = { ias: "ias", rpm: "rpm", bank: "bank", alt: "alt_msl" };

export default function MlTest() {
  const { user } = useAuth();
  const isAdmin = user.role === "admin";
  const [st, setSt] = useState(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => api.mlLab().then(setSt).catch((e) => setErr(e.detail || e.message)), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {                         // while a test runs, follow it
    if (!st?.running) return undefined;
    const id = setInterval(load, 3000);
    return () => clearInterval(id);
  }, [st?.running, load]);

  if (err) return <div className="card"><p className="err">{err}</p></div>;
  if (!st) return <div className="card"><p className="muted">Loading…</p></div>;
  const run = st.latest;
  const model = st.models.find((m) => m.active);
  return (
    <div className="mlt">
      <div className="card">
        <h2>ML test</h2>
        <p className="mlt-banner">
          <b>Made-up flights, kept apart from real ones.</b> They're made and checked inside IRIS, and only the
          results below are kept: they never appear in Sessions, Review, Progress, Sign-off or any export, and
          nothing about real trainees changes.
        </p>
        <p className="muted">
          They train and test the early-warning model. The model then runs <b>silently</b> on your real flights,
          after each one, next to the trend check (Progress → Instructor dashboard → Early warning). MAVIS doesn't
          say any of it. Once there are enough real flights, the model will be trained on them instead.
        </p>
        {!st.available && <p className="err">Can't train here: {st.why}</p>}
        {isAdmin && st.available && <RunControls st={st} onStarted={load} />}
        {st.running && <Running r={st.running} />}
        {st.last_failed && !st.running && (
          <p className="err">The last test failed ({new Date(st.last_failed.created_at).toLocaleString()}):
            {" "}{st.last_failed.error}</p>
        )}
      </div>

      <ModelCard model={model} models={st.models} isAdmin={isAdmin} onChange={setSt} />
      {run ? (
        <>
          <Results run={run} model={model} />
          <RealFlights run={run} model={model} />
          <Flights run={run} />
        </>
      ) : !st.running && (
        <div className="card"><p className="muted">No test has been run yet.
          {isAdmin ? " Press “Make test flights and train” above." : " An admin can start one."}</p></div>
      )}
    </div>
  );
}

function RunControls({ st, onStarted }) {
  const [flights, setFlights] = useState(300);
  const [seed, setSeed] = useState(7);
  const [nullCheck, setNullCheck] = useState(true);
  const [msg, setMsg] = useState("");
  const start = async () => {
    setMsg("");
    try {
      await api.mlLabRun({ flights: Number(flights), seed: Number(seed), null_check: nullCheck });
      onStarted();
    } catch (e) { setMsg(e.detail || e.message); }
  };
  return (
    <div className="mlt-controls">
      <label>Flights <input type="number" min="30" max="1000" step="10" value={flights}
        onChange={(e) => setFlights(e.target.value)} /></label>
      <label title="The same seed makes exactly the same flights">Seed <input type="number" value={seed}
        onChange={(e) => setSeed(e.target.value)} /></label>
      <label className="mlt-check" title="Also make the same flights where gaze means nothing: the model must not do better there by using gaze">
        <input type="checkbox" checked={nullCheck} onChange={(e) => setNullCheck(e.target.checked)} /> leak check
      </label>
      <button type="button" onClick={start} disabled={!!st.running}>Make test flights and train</button>
      <span className="muted">About {Math.round((flights / 300) * (nullCheck ? 3.5 : 2))} min. The new model is used
        from then on.</span>
      {msg && <span className="err">{msg}</span>}
    </div>
  );
}

function Running({ r }) {
  return (
    <div className="mlt-running" role="status">
      <div className="mlt-running__text">
        <b>{r.step}…</b> <span className="muted">{r.params?.flights} flights · {r.seconds} s</span>
      </div>
      <div className="mlt-progress"><span style={{ width: `${Math.round((r.progress || 0) * 100)}%` }} /></div>
    </div>
  );
}

function ModelCard({ model, models, isAdmin, onChange }) {
  const [busy, setBusy] = useState(false);
  const latest = models[0];
  const set = async (version) => {
    setBusy(true);
    try { onChange(await api.mlLabModel(version)); } finally { setBusy(false); }
  };
  return (
    <div className="card">
      <div className="ss-head"><h3>Model in use</h3>
        {isAdmin && latest && (
          <label className="mlt-switch">
            <input type="checkbox" checked={!!model} disabled={busy}
              onChange={(e) => set(e.target.checked ? (model?.version || latest.version) : null)} />
            Use it on real flights
          </label>
        )}
      </div>
      {model ? (
        <div className="mlt-model">
          <span><b>{model.version}</b></span>
          <span>trained on <b>{model.info.flights}</b> made-up flights (seed {model.info.seed}),{" "}
            {new Date(model.created_at).toLocaleString()}</span>
          <span>uses {model.features === "full" ? "flight state, gaze and workload" : "flight state only"}</span>
          <span className="muted">running silently on every real flight, next to the trend check</span>
        </div>
      ) : (
        <p className="muted">{latest ? "Switched off: only the trend check runs on real flights."
          : "No trained model yet: only the trend check runs on real flights."}</p>
      )}
    </div>
  );
}

function Results({ run, model }) {
  const s = run.summary;
  const d = s.data;
  const rows = ["base", "trend", "full"];
  return (
    <div className="card ss">
      <div className="ss-head">
        <h3>Results on the test flights</h3>
        <span className="muted">{new Date(run.finished_at).toLocaleString()} · {run.created_by} · {s.seconds} s</span>
      </div>
      <div className="ss-tiles">
        <Tile label="Test flights" value={d.flights} sub={`${d.trainees} made-up trainees · seed ${s.params.seed}`} />
        <Tile label="Labelled rows" value={d.rows.toLocaleString()} sub={`${pct(d.positive)} a breach within 10 s`} />
        <Tile label="Breaches" value={d.breaches} sub={`${d.warnable} could be warned of at all`} />
        <Tile label="Leak check" value={!s.null ? "–" : s.null.verdict === "clean" ? "Clean" : "Check"}
          sub={!s.null ? "not run" : `gaze adds ${s.null.gain >= 0 ? "+" : ""}${s.null.gain.toFixed(3)} where it means nothing`} />
      </div>
      <p className="muted ss-note">Every score is for trainees the model never saw (split by trainee). Warnings use the
        silent test's own rule; each model's threshold allows no more warnings than the trend check makes.</p>
      <div className="pg-grid-wrap">
        <table className="pg-table mlt-table">
          <thead><tr><th /><th>ROC-AUC</th><th>PR-AUC</th><th>Warned of</th><th>Median lead</th><th>Warnings</th>
            <th>Right</th><th>False alarms / h</th></tr></thead>
          <tbody>
            {rows.map((k) => {
              const r = s.rows[k], e = s.events[k];
              const inUse = model && model.info.lab_run_id === run.id && s.chosen === k;
              return (
                <tr key={k} className={inUse ? "mlt-inuse" : ""}>
                  <td>{NAMES[k]}{inUse && <span className="mlt-tag">in use</span>}</td>
                  <td>{f3(r.roc_auc)}</td><td>{f3(r.pr_auc)}</td>
                  <td>{e.caught} <span className="muted">({pct(e.caught / Math.max(d.warnable, 1))})</span></td>
                  <td>{e.median_lead_s == null ? "–" : `${e.median_lead_s} s`}</td>
                  <td>{e.warnings}</td><td>{pct(e.precision)}</td><td>{e.false_alarms_per_hour ?? "–"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="ss-cols">
        <section>
          <h4>Breaches by rule</h4>
          <Bars rows={d.by_rule.filter((r) => r.breaches).map((r) => ({ key: r.title, label: r.title, value: r.breaches }))} />
        </section>
        <section>
          <h4>Why they happened <span className="muted">(known: the flights are made up)</span></h4>
          <Bars rows={[["drift", "Slow drift"], ["lapse", "Attention lapse"], ["gust", "Sudden gust"]]
            .map(([k, l]) => ({ key: k, label: l, value: d.causes[k] || 0 }))} />
          <p className="muted ss-note">PR-AUC with no skill = {pct(d.positive)}. A gust gives no warning in the trend,
            and many breaches start the moment their rule begins to apply.</p>
        </section>
      </div>
    </div>
  );
}

function RealFlights({ run, model }) {
  const [rec, setRec] = useState(null);
  useEffect(() => {
    let alive = true;
    const calls = [api.earlyWarning(0)];
    if (model) calls.push(api.earlyWarning(0, model.version));
    Promise.all(calls).then((r) => alive && setRec(r)).catch(() => alive && setRec([]));
    return () => { alive = false; };
  }, [model]);
  const real = run.summary.real;
  const few = !real || real.error || real.flights < 30;
  const line = (name, color, x) => x && (
    <tr key={name}><td><span className="mlt-dot" style={{ background: color }} />{name}</td>
      <td>{x.summary.caught} of {x.summary.breaches}</td><td>{pct(x.summary.precision)}</td>
      <td>{x.summary.false_alarms_per_hour ?? "–"}</td>
      <td>{x.summary.median_lead_s == null ? "–" : `${x.summary.median_lead_s} s`}</td><td>{x.flights.run}</td></tr>
  );
  return (
    <div className="card">
      <h3>On your real flights</h3>
      <p className="muted">Real checked flights, all time. Nothing here is said to anyone.</p>
      {!rec ? <p className="muted">Running it on the real flights…</p> : (
        <div className="pg-grid-wrap">
          <table className="pg-table mlt-table">
            <thead><tr><th /><th>Breaches warned of</th><th>Warnings right</th><th>False alarms / h</th>
              <th>Median lead</th><th>Flights</th></tr></thead>
            <tbody>
              {line("Trend check", COLOR.base, rec[0])}
              {model ? line("Model in use", COLOR.model, rec[1]) : null}
            </tbody>
          </table>
        </div>
      )}
      {real && !real.error && (
        <p className="ss-note">Per second (will this rule break within 10 s?), on {real.rows.toLocaleString()} rows
          from {real.flights} real flight{real.flights === 1 ? "" : "s"}: trend check PR-AUC {f3(real.base.pr_auc)},
          model {f3(real.model.pr_auc)} (ROC-AUC {f3(real.base.roc_auc)} / {f3(real.model.roc_auc)}).</p>
      )}
      {few && <p className="muted ss-note">Too few real flights to judge yet: the made-up flights' results above say
        how it should go, these say how it does. Trust these more as real flights come in.</p>}
    </div>
  );
}

function Flights({ run }) {
  const [list, setList] = useState(null);
  const [filter, setFilter] = useState({ trainee: "", lesson: "", only: "" });
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState(null);
  useEffect(() => {
    let alive = true;
    api.mlLabFlights(run.id).then((x) => alive && setList(x)).catch(() => alive && setList([]));
    return () => { alive = false; };
  }, [run.id]);
  const trainees = useMemo(() => [...new Set((list || []).map((f) => f.trainee))].sort(), [list]);
  const shown = (list || []).filter((f) => (!filter.trainee || f.trainee === filter.trainee)
    && (!filter.lesson || f.lesson === filter.lesson) && (!filter.only || f.breaches > 0));
  const PER = 20;
  const pageRows = shown.slice(page * PER, page * PER + PER);
  return (
    <div className="card">
      <div className="ss-head">
        <h3>Test flights</h3>
        <div className="mlt-filters">
          <select value={filter.trainee} onChange={(e) => { setFilter({ ...filter, trainee: e.target.value }); setPage(0); }}>
            <option value="">All trainees</option>{trainees.map((t) => <option key={t}>{t}</option>)}
          </select>
          <select value={filter.lesson} onChange={(e) => { setFilter({ ...filter, lesson: e.target.value }); setPage(0); }}>
            <option value="">All lessons</option>{Object.entries(LESSON).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <label className="mlt-check"><input type="checkbox" checked={!!filter.only}
            onChange={(e) => { setFilter({ ...filter, only: e.target.checked ? "1" : "" }); setPage(0); }} /> with breaches</label>
        </div>
      </div>
      {!list ? <p className="muted">Loading…</p> : (
        <>
          <div className="pg-grid-wrap">
            <table className="pg-table mlt-table mlt-flights">
              <thead><tr><th>#</th><th>Trainee</th><th>Lesson</th><th>Date</th><th>Skill</th><th>Breaches</th>
                <th>Trend check warned of</th><th>Model warned of</th><th>False alarms (trend / model)</th></tr></thead>
              <tbody>
                {pageRows.map((f) => (
                  <tr key={f.idx} className={open === f.idx ? "is-open" : ""} onClick={() => setOpen(open === f.idx ? null : f.idx)}
                    tabIndex={0} onKeyDown={(e) => e.key === "Enter" && setOpen(open === f.idx ? null : f.idx)}>
                    <td>{f.idx + 1}</td><td>{f.trainee}</td><td>{LESSON[f.lesson] || f.lesson}</td>
                    <td>{new Date(f.when).toLocaleDateString()}</td><td>{f.skill}</td><td>{f.breaches}</td>
                    <td>{f.caught_base ?? "–"}</td><td>{f.caught_model ?? "–"}</td>
                    <td>{f.warnings_base == null ? "–" : `${f.warnings_base - f.right_base} / ${f.warnings_model - f.right_model}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mlt-pager">
            <button type="button" className="secondary" disabled={page === 0} onClick={() => setPage(page - 1)}>‹ Previous</button>
            <span className="muted">{shown.length ? `${page * PER + 1}–${Math.min(shown.length, page * PER + PER)} of ${shown.length}` : "none"}</span>
            <button type="button" className="secondary" disabled={(page + 1) * PER >= shown.length} onClick={() => setPage(page + 1)}>Next ›</button>
          </div>
          {open != null && <FlightView runId={run.id} idx={open} onClose={() => setOpen(null)} />}
        </>
      )}
    </div>
  );
}

function FlightView({ runId, idx, onClose }) {
  const [f, setF] = useState(null);
  const [metric, setMetric] = useState("ias");
  useEffect(() => {
    let alive = true;
    setF(null);
    api.mlLabFlight(runId, idx).then((x) => {
      if (!alive) return;
      setF(x);
      const first = x.breaches[0]?.metric;                 // show what was broken
      setMetric(first === "rpm" ? "rpm" : first === "bank" ? "bank" : "ias");
    });
    return () => { alive = false; };
  }, [runId, idx]);
  if (!f) return <div className="mlt-flight"><p className="muted">Loading flight…</p></div>;
  const s = f.series;
  const data = s.t.map((t, i) => ({ t, v: s[metric][i], base: s.risk_base[i], model: s.risk_model[i], phase: s.phase[i],
    warnBase: null, warnModel: null }));
  for (const w of f.warnings) {                 // each would-be warning on its second, at the top of the risk chart
    let i = 0;
    while (i < data.length - 1 && data[i + 1].t <= w.t) i += 1;
    data[i][w.by === "base" ? "warnBase" : "warnModel"] = w.by === "base" ? 1.05 : 0.97;
  }
  // only the limits of rules broken in this flight, each named once
  const broken = new Set(f.breaches.map((b) => b.rule));
  const limits = f.rules.filter((r) => r.metric === RULE_METRIC[metric] && broken.has(r.title))
    .flatMap((r) => [r.max, r.min].filter((v) => v != null).map((v, j) => ({ v, title: j === 0 ? r.title : "" })));
  const phases = [];
  s.phase.forEach((p, i) => { if (!phases.length || phases.at(-1).p !== p) phases.push({ p, t: s.t[i] }); });
  return (
    <div className="mlt-flight">
      <div className="ss-head">
        <h4>Flight {idx + 1}: {f.trainee}, {LESSON[f.lesson] || f.lesson}, flight {f.flight_no} of theirs
          <span className="muted"> · skill {f.skill} · {f.duration_s} s · {f.eye ? "eye tracker" : "no eye tracker"}</span></h4>
        <div className="mlt-filters">
          <select value={metric} onChange={(e) => setMetric(e.target.value)}>
            {METRICS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <button type="button" className="secondary" onClick={onClose}>Close</button>
        </div>
      </div>
      <ResponsiveContainer width="100%" height={230}>
        <ComposedChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={UI.border} strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tick={{ fill: UI.muted, fontSize: 11 }}
            tickFormatter={(t) => `${t}s`} />
          <YAxis tick={{ fill: UI.muted, fontSize: 11 }} width={48} domain={["auto", "auto"]} />
          <Tooltip contentStyle={{ background: UI.panel, border: `1px solid ${UI.border}` }}
            labelFormatter={(t) => `${t} s · ${data.find((x) => x.t === t)?.phase || ""}`} />
          {f.lapses.map(([a, b], i) => <ReferenceArea key={`l${i}`} x1={a} x2={b} fill={C.gray} fillOpacity={0.18} />)}
          {f.breaches.filter((b) => b.metric === RULE_METRIC[metric]).map((b, i) => (
            <ReferenceArea key={`b${i}`} x1={b.t0} x2={Math.max(b.t1, b.t0 + 1)} fill={C.red} fillOpacity={0.25} />
          ))}
          {limits.map((l) => (
            <ReferenceLine key={`${l.title}${l.v}`} y={l.v} stroke={UI.danger} strokeDasharray="5 4"
              label={l.title ? { value: `${l.title}: ${l.v}`, fill: UI.muted, fontSize: 10, position: "insideTopRight" }
                : { value: `${l.v}`, fill: UI.muted, fontSize: 10, position: "insideBottomRight" }} />
          ))}
          <Line dataKey="v" name={METRICS.find(([k]) => k === metric)[1]} stroke={C.teal} dot={false} strokeWidth={2}
            isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <ResponsiveContainer width="100%" height={150}>
        <ComposedChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={UI.border} strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tick={{ fill: UI.muted, fontSize: 11 }}
            tickFormatter={(t) => `${t}s`} />
          <YAxis domain={[0, 1.12]} ticks={[0, 0.5, 1]} tick={{ fill: UI.muted, fontSize: 11 }} width={48} />
          <Tooltip contentStyle={{ background: UI.panel, border: `1px solid ${UI.border}` }}
            formatter={(v, name) => (name.endsWith("warns") ? "warns here" : typeof v === "number" ? v.toFixed(2) : v)} />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <ReferenceLine y={0.5} stroke={UI.muted} strokeDasharray="3 3" />
          {f.breaches.map((b, i) => (
            <ReferenceArea key={`rb${i}`} x1={b.t0} x2={Math.max(b.t1, b.t0 + 1)} fill={C.red} fillOpacity={0.18} />
          ))}
          <Line dataKey="base" name="Trend check risk" stroke={COLOR.base} dot={false} strokeWidth={2} isAnimationActive={false} />
          <Line dataKey="model" name="Model risk" stroke={COLOR.model} dot={false} strokeWidth={2} isAnimationActive={false} />
          <Scatter dataKey="warnBase" name="Trend check warns" fill={COLOR.base} shape="triangle" isAnimationActive={false} />
          <Scatter dataKey="warnModel" name="Model warns" fill={COLOR.model} shape="diamond" isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <p className="muted ss-note">Red: a rule broken. Grey: the made-up pilot wasn't checking the instruments (an attention
        lapse). Risk 0.5 = warning level; ▲ / ◆ = where each would have warned (never said).
        Phases: {phases.map((p) => `${p.p.replace(/_/g, " ").toLowerCase()} ${p.t}s`).join(" · ")}</p>
      {f.breaches.length > 0 && (
        <table className="pg-table mlt-table">
          <thead><tr><th>Breach</th><th>At</th><th>Worst</th><th>Why</th><th>Trend check</th><th>Model</th></tr></thead>
          <tbody>
            {f.breaches.map((b, i) => (
              <tr key={i}><td>{b.rule}{b.overridden && <span className="muted"> (instructor: not a breach)</span>}</td>
                <td>{b.t0} s</td><td>{b.peak}</td><td>{b.cause}</td>
                <td>{b.caught_base ? "warned" : "–"}</td><td>{b.caught_model ? "warned" : "–"}</td></tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
