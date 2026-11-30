// Hands-free listening for "Hey Mavis". The mic stays open; a simple energy
// detector that follows the room's noise level cuts what it hears into
// utterances (speech, then ~0.8 s of quiet), and each one goes to MAVIS's
// /voice/wake as a 16 kHz WAV. MAVIS's Whisper decides whether it began with
// "Hey Mavis"; everything else is dropped there. While isPaused() is true
// (MAVIS talking, push-to-talk held, a chime playing) nothing is collected,
// so MAVIS never hears herself.
import { encodeWav } from "./recordWav.js";

const PREROLL_MS = 450;     // kept from before speech starts: the "h" of "hey"
const START_MS = 110;       // this long above the start level counts as speech
const END_QUIET_MS = 650;   // this much quiet ends an utterance (push-to-talk ends on release;
                            // much shorter and a breath mid-question splits it in two)
const MIN_VOICED_MS = 250;  // shorter blips (a click, a cough) are not sent
const RESUME_HOLDOFF_MS = 450; // after a pause: the tail of MAVIS's sentence

function toWav16k(chunks, sr) {
  const total = chunks.reduce((n, c) => n + c.length, 0);
  let out = new Float32Array(total);
  let o = 0;
  for (const c of chunks) { out.set(c, o); o += c.length; }
  let maxAbs = 0;
  for (let i = 0; i < out.length; i++) { const a = Math.abs(out[i]); if (a > maxAbs) maxAbs = a; }
  if (maxAbs > 0.002 && maxAbs < 0.3) {          // quiet mic: same lift as push-to-talk
    const g = Math.min(30, 0.5 / maxAbs);
    for (let i = 0; i < out.length; i++) out[i] *= g;
  }
  if (Math.abs(sr - 16000) > 50) {
    const nOut = Math.max(1, Math.round(out.length * 16000 / sr));
    const res = new Float32Array(nOut);
    for (let i = 0; i < nOut; i++) {
      const x = i * (out.length - 1) / Math.max(1, nOut - 1);
      const i0 = Math.floor(x), i1 = Math.min(out.length - 1, i0 + 1);
      res[i] = out[i0] * (1 - (x - i0)) + out[i1] * (x - i0);
    }
    out = res;
  }
  return encodeWav(out, 16000);
}

/**
 * Start listening. Call it from a tap/click the first time (iOS only lets an
 * audio engine made inside a gesture run). Resolves {stop, resume, chime, state}
 * or rejects with err.code mic_denied | mic_error | mic_insecure.
 *   onUtterance(blob, {startedAt, endedAt, durationMs})  one stretch of speech
 *   isPaused()                                  checked every audio block
 *   onEnded()                                   the mic went away (unplugged)
 */
export async function startWakeListener({ onUtterance, isPaused = () => false, onEnded = null, maxMs = 12000 }) {
  if (!navigator.mediaDevices?.getUserMedia) throw Object.assign(new Error("mic"), { code: "mic_insecure" });
  const AC = window.AudioContext || window.webkitAudioContext;
  let ctx = null;
  try { ctx = new AC({ sampleRate: 16000 }); } catch { ctx = new AC(); }
  ctx.resume().catch(() => {});
  let stream;
  try {
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: true, channelCount: 1 },
      });
    } catch (e) {
      if (e?.name === "NotAllowedError" || e?.name === "SecurityError") throw e;
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
  } catch (e) {
    ctx.close().catch(() => {});
    throw Object.assign(new Error("mic"), { code: e?.name === "NotAllowedError" ? "mic_denied" : "mic_error" });
  }
  let src;
  try {
    src = ctx.createMediaStreamSource(stream);
  } catch {                                    // Firefox: mic and context must share a rate
    ctx.close().catch(() => {});
    ctx = new AC();
    src = ctx.createMediaStreamSource(stream);
  }
  const sr = ctx.sampleRate || 16000;
  const proc = ctx.createScriptProcessor(1024, 1, 1);
  const mute = ctx.createGain();
  mute.gain.value = 0;
  src.connect(proc); proc.connect(mute); mute.connect(ctx.destination);

  let floor = 0.003;          // running noise level
  let preroll = [];           // [Float32Array] covering ~PREROLL_MS
  let prerollMs = 0;
  let loudMs = 0;
  let seg = null;             // {chunks, ms, voicedMs, quietMs, startedAt}
  let holdoffUntil = 0;
  let wasPaused = false;

  const reset = () => { seg = null; preroll = []; prerollMs = 0; loudMs = 0; };

  proc.onaudioprocess = (ev) => {
    const input = ev.inputBuffer.getChannelData(0);
    const frameMs = (input.length / sr) * 1000;
    const now = Date.now();
    if (isPaused()) { wasPaused = true; reset(); return; }
    if (wasPaused) { wasPaused = false; holdoffUntil = now + RESUME_HOLDOFF_MS; }
    if (now < holdoffUntil) return;

    let s = 0;
    for (let i = 0; i < input.length; i++) s += input[i] * input[i];
    const level = Math.sqrt(s / Math.max(1, input.length));
    const startLvl = Math.max(0.006, floor * 3.5);
    const keepLvl = Math.max(0.004, floor * 2);
    const frame = new Float32Array(input);

    if (!seg) {
      floor += (level - floor) * (level < floor ? 0.2 : 0.015);
      floor = Math.max(0.0005, Math.min(0.05, floor));
      preroll.push(frame); prerollMs += frameMs;
      while (prerollMs - frameMs > PREROLL_MS && preroll.length > 1) { preroll.shift(); prerollMs -= frameMs; }
      loudMs = level > startLvl ? loudMs + frameMs : 0;
      if (loudMs >= START_MS) {
        seg = { chunks: preroll, ms: prerollMs, voicedMs: loudMs, quietMs: 0, startedAt: now - loudMs };
        preroll = []; prerollMs = 0; loudMs = 0;
      }
      return;
    }
    seg.chunks.push(frame);
    seg.ms += frameMs;
    if (level > keepLvl) { seg.voicedMs += frameMs; seg.quietMs = 0; } else seg.quietMs += frameMs;
    if (seg.quietMs >= END_QUIET_MS || seg.ms >= maxMs) {
      const done = seg;
      reset();
      if (done.voicedMs >= MIN_VOICED_MS) {
        try { onUtterance(toWav16k(done.chunks, sr), { startedAt: done.startedAt, endedAt: now, durationMs: done.ms }); }
        catch { /* the caller's problem; keep listening */ }
      }
    }
  };

  const track = stream.getAudioTracks()[0];
  if (track) track.onended = () => onEnded?.();

  let stopped = false;
  return {
    state: () => ctx.state,
    resume: () => ctx.resume().catch(() => {}),
    // a short tone through the same (already unlocked) audio engine
    chime(freqs = [660, 990], ms = 110) {
      try {
        let t = ctx.currentTime + 0.01;
        for (const f of freqs) {
          const osc = ctx.createOscillator();
          const g = ctx.createGain();
          osc.frequency.value = f;
          g.gain.setValueAtTime(0.0001, t);
          g.gain.exponentialRampToValueAtTime(0.25, t + 0.015);
          g.gain.exponentialRampToValueAtTime(0.0001, t + ms / 1000);
          osc.connect(g); g.connect(ctx.destination);
          osc.start(t); osc.stop(t + ms / 1000 + 0.02);
          t += ms / 1000;
        }
      } catch { /* no chime: the button still shows it */ }
    },
    stop() {
      if (stopped) return;
      stopped = true;
      try { proc.disconnect(); src.disconnect(); mute.disconnect(); } catch { /* fine */ }
      stream.getTracks().forEach((t) => t.stop());
      ctx.close().catch(() => {});
    },
  };
}
