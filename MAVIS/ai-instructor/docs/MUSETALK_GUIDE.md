# MuseTalk lip-sync: how it is set up, how it works, how to reuse it, and its limits

This is the working guide for the avatar lip-sync in MAVIS. It covers what is installed on
this PC, how a sentence becomes a video, what to copy to use MuseTalk in another project,
and what it cannot do. **Using MuseTalk in a different project with no MAVIS? Go straight
to [section 11](#11-standalone-setup-for-any-other-project).** For the step-by-step install with troubleshooting see
[LIPSYNC_SETUP.md](LIPSYNC_SETUP.md); this guide adds the architecture, the tuning
done since, and the reuse checklist.

---

## 1. What it is

MAVIS's avatar is a looping video (`frontend/public/media/avatar/idle.mp4`). Lip-sync does
**not** generate a new avatar. [MuseTalk](https://github.com/TMElyralab/MuseTalk) (v1.5,
MIT) repaints only the **lower face** of that video, frame by frame, so the mouth matches
each sentence's audio. Everything runs **locally on the GPU**; nothing goes over the internet
after the models are downloaded.

If MuseTalk is off, not ready, or too slow for a sentence, MAVIS still talks: the tablet
plays a general talking loop (`intro.mp4`) for that sentence.

---

## 2. What is installed on this PC

| Item | Value |
|---|---|
| MuseTalk checkout | `C:\Users\tssas\lipsync\MuseTalk`, commit `2536eaf` (v1.5). Lives **outside** the repo, about 11 GB |
| Python | Its **own** Python 3.12 `.venv` in that folder. Never install its packages into MAVIS's `.venv` (they clash) |
| PyTorch | 2.11.0 + CUDA 12.8 (`torch==2.11.0 torchvision==0.26.0 torchaudio==2.11.0`, index `cu128`) |
| GPU | NVIDIA, driver 570 or newer. Tested on an RTX 4080 |
| Models (`MuseTalk\models\`, about 4 GB) | `musetalkV15` (the UNet), `whisper` (audio features), `sd-vae`, `taesd` (tiny fast decoder), `dwpose` + `face-parse-bisent` (only used when preparing the avatar) |
| Prepared avatar | `MuseTalk\results\v15\avatars\mavis\`: 400 frames, face boxes, masks, latents. Built from the first 8 s of `idle.mp4`, 25 fps, played forward then backward (200 + 200 frames) |
| Server | `MAVIS/ai-instructor/tools/musetalk_live.py`, port 8790 |
| MAVIS side | `voice/lipsync_live.py` (client) and `runtime/speech.py` (when to render) |

### Config (`MAVIS/ai-instructor/config.yaml`, section `avatar_lipsync`)

| Key | Value | Meaning |
|---|---|---|
| `live` | `true` | MuseTalk runs beside MAVIS and renders each sentence as it is said |
| `enabled` | `false` | The **old** mode: pre-rendered clips in `avatar/lines/`. Off |
| `live_python` | `...\MuseTalk\.venv\Scripts\python.exe` | MuseTalk's Python |
| `live_musetalk` | `...\MuseTalk` | The checkout |
| `live_port` | `8790` | Server port |
| `live_decoder` | `taesd` | Fast tiny decoder. `sd` is MuseTalk's own, about 3x slower, sharper |
| `live_max_wait_s` | `4` | A sentence whose video takes longer goes out without it |
| `batch_cmd` | (path) | Only for preparing the avatar / the old pre-render mode |

> `config.yaml` is tracked in git and contains the Windows user name in the two paths.
> On a PC with a different user name set your own paths and do not commit them over another PC's.

---

## 3. How to set it up

### Quick way

Double-click `MAVIS\ai-instructor\tools\setup_lipsync.bat` (runs `setup_lipsync.ps1`). It
does every step below, skips the ones already done, and can be re-run after fixing a problem.

### What it does, in order

1. **Clone** `https://github.com/TMElyralab/MuseTalk.git` to `C:\Users\<user>\lipsync\MuseTalk`, checkout `2536eaf`.
2. **Create** a Python 3.12 `.venv` inside that folder.
3. **Install PyTorch** 2.11.0 with CUDA 12.8. Check: `torch.cuda.is_available()` prints `True`.
4. **Install MuseTalk's libraries from a hand-picked list**, *not* MuseTalk's `requirements.txt` (it does not install on Python 3.12). Key pins: `diffusers==0.30.2`, `accelerate==0.28.0`, `transformers==4.39.2`, `huggingface_hub==0.36.2`, `mmengine==0.10.7`, `mmcv-lite==2.1.0`; then `mmpose==1.1.0` and `mmdet==3.2.0` with `--no-deps` (no C++ compiler needed). The full list is in `tools/setup_lipsync.ps1`.
5. **Add the `xtcocotools` stand-in** (`musetalk_setup.py shim`). mmpose imports it only for datasets; inference never uses it.
6. **Download the models** from Hugging Face (`musetalk_setup.py models`):
   `TMElyralab/MuseTalk`, `stabilityai/sd-vae-ft-mse`, `openai/whisper-tiny`, `yzd-v/DWPose`, `ManyOtherFunctions/face-parse-bisent`, `madebyollin/taesd`.
7. **Prepare the avatar once**: `tools/musetalk_batch.py --prepare-only --source <idle.mp4>`. Settings used: v1.5, `extra_margin=10`, jaw parsing, cheek widths 90, 25 fps, first 8 s of the video. Then **make the idle loop**: `tools/make_idle_cycle.py` writes `frontend/public/media/avatar/idle_cycle.mp4` (the same 8 s forward then backward, 400 frames; see 4.6). `setup_lipsync.bat` does both.
8. **Point `config.yaml` at it** (`musetalk_setup.py config`): `live: true`, `live_python`, `live_musetalk`.
9. **Speed test** (`musetalk_live.py --bench`). About 0.3 s of rendering per second of speech is normal.

### Check it works

Start MAVIS. Within about 40-60 s the log shows `live lip-sync: ready after NN s`; spoken
lines log `lip-synced`.

If the log says `using the MuseTalk server already on port 8790`, an **old server is still
running** and MAVIS is reusing it (see section 7).

### If `idle.mp4` ever changes

Prepare the avatar again: run `musetalk_batch.py --prepare-only --redo-avatar --source <new video>`.

---

## 4. How it works

### 4.1 Startup

1. MAVIS calls `LiveLipsync.start()` in a background thread.
2. It checks `http://127.0.0.1:8790/health`. **If something answers, it uses that server and starts nothing.**
3. Otherwise it launches `tools/musetalk_live.py` with MuseTalk's Python. The server loads Whisper, the UNet, the TAESD decoder and the prepared avatar onto the GPU, then does one warm-up render of silence so the first real sentence does not pay for CUDA tuning.
4. When `/health` answers, `ready` turns on (about 50-60 s here; the code allows 240 s).
5. Until then, sentences go out without video and the tablet plays the `intro.mp4` talking loop.

### 4.2 One sentence, end to end

1. The coach says a line. `speak()` in `runtime/speech.py` splits it into sentences (`split_sentences`, `voice/tts.py`): cut at sentence punctuation, fragments under 40 characters joined to the next one, **no maximum length**.
2. Kokoro text-to-speech writes a WAV for each sentence.
3. `live_video()` posts the WAV to MuseTalk and **waits at most `live_max_wait_s` (4 s)**.
4. In time: the sentence is published to the tablet with its WAV **and** MP4. Too slow: published with the WAV only; the render still finishes and is kept for next time.
5. Renders run **one at a time** (one worker thread in MAVIS, one render at a time in the server).

### 4.3 Inside one render (`tools/musetalk_live.py`)

1. **Whisper** turns the WAV into audio features, one chunk per video frame at 25 fps.
2. For each frame the **UNet** takes the avatar's stored face latent plus the audio feature and predicts a face with the mouth shaped for that sound (fp16, batches of 16).
3. The **TAESD** tiny decoder turns the prediction into an image.
4. **Tone matching** (added later, see 6): the generated skin is colour-matched to the real skin around it.
5. The generated face is pasted into the idle frame through the **soft mask**, so only the lower face changes.
6. Frames stream straight into **ffmpeg** (libx264, CRF 23, 502x676, accurate colour conversion), which writes a **silent** MP4.

HTTP API of the server:

```
GET  /health                                  -> {"ok": true, "avatar": "mavis", "fps": 25, "size": [502, 676]}
POST /render {"wav": "<path>", "out": "<path>", "start": 0..399}
          -> {"ok": true, "secs": 1.23, "frames": 100, "start": 0, "end": 100, "prof": {...}}
```

Command line: `--musetalk DIR` (required), `--avatar-id mavis`, `--port 8790`, `--fps 25`,
`--batch-size 16`, `--scale 0.5`, `--crf 23`, `--decoder taesd|sd`, `--no-tone-match`,
`--bench WAV [--bench-out MP4]`.

### 4.4 On the tablet (`frontend/src/live/components/AvatarBox.jsx`)

- `idle_cycle.mp4` loops underneath, muted. It is the avatar's 400-frame loop (the first 8 s of `idle.mp4` forward then backward, made with ffmpeg), so a frame number means the same pose in the idle loop and in every clip.
- Over it, one wrapper holds the `intro.mp4` talking loop and **two** lip-sync clip players, used in turn.
- A new clip loads in the hidden player and comes in **once it is actually playing** (a plain cut when it starts on the frame the picture is on, else a 400 ms dissolve); the old clip stays up (frozen on its last frame) until then, so idle never flashes through.
- The video follows the voice's audio clock: it seeks if more than 0.25 s apart, otherwise nudges its speed (0.9x-1.1x).
- **The picture is never held on a frame.** When a clip stops moving and no other is playing (no next sentence yet, or its clip is still loading after 60 ms, `READY_MS`), the idle loop is moved to the frame the clip ended on and the clip layers fade out over it (120 ms). Holding the last frame, as an earlier version did for 1.2 s, showed as a freeze of 0.2 to 1.2 s between sentences (measured in a browser test: 0.2 to 0.6 s freezes between sentences and 1.2 s holds before, none longer than 0.07 s after).
- **Next sentence fetched ahead.** `useInstructorVoice.js` downloads each listed sentence's audio and video into memory while the one before is playing, so the next one starts from memory. Before, each was fetched only when the one before ended, which froze the avatar on the last frame for the length of the download.
- The blue glow ring around the avatar is held on through the gaps as well.

### 4.5 What plays when

| Video | When | Made by |
|---|---|---|
| `idle_cycle.mp4` | Constantly, underneath; shown alone when MAVIS is silent | Pre-rendered from `idle.mp4` (its first 8 s, forward then backward) |
| Per-sentence MP4 | Each spoken sentence, if ready within 4 s | **MuseTalk, live** |
| `intro.mp4` | Any sentence with no clip (too slow, server down, render failed) | Pre-rendered |
| `intro_beginner.mp4`, `intro_training.mp4`, `fion.mp4` | Nothing in the current code references them | Leftovers |

### 4.6 Pose continuity (no jump at the start of a sentence)

The avatar moves slowly all the time, so a clip that always began on frame 0 jumped in pose
whenever it started (measured: the picture differs from frame 0 by about 16 after 3 s, against
about 1 between neighbouring frames). Now each clip **begins on the loop frame where the picture
already is**:

- **Between sentences (exact).** The next sentence starts on the frame the previous one ended on (`end` in the server's reply, `start` in the next request).
- **After speech stops.** The tablet's idle loop carries on from the clip's last frame at once (50 ms later), in real time.
- **A new burst of speech.** MAVIS predicts where the idle loop will have got to when the clip begins playing (end of the last clip, plus the time since the 0.05 s handover (`HOLD_S`), at 25 frames per second) and starts the clip there. The prediction is off by roughly the render and network delay (a fraction of a second of motion), which the dissolve hides.
- **Where it lives:** `pose`, `pose_at()` and `live_video()` in `runtime/speech.py`; the clip's start frame travels to the tablet as `phase` on each clip.
- **Repeated lines.** A clip already made is reused only if it starts within 12 frames (0.5 s) of the wanted frame, or the line is urgent (rank 3+: turn/roll-out/safety calls must not wait). Otherwise the sentence is rendered again from the right frame (`say_N_p<frame>.mp4`). Clips made ahead of time (the briefing) are made as one chain: the first begins on a guess of where the picture will be, and each later sentence begins on the frame the one before ends on, so the briefing runs on without a jump; they are always reused as made.
- **Measured:** the jump from the end of one sentence to the start of the next dropped from 9.1 to 2.2 (a normal frame-to-frame change is 0.8).
- **Cut, don't dissolve, when the poses match.** Blending two different mouth shapes shows as a ghost (doubled eyes and lips). The tablet compares the new clip's start frame with the frame the picture is on (the previous clip's end, or the idle loop's) and replaces it with a plain cut if they are within 6 frames; only when they differ more does the new clip dissolve in, slowly (400 ms), so a larger step reads as a head movement, not a sudden swap.
- **The idle loop file.** `frontend/public/media/avatar/idle_cycle.mp4` is made by `python tools/make_idle_cycle.py` (400 frames: `idle.mp4`'s first 8 s at 25 fps, forward then backward; run it again whenever `idle.mp4` changes). `*.mp4` is git-ignored, so add it with `git add -f`. If it is missing the tablet falls back to `idle.mp4` and clips can no longer start on the frame the picture is on.
- **A MuseTalk server started before this change ignores `start`** (it renders from frame 0 while MAVIS assumes otherwise, which makes the poses wrong). Fully quit MAVIS, and the old server with it, after updating.

---

## 5. Where the files are

| What | Where |
|---|---|
| Avatar videos | `frontend/public/media/avatar/` (`frontend/dist/media/avatar/` is a build copy) |
| Server | `MAVIS/ai-instructor/tools/musetalk_live.py` |
| Avatar preparation / old batch mode | `MAVIS/ai-instructor/tools/musetalk_batch.py` |
| Idle loop (the avatar's 400-frame loop) | `MAVIS/ai-instructor/tools/make_idle_cycle.py` -> `frontend/public/media/avatar/idle_cycle.mp4` (git-ignored: `git add -f`) |
| Setup helpers | `tools/setup_lipsync.bat`, `setup_lipsync.ps1`, `musetalk_setup.py` |
| MAVIS client | `MAVIS/ai-instructor/voice/lipsync_live.py` |
| When to render, what to publish | `MAVIS/ai-instructor/runtime/speech.py` |
| Tablet player | `frontend/src/live/components/AvatarBox.jsx`, `voice/faceSync.js`, `hooks/useInstructorVoice.js`, `live.css` |
| MuseTalk, models, prepared avatar | `C:\Users\<user>\lipsync\MuseTalk` (outside the repo) |

---

## 6. Tuning done on top of stock MuseTalk

These came from measuring real renders and a screen recording of the tablet.

1. **Generated face was too dark.** The model plus the tiny decoder render the lower face 9-13% darker and more saturated than the real skin (forehead, background and neck were within 1-2%). Every sentence made a dark oval appear. Fix in `_blend`: a smooth colour-gain map, `blur(real x mask) / blur(generated x mask)`, clamped to 0.8-1.25 and smoothed over frames. After the fix the regions measured within about 3% of the original. Cost: about 1.4 ms per frame.
2. **Encoder colour bias.** The default 4:2:0 conversion darkened the whole picture by about 1 level; the encoder now uses `scale=flags=accurate_rnd+full_chroma_int+bicubic`.
3. **Gaps between sentences showed the idle loop, then (after the 1.2 s hold fix) the picture froze on the last frame.** Now the idle loop, on the same frames, carries on from where the clip ended, the two clip players alternate, and the next sentence is fetched ahead.
4. **Glow ring flickered between sentences.** It dropped for about 0.2 s, darkening the top of the frame. It is now held on through the gaps.
5. **Pose jump at each sentence start.** Every clip used to start at avatar frame 0. Each clip now starts on the loop frame where the picture is (section 4.6); a plain cut when the poses match, a 400 ms dissolve when they do not.
6. **Colour tags.** Clips are labelled BT.709 like the avatar video, so browsers decode both alike (see 8).

---

## 7. Operating notes

- **After changing server code, fully quit MAVIS.** An already-running MuseTalk server keeps serving the old code and MAVIS will reuse it. Look for `live lip-sync: ready`, not `using the MuseTalk server already on port`.
- **GPU is shared with the sim.** If MSFS stutters while MAVIS talks, set `avatar_lipsync.live: false` to check whether lip-sync is the cause.
- **To bench without MAVIS:**
  `MuseTalk\.venv\Scripts\python.exe -I tools\musetalk_live.py --musetalk <MuseTalk> --bench <wav>`
- **Paths in `config.yaml`** contain the Windows user name; do not commit one PC's paths over another's.

### 7.1 Smoothness checklist (do these after every update, and on a new PC)

The avatar only runs smoothly when **all four parts are on the same version**. A mismatch gives jumps or freezes with no error message.

1. **Stop the old MuseTalk server.** Quitting MAVIS does not stop it. Close its window, or:
   `Stop-Process -Id (Get-NetTCPConnection -LocalPort 8790 -State Listen).OwningProcess -Force`
   Then `Get-NetTCPConnection -LocalPort 8790 -State Listen` should print nothing.
2. **Start MAVIS** and wait for `live lip-sync: ready after NN s` (loading takes 40 to 140 s, longer when the GPU is busy). The log must say `starting MuseTalk`, not `using the MuseTalk server already on port 8790`.
3. **Rebuild the tablet page** after any change under `frontend/` (`cd frontend; npm run build`) and **hard-refresh** every PC and tablet page with Ctrl+F5. The page at `:3000` serves `frontend/dist`.
4. **Check the server really is the new one.** A render reply must contain `"start"` and `"end"`:
   `curl -X POST localhost:8790/render -H "content-type: application/json" -d "{\"wav\":\"<a wav>\",\"out\":\"<out.mp4>\",\"start\":390}"`
   gives `... "start": 390, "end": 65 ...` (it wraps past 399). No `start`/`end` means an old server.
5. **Make sure `idle_cycle.mp4` exists** in `frontend/public/media/avatar/` (`python tools/make_idle_cycle.py`). Without it the poses step.

### 7.2 Optimisation steps

| Step | Why | What to do |
|---|---|---|
| Keep the GPU free | Render speed is the main limit. 0.2 to 0.3 s per second of speech on a free GPU, over 10x slower when a game or sim has it | Run nothing else heavy on the GPU while testing; if a render passes `live_max_wait_s` (4 s) the sentence goes out without video |
| Leave `--no-tone-match` off | Generated lower faces are 9 to 13% darker than real skin; the tone match fixes it | Default is on; use the flag only to measure |
| Short sentences | Render time and wait grow with length | Keep to about 25 words (`coach/llm_coach.py` prompt, `clip_spoken(..., 30)`) |
| Pipelining | While a sentence's video renders and plays, the next one's voice is made and its files are downloaded into the tablet | Automatic (`speech.py` makes the next voice early; `useInstructorVoice.js` fetches ahead). Don't add a second render thread: the GPU is the limit |
| Briefing made ahead | The briefing's sentences are rendered during the intro video, chained frame to frame | Automatic (`prewarm_speech`) |
| Wi-Fi for the tablet | Each sentence is a 100 to 300 kB video plus the audio | Use 5 GHz Wi-Fi; the fetch-ahead hides normal delays |
| Don't change `idle.mp4` casually | The avatar, `idle_cycle.mp4` and the clips share the same 400 frames | If it changes, re-run the avatar prepare step **and** `make_idle_cycle.py`, then restart the server |

### 7.3 How it was checked

- A screen recording of the tablet page after the update showed **no freezes** (no stretch of four or more identical frames) and no jump bigger than normal mouth movement.
- A headless-browser test (`AvatarBox` and the voice hook with stand-in clips, 0 and 300 ms of network delay) measured freezes between sentences of 0.2 to 0.6 s with the old code, and none over 0.07 s with the new.
- The earlier recordings that "still flickered" were made while an **old MuseTalk server** was running, which ignores the start frame. That is the most common cause of regressions: see step 1 above.

---

## 8. Limits

### Speed and hardware
- **Shared GPU.** On a busy GPU one test render took 12 s instead of 1.2 s. A sentence that is not ready within 4 s goes out without video.
- **One render at a time.** Renders queue behind each other.
- **Speed.** Measured 0.31-0.33 s of rendering per second of speech (RTX 4080, TAESD, 502x676).
- **Slow start.** 50-60 s to load and warm up. Until then every sentence uses the talking loop.
- **Needs** an NVIDIA GPU, driver 570+, about 11 GB of disk. CPU only is too slow to be usable.

### How long one spoken sentence can be
- **No word cap in the code.** Length is limited by render speed and the 4 s wait.
- Render time is about 0.33x the audio length, so about **12 s of speech per sentence** (roughly 30-35 words at about 2.5-3 words/s; that pace is an estimate, not measured) still beats the 4 s wait. About 18 words (6-7 s) renders in about 2 s.
- Longer sentences still play, **without video**.
- Hard failure only at the 60 s request timeout: about 3 minutes of audio.
- The avatar loop is 400 frames (16 s) and repeats with `n % N`, so very long clips just repeat the head motion.
- Several sentences in a row are fine: the server renders the next while the tablet plays the previous one. Only the first sentence of a burst adds an audible wait.
- MAVIS's **chat answers** are separate: the local LLM is told "25 words at most" and `clip_spoken` caps at 30 words (`coach/llm_coach.py`). That is the model's reply length, not a MuseTalk limit. The model has no knowledge of MuseTalk, so it will guess if asked about it.

### Picture
- **Only the lower face moves.** Eyes, hair and head motion are the idle loop; no blinks or nods in time with speech.
- **Loop is 8 s, ping-pong** (silent idle too: `idle_cycle.mp4` is 16 s, repeated). Sentences chain exactly, but the **first sentence of a burst** starts on a *predicted* frame, so a small step (a fraction of a second of motion) can remain, and the **first burst after the page loads** starts on frame 0 because MAVIS does not know where that tablet's idle loop is. A repeated, non-urgent line is rendered again (extra wait of up to about the render time) unless a saved clip starts close enough; urgent calls reuse the saved clip and may step.
- **Half-size output and the tiny decoder** lose fine mouth and teeth detail. The `sd` decoder is sharper and about 3x slower.
- **Skin tone** is matched to within about 3% on the one 4 s sentence I tested; other sentences may differ slightly, and the lips themselves cannot be colour-corrected.
- **Colour tags (fixed).** The avatar video is untagged HD `yuv420p`, which browsers decode as BT.709; an untagged clip this small (502x676) is decoded as BT.601 instead, which showed as a paler, less red face (about 4 levels lower red and green, measured) whenever a clip played. The clips and `idle_cycle.mp4` are now labelled BT.709 (limited range) with a bitstream filter (`h264_metadata`) that rewrites only the tags, not a pixel; after that a decoded clip matches the idle loop within about 1 level. Do not add `-colorspace` encoder options for this: ffmpeg then also changes the conversion and the data shifts.

### Sync and playback
- The clip is silent and the browser follows the audio clock; a stalled request on the tablet can put the lips off the words until the clip re-seeks.
- A gap between sentences shows the idle loop (mouth closed, still moving) until the next clip is ready; the two match in pose, so it reads as a pause.

### Setup and maintenance
- Python 3.12 environment with a hand-picked package list; MuseTalk's own `requirements.txt` does not install.
- A changed `idle.mp4` needs `--redo-avatar`.
- Only tested with English speech from Kokoro.
- Not verified: behaviour over a full MSFS session at high sim load; the tone fix on many different sentences.

---

## 9. Reusing MuseTalk in another project

### What you can reuse as-is
- **The install** (section 3, steps 1-6). If MuseTalk is already on the PC, do **not** clone it again. Point the new project at the same folder (about 11 GB).
- **The server** `tools/musetalk_live.py`. It does not import anything from MAVIS. Copy it.

### What you must replace

| MAVIS-specific | What your project needs |
|---|---|
| `idle.mp4` | Your own avatar video: front-facing, steady, mouth mostly closed, stable lighting |
| `avatar_lipsync` keys in `config.yaml` | Your own config: path to MuseTalk's `python.exe`, the MuseTalk folder, a port |
| `voice/lipsync_live.py` | Your own client (start the server, poll `/health`, call `/render`). Any language works |
| Kokoro TTS | Your own TTS that writes **WAV** files, ideally one sentence at a time |
| `AvatarBox.jsx` | Your own player: silent MP4 locked to the audio clock, with a fallback loop |

### Checklist

1. MuseTalk installed (section 3, steps 1-6).
2. Prepare **your** avatar with a **different `--avatar-id`** so you do not overwrite `mavis`:
   `musetalk_batch.py --musetalk <MT> --source <your.mp4> --avatar-id <yours> --prepare-only`
   (data goes to `<MT>\results\v15\avatars\<yours>\`).
3. Run a server for it, using a **different port** if MAVIS runs at the same time:
   `<MT>\.venv\Scripts\python.exe -I musetalk_live.py --musetalk <MT> --avatar-id <yours> --port <free port>`
   Each running server loads its **own copy of the models** on the GPU. Two at once cost two copies of VRAM. If you only need one at a time, share a single server.
4. Wait for `GET /health` to return `{"ok": true}` (about 15 s after the models load).
5. For each sentence: write a WAV, `POST /render {"wav": "<abs path>", "out": "<abs path>.mp4"}`, then play the MP4 **muted** in sync with the audio.
6. Keep a **fallback** for when the server is not ready or a render is slow (MAVIS waits 4 s, then plays a talking loop).
7. Use the **same pace of work as MAVIS**: renders are serial, so queue sentences and let the next one render while the previous one plays.

### Minimal client (Python)

```python
import json, urllib.request

def render(wav, out, port=8790, timeout=60):
    body = json.dumps({"wav": str(wav), "out": str(out)}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/render", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["ok"]
```

### If you want the avatar-id per request

The server loads **one** avatar at startup (`--avatar-id`). To serve several avatars from one
process, `musetalk_live.py` needs changing so the avatar's frames, masks and latents are loaded per id and chosen from the request. That is not built yet.

### Things that will differ in another project
- A different avatar changes the tone mismatch; the tone-matching code adapts per frame but was only validated on the MAVIS avatar.
- A different frame rate: `--fps` must match the prepared avatar (25).
- A different output size: `--scale` (0.5 gives 502x676 for a 1004x1350 source).

---

## 10. Troubleshooting quick list

| Symptom | Likely cause |
|---|---|
| Avatar plays the talking loop for every sentence | Server not ready yet, `live: false`, paths wrong, or renders slower than 4 s (busy GPU) |
| Freezes or jumps between sentences after an update | Almost always an old MuseTalk server still running: see §7.1. |
| `using the MuseTalk server already on port 8790` after a code change | Old server still running; quit MAVIS fully |
| No prepared avatar error at server start | Run the avatar preparation (section 3, step 7) |
| Face looks darker during speech | Old server code (no tone matching), or `--no-tone-match` set |
| Idle shows between sentences / glow flashes | Old frontend build; hard-refresh the tablet page |
| Sim stutters when MAVIS talks | MuseTalk shares the GPU; try `live: false` to confirm |

---

## 11. Standalone setup for any other project

This section is self-contained: it needs nothing else, no other repository and no other
project. It gives you a local lip-sync server that turns *a WAV of speech* into *a silent
MP4 of your avatar saying it*, which your app plays next to the audio. The three small
helper scripts are printed in full at the end of this section (11.13); you create them
yourself by pasting them into files.

### 11.1 What you need first

- Windows with an **NVIDIA GPU**, driver **570 or newer** (the commands use CUDA 12.8).
- **Python 3.12** (`py -3.12 --version` must work) and **Git**.
- About **11 GB** free disk space (MuseTalk plus its models).
- An **avatar video** (11.4) and a **text-to-speech** engine that can write WAV files.

### 11.2 Create the three helper scripts

Make a folder for them, for example `C:\myproject\musetalk-tools\`, and paste each script from
11.13 into a file with exactly these names:

| File | What it does |
|---|---|
| `musetalk_setup.py` | Installs the `xtcocotools` stand-in and downloads the models |
| `musetalk_prepare.py` | Prepares your avatar once. Also holds the compatibility fixes MuseTalk needs on Python 3.12 / PyTorch 2.11 |
| `musetalk_server.py` | The server: loads the models once, then renders one WAV to one MP4 per request |

Do not rewrite these from MuseTalk's own examples: stock MuseTalk does not run on this
Python/PyTorch combination without the fixes inside them.

### 11.3 Install MuseTalk (PowerShell)

Put MuseTalk **outside** your project, in its own folder with its own Python environment.
Its packages clash with most other Python projects.

```powershell
$MT  = "$env:USERPROFILE\lipsync\MuseTalk"
$PY  = "$MT\.venv\Scripts\python.exe"
$TLS = "C:\myproject\musetalk-tools"          # the folder with the three scripts

# 1. MuseTalk, pinned to the tested commit
git clone https://github.com/TMElyralab/MuseTalk.git $MT
git -C $MT checkout 2536eaf

# 2. its own Python 3.12 environment
py -3.12 -m venv "$MT\.venv"
& $PY -m pip install --upgrade pip

# 3. PyTorch with CUDA 12.8
& $PY -m pip install torch==2.11.0 torchvision==0.26.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
& $PY -I -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"   # must print True

# 4. MuseTalk's libraries (a hand-picked list: its requirements.txt does NOT install on Python 3.12)
& $PY -m pip install diffusers==0.30.2 accelerate==0.28.0 transformers==4.39.2 huggingface_hub==0.36.2 `
    librosa soundfile opencv-python einops omegaconf ffmpeg-python moviepy "imageio[ffmpeg]" `
    mmengine==0.10.7 mmcv-lite==2.1.0 json_tricks munkres scipy matplotlib pycocotools pyyaml
& $PY -m pip install mmpose==1.1.0 mmdet==3.2.0 --no-deps      # --no-deps: no C++ compiler needed

# 5. the small xtcocotools stand-in that mmpose needs to import
& $PY -I "$TLS\musetalk_setup.py" shim

# 6. download the models (about 4 GB, from Hugging Face; skips files already there)
& $PY -I "$TLS\musetalk_setup.py" models --musetalk $MT
```

After step 6, `$MT\models\` holds `musetalkV15`, `sd-vae`, `whisper`, `dwpose`,
`face-parse-bisent` and `taesd`.

### 11.4 Choose and prepare your avatar

**The avatar video** (`avatar.mp4`):
- One person, **facing the camera**, head fairly steady, mouth **mostly closed**.
- Even, unchanging lighting and a plain background.
- At least **8 seconds** long; larger than about 512 px on the short side.
- Only the **first 8 seconds** are used (`--source-seconds`). They are played forward and then
  backward as a 16 s loop, so make those 8 s look natural when reversed.

**Prepare it once** (about one minute; the face detector downloads its weights on first use):

```powershell
& $PY -I "$TLS\musetalk_prepare.py" --musetalk $MT --source "C:\myproject\avatar.mp4" --avatar-id myavatar
```

This stores the avatar in `$MT\results\v15\avatars\myavatar\` (frames, face boxes, masks and
latents). Use a different `--avatar-id` for each avatar. If you change the video later, run it
again with `--redo-avatar`.

### 11.5 Run the server

```powershell
& $PY -I "$TLS\musetalk_server.py" --musetalk $MT --avatar-id myavatar --port 8790
```

It prints `MuseTalk live: serving on http://127.0.0.1:8790` after the models load
(allow one minute the first time). It listens on **127.0.0.1 only**.

**Test it without writing any code**, using any WAV of speech (your TTS output, or one cut
from a video that has sound with `musetalk_setup.py testwav --source video.mp4 --out test.wav`):

```powershell
& $PY -I "$TLS\musetalk_server.py" --musetalk $MT --avatar-id myavatar --bench "C:\myproject\test.wav"
```

It writes `test.live.mp4` next to the WAV and prints `... s per second of speech`. About 0.2-0.3
is normal on an RTX 4080-class GPU. Open the MP4 and check the lips move.

### 11.6 Call it from your app

Two endpoints, JSON over HTTP:

```
GET  /health  ->  {"ok": true, "avatar": "myavatar", "fps": 25, "size": [502, 676]}   (once models are loaded)
POST /render  {"wav": "C:/abs/path/in.wav", "out": "C:/abs/path/out.mp4", "start": 0}
              ->  {"ok": true, "secs": 1.23, "frames": 100, "start": 0, "end": 100, "prof": {...}}   (blocks until done)
```

- Use **absolute paths**; the server and your app share the same disk.
- `start` (optional, 0-399) is the frame of the avatar's 400-frame loop the clip begins on. **Pass the previous sentence's `end` as the next `start`** and the head does not jump between sentences. The loop is the avatar video's first 8 s forward then backward, so for a silent idle you can show the same loop (build it with ffmpeg: the first 8 s at 25 fps, followed by itself reversed) and resume it from frame `end`.
- `/render` is **blocking** and the server does **one render at a time**. Send sentences in order and let the next one render while the previous one plays.
- Errors come back as HTTP 500 with `{"ok": false, "error": "..."}`.

Python:

```python
import json, urllib.request

def server_ready(port=8790):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as r:
            return bool(json.loads(r.read()).get("ok"))
    except OSError:
        return False

def render(wav, out, port=8790):
    body = json.dumps({"wav": str(wav), "out": str(out)}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/render", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["ok"]
```

Node (server side) with `fetch`:

```js
const r = await fetch("http://127.0.0.1:8790/render", {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ wav: "C:/work/s1.wav", out: "C:/work/s1.mp4" }),
});
const { ok } = await r.json();
```

**Start the server from your app** (optional): launch the command in 11.5 as a child process
with no window, poll `/health` every second (allow up to about 4 minutes the first time), and
stop it when your app exits. If something already answers on the port, use that instead of
starting a second server.

### 11.7 Play the result

The MP4 has **no sound**. Play it muted next to your own audio, and keep it locked to the
audio clock. A minimal browser version:

```html
<audio id="voice"></audio>
<video id="face" muted playsinline></video>
<script>
  function sayWithFace(audioUrl, videoUrl) {
    const a = document.getElementById("voice"), v = document.getElementById("face");
    a.src = audioUrl;  v.src = videoUrl;  v.currentTime = 0;
    a.play();  v.play();
    const follow = () => {
      if (a.paused || a.ended) { v.pause(); return; }
      const off = a.currentTime - v.currentTime;
      if (Math.abs(off) > 0.25) v.currentTime = a.currentTime;               // too far apart: jump
      else v.playbackRate = Math.min(1.1, Math.max(0.9, 1 + off * 0.5));     // close: nudge the speed
      requestAnimationFrame(follow);
    };
    requestAnimationFrame(follow);
  }
</script>
```

Things that make it look good (all learned the hard way):
- Put the avatar's **idle loop underneath** and the lip-sync clip on top. Show the clip only once it is actually **playing**.
- **Never hold a frame.** When a clip ends, carry on with an idle loop made of the same frames from that frame, and fetch the next sentence's media ahead of time.
- Use **two** clip `<video>` elements in turn and let the new one **dissolve in over about 400 ms** (or cut, if its first frame is where the picture already is). If you start every clip on frame 0 the pose jumps at each sentence; passing `start` (above) removes most of it, and the dissolve hides the rest.
- Keep any highlight or border around the avatar steady between sentences; toggling it per sentence reads as a brightness flicker.
- Have a **fallback** (a generic talking loop, or the idle loop) for sentences with no clip.

### 11.8 Audio input

Any normal speech WAV works (tested with 16 kHz mono and with 24 kHz output from a neural TTS).
Write **one WAV per sentence**; very long clips take proportionally longer to render.

### 11.9 Settings you may want to change (`musetalk_server.py`)

| Flag | Default | Effect |
|---|---|---|
| `--decoder` | `taesd` | `taesd` = fast, softer detail. `sd` = MuseTalk's own, about 3x slower, sharper |
| `--scale` | `0.5` | Output size as a fraction of the avatar video's. Raise for sharper video, costs speed |
| `--crf` | `23` | MP4 quality (lower is better and larger) |
| `--batch-size` | `16` | Frames per GPU pass |
| `--fps` | `25` | Must match the prepared avatar |
| `--port` | `8790` | Use another port for a second server |
| `--no-tone-match` | off | Turns off the skin colour matching (see 11.10) |

### 11.10 How the server behaves, and a fix it contains

Per request: Whisper turns the audio into features (one per video frame, 25 fps), MuseTalk's
UNet predicts the lower face for each frame, a tiny decoder (TAESD) turns it into pixels, the
face is pasted into the original frame through a soft mask, and the frames stream into ffmpeg,
which writes the silent MP4.

The server also **colour-matches the generated skin to the real skin**. Without it the
generated lower face renders about 9-13% darker than the video around it (forehead,
background and neck were within 1-2%), which shows as a dark patch appearing whenever
someone speaks. The fix measures, per frame, a smooth gain map (`blur(real x mask) /
blur(generated x mask)`, clamped to 0.8-1.25, smoothed over frames) and applies it before
pasting. After it, the regions measured within about 3% of the original on the test avatar.
It costs about 1.4 ms per frame; `--no-tone-match` turns it off. The encoder also uses
accurate colour conversion (`scale=flags=accurate_rnd+full_chroma_int+bicubic`), because the
default conversion to 4:2:0 darkened the whole picture by about 1 level.

### 11.11 What to expect (limits in short)

- About **0.2-0.3 s of rendering per 1 s of speech** (RTX 4080, TAESD, half-size). A sentence over about **12 s of speech (30-35 words)** takes longer than a 4 s wait; decide what your app does when a render is slow.
- **One render at a time**, and it shares the GPU with whatever else you run (games, simulators, other models). On a busy GPU one test render took 12 s instead of 1.2 s.
- **First start takes about 1 minute** (model load plus a warm-up render); plan a fallback until `/health` answers.
- Only the **lower face** is repainted; eyes, hair and head motion come from your loop video. No blinks or nods in time with speech.
- The loop is **8 s, played forward then backward**. With `start` you can make each sentence continue the previous one's pose; without it every clip starts on frame 0 and the pose jumps (hide it with a short dissolve).
- Half-size output and the tiny decoder lose fine mouth and teeth detail; `--decoder sd` is sharper and about 3x slower.
- Skin tone was corrected to within about 3% on the one avatar and sentence tested; check yours.
- The clip is silent and the browser must follow the audio clock; a stalled network request can put the lips off the words until the player re-seeks.
- A server that is still running keeps serving **old code and old settings**; stop it fully after any change.
- Tested with **English speech** only.

### 11.12 Setup checklist and common problems

1. [ ] NVIDIA driver 570+, Python 3.12, Git, 11 GB free
2. [ ] Three scripts created from 11.13
3. [ ] MuseTalk cloned at `2536eaf`, own `.venv`, PyTorch prints `True`
4. [ ] Libraries, `mmpose`/`mmdet` with `--no-deps`, `xtcocotools` stand-in installed
5. [ ] Models downloaded (`models\` has six folders)
6. [ ] Avatar prepared (`results\v15\avatars\<id>\latents.pt` exists)
7. [ ] `--bench` produces an MP4 where the lips move
8. [ ] Server answers `/health`; your app can `POST /render`
9. [ ] Your player keeps the MP4 locked to the audio and has a fallback

| Symptom | Fix |
|---|---|
| `torch.cuda.is_available()` is `False` | Update the NVIDIA driver to 570+; reinstall torch with the `cu128` index URL |
| `No prepared avatar at ...` when starting the server | Run `musetalk_prepare.py` with the **same** `--avatar-id` |
| Lips off from the voice | Player is not following the audio clock (11.7) |
| Face tint differs from the loop video | Server running old code, or `--no-tone-match` set; restart the server |
| A code or model change has no effect | An old server is still running on that port; stop it and start again |
| `.venv ... won't start` after copying a MuseTalk folder from another PC | Delete the `.venv` folder and redo steps 2-5 |

### 11.13 The three scripts

Paste each block into a file with the name in its heading, in your tools folder (11.2).

#### `musetalk_setup.py`

```python
"""Helper steps for installing MuseTalk, run with MuseTalk's own Python (-I).

  shim                                   xtcocotools stand-in (mmpose imports it; inference never uses it)
  models  --musetalk DIR                 download the models (skips files already there)
  testwav --source MP4 --out WAV         a 16 kHz mono WAV from a video's sound (for a speed test)
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import sysconfig
from pathlib import Path

MODELS = [
    ("TMElyralab/MuseTalk", ["musetalkV15/musetalk.json", "musetalkV15/unet.pth"], ""),
    ("stabilityai/sd-vae-ft-mse", ["config.json", "diffusion_pytorch_model.bin"], "sd-vae"),
    ("openai/whisper-tiny", ["config.json", "pytorch_model.bin", "preprocessor_config.json"], "whisper"),
    ("yzd-v/DWPose", ["dw-ll_ucoco_384.pth"], "dwpose"),
    ("ManyOtherFunctions/face-parse-bisent", ["79999_iter.pth", "resnet18-5c106cde.pth"], "face-parse-bisent"),
    ("madebyollin/taesd", ["config.json", "diffusion_pytorch_model.safetensors"], "taesd"),
]


def shim(_a) -> None:
    d = Path(sysconfig.get_paths()["purelib"]) / "xtcocotools"
    d.mkdir(exist_ok=True)
    (d / "__init__.py").write_text('"""Stand-in: mmpose imports xtcocotools for its datasets only; '
                                   'MuseTalk inference never uses it."""\n', encoding="utf-8")
    for m in ("coco", "cocoeval", "mask"):
        (d / f"{m}.py").write_text(f"from pycocotools.{m} import *  # noqa\n", encoding="utf-8")
    print(f"xtcocotools stand-in: {d}")


def models(a) -> None:
    from huggingface_hub import hf_hub_download
    root = Path(a.musetalk) / "models"
    for repo, files, sub in MODELS:
        dest = root / sub if sub else root
        for f in files:
            have = dest / f
            if have.exists() and have.stat().st_size > 0:
                print(f"  have  {have.relative_to(root)}  ({have.stat().st_size / 1e6:,.0f} MB)")
                continue
            print(f"  get   {repo}/{f} ...", flush=True)
            p = Path(hf_hub_download(repo, f, local_dir=str(dest)))
            print(f"  ok    {p.relative_to(root)}  ({p.stat().st_size / 1e6:,.0f} MB)")


def testwav(a) -> None:
    import imageio_ffmpeg
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error", "-i", a.source, "-vn",
                    "-ac", "1", "-ar", "16000", a.out], check=True)
    print(f"test audio: {a.out}")


ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
sub = ap.add_subparsers(dest="cmd", required=True)
sub.add_parser("shim").set_defaults(fn=shim)
m = sub.add_parser("models")
m.add_argument("--musetalk", required=True)
m.set_defaults(fn=models)
t = sub.add_parser("testwav")
t.add_argument("--source", required=True)
t.add_argument("--out", required=True)
t.set_defaults(fn=testwav)
args = ap.parse_args()
args.fn(args)
```

#### `musetalk_prepare.py`

```python
"""Prepare an avatar for MuseTalk: find and mask the face on every frame of a short video, once.

Run it with MuseTalk's own Python, from anywhere:

  <MuseTalk>/.venv/Scripts/python.exe musetalk_prepare.py --musetalk <MuseTalk> \
      --source avatar.mp4 --avatar-id myavatar

Only the first --source-seconds of the video are used (default 8 s), at --fps, and they
are played forward then backward as a loop. The result is cached in
<MuseTalk>/results/v15/avatars/<avatar-id>; musetalk_server.py renders with it.
Use --redo-avatar after changing the video.
Built on MuseTalk's scripts/realtime_inference.py (its Avatar class).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
ap.add_argument("--musetalk", required=True, help="the MuseTalk checkout")
ap.add_argument("--source", required=True, help="the avatar video the mouth is drawn onto")
ap.add_argument("--source-seconds", type=float, default=8.0,
                help="use only the start of the source (it ping-pongs, so long sentences still fit)")
ap.add_argument("--avatar-id", default="myavatar")
ap.add_argument("--fps", type=int, default=25)
ap.add_argument("--batch-size", type=int, default=16)
ap.add_argument("--redo-avatar", action="store_true", help="prepare the avatar again (new source video)")
cli = ap.parse_args()
for _s in (sys.stdout, sys.stderr):            # MuseTalk prints CJK brackets; Windows consoles are cp1252
    _s.reconfigure(encoding="utf-8", errors="replace")

MT = Path(cli.musetalk).resolve()
SOURCE = Path(cli.source).resolve()
os.chdir(MT)                                   # MuseTalk loads its models from ./models, ./musetalk
sys.path[:0] = [str(MT), str(MT / "musetalk" / "utils")]

# ffmpeg: the one imageio-ffmpeg ships, if none is on PATH
if not shutil.which("ffmpeg"):
    import imageio_ffmpeg
    exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    bin_dir = MT / ".ffmpeg"
    bin_dir.mkdir(exist_ok=True)
    if not (bin_dir / "ffmpeg.exe").exists():
        shutil.copy(exe, bin_dir / "ffmpeg.exe")
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
FFMPEG = shutil.which("ffmpeg")

import torch  # noqa: E402
from transformers import WhisperModel  # noqa: E402


def _cspnext_only():
    """Register mmdet's CSPNeXt backbone (DWPose's config names it) without the
    rest of mmdet, whose models need mmcv's compiled ops (mmcv-lite has none)."""
    import importlib
    import types
    try:
        import mmdet
    except ImportError:
        return
    base = Path(mmdet.__file__).parent / "models"
    for name, sub in (("mmdet.models", ""), ("mmdet.models.layers", "layers"),
                      ("mmdet.models.backbones", "backbones")):
        if name not in sys.modules:
            m = types.ModuleType(name)
            m.__path__ = [str(base / sub)]
            sys.modules[name] = m
    sys.modules["mmdet.models.layers"].CSPLayer = \
        importlib.import_module("mmdet.models.layers.csp_layer").CSPLayer
    importlib.import_module("mmdet.models.backbones.cspnext")


_cspnext_only()


def _numpy_safe_globals():
    """torch>=2.6 loads checkpoints weights-only; DWPose's carries a little numpy
    metadata. Allow just those numpy types rather than turning the check off."""
    import numpy as np
    import numpy.dtypes
    from numpy.core.multiarray import _reconstruct, scalar
    # the pickle names numpy 1's paths; numpy 2 keeps them only as aliases
    allow = [(_reconstruct, "numpy.core.multiarray._reconstruct"),
             (scalar, "numpy.core.multiarray.scalar"), np.ndarray, np.dtype]
    allow += [c for c in vars(numpy.dtypes).values() if isinstance(c, type) and issubclass(c, np.dtype)]
    from mmengine.logging.history_buffer import HistoryBuffer   # DWPose's training log
    allow.append(HistoryBuffer)
    torch.serialization.add_safe_globals(allow)


_numpy_safe_globals()

import scripts.realtime_inference as rti  # noqa: E402
from musetalk.utils.audio_processor import AudioProcessor  # noqa: E402
from musetalk.utils.face_parsing import FaceParsing  # noqa: E402
from musetalk.utils.utils import load_all_model  # noqa: E402

# The face parser first loads ImageNet resnet18 weights, then its own checkpoint
# (79999_iter.pth), which holds every one of those layers again. The resnet18
# file is in torch's old .tar format, which can't be loaded weights-only, so
# skip that redundant first step.
for _name, _mod in list(sys.modules.items()):
    if _name.endswith("face_parsing.resnet") and hasattr(_mod, "Resnet18"):
        _mod.Resnet18.init_weight = lambda self, model_path: None

# the settings realtime_inference.py's own command line would give (v1.5)
rti.args = argparse.Namespace(
    version="v15", extra_margin=10, parsing_mode="jaw", left_cheek_width=90, right_cheek_width=90,
    audio_padding_length_left=2, audio_padding_length_right=2, skip_save_images=False,
    batch_size=cli.batch_size, fps=cli.fps)
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"MuseTalk on {torch.cuda.get_device_name(0) if device.type == 'cuda' else 'CPU (slow)'}")
vae, unet, pe = load_all_model(unet_model_path="./models/musetalkV15/unet.pth", vae_type="sd-vae",
                               unet_config="./models/musetalkV15/musetalk.json", device=device)
pe = pe.half().to(device)
vae.vae = vae.vae.half().to(device)
unet.model = unet.model.half().to(device)
weight_dtype = unet.model.dtype
whisper = WhisperModel.from_pretrained("./models/whisper").to(device=device, dtype=weight_dtype).eval()
whisper.requires_grad_(False)
rti.device, rti.vae, rti.unet, rti.pe = device, vae, unet, pe
rti.timesteps = torch.tensor([0], device=device)
rti.audio_processor = AudioProcessor(feature_extractor_path="./models/whisper")
rti.weight_dtype, rti.whisper = weight_dtype, whisper
rti.fp = FaceParsing(left_cheek_width=90, right_cheek_width=90)

# the avatar: the start of the source video, at the clips' frame rate
avatar_dir = MT / "results" / "v15" / "avatars" / cli.avatar_id
if cli.redo_avatar and avatar_dir.exists():
    shutil.rmtree(avatar_dir)
prepare = not avatar_dir.exists()
src = SOURCE
if prepare:
    src = MT / "results" / f"{cli.avatar_id}_source.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(SOURCE), "-t", str(cli.source_seconds),
                    "-r", str(cli.fps), "-an", str(src)], check=True)
    print(f"preparing the avatar from {SOURCE.name} (first {cli.source_seconds:g} s) ...")
avatar = rti.Avatar(avatar_id=cli.avatar_id, video_path=str(src), bbox_shift=0,
                    batch_size=cli.batch_size, preparation=prepare)
print(f"avatar ready: {avatar_dir}")
```

#### `musetalk_server.py`

```python
"""MuseTalk lip-sync on demand: a small local server that turns a WAV into a silent MP4.

Run it with MuseTalk's own Python:

  <MuseTalk>/.venv/Scripts/python.exe musetalk_server.py --musetalk <MuseTalk> --avatar-id myavatar --port 8790

MuseTalk (https://github.com/TMElyralab/MuseTalk, MIT) re-draws the mouth on
frames of the avatar video to match the audio. The models load once and the
avatar is the one musetalk_prepare.py prepared (cached under
<MuseTalk>/results/v15/avatars/<avatar-id>; run that first). Each request then turns
a WAV into a silent MP4 of the avatar saying it -- frames go straight from the GPU
into the encoder, at --scale of the avatar video's size.

  POST /render {"wav": path, "out": path, "start": frame}  -> {"ok": true, "secs": render time, "frames": n, "end": frame}
                  (start, optional: which frame of the avatar's loop the clip begins on, 0..N-1;
                   begin the next sentence on the previous one's "end" and the head doesn't jump)
  GET  /health                             -> {"ok": true, ...} once the models are loaded

--bench WAV renders one file and prints the timing instead of serving.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import pickle
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
ap.add_argument("--musetalk", required=True, help="the MuseTalk checkout")
ap.add_argument("--avatar-id", default="myavatar")
ap.add_argument("--port", type=int, default=8790)
ap.add_argument("--fps", type=int, default=25)
ap.add_argument("--batch-size", type=int, default=16)
ap.add_argument("--scale", type=float, default=0.5, help="output size, as a fraction of the avatar video's")
ap.add_argument("--crf", type=int, default=23)
ap.add_argument("--decoder", choices=("taesd", "sd"), default="taesd",
                help="taesd: the tiny decoder (models/taesd), several times faster; sd: MuseTalk's own VAE")
ap.add_argument("--no-tone-match", dest="tone_match", action="store_false",
                help="don't colour-match the generated lower face to the real skin (see _blend)")
ap.add_argument("--bench", help="render this WAV once, print the timing, exit")
ap.add_argument("--bench-start", type=int, default=0, help="the avatar-loop frame --bench starts on")
ap.add_argument("--bench-out", help="where --bench writes its MP4 (default: next to the WAV)")
cli = ap.parse_args()
for _s in (sys.stdout, sys.stderr):            # MuseTalk prints CJK text; Windows consoles are cp1252
    _s.reconfigure(encoding="utf-8", errors="replace")

MT = Path(cli.musetalk).resolve()
os.chdir(MT)                                   # MuseTalk loads its models from ./models
sys.path[:0] = [str(MT), str(MT / "musetalk" / "utils")]

if not shutil.which("ffmpeg"):
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
else:
    FFMPEG = shutil.which("ffmpeg")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import torch  # noqa: E402
from transformers import WhisperModel  # noqa: E402

# Same compatibility shims as musetalk_prepare.py (see musetalk_prepare.py): torch>=2.6
# weights-only loading. Inference needs none of mmpose/DWPose here -- the
# avatar's landmarks were found when it was prepared.
import numpy.dtypes  # noqa: E402
from numpy.core.multiarray import _reconstruct, scalar  # noqa: E402

torch.serialization.add_safe_globals(
    [(_reconstruct, "numpy.core.multiarray._reconstruct"), (scalar, "numpy.core.multiarray.scalar"),
     np.ndarray, np.dtype]
    + [c for c in vars(numpy.dtypes).values() if isinstance(c, type) and issubclass(c, np.dtype)])

from musetalk.utils.audio_processor import AudioProcessor  # noqa: E402
from musetalk.utils.utils import datagen, load_all_model  # noqa: E402

FPS = cli.fps
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
t_load = time.time()
vae, unet, pe = load_all_model(unet_model_path="./models/musetalkV15/unet.pth", vae_type="sd-vae",
                               unet_config="./models/musetalkV15/musetalk.json", device=device)
pe = pe.half().to(device)
vae.vae = vae.vae.half().to(device)
unet.model = unet.model.half().to(device)
dtype = unet.model.dtype
whisper = WhisperModel.from_pretrained("./models/whisper").to(device=device, dtype=dtype).eval()
whisper.requires_grad_(False)
audio_processor = AudioProcessor(feature_extractor_path="./models/whisper")
timesteps = torch.tensor([0], device=device)

if cli.decoder == "taesd":
    # TAESD (https://github.com/madebyollin/taesd, MIT): a tiny decoder for the
    # same latents as the SD VAE MuseTalk uses -- most of a frame's GPU time
    # otherwise -- trading a little fine detail for speed. It takes the latents
    # as the UNet gives them (already scaled).
    from diffusers import AutoencoderTiny
    tiny = AutoencoderTiny.from_pretrained("./models/taesd", torch_dtype=dtype).to(device).eval()

    def decode_faces(pred):
        img = tiny.decode(pred.to(dtype)).sample          # -1..1, RGB
        img = ((img / 2 + 0.5).clamp(0, 1) * 255).round().to(torch.uint8)
        return img.permute(0, 2, 3, 1).flip(-1).cpu().numpy()   # BGR, like the frames
else:
    def decode_faces(pred):
        return vae.decode_latents(pred.to(dtype=vae.vae.dtype))

# ---- the prepared avatar: frames, face boxes, masks, face latents ----------
AV = MT / "results" / "v15" / "avatars" / cli.avatar_id
if not (AV / "latents.pt").exists():
    sys.exit(f"No prepared avatar at {AV}: run musetalk_prepare.py first.")


def _read_sorted(folder: Path, flags=cv2.IMREAD_COLOR):
    files = sorted(folder.glob("*.png"), key=lambda p: int(p.stem)) or \
        sorted(folder.glob("*.jpg"), key=lambda p: int(p.stem))
    return [cv2.imread(str(f), flags) for f in files]


latents = torch.load(AV / "latents.pt")
coords = pickle.loads((AV / "coords.pkl").read_bytes())
mask_boxes = pickle.loads((AV / "mask_coords.pkl").read_bytes())
frames = _read_sorted(AV / "full_imgs")
masks = _read_sorted(AV / "mask", cv2.IMREAD_GRAYSCALE)
# (saved already played forward then backward: the cycle MuseTalk's Avatar loops)
N = len(frames)
assert len(masks) == len(coords) == len(mask_boxes) == len(latents) == N, \
    (len(frames), len(masks), len(coords), len(mask_boxes), len(latents))
H, W = frames[0].shape[:2]
OUT_W = int(round(W * cli.scale / 2)) * 2      # even sizes for yuv420p
OUT_H = int(round(H * cli.scale / 2)) * 2
print(f"MuseTalk live: {torch.cuda.get_device_name(0) if device.type == 'cuda' else 'CPU (slow)'}, "
      f"avatar {cli.avatar_id} ({N} frames, {W}x{H} -> {OUT_W}x{OUT_H}), loaded in {time.time() - t_load:.0f} s",
      flush=True)


def _prepare(i: int):
    """Frame i at the output size, its face box there, and its mask cut down to
    where it isn't 0 (so a frame's blend touches only the lower face)."""
    sx, sy = OUT_W / W, OUT_H / H
    small = cv2.resize(frames[i], (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
    # the mask lives in its crop box, which can run past the frame's edge
    xs, ys, xe, ye = mask_boxes[i]
    full = np.zeros((H, W), np.uint8)
    cx0, cy0, cx1, cy1 = max(xs, 0), max(ys, 0), min(xe, W), min(ye, H)
    full[cy0:cy1, cx0:cx1] = masks[i][cy0 - ys:cy1 - ys, cx0 - xs:cx1 - xs]
    full = cv2.resize(full, (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
    yy, xx = np.nonzero(full)
    box = (int(xx.min()), int(yy.min()), int(xx.max()) + 1, int(yy.max()) + 1) if len(xx) else (0, 0, 0, 0)
    alpha = (full[box[1]:box[3], box[0]:box[2]].astype(np.float32) / 255.0)[..., None]
    x1, y1, x2, y2 = coords[i]
    face_box = (max(int(round(x1 * sx)), 0), max(int(round(y1 * sy)), 0),
                min(int(round(x2 * sx)), OUT_W), min(int(round(y2 * sy)), OUT_H))
    return small, face_box, box, alpha


prepared = [_prepare(i) for i in range(N)]
del frames, masks

# Every render runs on this one thread -- one sentence at a time on the GPU, and
# CUDA/cuDNN's per-thread state (warmed up once) is kept between sentences;
# the HTTP server would otherwise use a fresh, cold thread per request.
_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="musetalk")


TONE_SMOOTH = 0.7           # how much of the last frame's tone map carries over (no flicker from frame to frame)
TONE_LIMITS = (0.8, 1.25)   # the correction never goes beyond this gain, whatever the frame shows
TONE_DOWN = 4               # the tone map is worked out at 1/4 size
TONE_SIGMA = 7.0            # ... and blurred this much (in those 1/4 pixels): the mouth opening hardly counts


def _tone_map(real: np.ndarray, gen: np.ndarray, alpha: np.ndarray, prev):
    """A smooth, per-pixel colour gain that makes the generated skin match the real
    skin around it: blur(real * mask) / blur(generated * mask)."""
    h, w = alpha.shape[:2]
    sw, sh = max(w // TONE_DOWN, 4), max(h // TONE_DOWN, 4)
    wt = cv2.resize(alpha[..., 0] ** 2, (sw, sh), interpolation=cv2.INTER_AREA)[..., None]
    r = cv2.resize(real, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32) * wt
    g = cv2.resize(gen, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32) * wt
    blur = lambda x: cv2.GaussianBlur(x, (0, 0), TONE_SIGMA)  # noqa: E731
    gain = (blur(r) + 1e-3) / (blur(g) + 1e-3)
    gain = np.clip(gain, *TONE_LIMITS)
    if prev is not None:
        gain = cv2.resize(prev, (sw, sh), interpolation=cv2.INTER_LINEAR) * TONE_SMOOTH + gain * (1.0 - TONE_SMOOTH)
    return gain


def _blend(i: int, face: np.ndarray, tone: dict) -> np.ndarray:
    """Frame i of the avatar, at the output size, with the generated mouth area
    pasted in through its soft mask.

    The generated lower face comes out darker and a little more saturated than the
    real skin around it (the model + the tiny decoder), so it would flash darker
    whenever a sentence plays. `tone` carries a smooth colour-gain map, measured
    each frame where the mask is solid and smoothed over the frames; it is applied
    to the generated face before it is pasted."""
    small, (fx1, fy1, fx2, fy2), (bx0, by0, bx1, by1), alpha = prepared[i]
    out = small.copy()
    pasted = small.copy()
    pasted[fy1:fy2, fx1:fx2] = cv2.resize(face, (fx2 - fx1, fy2 - fy1), interpolation=cv2.INTER_AREA)
    b = (slice(by0, by1), slice(bx0, bx1))
    if cli.tone_match and alpha.size and alpha.max() > 0.5:
        gain = tone["map"] = _tone_map(small[b], pasted[b], alpha, tone.get("map"))
        full = cv2.resize(gain, (bx1 - bx0, by1 - by0), interpolation=cv2.INTER_LINEAR)
        pasted[b] = np.clip(pasted[b].astype(np.float32) * full, 0, 255).astype(np.uint8)
    out[b] = (pasted[b] * alpha + small[b] * (1.0 - alpha)).astype(np.uint8)
    return out


def render(wav: str, out: str, start: int = 0) -> dict:
    return _worker.submit(_render, wav, out, start).result()


@torch.no_grad()
def _render(wav: str, out: str, start: int = 0) -> dict:
    """`start`: which frame of the avatar's loop (0..N-1) the clip begins on. A sentence
    that starts where the last one ended, or where the idle loop is, has no jump in pose."""
    t0 = time.time()
    start = int(start) % N
    lat = latents[start:] + latents[:start] if start else latents      # the loop, begun at `start`
    if True:
        feats, length = audio_processor.get_audio_feature(wav, weight_dtype=dtype)
        chunks = audio_processor.get_whisper_chunk(feats, device, dtype, whisper, length, fps=FPS,
                                                   audio_padding_length_left=2, audio_padding_length_right=2)
        tmp = f"{out}.part.mp4"
        enc = subprocess.Popen(
            [FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}",
             "-r", str(FPS), "-i", "-", "-vf", "scale=flags=accurate_rnd+full_chroma_int+bicubic",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", str(cli.crf),
             "-pix_fmt", "yuv420p",
             # Label the clip BT.709, limited range, like the avatar video it is drawn on, without
             # touching a pixel (a bitstream filter rewrites only the stream's colour tags). Unlabelled,
             # a clip this small is decoded by browsers as BT.601: a visibly paler, less red picture
             # than the avatar's own video next to it.
             "-bsf:v", "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0",
             "-movflags", "+faststart", tmp],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        n = 0
        tone: dict = {}                        # this sentence's running colour correction (see _blend)
        prof = {"audio": time.time() - t0, "gpu": 0.0, "blend": 0.0, "write": 0.0}
        try:
            bs = cli.batch_size
            for whisper_batch, latent_batch in datagen(chunks, lat, bs, device=device):
                tg = time.time()
                real = len(latent_batch)
                if real < bs:
                    # a sentence's last, short batch: pad it to the usual size, so the GPU
                    # always runs the one shape it was warmed up on
                    whisper_batch = torch.cat([whisper_batch, whisper_batch[-1:].expand(bs - real, *whisper_batch.shape[1:])])
                    latent_batch = torch.cat([latent_batch, latent_batch[-1:].expand(bs - real, *latent_batch.shape[1:])])
                audio_feat = pe(whisper_batch.to(device))
                pred = unet.model(latent_batch.to(device=device, dtype=dtype), timesteps,
                                  encoder_hidden_states=audio_feat).sample
                faces = decode_faces(pred[:real])
                prof["gpu"] += time.time() - tg
                for face in faces:
                    tb = time.time()
                    img = _blend((start + n) % N, face.astype(np.uint8), tone)
                    tw = time.time()
                    enc.stdin.write(img.tobytes())
                    prof["blend"] += tw - tb
                    prof["write"] += time.time() - tw
                    n += 1
            enc.stdin.close()
            err = enc.stderr.read().decode(errors="replace")
            if enc.wait() != 0:
                raise RuntimeError(f"encoder failed: {err[-300:]}")
        except BaseException:
            enc.kill()
            enc.wait()                         # (Windows: the file stays locked until it has exited)
            try:
                Path(tmp).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        os.replace(tmp, out)
    return {"ok": True, "secs": round(time.time() - t0, 3), "frames": n, "start": start, "end": (start + n) % N,
            "prof": {k: round(v, 3) for k, v in prof.items()}}


def warm_up() -> None:
    """One throwaway render (of a second of silence), so the first real sentence
    doesn't pay for CUDA's kernel tuning: seconds otherwise."""
    import tempfile
    import wave
    with tempfile.TemporaryDirectory(prefix="musetalk_warm_") as d:
        wav = os.path.join(d, "warm.wav")
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(bytes(2 * 16000))
        t = time.time()
        render(wav, os.path.join(d, "warm.mp4"))
        print(f"MuseTalk live: warmed up in {time.time() - t:.1f} s", flush=True)


warm_up()

if cli.bench:
    out = cli.bench_out or str(Path(cli.bench).with_suffix(".live.mp4"))
    r = render(cli.bench, out, cli.bench_start)
    dur = r["frames"] / FPS
    print(f"{r['frames']} frames ({dur:.1f} s of speech) in {r['secs']:.2f} s "
          f"= {r['secs'] / dur:.2f} s per second of speech -> {out}  {r['prof']}")
    sys.exit(0)


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._reply(200, {"ok": True, "avatar": cli.avatar_id, "fps": FPS, "size": [OUT_W, OUT_H]})
        else:
            self._reply(404, {"ok": False})

    def do_POST(self):  # noqa: N802
        if self.path != "/render":
            return self._reply(404, {"ok": False})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            self._reply(200, render(str(req["wav"]), str(req["out"]), int(req.get("start") or 0)))
        except Exception as e:                 # noqa: BLE001 -- report it, keep serving
            self._reply(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def log_message(self, *a):                 # quiet
        pass


srv = ThreadingHTTPServer(("127.0.0.1", cli.port), Handler)
print(f"MuseTalk live: serving on http://127.0.0.1:{cli.port}", flush=True)
srv.serve_forever()
```
