# MuseTalk lip-sync kit

Makes a talking-avatar video from speech, **on your own PC** (nothing is sent to the internet
after the one-time download). You give it a recording of someone speaking (a `.wav` file) and
it gives back a **silent video** of your avatar saying it, with the lips matched to the words.
Your program plays that video next to the sound.

This folder installs everything for you. You do not need to know Python.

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
  fade each clip in over about 0.2 seconds.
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

## Playing the clips smoothly (for a developer)

- **Update = restart the server.** A server started before you changed `musetalk_server.py` keeps running the old code. Stop whatever listens on its port, then start it again (`start_server.bat`). A render reply that has `"start"` and `"end"` is the new version.
- **Never leave the last frame on screen.** When a clip ends, play the idle loop made from the same frames, beginning on the frame the clip ended on (the server returns it as `end`).
- **Fetch the next clip while the current one plays**, and play it from memory. Fetching only when the previous one ends freezes the picture for the length of the download.
- **Start each clip on the frame where the picture is** (`start`), so the head doesn't jump.
- The GPU is the limit: about 0.3 s of rendering per second of speech on a free card, far slower if a game is using it. Render one clip at a time.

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
