# MuseTalk lip-sync kit

Makes a talking-avatar video from speech, **on your own PC** (nothing is sent to the internet
after the one-time download). You give it a recording of someone speaking (a `.wav` file) and
it gives back a **silent video** of your avatar saying it, with the lips matched to the words.
Your program plays that video next to the sound.

This folder installs everything for you. You do not need to know Python.

## How it works

MuseTalk keeps your video and **redraws only the mouth area** to match the sound. It **hears
audio but makes none**: the output is a silent video, and your program plays the sound.

**Once per avatar** (done by the installer):

| Step | What happens | Uses |
|---|---|---|
| 1. Split the video | Cuts the first 8 s into frames, looped forward then backward | FFmpeg |
| 2. Find the face | Locates the face in every frame | Face detector + DWPose |
| 3. Mask the mouth area | Marks which pixels may be replaced | Face-parsing model |
| 4. Compress the faces | Encodes each face, with and without its lower half | VAE encoder |
| 5. Save | Stores it all so it is not repeated | Disk |

**For every sentence** (done by the server):

| Step | What happens | Uses |
|---|---|---|
| 6. Take the audio | Your WAV file of the sentence | Your text-to-speech or a recording |
| 7. Analyse the sound | Sound features for each video frame (25 per second) | Whisper (tiny) |
| 8. Draw the mouth | Fills in the hidden lower face to match the sound, 16 frames at a time | MuseTalk's UNet |
| 9. Turn into pictures | Converts the result back into face images | TAESD decoder |
| 10. Paste back | Colour-matches and blends each face into the full frame | OpenCV (CPU) |
| 11. Make the video | Encodes a silent MP4 | FFmpeg (CPU) |

**The UNet** (step 8) is the part that draws the mouth: MuseTalk's own model, `unet.pth`. It
takes the face with its lower half hidden (the head pose), a complete copy of the face (what
this person's mouth looks like) and the sound features (what shape to make). Its U shape
shrinks the picture to understand the face, then rebuilds it, passing fine detail across. Image
generators run a UNet many times per picture; MuseTalk runs it **once per frame**, which is why
it can keep up with live speech.

**Text-to-speech is not part of the kit.** A text-to-speech model (such as Kokoro) turns text
into audio. Whisper normally does the reverse (audio into text); here only its "listening"
half is used, to describe the sounds to MuseTalk. Any WAV works, including your own voice.

## What you need

| | |
|---|---|
| A PC with an **NVIDIA graphics card** | Driver version **570 or newer** (get it at nvidia.com/drivers) |
| **Python 3.12** | python.org/downloads. During install, tick **"py launcher"**. Other versions do not work |
| **Git** | git-scm.com |
| **About 12 GB** of free disk space | MuseTalk and its AI models |
| An internet connection **for the install only** | About 7 GB downloads, 15-40 minutes |
| An **avatar video** | See "Choosing the avatar video" below |

## Install (once)

1. Keep **all the files in this folder together**.
2. **Drag your avatar video onto `INSTALL.bat`**. (Or double-click `INSTALL.bat` and paste the
   video's path when asked. Press Enter to skip the avatar and add it later.)
3. Wait. It prints `[1/8]` to `[8/8]` and ends with **Done.** The first time takes a while
   (PyTorch and the AI models are large downloads). Nothing is wrong if a step looks quiet.
4. It makes a short test video, `test_result.mp4`, in this folder. **Open it and check the
   lips move.** It also says how fast your PC renders; **0.3 or lower** is good (3 seconds of
   speech takes about 1 second to render).

If a step fails it says what to fix. Fix that and **run `INSTALL.bat` again**: finished steps are
skipped. If you are stuck, send the file `install.log` (in this folder) to whoever is helping you.

## Use it

1. Double-click **`start_server.bat`** (made by the install). A window opens. Wait about a
   minute for the line **`serving on http://127.0.0.1:8790`**. Keep the window open while you use it.
2. Your program sends two kinds of request to it. Easiest way to try it:

   ```
   python lipsync_client.py speech.wav result.mp4
   ```

   `result.mp4` is the silent video. Play it muted, together with `speech.wav`, starting both at
   the same moment.

### For a developer: the two requests

```
GET  http://127.0.0.1:8790/health   ->  {"ok": true, ...}          (true once the models are loaded)
POST http://127.0.0.1:8790/render   {"wav": "C:/full/path/in.wav", "out": "C:/full/path/out.mp4", "start": 0}
                                    ->  {"ok": true, "secs": 1.2, "frames": 100, "start": 0, "end": 100}   (waits until done)
```

`start` (optional, 0-399) is the frame of the avatar's loop the clip begins on. Pass the previous
sentence's `end` as the next `start` and the head does not jump between sentences.

- Use **full paths**. The server does **one render at a time**. It only listens on this PC (127.0.0.1).
- `lipsync_client.py` has a ready-made `render()` function to copy into your program.
- Keep the video locked to the audio's clock when you play it, and show a plain still or looping
  video for any sentence whose render is not ready yet.

## Is it using the graphics card?

MuseTalk has no CPU/GPU setting: it uses the graphics card if PyTorch can see one, and the CPU
(far too slow for live talking) if not. To check:

- **The server window** says `MuseTalk live: NVIDIA ...` (graphics card) or
  `MuseTalk live: CPU (slow)`.
- **Without starting it** (PowerShell; change the path if MuseTalk is installed elsewhere):

  ```
  & "$env:USERPROFILE\lipsync\MuseTalk\.venv\Scripts\python.exe" -c "import torch; print(torch.cuda.is_available())"
  ```

  `True` means the graphics card will be used.
- **While it renders**, run `nvidia-smi -l 1`: `GPU-Util` jumps. An idle server shows 0% but
  still holds graphics memory.

## Choosing the avatar video

- One person, **facing the camera**, head fairly steady, **mouth mostly closed**.
- Even lighting that does not change, plain background.
- At least **8 seconds** long, and not tiny (about 512 pixels or more on the short side).
- Only the **first 8 seconds** are used. They are played forward and then backward as a loop,
  so those 8 seconds should look natural in both directions.

To use a different avatar later, run it again with a new name (PowerShell, in this folder):

```
powershell -ExecutionPolicy Bypass -File install.ps1 -Avatar "C:\path\new_avatar.mp4" -AvatarId newname
```

(`start_server.bat` then uses `newname`.) After changing the video of an avatar you already
prepared, add `-RedoAvatar` to the same command (keeping its name).

## Limits (what to expect)

- **Speed:** about 0.2-0.3 seconds to render each second of speech. Anything over about 12
  seconds of speech (30-35 words) in a single piece takes longer than 4 seconds to render, so
  split speech into sentences and let your program cope when a render is slow.
- **One render at a time.** If a game or other heavy program is using the graphics card, renders
  can be several times slower.
- **Start-up takes about a minute** every time you start the server.
- **Only the lower face moves.** Eyes, hair and head movement come from your avatar video; there
  are no blinks or nods in time with speech.
- **Each clip starts at the avatar's first frame unless you pass `start`**, so the pose jumps at
  the start of every sentence. Pass the previous clip's `end` as the next `start` (see above) and
  fade each clip in (see "Making it smooth" below).
- Video is half-size (smaller than your original) and a little soft around the mouth. That is the
  price of speed. (`musetalk_server.py --decoder sd --scale 1` is sharper and several times slower.)
- Tested with **English speech** only.
- If you change any setting or file, **close the server window and start it again**; a server that
  is still running keeps using the old settings.

## What is in this folder

| File | What it is |
|---|---|
| `INSTALL.bat` | Double-click (or drag your avatar onto it) to install |
| `install.ps1` | The installer itself (`INSTALL.bat` runs it) |
| `musetalk_setup.py`, `musetalk_prepare.py`, `musetalk_server.py` | Helper programs the installer uses |
| `lipsync_client.py` | Example of calling the server from your own program |
| `start_server.bat` | **Made by the install**: starts the server |
| `test_result.mp4`, `test_speech.wav`, `install.log` | **Made by the install**: the test video, its speech, and a log |

## Making it smooth (less choppy)

We built this into a talking tutor and fixed several kinds of choppiness. Some fixes are
already in this kit's server; the rest belong in **your program's video player**.

### Already done by the server (nothing to do)

| Problem | Fix |
|---|---|
| Rendering too slow to keep up | A small fast decoder (TAESD), face data prepared once, models kept loaded |
| First sentence, or a short last group of frames, renders slowly | A warm-up render at start-up; every group padded to the same size |
| Mouth area darker than the skin around it (flashes when speaking) | Colour-matched to the real skin, smoothed from frame to frame |
| Clip looks paler than the avatar video | Colour type (BT.709) written into the clip |
| Head jumps between sentences | `start` / `end` frame numbers (your program passes them on) |

### To do in your program

| Problem | Fix |
|---|---|
| Picture freezes on the last frame between sentences | When a clip ends, switch to the idle loop (below) on the frame in `end`. We wait only 0.05 s for a next clip first |
| Freeze while the next clip downloads | Fetch it while the current one plays, and play it from memory |
| Freeze while the next sentence is being made | Make the next sentence's audio **and** video before the current one finishes |
| Head jumps at the start of a sentence | Pass the frame the picture will be on as `start` |
| Visible pop between two clips | Use two video layers. Show the new one only once it is playing, and fade it in over 0.4 s. If it starts within 6 frames of the picture, a plain cut is better |
| Lips drift from the sound | Keep the video locked to the audio's clock |

In our browser test, these cut the gaps between sentences from **0.17-0.6 s** (some held for
over 1 s) to **0.07 s or less**. Your result depends on your player and graphics card.

### The idle loop

This is what plays when nobody is speaking. It must be made from the **same 8 seconds** as the
avatar, so that frame 120 of the loop is the same pose as frame 120 of a clip. In PowerShell,
with FFmpeg installed:

```
ffmpeg -t 8 -i avatar.mp4 -an -filter_complex "[0:v]fps=25,trim=end_frame=200,setpts=PTS-STARTPTS,split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]" -map "[v]" -c:v libx264 -crf 20 -g 12 -pix_fmt yuv420p -bsf:v "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0" -movflags +faststart idle_loop.mp4
```

It gives 400 frames. Play it on repeat. The frame it is on is
`round(currentTime * 25) % 400`; when choosing `start`, add the frames that will pass while
the clip renders.

### Keeping it fast

- **Render one sentence at a time.** Long pieces of speech take longer to start.
- **Keep other heavy programs off the graphics card.** A game can make renders several times
  slower.
- **Restart the server after any update.** A server that was already running keeps the old
  code. A render reply containing `"start"` and `"end"` is the current version.

## Troubleshooting

| What you see | What to do |
|---|---|
| "No NVIDIA driver found" | You need an NVIDIA graphics card; install the driver from nvidia.com/drivers |
| "NVIDIA driver ... too old" | Update the driver to 570 or newer, restart, run `INSTALL.bat` again |
| "Python 3.12 not found" | Install Python **3.12** (not 3.13 or 3.11), tick "py launcher", run again |
| "Only ... GB free" | Free space, or run `install.ps1 -MuseTalkDir D:\lipsync\MuseTalk` to use another drive |
| A download step stops or says the network failed | Check your internet and run `INSTALL.bat` again; it carries on |
| "PyTorch can't use the graphics card" | Update the NVIDIA driver, restart the PC, run again |
| The server window says it can't find an avatar | Run the install again with your avatar video (it prepares the avatar) |
| Lips look dark/off, or old behaviour after a change | Close the server window and start `start_server.bat` again |
