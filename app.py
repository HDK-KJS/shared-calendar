"""Shared calendar: Flask + SQLite. Set SITE_PASSWORD to require a shared password; leave it unset for open access."""
import base64
import hmac
import json
import os
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from html import escape

from flask import (Flask, Response, abort, g, jsonify, redirect, request, session,
                   send_from_directory)

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("CALENDAR_DB", os.path.join(BASE, "data", "calendar.db"))
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
CATS = {"Travel", "Appointment", "Visitors", "Holidays", "Work", "Other"}
NAMES = {"Kimmy", "Hugh"}  # who can be picked as "Added by"; old Gwyn items keep their name

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("SECRET_KEY", "")
if not app.secret_key:
    raise RuntimeError("Set the SECRET_KEY environment variable.")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # set INSECURE_COOKIES=1 only when testing locally over plain http
    SESSION_COOKIE_SECURE=os.environ.get("INSECURE_COOKIES") != "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=90),
)


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL, date TEXT NOT NULL, end_date TEXT DEFAULT '',
        time TEXT DEFAULT '', color TEXT DEFAULT '', cat TEXT DEFAULT 'Other',
        notes TEXT DEFAULT '', created_by TEXT DEFAULT '', updated_at TEXT DEFAULT '')"""
    )
    have = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    for col, ddl in (("end_date", "TEXT DEFAULT ''"), ("color", "TEXT DEFAULT ''")):
        if col not in have:
            conn.execute(f"ALTER TABLE events ADD COLUMN {col} {ddl}")
    if "cat" not in have:
        conn.execute("ALTER TABLE events ADD COLUMN cat TEXT DEFAULT 'Other'")
        # one-time: turn the old colour choices into categories
        conn.execute("""UPDATE events SET cat = CASE
            WHEN color IN ('chocolate','blue') THEN 'Travel'
            WHEN color IN ('burgundy','rose','taupe','grey') THEN 'Appointment'
            WHEN color IN ('olive','green') THEN 'Holidays'
            ELSE 'Other' END""")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS budget (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        data TEXT NOT NULL, updated_at TEXT DEFAULT '')"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS bucket (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL, location TEXT DEFAULT '', notes TEXT DEFAULT '',
        done INTEGER DEFAULT 0, created_by TEXT DEFAULT '', updated_at TEXT DEFAULT '',
        pos INTEGER DEFAULT 0)"""
    )
    haveb = {r[1] for r in conn.execute("PRAGMA table_info(bucket)")}
    if "pos" not in haveb:
        conn.execute("ALTER TABLE bucket ADD COLUMN pos INTEGER DEFAULT 0")
        conn.execute("UPDATE bucket SET pos = id")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS places (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT DEFAULT '', location TEXT DEFAULT '',
        lat REAL NOT NULL, lon REAL NOT NULL,
        date TEXT DEFAULT '', notes TEXT DEFAULT '',
        created_by TEXT DEFAULT '', updated_at TEXT DEFAULT '')"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        place_id INTEGER NOT NULL, file TEXT NOT NULL, updated_at TEXT DEFAULT '')"""
    )
    conn.commit()
    conn.close()


init_db()


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if SITE_PASSWORD and not session.get("name"):
            if request.path.startswith("/api/"):
                return jsonify(error="Not signed in"), 401
            return redirect("/login")
        return f(*a, **kw)
    return wrapper


LOGIN_PAGE = """<!DOCTYPE html><html lang="en-AU"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Shared Calendar</title>
<style>body{font:16px Georgia,serif;background:#f7f1e4;color:#3b2a24;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#fffaf0;border:1px solid #e3d6c2;border-radius:12px;padding:24px;width:min(340px,90vw)}
input,button{width:100%;font:inherit;padding:8px;margin-top:8px;border:1px solid #e3d6c2;border-radius:8px;box-sizing:border-box}
button{background:#7a5a3c;color:#fff;border-color:#7a5a3c;cursor:pointer}.e{color:#9a6b2f;font-size:14px}
@media(prefers-color-scheme:dark){body{background:#1f1814;color:#f1e6d6}form{background:#2a211b;border-color:#43362c}input{background:#1f1814;color:#f1e6d6;border-color:#43362c}}</style></head>
<body><form method="post"><h2 style="margin-top:0">Shared Calendar</h2>%s
<input name="name" placeholder="Your name" required maxlength="40" value="%s">
<input name="password" type="password" placeholder="Shared password" required>
<button>Enter</button></form></body></html>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    if not SITE_PASSWORD:
        return redirect("/")
    err, name = "", ""
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:40]
        pw = request.form.get("password", "")
        if name and hmac.compare_digest(pw.encode(), SITE_PASSWORD.encode()):
            session.permanent = True
            session["name"] = name
            return redirect("/")
        time.sleep(1)  # slows down password guessing
        err = '<p class="e">Wrong password or missing name.</p>'
    return LOGIN_PAGE % (err, escape(name, quote=True))


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/")
@login_required
def index():
    return send_from_directory(os.path.join(BASE, "static"), "index.html")


def clean(data):
    if not isinstance(data, dict):
        abort(400)
    title = str(data.get("title", "")).strip()[:150]
    d = str(data.get("date", "")).strip()
    end = str(data.get("end_date", "")).strip()
    t = str(data.get("time", "")).strip()
    try:
        if t:
            datetime.strptime(t, "%H:%M")
        date.fromisoformat(d)
        if end and date.fromisoformat(end) < date.fromisoformat(d):
            return None
    except ValueError:
        return None
    if not title:
        return None
    if end == d:
        end = ""
    cat = data.get("cat") if data.get("cat") in CATS else "Other"
    return (title, d, end, t, cat, str(data.get("notes", "")).strip()[:2000])


def row_dict(r):
    return dict(r)


@app.get("/api/me")
@login_required
def me():
    return jsonify(name=session.get("name", ""), auth=bool(SITE_PASSWORD))


@app.get("/api/events")
@login_required
def list_events():
    rows = db().execute("SELECT * FROM events ORDER BY date, time").fetchall()
    return jsonify([row_dict(r) for r in rows])


@app.post("/api/events")
@login_required
def create_event():
    data = request.get_json(silent=True)
    v = clean(data)
    if not v:
        return jsonify(error="Title and a valid date are required"), 400
    by = data.get("created_by")
    if by not in NAMES:
        return jsonify(error="Choose who is adding this"), 400
    cur = db().execute(
        "INSERT INTO events (title,date,end_date,time,cat,notes,created_by,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        v + (by, datetime.utcnow().isoformat()))
    db().commit()
    return jsonify(id=cur.lastrowid), 201


@app.put("/api/events/<int:eid>")
@login_required
def update_event(eid):
    data = request.get_json(silent=True)
    v = clean(data)
    if not v:
        return jsonify(error="Title and a valid date are required"), 400
    if data.get("created_by") in NAMES:
        db().execute("UPDATE events SET created_by=? WHERE id=?", (data["created_by"], eid))
    cur = db().execute(
        "UPDATE events SET title=?,date=?,end_date=?,time=?,cat=?,notes=?,updated_at=? WHERE id=?",
        v + (datetime.utcnow().isoformat(), eid))
    db().commit()
    return (jsonify(ok=True) if cur.rowcount else (jsonify(error="Not found"), 404))


@app.delete("/api/events/<int:eid>")
@login_required
def delete_event(eid):
    db().execute("DELETE FROM events WHERE id=?", (eid,))
    db().commit()
    return jsonify(ok=True)


@app.get("/api/bucket")
@login_required
def list_bucket():
    rows = db().execute("SELECT * FROM bucket ORDER BY done, pos, id").fetchall()
    return jsonify([row_dict(r) for r in rows])


@app.post("/api/bucket")
@login_required
def create_bucket():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Bad data"), 400
    title = str(data.get("title", "")).strip()[:150]
    if not title:
        return jsonify(error="A name is required"), 400
    if data.get("created_by") not in NAMES:
        return jsonify(error="Choose who is adding this"), 400
    cur = db().execute(
        "INSERT INTO bucket (title,location,notes,created_by,updated_at,pos) VALUES (?,?,?,?,?,"
        "(SELECT COALESCE(MAX(pos),0)+1 FROM bucket))",
        (title, str(data.get("location", "")).strip()[:150],
         str(data.get("notes", "")).strip()[:2000], data["created_by"],
         datetime.utcnow().isoformat()))
    db().commit()
    return jsonify(id=cur.lastrowid), 201


@app.put("/api/bucket/order")
@login_required
def order_bucket():
    data = request.get_json(silent=True)
    ids = data.get("ids") if isinstance(data, dict) else None
    if (not isinstance(ids, list) or len(ids) > 500
            or any(not isinstance(i, int) for i in ids)):
        return jsonify(error="Bad order"), 400
    for i, bid in enumerate(ids, 1):
        db().execute("UPDATE bucket SET pos=? WHERE id=?", (i, bid))
    db().commit()
    return jsonify(ok=True)


@app.put("/api/bucket/<int:bid>")
@login_required
def update_bucket(bid):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Bad data"), 400
    sets, vals = [], []
    if "title" in data:
        t = str(data["title"]).strip()[:150]
        if not t:
            return jsonify(error="A name is required"), 400
        sets.append("title=?")
        vals.append(t)
    for k, lim in (("location", 150), ("notes", 2000)):
        if k in data:
            sets.append(k + "=?")
            vals.append(str(data[k]).strip()[:lim])
    if data.get("created_by") in NAMES:
        sets.append("created_by=?")
        vals.append(data["created_by"])
    if "done" in data:
        sets.append("done=?")
        vals.append(1 if data["done"] else 0)
    if not sets:
        return jsonify(error="Nothing to change"), 400
    sets.append("updated_at=?")
    vals.append(datetime.utcnow().isoformat())
    vals.append(bid)
    cur = db().execute("UPDATE bucket SET " + ", ".join(sets) + " WHERE id=?", vals)
    db().commit()
    return (jsonify(ok=True) if cur.rowcount else (jsonify(error="Not found"), 404))


@app.delete("/api/bucket/<int:bid>")
@login_required
def delete_bucket(bid):
    db().execute("DELETE FROM bucket WHERE id=?", (bid,))
    db().commit()
    return jsonify(ok=True)


PHOTOS_DIR = os.path.join(os.path.dirname(DB_PATH), "photos")


def clean_place(data, partial):
    out = {}
    if not isinstance(data, dict):
        return None
    if "lat" in data or "lon" in data or not partial:
        try:
            lat, lon = float(data.get("lat")), float(data.get("lon"))
        except (TypeError, ValueError):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        out["lat"], out["lon"] = lat, lon
    for k, lim in (("title", 150), ("location", 150), ("notes", 2000)):
        if k in data or not partial:
            out[k] = str(data.get(k, "")).strip()[:lim]
    if "date" in data or not partial:
        d = str(data.get("date", "")).strip()
        if d:
            try:
                date.fromisoformat(d)
            except ValueError:
                return None
        out["date"] = d
    return out


@app.get("/api/places")
@login_required
def list_places():
    rows = db().execute("SELECT * FROM places ORDER BY date DESC, id DESC").fetchall()
    ph = {}
    for r in db().execute("SELECT id, place_id FROM photos ORDER BY id"):
        ph.setdefault(r["place_id"], []).append(r["id"])
    out = []
    for r in rows:
        d = dict(r)
        d["photos"] = ph.get(r["id"], [])
        out.append(d)
    return jsonify(out)


@app.post("/api/places")
@login_required
def create_place():
    data = request.get_json(silent=True)
    v = clean_place(data, partial=False)
    if v is None:
        return jsonify(error="A found place and a valid date are required"), 400
    if data.get("created_by") not in NAMES:
        return jsonify(error="Choose who is adding this"), 400
    if not (v["title"] or v["location"]):
        return jsonify(error="Give it a place or a name"), 400
    cur = db().execute(
        "INSERT INTO places (title,location,lat,lon,date,notes,created_by,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (v["title"], v["location"], v["lat"], v["lon"], v["date"], v["notes"],
         data["created_by"], datetime.utcnow().isoformat()))
    db().commit()
    return jsonify(id=cur.lastrowid), 201


@app.put("/api/places/<int:pid>")
@login_required
def update_place(pid):
    data = request.get_json(silent=True)
    v = clean_place(data, partial=True)
    if v is None:
        return jsonify(error="Bad place data"), 400
    if data.get("created_by") in NAMES:
        v["created_by"] = data["created_by"]
    if not v:
        return jsonify(error="Nothing to change"), 400
    v["updated_at"] = datetime.utcnow().isoformat()
    cur = db().execute(
        "UPDATE places SET " + ", ".join(k + "=?" for k in v) + " WHERE id=?",
        list(v.values()) + [pid])
    db().commit()
    return (jsonify(ok=True) if cur.rowcount else (jsonify(error="Not found"), 404))


@app.delete("/api/places/<int:pid>")
@login_required
def delete_place(pid):
    for r in db().execute("SELECT file FROM photos WHERE place_id=?", (pid,)):
        try:
            os.remove(os.path.join(PHOTOS_DIR, r["file"]))
        except OSError:
            pass
    db().execute("DELETE FROM photos WHERE place_id=?", (pid,))
    db().execute("DELETE FROM places WHERE id=?", (pid,))
    db().commit()
    return jsonify(ok=True)


@app.post("/api/places/<int:pid>/photos")
@login_required
def add_photo(pid):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not str(data.get("data", "")).startswith("data:image/"):
        return jsonify(error="Bad photo"), 400
    if not db().execute("SELECT 1 FROM places WHERE id=?", (pid,)).fetchone():
        return jsonify(error="Not found"), 404
    try:
        raw = base64.b64decode(str(data["data"]).split(",", 1)[1])
    except (IndexError, ValueError):
        return jsonify(error="Bad photo"), 400
    if len(raw) > 4_000_000:
        return jsonify(error="Photo too large"), 400
    if not (raw[:2] == b"\xff\xd8" or raw[:8] == b"\x89PNG\r\n\x1a\n"):
        return jsonify(error="Only JPEG or PNG photos"), 400
    os.makedirs(PHOTOS_DIR, exist_ok=True)
    name = uuid.uuid4().hex + (".png" if raw[:1] == b"\x89" else ".jpg")
    with open(os.path.join(PHOTOS_DIR, name), "wb") as f:
        f.write(raw)
    cur = db().execute(
        "INSERT INTO photos (place_id,file,updated_at) VALUES (?,?,?)",
        (pid, name, datetime.utcnow().isoformat()))
    db().commit()
    return jsonify(id=cur.lastrowid), 201


@app.get("/api/photos/<int:fid>")
@login_required
def get_photo(fid):
    r = db().execute("SELECT file FROM photos WHERE id=?", (fid,)).fetchone()
    if not r:
        abort(404)
    return send_from_directory(PHOTOS_DIR, r["file"], max_age=86400)


@app.delete("/api/photos/<int:fid>")
@login_required
def delete_photo(fid):
    r = db().execute("SELECT file FROM photos WHERE id=?", (fid,)).fetchone()
    if r:
        try:
            os.remove(os.path.join(PHOTOS_DIR, r["file"]))
        except OSError:
            pass
        db().execute("DELETE FROM photos WHERE id=?", (fid,))
        db().commit()
    return jsonify(ok=True)


@app.get("/api/budget")
@login_required
def get_budget():
    row = db().execute("SELECT data, updated_at FROM budget WHERE id = 1").fetchone()
    if not row:
        return jsonify(data=None, updated_at="")
    try:
        data = json.loads(row["data"])
    except ValueError:
        data = None
    return jsonify(data=data, updated_at=row["updated_at"])


@app.put("/api/budget")
@login_required
def put_budget():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Bad budget data"), 400
    text = json.dumps(data)
    if len(text) > 20000:
        return jsonify(error="Budget data too large"), 400
    now = datetime.utcnow().isoformat()
    db().execute(
        "INSERT INTO budget (id, data, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
        (text, now))
    db().commit()
    return jsonify(ok=True, updated_at=now)


@app.route("/assets/manifest.webmanifest")
def manifest():
    m = {"name": "Calendar", "short_name": "Calendar", "start_url": "/", "scope": "/",
         "display": "standalone", "background_color": "#f4eee2", "theme_color": "#f4eee2",
         "icons": [{"src": "/assets/icon-192.png?v=2", "sizes": "192x192", "type": "image/png"},
                   {"src": "/assets/icon-512.png?v=2", "sizes": "512x512", "type": "image/png"},
                   {"src": "/assets/icon-512.png?v=2", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}
    return Response(json.dumps(m), mimetype="application/manifest+json")


@app.route("/assets/<path:name>")
def assets(name):
    return send_from_directory(os.path.join(BASE, "static", "assets"), name)


if __name__ == "__main__":
    app.run(debug=False, port=5000)
