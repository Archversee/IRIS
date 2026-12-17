import { useEffect, useRef, useState } from "react";
import { mediaUrl } from "../api/mavisApi.js";
import { useFace } from "../voice/faceSync.js";

// Idle-loop avatar video, muted (autoplay requires it), with a speaking
// glow driven by state.speaking. While MAVIS's voice is actually playing
// (voice/faceSync.js, set by useInstructorVoice), a talking loop plays over
// the idle loop instead -- TALK_VIDEO, muted: the sound is the voice's own
// audio -- and fades back to the idle loop when MAVIS stops talking.
// A sentence MAVIS sent with a lip-sync clip (MuseTalk, MAVIS voice/lipsync.py)
// shows that clip instead, kept on the audio's position so the lips stay on the
// words however late either started. Between sentences the last frame is held
// (HOLD_MS) rather than dropping to the idle loop, and a new clip only replaces
// the old one once it is actually playing: no idle flashes in between. A new clip
// fades in over what was showing (CSS .is-front), so the small jump in the avatar's
// pose from one sentence to the next (each clip starts at the loop's first frame)
// reads as a quick dissolve, not a pop.
// Falls back to a plain placeholder if no avatar video is configured on
// disk, rather than showing a browser's broken-video icon.
const TALK_VIDEO = "/media/avatar/intro.mp4";
const SEEK_IF_OFF_S = 0.25;    // further apart than this: jump the video to the audio
const NUDGE_RATE = 0.5;        // closer: speed the video up / slow it down to catch up
// The clips are drawn on a 400-frame loop: the first 8 s of idle.mp4 played forward
// then backward (MuseTalk's avatar, 25 fps). The idle loop is that same loop
// (idle_cycle.mp4, made from idle.mp4), so a frame number means the same pose in both:
// a clip begins on frame `phase` (MAVIS picks it: where the last sentence ended, or where
// the idle loop will have got to), and where a clip stops the idle loop picks up on the same frame.
const IDLE_VIDEO = "/media/avatar/idle_cycle.mp4";
const IDLE_FALLBACK = "/media/avatar/idle.mp4";   // if idle_cycle.mp4 is missing (MAVIS tools/make_idle_cycle.py makes it)
const LOOP_FRAMES = 400;
const CLIP_FPS = 25;

const CUT_FRAMES = 6;     // a new clip beginning within this many frames (0.24 s) of the picture replaces it with a plain cut:
                          // blending two different mouths only makes a ghost, so it dissolves in only when the poses differ
const loopDist = (a, b) => { const d = Math.abs(a - b) % LOOP_FRAMES; return Math.min(d, LOOP_FRAMES - d); };

// idle_cycle.mp4's time showing the same frame as `t` seconds into a clip that began on frame `phase`
function idleTimeAt(t, phase = 0) {
  return ((phase + Math.floor(t * CLIP_FPS)) % LOOP_FRAMES) / CLIP_FPS;
}

const HOLD_MS = 1200;          // after the last sentence: stay "talking" this long, so a gap between sentences never shows idle

export default function AvatarBox({ speaking }) {
  const videoRef = useRef(null);
  const talkRef = useRef(null);
  const clipRefs = [useRef(null), useRef(null)];   // two clip players, used in turn: the old clip stays up until the new one plays
  const frontRef = useRef(0);
  const phaseRef = useRef(0);                   // the loop frame the front clip began on
  const holdTimer = useRef(0);
  const [broken, setBroken] = useState(false);
  const [idleSrc, setIdleSrc] = useState(IDLE_VIDEO);
  const [hold, setHold] = useState(false);          // the face layers are up (a sentence is playing, or just was)
  const [shown, setShown] = useState(null);         // what the layers show: "talk" loop, a lip-sync "clip", or nothing yet
  const [front, setFront] = useState(0);
  const [cut, setCut] = useState(false);          // the front clip replaced the picture with a cut (no dissolve)
  const holdRef = useRef(false);
  const shownRef = useRef(null);
  const face = useFace();
  const clip = face?.video || null;

  const show = (k) => { shownRef.current = k; setShown(k); };

  useEffect(() => {
    videoRef.current?.play().catch(() => {}); // autoplay can be blocked until a user gesture
    return () => clearTimeout(holdTimer.current);
  }, []);

  // speech on: layers up at once. Speech off: wait HOLD_MS (the next sentence may be
  // about to start), then fade out to the idle loop, on the same pose the clip ended on.
  useEffect(() => {
    if (face) {
      clearTimeout(holdTimer.current);
      if (!holdRef.current) { holdRef.current = true; show(null); setHold(true); }
      return;
    }
    clearTimeout(holdTimer.current);
    holdTimer.current = setTimeout(() => {
      const idle = videoRef.current;
      const v = clipRefs[frontRef.current].current;
      if (shownRef.current === "clip" && idle && v) idle.currentTime = idleTimeAt(v.currentTime, phaseRef.current);
      holdRef.current = false;
      setHold(false);
    }, HOLD_MS);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [face]);

  // the talking loop: carries on from where it was, so sentences don't all start alike
  const talkOn = hold && shown === "talk";
  useEffect(() => {
    const t = talkRef.current;
    if (!t) return;
    if (talkOn) t.play().catch(() => {});
    else t.pause();
  }, [talkOn]);

  // a sentence's own lip-sync clip
  useEffect(() => {
    if (!face) { clipRefs[frontRef.current].current?.pause(); return; }   // hold the last frame
    if (!clip) { clipRefs[frontRef.current].current?.pause(); show("talk"); return; }
    const next = 1 - frontRef.current;
    const v = clipRefs[next].current;
    if (!v) return;
    const a = face.audio;
    const phase0 = face.phase ?? 0;
    let raf = 0;
    v.src = clip;
    v.currentTime = 0;
    v.playbackRate = 1;
    const follow = () => {
      raf = requestAnimationFrame(follow);
      if (v.readyState < 2) return;                    // not loaded yet: what was showing stays
      if (a.paused || a.ended) { if (!v.paused) v.pause(); return; }
      const off = a.currentTime - v.currentTime;
      if (Math.abs(off) > SEEK_IF_OFF_S || v.ended) v.currentTime = Math.min(a.currentTime, v.duration || a.currentTime);
      else v.playbackRate = Math.min(1.1, Math.max(0.9, 1 + off * NUDGE_RATE));
      if (v.paused && !v.ended) v.play().catch(() => {});
    };
    const shownNow = () => {                           // the new clip is on screen: swap, old one goes underneath
      const prev = clipRefs[frontRef.current].current;
      const idle = videoRef.current;
      let seamless = false;                            // does it begin where the picture is?
      if (shownRef.current === "clip" && prev) {
        seamless = loopDist((phaseRef.current + Math.floor(prev.currentTime * CLIP_FPS)) % LOOP_FRAMES, phase0) <= CUT_FRAMES;
      } else if (shownRef.current !== "talk" && idle) {
        seamless = loopDist(Math.round(idle.currentTime * CLIP_FPS) % LOOP_FRAMES, phase0) <= CUT_FRAMES;
      }
      setCut(seamless);
      clipRefs[frontRef.current].current?.pause();
      frontRef.current = next;
      phaseRef.current = phase0;
      setFront(next);
      show("clip");
    };
    const failed = () => { if (!shownRef.current || shownRef.current === "clip") show("talk"); };   // no clip after all: talking loop
    v.addEventListener("playing", shownNow, { once: true });
    v.addEventListener("error", failed);
    raf = requestAnimationFrame(follow);
    return () => {
      cancelAnimationFrame(raf);
      v.removeEventListener("playing", shownNow);
      v.removeEventListener("error", failed);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip, face?.seq]);

  return (
    <div className={"mavis-avatar" + (speaking || hold ? " is-speaking" : "")}>   {/* glow held through the gaps between sentences too */}
      {broken ? (
        <div className="mavis-avatar__placeholder">MAVIS</div>
      ) : (
        <>
          <video
            ref={videoRef}
            src={mediaUrl(idleSrc)}
            loop
            muted
            playsInline
            onError={() => (idleSrc === IDLE_VIDEO ? setIdleSrc(IDLE_FALLBACK) : setBroken(true))}
          />
          <div className={"mavis-avatar__faces" + (hold ? " is-on" : "")}>
            <video
              ref={talkRef}
              className={"mavis-avatar__face" + (talkOn ? " is-on" : "")}
              src={mediaUrl(TALK_VIDEO)}
              loop
              muted
              playsInline
              preload="auto"
              aria-hidden="true"
            />
            {[0, 1].map((i) => (
              <video
                key={i}
                ref={clipRefs[i]}
                className={"mavis-avatar__face" + (shown === "clip" ? (i === front ? " is-on is-front" + (cut ? " is-cut" : "") : " is-on") : "")}
                muted
                playsInline
                preload="auto"
                aria-hidden="true"
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
