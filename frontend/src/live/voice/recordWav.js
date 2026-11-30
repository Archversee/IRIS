// Push-to-talk recording for MAVIS's /voice/ptt (Whisper wants 16 kHz mono
// WAV). Ported from the original MAVIS page's recordMicWav()/encodeWav().

export function encodeWav(samples, sampleRate) {
  const n = samples.length;
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, sampleRate, true); v.setUint32(28, sampleRate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, n * 2, true);
  let o = 44;
  for (let i = 0; i < n; i++, o += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(o, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

/**
 * Record from the mic until `stopSignal` resolves (or maxMs passes).
 * Resolves {blob, peak, durationMs}; rejects with err.code mic_denied |
 * mic_error | mic_insecure (browsers only allow the mic on https/localhost).
 */
export function recordMicWav({ maxMs = 20000, stopSignal = null, onReady = null } = {}) {
  return new Promise(async (resolve, reject) => {
    if (!navigator.mediaDevices?.getUserMedia) {
      reject(Object.assign(new Error("mic"), { code: "mic_insecure" }));
      return;
    }
    // The audio engine is made and started before the first await, while this is
    // still the tap/click that began the recording: iOS Safari leaves one created
    // later suspended, so it records nothing. Ask for 16 kHz (Whisper's rate).
    const AC = window.AudioContext || window.webkitAudioContext;
    let ctx = null;
    try { ctx = new AC({ sampleRate: 16000 }); } catch { try { ctx = new AC(); } catch { /* below */ } }
    ctx?.resume().catch(() => {});
    const closeCtx = () => { try { ctx?.close(); } catch { /* fine */ } };
    let stream;
    try {
      // Raw mic with the browser's automatic gain: echo cancellation and noise
      // suppression can flatten some Windows/headset inputs to pure silence (and
      // there is no speaker echo to cancel here). Fall back to the plain default.
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: true, channelCount: 1 },
        });
      } catch (e) {
        if (e?.name === "NotAllowedError" || e?.name === "SecurityError") throw e;
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      }
    } catch (e) {
      closeCtx();
      reject(Object.assign(new Error("mic"), { code: e?.name === "NotAllowedError" ? "mic_denied" : "mic_error" }));
      return;
    }
    const track = stream.getAudioTracks()[0];
    const device = track ? `${track.label || "unnamed input"}${track.muted ? " (muted by system)" : ""}` : "no input";
    // Falls back to the device rate: Firefox refuses to connect a mic stream to
    // a context at another rate.
    let src;
    try {
      src = ctx.createMediaStreamSource(stream);
    } catch {
      closeCtx();
      try {
        ctx = new AC();
        src = ctx.createMediaStreamSource(stream);
      } catch {
        stream.getTracks().forEach((t) => t.stop());
        reject(Object.assign(new Error("mic"), { code: "mic_error" }));
        return;
      }
    }
    try { await ctx.resume(); } catch { /* fine */ }
    const sr = ctx.sampleRate || 16000;
    const chunks = [];
    let peak = 0;
    let maxAbs = 0;
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    proc.onaudioprocess = (ev) => {
      const input = ev.inputBuffer.getChannelData(0);
      chunks.push(new Float32Array(input));
      for (let i = 0; i < input.length; i++) { const a = Math.abs(input[i]); if (a > maxAbs) maxAbs = a; }
      let s = 0;
      for (let i = 0; i < input.length; i++) s += input[i] * input[i];
      peak = Math.max(peak, Math.sqrt(s / Math.max(1, input.length)));
    };
    const mute = ctx.createGain();
    mute.gain.value = 0;
    src.connect(proc); proc.connect(mute); mute.connect(ctx.destination);
    try { onReady?.(); } catch { /* UI cue only */ }
    // An audio engine the browser left suspended delivers no samples at all, however
    // long the button is held: nudge it awake if nothing has arrived shortly after start
    const wake = setTimeout(() => { if (!chunks.length) ctx.resume().catch(() => {}); }, 300);

    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      clearTimeout(wake);
      try { proc.disconnect(); src.disconnect(); } catch { /* fine */ }
      stream.getTracks().forEach((t) => t.stop());
      const total = chunks.reduce((n, c) => n + c.length, 0);
      let out = new Float32Array(total);
      let o = 0;
      for (const c of chunks) { out.set(c, o); o += c.length; }
      // A quiet mic: bring the loudest sample up to ~0.5 (at most 30x) so the gate and
      // Whisper get a usable signal. A truly silent input stays silent.
      if (maxAbs > 0.002 && maxAbs < 0.3) {
        const g = Math.min(30, 0.5 / maxAbs);
        for (let i = 0; i < out.length; i++) out[i] *= g;
        peak *= g;
      }
      let outSr = sr;
      if (Math.abs(sr - 16000) > 50) {          // resample toward 16 kHz
        const nOut = Math.max(1, Math.round(out.length * 16000 / sr));
        const res = new Float32Array(nOut);
        for (let i = 0; i < nOut; i++) {
          const x = i * (out.length - 1) / Math.max(1, nOut - 1);
          const i0 = Math.floor(x), i1 = Math.min(out.length - 1, i0 + 1);
          res[i] = out[i0] * (1 - (x - i0)) + out[i1] * (x - i0);
        }
        out = res;
        outSr = 16000;
      }
      const engine = `${ctx.state}, ${chunks.length} blocks`;
      ctx.close().catch(() => {});
      resolve({ blob: encodeWav(out, outSr), peak, durationMs: (out.length / outSr) * 1000, engine, device, maxAbs });
    };
    const timer = setTimeout(finish, maxMs);
    stopSignal?.then(() => { clearTimeout(timer); finish(); }).catch(() => {});
  });
}

export const VOICE_REASONS = {
  too_short: "That was too short. Wait for \"Speak now\", then hold the button while you talk.",
  low_level: "The microphone is giving no signal. It may be muted or the wrong input is selected: check Windows Settings > Sound > Input, and the site's microphone choice in the browser (padlock icon).",
  silence: "Couldn't hear you. Speak a little louder and try again.",
  bad_audio: "Couldn't read the recording. Check the microphone and try again.",
  speaker_reject: "Voice not recognised. Only the enrolled trainee can ask by voice.",
  empty: "Couldn't understand that. Try again, a little clearer.",
  chat_disabled: "Chat is disabled in this mode.",
  stt_unavailable: "Speech recognition isn't ready yet. Give it a minute after MAVIS starts.",
  stt_timeout: "Speech recognition took too long. Try again in a moment.",
  mic_denied: "Microphone permission denied. Allow the mic in the browser, then try again.",
  mic_error: "Couldn't open the microphone.",
  mic_insecure: "The browser only allows the microphone on a secure page. On a tablet open the https address the launcher prints (https://<sim-pc-ip>:3443), not http://…:3000.",
};
