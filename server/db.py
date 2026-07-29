"""《吹响！小唢呐》数据库模块 — SQLite 零配置"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
import time
from pathlib import Path
from threading import Lock

DB_PATH = Path(__file__).resolve().parent / "suona.db"
_lock = Lock()


def _conn():
    c = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init():
    with _lock:
        c = _conn()
        c.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id            TEXT PRIMARY KEY,
                username      TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                nickname      TEXT NOT NULL,
                created_at    REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scores (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     TEXT NOT NULL REFERENCES users(id),
                cache_id    TEXT NOT NULL,
                song_title  TEXT NOT NULL DEFAULT '',
                score       INTEGER NOT NULL DEFAULT 0,
                max_combo   INTEGER NOT NULL DEFAULT 0,
                perfect     INTEGER NOT NULL DEFAULT 0,
                good        INTEGER NOT NULL DEFAULT 0,
                miss        INTEGER NOT NULL DEFAULT 0,
                grade       TEXT NOT NULL DEFAULT 'D',
                played_at   REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_scores_cache ON scores(cache_id, score DESC);
            CREATE INDEX IF NOT EXISTS idx_scores_user  ON scores(user_id, score DESC);
        """)
        cur_cols = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
        if "username" not in cur_cols:
            c.execute("DROP TABLE IF EXISTS users")
            c.executescript("""
                CREATE TABLE users (
                    id            TEXT PRIMARY KEY,
                    username      TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    nickname      TEXT NOT NULL,
                    created_at    REAL NOT NULL
                );
            """)
        c.commit()
        c.close()


def _hash_password(pwd, salt="suona_2026"):
    return hashlib.sha256((salt + pwd).encode()).hexdigest()


def _valid_username(u):
    return bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", u.strip()))


def _valid_password(p):
    return bool(re.fullmatch(r"\d{6}", p.strip()))


def signup(username, password):
    username = username.strip()
    password = password.strip()
    if not _valid_username(username):
        raise ValueError("用户名需 2-6 个中文字符")
    if not _valid_password(password):
        raise ValueError("密码需 6 位纯数字")
    with _lock:
        c = _conn()
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            c.close()
            raise ValueError("用户名已存在")
        uid = uuid.uuid4().hex[:16]
        pwd_hash = _hash_password(password)
        c.execute("""INSERT INTO users(id, username, password_hash, nickname, created_at)
                     VALUES(?,?,?,?,?)""",
                  (uid, username, pwd_hash, username, time.time()))
        c.commit()
        c.close()
        return {"user_id": uid, "username": username, "nickname": username}


def login(username, password):
    username = username.strip()
    password = password.strip()
    with _lock:
        c = _conn()
        row = c.execute("""SELECT id, username, password_hash, nickname
                           FROM users WHERE username=?""",
                        (username,)).fetchone()
        c.close()
    if not row:
        raise ValueError("用户名不存在")
    if row[2] != _hash_password(password):
        raise ValueError("密码错误")
    return {"user_id": row[0], "username": row[1], "nickname": row[3]}


def get_user(user_id):
    c = _conn()
    row = c.execute("""SELECT id, username, nickname, created_at
                       FROM users WHERE id=?""",
                    (user_id,)).fetchone()
    c.close()
    if not row:
        return None
    return {"user_id": row[0], "username": row[1], "nickname": row[2], "created_at": row[3]}


def submit_score(user_id, cache_id, song_title,
                 score, max_combo, perfect, good, miss, grade):
    with _lock:
        c = _conn()
        cur = c.execute("""
            INSERT INTO scores(user_id, cache_id, song_title,
               score, max_combo, perfect, good, miss, grade, played_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
        """, (user_id, cache_id, song_title, score, max_combo,
              perfect, good, miss, grade, time.time()))
        c.commit()
        sid = cur.lastrowid
        better = c.execute("""
            SELECT COUNT(*) FROM scores
            WHERE cache_id=? AND score > ?
        """, (cache_id, score)).fetchone()[0]
        c.close()
        return {"score_id": sid, "rank": better + 1}


def song_leaderboard(cache_id, limit=50):
    c = _conn()
    rows = c.execute("""
        SELECT u.nickname, s.score, s.max_combo, s.perfect, s.good,
               s.miss, s.grade, s.played_at
        FROM (
            SELECT user_id, MAX(score) AS max_score
            FROM scores WHERE cache_id = ?
            GROUP BY user_id
        ) best
        JOIN scores s ON s.user_id = best.user_id
            AND s.cache_id = ? AND s.score = best.max_score
        JOIN users u ON u.id = s.user_id
        ORDER BY s.score DESC
        LIMIT ?
    """, (cache_id, cache_id, limit)).fetchall()
    c.close()
    return [
        {"rank": i + 1, "nickname": r[0], "score": r[1], "max_combo": r[2],
         "perfect": r[3], "good": r[4], "miss": r[5], "grade": r[6],
         "played_at": r[7]}
        for i, r in enumerate(rows)
    ]


def global_leaderboard(limit=50):
    c = _conn()
    rows = c.execute("""
        SELECT u.nickname,
               SUM(s.max_score) AS total_score,
               COUNT(DISTINCT s.cache_id) AS song_count,
               MAX(s.best_grade) AS best_grade
        FROM (
            SELECT user_id, cache_id,
                   MAX(score) AS max_score,
                   (SELECT s2.grade FROM scores s2
                    WHERE s2.user_id = s1.user_id
                      AND s2.cache_id = s1.cache_id
                    ORDER BY s2.score DESC LIMIT 1) AS best_grade
            FROM scores s1
            GROUP BY user_id, cache_id
        ) s
        JOIN users u ON u.id = s.user_id
        GROUP BY s.user_id
        ORDER BY total_score DESC
        LIMIT ?
    """, (limit,)).fetchall()
    c.close()
    return [
        {"rank": i + 1, "nickname": r[0], "total_score": r[1],
         "song_count": r[2], "best_grade": r[3]}
        for i, r in enumerate(rows)
    ]


init()
