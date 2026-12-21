"""MAVIS's voice, kept with the flight so Review can play it in step with the video.

MAVIS publishes a voice log (state["voice_log"], MAVIS runtime/speech.py): each
sentence it said -- its audio, when it was due to start, when each listening
device (tablet, sim PC page) started playing it, and whether a more urgent line
cut it off (when, by what) or it was never said at all. The bridge
(mavis_bridge.py) copies the entries into voice_clips as they change, and the
audio into a folder per flight (MAVIS keeps its WAVs only while it runs), named so
it can be found by eye:

  <video_dir>/voice/2026-12-17_1623_Steep-Turns-Alex-Tan_a0b1c2d3/16-24-05_turn-base-now.wav
                    flight start, its name, the start of its id    when it was first said, the words

(Flights saved before this have voice/<session id>/say_N.wav: still played and deleted the same way.)
The voice folder is kept out of Git (.gitignore), like the video recordings.

  GET /sessions/{id}/voice   the flight's clips, for Review (who may see the flight: access.viewer)

A flight recorded before this existed has no clips: its MAVIS lines come back as
text only (from coaching_events), so Review can still show them as captions.
Times are epoch seconds, the clock flight_data uses.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter

from . import db
from .config import settings
from .progress import callout_label

log = logging.getLogger(__name__)
router = APIRouter(tags=["voice"])

CUT_BY = {"moved_on": "the lesson moving on", "stopped": "MAVIS stopping"}   # else the code's callout label
TEXT_ONLY_S_PER_CHAR = 1 / 14     # a line with no audio: shown for about as long as it takes to say
FETCH_TIMEOUT_S = 10

SCHEMA = """
create table if not exists voice_clips (
    session_id  uuid not null references sessions(id) on delete cascade,
    seq         integer not null,           -- MAVIS's clip number (unique while MAVIS runs)
    gen         integer,                    -- MAVIS's speech generation (bumped by each cut-off)
    line_t      double precision,           -- the transcript line it belongs to (= coaching_events.ts)
    text        text not null,              -- the sentence
    url         text,                       -- where MAVIS served the audio (null: never sent / PC speakers)
    file        text,                       -- the copy, relative to video_dir (null until fetched)
    dur_s       real,                       -- the audio's length
    start_t     double precision,           -- when MAVIS had it due to start
    heard       jsonb not null default '{}',-- {device: when it started playing there}
    heard_t     double precision,           -- the earliest of those
    status      text not null,              -- said | cut | not_said
    cut_t       double precision,           -- when it was cut off
    cut_by      text,                       -- the code of the line that cut it off, 'moved_on', 'stopped'
    updated_at  timestamptz not null default now(),
    primary key (session_id, seq)
);
create index if not exists voice_clips_line on voice_clips (session_id, line_t)
"""


async def ensure_schema() -> None:
    try:
        async with db.acquire() as conn:
            for stmt in (s.strip() for s in SCHEMA.split(";")):
                if stmt:
                    await conn.execute(stmt)
    except Exception as e:      # sessions not created yet
        log.warning("voice_clips not created: %s", e)


def voice_root() -> Path:
    return Path(settings.video_dir) / "voice"


def slug(text: str, max_len: int) -> str:
    """Words for a file name: letters and digits, anything else a single '-', on any OS."""
    out = re.sub(r"[^\w]+", "-", text or "", flags=re.UNICODE).replace("_", "-").strip("-")
    return out[:max_len].rstrip("-")


def folder_name(name: str | None, started: datetime | None, session_id) -> str:
    """2026-12-17_1623_Steep-Turns-Alex-Tan_a0b1c2d3: when the flight started (this PC's
    time), its name, and the start of its id (two flights can share a name and minute)."""
    when = started.astimezone().strftime("%Y-%m-%d_%H%M") if started else "undated"
    return f"{when}_{slug(name or '', 60) or 'flight'}_{str(session_id)[:8]}"


def clip_name(text: str, t: float | None, ext: str) -> str:
    """16-24-05_turn-base-now.wav: when it was first said (this PC's time) and its first words."""
    when = datetime.fromtimestamp(t).strftime("%H-%M-%S") if t else "clip"
    return f"{when}_{slug(text, 48).lower() or 'line'}{ext or '.wav'}"


_folders: dict[str, str] = {}      # session id -> its voice folder name, made once per session


async def session_folder(conn, session_id) -> str:
    key = str(session_id)
    if key not in _folders:
        # a folder already in use for this flight (IRIS restarted mid-flight) stays the one
        f = await conn.fetchval("select file from voice_clips where session_id=$1 and file is not null limit 1",
                                session_id)
        if f:
            _folders[key] = f.split("/")[1] if f.count("/") >= 2 else key
        else:
            s = await conn.fetchrow("select name, coalesce(started_at, created_at) as at from sessions where id=$1",
                                    session_id)
            _folders[key] = folder_name(s["name"] if s else None, s["at"] if s else None, session_id)
    return _folders[key]


async def folders_of(conn, session_id) -> list[Path]:
    """The flight's voice folder(s), looked up BEFORE the session is deleted (the rows go with it)."""
    rows = await conn.fetch("select distinct split_part(file, '/', 2) as d from voice_clips "
                            "where session_id=$1 and file like 'voice/%/%'", session_id)
    names = {r["d"] for r in rows if r["d"]} | {str(session_id)}      # + the old voice/<id>/ layout
    return [voice_root() / n for n in names]


def delete_folders(folders: list[Path]) -> None:
    root = voice_root().resolve()
    for f in folders:
        if f.resolve().parent == root:          # only ever a folder directly under voice/
            shutil.rmtree(f, ignore_errors=True)
        _folders.pop(f.name, None)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def rows_of(session_id: UUID, entries: list[dict]) -> list[tuple]:
    """Pure: voice-log entries -> voice_clips rows (no file yet)."""
    out = []
    for e in entries:
        if e.get("seq") is None or not e.get("text"):
            continue
        heard = {str(k)[:40]: _num(v) for k, v in (e.get("heard") or {}).items() if _num(v) is not None}
        status = e.get("status") if e.get("status") in ("said", "cut", "not_said") else "said"
        out.append((session_id, int(e["seq"]), e.get("gen"), _num(e.get("line_t")), str(e["text"])[:2000],
                    e.get("url"), _num(e.get("dur")), _num(e.get("start_t")), json.dumps(heard),
                    min(heard.values()) if heard else None, status, _num(e.get("cut_t")), e.get("cut_by")))
    return out


async def save_log(session_id: UUID, entries: list[dict]) -> None:
    rows = rows_of(session_id, entries)
    if not rows:
        return
    async with db.acquire() as conn:
        await conn.executemany(
            # MAVIS says a repeated sentence (a warning given again) from the same audio file: a new
            # clip with a URL already copied for this flight points at that copy straight away (the
            # copy is made only once, for the first clip that used the URL -- see fetch())
            "insert into voice_clips (session_id, seq, gen, line_t, text, url, dur_s, start_t, heard, heard_t, status, "
            "cut_t, cut_by, file) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13, "
            "(select v.file from voice_clips v where v.session_id=$1 and v.url=$6 and v.file is not null limit 1)) "
            "on conflict (session_id, seq) do update set gen=excluded.gen, line_t=excluded.line_t, text=excluded.text, "
            "url=excluded.url, dur_s=excluded.dur_s, start_t=excluded.start_t, heard=excluded.heard, "
            "heard_t=excluded.heard_t, status=excluded.status, cut_t=excluded.cut_t, cut_by=excluded.cut_by, "
            "file=coalesce(voice_clips.file, excluded.file), updated_at=now()", rows)


def mavis_http_base(ws_url: str) -> str:
    """ws://host:6945/ws -> http://host:6945"""
    p = urlsplit(ws_url)
    return f"{'https' if p.scheme == 'wss' else 'http'}://{p.netloc}"


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_S) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, dest)


async def fetch(session_id: UUID, entry: dict, base: str) -> None:
    """Copy one clip's audio from MAVIS (it deletes its own copies when it closes) into the
    flight's voice folder, named by when it was said and its words, and point every clip that
    used it at the copy. The same sentence said again reuses the same file (MAVIS does too)."""
    url = entry["url"]
    heard = [v for v in (entry.get("heard") or {}).values() if _num(v) is not None]
    t = min(map(float, heard)) if heard else _num(entry.get("start_t"))
    ext = os.path.splitext(urlsplit(url).path)[1].lower()
    try:
        async with db.acquire() as conn:
            folder = voice_root() / await session_folder(conn, session_id)
        dest = folder / clip_name(entry.get("text") or "", t, ext if re.fullmatch(r"\.\w{1,5}", ext) else ".wav")
        if dest.exists():               # another sentence with the same words in the same second
            dest = dest.with_name(f"{dest.stem}_{entry.get('seq')}{dest.suffix}")
        await asyncio.to_thread(_download, base + url, dest)
    except Exception as e:
        log.warning("voice: couldn't copy %s from MAVIS: %s", url, e)
        return
    rel = os.path.relpath(dest, settings.video_dir).replace(os.sep, "/")
    async with db.acquire() as conn:
        await conn.execute("update voice_clips set file=$3 where session_id=$1 and url=$2 and file is null",
                           session_id, url, rel)


def clip_view(r: dict) -> dict:
    """A voice_clips row as Review needs it: when it was heard (earliest device, else when it
    was due), how much of it was heard before a cut-off, and where to get the audio."""
    start = r["heard_t"] if r["heard_t"] is not None else r["start_t"]
    dur = round(r["dur_s"] or 0.0, 2)
    played = dur
    if r["status"] == "not_said":
        played = 0.0
    elif r["status"] == "cut" and r["cut_t"] is not None and start is not None:
        played = max(0.0, min(dur, r["cut_t"] - start))
    heard = json.loads(r["heard"]) if isinstance(r["heard"], str) else (r["heard"] or {})
    by = r["cut_by"]
    return {"seq": r["seq"], "line_t": r["line_t"], "text": r["text"], "t": start, "dur_s": dur,
            "played_s": round(played, 2), "status": r["status"], "cut_t": r["cut_t"], "cut_by": by,
            "cut_by_label": CUT_BY.get(by) or (callout_label(by) if by else None),
            "heard": heard, "audio_url": f"{settings.public_base_url}/videos/{r['file']}" if r["file"] else None}


async def clips_for(conn, session_id) -> list[dict]:
    try:
        rows = [dict(r) for r in await conn.fetch("select * from voice_clips where session_id=$1 order by seq",
                                                  session_id)]
    except Exception:          # table not created yet
        return []
    # a repeated sentence saved before save_log() filled in the copy (or whose copy came after it):
    # the same URL's audio is the same file
    copies = {r["url"]: r["file"] for r in rows if r["url"] and r["file"]}
    for r in rows:
        if not r["file"] and r["url"] in copies:
            r["file"] = copies[r["url"]]
    return [clip_view(r) for r in rows]


@router.get("/sessions/{session_id}/voice")
async def session_voice(session_id: UUID):
    """The flight's voice clips; or, for a flight recorded without them, MAVIS's lines as text."""
    async with db.acquire() as conn:
        clips = await clips_for(conn, session_id)
        if clips:
            return {"source": "voice", "clips": clips}
        try:
            lines = await conn.fetch("select ts, message, code from coaching_events where session_id=$1 "
                                     "and coalesce(who, 'instructor') = 'instructor' order by ts", session_id)
        except Exception:      # coaching_events not created (CSV-only setup)
            lines = []
    out = []
    for i, r in enumerate(lines):
        t = r["ts"].timestamp()
        dur = round(min(12.0, 0.8 + len(r["message"] or "") * TEXT_ONLY_S_PER_CHAR), 2)
        out.append({"seq": i, "line_t": t, "text": r["message"], "t": t, "dur_s": dur, "played_s": dur,
                    "status": "text_only", "cut_t": None, "cut_by": None, "cut_by_label": None, "heard": {},
                    "audio_url": None})
    return {"source": "transcript" if out else "none", "clips": out}
