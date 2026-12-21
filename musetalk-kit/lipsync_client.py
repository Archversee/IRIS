"""Tiny example client for the MuseTalk lip-sync server (start_server.bat must be running).

Turns a speech WAV into a silent MP4 of your avatar saying it:

    python lipsync_client.py speech.wav result.mp4

Uses only the standard library, so any Python 3 works (or MuseTalk's own python.exe).
Copy `render()` into your own program; it is all your app needs.
"""
import json
import sys
import urllib.request

PORT = 8790          # the same as start_server.bat / install.ps1 -Port


def server_ready(port: int = PORT) -> bool:
    """True once the server has loaded its models (about a minute after start_server.bat)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as r:
            return bool(json.loads(r.read()).get("ok"))
    except OSError:
        return False


def render(wav: str, out: str, port: int = PORT, timeout: float = 60, start: int = 0) -> dict:
    """Blocks until `out` (a silent MP4) has been written. Use absolute paths.

    `start` is the frame (0-399) of the avatar's loop the clip begins on. Pass the previous
    sentence's returned "end" as the next `start` and the head doesn't jump between sentences.
    Returns the server's answer, e.g. {"ok": True, "frames": 100, "start": 0, "end": 100, ...}."""
    body = json.dumps({"wav": wav, "out": out, "start": start}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/render", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python lipsync_client.py speech.wav result.mp4")
    import os
    if not server_ready():
        sys.exit("The server isn't ready: start start_server.bat and wait for 'serving on ...'.")
    res = render(os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]))
    print("done" if res.get("ok") else "failed", "->", sys.argv[2], "(ends on frame", res.get("end"), ")")
