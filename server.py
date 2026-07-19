"""
CLPMS - server.py
Multi-threaded TCP server. Run this on one machine on the school LAN.

    python server.py

Built (see installer/build.ps1) as a --windowed executable with no
console/taskbar presence at all - it's meant to just run in the
background (Start Menu shortcut, "start with Windows" option, or
manually), the same way receiver.py stays out of the way day to day.
Unlike receiver.py it has no system tray icon by design: pystray's
low-level Windows hooks are what got receiver.exe false-positive
flagged by Windows Defender (Trojan:Win32/Bearfoos.A!ml, a known
PyInstaller+pystray heuristic match) - not worth risking the same for
this one. Status/troubleshooting is via logs/server.log; stopping it is
via Task Manager or the uninstaller.

Responsibilities:
- Accept teacher and ICT clients
- Store permission requests in SQLite
- Push new requests to all connected ICT receivers
- Push approve/deny decisions back to all connected teacher clients
- Serve request lists and statistics on demand
- Answer LAN discovery broadcasts so clients don't need the server's IP
  typed in by hand (see discovery.py)
- Serve published client updates over HTTP from updates/ so Teacher/ICT/
  Student self-update without anyone re-running the installer everywhere
  (see updater.py)
"""

from __future__ import annotations

import os
import sys

# PyInstaller's --windowed build has no console, so sys.stdout/stderr are
# None. Anything that writes to them (our own print() calls below, the
# logging.StreamHandler() in setup_logging(), library internals) then
# crashes with an unhandled AttributeError before anyone can see why.
# Same fix as receiver.py's module docstring explains; harmless no-op
# when there IS a real console (e.g. running `python server.py` from a
# terminal during development).
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

import functools
import http.server
import json
import logging
import logging.handlers
import socket
import subprocess
import threading
from typing import Optional

import config
import discovery
import request_service
from database import DatabaseManager
from network import MessageReader, send_message

UPDATES_DIR = os.path.join(config.BASE_DIR, "updates")
os.makedirs(UPDATES_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging() -> None:
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    handler = logging.handlers.RotatingFileHandler(
        os.path.join(config.LOGS_DIR, "server.log"),
        maxBytes=1_000_000, backupCount=3, encoding="utf-8",
    )
    logging.basicConfig(level=logging.INFO, format=fmt,
                        handlers=[handler, logging.StreamHandler()])


logger = logging.getLogger("clpms.server")


def get_lan_ip() -> str:
    """Best-effort guess at this machine's real LAN IP - the address other
    computers should actually use to reach this server. "0.0.0.0" (what
    the server binds to, meaning "every network interface") is correct
    for the server itself but isn't something a client can connect to,
    which is a confusing enough distinction that it's worth spelling out
    at startup rather than just logging the bind address alone.

    Opens a UDP "connection" to a public address - no packet is actually
    sent (UDP has no handshake), this just asks the OS which local
    interface/IP it would use for outbound traffic, which is the
    standard portable way to find the "primary" LAN IP without extra
    dependencies."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


FIREWALL_RULE_NAME = "Julinote Server"
FIREWALL_RULE_NAME_UDP = "Julinote Server (Discovery)"


def ensure_firewall_rule() -> None:
    """Best-effort: open this server's ports in Windows Defender Firewall
    so other computers can reach it without anyone manually clicking
    through a firewall prompt or an admin adding a rule by hand (the old
    workaround, see README Troubleshooting).

    This is pure convenience, not a requirement - netsh needs an elevated
    (Administrator) process to add rules. If the server isn't running
    elevated, the add silently fails and this just logs a hint; existing
    functionality (LAN discovery, direct connections once the rule
    exists) is unaffected either way. No-op outside Windows."""
    if sys.platform != "win32":
        return
    # netsh is a console app - launching it from this --windowed,
    # console-free process would otherwise briefly flash a console
    # window on every startup, defeating the point of running invisibly.
    no_window = subprocess.CREATE_NO_WINDOW
    try:
        existing = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name={FIREWALL_RULE_NAME}"],
            capture_output=True, text=True, timeout=5, creationflags=no_window,
        )
        if "No rules match" not in existing.stdout:
            return  # already present from a previous elevated run/install
        tcp = subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             f"name={FIREWALL_RULE_NAME}", "dir=in", "action=allow",
             "protocol=TCP",
             f"localport={config.SERVER_PORT},{config.UPDATE_HTTP_PORT}"],
            capture_output=True, text=True, timeout=5, creationflags=no_window,
        )
        subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             f"name={FIREWALL_RULE_NAME_UDP}", "dir=in", "action=allow",
             "protocol=UDP", f"localport={config.DISCOVERY_PORT}"],
            capture_output=True, text=True, timeout=5, creationflags=no_window,
        )
        if tcp.returncode == 0:
            logger.info("Added Windows Firewall rule '%s' (TCP %s/%s, UDP %s)",
                        FIREWALL_RULE_NAME, config.SERVER_PORT,
                        config.UPDATE_HTTP_PORT, config.DISCOVERY_PORT)
        else:
            logger.warning(
                "Could not add Windows Firewall rule automatically (%s). "
                "Other computers may not be able to connect until it's "
                "added - run server.exe as Administrator once, or add an "
                "inbound rule for TCP %s/%s and UDP %s by hand.",
                tcp.stderr.strip() or "insufficient permissions",
                config.SERVER_PORT, config.UPDATE_HTTP_PORT,
                config.DISCOVERY_PORT)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Firewall rule check/add failed: %s", exc)


# ---------------------------------------------------------------------------
# Connected-client bookkeeping
# ---------------------------------------------------------------------------

class ClientConnection:
    """One connected client (teacher app or ICT receiver)."""

    def __init__(self, sock: socket.socket, address):
        self.sock = sock
        self.address = address
        self.role: str = "unknown"
        self.name: str = ""
        self._send_lock = threading.Lock()

    def send(self, message: dict) -> bool:
        with self._send_lock:
            try:
                send_message(self.sock, message)
                return True
            except OSError:
                return False

    def __repr__(self):
        return f"<Client {self.role} {self.name} {self.address}>"


class ClientRegistry:
    """Thread-safe set of connected clients with broadcast helpers."""

    def __init__(self):
        self._clients: set[ClientConnection] = set()
        self._lock = threading.Lock()

    def add(self, client: ClientConnection) -> None:
        with self._lock:
            self._clients.add(client)

    def remove(self, client: ClientConnection) -> None:
        with self._lock:
            self._clients.discard(client)

    def broadcast(self, role: str, message: dict) -> int:
        """Send a message to every client with the given role.
        Returns the number of clients that received it."""
        with self._lock:
            targets = [c for c in self._clients if c.role == role]
        delivered = 0
        for client in targets:
            if client.send(message):
                delivered += 1
        return delivered


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

class RequestHandler:
    """Translates incoming messages into database operations and
    pushes real-time updates to the relevant clients."""

    def __init__(self, db: DatabaseManager, registry: ClientRegistry):
        self.db = db
        self.registry = registry

    def handle(self, client: ClientConnection, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "register":
            client.role = msg.get("role", "unknown")
            client.name = msg.get("name", "")
            if client.role == "teacher" and msg.get("subject"):
                self.db.upsert_teacher(client.name, msg["subject"])
            client.send({"type": "registered"})
            logger.info("Registered %s", client)

        elif mtype == "new_request":
            self._handle_new_request(client, msg)

        elif mtype == "recommend":
            self._handle_recommend(client, msg)

        elif mtype == "decision":
            self._handle_decision(client, msg)

        elif mtype == "fetch_requests":
            items = self.db.list_requests(
                status=msg.get("status"), search=msg.get("search", ""),
                teacher=msg.get("teacher"),
                admission_number=msg.get("admission_number"),
            )
            client.send({"type": "requests_list",
                         "data": [r.to_dict() for r in items]})

        elif mtype == "fetch_stats":
            client.send({"type": "stats", "data": self.db.statistics(
                teacher=msg.get("teacher"),
                admission_number=msg.get("admission_number"),
            )})

        elif mtype == "fetch_teachers":
            client.send({"type": "teachers_list", "data": self.db.list_teachers()})

        elif mtype == "ping":
            client.send({"type": "pong"})

        elif mtype == "check_version":
            client.send(self._version_info(msg))

        else:
            client.send({"type": "error",
                         "message": f"Unknown message type: {mtype}"})

    # ------------------------------------------------------------------

    def _version_info(self, msg: dict) -> dict:
        """Compare a client's reported version/app against updates/latest.json
        (if published) and tell it whether a newer build is available.
        Missing manifest just means "no update available" - never an error,
        since not every server will have published one."""
        app = msg.get("app", "")
        current_version = msg.get("version", "")
        manifest_path = os.path.join(UPDATES_DIR, "latest.json")
        try:
            with open(manifest_path, "r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {"type": "version_info", "update_available": False}

        latest_version = manifest.get("version", "")
        app_info = manifest.get(app)
        if not app_info or not latest_version or latest_version == current_version:
            return {"type": "version_info", "update_available": False,
                    "latest_version": latest_version}

        return {
            "type": "version_info",
            "update_available": True,
            "latest_version": latest_version,
            "file": app_info.get("file", ""),
            "sha256": app_info.get("sha256", ""),
        }

    def _handle_new_request(self, client: ClientConnection, msg: dict) -> None:
        result = request_service.create_request(self.db, msg.get("data", {}))
        if not result.ok:
            client.send({"type": "error", "message": result.error})
            return

        req = result.request
        client.send({"type": "request_saved", "data": req.to_dict()})
        delivered = self.registry.broadcast(
            result.target_role, {"type": "incoming_request", "data": req.to_dict()}
        )
        logger.info("Request %s pushed to %d %s client(s)",
                    req.request_uid, delivered, result.target_role)

    def _handle_recommend(self, client: ClientConnection, msg: dict) -> None:
        result = request_service.recommend(
            self.db, request_uid=msg.get("request_uid", ""),
            recommendation=msg.get("recommendation"),
            remarks=msg.get("remarks") or "",
            recommended_by=msg.get("recommended_by") or client.name,
        )
        if not result.ok:
            client.send({"type": "error", "message": result.error})
            return

        updated = result.request
        client.send({"type": "recommendation_saved", "data": updated.to_dict()})
        delivered = self.registry.broadcast(
            "ict", {"type": "incoming_request", "data": updated.to_dict()}
        )
        self.registry.broadcast(
            "student", {"type": "status_update", "data": updated.to_dict()}
        )
        logger.info("Recommendation %s for %s pushed to %d ICT receiver(s)",
                    updated.recommendation, updated.request_uid, delivered)

    def _handle_decision(self, client: ClientConnection, msg: dict) -> None:
        result = request_service.decide(
            self.db, request_uid=msg.get("request_uid", ""),
            status=msg.get("status"),
            approved_by=msg.get("approved_by") or client.name,
            remarks=msg.get("remarks") or "",
        )
        if not result.ok:
            client.send({"type": "error", "message": result.error})
            return

        # Confirm to the ICT receiver and notify teacher + student clients
        updated = result.request
        client.send({"type": "status_update", "data": updated.to_dict()})
        delivered_teacher = self.registry.broadcast(
            "teacher", {"type": "status_update", "data": updated.to_dict()}
        )
        delivered_student = self.registry.broadcast(
            "student", {"type": "status_update", "data": updated.to_dict()}
        )
        logger.info("Decision %s for %s pushed to %d teacher / %d student client(s)",
                    updated.status, updated.request_uid, delivered_teacher, delivered_student)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class CLPMSServer:
    def __init__(self,
                 host: str = config.SERVER_BIND_HOST,
                 port: int = config.SERVER_PORT):
        self.host = host
        self.port = port
        self.db = DatabaseManager()
        self.registry = ClientRegistry()
        self.handler = RequestHandler(self.db, self.registry)
        self._server_sock: Optional[socket.socket] = None
        self._running = False
        self._discovery_stop = threading.Event()
        self._update_server: Optional[http.server.ThreadingHTTPServer] = None

    def start(self) -> None:
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            # SO_REUSEADDR on Windows (unlike Linux/macOS) lets a second
            # process silently bind this same port while the first is
            # still listening, instead of raising an error - two
            # unsynchronized servers then split incoming connections
            # between them with neither side ever finding out.
            # SO_EXCLUSIVEADDRUSE restores the "second launch fails
            # loudly" behaviour so that gets caught below instead of
            # causing a silent split-brain where real-time pushes
            # randomly stop arriving depending which instance a client
            # happened to land on.
            self._server_sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self._server_sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._server_sock.bind((self.host, self.port))
        except OSError as exc:
            logger.error("Could not bind %s:%s (%s) - another Julinote "
                        "Server is almost certainly already running. Only "
                        "one instance can run at a time; close it first.",
                        self.host, self.port, exc)
            print(f"\nCould not start: port {self.port} is already in use "
                  f"- another Julinote Server is probably already "
                  f"running (check the system tray / Task Manager). Close "
                  f"it before starting a new one.\n")
            self._server_sock.close()
            self._server_sock = None
            self.db.close()
            return
        self._server_sock.listen(20)
        self._running = True
        logger.info("CLPMS server listening on %s:%s (accepting connections "
                    "on every network interface on this machine)",
                    self.host, self.port)
        logger.info(">>> Other computers should connect using THIS address: "
                    "%s:%s <<<", get_lan_ip(), self.port)

        ensure_firewall_rule()

        threading.Thread(target=discovery.run_responder,
                         args=(self._discovery_stop,), daemon=True,
                         name="discovery-responder").start()

        handler_cls = functools.partial(
            http.server.SimpleHTTPRequestHandler, directory=UPDATES_DIR)
        self._update_server = http.server.ThreadingHTTPServer(
            ("0.0.0.0", config.UPDATE_HTTP_PORT), handler_cls)
        threading.Thread(target=self._update_server.serve_forever,
                         daemon=True, name="update-http-server").start()
        logger.info("Serving updates from %s on port %d",
                    UPDATES_DIR, config.UPDATE_HTTP_PORT)

        try:
            while self._running:
                sock, addr = self._server_sock.accept()
                client = ClientConnection(sock, addr)
                threading.Thread(target=self._client_loop, args=(client,),
                                 daemon=True,
                                 name=f"client-{addr[0]}:{addr[1]}").start()
        except KeyboardInterrupt:
            logger.info("Shutting down (Ctrl+C)")
        finally:
            self.stop()

    def stop(self) -> None:
        self._running = False
        self._discovery_stop.set()
        if self._update_server:
            self._update_server.shutdown()
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
        self.db.close()

    # ------------------------------------------------------------------

    def _client_loop(self, client: ClientConnection) -> None:
        logger.info("Connection from %s", client.address)
        self.registry.add(client)
        reader = MessageReader(client.sock)
        try:
            while True:
                msg = reader.read_message()
                if msg is None:
                    break
                self.handler.handle(client, msg)
        except OSError as exc:
            logger.debug("Client %s error: %s", client.address, exc)
        finally:
            self.registry.remove(client)
            try:
                client.sock.close()
            except OSError:
                pass
            logger.info("Disconnected %s", client)


if __name__ == "__main__":
    setup_logging()
    CLPMSServer().start()
