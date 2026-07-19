"""
Julinote - server_settings.py
Shared "how do I reach everyone else" setting for the three client apps
(teacher, ICT receiver, student). Saved locally per machine so nobody
has to edit config.py by hand. Two connection modes are supported (see
config.MODE_SERVER / config.MODE_SHARED_FOLDER):
    server         - connect to server.py over TCP (server_host).
    shared_folder  - no server process; read/write a shared SQLite file
                     directly (shared_db_path). See shared_client.py.

Deliberately stdlib-only (no customtkinter import) so importing this
module doesn't pull CustomTkinter into receiver.py's PyInstaller build,
which is meant to stay a minimal, CTk-free footprint (see receiver.py's
module docstring). The CustomTkinter version of the address dialog
lives in ctk_common.py instead, imported only by teacher.py/student.py;
receiver.py defines its own plain-Tkinter dialog inline.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional

import config

logger = logging.getLogger("julinote.server_settings")

SETTINGS_PATH = os.path.join(config.BASE_DIR, "server_settings.json")


def load_settings() -> dict:
    """Return the full connection settings, tolerating a missing or
    corrupt file (defaults to server mode, nothing configured) and an
    old-format file that only ever had "server_host"."""
    data = {}
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            logger.exception("Failed to read server settings")
    return {
        "mode": data.get("mode") or config.MODE_SERVER,
        "server_host": (data.get("server_host") or "").strip() or None,
        "shared_db_path": (data.get("shared_db_path") or "").strip() or None,
    }


def save_settings(settings: dict) -> None:
    with open(SETTINGS_PATH, "w", encoding="utf-8") as fh:
        json.dump({
            "mode": settings.get("mode") or config.MODE_SERVER,
            "server_host": settings.get("server_host") or "",
            "shared_db_path": settings.get("shared_db_path") or "",
        }, fh, indent=2)


def load_mode() -> str:
    return load_settings()["mode"]


def load_shared_db_path() -> Optional[str]:
    return load_settings()["shared_db_path"]


def load_server_host() -> Optional[str]:
    """Return the saved server address, or None if never set."""
    return load_settings()["server_host"]


def save_server_host(host: str) -> None:
    settings = load_settings()
    settings["server_host"] = host
    save_settings(settings)
