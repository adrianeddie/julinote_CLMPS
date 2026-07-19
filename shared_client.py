"""
CLPMS - shared_client.py
Alternate "shared-folder" connection mode: no server process, no socket,
no firewall rule needed. Every app reads/writes the same SQLite database
file directly (typically on a pre-existing network share), and a
background thread polls it for changes other apps made, synthesizing the
same message types network.ReconnectingClient delivers over TCP, so
teacher.py/student.py/receiver.py need almost no changes to work under
either mode - see network.create_client().

Concurrency caveat: SQLite over a network share (SMB) doesn't reliably
honour the byte-range locks SQLite wants from concurrent writers - see
database.py's busy_timeout/journal_mode/retry handling for the
mitigations applied. This is accepted, not eliminated, risk for
deployments with no other option (e.g. no admin rights anywhere to add
the firewall rule the TCP server mode needs).
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from typing import Callable, Optional

import config
import request_service
from database import DatabaseManager

logger = logging.getLogger("clpms.shared_client")


class SharedDbClient:
    """Drop-in alternative to network.ReconnectingClient: same public
    surface (.start/.stop/.send/.connected/.set_host/.host) so callers
    don't need to know which mode is active - see network.create_client().
    "Connected" here means "the shared database file is currently
    reachable," not a live socket."""

    def __init__(self, role: str, name: str,
                 on_message: Callable[[dict], None],
                 on_state: Optional[Callable[[bool], None]] = None,
                 db_path: Optional[str] = None,
                 poll_interval: float = config.SHARED_MODE_POLL_SECONDS,
                 subject: Optional[str] = None):
        self.role = role
        self.name = name
        self.subject = subject  # role=="teacher" only - see _try_connect()
        self.on_message = on_message
        self.on_state = on_state or (lambda connected: None)
        self.db_path = db_path or config.DATABASE_PATH
        # Harmless alias so the update-check code path in each app
        # (which reads net_client.host to build a download URL) doesn't
        # need a special case - it never actually runs here, since
        # check_version is a deliberate no-op below (no HTTP update
        # server exists in this mode).
        self.host = self.db_path
        self.poll_interval = poll_interval

        self._db: Optional[DatabaseManager] = None
        self._connected = False
        self._running = False
        self._poll_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None
        self._write_queue: "queue.Queue[Optional[dict]]" = queue.Queue()
        self._reconnect_requested = threading.Event()

        # Poll diff state - owned exclusively by the poll thread.
        self._seeded = False
        self._known_pending: set[str] = set()
        self._known_status: dict[str, str] = {}

    # ------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        self._running = True
        self._poll_thread = threading.Thread(
            target=self._poll_loop, daemon=True,
            name=f"clpms-shared-poll-{self.role}")
        self._writer_thread = threading.Thread(
            target=self._writer_loop, daemon=True,
            name=f"clpms-shared-write-{self.role}")
        self._poll_thread.start()
        self._writer_thread.start()

    def stop(self) -> None:
        self._running = False
        self._write_queue.put(None)  # wake the writer thread
        self._close_db()

    def set_host(self, new_path: str) -> None:
        """Switch to a new shared database path and force an immediate
        reconnect attempt, mirroring ReconnectingClient.set_host()."""
        self.db_path = new_path
        self.host = new_path
        self._close_db()
        self._reconnect_requested.set()

    def send(self, message: dict) -> bool:
        """Queue a message for the writer thread. Returns True once
        queued - matches ReconnectingClient.send()'s contract, where the
        boolean only means "transport accepted it"; the real outcome
        (success or an "error" message) always arrives later via
        on_message, exactly as every call site already expects."""
        if not self._connected:
            return False
        self._write_queue.put(message)
        return True

    # ------------------------------------------------------------------
    # Connection state
    # ------------------------------------------------------------------

    def _set_state(self, connected: bool) -> None:
        if connected != self._connected:
            self._connected = connected
            try:
                self.on_state(connected)
            except Exception:
                logger.exception("on_state callback failed")

    def _close_db(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            try:
                db.close()
            except Exception:
                pass
        self._set_state(False)

    def _try_connect(self) -> bool:
        try:
            db = DatabaseManager(self.db_path)
        except (sqlite3.Error, OSError) as exc:
            logger.debug("Shared DB connect failed: %s", exc)
            return False
        self._db = db
        self._seeded = False
        self._known_pending.clear()
        self._known_status.clear()
        self._set_state(True)
        logger.info("Connected to shared database %s as %s",
                    self.db_path, self.role)

        if self.role == "teacher" and self.subject:
            try:
                db.upsert_teacher(self.name, self.subject)
            except (sqlite3.Error, OSError):
                logger.exception("Failed to register teacher directory entry")
        return True

    # ------------------------------------------------------------------
    # Poll loop - detects changes other apps made and synthesizes the
    # same incoming_request/status_update messages the TCP server pushes.
    # ------------------------------------------------------------------

    def _poll_loop(self) -> None:
        while self._running:
            self._reconnect_requested.clear()
            if self._db is None:
                if not self._try_connect():
                    time.sleep(config.RECONNECT_DELAY)
                    continue
            try:
                self._poll_once()
            except (sqlite3.Error, OSError) as exc:
                logger.warning("Shared DB became unreachable: %s", exc)
                self._close_db()
                time.sleep(config.RECONNECT_DELAY)
                continue
            # Sleep in short increments so set_host()/stop() take effect
            # promptly instead of waiting out a full poll_interval.
            slept = 0.0
            while (self._running and slept < self.poll_interval
                   and not self._reconnect_requested.is_set()):
                time.sleep(0.2)
                slept += 0.2

    def _poll_once(self) -> None:
        db = self._db
        if db is None:
            return
        pending_status = (config.STATUS_PENDING_TEACHER if self.role == "teacher"
                          else config.STATUS_PENDING_ICT if self.role == "ict"
                          else None)

        recent = db.list_requests(limit=config.SHARED_MODE_TRACK_LIMIT)
        recent_by_uid = {r.request_uid: r for r in recent}

        if not self._seeded:
            # Baseline only - a freshly-connecting TCP client never gets
            # a backlog blast of incoming_request/status_update for rows
            # that already existed before it connected either.
            if pending_status is not None:
                self._known_pending = {uid for uid, r in recent_by_uid.items()
                                       if r.status == pending_status}
            self._known_status = {uid: r.status for uid, r in recent_by_uid.items()}
            self._seeded = True
            return

        if pending_status is not None:
            now_pending = {uid for uid, r in recent_by_uid.items()
                           if r.status == pending_status}
            for uid in now_pending - self._known_pending:
                self.on_message({"type": "incoming_request",
                                 "data": recent_by_uid[uid].to_dict()})
            self._known_pending = now_pending

        for uid, req in recent_by_uid.items():
            prev_status = self._known_status.get(uid)
            if prev_status is not None and prev_status != req.status:
                self.on_message({"type": "status_update", "data": req.to_dict()})
        self._known_status = {uid: r.status for uid, r in recent_by_uid.items()}

    # ------------------------------------------------------------------
    # Writer loop - handles outgoing sends (new_request/recommend/decision/
    # fetch_requests/fetch_stats/ping) by calling directly into
    # request_service / DatabaseManager instead of a socket.
    # ------------------------------------------------------------------

    def _writer_loop(self) -> None:
        while True:
            message = self._write_queue.get()
            if message is None:
                if not self._running:
                    return
                continue
            try:
                self._process_write(message)
            except Exception:
                logger.exception("Failed to process %r", message.get("type"))

    def _process_write(self, msg: dict) -> None:
        db = self._db
        if db is None:
            return
        mtype = msg.get("type")

        if mtype == "new_request":
            result = request_service.create_request(db, msg.get("data", {}))
            if not result.ok:
                self.on_message({"type": "error", "message": result.error})
                return
            self.on_message({"type": "request_saved",
                             "data": result.request.to_dict()})

        elif mtype == "recommend":
            result = request_service.recommend(
                db, request_uid=msg.get("request_uid", ""),
                recommendation=msg.get("recommendation"),
                remarks=msg.get("remarks") or "",
                recommended_by=msg.get("recommended_by") or self.name,
            )
            if not result.ok:
                self.on_message({"type": "error", "message": result.error})
                return
            self.on_message({"type": "recommendation_saved",
                             "data": result.request.to_dict()})

        elif mtype == "decision":
            result = request_service.decide(
                db, request_uid=msg.get("request_uid", ""),
                status=msg.get("status"),
                approved_by=msg.get("approved_by") or self.name,
                remarks=msg.get("remarks") or "",
            )
            if not result.ok:
                self.on_message({"type": "error", "message": result.error})
                return
            self.on_message({"type": "status_update",
                             "data": result.request.to_dict()})

        elif mtype == "fetch_requests":
            items = db.list_requests(
                status=msg.get("status"), search=msg.get("search", ""),
                teacher=msg.get("teacher"),
                admission_number=msg.get("admission_number"),
            )
            self.on_message({"type": "requests_list",
                             "data": [r.to_dict() for r in items]})

        elif mtype == "fetch_stats":
            self.on_message({"type": "stats", "data": db.statistics(
                teacher=msg.get("teacher"),
                admission_number=msg.get("admission_number"),
            )})

        elif mtype == "fetch_teachers":
            self.on_message({"type": "teachers_list", "data": db.list_teachers()})

        elif mtype == "ping":
            self.on_message({"type": "pong"})

        elif mtype == "check_version":
            pass  # no update-distribution transport in this mode - see module docstring

        else:
            self.on_message({"type": "error",
                             "message": f"Unknown message type: {mtype}"})
