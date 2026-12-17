// The whole-flight strip and the guided replay's controls (docs/SIGNOFF_QUEUE.md §5.1),
// under Review's timeline chart when the flight is opened from the Sign-off queue. Lined up
// with the chart's time axis: every checklist item (hollow once answered), every broken
// rule's stretch, and the parts already shown, shaded. Click anywhere on it to go there.
import { REPLAY_SPEEDS } from "./useGuidedReplay.js";

// clicking these mustn't take the keyboard focus: the checklist's keys (1-6, Space, Enter)
// have to keep working, and Enter on a focused button would press it again
const keepFocus = (e) => e.preventDefault();

const KIND_COLOR = {
  breach: "#ff5c5c", callout: "var(--rev-violet)", rule_assess: "var(--rev-amber)",
  debrief: "var(--rev-teal)", data: "var(--rev-muted)", focus: "var(--rev-cyan)",
};
const KIND_LABEL = { breach: "Breach", callout: "Callout", rule_assess: "To assess", debrief: "Debrief", data: "Data", focus: "Focus" };

function titleOf(it) {
  const c = it.context || {};
  return c.title || c.message || c.label || c.text || KIND_LABEL[it.kind];
}

export default function ReplayStrip({ minT, maxT, items, breaches, seen, share, toT, onSeek, replay }) {
  const span = maxT - minT;
  if (!(span > 0)) return null;
  const pct = (t) => `${Math.min(100, Math.max(0, ((t - minT) / span) * 100))}%`;
  const width = (a, b) => `${Math.max(0.15, ((Math.min(b, maxT) - Math.max(a, minT)) / span) * 100)}%`;
  const st = replay.status;
  const statusText = !st ? null
    : st.kind === "done" ? "Replay finished"
    : st.kind === "waiting" ? `Waiting for your answer: ${KIND_LABEL[st.item.kind]} · ${titleOf(st.item)}`
    : st.kind === "slow" ? `Normal speed for: ${KIND_LABEL[st.item.kind]} · ${titleOf(st.item)}`
    : `${replay.choice}× through the rest`;

  const onClick = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    onSeek(minT + ((e.clientX - r.left) / r.width) * span);
  };

  return (
    <div className="rs">
      <div className="rs-bar-row">
        <div className="rs-bar" onClick={onClick} role="slider" aria-label="Whole flight: click to go there"
          aria-valuemin={0} aria-valuemax={Math.round(span)} tabIndex={-1}>
          {seen.map(([a, b], i) => (
            <span key={`s${i}`} className="rs-seen" style={{ left: pct(a), width: width(a, b) }} />
          ))}
          {breaches.map((v, i) => (
            <span key={`b${i}`} className="rs-breach" style={{ left: pct(v.a), width: width(v.a, v.b) }} title={v.title} />
          ))}
          {items.filter((it) => it.t != null).map((it) => (
            <span key={it.id} className={"rs-item" + (it.answer != null ? " is-answered" : "")}
              style={{ left: pct(toT(it.t)), "--c": KIND_COLOR[it.kind] }}
              title={`${KIND_LABEL[it.kind]}: ${titleOf(it)}${it.answer != null ? " (answered)" : ""}`} />
          ))}
        </div>
      </div>
      <div className="rs-controls">
        {replay.on ? (
          <button type="button" className="tl-btn rs-go is-on" onMouseDown={keepFocus} onClick={replay.stop}
            title="Stop the replay (the flight stays where it is)">■ Stop replay</button>
        ) : (
          <button type="button" className="tl-btn rs-go" onMouseDown={keepFocus} onClick={replay.start}
            title="Play the whole flight fast, slowing to normal speed 10 s before each item still to answer and pausing for the answer">
            ▶ Replay whole flight
          </button>
        )}
        <select className="tl-speed" value={replay.choice}
          onChange={(e) => { replay.setChoice(+e.target.value); e.target.blur(); }}
          title="Replay speed between the items">
          {REPLAY_SPEEDS.map((s) => <option key={s} value={s}>{s}×</option>)}
        </select>
        {statusText && <span className={"rs-status" + (st.kind === "waiting" ? " is-waiting" : "")}>{statusText}</span>}
        <span className="rs-legend">
          <i className="rs-key rs-key--item" /> to answer <i className="rs-key rs-key--breach" /> broken rule
          <i className="rs-key rs-key--seen" /> seen
        </span>
        {share != null && <span className="rs-share" title="How much of the flight you've been shown while it played">
          Seen {Math.round(share * 100)} %</span>}
      </div>
    </div>
  );
}
