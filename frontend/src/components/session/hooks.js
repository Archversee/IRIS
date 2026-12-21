import { useEffect, useRef, useState } from "react";
import { VIDEO_SYNC_TOLERANCE, VIDEO_SYNC_TOLERANCE_PLAYING } from "./constants.js";

// How far a playing video may drift from the playhead before it's put back. Fast playback (4x,
// 8x: skimming, the sign-off replay) gets more room: a browser can't keep a recording within
// 0.75 s at 8x, and every put-back is a seek that stalls it again (it crawled below 1x).
function playingTolerance(speed) {
  return VIDEO_SYNC_TOLERANCE_PLAYING * Math.max(1, speed / 2);
}

export function useSyncedVideo(ref, src, offsetSec, curT, playing, speed) {
  // Dragging across the timeline updates curT on every mousemove -- many
  // times a second. Re-issuing video.currentTime before the browser's
  // decoder finishes the PREVIOUS seek is a known way to leave an HTML5
  // <video> stuck frozen on one frame, especially for a long-GOP MP4 like
  // an OBS recording. latestTargetRef always holds where we actually want
  // to be; the "seeked" listener below re-checks against it once the
  // decoder is free, so the video still lands on the right frame once
  // dragging settles, even though most in-between seeks get skipped.
  const latestTargetRef = useRef(0);
  // the video's length is only known once its header has loaded: sync again then
  const [loaded, setLoaded] = useState(0);
  useEffect(() => {
    const video = ref.current;
    if (!video || !src) return;
    const onLoaded = () => setLoaded((n) => n + 1);
    video.addEventListener("loadedmetadata", onLoaded);
    return () => video.removeEventListener("loadedmetadata", onLoaded);
  });   // every render: the page mounts its <video>s only once the flight has loaded

  useEffect(() => {
    const video = ref.current;
    if (!video || !src) return;
    const onSeeked = () => {
      const tolerance = playing ? playingTolerance(speed) : VIDEO_SYNC_TOLERANCE;
      if (Math.abs(video.currentTime - latestTargetRef.current) > tolerance) {
        video.currentTime = latestTargetRef.current;
      }
    };
    video.addEventListener("seeked", onSeeked);
    return () => video.removeEventListener("seeked", onSeeked);
  }, [src, playing, speed]);

  useEffect(() => {
    const video = ref.current;
    if (!video || !src || Number.isNaN(video.duration)) return;
    // before the recording starts / after it ends: held on its first / last frame
    const at = curT + offsetSec;
    const target = Math.max(0, Math.min(at, video.duration));
    latestTargetRef.current = target;
    if (video.seeking) return; // let the in-flight seek finish -- the "seeked" listener above will catch up to `target` once it does
    const tolerance = playing ? playingTolerance(speed) : VIDEO_SYNC_TOLERANCE;
    if (Math.abs(video.currentTime - target) > tolerance) {
      video.currentTime = target;
    } else if (playing && at !== target) {
      video.pause();
    } else if (playing && video.paused && !video.ended) {
      video.play().catch(() => {});
    }
  }, [curT, src, playing, offsetSec, loaded, speed]);

  useEffect(() => {
    const video = ref.current;
    if (!video || !src) return;
    if (playing) video.play().catch(() => {});
    else video.pause();
  }, [playing, src]);

  useEffect(() => {
    const video = ref.current;
    if (video) video.playbackRate = speed;
  }, [speed, src]);
}
