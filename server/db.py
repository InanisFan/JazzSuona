"""数据库模块 — 本地 SQLite / 部署 MySQL 自动切换
环境变量：
  DB_TYPE=mysql   → 使用 MySQL
  不设置或=sqlite  → 使用 SQLite（默认）
MySQL 连接（需同时设置）：
  MYSQL_HOST / MYSQL_PORT / MYSQL_USER / MYSQL_PASSWORD / MYSQL_DB
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
import time
from threading import Lock

_lock = Lock()
_db_type = None
_pool = None   # MySQL 连接（单连接复用）


def _get_db_type():
    global _db_type
    if _db_type is None:
        _db_type = os.getenv("DB_TYPE", "sqlite").lower()
    return _db_type


def _conn():
    """获取数据库连接"""
    return _conn_mysql() if _get_db_type() == "mysql" else _conn_sqlite()


# ─── SQLite 连接 ────────────────────────────────────

import sqlite3 as _sqlite3
from pathlib import Path as _Path

_DB_PATH = _Path(__file__).resolve().parent / "suona.db"


def _conn_sqlite():
    c = _sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _exec(c, sql, params=()):
    """SQLite 执行（? 占位符）"""
    return c.execute(sql, params)


# ─── MySQL 连接 ─────────────────────────────────────

def _conn_mysql():
    global _pool
    import pymysql
    if _pool is None or not _pool.open:
        _pool = pymysql.connect(
            host=os.getenv("MYSQL_HOST", "127.0.0.1"),
            port=int(os.getenv("MYSQL_PORT", "3306")),
            user=os.getenv("MYSQL_USER", "root"),
            password=os.getenv("MYSQL_PASSWORD", ""),
            database=os.getenv("MYSQL_DB", "suona"),
            charset="utf8mb4",
            autocommit=False,
            cursorclass=pymysql.cursors.Cursor,
        )
        _pool.ping(reconnect=True)
    return _pool


def _exec_mysql(c, sql, params=()):
    """MySQL 执行（? → %s 占位符转换）"""
    sql = sql.replace("?", "%s")
    return c.cursor().execute(sql, params)


def _commit_mysql(c):
    c.commit()


def _close_mysql(c):
    pass   # 复用连接，不关闭


# ─── 统一接口 ───────────────────────────────────────

def _is_mysql():
    return _get_db_type() == "mysql"


def _query(c, sql, params=()):
    """统一查询"""
    return _exec_mysql(c, sql, params) if _is_mysql() else _exec(c, sql, params)


def _lastrowid(c, cur):
    """获取最后插入 ID"""
    if _is_mysql():
        return cur.lastrowid
    return cur.lastrowid


def _close(c):
    if not _is_mysql():
        c.close()


# ─── 建表 ───────────────────────────────────────────

def init():
    with _lock:
        c = _conn()
        if _is_mysql():
            _init_mysql_tables(c)
        else:
            _init_sqlite_tables(c)
        _close(c)


def _init_sqlite_tables(c):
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


def _init_mysql_tables(c):
    cur = c.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id            VARCHAR(32) PRIMARY KEY,
            username      VARCHAR(20) UNIQUE NOT NULL,
            password_hash VARCHAR(64) NOT NULL,
            nickname      VARCHAR(20) NOT NULL,
            created_at    DOUBLE NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scores (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            user_id     VARCHAR(32) NOT NULL,
            cache_id    VARCHAR(32) NOT NULL,
            song_title  VARCHAR(100) NOT NULL DEFAULT '',
            score       INT NOT NULL DEFAULT 0,
            max_combo   INT NOT NULL DEFAULT 0,
            perfect     INT NOT NULL DEFAULT 0,
            good        INT NOT NULL DEFAULT 0,
            miss        INT NOT NULL DEFAULT 0,
            grade       VARCHAR(4) NOT NULL DEFAULT 'D',
            played_at   DOUBLE NOT NULL,
            INDEX idx_cache (cache_id, score),
            INDEX idx_user (user_id, score)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """)
    c.commit()


# ─── 工具 ───────────────────────────────────────────

def _hash_password(pwd, salt="suona_2026"):
    return hashlib.sha256((salt + pwd).encode()).hexdigest()


def _valid_username(u):
    return bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,6}", u.strip()))


def _valid_password(p):
    return bool(re.fullmatch(r"\d{6}", p.strip()))


# ─── 用户操作 ───────────────────────────────────────

def signup(username, password):
    username = username.strip()
    password = password.strip()
    if not _valid_username(username):
        raise ValueError("用户名需 2-6 个中文字符")
    if not _valid_password(password):
        raise ValueError("密码需 6 位纯数字")
    with _lock:
        c = _conn()
        row = _query(c, "SELECT 1 FROM users WHERE username=?", (username,)).fetchone()
        if row:
            _close(c)
            raise ValueError("用户名已存在")
        uid = uuid.uuid4().hex[:16]
        pwd_hash = _hash_password(password)
        _query(c, """INSERT INTO users(id, username, password_hash, nickname, created_at)
                     VALUES(?,?,?,?,?)""",
               (uid, username, pwd_hash, username, time.time()))
        if _is_mysql():
            _commit_mysql(c)
        else:
            c.commit()
        _close(c)
        return {"user_id": uid, "username": username, "nickname": username}


def login(username, password):
    username = username.strip()
    password = password.strip()
    with _lock:
        c = _conn()
        row = _query(c, """SELECT id, username, password_hash, nickname
                           FROM users WHERE username=?""",
                     (username,)).fetchone()
        _close(c)
    if not row:
        raise ValueError("用户名不存在")
    if row[2] != _hash_password(password):
        raise ValueError("密码错误")
    return {"user_id": row[0], "username": row[1], "nickname": row[3]}


def get_user(user_id):
    c = _conn()
    row = _query(c, """SELECT id, username, nickname, created_at
                       FROM users WHERE id=?""",
                 (user_id,)).fetchone()
    _close(c)
    if not row:
        return None
    return {"user_id": row[0], "username": row[1], "nickname": row[2], "created_at": row[3]}


# ─── 分数操作 ───────────────────────────────────────

def submit_score(user_id, cache_id, song_title,
                 score, max_combo, perfect, good, miss, grade):
    with _lock:
        c = _conn()
        cur = _query(c, """INSERT INTO scores(user_id, cache_id, song_title,
               score, max_combo, perfect, good, miss, grade, played_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (user_id, cache_id, song_title, score, max_combo,
             perfect, good, miss, grade, time.time()))
        if _is_mysql():
            _commit_mysql(c)
        else:
            c.commit()
        sid = _lastrowid(c, cur)
        better = _query(c, """SELECT COUNT(*) FROM scores
            WHERE cache_id=? AND score > ?""",
            (cache_id, score)).fetchone()[0]
        _close(c)
        return {"score_id": sid, "rank": better + 1}


def song_leaderboard(cache_id, limit=50):
    c = _conn()
    rows = _query(c, """SELECT u.nickname, s.score, s.max_combo, s.perfect, s.good,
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
        LIMIT ?""",
        (cache_id, cache_id, limit)).fetchall()
    _close(c)
    return [
        {"rank": i + 1, "nickname": r[0], "score": r[1], "max_combo": r[2],
         "perfect": r[3], "good": r[4], "miss": r[5], "grade": r[6], "played_at": r[7]}
        for i, r in enumerate(rows)
    ]


def global_leaderboard(limit=50):
    c = _conn()
    rows = _query(c, """SELECT u.nickname,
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
        LIMIT ?""",
        (limit,)).fetchall()
    _close(c)
    return [
        {"rank": i + 1, "nickname": r[0], "total_score": r[1],
         "song_count": r[2], "best_grade": r[3]}
        for i, r in enumerate(rows)
    ]


init()
