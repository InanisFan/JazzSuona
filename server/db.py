"""数据库模块 — 本地 SQLite / 部署 Turso/MySQL 自动切换
- 本地开发：SQLite（无环境变量）
- Vercel：Turso（TURSO_DATABASE_URL + TURSO_AUTH_TOKEN）
- with 平台：MySQL（DB_TYPE=mysql）
对外暴露的函数签名保持不变，调用方无需任何改动。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from contextlib import contextmanager


def _db_type():
    return os.getenv("DB_TYPE", "sqlite").lower()


def _parse_db_url(url):
    """解析 mysql://user:pass@host:port/db 格式的 DATABASE_URL"""
    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(url)
    return {
        "host": parsed.hostname or "127.0.0.1",
        "port": parsed.port or 3306,
        "database": parsed.path.lstrip("/") or "suona",
        "user": parsed.username or "root",
        "password": parsed.password or "",
        "ssl": {"rejectUnauthorized": "true"} if "ssl" in (parse_qs(parsed.query).get("ssl_mode") or [""])[0].lower() else None,
    }


# 根据数据库类型延迟加载对应实现
if _db_type() == "mysql":
    import pymysql
    from dbutils.pooled_db import PooledDB

    _DATABASE_URL = os.getenv("DATABASE_URL", "")
    if _DATABASE_URL:
        DB_CONFIG = _parse_db_url(_DATABASE_URL)
    else:
        DB_CONFIG = {
            "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
            "port": int(os.getenv("MYSQL_PORT", "3306")),
            "database": os.getenv("MYSQL_DATABASE", "pgdrhb4j"),
            "user": os.getenv("MYSQL_USER", "root"),
            "password": os.getenv("MYSQL_PASSWORD", ""),
            "ssl": None,
        }

    _pool: PooledDB | None = None

    def _get_pool():
        global _pool
        if _pool is None:
            kwargs = dict(
                creator=pymysql, maxconnections=10, mincached=1, blocking=True,
                ping=1, host=DB_CONFIG["host"], port=DB_CONFIG["port"],
                database=DB_CONFIG["database"], user=DB_CONFIG["user"],
                password=DB_CONFIG["password"], charset="utf8mb4", autocommit=False,
            )
            if DB_CONFIG.get("ssl"):
                kwargs["ssl"] = DB_CONFIG["ssl"]
            _pool = PooledDB(**kwargs)
        return _pool

    @contextmanager
    def _conn():
        c = _get_pool().connection()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def _exec(cur, sql, params=()):
        return cur.execute(sql, params)

    def init():
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id            VARCHAR(32)  NOT NULL,
                        username      VARCHAR(64)  NOT NULL,
                        password_hash CHAR(64)     NOT NULL,
                        nickname      VARCHAR(64)  NOT NULL,
                        created_at    DOUBLE       NOT NULL,
                        PRIMARY KEY (id),
                        UNIQUE KEY uk_users_username (username)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS scores (
                        id         BIGINT       NOT NULL AUTO_INCREMENT,
                        user_id    VARCHAR(32)  NOT NULL,
                        cache_id   VARCHAR(64)  NOT NULL,
                        song_title VARCHAR(255) NOT NULL DEFAULT '',
                        score      INT          NOT NULL DEFAULT 0,
                        max_combo  INT          NOT NULL DEFAULT 0,
                        perfect    INT          NOT NULL DEFAULT 0,
                        good       INT          NOT NULL DEFAULT 0,
                        miss       INT          NOT NULL DEFAULT 0,
                        grade      VARCHAR(8)   NOT NULL DEFAULT 'D',
                        played_at  DOUBLE       NOT NULL,
                        PRIMARY KEY (id),
                        KEY idx_scores_cache (cache_id, score DESC),
                        KEY idx_scores_user  (user_id, score DESC),
                        CONSTRAINT fk_scores_user FOREIGN KEY (user_id) REFERENCES users (id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """)

elif os.getenv("TURSO_DATABASE_URL"):
    # ─── Turso 实现（Vercel 部署）────────────────────
    import libsql_client

    _TURSO_URL = os.getenv("TURSO_DATABASE_URL")
    _TURSO_TOKEN = os.getenv("TURSO_AUTH_TOKEN")
    _turso_client = None

    def _turso_conn():
        global _turso_client
        if _turso_client is None:
            _turso_client = libsql_client.create_client_sync(
                url=_TURSO_URL, auth_token=_TURSO_TOKEN
            )
        return _TursoWrapper(_turso_client)

    class _TursoWrapper:
        def __init__(self, client):
            self._client = client
        def cursor(self):
            return _TursoCursor(self._client)
        def commit(self):
            pass
        def rollback(self):
            pass
        def close(self):
            pass

    class _TursoCursor:
        def __init__(self, client):
            self._client = client
        def execute(self, sql, params=()):
            self._last_rs = self._client.execute(libsql_client.Statement(sql, list(params)))
            return self
        def fetchone(self):
            return next(iter(self._last_rs.rows), None)
        def fetchall(self):
            return list(self._last_rs.rows)
        @property
        def lastrowid(self):
            return int(self._last_rs.last_insert_rowid or 0)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    @contextmanager
    def _conn():
        c = _turso_conn()
        try:
            yield c
        except Exception:
            raise
        finally:
            c.close()

    def init():
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id            TEXT PRIMARY KEY,
                        username      TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        nickname      TEXT NOT NULL,
                        created_at    REAL NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS scores (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id     TEXT NOT NULL,
                        cache_id    TEXT NOT NULL,
                        song_title  TEXT NOT NULL DEFAULT '',
                        score       INTEGER NOT NULL DEFAULT 0,
                        max_combo   INTEGER NOT NULL DEFAULT 0,
                        perfect     INTEGER NOT NULL DEFAULT 0,
                        good        INTEGER NOT NULL DEFAULT 0,
                        miss        INTEGER NOT NULL DEFAULT 0,
                        grade       TEXT NOT NULL DEFAULT 'D',
                        played_at   REAL NOT NULL
                    )
                """)

    @contextmanager
    def _conn():
        c = _turso_conn()
        try:
            yield c
        except Exception:
            raise
        finally:
            c.close()

    def init():
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id            TEXT PRIMARY KEY,
                        username      TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        nickname      TEXT NOT NULL,
                        created_at    REAL NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS scores (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id     TEXT NOT NULL,
                        cache_id    TEXT NOT NULL,
                        song_title  TEXT NOT NULL DEFAULT '',
                        score       INTEGER NOT NULL DEFAULT 0,
                        max_combo   INTEGER NOT NULL DEFAULT 0,
                        perfect     INTEGER NOT NULL DEFAULT 0,
                        good        INTEGER NOT NULL DEFAULT 0,
                        miss        INTEGER NOT NULL DEFAULT 0,
                        grade       TEXT NOT NULL DEFAULT 'D',
                        played_at   REAL NOT NULL
                    )
                """)

else:
    # ─── SQLite 实现（本地开发）─────────────────────
    import sqlite3
    from pathlib import Path
    from threading import Lock

    _lock = Lock()
    _DB_PATH = Path(__file__).resolve().parent / "suona.db"

    class _SqliteWrapper:
        """包装 sqlite3.Connection，让 cursor() 返回上下文管理器"""
        def __init__(self, conn):
            self._conn = conn
        def cursor(self):
            return self._SqliteCursor(self._conn.cursor())
        def commit(self):
            self._conn.commit()
        def rollback(self):
            self._conn.rollback()
        def close(self):
            self._conn.close()
        class _SqliteCursor:
            def __init__(self, cur):
                self._cur = cur
            def execute(self, sql, params=()):
                return self._cur.execute(sql, params)
            def fetchone(self):
                return self._cur.fetchone()
            def fetchall(self):
                return self._cur.fetchall()
            @property
            def lastrowid(self):
                return self._cur.lastrowid
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self._cur.close()
                return False

    def _conn_sqlite():
        c = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        return _SqliteWrapper(c)

    @contextmanager
    def _conn():
        with _lock:
            c = _conn_sqlite()
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()

    def init():
        """建表（幂等）"""
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id            TEXT PRIMARY KEY,
                        username      TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        nickname      TEXT NOT NULL,
                        created_at    REAL NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS scores (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id     TEXT NOT NULL,
                        cache_id    TEXT NOT NULL,
                        song_title  TEXT NOT NULL DEFAULT '',
                        score       INTEGER NOT NULL DEFAULT 0,
                        max_combo   INTEGER NOT NULL DEFAULT 0,
                        perfect     INTEGER NOT NULL DEFAULT 0,
                        good        INTEGER NOT NULL DEFAULT 0,
                        miss        INTEGER NOT NULL DEFAULT 0,
                        grade       TEXT NOT NULL DEFAULT 'D',
                        played_at   REAL NOT NULL
                    )
                """)


# ─── 工具函数（数据库无关）─────────────────────────

def _sql(s):
    """MySQL 模式自动把 ? 转换为 %s；SQLite 模式原样返回"""
    return s.replace("?", "%s") if _db_type() == "mysql" else s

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

    uid = uuid.uuid4().hex[:16]
    pwd_hash = _hash_password(password)
    try:
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute(_sql(
                    """INSERT INTO users(id, username, password_hash, nickname, created_at)
                       VALUES(?,?,?,?,?)"""),
                    (uid, username, pwd_hash, username, time.time()),
                )
    except Exception as e:
        if _db_type() == "mysql":
            if getattr(e, "args", [None])[0] == 1062:
                raise ValueError("用户名已存在")
        elif "UNIQUE constraint failed" in str(e):
            raise ValueError("用户名已存在")
        raise
    return {"user_id": uid, "username": username, "nickname": username}


def login(username, password):
    username = username.strip()
    password = password.strip()
    with _conn() as c:
        with c.cursor() as cur:
            cur.execute(_sql(
                """SELECT id, username, password_hash, nickname
                   FROM users WHERE username=?"""),
                (username,),
            )
            row = cur.fetchone()
    if not row:
        raise ValueError("用户名不存在")
    if row[2] != _hash_password(password):
        raise ValueError("密码错误")
    return {"user_id": row[0], "username": row[1], "nickname": row[3]}


def get_user(user_id):
    with _conn() as c:
        with c.cursor() as cur:
            cur.execute(_sql(
                """SELECT id, username, nickname, created_at
                   FROM users WHERE id=?"""),
                (user_id,),
            )
            row = cur.fetchone()
    if not row:
        return None
    return {"user_id": row[0], "username": row[1],
            "nickname": row[2], "created_at": row[3]}


# ─── 分数 ───────────────────────────────────────────

def submit_score(user_id, cache_id, song_title,
                 score, max_combo, perfect, good, miss, grade):
    with _conn() as c:
        with c.cursor() as cur:
            cur.execute(_sql(
                """INSERT INTO scores(user_id, cache_id, song_title,
                       score, max_combo, perfect, good, miss, grade, played_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)"""),
                (user_id, cache_id, song_title, score, max_combo,
                 perfect, good, miss, grade, time.time()),
            )
            sid = cur.lastrowid
            cur.execute(
                _sql("SELECT COUNT(*) FROM scores WHERE cache_id=? AND score > ?"),
                (cache_id, score),
            )
            better = cur.fetchone()[0]
    return {"score_id": sid, "rank": better + 1}


# ─── 排行榜 ─────────────────────────────────────────

def song_leaderboard(cache_id, limit=50):
    with _conn() as c:
        with c.cursor() as cur:
            cur.execute(_sql(
                """
                SELECT u.nickname, best.max_score, MAX(s.max_combo), MAX(s.perfect),
                       MAX(s.good), MIN(s.miss), MAX(s.grade), MAX(s.played_at)
                FROM (
                    SELECT user_id, MAX(score) AS max_score
                    FROM scores WHERE cache_id = ?
                    GROUP BY user_id
                ) best
                JOIN scores s ON s.user_id = best.user_id
                    AND s.cache_id = ? AND s.score = best.max_score
                JOIN users u ON u.id = s.user_id
                GROUP BY s.user_id, u.nickname, best.max_score
                ORDER BY best.max_score DESC
                LIMIT ?
                """),
                (cache_id, cache_id, int(limit)),
            )
            rows = cur.fetchall()
    return [
        {"rank": i + 1, "nickname": r[0], "score": r[1], "max_combo": r[2],
         "perfect": r[3], "good": r[4], "miss": r[5], "grade": r[6],
         "played_at": r[7]}
        for i, r in enumerate(rows)
    ]


def global_leaderboard(limit=50):
    with _conn() as c:
        with c.cursor() as cur:
            cur.execute(_sql(
                """
                SELECT u.nickname,
                       SUM(s.max_score) AS total_score,
                       COUNT(DISTINCT s.cache_id) AS song_count,
                       MAX(s.best_grade) AS best_grade
                FROM (
                    SELECT s1.user_id, s1.cache_id,
                           MAX(s1.score) AS max_score,
                           (SELECT s2.grade FROM scores s2
                            WHERE s2.user_id = s1.user_id
                              AND s2.cache_id = s1.cache_id
                            ORDER BY s2.score DESC LIMIT 1) AS best_grade
                    FROM scores s1
                    GROUP BY s1.user_id, s1.cache_id
                ) s
                JOIN users u ON u.id = s.user_id
                GROUP BY s.user_id, u.nickname
                ORDER BY total_score DESC
                LIMIT ?
                """),
                (int(limit),),
            )
            rows = cur.fetchall()
    return [
        {"rank": i + 1, "nickname": r[0], "total_score": int(r[1] or 0),
         "song_count": r[2], "best_grade": r[3]}
        for i, r in enumerate(rows)
    ]


# 模块加载时尝试建表，失败也不影响 import（Vercel 冷启动容错）
try:
    init()
    _INIT_OK = True
except Exception as e:
    print(f"[db] init failed: {e}")
    _INIT_OK = False

def _safe_init():
    """第一次连库时再试一次建表（处理 init() 失败但 env vars 后来可用的情况）"""
    global _INIT_OK
    if not _INIT_OK:
        try:
            init()
            _INIT_OK = True
        except Exception as e:
            raise RuntimeError(f"数据库初始化失败: {e}")
