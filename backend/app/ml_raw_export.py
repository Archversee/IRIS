"""Everything recorded about a set of flights, anonymised, in one zip: the raw
flight and eye data, MAVIS's events and callouts, the rule checks, the
sign-off answers, focus goals, workload, and the silent early-warning test
(shadow runs + predictions) with the training rows built from them.

What it's for: studying the real data's shape (rates, noise, how breaches
build up, how pilots scan) so realistic made-up flights can be generated to
test models on, and keeping a full copy for offline work. GET /ml/raw-export
(admins) serves it; routers/ml.py.

Anonymised, so the file can be shared:
  * every account is its users.anon_id (trainee_key / instructor_key / *_key),
    never a name, username or email; people.csv says only role and school
  * session names, pilot names, notes, video / recording file names and voice
    file paths are left out
  * free text that people wrote or MAVIS said (callouts, instructor notes,
    goal texts) has every account's name and every pilot name replaced by
    [name]; what the trainee SAID to MAVIS is left out (the row and its time stay)
  * AI debrief / incident texts are left out (not needed, and they quote names)
Timestamps are kept (UTC): the flights' order and spacing matter to the models.

Written to a temporary file table by table, in chunks, so a lot of eye data
doesn't have to fit in memory.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import tempfile
import zipfile
from datetime import date, datetime
from uuid import UUID

from . import db, ml_shadow

log = logging.getLogger(__name__)
CHUNK = 20_000
FORMAT = "raw-1"

# per table: (file, sql with $1 = session ids, account columns -> renamed *_key, free-text columns, left out)
TABLES = [
    ("session_flights.csv", "select * from session_flights where session_id = any($1) order by session_id, flight",
     {}, (), ()),
    ("flight_events.csv", "select * from flight_events where session_id = any($1) order by session_id, seq",
     {}, (), ()),
    ("flight_data.csv", "select * from flight_data where session_id = any($1) order by session_id, ts", {}, (), ()),
    ("eye_tracking_data.csv",
     "select d.*, (d.extra->>'PupilDiameter')::float8 as pupil_raw_m, (d.extra->>'PupilDiameterQ')::float8 "
     "as pupil_raw_q from eye_tracking_data d where session_id = any($1) order by session_id, ts", {}, (), ("extra",)),
    # what the trainee said to MAVIS is left out; the row and its time stay
    ("coaching_events.csv", "select c.*, case when c.who = 'trainee' then null else c.message end as said, "
     "case when c.who = 'trainee' then null else c.data end as details from coaching_events c "
     "where c.session_id = any($1) order by c.session_id, c.ts", {}, ("said",), ("message", "data")),
    ("voice_clips.csv", "select * from voice_clips where session_id = any($1) order by session_id, seq",
     {}, ("text",), ("url", "file")),
    ("scorecards.csv", "select * from scorecards where session_id = any($1) order by session_id, created_at",
     {}, (), ()),
    ("flight_evaluations.csv",
     "select * from flight_evaluations where session_id = any($1) order by session_id, created_at",
     {"signed_off_by_id": "signed_off_by_key"}, ("instructor_comment",), ("signed_off_by", "requested_by")),
    ("rule_results.csv", "select * from rule_results where session_id = any($1) order by session_id, evaluation_id, "
     "sort_order, id", {"reviewed_by_id": "reviewed_by_key"}, ("instructor_note",), ("reviewed_by",)),
    ("review_items.csv", "select * from review_items where session_id = any($1) order by session_id, id", {}, (), ()),
    ("review_actions.csv", "select a.* from review_actions a join review_items i on i.id = a.item_id "
     "where i.session_id = any($1) order by a.at", {"user_id": "user_key"}, ("note",), ()),
    ("callout_ratings.csv", "select r.* from callout_ratings r join coaching_events c on c.id = r.coaching_event_id "
     "where c.session_id = any($1) order by r.rated_at", {"rated_by_id": "rated_by_key"}, ("note",), ()),
    ("review_views.csv", "select * from review_views where session_id = any($1) order by session_id, at",
     {"user_id": "user_key"}, (), ()),
    ("focus_goals.csv", "select g.* from focus_goals g where g.set_on_session = any($1) or g.trainee_id in "
     "(select pilot_user_id from sessions where id = any($1)) order by g.id",
     {"trainee_id": "trainee_key", "set_by_id": "set_by_key", "done_by_id": "done_by_key"}, ("text",), ()),
    ("focus_goal_checks.csv", "select * from focus_goal_checks where session_id = any($1) order by goal_id, at",
     {}, (), ()),
    ("session_workload.csv", "select * from session_workload where session_id = any($1)", {}, (), ()),
    ("shadow_runs.csv", "select * from shadow_runs where session_id = any($1) order by session_id", {}, (), ()),
    ("shadow_predictions.csv", "select * from shadow_predictions where session_id = any($1) "
     "order by session_id, t", {}, (), ("id",)),
    ("trainee_baselines.csv", "select * from trainee_baselines where user_id in "
     "(select pilot_user_id from sessions where id = any($1))", {"user_id": "trainee_key"}, (), ("sessions",)),
]
SESSION_DROP = ("name", "pilot_name", "notes", "instructor_callsign", "recording_paths", "recordings",
                "instrument_video_filename", "otw_video_filename")

README = """# IRIS flight data export ({stamp})

Anonymised: accounts appear only as keys (users.anon_id), names in free text are [name],
what the trainee said to MAVIS is left out, file names and paths are left out. Times are UTC.
One flight = one session_id. Join everything on session_id.

| File | One row per | Notes |
|---|---|---|
| sessions.csv | flight | lesson, mode, aircraft profile, simulator, MAVIS version, eye clock offset; trainee_key, instructor_key |
| people.csv | account in the export | key, role, instructor_key, school -- no names |
| session_flights.csv | lesson flown in the session | |
| flight_events.csv | lesson step / circuit phase | kind 'demo' = MAVIS flying; skill_codes = ACS tasks |
| flight_data.csv | sim sample (about 2 per second) | MAVIS's columns: phase, rpm, flaps_deg, on_ground, controls -1..1 |
| eye_tracking_data.csv | eye-tracker sample | aoi, fixation_id, blink, gaze_quality, pupil; pupil_raw_m/q = Smart Eye's unfiltered pupil |
| coaching_events.csv | thing MAVIS said (and when the trainee spoke) | said = MAVIS's words (empty for the trainee); details = the callout's data (rule, metric, value) |
| voice_clips.csv | line MAVIS spoke | heard / cut off and by what |
| scorecards.csv | scored run | |
| flight_evaluations.csv | rule check of a flight (latest = what counts) | rules = the rules exactly as checked; sign-off: when, via, seconds, seen share |
| rule_results.csv | rule in a check | verdict, violations [{{t0, t1, peak}}] (t = epoch s), instructor_verdict = the instructor's override |
| review_items.csv / review_actions.csv | sign-off checklist item / answer | the instructor labels |
| callout_ratings.csv | rated callout | useful, too_late, too_early, wrong, too_much, unsure |
| review_views.csv | stretch of the flight watched in Review | |
| focus_goals.csv / focus_goal_checks.csv | goal / goal checked on a flight | |
| session_workload.csv | flight | the workload index, one value per second (result JSON) |
| shadow_runs.csv | flight | the silent early-warning test: record = its track record (breaches, warnings, lead times) |
| shadow_predictions.csv | second with some risk | the predictor's p5 / p10 / p20; warned = when it would have spoken |
| trainee_baselines.csv | trainee and eye signal | their usual fixation / blink rate |
| aoi_zones.csv | area of interest drawn on the instrument panel | sim, aircraft = the layout it belongs to (both empty: the default layout). A flight uses its sim + plane's layout, else the default (`db/schema_aoi_layouts.sql`) |
| dataset_a.csv | second of one rule (training rows) | features + labels, as `docs/ML_DATA_FORMAT.md` §4 / §13 (only with "training rows") |

Counts: see manifest.json.
"""


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str)
    if isinstance(v, float):
        return repr(v)
    return v


class _Redactor:
    """Replaces people's names in free text with [name]: full names in any case, single
    name words only where written with a capital (so a name like "Will" doesn't eat "will")."""

    def __init__(self, names: set[str]):
        full = sorted({n.strip() for n in names if n and len(n.strip()) >= 3}, key=len, reverse=True)
        words = sorted({w for n in full for w in re.split(r"[\s._-]+", n) if len(w) >= 3}, key=len, reverse=True)
        self.full = re.compile(r"\b(" + "|".join(map(re.escape, full)) + r")\b", re.I) if full else None
        self.words = re.compile(r"\b(" + "|".join(re.escape(w[:1].upper() + w[1:].lower()) for w in words) + r")\b") \
            if words else None

    def __call__(self, s):
        if not isinstance(s, str) or not s:
            return s
        if self.full:
            s = self.full.sub("[name]", s)
        if self.words:
            s = self.words.sub("[name]", s)
        return s


def _writer(z: zipfile.ZipFile, name: str):
    raw = z.open(name, "w", force_zip64=True)
    text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
    return text, csv.writer(text)


async def _table(conn, z, file, sql, ids, keys: dict, text_cols, drop, accounts: dict, redact) -> int:
    """One table into the zip, CHUNK rows at a time. -> rows written."""
    n, cols, f, w = 0, None, None, None
    async with conn.transaction():
        cur = await conn.cursor(sql, ids)
        while True:
            rows = await cur.fetch(CHUNK)
            if not rows:
                break
            if cols is None:
                cols = [c for c in rows[0].keys() if c not in drop]
                f, w = _writer(z, file)
                w.writerow([keys.get(c, c) for c in cols])
            for r in rows:
                out = []
                for c in cols:
                    v = r[c]
                    if c in keys:
                        v = accounts.get(v) if v is not None else None
                    elif c in text_cols:
                        v = redact(v)
                    out.append(_cell(v))
                w.writerow(out)
            n += len(rows)
    if f is None:                       # nothing: still write the header so the file is there
        f, w = _writer(z, file)
        w.writerow([])
    f.close()
    return n


async def write(path: str, session_ids: list[UUID], *, eye: bool = True, training_rows: bool = True,
                filters: dict | None = None, exported_by: dict | None = None) -> dict:
    """The zip for these flights at `path`. -> manifest."""
    counts: dict = {}
    async with db.acquire() as conn:
        users = await conn.fetch("select id, anon_id, role, instructor_id, school_id, username, full_name from users")
        accounts = {u["id"]: str(u["anon_id"]) for u in users}
        names = {x for u in users for x in (u["username"], u["full_name"]) if x}
        names |= {r["pilot_name"] for r in await conn.fetch(
            "select distinct pilot_name from sessions where pilot_name is not null")}
        redact = _Redactor(names)
        sess = [dict(r) for r in await conn.fetch(
            "select s.*, i.anon_id as instructor_key from sessions s left join users u on u.id = s.pilot_user_id "
            "left join users i on i.id = u.instructor_id where s.id = any($1) "
            "order by coalesce(s.started_at, s.created_at)", session_ids)]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.writestr("README.md", README.format(stamp=stamp))
            # sessions: no names / notes / file names; the pilot as trainee_key
            cols = [c for c in (sess[0].keys() if sess else []) if c not in SESSION_DROP and c != "pilot_user_id"]
            f, w = _writer(z, "sessions.csv")
            w.writerow(cols + ["trainee_key"])
            for s in sess:
                w.writerow([_cell(s[c]) for c in cols] + [accounts.get(s["pilot_user_id"], "")])
            f.close()
            counts["sessions.csv"] = len(sess)
            # people: role and school only
            in_export = {s["pilot_user_id"] for s in sess if s["pilot_user_id"]}
            in_export |= {u["instructor_id"] for u in users if u["id"] in in_export and u["instructor_id"]}
            f, w = _writer(z, "people.csv")
            w.writerow(["key", "role", "instructor_key", "school_id"])
            for u in users:
                if u["id"] in in_export:
                    w.writerow([accounts[u["id"]], u["role"], accounts.get(u["instructor_id"], ""),
                                _cell(u["school_id"])])
            f.close()
            counts["people.csv"] = len(in_export)
            for file, sql, keys, text_cols, drop in TABLES:
                if file == "eye_tracking_data.csv" and not eye:
                    continue
                try:
                    counts[file] = await _table(conn, z, file, sql, session_ids, keys, text_cols, drop, accounts,
                                                redact)
                except Exception as e:      # a table this database doesn't have (feature not installed)
                    log.info("raw export: %s left out (%s)", file, e)
                    counts[file] = None
            # sim + aircraft: the plane's layout the zone belongs to (db/schema_aoi_layouts.sql)
            layouts = await conn.fetchval("select to_regproc('iris_aoi_zones_for') is not null")
            z.writestr("aoi_zones.csv", _csv([dict(r) for r in await conn.fetch(
                f"select name, x1, y1, x2, y2{', sim, aircraft' if layouts else ''} from aoi_zones order by id")]))
            if training_rows:
                n = 0
                f, w = _writer(z, "dataset_a.csv")
                header = None
                for s in sess:
                    rows, _info = await ml_shadow.build(conn, s["id"])
                    for r in rows:
                        if header is None:
                            header = list(r.keys())
                            w.writerow(header)
                        w.writerow([_cell(r.get(k)) for k in header])
                    n += len(rows)
                f.close()
                counts["dataset_a.csv"] = n
            manifest = {"format": FORMAT, "features_format_version": ml_shadow.ff.FORMAT_VERSION,
                        "early_warning_model": ml_shadow.MODEL.version, "created_at": datetime.now().isoformat(),
                        "filters": filters or {}, "flights": len(sess), "eye_data": eye,
                        "training_rows": training_rows, "counts": counts,
                        "anonymised": "accounts as anon_id keys; names in free text -> [name]; trainee speech, "
                                      "session names, notes, file names and AI texts left out"}
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return manifest


def _csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    if rows:
        w.writerow(rows[0].keys())
        for r in rows:
            w.writerow([_cell(v) for v in r.values()])
    return buf.getvalue()


def temp_path() -> str:
    f = tempfile.NamedTemporaryFile(prefix="iris_export_", suffix=".zip", delete=False)
    f.close()
    return f.name
