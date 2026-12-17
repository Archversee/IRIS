// MAVIS's voice in Review, in step with the playhead (backend app/voice.py).
//
// MAVIS keeps each sentence it said with the flight: the audio, when the trainee
// heard it (the first device that played it: the sim PC page usually, the tablet
// about a second later), and whether a more urgent line cut it off. Playing the
// flight here plays each sentence from when it was heard, stops it where it was
// cut off, and shows it as a caption. Above MAX_VOICE_SPEED the voice is silent
// (it would be gibberish) and only the captions show. A flight recorded before
// the voice was kept has MAVIS's lines as text only: captions, no audio.
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client.js";

const MAX_VOICE_SPEED = 2;      // faster than this: captions only
const RESEEK_S = 0.35;          // the audio drifted this far from the playhead: put it back
const CAPTION_HOLD_S = 1.5;     // a caption stays up this long after the sentence ends
const VOICE_KEY = "reviewVoiceOn";

function loadOn() {
  try { return localStorage.getItem(VOICE_KEY) !== "0"; } catch { return true; }
}

export function useMavisVoice({ id, flightStartMs, curT, playing, speed }) {
  const [data, setData] = useState(null);
  const [on, setOn] = useState(loadOn);
  const audioRef = useRef(null);
  if (!audioRef.current && typeof Audio !== "undefined") audioRef.current = new Audio();

  useEffect(() => {
    let alive = true;
    api.sessionVoice(id).then((d) => alive && setData(d)).catch(() => alive && setData({ source: "none", clips: [] }));
    return () => { alive = false; };
  }, [id]);
  useEffect(() => { try { localStorage.setItem(VOICE_KEY, on ? "1" : "0"); } catch { /* private mode */ } }, [on]);

  // flight-relative times: rel = when it was heard, len = how much of it was heard
  const clips = useMemo(() => {
    if (!data?.clips?.length || !flightStartMs) return [];
    return data.clips
      .filter((c) => c.t != null && c.status !== "not_said")
      .map((c) => ({ ...c, rel: c.t - flightStartMs / 1000, len: c.status === "text_only" ? c.dur_s : c.played_s }))
      .sort((a, b) => a.rel - b.rel);
  }, [data, flightStartMs]);

  // the sentence being said at the playhead (the later one if two overlap)
  let active = null;
  for (const c of clips) {
    if (c.rel > curT) break;
    if (c.len > 0 && curT < c.rel + c.len) active = c;
  }

  // play it, from the right place
  const audible = on && playing && speed <= MAX_VOICE_SPEED && active?.audio_url;
  useEffect(() => {
    const a = audioRef.current;
    if (!a) return;
    if (!audible) { if (!a.paused) a.pause(); return; }
    const want = curT - active.rel;
    if (a.dataset.seq !== String(active.seq)) {
      a.dataset.seq = String(active.seq);
      a.src = active.audio_url;
      const start = () => { a.currentTime = Math.max(0, curT - active.rel); };
      if (a.readyState >= 1) start(); else a.addEventListener("loadedmetadata", start, { once: true });
    } else if (Math.abs(a.currentTime - want) > RESEEK_S * Math.max(1, speed)) {
      a.currentTime = Math.max(0, want);
    }
    a.playbackRate = speed;
    if (a.paused) a.play().catch(() => {});
  }, [audible, active?.seq, curT, speed]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => () => { audioRef.current?.pause(); }, []);

  // the caption: what MAVIS is saying (or just said), and whether it was cut off there
  let caption = null;
  for (const c of clips) {
    if (c.rel > curT) break;
    const end = c.rel + Math.max(c.len, 0.5);
    if (curT < end + CAPTION_HOLD_S) {
      caption = { seq: c.seq, text: c.text, cut: c.status === "cut" && curT >= end, cutBy: c.cut_by_label,
                  textOnly: c.status === "text_only" };
    }
  }

  return {
    source: data?.source || "none",
    hasAudio: clips.some((c) => c.audio_url),
    on, setOn,
    caption,
    silentForSpeed: on && playing && speed > MAX_VOICE_SPEED,
  };
}
