"""
CLPMS - Computer Laboratory Permission Management System
config.py - Central configuration for server, teacher client and ICT receiver.

Editing SERVER_HOST below is normally NOT necessary: server.py always
binds every interface (SERVER_BIND_HOST = "0.0.0.0") and answers LAN
discovery broadcasts (see discovery.py), so clients find it automatically
via network.py's ReconnectingClient and remember it in
server_settings.json. SERVER_HOST here is only the last-resort default
used before a client has ever discovered or been told a server address -
e.g. on networks where broadcast can't reach (VLANs, Wi-Fi client
isolation), where server_settings.py / the in-app "Server Settings"
dialog is the supported manual fallback instead.
"""

import os
import sys


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def app_dir() -> str:
    """Return the directory the application runs from - where writable
    files (database, logs, profiles) belong.

    Works both when running from source and when frozen with PyInstaller.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_dir() -> str:
    """Return the directory bundled read-only resources (icons, etc.)
    actually live in. Different from app_dir() when frozen: PyInstaller's
    --add-data unpacks into sys._MEIPASS (onefile) or an internal
    subfolder (onedir) rather than necessarily next to the exe, and that
    layout has changed between PyInstaller versions - reading it off
    sys._MEIPASS (which PyInstaller always sets correctly at runtime)
    avoids hardcoding an assumption about where that ends up."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", app_dir())
    return app_dir()


BASE_DIR = app_dir()
DATABASE_DIR = os.path.join(BASE_DIR, "database")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
ASSETS_DIR = os.path.join(resource_dir(), "assets")

os.makedirs(DATABASE_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)

DATABASE_PATH = os.path.join(DATABASE_DIR, "clpms.db")
STUDENT_PROFILE_PATH = os.path.join(BASE_DIR, "student_profile.json")
TEACHER_PROFILE_PATH = os.path.join(BASE_DIR, "teacher_profile.json")

ICON_ICO_PATH = os.path.join(ASSETS_DIR, "icons", "julinote.ico")
ICON_PNG_PATH = os.path.join(ASSETS_DIR, "icons", "julinote.png")

# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

# Bind address used by server.py
SERVER_BIND_HOST = "0.0.0.0"

# Address the teacher app and ICT receiver connect to.
# CHANGE THIS to the LAN IP of the server machine.
SERVER_HOST = "127.0.0.1"

SERVER_PORT = 5555

# Seconds between automatic reconnection attempts for clients
RECONNECT_DELAY = 5

# Socket receive buffer
RECV_BUFFER = 4096

# LAN auto-discovery: clients broadcast DISCOVERY_MAGIC on this UDP port
# and the server answers with DISCOVERY_REPLY_PREFIX, so nobody has to
# type in the server's IP address by hand. Same-subnet broadcast only.
DISCOVERY_PORT = 55556
DISCOVERY_MAGIC = "JULINOTE_DISCOVER"
DISCOVERY_REPLY_PREFIX = "JULINOTE_SERVER:"

# ---------------------------------------------------------------------------
# Connection mode: TCP server (default) or a shared-folder SQLite file
# ---------------------------------------------------------------------------

# "server": connect to server.py over TCP (see network.py, discovery.py).
# "shared_folder": no server process at all - every app reads/writes the
# same SQLite file directly on a pre-existing network share, avoiding any
# need for a firewall rule (see shared_client.py). Picked per-machine via
# the Server Settings dialog and persisted in server_settings.json.
MODE_SERVER = "server"
MODE_SHARED_FOLDER = "shared_folder"

# How often shared-folder-mode clients re-poll the database for changes
# made by other apps, in seconds - there's no push in this mode.
SHARED_MODE_POLL_SECONDS = 3

# SQLite over a network share (SMB) doesn't reliably honour locks the way
# SQLite wants, so concurrent writers can hit "database is locked" more
# often than on a local disk. These give write attempts a chance to
# retry instead of failing immediately.
SHARED_MODE_BUSY_TIMEOUT_MS = 5000
SHARED_MODE_MAX_RETRIES = 5
SHARED_MODE_RETRY_BASE_DELAY = 0.2

# How many of the most recent rows shared-folder-mode clients scan each
# poll to detect status changes (vs. brand-new rows, which are detected
# separately). A change older than this window still surfaces on the
# next periodic AUTO_REFRESH_MS fetch, just not as an instant popup.
SHARED_MODE_TRACK_LIMIT = 300

# ---------------------------------------------------------------------------
# Versioning / auto-update
# ---------------------------------------------------------------------------

# One version for the whole suite - bump by hand when publishing a release
# (see installer/build.ps1's publish-update step and updater.py).
APP_VERSION = "1.0.0"

# The server also serves the contents of its updates/ folder as plain
# static files over HTTP on this port, so clients can download new
# versions over the same LAN they already use for the TCP protocol.
UPDATE_HTTP_PORT = 5557

# Message framing: every message is a single JSON object terminated by "\n"
MESSAGE_TERMINATOR = "\n"

# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

APP_NAME = "Julinote"
APP_TITLE = "Julinote — Computer Laboratory Permission Management System"
SCHOOL_NAME = "Secondary School - Tanzania"

# Last-resort label only - not a real teacher identity. Each teacher.py
# instance now signs in with its own name/subject (see teacher.py's
# TeacherProfileDialog); this is just what request_service.recommend()
# falls back to if "recommended_by" is somehow still blank.
FALLBACK_TEACHER_NAME = "Teacher"

STATUS_PENDING_TEACHER = "Pending Teacher"   # awaiting teacher recommendation
STATUS_PENDING_ICT = "Pending ICT"           # awaiting ICT's final decision
STATUS_APPROVED = "Approved"
STATUS_DENIED = "Denied"
ALL_STATUSES = (STATUS_PENDING_TEACHER, STATUS_PENDING_ICT,
                STATUS_APPROVED, STATUS_DENIED)

# Who created the request
ORIGIN_STUDENT = "student"
ORIGIN_TEACHER = "teacher_self"

# Where the student chose to send it (or where a teacher's own booking goes)
ROUTE_TEACHER = "teacher"
ROUTE_ICT_DIRECT = "ict_direct"

CLASSES = ["Form I", "Form II", "Form III", "Form IV", "Form V", "Form VI"]
LABS = ["Lab 1", "Lab 2", "Lab 3"]
DURATIONS = ["30 minutes", "45 minutes", "1 hour", "1.5 hours", "2 hours"]

# UI
THEME_MODE_DEFAULT = "dark"          # "dark" or "light"
ACCENT_COLOR = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
SUCCESS_COLOR = "#16a34a"
DANGER_COLOR = "#dc2626"
WARNING_COLOR = "#d97706"

AUTO_REFRESH_MS = 15000              # dashboard auto refresh interval

# Sound (Windows only, uses winsound - stdlib)
ENABLE_SOUNDS = True
