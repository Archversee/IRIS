"""MAVIS's voice: the serialized coaching speech channel and reading-lesson narration.

One TTS worker thread (tts_pool) so coaching lines never overlap; speak_gen
bumps on stop_speech() so a line queued before a stop / restart is dropped.
A line of several sentences is made and played a sentence at a time: the
tablet starts on the first while the next is being made. Lines said before
(scripted callouts: "Turn base now") come from a cache, with no synthesis.

What the tablet gets: state["audio"] = {gen, clips: [{seq, url, video?, phase?}, ...], seq, url}.
A sentence with a pre-made lip-sync clip (voice/lipsync.py) plays that clip's
WAV, and its entry carries `video`: the avatar saying it, which the tablet
plays in the avatar box locked to the audio. With live lip-sync on
(voice/lipsync_live.py: MuseTalk running beside MAVIS), every other sentence
gets its `video` made as it is said; a sentence whose video isn't ready in
time goes out without one, and the tablet shows its talking loop.
Pose continuity: the avatar's loop is 400 frames (its first 8 s forward then back),
and each `video` begins on a chosen frame of it, its `phase`: the frame where the
sentence before ended, or where the tablet's idle loop will have got to by then, so
the head doesn't jump at the start of a sentence (see `pose` below).
It plays every clip it hasn't played yet, in order, one after the other (so a
sentence is never cut off by the next one arriving, however late the tablet
hears about it); gen changes only when stop_speech() cuts MAVIS off, and then
it stops and forgets what it had queued. clips holds only what is being said
now (a clip leaves the list once it has had time to play), so a tablet that
starts listening -- a lesson just started, the scorecard just closed -- plays
everything in it. seq/url = the newest clip (old clients).
Reading checklists use their own worker + cache so they never queue behind
live coaching. No TTS engine: lines go to the log / transcript instead.

The voice log (state["voice_log"], the newest VOICE_LOG_MAX clips) is what was
actually said, for IRIS to keep with the flight and play back in Review: each
sentence's audio, when it was due to start, when each listening device started
playing it (POST /voice/heard, voice_heard() below), and whether a more urgent
line cut it off -- when, by what, and which sentences were never said at all.
Times are epoch seconds, the clock flight_data uses."""
from __future__ import annotations
import asyncio
import concurrent.futures
import logging
import re
import tempfile
import time
import wave
from collections import OrderedDict
from pathlib import Path

from runtime.bootstrap import HERE, READING_LESSONS
from voice.lipsync import LipsyncLibrary
from voice.lipsync_live import LiveLipsync
from voice.tts import TTS, split_sentences

log = logging.getLogger("main")     # same logger name as before the move: log lines unchanged


VOICE_LOG_MAX = 120     # clips kept in state["voice_log"] (IRIS copies them as they come)


def _wav_seconds(path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / w.getframerate()
    except Exception:
        return 3.0


def build_speech(rt):
    """Creates the TTS workers / temp dir (at startup, in the same order as
    before) and publishes speak / stop_speech / reading_say / init_tts on rt."""
    tts_dir = Path(tempfile.mkdtemp(prefix="ai_tts_"))
    tts_seq = {"n": 0}
    tts_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mavis-tts")
    # Separate worker + cache for the read-only checklists: they must not queue
    # behind live in-lesson coaching narration on tts_pool, and replaying the
    # same checkpoint shouldn't re-run CPU inference every click. Cache and wav
    # names are keyed by (lesson, checkpoint) so ids may repeat across lessons.
    reading_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mavis-tts-reading")
    reading_audio_cache: dict[tuple[str, str], str] = {}
    to_tablet = rt.cfg["voice"].get("output", "tablet") == "tablet"
    # pre-made lip-sync clips for the fixed sentences (tablet only: the avatar is there)
    media = Path(rt.cfg["web"]["media_dir"])
    lipsync = LipsyncLibrary(media if media.is_absolute() else HERE / media, HERE / "data")
    rt.lipsync = lipsync
    lip_cfg = rt.cfg.get("avatar_lipsync") or {}
    # off: every sentence is synthesised and the tablet shows its talking loop instead
    use_clips = lip_cfg.get("enabled", True)
    # MuseTalk beside MAVIS: the avatar saying each sentence, made as it is said
    live = LiveLipsync(lip_cfg, HERE) if to_tablet and lip_cfg.get("live") else None
    rt.lipsync_live = live
    if live:
        live.start()
    live_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mavis-lipsync")
    rendering: dict[Path, asyncio.Future] = {}   # wav -> its video in progress
    # text -> wav already made for it (most callouts are scripted and repeat every circuit)
    said: OrderedDict[str, Path] = OrderedDict()
    SAID_MAX = 300
    LAG_S = 0.3           # pause after a line (the tablet hears of a clip up to 0.2 s late)
    KEEP_S = 1.5          # a clip stays listed this long after it should have finished playing

    def current_clips(now: float) -> list[dict]:
        a = rt.state.get("audio") or {}
        if a.get("gen") != rt.speak_gen["n"]:
            return []
        return [c for c in a.get("clips") or [] if c["until"] + KEEP_S > now]

    def set_clips(clips: list[dict]) -> None:
        rt.state["audio"] = {"gen": rt.speak_gen["n"], "clips": clips,
                             **({"seq": clips[-1]["seq"], "url": clips[-1]["url"]} if clips else {})}

    # ---- what was actually said (IRIS keeps it with the flight; see the docstring)
    voice_log: list[dict] = []

    def _wall(loop_t: float) -> float:
        """MAVIS's loop clock -> epoch seconds (the flight data's clock)."""
        return time.time() - (rt.loop.time() - loop_t)

    def log_clip(seq: int | None, url: str | None, text: str, dur: float, start: float | None,
                 line_t: float | None, status: str = "said", cut_by: str | None = None) -> None:
        if seq is None:
            tts_seq["n"] += 1             # a sentence never sent to the tablet still gets its own number
            seq = tts_seq["n"]
        voice_log.append({
            "seq": seq, "gen": rt.speak_gen["n"], "session_id": rt.state.get("session_id"), "line_t": line_t,
            "text": text, "url": url, "dur": round(dur, 3), "start_t": round(start, 3) if start is not None else None,
            "heard": {}, "status": status, "cut_t": round(time.time(), 3) if status != "said" else None,
            "cut_by": cut_by})
        del voice_log[:-VOICE_LOG_MAX]
        rt.state["voice_log"] = voice_log

    def voice_heard(seq: int, device: str) -> None:
        """A listening page (tablet, sim PC) started playing clip `seq`: when it heard it
        (MAVIS's own clock, so a device whose clock is off doesn't matter)."""
        device = re.sub(r"[^\w.-]", "", str(device or "device"))[:40] or "device"
        now = round(time.time(), 3)
        for e in reversed(voice_log):
            if e["seq"] == seq:
                e["heard"].setdefault(device, now)
                return

    def publish(url: str, until: float, video: str | None = None, phase: int | None = None, *,
                text: str = "", dur: float = 0.0, line_t: float | None = None) -> None:
        tts_seq["n"] += 1
        set_clips(current_clips(rt.loop.time())
                  + [{"seq": tts_seq["n"], "url": url, "until": until,
                      **({"video": video} if video else {}), **({"phase": phase} if video and phase is not None else {})}])
        log_clip(tts_seq["n"], url, text, dur, _wall(until - dur), line_t)

    # ---- the avatar's pose, so a sentence's video starts where the picture already is ----
    # pose = the frame of the 400-frame loop the avatar is on at time t (loop clock): where the
    # last published clip ends. HOLD_S after it, the tablet's idle loop (the same 400 frames) carries
    # on from that frame in real time (it is never held frozen) -- so the pose at any later time is known.
    FPS, LOOP = LiveLipsync.FPS, LiveLipsync.LOOP_FRAMES
    HOLD_S = 0.05          # = AvatarBox's HOLD_MS
    POSE_TOL = 12          # a clip already made is reused if its start is within this many frames (0.5 s)
    RENDER_EST = (0.35, 0.3)   # a render takes about 0.35 x the speech + 0.3 s
    pose: dict = {"p": None, "t": 0.0}
    clips_made: dict[Path, list[dict]] = {}    # wav -> its videos made so far: {start, end, frames, mp4, flex}

    def pose_at(t: float) -> int:
        if pose["p"] is None:
            return 0
        return (pose["p"] + int(max(0.0, t - pose["t"] - HOLD_S) * FPS)) % LOOP

    def pose_dist(a: int, b: int) -> int:
        d = abs(a - b) % LOOP
        return min(d, LOOP - d)

    def set_pose(frame: int, t: float) -> None:
        pose["p"], pose["t"] = frame % LOOP, t

    making: dict[str, asyncio.Future] = {}     # text -> its synthesis in progress (prewarm or a line)

    async def _synth(text: str) -> Path | None:
        tts_seq["n"] += 1
        wav = tts_dir / f"say_{tts_seq['n']}.wav"
        try:
            ok = await asyncio.wait_for(rt.loop.run_in_executor(tts_pool, rt.tts.synth, text, str(wav)),
                                        timeout=25.0)
        except asyncio.TimeoutError:
            log.warning("TTS synth timed out: %s", text[:80])
            return None
        if not ok:
            return None
        said[text] = wav
        while len(said) > SAID_MAX:
            _, old = said.popitem(last=False)
            old.unlink(missing_ok=True)
            old.with_suffix(".mp4").unlink(missing_ok=True)
            for v in clips_made.pop(old, []):
                Path(v["mp4"]).unlink(missing_ok=True)
        return wav

    async def make_wav(text: str) -> Path | None:
        wav = said.get(text)
        if wav is not None and wav.exists():
            said.move_to_end(text)
            return wav
        fut = making.get(text)
        if fut is None:                     # nobody is making it yet
            fut = making[text] = asyncio.ensure_future(_synth(text))
            fut.add_done_callback(lambda _f, t=text: making.pop(t, None))
        return await asyncio.shield(fut)    # a cut-off line doesn't cancel a clip a prewarm also wants

    async def live_video(wav: Path, wait: bool = True, t_play: float | None = None,
                         urgent: bool = False, start_hint: int | None = None) -> dict | None:
        """The avatar saying this WAV (MuseTalk) as {start, end, frames, mp4}, or None if live
        lip-sync is off / not up yet / too slow: waits at most live.max_wait_s, and a video that
        comes later is kept for next time.

        t_play: when the tablet will start on it (loop clock), or None (made ahead, e.g. the
        briefing: it begins on `start_hint` -- the frame the sentence before it ends on, so a
        line made ahead in pieces still runs on without a jump -- or on a guess of where the
        picture will be, and it is reused whatever the pose then). The video begins
        on the frame the avatar will be on at t_play. One made earlier is reused if it begins
        close enough to that (or it's an urgent call, which must not wait for a new one);
        otherwise the sentence is made again from the right frame."""
        if not live or not live.ready:
            return None
        want = pose_at(t_play) if t_play is not None else None
        for v in sorted(clips_made.get(wav, []), key=lambda v: 0 if want is None else pose_dist(v["start"], want)):
            if want is None or urgent or v.get("flex") or pose_dist(v["start"], want) <= POSE_TOL:
                return v
            break
        fut = rendering.get(wav)
        if fut is None:
            start = want if want is not None else (start_hint if start_hint is not None
                                                   else pose_at(rt.loop.time() + 2.0))
            mp4 = wav.with_suffix(".mp4") if not clips_made.get(wav) else wav.with_name(f"{wav.stem}_p{start}.mp4")

            def made(f, w=wav):
                rendering.pop(w, None)
                res = None if f.cancelled() or f.exception() is not None else f.result()
                if res:
                    clips_made.setdefault(w, []).append(res)

            def work(w=wav, m=mp4, st=start, flex=want is None):
                res = live.render(w, m, st)                 # (runs on the render thread)
                if not res:
                    return None
                return {"start": st, "end": res.get("end", st), "frames": res.get("frames", 0),
                        "mp4": m, "flex": flex}

            fut = rendering[wav] = asyncio.ensure_future(rt.loop.run_in_executor(live_pool, work))
            fut.add_done_callback(made)
        if not wait:
            return None
        try:
            res = await asyncio.wait_for(asyncio.shield(fut), timeout=live.max_wait_s)
        except asyncio.TimeoutError:
            log.info("live lip-sync too slow for %s: sent without video", wav.name)
            return None
        return res or None

    def prewarm_speech(texts: list[str]) -> None:
        """Make these lines now (e.g. the briefing, while the intro video plays), so
        they play at once when said. Same text as speak() will get: units normalised."""
        if not to_tablet or not rt.tts or not rt.tts.engine:
            return
        from voice.units import standard_units

        async def go():
            chain = None                       # the frame the sentence before ends on: each one begins there
            for t in texts:
                for part in split_sentences(standard_units(t)):
                    wav = await make_wav(part)
                    if wav is not None and not (use_clips and lipsync.lookup(part)):
                        v = await live_video(wav, start_hint=chain)
                        chain = v["end"] if v else None
        asyncio.ensure_future(go())

    async def init_tts():
        """Voice engines (Kokoro) can take a minute to load - do it in the
        background so the web UI is reachable immediately."""
        log.info("TTS loading (the first start downloads the Kokoro voice model, ~330 MB) ...")
        rt.tts = await rt.loop.run_in_executor(None, TTS, rt.cfg["voice"])
        rt.tts_ready.set()

    TTS_WAIT_S = 10.0         # how long the first line waits for a voice engine still loading
    tts_wait = {"gave_up": False}

    def urgent() -> bool:
        """The line being spoken is a timing-critical or safety call: it can't wait for a new video."""
        try:
            from coach.llm_coach import RANK_URGENT
            r = getattr(getattr(rt, "coach", None), "_speaking_rank", None)
            return r is not None and r >= RANK_URGENT
        except Exception:
            return False

    async def speak(text: str, line_t: float | None = None):
        """line_t: the transcript entry's time (llm_coach.say), so IRIS can tell which line each clip belongs to."""
        if rt.state.get("muted"):
            return
        gen = rt.speak_gen["n"]
        if not rt.tts_ready.is_set():
            # The coach finishes speaking a line before it posts the next (chat
            # included), so waiting here for a voice that never finishes loading
            # (a stalled first-run model download) froze ALL coaching text, not
            # just the voice. Wait briefly once; after that, lines are chat-only
            # until the engine is ready.
            if not tts_wait["gave_up"]:
                try:
                    await asyncio.wait_for(rt.tts_ready.wait(), timeout=TTS_WAIT_S)
                except asyncio.TimeoutError:
                    tts_wait["gave_up"] = True
            if not rt.tts_ready.is_set():
                log.warning("TTS still loading (no 'TTS engine:' log line yet). Shown in chat only: %s",
                            text[:80])
                return
        if gen != rt.speak_gen["n"]:
            return
        if not rt.tts or not rt.tts.engine:
            log.warning("TTS unavailable. Coaching line not spoken: %s", text[:80])
            return
        rt.state["speaking"] = True
        try:
            if to_tablet:
                parts = split_sentences(text) or [text]
                t0 = rt.loop.time()
                # when the tablet will be done with what it has (it plays clips back to back)
                done_at = t0

                def unsaid(i: int) -> None:
                    """Cut off before these sentences were sent: never said (voice log)."""
                    for rest in parts[i:]:
                        log_clip(None, None, rest, 0.0, None, line_t, status="not_said", cut_by=last_cut.get("by"))

                for i, part in enumerate(parts):
                    if gen != rt.speak_gen["n"]:
                        unsaid(i)
                        return
                    clip = lipsync.lookup(part) if use_clips else None
                    if clip:
                        # a fixed sentence with its own clip: its WAV (what the lips were
                        # matched to), and the avatar video saying it
                        dur = clip["dur"] or _wav_seconds(clip["wav_path"])
                        if i == 0:
                            log.info("lip-sync clip -> tablet %s (%.1fs)", clip["video_url"], dur)
                        done_at = max(done_at, rt.loop.time()) + dur
                        publish(clip["wav_url"], done_at, video=clip["video_url"], text=part, dur=dur, line_t=line_t)
                        continue
                    if use_clips:
                        lipsync.heard(part)
                    wav = await make_wav(part)       # the tablet is still playing the one before
                    if gen != rt.speak_gen["n"]:
                        unsaid(i)
                        return
                    if i + 1 < len(parts) and not (use_clips and lipsync.lookup(parts[i + 1])):
                        # the next sentence's voice is made while this one's video is, so the
                        # tablet doesn't wait for it between the two
                        nxt = asyncio.ensure_future(make_wav(parts[i + 1]))
                        nxt.add_done_callback(lambda f: f.cancelled() or f.exception())
                    if wav is None:
                        log.warning("TTS synth failed. No audio: %s", part[:80])
                        done_at = max(done_at, rt.loop.time()) + min(6.0, 0.4 + len(part) / 15)  # console mode
                        continue
                    dur = _wav_seconds(wav)
                    # when the tablet will start on it: after the sentence before, or once this one is made
                    t_play = max(done_at, rt.loop.time() + RENDER_EST[0] * dur + RENDER_EST[1])
                    clip = await live_video(wav, t_play=t_play, urgent=urgent())      # (None at once when live lip-sync is off)
                    if gen != rt.speak_gen["n"]:
                        unsaid(i)
                        return
                    mp4 = clip["mp4"] if clip else None
                    if i == 0:
                        log.info("TTS -> tablet %s (%.1fs audio, ready after %.2fs%s%s)", wav.name, dur,
                                 rt.loop.time() - t0, f", {len(parts)} parts" if len(parts) > 1 else "",
                                 ", lip-synced" if mp4 else "")
                    t_start = max(done_at, rt.loop.time())
                    done_at = t_start + dur
                    if clip:                         # the avatar ends where this video ends
                        set_pose(clip["end"], t_start + clip["frames"] / FPS)
                    elif live and live.ready:        # no video: its pose moves on all the same
                        set_pose(pose_at(t_start) + int(dur * FPS), done_at)
                    publish(f"/tts/{wav.name}", done_at, video=f"/tts/{mp4.name}" if mp4 else None,
                            phase=clip["start"] if clip else None,
                            text=part, dur=dur, line_t=line_t)
                # wait until the tablet has said it all, unless stop_speech() cuts it off: the
                # coach's next line (and its "is something more urgent waiting" check) comes after
                end = done_at + LAG_S
                while rt.loop.time() < end and gen == rt.speak_gen["n"]:
                    await asyncio.sleep(min(0.1, end - rt.loop.time()))
                if gen == rt.speak_gen["n"]:
                    # said: off the list soon, so a tablet that starts listening later won't replay it
                    rt.loop.call_later(KEEP_S + 0.1, lambda: gen == rt.speak_gen["n"]
                                       and set_clips(current_clips(rt.loop.time())))
            else:
                # voice.output sim_pc: played here and not cut off; the voice log keeps when
                # and how long, without the audio (IRIS shows it as captions)
                start = time.time()
                await rt.loop.run_in_executor(None, rt.tts.speak, text)
                log_clip(None, None, text, time.time() - start, start, line_t)
        finally:
            if gen == rt.speak_gen["n"]:
                rt.state["speaking"] = False

    last_cut: dict = {}

    def stop_speech(reason: str | None = None):
        """reason: what cut MAVIS off (the urgent line's code, 'moved_on'); None = stopped
        (restart, quit, briefing cut short)."""
        lipsync.flush()                       # (only writes if a new sentence was heard)
        # voice log: what was playing is cut off now; what was due after it is never said
        now = time.time()
        last_cut["by"] = reason or "stopped"
        for e in voice_log:
            if e["gen"] == rt.speak_gen["n"] and e["status"] == "said" and e["start_t"] is not None \
                    and e["start_t"] + e["dur"] > now:
                e.update(status="cut" if e["start_t"] < now else "not_said", cut_t=round(now, 3), cut_by=last_cut["by"])
        rt.speak_gen["n"] += 1
        rt.state["speaking"] = False
        # a new gen with nothing in it: the tablet stops what it's playing and drops its queue
        rt.state["audio"] = {"gen": rt.speak_gen["n"], "clips": []}

    async def reading_say(lesson_id: str = "", checkpoint_id: str = ""):
        """On-demand narration for one reading-lesson checkpoint (menu-level
        modal, not gated by 'inlesson' like the coaching audio channel), reuses
        the same tts engine instance as the coaching voice, just delivered
        straight back to the caller instead of via state['audio']."""
        module = READING_LESSONS.get(lesson_id)
        if not module:
            return {"ok": False}
        cp = module.find(checkpoint_id)
        if not cp:
            return {"ok": False}
        cached = reading_audio_cache.get((lesson_id, checkpoint_id))
        if cached:
            return {"ok": True, "url": cached}
        await rt.tts_ready.wait()
        if not rt.tts or not rt.tts.engine:
            return {"ok": False}
        wav = tts_dir / f"reading_{lesson_id}_{checkpoint_id}.wav"
        step = module.CHECKPOINTS.index(cp) + 1
        text = module.speech_text(cp, step)
        ok = await rt.loop.run_in_executor(reading_pool, rt.tts.synth, text, str(wav))
        if not ok:
            return {"ok": False}
        url = f"/tts/{wav.name}"
        reading_audio_cache[(lesson_id, checkpoint_id)] = url
        return {"ok": True, "url": url}

    rt.init_tts = init_tts
    rt.reading_say = reading_say
    rt.speak = speak
    rt.prewarm_speech = prewarm_speech
    rt.stop_speech = stop_speech
    rt.voice_heard = voice_heard
    rt.tts_dir = tts_dir
    rt.tts_pool = tts_pool
