# IRIS + MAVIS

**IRIS** (*Integrated Review and Insight System for Eye Tracking Data within
Flight Simulators*) records, reviews and analyses simulator flights alongside
eye-tracking data. **MAVIS** (`MAVIS/ai-instructor/`) is the live AI flight
instructor that coaches the trainee in MSFS. Both are served together as one
website that you open on the sim PC and on any number of tablets.

This README is a first-time setup guide. Follow sections 1–9 in order on a
fresh machine. Section 10 covers day-to-day running, and everything from
section 11 on is reference.

| Part | What it is | Port |
|---|---|---|
| Proxy (`proxy/`) | The website: serves the React app and forwards `/api` and `/mavis` | **3000** http, **3443** https (the only ports tablets use) |
| IRIS backend (`backend/`) | FastAPI + asyncpg: sessions, review, analytics, accounts | 8000 (this PC only) |
| MAVIS (`MAVIS/ai-instructor/`) | Live instructor: SimConnect, lesson engine, coaching, voice | 6945 (reached through the proxy) |
| Frontend (`frontend/`) | React (Vite), built into `frontend/dist` and served by the proxy | none (built files) |
| PostgreSQL 17 | The database both backends use | 5432 (this PC only) |
| OBS/Smart Eye adapter (`Sim_Data_Adapter/`) | Optional: starts/stops OBS recording, receives Smart Eye's live gaze | UDP 5001 in |
| Ollama | Local LLM for coaching phrasing, SOP parsing and debriefs (usually on a separate GPU PC) | 11434 on that PC |

---

## 1. How the machines fit together

```
                         ┌──────────────── SIM PC (e.g. 192.168.0.103) ─────────────────┐
  TABLETS (browser) ───▶ │ :3000 proxy ─┬─▶ /       frontend/dist                         │
  http://<sim-pc>:3000   │              ├─▶ /api    IRIS backend :8000 ─▶ Postgres :5432  │
                         │              └─▶ /mavis  MAVIS :6945 ─▶ MSFS (SimConnect :500) │
                         │  OBS ×2 (:4455, :4456) ◀── adapter ◀── UDP :5001 ◀──┐          │
                         └─────────────────────────────────────────────────────┼──────────┘
                                │ coaching / SOP / debrief                      │
                                ▼                                               │
                   LLM PC (e.g. 192.168.0.100)                SMART EYE PC ─────┘
                   Ollama :11434                              (SEP live gaze over UDP)
```

- Everything except Ollama and Smart Eye runs on **one sim PC**. A browser on
  the sim PC at `http://localhost:3000` works exactly like a tablet.
- Tablets only need a browser on the same network. They open
  `https://<sim-pc>:3443` (the same site over https; browsers only allow the
  microphone for push-to-talk on https) and nothing else. Plain
  `http://<sim-pc>:3000` works too, except for the microphone. Each tablet
  installs the site's certificate once (§8.7).
- Several tablets (and the sim PC's own browser) can be open at once. They all
  show the same live session, and any of them can drive it.
- Give the sim PC and the LLM PC fixed addresses (a DHCP reservation in the
  router), so the URLs and `config.yaml` don't change between sessions.

Running MAVIS on a separate laptop instead of the sim PC also works; see
§12.3.

---

## 2. Install the prerequisites (sim PC)

| Software | Notes |
|---|---|
| **Git** | To clone the repo. |
| **Python 3.12** (3.12.10 is the tested version) | Install from python.org with the **`py` launcher** ticked. Each component gets its own venv. |
| **Node.js 20 LTS or newer** | Only to build the frontend. |
| **PostgreSQL 17** | See §3. |
| **Microsoft Flight Simulator** | With the C172 G1000. |
| **OBS Studio** *(optional)* | For the instrument and out-the-window video recordings (§7). |
| **Tesseract OCR** *(optional)* | Only for uploading scanned SOP PDFs. Use the UB Mannheim Windows build. |

Then clone the repo:

```powershell
git clone <repo-url> IRIS
cd IRIS
```

All commands below are run from the repo root unless they say otherwise.

**PowerShell scripts:** Windows blocks `.ps1` files by default. Allow them once
for your user:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

---

## 3. Database (PostgreSQL 17)

1. **Install.** Download the EDB installer for **version 17** from
   postgresql.org. Keep the defaults (port **5432**). When it asks for the
   `postgres` superuser password, **use `postgres`**: that matches the
   built-in default connection string, so no `.env` is needed. If you use a
   different password, see step 3.
2. **Put `psql` on PATH.** Keep "Command Line Tools" ticked. If the
   installer doesn't add `C:\Program Files\PostgreSQL\17\bin` to PATH, add
   it yourself (System Properties → Environment Variables) and open a new
   terminal. Check that it's running:
   ```powershell
   pg_isready        # .../postgres:5432 - accepting connections
   ```
3. **Apply the schema.** All of these files are idempotent, so they're safe to
   re-run. The backend also applies the accounts and later tables itself at
   startup.
   ```powershell
   $env:PGPASSWORD = "postgres"
   psql -U postgres -d postgres -f db/schema.sql
   psql -U postgres -d postgres -f db/schema_auth.sql
   psql -U postgres -d postgres -f db/schema_mavis_integration.sql
   psql -U postgres -d postgres -f db/schema_sop_rules.sql
   psql -U postgres -d postgres -f db/schema_rule_results.sql
   ```
   `db/schema_schools.sql` (schools, and which school / aircraft profile / sim
   adapter each flight came from) and `db/schema_aoi_layouts.sql` (AOI zones
   saved per simulator + aircraft) are left out on purpose: the backend
   applies them at every startup, after adding the columns they depend on.
4. **Backend settings (optional).** The backend reads `backend/.env` if it
   exists. Create it only to change a default:
   ```ini
   DATABASE_URL=postgresql://postgres:<your-password>@localhost:5432/postgres
   ADMIN_USERNAME=admin          # first admin account, created on first start
   ADMIN_PASSWORD=admin          # change it from Profile after signing in
   ```
   The other settings (video folder, Live Monitor window titles, and so on)
   are listed in `backend/app/config.py`. Keep `PUBLIC_BASE_URL` at its
   default `/api`: an absolute `http://localhost:...` URL breaks video
   playback on tablets.

---

## 4. Install the software

Each Python component has its own venv, named `.venv` inside its folder.
`scripts/launch_all.ps1` expects exactly these paths.

### 4.1 IRIS backend

```powershell
cd backend
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
cd ..
```

### 4.2 Frontend (build it)

```powershell
cd frontend
npm install
npm run build          # creates frontend/dist, which the proxy serves
cd ..
```

**Run `npm run build` again after every `git pull`.** The proxy serves the
built files, so frontend changes don't appear until you rebuild.

### 4.3 MAVIS

```powershell
cd MAVIS\ai-instructor
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pip install pysimconnect pygame kokoro soundfile sounddevice pyttsx3
cd ..\..
```

The second install line is the Windows/sim-PC-only part:

- `pysimconnect`: MSFS telemetry.
- `pygame`: local joystick/HID.
- `kokoro`, `soundfile`, `sounddevice`: the preferred voice.
- `pyttsx3`: a basic Windows voice used as a fallback.

The first start downloads the Kokoro voice, the Whisper speech-to-text model
and the speaker-ID model, so it needs internet once. The Kokoro download is
about 330 MB and has been seen to stall. Fetching it once by hand, with a
progress bar, avoids that:

```powershell
cd MAVIS\ai-instructor
.venv\Scripts\python -c "from huggingface_hub import snapshot_download; print(snapshot_download('hexgrad/Kokoro-82M'))"
cd ..\..
```

#### 4.3.1 GPU PyTorch (needed for fast speech-to-text)

`pip install -r requirements.txt` installs the **CPU-only** PyTorch build on
Windows (SpeechBrain pulls it in). Whisper then runs on the CPU without any
error. Each push-to-talk question takes 1-2 s with `small.en`, or about 10 s with
a larger model, instead of well under a second. Replace it with the CUDA build.
The RTX 5090 needs CUDA 12.8 (`cu128`) and an NVIDIA driver 570 or newer
(https://www.nvidia.com/drivers):

```powershell
cd MAVIS\ai-instructor
.venv\Scripts\pip uninstall -y torch torchaudio
.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
.venv\Scripts\python -c "import torch, ctranslate2; print('torch cuda:', torch.cuda.is_available()); print('ctranslate2 GPUs:', ctranslate2.get_cuda_device_count())"
cd ..\..
```

The last line must print `torch cuda: True` and `ctranslate2 GPUs: 1` (or
more). The second install line adds the CUDA libraries that faster-whisper
(CTranslate2) needs. Other builds are listed at
https://pytorch.org/get-started/locally/ (Windows, Pip, CUDA 12.8).

#### 4.3.2 Whisper model (speech-to-text)

MAVIS uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper). The
model is `voice.stt_model` in `config.yaml`:

| `stt_model` | Accuracy | Time per question on the GPU | GPU memory |
|---|---|---|---|
| `small.en` | Good on clear English | ~0.2-0.3 s | ~1 GB |
| `medium.en` | Better with noise and accents | ~0.4-0.8 s | ~2-2.5 GB |
| **`large-v3-turbo`** (recommended) | Close to `large-v3` | ~0.4-0.7 s | ~2 GB |
| `large-v3` | Best, but adds little for short English questions | ~1-1.5 s | ~4-5 GB |

`small.en` is measured on the RTX 5090. The other times are estimates. On the
CPU, anything larger than `small.en` takes about 10 s per question, so only use
a larger model when the GPU check in §4.3.1 passes. `large-v3-turbo` is
multilingual, but MAVIS always transcribes as English.

**Changing the model:**

1. `large-v3-turbo` needs faster-whisper **1.1 or newer**. Older versions
   don't recognise the name, and then Whisper doesn't load and voice input is
   off until MAVIS restarts. Check the installed version and upgrade it if
   needed. Editing `requirements.txt` on its own installs nothing.

   ```powershell
   cd MAVIS\ai-instructor
   .venv\Scripts\pip show faster-whisper
   .venv\Scripts\pip install -U "faster-whisper>=1.1"
   ```

2. Set `stt_model: large-v3-turbo` in `config.yaml`.
3. Download the model once (about 1.6 GB, with a progress bar), so the first
   start doesn't have to:

   ```powershell
   .venv\Scripts\python -c "from faster_whisper import WhisperModel; WhisperModel('large-v3-turbo', device='cuda', compute_type='float16'); print('loaded OK')"
   cd ..\..
   ```

   It is saved in `C:\Users\<user>\.cache\huggingface\hub\models--mobiuslabsgmbh--faster-whisper-large-v3-turbo`.
4. **Restart MAVIS**, because `config.yaml` is only read at startup. Whisper
   loads about a minute after start, once the voice has warmed up.

**No internet on the sim PC:** on another PC, download every file from
https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo (the
*Files* tab, or `git clone` with Git LFS) into a folder. Copy the folder over
and give its path as the model, for example
`stt_model: 'C:\models\faster-whisper-large-v3-turbo'`.

**Check it's on the GPU:** the MAVIS console shows

```
Whisper model large-v3-turbo on cuda (float16)
whisper: 2.9s audio -> 0.45s compute (cuda/float16)
```

after the first spoken question.

- **`cpu` instead of `cuda`:** do §4.3.1. MAVIS also falls back to the CPU
  when the GPU runs out of memory.
- **`faster-whisper unavailable: Invalid model size`:** faster-whisper is
  older than 1.1 (step 1).
- **Answers slower than before:** while flying, run `ollama ps`. The coach
  model must still show `100% GPU`. If it doesn't, MSFS, Ollama and Whisper
  together are using too much of the GPU. Go back to `small.en`.

To undo, set `stt_model: small.en` again.

How a spoken question travels through MAVIS, which models it uses and where to look when it is
slow: [`MAVIS/ai-instructor/docs/voice-latency.md`](MAVIS/ai-instructor/docs/voice-latency.md).

### 4.4 Proxy

```powershell
cd proxy
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
cd ..
```

### 4.5 OBS/Smart Eye adapter

```powershell
cd Sim_Data_Adapter
py -3.12 -m venv .venv
.venv\Scripts\pip install obsws-python websocket-client
cd ..
```

### 4.6 Avatar lip-sync (MuseTalk, optional)

MAVIS's avatar can move its lips to match what it says. MAVIS runs
[MuseTalk](https://github.com/TMElyralab/MuseTalk) beside itself and sends it each
sentence. Without it, MAVIS still works: the avatar plays a general talking loop
while it speaks.

MuseTalk is about 11 GB, lives **outside this repo** (default
`C:\Users\<user>\lipsync\MuseTalk`) and has its own Python environment. Its packages
clash with MAVIS's, so never install them into MAVIS's `.venv`.

**Needs:** an NVIDIA GPU with driver 570 or newer, Python 3.12 (§2) and about 11 GB
free on C:.

**Quick way:** double-click `MAVIS\ai-instructor\tools\setup_lipsync.bat`. It does every
step by itself and skips the ones already done, so run it again after fixing a problem.

What it does, in order (the same steps by hand, plus troubleshooting, are in
[`MAVIS/ai-instructor/docs/LIPSYNC_SETUP.md`](MAVIS/ai-instructor/docs/LIPSYNC_SETUP.md)):

1. Clones MuseTalk to `C:\Users\<user>\lipsync\MuseTalk`, at commit `2536eaf`.
2. Makes its own Python 3.12 `.venv` in that folder.
3. Installs PyTorch 2.11.0 with CUDA 12.8 (check: `torch.cuda.is_available()` prints `True`).
4. Installs MuseTalk's libraries from a hand-picked list, **not** MuseTalk's
   `requirements.txt` (it doesn't install on Python 3.12). It uses `mmcv-lite`, and
   `mmpose` / `mmdet` with `--no-deps`, so no C++ compiler is needed.
5. Adds a small `xtcocotools` stand-in that mmpose needs to load.
6. Downloads the models from Hugging Face, about 4 GB, into `MuseTalk\models`.
7. Prepares the avatar once (`tools/musetalk_batch.py --prepare-only` on
   `frontend/public/media/avatar/idle.mp4`) and makes the avatar's idle loop,
   `frontend/public/media/avatar/idle_cycle.mp4` (`tools/make_idle_cycle.py`: the first 8 s of
   `idle.mp4` forward then backward, the same 400 frames the lip-sync clips are drawn on).
   If the avatar video ever changes, run both again (`--redo-avatar` for the first).
8. Points `config.yaml` at it (§5): `avatar_lipsync.live: true`, plus `live_python`
   (MuseTalk's `.venv\Scripts\python.exe`) and `live_musetalk` (the MuseTalk folder).
9. Runs a speed test. About 0.3 s of rendering per second of speech is normal on an
   RTX 4090/5090.

**Check it works:** start MAVIS. Within about 40 s the log shows
`live lip-sync: ready after NN s`, and spoken lines log `lip-synced`. If it says
`using the MuseTalk server already on port 8790` after you updated MAVIS, an old server is
still running: quit MAVIS completely and start it again.

**How the avatar stays smooth:** each sentence's video begins on the frame of the avatar's
loop where the picture already is (the end of the sentence before, or where the idle loop has
got to), so the head doesn't jump at the start of a sentence; the picture never freezes: when a
clip stops, the idle loop (the same 400 frames) carries on from its last frame at once, and the
tablet fetches each sentence's audio and video ahead, while the one before plays. It cuts to a new clip when it begins where the picture is, else fades it in over 0.4 s. The details, the
limits (speed, how long one sentence can be, what can still step) and how to reuse MuseTalk in
another project are in
[`MAVIS/ai-instructor/docs/MUSETALK_GUIDE.md`](MAVIS/ai-instructor/docs/MUSETALK_GUIDE.md); a
ready-to-run installer for another project, with no MAVIS needed, is in [`musetalk-kit/`](musetalk-kit/README.md).
**After updating MAVIS, always stop the old MuseTalk server first** (quitting MAVIS does not stop it), start MAVIS, rebuild/refresh the tablet page (`npm run build` in `frontend/`, then Ctrl+F5), and confirm the log says `starting MuseTalk` rather than `using the MuseTalk server already on port 8790`. The checklist and tuning steps are in §7.1-7.2 of the guide. Skipping this gives freezes and pose jumps with no error.

`*.mp4` is git-ignored: `idle_cycle.mp4` has to be added with `git add -f`, like the other
avatar videos (if it is missing, the tablet falls back to `idle.mp4` and the poses can step).

> **Careful with `config.yaml`:** the two MuseTalk paths include the Windows user name,
> and `config.yaml` is tracked in git. On a PC with a different user name, set your own
> paths but don't commit them over another PC's.

MuseTalk renders on the same GPU as MSFS. If the sim stutters while MAVIS talks, try
`avatar_lipsync.live: false` to see whether lip-sync is the cause.

---

## 5. Configure MAVIS (`MAVIS/ai-instructor/config.yaml`)

| Key | Set it to |
|---|---|
| `sim.adapter` | `msfs` for the real sim (`mock` or `replay` for testing without one, see §12.2) |
| `sim.host` | `127.0.0.1` when MAVIS runs on the sim PC (the normal case) |
| `coach.ollama_url` | `http://<llm-pc-ip>:11434`, or `http://localhost:11434` if Ollama is on this PC |
| `sop.ollama_url`, `debrief.ollama_url` | Same Ollama as above |
| `coach.model`, `sop.model`, `debrief.model` | Models you have pulled in Ollama (§6.2) |
| `voice.output` | `tablet` (the voice plays in every browser on the live page) or `sim_pc` (PC speakers only) |
| `voice.stt_model` | The Whisper speech-to-text model: `large-v3-turbo` (recommended, GPU) or `small.en` (fast, or when running on the CPU). See §4.3.2 |
| `instructor.pin` | The PIN for the first instructor account seeded on first run |
| `sop.tesseract_cmd` | `C:/Program Files/Tesseract-OCR/tesseract.exe` if Tesseract isn't on PATH |
| `avatar_lipsync.live` | `true` to lip-sync the avatar with MuseTalk (§4.6), `false` for the plain talking loop |
| `avatar_lipsync.live_python`, `avatar_lipsync.live_musetalk` | This PC's MuseTalk `.venv\Scripts\python.exe` and MuseTalk folder (§4.6) |

MAVIS writes `SimConnect.cfg` itself from `sim.host` and `sim.port`, so don't
edit that file by hand.

---

## 6. MSFS and Ollama

### 6.1 Enable SimConnect over IPv4 in MSFS (sim PC)

MAVIS connects to MSFS over IPv4 on port 500. Edit `SimConnect.xml`, which
lives at:

- MSFS 2020, Steam: `%APPDATA%\Microsoft Flight Simulator\SimConnect.xml`
- MSFS 2020, Microsoft Store:
  `%LOCALAPPDATA%\Packages\Microsoft.FlightSimulator_8wekyb3d8bbwe\LocalCache\SimConnect.xml`

Create the file if it's missing. Make sure it has an IPv4 section on port 500:

```xml
<SimConnect.Comm>
  <Protocol>IPv4</Protocol>
  <Scope>local</Scope>          <!-- use global only if MAVIS runs on another PC (§12.3) -->
  <Address>127.0.0.1</Address>  <!-- 0.0.0.0 with global scope -->
  <Port>500</Port>
  <MaxClients>64</MaxClients>
</SimConnect.Comm>
```

Restart MSFS after editing the file. With `local` scope, no firewall rule is
needed.

### 6.2 Ollama (LLM PC, or the sim PC)

1. Install Ollama, then pull the models named in `config.yaml`:
   ```powershell
   ollama pull qwen2.5:7b-instruct      # coach (fast, short replies)
   ollama pull qwen3.6:27b              # SOP parsing + debriefs (or a smaller model; update config.yaml)
   ```
2. **If Ollama is on a different PC from MAVIS**, make it listen on the
   network. By default it only answers `localhost`. On the LLM PC:
   ```powershell
   [Environment]::SetEnvironmentVariable("OLLAMA_HOST", "0.0.0.0", "User")
   ```
   Then quit Ollama from the system tray and start it again, and add the
   firewall rule in §8.3.
3. From the sim PC, check that it answers:
   ```powershell
   curl.exe http://<llm-pc-ip>:11434/api/tags
   ```

If Ollama can't be reached, MAVIS still coaches using its built-in template
lines. Typed Q&A, SOP upload and debriefs need the LLM.

---

## 7. OBS and Smart Eye (optional)

### 7.1 OBS: two instances

1. Run two OBS Studio instances, one for the **instrument** view and one for
   the **out-the-window** view. Start the second one with
   `obs64.exe --multi` to skip the "already running" warning.
2. For the **instrument** instance, set the Base (Canvas) and Output (Scaled)
   resolution to exactly **1920×1080**, matching Smart Eye's calibrated
   screen. Gaze coordinates are in that screen's pixels, so any mismatch
   misaligns every gaze-to-instrument mapping.
3. In each instance, go to **Tools → WebSocket Server Settings**:
   - Enable the server.
   - Instrument instance: port **4456**. Out-the-window instance: port **4455**.
   - Leave authentication **unticked**. The adapter connects without a
     password.
4. Point both recording paths at `data/videos/Instruments` and
   `data/videos/OTW` (or wherever `video_dir` in `backend/app/config.py`
   points). Recordings saved anywhere else still work: IRIS links or copies
   them into that folder.
5. Record to **.mp4** (or turn on **Settings → Advanced → Automatically remux
   to mp4**): browsers can't play .mkv. When a flight ends, its recordings are
   added to that session's Review by themselves, in sync with the flight.
6. If your hosts or ports differ, edit `OBS_INSTANCES` in
   `Sim_Data_Adapter/LiveAdapter.py`.

OBS listens on the sim PC only, so no firewall rule is needed.

### 7.2 Smart Eye Pro (on the Smart Eye PC)

1. In SEP's Communication Settings, set the UDP destination to
   `<sim-pc-ip>`, port **5001** (`UDP_LISTEN_PORT` in `LiveAdapter.py`). The
   network output must include the fields listed in `FIELD_SELECTION` in
   that file.
2. Turn on automatic time sync on **both** PCs (Settings → Time & Language →
   Date & time → *Set time automatically*). SEP stamps each sample with real
   UTC time.
3. On the sim PC, allow UDP 5001 in (§8.2).

The live feed is a best-effort preview. Smart Eye's own file export, imported
from **Upload**, is still the full-resolution record.

---

## 8. Network and firewall

Do this once on each PC. All commands go in an **administrator** PowerShell.

### 8.1 Set the network to Private

Windows applies "Public" network rules on networks it doesn't trust, and the
rules below are for the **Private** profile only.

```powershell
Get-NetConnectionProfile                                    # note the InterfaceAlias and NetworkCategory
Set-NetConnectionProfile -InterfaceAlias "Wi-Fi" -NetworkCategory Private   # use your alias
```

Do this on the sim PC, the LLM PC and the Smart Eye PC. Use a normal network,
not **guest Wi-Fi**: guest networks often isolate devices from each other, so
the tablet can't reach the sim PC even with every rule in place. A quick
test: if `ping <sim-pc-ip>` from another PC fails, the network itself is
blocking traffic.

### 8.2 Sim PC rules

```powershell
# Tablets -> the website (3000 http, 3443 https). Always needed.
New-NetFirewallRule -DisplayName "MAVIS-IRIS 3000" -Direction Inbound -Protocol TCP -LocalPort 3000 -Action Allow -Profile Private
New-NetFirewallRule -DisplayName "MAVIS-IRIS 3443" -Direction Inbound -Protocol TCP -LocalPort 3443 -Action Allow -Profile Private

# Smart Eye PC -> live gaze. Only if SEP runs on another PC.
New-NetFirewallRule -DisplayName "MAVIS-IRIS Smart Eye 5001" -Direction Inbound -Protocol UDP -LocalPort 5001 -Action Allow -Profile Private
```

These two are only for the split setup (§12.3):

```powershell
# MAVIS on another PC -> MSFS SimConnect
New-NetFirewallRule -DisplayName "MSFS SimConnect 500" -Direction Inbound -Protocol TCP -LocalPort 500 -Action Allow -Profile Private
```

The HID forwarder rule (UDP 6947) goes on the PC running MAVIS, not the sim PC:

```powershell
# hid_forwarder.py on the sim PC -> MAVIS
New-NetFirewallRule -DisplayName "MAVIS HID forwarder 6947" -Direction Inbound -Protocol UDP -LocalPort 6947 -Action Allow -Profile Private
```

### 8.3 LLM PC rule (only if Ollama is on its own PC)

```powershell
New-NetFirewallRule -DisplayName "Ollama 11434" -Direction Inbound -Protocol TCP -LocalPort 11434 -Action Allow -Profile Private
```

### 8.4 Ports that need no rule

| Port | Why |
|---|---|
| 5432 Postgres, 8000 IRIS backend | Used only on the sim PC. |
| 4455/4456 OBS | Used only on the sim PC. |
| 6945 MAVIS | Tablets reach it through the proxy at `/mavis`. MAVIS itself listens on all interfaces, so Windows may ask about it on first start: choose **Allow** on Private networks (§8.5). That only exposes MAVIS's old standalone page. |

### 8.5 The "Allow access?" pop-up trap

The first time a Python service listens on the network, Windows asks whether
to allow it. Tick **Private networks** and choose **Allow**. Clicking **Cancel** quietly creates an inbound **Block** rule for
`python.exe`, and a block rule overrides every allow rule above. If the
tablet can't connect although the rules exist, look for one:

```powershell
Get-NetFirewallApplicationFilter | Where-Object Program -like "*python*" |
  Get-NetFirewallRule | Where-Object { $_.Direction -eq "Inbound" -and $_.Action -eq "Block" } |
  Select-Object DisplayName, Profile, Enabled
```

Remove any you find, by piping the same command into
`Remove-NetFirewallRule`, or delete them in *Windows Defender Firewall with
Advanced Security → Inbound Rules*.

### 8.6 Check it from another PC

```powershell
Test-NetConnection <sim-pc-ip> -Port 3000      # TcpTestSucceeded : True
Test-NetConnection <llm-pc-ip> -Port 11434     # if Ollama is separate
```

Or open `http://<sim-pc-ip>:3000/health` in the tablet's browser. It reports
whether both backends are up. UDP 5001 can't be tested this way; watch for
gaze in Live Monitor instead.

### 8.7 Tablets: install the certificate (once per tablet)

Push-to-talk needs the microphone, and browsers only allow it on https (or on
`localhost`, which is why it already works in the sim PC's own browser). The
launcher serves the site over https on port 3443 with a certificate signed by
a small certificate authority (CA) of the sim PC's own
(`proxy/make_cert.py`, files in `proxy/certs/`, not in git). Trust that CA
once on each tablet and https works without warnings, including after the
PC's address changes.

iPad / iPhone:

1. Start the site (§9). In **Safari** open `http://<sim-pc-ip>:3000/iris-ca.crt`
   and choose **Allow** to download the profile.
2. **Settings → General → VPN & Device Management** (on older iOS: **Profile
   Downloaded** at the top of Settings) → *IRIS local CA* → **Install**.
3. **Settings → General → About → Certificate Trust Settings** → turn on
   **IRIS local CA**. iOS does not use the certificate until this is on.
4. Open `https://<sim-pc-ip>:3443/live`. The first time you hold the mic
   button, allow the microphone.

Windows tablet (Surface, Edge or Chrome):

1. In Edge open `http://<sim-pc-ip>:3000/iris-ca.crt` and keep the download.
2. In an **admin PowerShell** on the tablet:
   `Import-Certificate -FilePath "$env:USERPROFILE\Downloads\iris-ca.crt" -CertStoreLocation Cert:\LocalMachine\Root`
   (or double-click the file → **Install Certificate** → *Local Machine* →
   *Place all certificates in the following store* → **Trusted Root
   Certification Authorities**).
3. Close every Edge window and open `https://<sim-pc-ip>:3443/live`. The
   first time you hold the mic button, allow the microphone.

Android: download the same file, then **Settings → Security → Encryption &
credentials → Install a certificate → CA certificate**.

If `proxy/certs/` is deleted, a new CA is made and every tablet has to
install it again. Without the certificate, Safari shows "This connection is
not private"; don't tap through it, as the live page's connection to the
sim may still fail.

### 8.8 Talking to MAVIS hands-free ("Hey Mavis")

There are three ways to ask MAVIS by voice: hold the mic button in the
instructor chat, hold the joystick's push-to-talk button, or go hands-free.
For hands-free, tap the **ear button** beside the mic once. It turns green and
the device remembers the choice. Then, while flying:

- *"Hey Mavis, what's my target speed on final?"* goes straight to MAVIS, or
- *"Hey Mavis."* on its own. Wait for the rising chime (the ear turns orange),
  then ask within 8 seconds. A falling chime means it stopped waiting.

Anything not starting with "Hey Mavis" (ATC, reading a checklist aloud) is
ignored. MAVIS stops listening while she is talking, so she doesn't hear
herself. Put the mic close to you, ideally a headset, so the sim's engine
noise isn't heard as speech. If two devices have hands-free on, a question
is still only sent once. In `config.yaml`, `voice.wake_word` changes the
name and `voice.wake_followup_seconds` changes the waiting time.

---

## 9. First start

```powershell
./scripts/launch_all.ps1
```

The launcher starts, in order: Postgres (if it's a stopped Windows service),
an advisory MSFS check, MAVIS, the IRIS backend, the OBS/Smart Eye adapter,
and the proxy. Each step is health-checked, but a failure doesn't stop the
script; the website shows banners for whatever is down. A watchdog restarts
MAVIS, the backend or the proxy if one exits. The proxy runs twice: http on
3000 and https on 3443 (§8.7). Logs go to `logs/launcher/`,
and **Ctrl+C** stops everything it started.

When it's done, it prints:

```
 Dashboard:  http://localhost:3000
 Tablets:    https://192.168.0.103:3443/live   (certificate, once per tablet: http://192.168.0.103:3000/iris-ca.crt)
```
