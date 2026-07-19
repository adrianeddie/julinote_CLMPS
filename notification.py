"""
CLPMS - notification.py
Desktop notifications (Plyer) and notification sounds (winsound on Windows).
Falls back silently on platforms without these features so the code
also runs on Linux/macOS during development.
"""

from __future__ import annotations

import logging
import sys
import threading

import config

logger = logging.getLogger("clpms.notification")

try:
    from plyer import notification as _plyer_notification
    _PLYER_OK = True
except Exception:  # plyer missing or backend unavailable
    _PLYER_OK = False
    logger.warning("Plyer unavailable - desktop notifications disabled")

if sys.platform == "win32":
    try:
        import winsound
        _SOUND_OK = True
    except ImportError:
        _SOUND_OK = False
else:
    _SOUND_OK = False


def notify(title: str, message: str, timeout: int = 8) -> None:
    """Show a native desktop notification (non-blocking)."""
    if not _PLYER_OK:
        logger.info("NOTIFY: %s - %s", title, message)
        return

    def _worker():
        try:
            _plyer_notification.notify(
                title=title,
                message=message[:250],           # Windows toast length limit
                app_name=config.APP_NAME,
                timeout=timeout,
            )
        except Exception:
            logger.exception("Notification failed")

    threading.Thread(target=_worker, daemon=True).start()


def play_sound(kind: str = "info") -> None:
    """Play a short system sound. kind: 'info' | 'success' | 'error'."""
    if not (config.ENABLE_SOUNDS and _SOUND_OK):
        return

    alias = {
        "info": "SystemAsterisk",
        "success": "SystemExclamation",
        "error": "SystemHand",
    }.get(kind, "SystemAsterisk")

    def _worker():
        try:
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()
