"""
CLPMS - network.py
Shared networking layer.

Protocol
--------
Every message is one JSON object on one line, UTF-8, terminated by "\\n".

Client -> Server message types:
    register        {"type":"register","role":"teacher"|"ict"|"student","name":str,
                     "subject":str|None}
                     "subject" is only meaningful for role=="teacher" - when
                     present, upserts a directory entry (see
                     DatabaseManager.upsert_teacher) so student.py's "send to
                     teacher" picker can list every teacher who has signed in.
                     Sent on every (re)connect, not just the first.
    new_request     {"type":"new_request","data":{...request fields incl.
                     "origin":"student"|"teacher_self","route":"teacher"|"ict_direct"...}}
    recommend       {"type":"recommend","request_uid":str,
                     "recommendation":"Approved"|"Denied","remarks":str,
                     "recommended_by":str}
                     Teacher's non-binding recommendation on a request routed
                     to them. Always forwards the request to ICT afterwards,
                     regardless of Approved/Denied. Server REQUIRES non-empty
                     "remarks" when recommendation == "Denied" (rejected with
                     an "error" message otherwise).
    decision        {"type":"decision","request_uid":str,"status":str,
                     "approved_by":str,"remarks":str}
                     ICT's final decision. Server REQUIRES non-empty "remarks"
                     when status == "Denied" (rejected with an "error"
                     message otherwise).
    fetch_requests  {"type":"fetch_requests","status":str|None,"search":str,
                     "teacher":str|None,"admission_number":str|None}
    fetch_stats     {"type":"fetch_stats","teacher":str|None,
                     "admission_number":str|None}
    fetch_teachers  {"type":"fetch_teachers"}
                     -> the registered-teacher directory, for student.py's
                        "send to teacher" picker.
    ping            {"type":"ping"}

Server -> Client message types:
    registered      {"type":"registered"}
    request_saved   {"type":"request_saved","data":{...}}
    incoming_request {"type":"incoming_request","data":{...}}
                     -> "teacher" role when route == "teacher"
                     -> "ict" role when route == "ict_direct", and again
                        once a teacher forwards a recommendation
    recommendation_saved {"type":"recommendation_saved","data":{...}}  (ack to teacher)
    status_update   {"type":"status_update","data":{...}}
                     -> broadcast to "teacher" AND "student" roles, both on
                        the Pending Teacher -> Pending ICT transition and on
                        ICT's final Approved/Denied decision
    requests_list   {"type":"requests_list","data":[...]}
    stats           {"type":"stats","data":{...}}
    teachers_list   {"type":"teachers_list","data":[{"name":str,"subject":str,
                     "last_seen":str}, ...]}
    pong            {"type":"pong"}
    error           {"type":"error","message":str}
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Callable, Optional

import config
import discovery
import server_settings

logger = logging.getLogger("clpms.network")


# ---------------------------------------------------------------------------
# Client factory - picks the connection mode saved in server_settings.json
# ---------------------------------------------------------------------------

def create_client(role: str, name: str,
                  on_message: Callable[[dict], None],
                  on_state: Optional[Callable[[bool], None]] = None,
                  subject: Optional[str] = None):
    """Return a ReconnectingClient (TCP server mode) or a
    shared_client.SharedDbClient (shared-folder mode), whichever this
    machine is configured for - see server_settings.py. Both expose the
    same .start()/.stop()/.send()/.connected/.set_host()/.host surface,
    so callers (teacher.py/student.py/receiver.py) don't need an if/else
    of their own. subject is only meaningful for role=="teacher" - see
    the register message in network.py's protocol docstring."""
    settings = server_settings.load_settings()
    if settings["mode"] == config.MODE_SHARED_FOLDER:
        import shared_client
        return shared_client.SharedDbClient(
            role=role, name=name, on_message=on_message, on_state=on_state,
            db_path=settings.get("shared_db_path") or config.DATABASE_PATH,
            subject=subject)
    return ReconnectingClient(role=role, name=name, on_message=on_message,
                              on_state=on_state, subject=subject)


# ---------------------------------------------------------------------------
# Low-level framing helpers
# ---------------------------------------------------------------------------

def send_message(sock: socket.socket, message: dict) -> None:
    """Serialise and send one JSON message. Raises OSError on failure."""
    payload = json.dumps(message, ensure_ascii=False) + config.MESSAGE_TERMINATOR
    sock.sendall(payload.encode("utf-8"))


class MessageReader:
    """Buffers a socket stream and yields complete newline-framed
    JSON messages one at a time."""

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._buffer = b""

    def read_message(self) -> Optional[dict]:
        """Block until one full message is available.
        Returns None when the peer closed the connection."""
        while config.MESSAGE_TERMINATOR.encode() not in self._buffer:
            chunk = self._sock.recv(config.RECV_BUFFER)
            if not chunk:
                return None
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(
            config.MESSAGE_TERMINATOR.encode()
        )
        try:
            return json.loads(line.decode("utf-8"))
        except json.JSONDecodeError:
            logger.warning("Dropping malformed message: %r", line[:200])
            return {"type": "malformed"}


# ---------------------------------------------------------------------------
# Reconnecting client used by teacher app and ICT receiver
# ---------------------------------------------------------------------------

class ReconnectingClient:
    """Background TCP client with automatic reconnection.

    on_message(dict)  called for every message received from the server.
    on_state(bool)    called when connection state changes (True=connected).

    If use_discovery is True (the default), the server's address never
    has to be typed in by hand: each time a connection is needed, the
    last-known host is tried first (fast path for "brief network blip,
    server didn't move"), and if that fails a LAN broadcast
    (discovery.find_server) looks for a running server and self-heals to
    wherever it actually is - handling both "never configured" and "the
    server's IP changed" the same way. Whatever address works is saved
    via server_settings.save_server_host() so it's the fast-path guess
    next time. Manual entry (server_settings / the Server Settings
    dialogs) remains the fallback for networks where broadcast doesn't
    reach (e.g. VLANs, Wi-Fi client isolation).
    """

    def __init__(self, role: str, name: str,
                 on_message: Callable[[dict], None],
                 on_state: Optional[Callable[[bool], None]] = None,
                 host: Optional[str] = None,
                 port: int = config.SERVER_PORT,
                 use_discovery: bool = True,
                 subject: Optional[str] = None):
        self.role = role
        self.name = name
        self.subject = subject  # role=="teacher" only - see register in _run()
        self.host = host or server_settings.load_server_host() or config.SERVER_HOST
        self.port = port
        self.use_discovery = use_discovery
        self.on_message = on_message
        self.on_state = on_state or (lambda connected: None)

        self._sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._running = False
        self._connected = False
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"clpms-client-{self.role}")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._close_socket()

    def set_host(self, host: str) -> None:
        """Switch to a new server address and force an immediate reconnect
        attempt, so a manual "Server Settings" change takes effect right
        away instead of requiring the whole app to be restarted."""
        self.host = host
        self._close_socket()

    def send(self, message: dict) -> bool:
        """Send a message if connected. Returns True on success."""
        with self._send_lock:
            if not self._sock:
                return False
            try:
                send_message(self._sock, message)
                return True
            except OSError as exc:
                logger.warning("Send failed: %s", exc)
                self._close_socket()
                return False

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _set_state(self, connected: bool) -> None:
        if connected != self._connected:
            self._connected = connected
            try:
                self.on_state(connected)
            except Exception:
                logger.exception("on_state callback failed")

    def _close_socket(self) -> None:
        sock, self._sock = self._sock, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass
        self._set_state(False)

    def _connect(self) -> Optional[socket.socket]:
        """Try the last-known host first (fast path); if that fails and
        discovery is enabled, broadcast for a server and self-heal to
        wherever it actually is."""
        try:
            sock = socket.create_connection((self.host, self.port), timeout=3)
            return sock
        except OSError as exc:
            logger.debug("Direct connect to %s:%s failed: %s",
                        self.host, self.port, exc)

        if not self.use_discovery:
            return None

        discovered = discovery.find_server()
        if not discovered:
            return None
        try:
            sock = socket.create_connection((discovered, self.port), timeout=3)
        except OSError as exc:
            logger.debug("Connect to discovered server %s:%s failed: %s",
                        discovered, self.port, exc)
            return None

        if discovered != self.host:
            logger.info("Discovered server at %s (was %s)",
                        discovered, self.host)
            self.host = discovered
            server_settings.save_server_host(discovered)
        return sock

    def _run(self) -> None:
        """Connect, register, read messages; reconnect forever on failure."""
        while self._running:
            sock = self._connect()
            if sock is None:
                if self._running:
                    time.sleep(config.RECONNECT_DELAY)
                continue
            try:
                sock.settimeout(None)
                self._sock = sock
                send_message(sock, {"type": "register", "role": self.role,
                                    "name": self.name, "subject": self.subject})
                self._set_state(True)
                logger.info("Connected to server %s:%s as %s",
                            self.host, self.port, self.role)
                reader = MessageReader(sock)
                while self._running:
                    msg = reader.read_message()
                    if msg is None:
                        break
                    try:
                        self.on_message(msg)
                    except Exception:
                        logger.exception("on_message callback failed")
            except OSError as exc:
                logger.debug("Connection error: %s", exc)
            finally:
                self._close_socket()
            if self._running:
                time.sleep(config.RECONNECT_DELAY)
