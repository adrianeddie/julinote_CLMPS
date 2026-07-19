"""
Julinote - discovery.py
LAN auto-discovery so client apps don't need the server's IP typed in by
hand. Same-subnet UDP broadcast only (won't cross VLANs or Wi-Fi networks
with client isolation enabled) - manual entry via server_settings.py
remains available as a fallback for those cases.

Stdlib-only (socket) - safe to import from receiver.py, which stays
deliberately CustomTkinter-free (see receiver.py's module docstring);
this has nothing to do with that concern either way.
"""

from __future__ import annotations

import logging
import socket
import threading
from typing import Optional

import config

logger = logging.getLogger("julinote.discovery")


def find_server(timeout: float = 1.5) -> Optional[str]:
    """Broadcast a discovery request on the LAN and return the IP of
    whichever server answers first, or None if nothing replies in time."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.sendto(config.DISCOVERY_MAGIC.encode(),
                   ("<broadcast>", config.DISCOVERY_PORT))
        while True:
            data, addr = sock.recvfrom(1024)
            if data.decode(errors="ignore").startswith(config.DISCOVERY_REPLY_PREFIX):
                return addr[0]
    except (socket.timeout, OSError):
        return None
    finally:
        sock.close()


def run_responder(stop_event: threading.Event) -> None:
    """Blocking loop: answer discovery broadcasts with this machine's
    presence. Run in a background daemon thread by the server; exits
    once stop_event is set."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", config.DISCOVERY_PORT))
        sock.settimeout(1.0)
    except OSError:
        logger.exception("Could not bind discovery UDP port %d",
                         config.DISCOVERY_PORT)
        return

    logger.info("Discovery responder listening on UDP port %d",
               config.DISCOVERY_PORT)
    while not stop_event.is_set():
        try:
            data, addr = sock.recvfrom(1024)
        except socket.timeout:
            continue
        except OSError:
            break
        if data.decode(errors="ignore") == config.DISCOVERY_MAGIC:
            try:
                sock.sendto(config.DISCOVERY_REPLY_PREFIX.encode(), addr)
            except OSError:
                pass
    sock.close()
