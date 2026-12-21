"""Makes frontend/public/media/avatar/idle_cycle.mp4, the avatar's idle loop.

It is the first 8 s of idle.mp4 at 25 fps, played forward and then backward: 400 frames,
the same loop MuseTalk's avatar (and so every lip-sync clip) is drawn on, so a frame number
means the same pose in the idle loop and in a clip (see docs/MUSETALK_GUIDE.md, 4.6).
The tablet falls back to idle.mp4 if this file is missing, but then clips can't start
on the frame the picture is on.

  python tools/make_idle_cycle.py            (any Python 3; uses ffmpeg from PATH, else imageio-ffmpeg)
  python tools/make_idle_cycle.py --source other.mp4 --seconds 8

Run it again after changing idle.mp4 (and prepare the MuseTalk avatar again with --redo-avatar).
"""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
AVATAR = REPO / "frontend" / "public" / "media" / "avatar"
ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
ap.add_argument("--source", default=str(AVATAR / "idle.mp4"))
ap.add_argument("--out", default=str(AVATAR / "idle_cycle.mp4"))
ap.add_argument("--seconds", type=float, default=8.0, help="must match musetalk_batch.py --source-seconds")
ap.add_argument("--fps", type=int, default=25)
cli = ap.parse_args()

ffmpeg = shutil.which("ffmpeg")
if not ffmpeg:
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("No ffmpeg found: install ffmpeg, or `pip install imageio-ffmpeg`.")
n = round(cli.seconds * cli.fps)
flt = (f"[0:v]fps={cli.fps},trim=end_frame={n},setpts=PTS-STARTPTS,split[a][b];"
       f"[b]reverse[r];[a][r]concat=n=2:v=1[v]")
subprocess.run([ffmpeg, "-y", "-v", "error", "-t", str(cli.seconds), "-i", cli.source, "-an",
                "-filter_complex", flt, "-map", "[v]", "-c:v", "libx264", "-preset", "slow", "-crf", "20",
                "-g", "12", "-keyint_min", "12", "-pix_fmt", "yuv420p",
                # label it BT.709 like the clips (pixels untouched), so every browser decodes both alike
                "-bsf:v", "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0",
                "-movflags", "+faststart", cli.out],
               check=True)
print(f"{cli.out}: {2 * n} frames ({2 * cli.seconds:g} s). Add it to git with `git add -f` (*.mp4 is ignored).")
