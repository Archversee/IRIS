# MuseTalk lip-sync: how it is set up, how it works, how to reuse it, and its limits

This is the working guide for the avatar lip-sync in MAVIS. It covers what is installed on
this PC, how a sentence becomes a video, what to copy to use MuseTalk in another project,
and what it cannot do. For the step-by-step install with troubleshooting see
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
7. **Prepare the avatar once**: `tools/musetalk_batch.py --prepare-only --source <idle.mp4>`. Settings used: v1.5, `extra_margin=10`, jaw parsing, cheek widths 90, 25 fps, first 8 s of the video.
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
POST /render {"wav": "<path>", "out": "<path>"} -> {"ok": true, "secs": 1.23, "frames": 100, "prof": {...}}
```

Command line: `--musetalk DIR` (required), `--avatar-id mavis`, `--port 8790`, `--fps 25`,
`--batch-size 16`, `--scale 0.5`, `--crf 23`, `--decoder taesd|sd`, `--no-tone-match`,
`--bench WAV [--bench-out MP4]`.

### 4.4 On the tablet (`frontend/src/live/components/AvatarBox.jsx`)

- `idle.mp4` loops underneath, muted.
- Over it, one wrapper holds the `intro.mp4` talking loop and **two** lip-sync clip players, used in turn.
- A new clip loads in the hidden player and dissolves in over 200 ms **once it is actually playing**; the old clip stays up (frozen on its last frame) until then, so idle never flashes through.
- The video follows the voice's audio clock: it seeks if more than 0.25 s apart, otherwise nudges its speed (0.9x-1.1x).
- After the last sentence the last frame is held for 1.2 s (`HOLD_MS`) so a short gap never returns to idle. Then it fades out over 250 ms to the idle loop, which is first moved to the pose the clip ended on.
- The blue glow ring around the avatar is held on through the gaps as well.

### 4.5 What plays when

| Video | When | Made by |
|---|---|---|
| `idle.mp4` | Constantly, underneath; shown alone when MAVIS is silent | Pre-rendered |
| Per-sentence MP4 | Each spoken sentence, if ready within 4 s | **MuseTalk, live** |
| `intro.mp4` | Any sentence with no clip (too slow, server down, render failed) | Pre-rendered |
| `intro_beginner.mp4`, `intro_training.mp4`, `fion.mp4` | Nothing in the current code references them | Leftovers |

---

## 5. Where the files are

| What | Where |
|---|---|
| Avatar videos | `frontend/public/media/avatar/` (`frontend/dist/media/avatar/` is a build copy) |
| Server | `MAVIS/ai-instructor/tools/musetalk_live.py` |
| Avatar preparation / old batch mode | `MAVIS/ai-instructor/tools/musetalk_batch.py` |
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
3. **Gaps between sentences showed the idle loop.** Fixed with the 1.2 s hold, the two alternating clip players, and a single fade to idle.
4. **Glow ring flickered between sentences.** It dropped for about 0.2 s, darkening the top of the frame. It is now held on through the gaps.
5. **Pose jump at each sentence start.** Every clip starts at avatar frame 0. Hidden with a 200 ms dissolve; not removed (see 8).

---

## 7. Operating notes

- **After changing server code, fully quit MAVIS.** An already-running MuseTalk server keeps serving the old code and MAVIS will reuse it. Look for `live lip-sync: ready`, not `using the MuseTalk server already on port`.
- **GPU is shared with the sim.** If MSFS stutters while MAVIS talks, set `avatar_lipsync.live: false` to check whether lip-sync is the cause.
- **To bench without MAVIS:**
  `MuseTalk\.venv\Scripts\python.exe -I tools\musetalk_live.py --musetalk <MuseTalk> --bench <wav>`
- **Paths in `config.yaml`** contain the Windows user name; do not commit one PC's paths over another's.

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
- **Loop is 8 s, ping-pong.** Each clip starts at frame 0, so the pose jumps slightly at each sentence start (hidden by the dissolve, not removed). Carrying the phase from sentence to sentence is not safe: renders can be made ahead of time and out of order.
- **Half-size output and the tiny decoder** lose fine mouth and teeth detail. The `sd` decoder is sharper and about 3x slower.
- **Skin tone** is matched to within about 3% on the one 4 s sentence I tested; other sentences may differ slightly, and the lips themselves cannot be colour-corrected.
- **Colour tags.** The MuseTalk clips and `idle.mp4` are both untagged `yuv420p`. A browser may decode them with slightly different matrices. Measured as about 1 level of hue shift; left alone.

### Sync and playback
- The clip is silent and the browser follows the audio clock; a stalled request on the tablet can put the lips off the words until the clip re-seeks.
- A gap between sentences longer than 1.2 s returns to idle.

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
| `using the MuseTalk server already on port 8790` after a code change | Old server still running; quit MAVIS fully |
| No prepared avatar error at server start | Run the avatar preparation (section 3, step 7) |
| Face looks darker during speech | Old server code (no tone matching), or `--no-tone-match` set |
| Idle shows between sentences / glow flashes | Old frontend build; hard-refresh the tablet page |
| Sim stutters when MAVIS talks | MuseTalk shares the GPU; try `live: false` to confirm |
