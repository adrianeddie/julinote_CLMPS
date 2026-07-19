"""
Julinote - updater.py
Self-update for the three client apps (teacher/student/receiver). The
server hosts new releases over plain HTTP (see server.py); this module
downloads and applies them. Stdlib-only, reusable by all three apps -
same pattern as discovery.py / server_settings.py.

Update flow:
    1. The app sends {"type": "check_version", ...} over its existing
       ReconnectingClient connection and gets back a "version_info" reply
       (see server.py) naming a newer version, a filename, and a sha256.
    2. download_update() fetches that file to a temp location, verifying
       the checksum before accepting it.
    3. apply_update_and_restart() is called only once the user clicks
       "Restart to Update" - it stages the new files, then hands off to a
       small generated .bat helper that waits for this process to exit,
       copies the new files over the install directory (robocopy, bundled
       with Windows - no hand-rolled recursive overwrite logic), and
       relaunches the app.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

import config

logger = logging.getLogger("julinote.updater")


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_update(url: str, expected_sha256: str) -> Optional[Path]:
    """Download the update zip to a temp file and verify its checksum.
    Returns the temp file path on success, or None on any failure (bad
    download, checksum mismatch, network error) - never hands back a
    file that hasn't been verified."""
    fd, tmp_path = tempfile.mkstemp(prefix="julinote_update_", suffix=".zip")
    os.close(fd)
    tmp = Path(tmp_path)
    try:
        with urllib.request.urlopen(url, timeout=30) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
    except OSError:
        logger.exception("Update download failed: %s", url)
        tmp.unlink(missing_ok=True)
        return None

    actual = _sha256_of(tmp)
    if actual.lower() != expected_sha256.lower():
        logger.error("Update checksum mismatch for %s: expected %s, got %s",
                     url, expected_sha256, actual)
        tmp.unlink(missing_ok=True)
        return None

    logger.info("Downloaded and verified update from %s", url)
    return tmp


def apply_update_and_restart(zip_path: Path) -> None:
    """Stage the downloaded update and hand off to a helper script that
    waits for this process to exit, copies the new files over the
    current install directory, and relaunches the app. Call this only
    right before closing the app - it does not return meaningfully."""
    install_dir = Path(config.BASE_DIR)
    exe_path = Path(sys.executable)
    staging_dir = Path(tempfile.mkdtemp(prefix="julinote_update_staged_"))

    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(staging_dir)

    bat_fd, bat_path = tempfile.mkstemp(prefix="julinote_update_", suffix=".bat")
    os.close(bat_fd)
    script = (
        "@echo off\r\n"
        "timeout /t 2 /nobreak > nul\r\n"
        f'robocopy "{staging_dir}" "{install_dir}" /E /IS /IT /NFL /NDL /NJH /NJS\r\n'
        f'start "" "{exe_path}"\r\n'
        f'rmdir /s /q "{staging_dir}"\r\n'
        f'del "{zip_path}"\r\n'
        'del "%~f0"\r\n'
    )
    with open(bat_path, "w", encoding="utf-8") as fh:
        fh.write(script)

    logger.info("Launching update helper, relaunching %s", exe_path)
    subprocess.Popen(
        ["cmd", "/c", bat_path],
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
        close_fds=True,
    )
