"""Minecraft Bedrock web admin.

Small Flask app: log in, see who is online, change gamemodes, teleport players,
manage web admin accounts. Settings come from environment variables (see README).
"""
import functools
import os
import secrets
import sqlite3
from datetime import datetime, timezone

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import mc

DB_PATH = os.environ.get("DB_PATH", "data/webadmin.db")
ROLES = ("admin", "operator")  # admin: everything; operator: player actions only

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
)

BACKEND = os.environ.get("MC_BACKEND", "docker")  # docker | ssh | fake
if BACKEND not in ("docker", "ssh", "fake"):
    raise SystemExit(f"MC_BACKEND must be docker, ssh or fake, not {BACKEND!r}")
console = mc.FakeConsole() if BACKEND == "fake" else None


def get_console():
    """Created on first use so the app starts even if the server is down."""
    global console
    if console is None:
        if BACKEND == "ssh":
            pw = os.environ.get("CONSOLE_PASSWORD") or mc.read_console_password(
                os.environ.get("CONSOLE_PASSWORD_FILE", "/mcdata/.remote-console.yaml"))
            console = mc.SSHConsole(os.environ.get("CONSOLE_HOST", "bedrock"),
                                    int(os.environ.get("CONSOLE_PORT", "2222")), pw)
        else:
            console = mc.DockerConsole(os.environ.get("MC_CONTAINER", "bedrock"))
    return console


# ---------------------------------------------------------------- database

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'operator',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            username TEXT NOT NULL,
            action TEXT NOT NULL
        );
        """
    )
    # First start: create the initial admin from env vars.
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        user = os.environ.get("ADMIN_USERNAME", "admin")
        pw = os.environ.get("ADMIN_PASSWORD")
        if not pw:
            pw = secrets.token_urlsafe(12)
            print(f"*** Created admin user '{user}' with password: {pw}  (change it!)", flush=True)
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?,?,?,?)",
            (user, generate_password_hash(pw), "admin", now()),
        )
    conn.commit()
    conn.close()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def audit(action):
    db().execute("INSERT INTO audit (at, username, action) VALUES (?,?,?)",
                 (now(), g.user["username"], action))
    db().commit()


# ---------------------------------------------------------------- auth + CSRF

@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if request.method == "POST":
        token = request.form.get("csrf")
        if not token or token != session.get("csrf"):
            abort(400, "Bad or missing CSRF token, reload the page and try again.")


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return {"csrf": session["csrf"], "user": g.user, "gamemodes": mc.GAMEMODES}


def login_required(role=None):
    def deco(view):
        @functools.wraps(view)
        def wrapped(*a, **kw):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            if role and g.user["role"] != role:
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        row = db().execute("SELECT * FROM users WHERE username=?",
                           (request.form.get("username", ""),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            csrf = session.get("csrf")
            session.clear()
            session["uid"] = row["id"]
            session["csrf"] = csrf or secrets.token_hex(16)
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("players"))
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- players

@app.route("/")
@login_required()
def players():
    info, error = None, None
    try:
        info = get_console().list_players()
    except Exception as e:  # show the problem on the page instead of a 500
        error = str(e)
    return render_template("players.html", info=info, error=error)


def selected_players():
    names = request.form.getlist("player")
    bad = [n for n in names if not mc.valid_name(n)]
    if bad:
        abort(400, f"Invalid player name(s): {bad}")
    return names


@app.route("/gamemode", methods=["POST"])
@login_required()
def gamemode():
    names = selected_players()
    mode = request.form.get("mode", "")
    if not names:
        flash("Select at least one player.", "error")
        return redirect(url_for("players"))
    try:
        for n in names:
            cmd = get_console().set_gamemode(n, mode)
            audit(cmd)
        flash(f"Set {', '.join(names)} to {mode}.", "ok")
    except mc.ConsoleError as e:
        flash(str(e), "error")
    return redirect(url_for("players"))


@app.route("/teleport", methods=["POST"])
@login_required()
def teleport():
    names = selected_players()
    target = request.form.get("target", "")
    names = [n for n in names if n != target]  # don't teleport someone to themselves
    if not names or not mc.valid_name(target):
        flash("Pick one or more players and a different target player.", "error")
        return redirect(url_for("players"))
    try:
        for n in names:
            cmd = get_console().teleport(n, target)
            audit(cmd)
        flash(f"Teleported {', '.join(names)} to {target}.", "ok")
    except mc.ConsoleError as e:
        flash(str(e), "error")
    return redirect(url_for("players"))


@app.route("/console", methods=["POST"])
@login_required(role="admin")
def raw_console():
    cmd = request.form.get("command", "").strip().lstrip("/")
    if not cmd:
        return redirect(url_for("players"))
    try:
        get_console().send(cmd)
        audit(cmd)
        flash(f"Sent: {cmd}", "ok")
    except mc.ConsoleError as e:
        flash(str(e), "error")
    return redirect(url_for("players"))


# ---------------------------------------------------------------- accounts

@app.route("/users", methods=["GET", "POST"])
@login_required(role="admin")
def users():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "create":
            username = request.form.get("username", "").strip()
            pw = request.form.get("password", "")
            role = request.form.get("role", "operator")
            if not username or len(pw) < 8 or role not in ROLES:
                flash("Username required, password at least 8 characters.", "error")
            else:
                try:
                    db().execute(
                        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?,?,?,?)",
                        (username, generate_password_hash(pw), role, now()))
                    db().commit()
                    audit(f"[webadmin] created user {username} ({role})")
                    flash(f"Created {username}.", "ok")
                except sqlite3.IntegrityError:
                    flash("That username already exists.", "error")
        elif action == "delete":
            uid = int(request.form.get("uid", 0))
            if uid == g.user["id"]:
                flash("You can't delete yourself.", "error")
            else:
                row = db().execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
                if row:
                    db().execute("DELETE FROM users WHERE id=?", (uid,))
                    db().commit()
                    audit(f"[webadmin] deleted user {row['username']}")
                    flash(f"Deleted {row['username']}.", "ok")
        elif action == "reset":
            uid = int(request.form.get("uid", 0))
            pw = request.form.get("password", "")
            if len(pw) < 8:
                flash("Password must be at least 8 characters.", "error")
            else:
                db().execute("UPDATE users SET password_hash=? WHERE id=?",
                             (generate_password_hash(pw), uid))
                db().commit()
                audit(f"[webadmin] reset password for user id {uid}")
                flash("Password changed.", "ok")
        return redirect(url_for("users"))
    rows = db().execute("SELECT id, username, role, created_at FROM users ORDER BY username").fetchall()
    return render_template("users.html", rows=rows, roles=ROLES)


@app.route("/account", methods=["GET", "POST"])
@login_required()
def account():
    if request.method == "POST":
        if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
            flash("Current password is wrong.", "error")
        elif len(request.form.get("new", "")) < 8:
            flash("New password must be at least 8 characters.", "error")
        else:
            db().execute("UPDATE users SET password_hash=? WHERE id=?",
                         (generate_password_hash(request.form["new"]), g.user["id"]))
            db().commit()
            flash("Password changed.", "ok")
        return redirect(url_for("account"))
    return render_template("account.html")


@app.route("/log")
@login_required()
def log():
    rows = db().execute("SELECT * FROM audit ORDER BY id DESC LIMIT 200").fetchall()
    return render_template("log.html", rows=rows)


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=False)
