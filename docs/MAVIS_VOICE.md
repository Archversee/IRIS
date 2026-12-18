# MAVIS's voice in Review

The OBS recordings are video only, and MAVIS's voice may play on the tablet, where the sim PC can't record it. So MAVIS keeps what it actually said, and IRIS stores it with the flight and plays it back in Review, in step with the video.

## What's kept

For every sentence MAVIS says (`state["voice_log"]`, MAVIS `runtime/speech.py`):

| Field | Meaning |
|---|---|
| `text`, audio | The sentence, and the WAV the tablet played (TTS, or a pre-made lip-sync clip) |
| `line_t` | The transcript line it belongs to (= `coaching_events.ts`) |
| `start_t` | When MAVIS had it due to start |
| `heard` | When each listening page started playing it: `{"pc-3f2a": t, "tablet-91c0": t}`. Each page reports itself (`POST /voice/heard`, `useInstructorVoice.js`); the time is MAVIS's own clock when the report arrives, so a device with its clock off doesn't matter. The tablet is typically about a second behind the PC |
| `status` | `said`, `cut` (a more urgent line cut it off part way), `not_said` (cut off before it started: the rest of a line, or a sentence still queued) |
| `cut_t`, `cut_by` | When it was cut off, and by what: the urgent line's code (`BANK_STEEP`, `SOP_RULE`, ...), `moved_on` (the lesson moved to the next leg) or `stopped` (restart, quit) |

With `voice.output: sim_pc` (MAVIS plays it on the PC itself) the log keeps the text and timing but no audio, and those lines are never cut off.

## In IRIS

- **`voice_clips`** (`backend/app/voice.py`), one row per sentence. The bridge (`mavis_bridge.py`) writes the log as it changes (devices report and cut-offs come in for a few seconds after a sentence starts), and copies each clip's audio straight away, because MAVIS deletes its own copies when it closes. A sentence said again reuses the same file. Deleting the session deletes its folder.
- **Where the audio goes:** one folder per flight under `<video_dir>/voice/`, named by when the flight started (this PC's time), its name and the start of its id; each file by when it was first said and its first words:

  ```
  data/videos/voice/2026-12-17_1623_Steep-Turns-Alex-Tan_a0b1c2d3/16-24-05_turn-base-now.wav
  ```

  The folder name is fixed when the flight's first clip arrives, so renaming the flight later on Save doesn't rename it. Flights saved before this keep their old `voice/<session id>/say_N.wav` files; they play and delete the same way.
- **Not in Git:** `.gitignore` leaves out `**/videos/voice/`, as it does the video recordings (`*.mp4` and so on).
- **`GET /sessions/{id}/voice`**: the clips for Review, with when each was heard (the earliest device) and how much was heard before a cut-off. A flight recorded before this existed returns MAVIS's lines as text only (from `coaching_events`), for captions.
- **Review** (`useMavisVoice.js`): plays each sentence from when it was heard and stops it where it was cut off. At 2× it still plays (faster); above 2× only the captions show. Captions over the outside view show what MAVIS is saying, with "✂ cut off by …" after a cut. A **🔊 Voice** chip in the title bar mutes it (remembered per browser).
- **Sign-off checklist** (`app/signoff.py`): a callout's time is when the trainee heard it, not when MAVIS decided to say it (which is also what reaction time and "late" are measured from). A callout that was cut off, or never said, is asked about (reason *cut*). The item shows when it was heard, how much later the other devices played it, and how much was heard before the cut.

## Storage

TTS audio is roughly 50 KB per second of speech, so 2–4 minutes of speech in a lesson is about 6–12 MB, less when lines repeat.
