"""Local console credentials, bounded login attempts and revocable sessions."""
import hashlib
import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

from werkzeug.security import check_password_hash, generate_password_hash

SESSION_SECONDS = 8 * 60 * 60
ATTEMPT_WINDOW = 60
ATTEMPT_LIMIT = 5


def new_connection(path):
    return sqlite3.connect(path, timeout=3)


def initialize(path, password):
    if len(password) < 12 or len(password) > 256:
        raise ValueError("관리자 암호는 12~256자여야 합니다.")
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with closing(new_connection(path)) as db, db:
            db.executescript("""
                CREATE TABLE administrator (hash TEXT NOT NULL, signing_key TEXT NOT NULL);
                CREATE TABLE attempts (at REAL NOT NULL);
                CREATE TABLE sessions (digest TEXT PRIMARY KEY, expires REAL NOT NULL);
            """)
            db.execute("INSERT INTO administrator VALUES (?, ?)", (
                generate_password_hash(password, method="pbkdf2:sha256:600000"), secrets.token_hex(32),
            ))
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def signing_key(path):
    if not Path(path).is_file():
        return None
    with closing(new_connection(path)) as db:
        row = db.execute("SELECT signing_key FROM administrator").fetchone()
    return row[0] if row else None


def session_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def login(path, password):
    now = time()
    with closing(new_connection(path)) as db:
        with db:
            db.execute("DELETE FROM attempts WHERE at <= ?", (now - ATTEMPT_WINDOW,))
            if db.execute("SELECT count(*) FROM attempts").fetchone()[0] >= ATTEMPT_LIMIT:
                return None, 429
            db.execute("INSERT INTO attempts VALUES (?)", (now,))
            stored = db.execute("SELECT hash FROM administrator").fetchone()
        if not stored or not check_password_hash(stored[0], password):
            return None, 401
        token = secrets.token_urlsafe(32)
        with db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            db.execute("DELETE FROM attempts")
            db.execute("INSERT INTO sessions VALUES (?, ?)", (session_digest(token), now + SESSION_SECONDS))
        return token, 200


def active(path, token):
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        return False
    with closing(new_connection(path)) as db:
        return db.execute("SELECT 1 FROM sessions WHERE digest = ? AND expires > ?",
                          (session_digest(token), time())).fetchone() is not None


def logout(path, token):
    with closing(new_connection(path)) as db, db:
        db.execute("DELETE FROM sessions WHERE digest = ?", (session_digest(token),))
