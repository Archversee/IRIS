import { useCallback, useEffect, useRef, useState } from "react";
import { mavisApi } from "../api/mavisApi.js";
import { startWakeListener } from "../voice/wakeListener.js";
import { useFace } from "../voice/faceSync.js";

// Hands-free "Hey Mavis" for the instructor chat (voice/wakeListener.js does the
// listening, MAVIS's /voice/wake the recognising). Two ways to ask:
//   "Hey Mavis, what's my target speed on final?"   -> straight to the chat
//   "Hey Mavis."  (rising chime)  "What's my target speed on final?"
// After a bare "Hey Mavis" the next thing said within followupMs is the question;
// silence until then ends it (falling chime). Listening pauses while MAVIS talks
// (here or on the PC speakers) and while push-to-talk is held.
// The on/off choice is remembered on this device.
//   status: off | starting | listening | armed | error
const PREF_KEY = "mavis.handsFree";
const readPref = () => { try { return localStorage.getItem(PREF_KEY) === "1"; } catch { return false; } };
const writePref = (on) => { try { localStorage.setItem(PREF_KEY, on ? "1" : "0"); } catch { /* fine */ } };

export function useHandsFree({ paused = false, mavisSpeaking = false, speakerName = "", onError = () => {} }) {
  const [status, setStatus] = useState("off");
  const listenerRef = useRef(null);
  const armedUntil = useRef(0);
  const armTimer = useRef(null);
  const chimeUntil = useRef(0);
  const queue = useRef([]);                     // clips heard while one is with MAVIS
  const sending = useRef(false);
  const followupMs = useRef(8000);
  const startingRef = useRef(false);
  const face = useFace();                       // MAVIS's voice playing in this browser

  const pausedRef = useRef(false);
  pausedRef.current = paused || mavisSpeaking || !!face;
  const errRef = useRef(onError);
  errRef.current = onError;
  const nameRef = useRef(speakerName);
  nameRef.current = speakerName;

  const chime = useCallback((freqs) => {
    chimeUntil.current = Date.now() + 350;
    listenerRef.current?.chime(freqs);
  }, []);

  const disarm = useCallback((tone) => {
    clearTimeout(armTimer.current);
    armedUntil.current = 0;
    if (tone) chime([700, 470]);
    if (listenerRef.current) setStatus("listening");
  }, [chime]);

  const handle = useCallback(async ({ blob, startedAt, endedAt }) => {
    const armed = startedAt <= armedUntil.current;
    const ac = new AbortController();
    const t = setTimeout(() => ac.abort(), 45000);
    try {
      const j = await mavisApi.voiceWake(blob, {
        armed, name: nameRef.current, signal: ac.signal, waitedMs: Math.max(0, Date.now() - endedAt),
      });
      if (!listenerRef.current) return;
      if (j?.ok && j.wake) {
        chime([660, 990]);
        armedUntil.current = Date.now() + followupMs.current;
        setStatus("armed");
        clearTimeout(armTimer.current);
        armTimer.current = setTimeout(() => disarm(true), followupMs.current + 1500);
      } else if (j?.ok && j.text) {
        disarm(false);                        // asked: the question shows up in the chat
      } else if (j?.reason === "speaker_reject" && armed) {
        disarm(true);
      } else if (j?.reason === "stt_unavailable") {
        errRef.current("Speech recognition isn't ready yet. Give it a minute after MAVIS starts.");
      }
    } catch { /* MAVIS unreachable for a moment: keep listening */ }
    finally { clearTimeout(t); }
  }, [chime, disarm]);

  // One clip with MAVIS at a time. If more pile up behind it (cockpit noise picked
  // up just before the question), the oldest go: the newest is what was just said,
  // and it must not wait behind stale noise. Two are kept, so a bare "Hey Mavis"
  // and the question after it both still get through.
  const pump = useCallback(async () => {
    if (sending.current) return;
    sending.current = true;
    try {
      while (queue.current.length) await handle(queue.current.shift());
    } finally {
      sending.current = false;
    }
  }, [handle]);

  const onUtterance = useCallback((blob, { startedAt, endedAt }) => {
    queue.current.push({ blob, startedAt, endedAt });
    while (queue.current.length > 2) queue.current.shift();
    pump();
  }, [pump]);

  const stop = useCallback(() => {
    queue.current = [];
    clearTimeout(armTimer.current);
    armedUntil.current = 0;
    listenerRef.current?.stop();
    listenerRef.current = null;
    setStatus("off");
  }, []);

  // call from a tap the first time on iOS (see wakeListener.js)
  const start = useCallback(async () => {
    if (listenerRef.current || startingRef.current) return;
    startingRef.current = true;
    setStatus("starting");
    try {
      const l = await startWakeListener({
        onUtterance,
        isPaused: () => pausedRef.current || Date.now() < chimeUntil.current,
        onEnded: () => { stop(); errRef.current("The microphone was disconnected. Hands-free is off."); },
      });
      listenerRef.current = l;
      setStatus("listening");
      mavisApi.voiceConfig()
        .then((c) => { if (c?.wake_followup_seconds) followupMs.current = c.wake_followup_seconds * 1000; })
        .catch(() => {});
    } catch (e) {
      setStatus("error");
      writePref(false);
      errRef.current(e?.code === "mic_denied" ? "Microphone permission denied. Allow the mic in the browser, then try again."
        : e?.code === "mic_insecure" ? "Hands-free needs the secure page (https://<sim-pc-ip>:3443)."
        : "Couldn't open the microphone.");
      setTimeout(() => setStatus((s) => (s === "error" ? "off" : s)), 4000);
    } finally {
      startingRef.current = false;
    }
  }, [onUtterance, stop]);

  const toggle = useCallback(() => {
    if (listenerRef.current || startingRef.current) { writePref(false); stop(); }
    else { writePref(true); start(); }
  }, [start, stop]);

  // Turned on last time: start again. A browser that wants a tap first (iOS)
  // leaves the audio engine suspended until the next touch anywhere on the page.
  useEffect(() => {
    if (readPref()) start();
    const wake = () => { if (listenerRef.current && listenerRef.current.state() !== "running") listenerRef.current.resume(); };
    document.addEventListener("pointerdown", wake);
    return () => { document.removeEventListener("pointerdown", wake); stop(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return { status, on: status === "listening" || status === "armed" || status === "starting", toggle };
}
