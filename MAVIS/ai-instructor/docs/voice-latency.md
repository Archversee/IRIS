# Voice latency: from push-to-talk to MAVIS's answer

## The path of one question

```
hold PTT, speak -> WAV -> /voice/ptt -> audio check -> speaker check -> Whisper (text)
  -> command? act on the sim  |  question? LLM answers
  -> split into sentences -> Kokoro (voice) -> MuseTalk (silent mouth video) -> tablet plays both
```

| # | Step | Software | Code |
|---|---|---|---|
| 1 | Record while PTT is held (mic button or joystick), 16 kHz mono | Browser | `frontend/src/live/voice/recordWav.js` |
| 2 | Reject quiet or short clips, check the speaker if a name is enrolled | SpeechBrain ECAPA | `voice/audio_util.py`, `voice/speaker.py` |
| 3 | Speech to text | faster-whisper | `voice/stt.py` |
| 4 | Commands first (time, weather, retry, controls guide); otherwise a question | Rules, LLM for unclear requests | `runtime/chat_router.py` |
| 5 | Short answer from flight data, lesson step and aircraft facts | Ollama | `coach/llm_coach.py` |
| 6 | Voice, one sentence at a time | Kokoro | `voice/tts.py`, `runtime/speech.py` |
| 7 | Lip-sync each sentence (if `avatar_lipsync.live`); sent without video after `live_max_wait_s` | MuseTalk server, port 8790 | `voice/lipsync_live.py`, `tools/musetalk_live.py` |

## Models in use

| Model | Job | When |
|---|---|---|
| Silero VAD (in faster-whisper) | Skips silence | Every question |
| ECAPA-TDNN | Who is speaking | Every question, if enrolled |
| Whisper `large-v3-turbo` | Speech to text | Every question |
| `qwen2.5:7b-instruct` (`coach.model`) | Answers and coaching | Every question |
| Kokoro 82M, voice `af_heart` | MAVIS's voice | Every new sentence |
| Whisper tiny, MuseTalk v1.5 UNet, TAESD | Sound features, mouth, picture | Every lip-synced sentence |
| Face detector, DWPose, BiSeNet face parsing, SD VAE | Prepare the avatar | Once per avatar video |
| `qwen3.6:27b` (`sop.model`, `debrief.model`) | SOP rules, debriefs, incident explanations | Outside the live conversation |

The two Whispers are different: the large one writes down what the trainee said; the tiny one
only describes MAVIS's speech so MuseTalk can shape the mouth.

## Measured (21 Dec 2026, RTX 4080, Ollama on another PC, Kokoro on the CPU)

| Stage | Time |
|---|---|
| LLM answer | 0.4-1.0 s; 3.9 s once, of which 3.3 s was loading the model |
| Voice + lip-sync ready | 0.9 s for 2 s of speech, 2.1 s for 4.4 s, 3.1 s for 6.2 s; 0.00 s if already made |
| Speech to text | Not measured (no push-to-talk in that log) |

Voice and lip-sync are logged together. MuseTalk alone takes roughly 0.35 s per second of
speech plus 0.3 s, so it is probably the larger share. A shorter first sentence starts sooner.

## Where each one runs

The simulator already uses much of the GPU, so the models are split by what each needs:

| Model | Default | Why |
|---|---|---|
| LLM (Ollama, `coach:`) | GPU | On the CPU a 7B model takes seconds just to read the prompt. |
| Whisper (`voice.stt_*`) | GPU if there is one, else CPU | `small.en` takes ~0.2 s on the GPU and ~1-2 s on the CPU. `medium` takes ~10 s on the CPU. If the GPU fails, Whisper falls back to the CPU. |
| Kokoro (`voice.tts_device`) | `auto` (ran on the CPU on 21 Dec) | It's small (82M) and still several times faster than real time on the CPU. |
| MuseTalk | GPU if PyTorch sees one | Far too slow on the CPU. There is no setting for it. |

To move one: `voice.tts_device: cuda|cpu`, `voice.stt_device: cuda|cpu`, and for Ollama
`coach.num_gpu` (layers on the GPU: -1 = all, 0 = CPU only) and `coach.num_thread`.

## What makes it feel faster

- **Sentence by sentence.** A line of several sentences is made and played one sentence at a
  time: the tablet starts on the first while the next one is being made.
- **Said before = no synthesis.** Lines already spoken (the scripted callouts repeat every
  circuit) are played from a cache of the last 300.
- **Warm-up.** Kokoro speaks one line at start-up, so the first real line doesn't pay for loading.
  Ollama loads the coach model at start-up and keeps it loaded (`keep_alive: -1`), with the same
  options it uses later (another `num_gpu` / `num_ctx` would make it reload).
- **Fewer tokens.** The telemetry the LLM gets is rounded and named with its units.

## Finding the slow part (MAVIS log)

```
whisper: 2.9s audio -> 0.31s compute (cuda/float16)
LLM qwen2.5:7b-instruct: total 1.2s (load 0.0s, prompt 412 tok 0.2s, generate 38 tok 0.9s = 42 tok/s ...)
TTS -> tablet say_12.wav (3.4s audio, ready after 1.80s, 2 parts, lip-synced)
Kokoro on cpu, warm-up 1.10s
```

- `load` above 0 on every answer: the model is being reloaded. Check nothing else (the SOP
  parser, IRIS's debrief) uses a different model or `num_ctx` on the same Ollama during a flight.
  `curl http://<ollama-pc>:11434/api/ps` shows what is loaded now. If both models fit in that
  PC's graphics memory, set `OLLAMA_MAX_LOADED_MODELS=2` there and restart Ollama.
- Slow `prompt` / `generate`: run `ollama ps`. Anything other than `100% GPU` means MSFS left
  too little VRAM. Use a smaller model (`qwen2.5:3b-instruct`), or point `coach.ollama_url`
  at the laptop.
- `ready after` high: it covers Kokoro **and** MuseTalk. To see MuseTalk's share, set
  `avatar_lipsync.live: false`, restart MAVIS and compare. For Kokoro, try
  `voice.tts_device: cuda` (it then shares the graphics card) or more `tts_cpu_threads`.
- `live lip-sync too slow`: the graphics card is busy. Close other programs that use it.

## Units

All instructor lines go through `voice/units.py`: "knots" (not kt), "degrees" (not deg or °),
"feet", "feet per minute", "nautical miles", "seconds", "minutes". The spoken version also says
"R P M", "percent", "above ground level" and reads "70-80" as "70 to 80". The personas tell the
LLM to write units in full, and whatever it writes is normalised anyway. Test it with
`python -m voice.units`.
