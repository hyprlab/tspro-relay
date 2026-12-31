# SPDX-License-Identifier: AGPL-3.0-or-later
"""TS Pro Relay — outbound email relay for Trusted Servants Pro (with admin UI).

A small Flask app that lets the main TSP portal send mail on hosts that
block outbound SMTP ports (25/465/587) — e.g. DigitalOcean. The portal
POSTs each message as JSON to ``/api/send`` over HTTPS (Bearer-auth);
the relay, running somewhere with SMTP egress, delivers it.

This module serves BOTH:
  * the JSON send API (``/api/send``, Bearer-authenticated) + ``/healthz``
  * a session-authenticated admin UI so an operator can configure the
    SMTP server, manage the shared API key, and watch a live transaction
    log — without ever editing env vars or JSON by hand.

All configuration + the transaction log live in a SQLite DB on the
``/data`` volume. SMTP password and API key are encrypted at rest with
AES-256-GCM (key derived from ``RELAY_SECRET_KEY``).
"""
import base64
import functools
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import smtplib
import sqlite3
import ssl
import sys
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from urllib.parse import urlsplit

import click
from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash

import totp

logging.basicConfig(
    level=os.environ.get("RELAY_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("tsp-relay")

__version__ = "2.3.0"

DATA_DIR = os.environ.get("RELAY_DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "relay.db")
SECURITY_CHOICES = ("none", "starttls", "ssl")
LOG_KEEP = 2000          # rows retained; older transactions are pruned
LOG_PAGE = 200           # rows shown on the log page
LOG_STATUSES = ("sent", "failed", "unauthorized", "rate_limited")
SOURCE_URL = "https://github.com/hyprlab/tspro-relay"
MAX_RECIPIENTS = 100     # per message — bounds spam amplification if the key leaks
ERROR_CLIP = 300         # max chars of error detail stored in txn_log

# Rate limits (per client IP, sliding window).
LOGIN_MAX_FAILURES = 5   # failed logins allowed per LOGIN_WINDOW_S
LOGIN_WINDOW_S = 60
# Wrong two-factor codes, per account as well: six digits can be guessed, and
# X-Forwarded-For lets a client look like many (see _client_ip).
MFA_MAX_FAILURES = 10
MFA_WINDOW_S = 15 * 60
MFA_ISSUER = "TS Pro Relay"
# How long the step between the password and the code is good for: enough to
# fetch a phone, too short for someone else to finish it later.
MFA_PENDING_S = 600
SEND_PER_HOUR = int(os.environ.get("RELAY_SEND_PER_HOUR", "60") or 0)  # 0 disables

app = Flask(__name__)


# --------------------------------------------------------------------------
# Secrets / crypto
# --------------------------------------------------------------------------
def _load_secret():
    key = os.environ.get("RELAY_SECRET_KEY", "").strip()
    if not key or key == "dev-insecure-change-me":
        log.critical(
            "RELAY_SECRET_KEY is not set. It signs sessions and encrypts "
            "stored secrets — refusing to start without one. Generate one "
            "with: python -c \"import secrets; print(secrets.token_urlsafe(48))\"")
        # 3 == gunicorn's WORKER_BOOT_ERROR: makes the master shut down
        # instead of respawning the doomed worker forever.
        sys.exit(3)
    if len(key) < 32:
        log.warning("RELAY_SECRET_KEY is shorter than 32 characters — "
                    "use a longer random value")
    return key


_SECRET = _load_secret()
_KDF_SALT = b"tsp-relay-hkdf-v1"


def _derive_key(info):
    return HKDF(algorithm=hashes.SHA256(), length=32,
                salt=_KDF_SALT, info=info).derive(_SECRET.encode())


class _Sha512Sessions(SecureCookieSessionInterface):
    """Flask's cookie sessions, signed with HMAC-SHA512 in place of its
    default HMAC-SHA1. Sessions signed before 1.0 stop verifying, so the
    admin signs in once more."""
    digest_method = staticmethod(hashlib.sha512)


app.session_interface = _Sha512Sessions()
app.secret_key = _derive_key(b"relay-session")
app.config.update(
    # Named after the secret key, so each install has its own. Browsers share
    # cookies between the ports of one host: under Flask's default name, any
    # other app at the same address signed this one out when it set its own.
    SESSION_COOKIE_NAME="tspr_session_"
    + hashlib.blake2b(_SECRET.encode(), digest_size=4).hexdigest(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # HTTPS is expected in production (behind a reverse proxy). Allow plain
    # HTTP only when explicitly opted in for local testing.
    SESSION_COOKIE_SECURE=os.environ.get("RELAY_INSECURE_COOKIES", "").lower()
    not in ("1", "true", "yes"),
    # Hard ceiling; /api/send additionally enforces a dynamic cap derived
    # from the configured max attachment size before reading the body.
    MAX_CONTENT_LENGTH=64 * 1024 * 1024,
)

# Stored secrets (the SMTP password, the API key, the Turnstile secret) are
# AES-256-GCM under a key derived from RELAY_SECRET_KEY with HKDF-SHA512. A
# stored value is 'TSPS2:' + base64url(nonce (12) || ciphertext || tag (16)).
_SECRET_PREFIX = "TSPS2:"
_NONCE_LEN = 12
_AEAD = AESGCM(HKDF(algorithm=hashes.SHA512(), length=32, salt=_KDF_SALT,
                    info=b"relay stored secrets v2 aes-256-gcm").derive(_SECRET.encode()))
# Before 1.0 they were Fernet tokens (AES-128-CBC with HMAC-SHA256). Kept
# only so init_db() can re-encrypt values stored by earlier releases:
# 0.2.x (HKDF-derived Fernet key) and pre-0.2.0 (unsalted SHA-256 of the
# seed).
_FERNET = Fernet(base64.urlsafe_b64encode(_derive_key(b"relay-fernet")))
_LEGACY_FERNET = Fernet(base64.urlsafe_b64encode(hashlib.sha256(_SECRET.encode()).digest()))


def encrypt(value):
    if not value:
        return None
    nonce = os.urandom(_NONCE_LEN)
    sealed = _AEAD.encrypt(nonce, value.encode(), _SECRET_PREFIX.encode())
    return _SECRET_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode()


def decrypt(token):
    if not token:
        return ""
    try:
        if token.startswith(_SECRET_PREFIX):
            blob = base64.urlsafe_b64decode(token[len(_SECRET_PREFIX):])
            return _AEAD.decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:],
                                 _SECRET_PREFIX.encode()).decode()
        # A value from before 1.0 that init_db() has not rewritten yet.
        return _FERNET.decrypt(token.encode()).decode()
    except (InvalidToken, InvalidTag, ValueError, TypeError):
        log.warning("decrypt failed — RELAY_SECRET_KEY may have changed; "
                    "re-enter the affected value")
        return ""


def _clip(text, n=ERROR_CLIP):
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        os.makedirs(DATA_DIR, exist_ok=True)
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
    return g.db


@app.teardown_appcontext
def _close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            smtp_host TEXT, smtp_port INTEGER,
            smtp_security TEXT NOT NULL DEFAULT 'starttls',
            smtp_username TEXT, smtp_password_enc TEXT,
            default_from TEXT, from_name TEXT,
            allowed_from TEXT,
            max_attach_mb INTEGER NOT NULL DEFAULT 25,
            api_key_enc TEXT,
            turnstile_enabled INTEGER NOT NULL DEFAULT 0,
            turnstile_site_key TEXT,
            turnstile_secret_enc TEXT
        );
        CREATE TABLE IF NOT EXISTS admin (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            username TEXT NOT NULL, password_hash TEXT NOT NULL,
            must_change_password INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS txn_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            status TEXT NOT NULL,
            from_email TEXT, to_csv TEXT, subject TEXT,
            recipients INTEGER NOT NULL DEFAULT 0,
            attachments INTEGER NOT NULL DEFAULT 0,
            error TEXT, source_ip TEXT
        );
        CREATE TABLE IF NOT EXISTS rate_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL, key TEXT NOT NULL, ts REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_rate_events ON rate_events (scope, key, ts);
        -- Every account is an admin; one is the owner, which can't be
        -- deleted. AUTOINCREMENT so a deleted account's id is never handed
        -- to a new one. session_key is in each signed-in session and
        -- changes with the password, which signs that account out elsewhere.
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            is_owner INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            session_key TEXT NOT NULL,
            photo_tag TEXT,
            mfa_required INTEGER NOT NULL DEFAULT 0,
            mfa_secret_enc TEXT,
            mfa_recovery_json TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_one_owner ON users (is_owner) WHERE is_owner = 1;
        -- Apart from users, whose rows are read on every page. photo_tag
        -- there says whether there is one, and changes with it.
        CREATE TABLE IF NOT EXISTS user_photos (
            user_id INTEGER PRIMARY KEY, jpeg BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL, username TEXT, action TEXT NOT NULL,
            source_ip TEXT
        );
        """
    )
    # Additive migration for DBs created before a column existed (the
    # /data volume persists across upgrades, so CREATE TABLE IF NOT
    # EXISTS won't backfill new columns). Mirrors the main app's
    # PRAGMA-driven ALTER TABLE pattern.
    for table, col, ddl in (
        ("settings", "turnstile_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("settings", "turnstile_site_key", "TEXT"),
        ("settings", "turnstile_secret_enc", "TEXT"),
        ("users", "photo_tag", "TEXT"),
        ("users", "mfa_required", "INTEGER NOT NULL DEFAULT 0"),
        ("users", "mfa_secret_enc", "TEXT"),
        ("users", "mfa_recovery_json", "TEXT"),
    ):
        if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            try:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            except sqlite3.OperationalError as e:
                # init_db() runs at import time in every gunicorn worker,
                # so two workers can race on the same ALTER. The loser
                # sees "duplicate column name" — tolerate it.
                if "duplicate column name" not in str(e).lower():
                    raise
    have_admin = {r[1] for r in con.execute("PRAGMA table_info(admin)")}
    if "must_change_password" not in have_admin:
        try:
            con.execute("ALTER TABLE admin ADD COLUMN "
                        "must_change_password INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                raise
        else:
            # Existing install still on the seeded default password —
            # force a change on next login.
            row = con.execute("SELECT password_hash FROM admin WHERE id=1").fetchone()
            if row and check_password_hash(row[0], "admin"):
                con.execute("UPDATE admin SET must_change_password=1 WHERE id=1")
    # Seed the settings singleton. OR IGNORE: two workers can race on
    # first boot — the loser's insert is a no-op.
    if not con.execute("SELECT 1 FROM settings WHERE id=1").fetchone():
        con.execute(
            "INSERT OR IGNORE INTO settings "
            "(id, smtp_port, smtp_security, max_attach_mb, api_key_enc) "
            "VALUES (1, ?, ?, ?, ?)",
            (587, "starttls", 25, encrypt(secrets.token_urlsafe(36))),
        )
    _reencrypt_legacy_secrets(con)
    # Seed the admin from env (first boot only). A new install's owner must
    # have two-factor; an account from an earlier release is left as it is.
    seeded = 0
    if not con.execute("SELECT 1 FROM admin WHERE id=1").fetchone():
        user = (os.environ.get("RELAY_ADMIN_USER", "").strip() or "admin")
        pw = (os.environ.get("RELAY_ADMIN_PASSWORD", "").strip() or "admin")
        must_change = 1 if pw == "admin" else 0
        if must_change:
            log.warning("RELAY_ADMIN_PASSWORD is not set — seeding a locked "
                        "admin/admin account; the UI will force a password "
                        "change at first login")
        seeded = con.execute(
            "INSERT OR IGNORE INTO admin "
            "(id, username, password_hash, must_change_password) "
            "VALUES (1, ?, ?, ?)",
            (user, generate_password_hash(pw), must_change)).rowcount
    # Up to 1.0 the single account lived in `admin`, which allows one row.
    # It becomes the owner in `users`, once: a single INSERT ... SELECT, so
    # two workers booting together can't both copy it.
    con.execute(
        "INSERT OR IGNORE INTO users (id, username, password_hash, "
        "must_change_password, is_owner, created_at, session_key, mfa_required) "
        "SELECT id, username, password_hash, must_change_password, 1, ?, ?, ? "
        "FROM admin WHERE id=1 AND NOT EXISTS (SELECT 1 FROM users)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),
         secrets.token_urlsafe(24), seeded))
    con.commit()
    con.close()


PRE_UPGRADE_COPY = "relay-before-1.0.db"


def _claim(partial) -> bool:
    """Create ``partial`` exclusively, so that of the workers booting at the
    same moment only one makes the copy. A partial older than five minutes
    was left by a boot that died mid-copy and is replaced."""
    for _ in range(2):
        try:
            os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(partial) < 300:
                    return False
                os.unlink(partial)
            except OSError:
                return False
    return False


def _copy_before_upgrade():
    """Copy the database, once, before any stored secret is rewritten: an
    older release cannot read the new format, so the copy is the way back.
    True when the copy exists afterwards; False when it could not be made,
    or the other worker is making it right now (that worker does the
    rewrite)."""
    target = os.path.join(DATA_DIR, PRE_UPGRADE_COPY)
    partial = target + ".partial"
    if os.path.exists(target):
        return True
    if not _claim(partial):
        return False
    src = dst = None
    try:
        if os.path.exists(target):  # finished by the other worker since the check above
            return True
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(partial)
        src.backup(dst)
        dst.close()
        dst = None
        os.replace(partial, target)
        log.info("wrote %s before re-encrypting stored secrets", target)
        return True
    except (sqlite3.Error, OSError) as e:
        log.error("could not copy the database before re-encrypting stored "
                  "secrets: %s", e)
        return False
    finally:
        for c in (dst, src):
            if c is not None:
                c.close()
        try:
            os.unlink(partial)
        except OSError:
            pass


def _reencrypt_legacy_secrets(con):
    """One-shot migration: values stored by a release before 1.0 (Fernet,
    under the HKDF-derived key of 0.2.x or the raw SHA-256 key before that)
    are decrypted and stored again as AES-256-GCM. Values that decrypt with
    neither (RELAY_SECRET_KEY rotated) are left alone; decrypt() warns at
    use time and the operator re-enters them in the UI. The database is
    copied first; without the copy nothing is rewritten."""
    row = con.execute("SELECT smtp_password_enc, api_key_enc, turnstile_secret_enc "
                      "FROM settings WHERE id=1").fetchone()
    if not row:
        return
    cols = ("smtp_password_enc", "api_key_enc", "turnstile_secret_enc")
    legacy = [(col, row[i]) for i, col in enumerate(cols)
              if row[i] and not row[i].startswith(_SECRET_PREFIX)]
    if not legacy or not _copy_before_upgrade():
        return
    for col, tok in legacy:
        val = None
        for old in (_FERNET, _LEGACY_FERNET):
            try:
                val = old.decrypt(tok.encode()).decode()
                break
            except (InvalidToken, ValueError):
                continue
        if val is None:
            continue
        # Only if the value is still the one read: the other worker, which
        # boots at the same moment, may have rewritten it already.
        con.execute(f"UPDATE settings SET {col}=? WHERE id=1 AND {col}=?",
                    (encrypt(val), tok))
        log.info("re-encrypted %s with AES-256-GCM", col)


def get_settings():
    return get_db().execute("SELECT * FROM settings WHERE id=1").fetchone()


def session_user(uid, key):
    """The account a session names, or None when the session names none, the
    account was deleted, or its password has changed since."""
    if not uid or not key:
        return None
    row = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return row if row and hmac.compare_digest(key, row["session_key"]) else None


def current_user():
    """The signed-in account, or None."""
    if "user" not in g:
        g.user = session_user(session.get("uid"), session.get("sk"))
    return g.user


def list_users():
    return get_db().execute(
        "SELECT * FROM users ORDER BY is_owner DESC, username COLLATE NOCASE").fetchall()


def _sync_legacy_admin(db):
    """Keep the old single-row `admin` table holding the owner's
    credentials, so going back to a release before multiple users signs in
    as the owner rather than with a password that has since changed."""
    o = db.execute("SELECT username, password_hash FROM users WHERE is_owner=1").fetchone()
    if o:
        db.execute("UPDATE admin SET username=?, password_hash=?, "
                   "must_change_password=0 WHERE id=1", (o[0], o[1]))


# Compared against when a username doesn't exist, so a wrong username takes
# as long as a wrong password and the timing doesn't say which it was.
_DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(16))
USERNAME_MAX = 64


def add_log(status, from_email="", to_csv="", subject="", recipients=0,
            attachments=0, error="", source_ip=""):
    db = get_db()
    db.execute(
        "INSERT INTO txn_log (ts, status, from_email, to_csv, subject, "
        "recipients, attachments, error, source_ip) VALUES (?,?,?,?,?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), status,
         from_email, to_csv, subject, recipients, attachments, error, source_ip),
    )
    # Prune so the table can't grow unbounded.
    db.execute(
        "DELETE FROM txn_log WHERE id NOT IN "
        "(SELECT id FROM txn_log ORDER BY id DESC LIMIT ?)", (LOG_KEEP,))
    db.commit()


def audit(action):
    """Record who changed what (settings, credentials, log clears)."""
    a = current_user()
    db = get_db()
    db.execute(
        "INSERT INTO settings_audit (ts, username, action, source_ip) VALUES (?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),
         a["username"] if a else None, action, _client_ip()))
    db.commit()


# --------------------------------------------------------------------------
# Rate limiting (sliding window, shared across workers via SQLite)
# --------------------------------------------------------------------------
def rate_count(scope, key, window_s):
    """Prune events older than the window, return how many remain for key."""
    db = get_db()
    now = time.time()
    db.execute("DELETE FROM rate_events WHERE scope=? AND ts<?", (scope, now - window_s))
    return db.execute(
        "SELECT COUNT(*) FROM rate_events WHERE scope=? AND key=?",
        (scope, key)).fetchone()[0]


def rate_record(scope, key):
    db = get_db()
    db.execute("INSERT INTO rate_events (scope, key, ts) VALUES (?,?,?)",
               (scope, key, time.time()))
    db.commit()


def rate_clear(scope, key):
    db = get_db()
    db.execute("DELETE FROM rate_events WHERE scope=? AND key=?", (scope, key))
    db.commit()


# --------------------------------------------------------------------------
# Auth helpers
# --------------------------------------------------------------------------
def login_required(view):
    @functools.wraps(view)
    def wrapped(*a, **kw):
        if not current_user():
            session.clear()
            if from_script():
                return refuse("You are signed out. Reload the page to sign in.", 401)
            return redirect(url_for("login", next=request.path))
        return view(*a, **kw)
    return wrapped


def from_script():
    """Whether account.js sent this request, which takes JSON answers."""
    return "X-CSRF-Token" in request.headers


def refuse(error, code=400):
    return jsonify(ok=False, error=error), code


def csrf_token():
    tok = session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["csrf"] = tok
    return tok


class StaleForm(Exception):
    """A form whose CSRF token doesn't match the session: usually a page
    left open while the session changed (signed in again in another tab,
    signed out, or the relay restarted with a new secret)."""


def check_csrf():
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
        raise StaleForm()


@app.errorhandler(StaleForm)
def _stale_form(_e):
    # Nothing is changed; the operator gets the page again with a fresh
    # token instead of a bare 400.
    if from_script():
        return refuse("This page is out of date. Reload it and try again.")
    flash("That page was out of date, so nothing was changed. Please try again.",
          "warning")
    if current_user():
        return redirect(url_for("logs")), 303
    return redirect(url_for("login")), 303


def static_url(filename):
    """Like url_for('static', ...) but appends a cache-busting ``?v=``
    derived from the file's modification time. When a CSS/JS/image file
    changes, its mtime changes, the URL changes, and the browser fetches
    the new copy — so edits show up on a normal refresh without a hard
    reload. Falls back to the plain URL if the file can't be stat'd, so a
    missing/renamed asset never 500s the page."""
    url = url_for("static", filename=filename)
    try:
        ver = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        return f"{url}?v={ver}"
    except OSError:
        return url


@app.context_processor
def _inject():
    return {"csrf_token": csrf_token, "client_ip": _client_ip,
            "static_url": static_url, "photo_url": photo_url,
            "mfa_state": mfa_state, "recovery_codes_left": recovery_codes_left,
            "app_version": __version__}


def photo_url(user):
    """A new photo has a new tag, so browsers can keep each one for good."""
    return url_for("photo", uid=user["id"], v=user["photo_tag"])


def _parse_trusted_proxies():
    nets = []
    for part in os.environ.get("RELAY_TRUSTED_PROXIES", "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("ignoring invalid RELAY_TRUSTED_PROXIES entry: %r", part)
    return nets


_TRUSTED_PROXIES = _parse_trusted_proxies()


def _client_ip():
    # By default X-Forwarded-For is honoured as-is (single reverse-proxy
    # hop — the expected production topology). Setting
    # RELAY_TRUSTED_PROXIES (comma-separated IPs/CIDRs) restricts the
    # header to requests that actually arrive from those proxies, which
    # makes the logged source_ip spoof-proof.
    remote = request.remote_addr or "?"
    fwd = request.headers.get("X-Forwarded-For", "")
    if not fwd:
        return remote
    if not _TRUSTED_PROXIES:
        return fwd.split(",")[0].strip() or remote
    try:
        trusted = any(ipaddress.ip_address(remote) in net
                      for net in _TRUSTED_PROXIES)
    except ValueError:
        trusted = False
    if trusted:
        # Rightmost entry = the one appended by our own proxy hop;
        # anything left of it is client-supplied and untrustworthy.
        return fwd.split(",")[-1].strip() or remote
    return remote


def turnstile_active(s):
    """True when the login challenge is fully configured + enabled."""
    return bool(s and s["turnstile_enabled"] and s["turnstile_site_key"]
                and s["turnstile_secret_enc"])


def verify_turnstile(s, token):
    """Validate a Cloudflare Turnstile token against the siteverify API.

    Uses only the stdlib (urllib) so the relay keeps a tiny dependency
    footprint. Returns True on success. Fails closed on any error
    (network, malformed response) so a broken challenge can't be used
    to bypass the gate — except that callers only invoke this when the
    challenge is active in the first place."""
    import urllib.parse
    import urllib.request
    if not token:
        return False
    secret = decrypt(s["turnstile_secret_enc"])
    if not secret:
        return False
    data = urllib.parse.urlencode({
        "secret": secret,
        "response": token,
        "remoteip": _client_ip(),
    }).encode()
    try:
        req = urllib.request.Request(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify", data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
        if not body.get("success"):
            return False
        # The token must have been solved on THIS site, not harvested from
        # a widget embedded elsewhere with the same site key.
        solved_on = (body.get("hostname") or "").lower()
        expected = (request.host or "").split(":")[0].lower()
        if solved_on and expected and solved_on != expected:
            log.warning("turnstile hostname mismatch: token solved on %r, "
                        "expected %r", solved_on, expected)
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("turnstile verify failed: %s", e)
        return False


# --------------------------------------------------------------------------
# Request/response hooks
# --------------------------------------------------------------------------
@app.before_request
def _force_password_change():
    """While an account still has a temporary password (the seeded default,
    or one another admin set when adding it), it can only reach Settings
    (to change it) and sign out. API endpoints are unaffected (no session)."""
    if not session.get("uid"):
        return None
    if request.endpoint in (None, "static", "settings", "logout", "photo"):
        return None
    a = current_user()
    if a and a["must_change_password"]:
        if from_script():
            return refuse("Change your temporary password first.", 403)
        flash("Change your temporary password before continuing.", "danger")
        return redirect(url_for("settings"))
    return None


@app.after_request
def _security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    csp = ("default-src 'self'; script-src 'self'; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
           "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    if request.endpoint == "login" and turnstile_active(get_settings()):
        csp = (csp.replace("script-src 'self'",
                           "script-src 'self' https://challenges.cloudflare.com")
               + "; frame-src https://challenges.cloudflare.com")
    resp.headers["Content-Security-Policy"] = csp
    if (request.endpoint or "").startswith("mfa_"):
        resp.headers["Cache-Control"] = "no-store"  # secrets and recovery codes
    return resp


# --------------------------------------------------------------------------
# Send core (shared by /api/send and the UI "send test")
# --------------------------------------------------------------------------
def _from_allowed(from_email, allowed_csv):
    allowed = [a.strip().lower() for a in (allowed_csv or "").split(",") if a.strip()]
    if not allowed:
        return True
    addr = (parseaddr(from_email)[1] or "").lower()
    if not addr:
        return False
    return addr in allowed or addr.rsplit("@", 1)[-1] in allowed


def _recipients(value):
    items = value if isinstance(value, list) else str(value or "").replace(";", ",").split(",")
    return [r.strip() for r in items if r and r.strip()]


def _decoded(items, budget):
    """The files of a payload list as (item, MIME type, bytes), and the bytes
    left of ``budget``. Raises ValueError with the message for the caller."""
    files = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("content_b64"):
            continue
        # Reject on the encoded length first so an oversized file is never
        # decoded into memory (b64 inflates ~4/3 over the raw).
        if (len(item["content_b64"]) * 3) // 4 - 3 > budget:
            raise ValueError("Attachments exceed the relay size limit")
        try:
            blob = base64.b64decode(item["content_b64"])
        except (ValueError, TypeError):
            raise ValueError("An attachment was not valid base64") from None
        budget -= len(blob)
        if budget < 0:
            raise ValueError("Attachments exceed the relay size limit")
        mime = item.get("mime_type") or ""
        files.append((item, mime if "/" in mime else "application/octet-stream", blob))
    return files, budget


def _add_html(msg, html, images, from_email):
    """Add the HTML part. Each image it names by ``src`` goes inside the
    message, so it shows without being loaded from the web."""
    domain = (parseaddr(from_email)[1] or "").rpartition("@")[2] or "localhost"
    inside = []
    for item, mime, blob in images:
        named = f'src="{item.get("src")}"'
        if item.get("src") and mime.startswith("image/") and named in html:
            cid = make_msgid(domain=domain)
            html = html.replace(named, f'src="cid:{cid[1:-1]}"')
            inside.append((cid, item.get("filename") or "image", mime, blob))
    msg.add_alternative(html, subtype="html")
    part = msg.get_body(("html",))
    for cid, filename, mime, blob in inside:
        part.add_related(blob, maintype="image", subtype=mime.partition("/")[2] or "png",
                         cid=cid, filename=filename, disposition="inline")


def deliver(s, payload):
    """Deliver one message described by ``payload`` using settings row ``s``.

    Returns (ok: bool, error: str|None, meta: dict). ``meta`` carries the
    resolved from/to/subject/counts for logging."""
    from_email = (payload.get("from_email") or s["default_from"] or "").strip()
    from_name = payload.get("from_name") or s["from_name"] or ""
    recipients = _recipients(payload.get("to"))
    subject = payload.get("subject") or ""
    meta = {"from_email": from_email, "to_csv": ", ".join(recipients),
            "subject": subject, "recipients": len(recipients), "attachments": 0}

    if not s["smtp_host"]:
        return False, "Relay SMTP host is not configured", meta
    if not from_email:
        return False, "from_email is required", meta
    if not _from_allowed(from_email, s["allowed_from"]):
        return False, "from_email is not permitted by this relay", meta
    if not recipients:
        return False, "At least one recipient is required", meta
    if len(recipients) > MAX_RECIPIENTS:
        return False, f"Too many recipients (max {MAX_RECIPIENTS} per message)", meta

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = ", ".join(recipients)
    reply_to = (payload.get("reply_to") or "").strip()
    if reply_to:
        msg["Reply-To"] = formataddr((payload.get("reply_to_name") or "", reply_to))
    try:
        budget = int(s["max_attach_mb"] or 25) * 1024 * 1024
        images, budget = _decoded(payload.get("inline_images"), budget)
        files, _left = _decoded(payload.get("attachments"), budget)
    except ValueError as e:
        return False, str(e), meta

    msg.set_content(payload.get("text") or "")
    if payload.get("html"):
        _add_html(msg, payload["html"], images, from_email)
    for att, mime, blob in files:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(blob, maintype=maintype, subtype=subtype or "octet-stream",
                           filename=att.get("filename") or "attachment")
        meta["attachments"] += 1

    host = s["smtp_host"]
    security = (s["smtp_security"] or "starttls").lower()
    port = int(s["smtp_port"] or (465 if security == "ssl" else 587))
    username = s["smtp_username"]
    password = decrypt(s["smtp_password_enc"])
    try:
        if security == "ssl":
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=30, context=ctx) as srv:
                if username:
                    srv.login(username, password)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as srv:
                srv.ehlo()
                if security == "starttls":
                    srv.starttls(context=ssl.create_default_context())
                    srv.ehlo()
                if username:
                    srv.login(username, password)
                srv.send_message(msg)
    except Exception as e:  # noqa: BLE001
        # Full detail goes to the internal log only; a clipped copy lands
        # in meta for the admin-only transaction log. API callers get the
        # generic message (no upstream hostnames / server banner data).
        log.warning("smtp delivery failed (host=%s): %s", host, e)
        meta["detail"] = _clip(e)
        return False, "SMTP delivery failed", meta
    return True, None, meta


# --------------------------------------------------------------------------
# JSON API (consumed by the TSP app)
# --------------------------------------------------------------------------
def _authorized(s):
    api_key = decrypt(s["api_key_enc"])
    if not api_key:
        return False
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(auth[7:].strip(), api_key)


@app.get("/healthz")
def healthz():
    # Liveness only — configuration state is available to authenticated
    # callers via /api/health instead.
    return jsonify(ok=True)


@app.get("/api/health")
def api_health():
    """Authenticated health probe for the TSP app's relay connection
    test. Unlike ``/healthz`` (public, reachability only), this checks
    the Bearer API key — so the portal can confirm the key it holds
    actually matches this relay — and reports whether the relay's own
    SMTP delivery is configured (``configured``). Sends no mail."""
    s = get_settings()
    if not _authorized(s):
        return jsonify(ok=False, error="Unauthorized"), 401
    return jsonify(ok=True,
                   configured=bool(s and s["smtp_host"]),
                   smtp_host_set=bool(s and s["smtp_host"]),
                   version=__version__)


@app.post("/api/send")
def api_send():
    s = get_settings()
    ip = _client_ip()

    # Per-IP ceiling (checked before auth, so it also bounds API-key
    # guessing). Throttled requests still slide the window; only the
    # first throttled hit per window lands in the transaction log.
    if SEND_PER_HOUR:
        n = rate_count("api_send", ip, 3600)
        if n >= SEND_PER_HOUR:
            rate_record("api_send", ip)
            if n == SEND_PER_HOUR:
                add_log("rate_limited",
                        error=f"Send rate limit exceeded ({SEND_PER_HOUR}/hour per IP)",
                        source_ip=ip)
            return jsonify(ok=False, error="Rate limit exceeded — try again later"), 429
        rate_record("api_send", ip)

    if not _authorized(s):
        add_log("unauthorized", error="Bad or missing API key", source_ip=ip)
        return jsonify(ok=False, error="Unauthorized"), 401

    # Enforce the configured attachment budget before reading the body
    # (MAX_CONTENT_LENGTH is only a hard ceiling). ~4/3 covers the base64
    # inflation; 1 MB covers JSON framing and the message bodies.
    cap = int(s["max_attach_mb"] or 25) * 1024 * 1024 * 4 // 3 + 1024 * 1024
    if request.content_length and request.content_length > cap:
        add_log("failed", error="Request body exceeds the relay size limit",
                source_ip=ip)
        return jsonify(ok=False, error="Request body exceeds the relay size limit"), 413

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="Expected a JSON object body"), 400

    ok, err, meta = deliver(s, data)
    add_log("sent" if ok else "failed", from_email=meta["from_email"],
            to_csv=meta["to_csv"], subject=meta["subject"],
            recipients=meta["recipients"], attachments=meta["attachments"],
            error=meta.get("detail") or err or "", source_ip=ip)
    if ok:
        log.info("relayed to %d recipient(s) from %s", meta["recipients"], meta["from_email"])
        return jsonify(ok=True)
    code = 403 if "not permitted" in (err or "") else (
        413 if "size limit" in (err or "") else (
            500 if "not configured" in (err or "") else (
                400 if "required" in (err or "") or "base64" in (err or "")
                or "Too many recipients" in (err or "") else 502)))
    return jsonify(ok=False, error=err), code


# --------------------------------------------------------------------------
# Admin UI
# --------------------------------------------------------------------------
@app.get("/")
def index():
    return redirect(url_for("logs" if session.get("uid") else "login"))


def sign_in_wait(ip, uid=0):
    """The message for someone who has failed too often, or None."""
    if rate_count("login_fail", ip, LOGIN_WINDOW_S) >= LOGIN_MAX_FAILURES:
        return "Too many failed attempts. Wait a minute and try again."
    if uid and rate_count("mfa_fail", str(uid), MFA_WINDOW_S) >= MFA_MAX_FAILURES:
        return "Too many wrong codes. Wait 15 minutes and try again."
    return None


def sign_in_failed(ip):
    rate_record("login_fail", ip)
    if rate_count("login_fail", ip, LOGIN_WINDOW_S) >= LOGIN_MAX_FAILURES:
        add_log("rate_limited",
                error=f"Login throttled after {LOGIN_MAX_FAILURES} failures",
                source_ip=ip)


def begin_sign_in(user, nxt):
    """Where someone goes who has shown they have the password: into the
    relay, or to their second factor or its setup first. The failure count
    stays until then, so a stolen password can't clear it."""
    state = mfa_state(user)
    if state == "off":
        return finish_sign_in(user, nxt)
    session.clear()
    session["mfa"] = {"uid": user["id"], "sk": user["session_key"],
                      "ts": time.time(), "next": nxt}
    return redirect(url_for("mfa_challenge" if state == "on" else "mfa_setup"))


def finish_sign_in(user, nxt):
    """Start the real session, once every step is done."""
    session.clear()
    session["uid"] = user["id"]
    session["sk"] = user["session_key"]
    csrf_token()
    rate_clear("login_fail", _client_ip())
    rate_clear("mfa_fail", str(user["id"]))
    # Reject anything that isn't a local path: absolute URLs,
    # scheme-relative ("//evil.com"), or backslash tricks.
    nxt = nxt or url_for("logs")
    parts = urlsplit(nxt.replace("\\", "/"))
    if parts.scheme or parts.netloc or not nxt.startswith("/"):
        nxt = url_for("logs")
    return redirect(nxt)


@app.route("/login", methods=["GET", "POST"])
def login():
    s = get_settings()
    if request.method == "GET" and current_user():
        return redirect(url_for("logs"))
    if request.method == "POST":
        check_csrf()
        ip = _client_ip()
        wait = sign_in_wait(ip)
        if wait:
            flash(wait, "danger")
            return render_template("login.html", turnstile=turnstile_active(s),
                                   turnstile_site_key=s["turnstile_site_key"]), 429
        if turnstile_active(s) and not verify_turnstile(
                s, request.form.get("cf-turnstile-response", "")):
            flash("The bot challenge failed. Please try again.", "danger")
            return render_template("login.html", turnstile=turnstile_active(s),
                                   turnstile_site_key=s["turnstile_site_key"])
        u = (request.form.get("username") or "").strip()
        p = request.form.get("password") or ""
        a = get_db().execute("SELECT * FROM users WHERE username=?", (u,)).fetchone() \
            if u else None
        ok = check_password_hash(a["password_hash"] if a else _DUMMY_HASH, p)
        if a and ok:
            return begin_sign_in(a, request.args.get("next"))
        sign_in_failed(ip)
        flash("Incorrect username or password.", "danger")
    return render_template("login.html", turnstile=turnstile_active(s),
                           turnstile_site_key=s["turnstile_site_key"] if s else None)


@app.post("/logout")
def logout():
    # Signing out always works, even from a page that has gone stale: the
    # worst a forged sign-out can do is sign someone out.
    session.clear()
    return redirect(url_for("login"))


# --------------------------------------------------------------------------
# Two-factor sign-in, as in TS Pro: a code from an authenticator app after the
# password. The secret is stored encrypted, the recovery codes as SHA-256
# hashes. Every user is an admin, so whoever has it can't turn it off; another
# user, or `flask mfa-reset`, resets it. The endpoints are named mfa_*, which
# keeps their answers out of caches (_security_headers).
# --------------------------------------------------------------------------
_WRONG_CODE = "That code didn't match. Check the app and try again."


def mfa_state(user):
    """``on``, ``pending`` (required but not set up yet) or ``off``."""
    if user["mfa_secret_enc"]:
        return "on"
    return "pending" if user["mfa_required"] else "off"


def recovery_codes_left(user):
    return len(json.loads(user["mfa_recovery_json"] or "[]"))


def _new_recovery_codes():
    """Fresh codes, to be shown once, and what is stored of them."""
    codes = totp.generate_recovery_codes()
    return codes, json.dumps(totp.hash_recovery_codes(codes))


def _enroll(user, secret):
    """Turn two-factor on and return the recovery codes, or None when another
    session has done so first."""
    codes, stored = _new_recovery_codes()
    db = get_db()
    done = db.execute(
        "UPDATE users SET mfa_required=1, mfa_secret_enc=?, mfa_recovery_json=? "
        "WHERE id=? AND mfa_secret_enc IS NULL",
        (encrypt(secret), stored, user["id"])).rowcount
    db.commit()
    if not done:
        return None
    session.pop("mfa_secret", None)
    audit(f"two-factor set up: {user['username']}")
    return codes


def _reset_mfa(uid):
    """Forget the secret and the codes. It is set up again at the next
    sign-in."""
    get_db().execute("UPDATE users SET mfa_required=1, mfa_secret_enc=NULL, "
                     "mfa_recovery_json=NULL WHERE id=?", (uid,))
    get_db().commit()


def _second_factor_ok(user, code):
    """Whether this is the app's current code or an unused recovery code,
    which it uses up."""
    if totp.verify(decrypt(user["mfa_secret_enc"]), code):
        return True
    stored = user["mfa_recovery_json"] or "[]"
    hashes, given = json.loads(stored), totp.hash_recovery_code(code)
    if given not in hashes:
        return False
    hashes.remove(given)
    # Only if the list is still the one read, so that of two sign-ins at the
    # same moment one gets the code.
    db = get_db()
    used = db.execute("UPDATE users SET mfa_recovery_json=? WHERE id=? AND mfa_recovery_json=?",
                      (json.dumps(hashes), user["id"], stored)).rowcount
    db.commit()
    if used:
        audit(f"recovery code used: {user['username']} ({len(hashes)} left)")
    return bool(used)


def _setup_secret(fresh=False):
    """The secret being set up in this session; a new one if there is none.
    It is encrypted, since Flask's session cookie is signed but readable."""
    secret = "" if fresh else decrypt(session.get("mfa_secret"))
    if not secret:
        secret = totp.generate_secret()
        session["mfa_secret"] = encrypt(secret)
    return secret


def _qr(user, secret):
    return totp.qr_data_uri(totp.provisioning_uri(secret, user["username"], MFA_ISSUER))


def _mid_sign_in():
    """(marker, user) for a sign-in whose password was right, or
    (None, None)."""
    marker = session.get("mfa")
    if not marker or time.time() - marker["ts"] > MFA_PENDING_S:
        return None, None
    user = session_user(marker["uid"], marker["sk"])
    return (marker, user) if user else (None, None)


def _sign_in_expired():
    session.clear()
    flash("Your sign-in timed out. Please sign in again.", "danger")
    return redirect(url_for("login"))


@app.route("/mfa", methods=["GET", "POST"])
def mfa_challenge():
    if current_user():
        return redirect(url_for("logs"))
    marker, user = _mid_sign_in()
    if not user or mfa_state(user) != "on":
        return _sign_in_expired()
    if request.method == "POST":
        check_csrf()
        ip = _client_ip()
        wait = sign_in_wait(ip, user["id"])
        if wait:
            flash(wait, "danger")
            return render_template("mfa_challenge.html"), 429
        if _second_factor_ok(user, request.form.get("code") or ""):
            return finish_sign_in(user, marker["next"])
        rate_record("mfa_fail", str(user["id"]))
        sign_in_failed(ip)
        flash("That code isn't right.", "danger")
    return render_template("mfa_challenge.html")


@app.route("/mfa-setup", methods=["GET", "POST"])
def mfa_setup():
    """Setting two-factor up while signing in, for an account that must have
    it and hasn't."""
    if current_user():
        return redirect(url_for("logs"))
    marker, user = _mid_sign_in()
    if not user:
        return _sign_in_expired()
    if request.method == "POST":
        check_csrf()
    # Only the session that set it up may go on without a code. For any other
    # that got as far as the password, the account now asks for one.
    if mfa_state(user) != "pending":
        if marker.get("enrolled") and request.method == "POST":
            return finish_sign_in(user, marker["next"])
        return begin_sign_in(user, marker["next"])
    secret = _setup_secret()
    if request.form.get("action") == "enroll":
        if totp.verify(secret, request.form.get("code") or ""):
            codes = _enroll(user, secret)
            if codes is None:
                return redirect(url_for("mfa_setup"))
            session["mfa"] = {**marker, "enrolled": True}
            return render_template("mfa_setup.html", recovery_codes=codes)
        flash(_WRONG_CODE, "danger")
    return render_template("mfa_setup.html", qr=_qr(user, secret), secret=secret)


# Settings > Two-factor, called by account.js.
@app.post("/account/mfa/begin")
@login_required
def mfa_begin():
    check_csrf()
    if mfa_state(current_user()) == "on":
        return refuse("Two-factor is already on. Reload the page.")
    secret = _setup_secret(fresh=True)
    return jsonify(ok=True, secret=secret, qr=_qr(current_user(), secret))


@app.post("/account/mfa/enable")
@login_required
def mfa_enable():
    """Confirm the secret with a code from the app, then turn two-factor on."""
    check_csrf()
    secret = decrypt(session.get("mfa_secret"))
    if not secret:
        return refuse("Setup expired. Reload the page and start again.")
    if not totp.verify(secret, request.form.get("code") or ""):
        return refuse(_WRONG_CODE)
    codes = _enroll(current_user(), secret)
    if codes is None:
        return refuse("Two-factor is already on. Reload the page.")
    return jsonify(ok=True, recovery_codes=codes)


@app.post("/account/mfa/recovery-codes")
@login_required
def mfa_new_codes():
    """A fresh set of recovery codes, replacing the old one."""
    check_csrf()
    a = current_user()
    if mfa_state(a) != "on":
        return refuse("Two-factor isn't on. Reload the page.")
    if not check_password_hash(a["password_hash"], request.form.get("password") or ""):
        return refuse("That password is incorrect.")
    codes, stored = _new_recovery_codes()
    get_db().execute("UPDATE users SET mfa_recovery_json=? WHERE id=?", (stored, a["id"]))
    get_db().commit()
    audit("recovery codes replaced")
    return jsonify(ok=True, recovery_codes=codes)


@app.cli.command("mfa-reset")
@click.argument("username")
def mfa_reset_command(username):
    """Reset an account's two-factor sign-in, for someone locked out."""
    row = get_db().execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        raise click.ClickException(f"No account named {username}.")
    _reset_mfa(row["id"])
    rate_clear("mfa_fail", str(row["id"]))
    click.echo(f"Two-factor reset for {username}. The next sign-in sets it up again.")


# Account, users, login protection and appearance live in a dialog over the
# signed-in pages. Each form names the section it belongs to, and a save
# comes back to that section. SMTP delivery, the API key and the test send
# have pages of their own, below.
SETTINGS_PANES = {"turnstile": "protection", "password": "account",
                  "user_add": "users", "user_delete": "users",
                  "owner_transfer": "users", "mfa_require": "users",
                  "mfa_reset": "users"}


def _ui_context():
    """What every signed-in page needs to draw the shell: the sidebar's
    status card and the Settings dialog."""
    s = get_settings()
    a = current_user()
    return {"s": s, "me": a, "users": list_users(), "api_key": decrypt(s["api_key_enc"]),
            "security_choices": SECURITY_CHOICES, "source_url": SOURCE_URL,
            "username_max": USERNAME_MAX,
            "locked": bool(a and a["must_change_password"])}


def _settings_return(pane):
    a = current_user()
    if a and a["must_change_password"]:
        return redirect(url_for("settings", _anchor="account"))
    return redirect(url_for("logs", _anchor=f"settings/{pane}"))


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    db = get_db()
    if request.method == "POST":
        check_csrf()
        action = request.form.get("action", "")

        if action == "password":
            a = current_user()
            cur = request.form.get("current_password") or ""
            new = request.form.get("new_password") or ""
            conf = request.form.get("confirm_password") or ""
            new_user = (request.form.get("username") or "").strip() or a["username"]
            taken = db.execute("SELECT 1 FROM users WHERE username=? AND id<>?",
                               (new_user, a["id"])).fetchone()
            if not check_password_hash(a["password_hash"], cur):
                flash("Current password is incorrect.", "danger")
            elif len(new_user) > USERNAME_MAX:
                flash(f"Usernames are at most {USERNAME_MAX} characters.", "danger")
            elif taken:
                flash(f"The username {new_user} is already in use.", "danger")
            elif len(new) < 8:
                flash("New password must be at least 8 characters.", "danger")
            elif new != conf:
                flash("New passwords do not match.", "danger")
            else:
                # A new session key signs this account out everywhere else;
                # this session takes the new key and stays signed in.
                key = secrets.token_urlsafe(24)
                db.execute("UPDATE users SET username=?, password_hash=?, "
                           "must_change_password=0, session_key=? WHERE id=?",
                           (new_user, generate_password_hash(new), key, a["id"]))
                _sync_legacy_admin(db)
                db.commit()
                session["sk"] = key
                g.pop("user", None)
                audit("own credentials updated")
                flash("Your credentials were updated.", "success")

        elif action == "user_add":
            name = (request.form.get("new_username") or "").strip()
            pw = request.form.get("new_user_password") or ""
            conf = request.form.get("new_user_confirm") or ""
            if not name:
                flash("Enter a username for the new user.", "danger")
            elif len(name) > USERNAME_MAX:
                flash(f"Usernames are at most {USERNAME_MAX} characters.", "danger")
            elif len(pw) < 8:
                flash("The password must be at least 8 characters.", "danger")
            elif pw != conf:
                flash("The passwords do not match.", "danger")
            else:
                try:
                    db.execute(
                        "INSERT INTO users (username, password_hash, must_change_password, "
                        "is_owner, created_at, session_key, mfa_required) "
                        "VALUES (?, ?, ?, 0, ?, ?, 1)",
                        (name, generate_password_hash(pw),
                         1 if request.form.get("must_change") == "1" else 0,
                         datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         secrets.token_urlsafe(24)))
                    db.commit()
                except sqlite3.IntegrityError:
                    flash(f"The username {name} is already in use.", "danger")
                else:
                    audit(f"user added: {name}")
                    flash(f"{name} can now sign in.", "success")

        elif action == "user_delete":
            me = current_user()
            row = db.execute("SELECT * FROM users WHERE id=?",
                             (request.form.get("user_id", type=int),)).fetchone()
            if not row:
                flash("That user no longer exists.", "danger")
            elif row["is_owner"]:
                flash("The owner's account can't be deleted. Transfer ownership first.",
                      "danger")
            elif row["id"] == me["id"]:
                flash("You can't delete your own account. Another admin can.", "danger")
            else:
                db.execute("DELETE FROM users WHERE id=? AND is_owner=0", (row["id"],))
                db.execute("DELETE FROM user_photos WHERE user_id=?", (row["id"],))
                db.commit()
                audit(f"user deleted: {row['username']}")
                flash(f"{row['username']} was deleted and signed out.", "success")

        elif action == "owner_transfer":
            me = current_user()
            row = db.execute("SELECT * FROM users WHERE id=?",
                             (request.form.get("user_id", type=int),)).fetchone()
            if not me["is_owner"]:
                flash("Only the owner can transfer ownership.", "danger")
            elif not row or row["id"] == me["id"]:
                flash("Choose another user to make the owner.", "danger")
            else:
                db.execute("UPDATE users SET is_owner=0 WHERE id=?", (me["id"],))
                db.execute("UPDATE users SET is_owner=1 WHERE id=?", (row["id"],))
                _sync_legacy_admin(db)
                db.commit()
                audit(f"ownership transferred to {row['username']}")
                flash(f"{row['username']} is now the owner.", "success")

        elif action in ("mfa_require", "mfa_reset"):
            row = db.execute("SELECT * FROM users WHERE id=?",
                             (request.form.get("user_id", type=int),)).fetchone()
            if not row:
                flash("That user no longer exists.", "danger")
            elif row["id"] == current_user()["id"]:
                # A session left open must not be enough to take it off.
                flash("Another user can reset your two-factor. You can't.", "danger")
            elif action == "mfa_reset":
                _reset_mfa(row["id"])
                rate_clear("mfa_fail", str(row["id"]))
                audit(f"two-factor reset: {row['username']}")
                flash(f"Two-factor was reset for {row['username']}.", "success")
            else:
                db.execute("UPDATE users SET mfa_required=1 WHERE id=?", (row["id"],))
                db.commit()
                audit(f"two-factor required: {row['username']}")
                flash(f"{row['username']} sets up two-factor at the next sign-in.", "success")

        elif action == "turnstile":
            site_key = (request.form.get("turnstile_site_key") or "").strip() or None
            db.execute("UPDATE settings SET turnstile_site_key=? WHERE id=1", (site_key,))
            new_secret = request.form.get("turnstile_secret") or ""
            if request.form.get("turnstile_secret_clear") == "1":
                db.execute("UPDATE settings SET turnstile_secret_enc=NULL WHERE id=1")
            elif new_secret.strip():
                db.execute("UPDATE settings SET turnstile_secret_enc=? WHERE id=1",
                           (encrypt(new_secret.strip()),))
            # Re-read so "enabled" can only stick when both keys are present.
            row = get_settings()
            wants = request.form.get("turnstile_enabled") == "1"
            enabled = 1 if (wants and row["turnstile_site_key"]
                            and row["turnstile_secret_enc"]) else 0
            db.execute("UPDATE settings SET turnstile_enabled=? WHERE id=1", (enabled,))
            db.commit()
            audit("turnstile settings updated")
            if wants and not enabled:
                flash("Enter both the site key and secret key to enable the challenge.",
                      "danger")
            else:
                flash("Login bot protection saved.", "success")

        return _settings_return(SETTINGS_PANES.get(action, "account"))

    ctx = _ui_context()
    if not ctx["locked"]:
        return redirect(url_for("logs", _anchor="settings"))
    # Until the seeded password is changed, Settings is the only page, and
    # the dialog opens on the account section with nothing behind it.
    return render_template("settings.html", **ctx)


# --------------------------------------------------------------------------
# Account photos
#
# The browser crops and scales the photo before sending it (account.js), so
# the relay needs no image library: it takes only a JPEG and reads its
# dimensions, which keeps out scripts (SVG) and pictures that are small to
# send but huge to draw.
# --------------------------------------------------------------------------
PHOTO_MAX_BYTES = 256 * 1024
PHOTO_MAX_SIDE = 512
# Tables (DHT, DAC, DQT, DRI), application data and comments.
_JPEG_SEGMENTS = {0xC4, 0xCC, 0xDB, 0xDD, *range(0xE0, 0xF0), 0xFE}


def jpeg_size(data):
    """A JPEG's (width, height) from its frame header; None for anything
    else, down to padding a browser would skip and so read a different header."""
    if not data.startswith(b"\xff\xd8"):
        return None
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        # SOF0 to SOF15, less the three of that range that aren't frames.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return (int.from_bytes(data[at + 7:at + 9], "big"),
                    int.from_bytes(data[at + 5:at + 7], "big"))
        # Only the segments that may stand before the frame, each with a length.
        if marker not in _JPEG_SEGMENTS:
            return None
        at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return None


def _set_photo_tag(tag):
    me = current_user()["id"]
    get_db().execute("UPDATE users SET photo_tag=? WHERE id=?", (tag, me))
    get_db().commit()
    g.pop("user", None)


@app.post("/account/photo")
@login_required
def photo_save():
    """The JPEG is the request's body."""
    check_csrf()
    data = request.stream.read(PHOTO_MAX_BYTES + 1)
    if len(data) > PHOTO_MAX_BYTES:
        return refuse("That photo is too large.", 413)
    size = jpeg_size(data)
    if not size or not all(0 < side <= PHOTO_MAX_SIDE for side in size):
        return refuse(f"The photo must be a JPEG of at most {PHOTO_MAX_SIDE} "
                      f"by {PHOTO_MAX_SIDE} pixels.")
    get_db().execute("INSERT OR REPLACE INTO user_photos (user_id, jpeg) VALUES (?, ?)",
                     (current_user()["id"], data))
    _set_photo_tag(hashlib.sha256(data).hexdigest()[:12])
    return jsonify(ok=True, url=photo_url(current_user()))


@app.post("/account/photo/delete")
@login_required
def photo_remove():
    check_csrf()
    get_db().execute("DELETE FROM user_photos WHERE user_id=?", (current_user()["id"],))
    _set_photo_tag(None)
    return jsonify(ok=True)


@app.get("/users/<int:uid>/photo")
@login_required
def photo(uid):
    row = get_db().execute("SELECT jpeg FROM user_photos WHERE user_id=?", (uid,)).fetchone()
    if not row:
        abort(404)
    resp = Response(row["jpeg"], mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


# --------------------------------------------------------------------------
# SMTP delivery, API key and Send a test: one page each in the sidebar
# --------------------------------------------------------------------------
@app.route("/smtp", methods=["GET", "POST"])
@login_required
def smtp():
    if request.method == "POST":
        check_csrf()
        db = get_db()
        try:
            port = int((request.form.get("smtp_port") or "").strip() or 0) or None
        except ValueError:
            flash("Port must be a number.", "danger")
            return redirect(url_for("smtp"))
        sec = (request.form.get("smtp_security") or "starttls").strip()
        sec = sec if sec in SECURITY_CHOICES else "starttls"
        try:
            max_mb = max(1, int((request.form.get("max_attach_mb") or "25").strip()))
        except ValueError:
            max_mb = 25
        fields = {
            "smtp_host": (request.form.get("smtp_host") or "").strip() or None,
            "smtp_port": port,
            "smtp_security": sec,
            "smtp_username": (request.form.get("smtp_username") or "").strip() or None,
            "default_from": (request.form.get("default_from") or "").strip() or None,
            "from_name": (request.form.get("from_name") or "").strip() or None,
            "allowed_from": (request.form.get("allowed_from") or "").strip() or None,
            "max_attach_mb": max_mb,
        }
        db.execute(
            "UPDATE settings SET smtp_host=:smtp_host, smtp_port=:smtp_port, "
            "smtp_security=:smtp_security, smtp_username=:smtp_username, "
            "default_from=:default_from, from_name=:from_name, "
            "allowed_from=:allowed_from, max_attach_mb=:max_attach_mb WHERE id=1", fields)
        new_pw = request.form.get("smtp_password") or ""
        if request.form.get("smtp_password_clear") == "1":
            db.execute("UPDATE settings SET smtp_password_enc=NULL WHERE id=1")
        elif new_pw:
            db.execute("UPDATE settings SET smtp_password_enc=? WHERE id=1", (encrypt(new_pw),))
        db.commit()
        audit("smtp settings updated")
        flash("SMTP settings saved.", "success")
        return redirect(url_for("smtp"))
    return render_template("smtp.html", **_ui_context())


@app.route("/api-key", methods=["GET", "POST"])
@login_required
def api_key():
    if request.method == "POST":
        check_csrf()
        db = get_db()
        db.execute("UPDATE settings SET api_key_enc=? WHERE id=1",
                   (encrypt(secrets.token_urlsafe(36)),))
        db.commit()
        audit("api key regenerated")
        flash("A new API key was generated. Update it in the TSP app.", "success")
        return redirect(url_for("api_key"))
    return render_template("api_key.html", **_ui_context())


@app.route("/test", methods=["GET", "POST"])
@login_required
def send_test():
    if request.method == "POST":
        check_csrf()
        s = get_settings()
        to = (request.form.get("test_to") or "").strip()
        if not to:
            flash("Enter a recipient for the test email.", "danger")
        else:
            ok, err, meta = deliver(s, {
                "to": [to],
                "subject": "TS Pro Relay test email",
                "text": "This is a test message from your TSP email relay. "
                        "If you received it, the relay is configured correctly.",
            })
            add_log("sent" if ok else "failed", from_email=meta["from_email"],
                    to_csv=meta["to_csv"], subject=meta["subject"],
                    recipients=meta["recipients"],
                    error=meta.get("detail") or err or "",
                    source_ip="(relay UI test)")
            # The operator sees the full SMTP detail here; API callers
            # only ever get the generic message.
            flash(f"Test email sent to {to}." if ok
                  else f"Test failed: {meta.get('detail') or err}",
                  "success" if ok else "danger")
        return redirect(url_for("send_test"))
    return render_template("send_test.html", **_ui_context())


@app.get("/logs")
@login_required
def logs():
    status = request.args.get("status", "")
    status = status if status in LOG_STATUSES else ""
    if status:
        rows = get_db().execute(
            "SELECT * FROM txn_log WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, LOG_PAGE)).fetchall()
    else:
        rows = get_db().execute(
            "SELECT * FROM txn_log ORDER BY id DESC LIMIT ?", (LOG_PAGE,)).fetchall()
    stats = get_db().execute(
        "SELECT "
        " COUNT(*) AS total, "
        " SUM(status='sent') AS sent, "
        " SUM(status='failed') AS failed, "
        " SUM(status='unauthorized') AS unauthorized, "
        " SUM(status='rate_limited') AS rate_limited "
        "FROM txn_log").fetchone()
    return render_template("logs.html", rows=rows, stats=stats, shown=len(rows),
                           page_size=LOG_PAGE, status=status, **_ui_context())


@app.post("/logs/clear")
@login_required
def logs_clear():
    check_csrf()
    get_db().execute("DELETE FROM txn_log")
    get_db().commit()
    audit("transaction log cleared")
    flash("Transaction log cleared.", "success")
    return redirect(url_for("logs"))


# Initialise the database at import time so it's ready under gunicorn.
init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
