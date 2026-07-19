"""
CLPMS - database.py
Thread-safe SQLite database manager. Used by the server process, and (in
shared-folder connection mode - see shared_client.py) directly by every
client app against a database file on a shared network drive instead of
one local to the server machine.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import List, Optional

import config
from models import PermissionRequest, now_str

logger = logging.getLogger("clpms.database")


SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    request_uid             TEXT UNIQUE NOT NULL,
    student_name            TEXT NOT NULL,
    admission_number        TEXT NOT NULL,
    student_class           TEXT NOT NULL,
    reason                  TEXT NOT NULL,
    duration                TEXT NOT NULL,
    lab                     TEXT NOT NULL,
    teacher                 TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'Pending ICT',
    remarks                 TEXT DEFAULT '',
    date_requested          TEXT NOT NULL,
    date_approved           TEXT DEFAULT '',
    approved_by             TEXT DEFAULT '',
    origin                  TEXT NOT NULL DEFAULT 'teacher_self',
    route                   TEXT NOT NULL DEFAULT 'ict_direct',
    recommendation          TEXT DEFAULT '',
    recommendation_remarks  TEXT DEFAULT '',
    recommended_by          TEXT DEFAULT '',
    recommendation_date     TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests (status);
CREATE INDEX IF NOT EXISTS idx_requests_admission ON requests (admission_number);

CREATE TABLE IF NOT EXISTS teachers (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT UNIQUE NOT NULL,
    subject   TEXT NOT NULL DEFAULT '',
    last_seen TEXT NOT NULL
);
"""

# Columns added after the original release. Kept as a plain dict of
# name -> DDL fragment so a pre-existing clpms.db (with only the
# original columns) can be upgraded in place with ALTER TABLE.
_NEW_COLUMNS = {
    "origin": "TEXT NOT NULL DEFAULT 'teacher_self'",
    "route": "TEXT NOT NULL DEFAULT 'ict_direct'",
    "recommendation": "TEXT DEFAULT ''",
    "recommendation_remarks": "TEXT DEFAULT ''",
    "recommended_by": "TEXT DEFAULT ''",
    "recommendation_date": "TEXT DEFAULT ''",
}


class DatabaseManager:
    """Serialises all database access behind a single lock so the
    multi-threaded socket server can use one shared connection safely."""

    def __init__(self, db_path: str = config.DATABASE_PATH):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            db_path, check_same_thread=False,
            timeout=config.SHARED_MODE_BUSY_TIMEOUT_MS / 1000)
        self._conn.row_factory = sqlite3.Row
        # busy_timeout backs up the connect()-level timeout above; DELETE
        # (SQLite's default anyway) is pinned explicitly rather than left
        # implicit, because WAL's -wal/-shm sidecar files rely on shared
        # memory mapping that's even less reliable over a network share
        # (shared-folder connection mode - see shared_client.py) than the
        # main file's own locking.
        self._conn.execute(f"PRAGMA busy_timeout = {config.SHARED_MODE_BUSY_TIMEOUT_MS}")
        self._conn.execute("PRAGMA journal_mode = DELETE")

        def _init():
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            self._migrate()

        self._retry(_init)
        logger.info("Database ready at %s", db_path)

    def _retry(self, fn):
        """Run fn() (already expected to acquire self._lock itself, or be
        cheap/lock-free) with retry-with-backoff on sqlite3.OperationalError
        - e.g. "database is locked". Locking over a network share (shared
        folder connection mode) is inherently less reliable than on a local
        disk, so a brief contention isn't unusual; a few short retries
        resolve most of them without surfacing an error to the user. This
        is a no-op behaviour change for server mode, where the in-process
        lock already prevents OperationalError in practice."""
        delay = config.SHARED_MODE_RETRY_BASE_DELAY
        last_exc: Optional[sqlite3.OperationalError] = None
        for attempt in range(config.SHARED_MODE_MAX_RETRIES):
            try:
                return fn()
            except sqlite3.OperationalError as exc:
                last_exc = exc
                logger.warning("SQLite op failed (attempt %d/%d): %s",
                               attempt + 1, config.SHARED_MODE_MAX_RETRIES, exc)
                time.sleep(delay)
                delay *= 2
        raise last_exc

    def _migrate(self) -> None:
        """Add any columns introduced after the original schema to an
        existing database file, and reclassify legacy rows. Safe to run
        on every startup: ALTER TABLE is skipped for columns already
        present, and the status rewrite only touches the old value."""
        existing = {row["name"] for row in
                    self._conn.execute("PRAGMA table_info(requests)")}
        for col, decl in _NEW_COLUMNS.items():
            if col not in existing:
                self._conn.execute(f"ALTER TABLE requests ADD COLUMN {col} {decl}")
        self._conn.execute(
            "UPDATE requests SET status = ? WHERE status = 'Pending'",
            (config.STATUS_PENDING_ICT,),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def insert_request(self, req: PermissionRequest) -> PermissionRequest:
        """Insert a new request and return it with its database id set."""
        def _do():
            with self._lock:
                cur = self._conn.execute(
                    """INSERT INTO requests
                       (request_uid, student_name, admission_number, student_class,
                        reason, duration, lab, teacher, status, remarks,
                        date_requested, date_approved, approved_by, origin, route)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        req.request_uid, req.student_name, req.admission_number,
                        req.student_class, req.reason, req.duration, req.lab,
                        req.teacher, req.status, req.remarks,
                        req.date_requested, req.date_approved, req.approved_by,
                        req.origin, req.route,
                    ),
                )
                self._conn.commit()
                req.id = cur.lastrowid
        self._retry(_do)
        logger.info("Inserted request %s (id=%s)", req.request_uid, req.id)
        return req

    def set_decision(self, request_uid: str, status: str,
                     approved_by: str, remarks: str = "") -> Optional[PermissionRequest]:
        """Approve or deny a request. Returns the updated request."""
        def _do():
            with self._lock:
                self._conn.execute(
                    """UPDATE requests
                       SET status = ?, approved_by = ?, remarks = ?, date_approved = ?
                       WHERE request_uid = ?""",
                    (status, approved_by, remarks, now_str(), request_uid),
                )
                self._conn.commit()
                return self._conn.execute(
                    "SELECT * FROM requests WHERE request_uid = ?", (request_uid,)
                ).fetchone()
        row = self._retry(_do)
        if row is None:
            logger.warning("Decision for unknown request %s", request_uid)
            return None
        logger.info("Request %s -> %s by %s", request_uid, status, approved_by)
        return PermissionRequest.from_row(row)

    def set_recommendation(self, request_uid: str, recommendation: str,
                           remarks: str, recommended_by: str) -> Optional[PermissionRequest]:
        """Attach the teacher's non-binding recommendation and forward the
        request on to ICT. Only succeeds while the request is still
        awaiting teacher review (guards against double-recommending)."""
        def _do():
            with self._lock:
                cur = self._conn.execute(
                    """UPDATE requests
                       SET recommendation = ?, recommendation_remarks = ?,
                           recommended_by = ?, recommendation_date = ?, status = ?
                       WHERE request_uid = ? AND status = ?""",
                    (recommendation, remarks, recommended_by, now_str(),
                     config.STATUS_PENDING_ICT, request_uid,
                     config.STATUS_PENDING_TEACHER),
                )
                self._conn.commit()
                if cur.rowcount == 0:
                    return None
                return self._conn.execute(
                    "SELECT * FROM requests WHERE request_uid = ?", (request_uid,)
                ).fetchone()
        row = self._retry(_do)
        if row is None:
            return None
        logger.info("Request %s recommended %s by %s",
                    request_uid, recommendation, recommended_by)
        return PermissionRequest.from_row(row)

    # ------------------------------------------------------------------
    # Teacher directory - lets student.py show a "which teacher" picker
    # instead of the old single hardcoded teacher name.
    # ------------------------------------------------------------------

    def upsert_teacher(self, name: str, subject: str) -> None:
        """Record (or refresh) a teacher's directory entry. Called on
        every successful connect (see network.py / shared_client.py), so
        this also self-heals the directory if the table's ever rebuilt."""
        def _do():
            with self._lock:
                self._conn.execute(
                    """INSERT INTO teachers (name, subject, last_seen)
                       VALUES (?, ?, ?)
                       ON CONFLICT(name) DO UPDATE SET
                           subject = excluded.subject,
                           last_seen = excluded.last_seen""",
                    (name, subject, now_str()),
                )
                self._conn.commit()
        self._retry(_do)

    def list_teachers(self) -> List[dict]:
        """All registered teachers, alphabetical, for student.py's
        "send to teacher" picker."""
        def _do():
            with self._lock:
                return self._conn.execute(
                    "SELECT name, subject, last_seen FROM teachers ORDER BY name"
                ).fetchall()
        rows = self._retry(_do)
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def get_request(self, request_uid: str) -> Optional[PermissionRequest]:
        def _do():
            with self._lock:
                return self._conn.execute(
                    "SELECT * FROM requests WHERE request_uid = ?", (request_uid,)
                ).fetchone()
        row = self._retry(_do)
        return PermissionRequest.from_row(row) if row else None

    def list_requests(self, status: Optional[str] = None,
                      search: str = "", limit: int = 500,
                      teacher: Optional[str] = None,
                      admission_number: Optional[str] = None) -> List[PermissionRequest]:
        """List requests, newest first, optionally filtered by status,
        a search term over name / admission number / class, and/or scoped
        to a specific teacher or student (by admission number)."""
        query = "SELECT * FROM requests"
        clauses, params = [], []
        if status and status in config.ALL_STATUSES:
            clauses.append("status = ?")
            params.append(status)
        if teacher:
            clauses.append("teacher = ?")
            params.append(teacher)
        if admission_number:
            clauses.append("admission_number = ?")
            params.append(admission_number)
        if search:
            like = f"%{search}%"
            clauses.append(
                "(student_name LIKE ? OR admission_number LIKE ? "
                "OR student_class LIKE ? OR request_uid LIKE ?)"
            )
            params.extend([like, like, like, like])
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        def _do():
            with self._lock:
                return self._conn.execute(query, params).fetchall()
        rows = self._retry(_do)
        return [PermissionRequest.from_row(r) for r in rows]

    def statistics(self, teacher: Optional[str] = None,
                  admission_number: Optional[str] = None) -> dict:
        """Counts per status plus total, optionally scoped to a specific
        teacher or student (by admission number)."""
        query = "SELECT status, COUNT(*) AS n FROM requests"
        clauses, params = [], []
        if teacher:
            clauses.append("teacher = ?")
            params.append(teacher)
        if admission_number:
            clauses.append("admission_number = ?")
            params.append(admission_number)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " GROUP BY status"
        def _do():
            with self._lock:
                return self._conn.execute(query, params).fetchall()
        rows = self._retry(_do)
        stats = {s: 0 for s in config.ALL_STATUSES}
        for row in rows:
            stats[row["status"]] = row["n"]
        stats["Total"] = sum(stats.values())
        return stats

    def close(self):
        with self._lock:
            self._conn.close()
