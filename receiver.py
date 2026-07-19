"""
CLPMS - receiver.py
Lightweight ICT Department notification receiver.

    python receiver.py            (or pythonw receiver.py to run silently)

Design goals:
- Tiny footprint: standard-library Tkinter only for popups (no CustomTkinter),
  the process idles in the system with near-zero CPU (event driven sockets +
  Tk event loop, no polling loops with busy waits).
- Connects to the CLPMS server over TCP and auto-reconnects.
- On every incoming request: plays a sound, shows a desktop notification and
  opens a small always-on-top popup with APPROVE / DENY buttons.
- The main history window stays hidden day-to-day; it's reachable via a
  system tray icon (right-click for Show History / Server Settings / Quit,
  double-click to show history directly).

Auto-start with Windows:
    The installer's "Start ICT Receiver automatically with Windows" option
    handles this. To do it by hand instead: copy a shortcut of receiver.exe
    into  shell:startup   (Win+R -> shell:startup).
"""

from __future__ import annotations

import os
import sys

# PyInstaller's --windowed build has no console, so sys.stdout/stderr are
# None. Anything that writes to them (pystray/PIL internals, a stray
# warnings.warn(), etc.) then crashes with an unhandled AttributeError
# before our own logging is even configured. Give them harmless sinks.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

import logging
import logging.handlers
import queue
import threading
import tkinter as tk
import tkinter.messagebox as messagebox
from tkinter import ttk
from typing import List

import config
import notification
import server_settings
import network
import updater
import window_sizing

try:
    import pystray
    from PIL import Image, ImageDraw
    _TRAY_OK = True
except Exception:  # pystray/Pillow missing
    _TRAY_OK = False

logger = logging.getLogger("clpms.receiver")
if not _TRAY_OK:
    logger.warning("pystray unavailable - no system tray icon; the history "
                   "window will only be reachable via the popup Approve/Deny "
                   "flow")

ICT_NAME = "ICT Department"


MODE_LABEL_SERVER = "Network Server"
MODE_LABEL_SHARED = "Shared Folder"


class ServerAddressDialog(tk.Toplevel):
    """Plain-Tkinter connection-settings prompt (receiver.py is
    deliberately CustomTkinter-free — see module docstring — so this
    doesn't reuse ctk_common.ServerAddressDialog, which is CTk-based, but
    mirrors its two connection modes: server.py over the LAN, or a
    shared database file with no server/firewall involved at all)."""

    def __init__(self, master, existing: dict | None = None):
        super().__init__(master)
        self.title(f"{config.APP_NAME} — Connection Settings")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.configure(bg="#111827")
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # must Save to close
        self.result: dict | None = None
        existing = existing or {}
        self._server_host = existing.get("server_host") or ""
        self._shared_db_path = existing.get("shared_db_path") or ""

        w, h = 400, 320
        self.update_idletasks()
        x = (self.winfo_screenwidth() - w) // 2
        y = (self.winfo_screenheight() - h) // 2
        self.geometry(f"{w}x{h}+{x}+{y}")

        tk.Label(self, text="How should this app connect?",
                 font=("Segoe UI", 13, "bold"),
                 bg="#111827", fg="#f9fafb").pack(pady=(20, 6))
        tk.Label(self, text="Ask your ICT Department which option to use.",
                 font=("Segoe UI", 10), bg="#111827", fg="#9ca3af",
                 justify="center").pack(pady=(0, 10))

        self.mode_var = tk.StringVar(
            value=MODE_LABEL_SHARED if existing.get("mode") == config.MODE_SHARED_FOLDER
            else MODE_LABEL_SERVER)
        mode_frame = tk.Frame(self, bg="#111827")
        mode_frame.pack(pady=(0, 10))
        for label in (MODE_LABEL_SERVER, MODE_LABEL_SHARED):
            tk.Radiobutton(
                mode_frame, text=label, value=label, variable=self.mode_var,
                command=self._on_mode_changed, font=("Segoe UI", 10),
                bg="#111827", fg="#f9fafb", selectcolor="#1f2937",
                activebackground="#111827", activeforeground="#f9fafb",
                highlightthickness=0).pack(side="left", padx=8)

        self._server_frame = tk.Frame(self, bg="#111827")
        tk.Label(self._server_frame, text="Server IP Address",
                 font=("Segoe UI", 9), bg="#111827", fg="#9ca3af"
                 ).pack(anchor="w")
        self.entry_host = tk.Entry(self._server_frame, font=("Segoe UI", 11),
                                   width=28, bg="#1f2937", fg="#f9fafb",
                                   insertbackground="#f9fafb", relief="flat")
        self.entry_host.pack(pady=(2, 0), ipady=4, fill="x")
        self.entry_host.insert(0, self._server_host)

        self._shared_frame = tk.Frame(self, bg="#111827")
        tk.Label(self._shared_frame, text="Shared Database File",
                 font=("Segoe UI", 9), bg="#111827", fg="#9ca3af"
                 ).pack(anchor="w")
        path_row = tk.Frame(self._shared_frame, bg="#111827")
        path_row.pack(fill="x", pady=(2, 0))
        self.entry_path = tk.Entry(path_row, font=("Segoe UI", 11),
                                   bg="#1f2937", fg="#f9fafb",
                                   insertbackground="#f9fafb", relief="flat")
        self.entry_path.pack(side="left", ipady=4, fill="x", expand=True)
        self.entry_path.insert(0, self._shared_db_path)
        tk.Button(path_row, text="Browse…", font=("Segoe UI", 9),
                  bg="#374151", fg="white", relief="flat", cursor="hand2",
                  command=self._browse).pack(side="left", padx=(6, 0))
        tk.Label(self._shared_frame,
                 text="Use the full \\\\server\\share\\... path, not a "
                      "mapped drive letter.",
                 font=("Segoe UI", 8), bg="#111827", fg="#6b7280",
                 wraplength=340, justify="left").pack(anchor="w", pady=(4, 0))

        for frame in (self._server_frame, self._shared_frame):
            frame.pack(padx=24, fill="x")
        self._on_mode_changed()

        tk.Button(self, text="Save", font=("Segoe UI", 10, "bold"),
                  bg="#2563eb", fg="white", activebackground="#1d4ed8",
                  relief="flat", cursor="hand2", width=20,
                  command=self._save).pack(pady=18)

    def _on_mode_changed(self) -> None:
        if self.mode_var.get() == MODE_LABEL_SHARED:
            self._server_frame.pack_forget()
            self._shared_frame.pack(padx=24, fill="x")
        else:
            self._shared_frame.pack_forget()
            self._server_frame.pack(padx=24, fill="x")

    def _browse(self) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="Select the shared database file",
            filetypes=[("Julinote database", "*.db"), ("All files", "*.*")])
        if path:
            self.entry_path.delete(0, "end")
            self.entry_path.insert(0, path)

    def _save(self) -> None:
        shared_mode = self.mode_var.get() == MODE_LABEL_SHARED
        if shared_mode:
            path = self.entry_path.get().strip()
            if not path:
                messagebox.showwarning(
                    config.APP_NAME, "Please choose the shared database file.")
                return
            self._shared_db_path = path
        else:
            host = self.entry_host.get().strip()
            if not host:
                messagebox.showwarning(
                    config.APP_NAME, "Please enter the server's IP address.")
                return
            self._server_host = host

        self.result = {
            "mode": config.MODE_SHARED_FOLDER if shared_mode else config.MODE_SERVER,
            "server_host": self._server_host,
            "shared_db_path": self._shared_db_path,
        }
        self.destroy()


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(
        os.path.join(config.LOGS_DIR, "receiver.log"),
        maxBytes=300_000, backupCount=2, encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[handler],
    )


# ---------------------------------------------------------------------------
# Approve/Deny popup
# ---------------------------------------------------------------------------

class RequestPopup(tk.Toplevel):
    """Always-on-top popup shown for each incoming permission request."""

    def __init__(self, master: "ReceiverApp", data: dict):
        super().__init__(master)
        self.app = master
        self.data = data

        self.title(f"{config.APP_NAME} — Permission Request")
        self.attributes("-topmost", True)
        # Resizable (not fixed-size): the content below - especially the
        # 3 extra rows added when a teacher recommendation is attached,
        # plus however many lines the wrapped text wraps to - varies in
        # height per request. A fixed guessed size clipped the APPROVE/
        # DENY buttons whenever real content ran taller than the guess;
        # sizing from actual content (_fit_to_content, called after all
        # widgets exist) fixes that, and staying resizable is a safety
        # net for the rare case content is taller than the screen.
        self.resizable(True, True)
        self.configure(bg="#111827")
        has_recommendation = bool(data.get("recommendation"))

        header = tk.Label(self, text="🔔  New Lab Permission Request",
                          font=("Segoe UI", 13, "bold"),
                          bg="#111827", fg="#f9fafb")
        header.pack(pady=(16, 8))

        body = tk.Frame(self, bg="#111827")
        body.pack(fill="both", expand=True, padx=22)

        fields = [
            ("Student Name", data.get("student_name", "")),
            ("Class", data.get("student_class", "")),
            ("Admission Number", data.get("admission_number", "")),
            ("Reason", data.get("reason", "")),
            ("Duration", data.get("duration", "")),
            ("Lab", data.get("lab", "")),
            ("Teacher", data.get("teacher", "")),
            ("Date / Time", data.get("date_requested", "")),
        ]
        if has_recommendation:
            fields.extend([
                ("Teacher Recommendation", data.get("recommendation", "")),
                ("Teacher Remarks", data.get("recommendation_remarks", "")),
                ("Recommended By", data.get("recommended_by", "")),
            ])
        for r, (label, value) in enumerate(fields):
            tk.Label(body, text=label + ":", font=("Segoe UI", 10, "bold"),
                     bg="#111827", fg="#9ca3af", anchor="w"
                     ).grid(row=r, column=0, sticky="nw", pady=2)
            tk.Label(body, text=value, font=("Segoe UI", 10),
                     bg="#111827", fg="#f9fafb", anchor="w",
                     wraplength=260, justify="left"
                     ).grid(row=r, column=1, sticky="w", padx=(10, 0), pady=2)

        tk.Label(body, text="Remarks (required for Deny):",
                 font=("Segoe UI", 10, "bold"), bg="#111827", fg="#9ca3af",
                 anchor="w").grid(row=len(fields), column=0, columnspan=2,
                                  sticky="w", pady=(10, 2))
        self.remarks_text = tk.Text(body, height=3, width=34,
                                    font=("Segoe UI", 10), bg="#1f2937",
                                    fg="#f9fafb", insertbackground="#f9fafb",
                                    relief="flat")
        self.remarks_text.grid(row=len(fields) + 1, column=0, columnspan=2,
                               sticky="ew", pady=(0, 4))

        buttons = tk.Frame(self, bg="#111827")
        buttons.pack(pady=14)
        tk.Button(buttons, text="✔  APPROVE", width=14,
                  font=("Segoe UI", 10, "bold"),
                  bg="#16a34a", fg="white", activebackground="#15803d",
                  relief="flat", cursor="hand2",
                  command=lambda: self._decide(config.STATUS_APPROVED)
                  ).pack(side="left", padx=8)
        tk.Button(buttons, text="✖  DENY", width=14,
                  font=("Segoe UI", 10, "bold"),
                  bg="#dc2626", fg="white", activebackground="#b91c1c",
                  relief="flat", cursor="hand2",
                  command=lambda: self._decide(config.STATUS_DENIED)
                  ).pack(side="left", padx=8)

        self._fit_to_content(440)

    def _fit_to_content(self, w: int) -> None:
        """Size the window from what was actually built, capped to fit
        the screen, instead of a fixed guess that clips content taller
        than expected (see the resizable() comment in __init__)."""
        self.update_idletasks()
        h = min(self.winfo_reqheight() + 20, self.winfo_screenheight() - 80)
        x = (self.winfo_screenwidth() - w) // 2
        y = (self.winfo_screenheight() - h) // 2
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _decide(self, status: str) -> None:
        remarks = self.remarks_text.get("1.0", "end").strip()
        if status == config.STATUS_DENIED and not remarks:
            messagebox.showwarning(
                config.APP_NAME, "Please provide a reason for the denial.")
            return
        self.app.send_decision(self.data, status, remarks)
        self.destroy()


# ---------------------------------------------------------------------------
# Main (hidden) receiver application
# ---------------------------------------------------------------------------

class ReceiverApp(tk.Tk):
    def __init__(self):
        super().__init__()
        # Small history window; start hidden ("run silently"). Reachable via
        # the system tray icon (see _start_tray) rather than ever staying on
        # screen or in the taskbar.
        try:
            # iconphoto(), not iconbitmap() - see teacher.py's identical
            # comment for why this is the cross-platform-correct choice.
            self._icon_photo = tk.PhotoImage(file=config.ICON_PNG_PATH)
            self.iconphoto(True, self._icon_photo)
        except Exception:
            logger.debug("Could not set window icon", exc_info=True)
        self.title(f"{config.APP_NAME} — ICT Receiver")
        window_sizing.size_to_screen(self, design_width=620, design_height=410,
                                     min_width=500, min_height=350)
        self.withdraw()
        self.protocol("WM_DELETE_WINDOW", self._on_window_close)

        self._history: List[dict] = []
        self._msg_queue: "queue.Queue[dict]" = queue.Queue()
        self._tray_icon = None
        self._downloaded_update = None  # Path once verified and ready to apply

        self._build_history_ui()
        self._start_tray()

        # ReconnectingClient finds the server on the LAN automatically
        # (see network.py); no address needed here.
        self.net_client = network.create_client(
            role="ict", name=ICT_NAME,
            on_message=self._msg_queue.put,
            on_state=lambda ok: self._msg_queue.put(
                {"type": "_connection", "connected": ok}),
        )
        self.net_client.start()
        self.after(150, self._process_queue)

    # ------------------------------------------------------------------
    # System tray icon
    # ------------------------------------------------------------------

    def _start_tray(self) -> None:
        if not _TRAY_OK:
            return

        try:
            image = Image.open(config.ICON_PNG_PATH)
        except (OSError, FileNotFoundError):
            # Same shape as the bundled asset (see assets/icons/ and the
            # generator that made it) - only used if that file's missing.
            logger.warning("Tray icon asset missing, drawing a fallback")
            image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            draw.ellipse((2, 2, 61, 61), fill="#2563eb")
            draw.rectangle((18, 18, 45, 45), fill="#f9fafb")

        menu = pystray.Menu(
            pystray.MenuItem("Show History", self._tray_show_history,
                             default=True),
            pystray.MenuItem("Server Settings", self._tray_edit_server_settings),
            pystray.MenuItem("⬇ Update Ready — Restart to Apply",
                             self._tray_restart_update,
                             visible=lambda item: self._downloaded_update is not None),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._tray_quit),
        )
        self._tray_icon = pystray.Icon(
            "julinote_ict", image, f"{config.APP_NAME} — ICT Receiver", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _tray_show_history(self, icon=None, item=None) -> None:
        self.after(0, self._show_history)

    def _show_history(self) -> None:
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(200, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def _tray_edit_server_settings(self, icon=None, item=None) -> None:
        self.after(0, self._edit_server_settings)

    def _tray_quit(self, icon=None, item=None) -> None:
        if self._tray_icon:
            self._tray_icon.stop()
        self.after(0, self._shutdown)

    def _tray_restart_update(self, icon=None, item=None) -> None:
        self.after(0, self._restart_to_update)

    def _on_version_info(self, msg: dict) -> None:
        if not msg.get("update_available") or self._downloaded_update:
            return
        url = (f"http://{self.net_client.host}:{config.UPDATE_HTTP_PORT}/"
               f"{msg['file']}")
        sha256 = msg["sha256"]

        def _download():
            path = updater.download_update(url, sha256)
            if path:
                self._downloaded_update = path
                notification.notify(
                    "Update Ready",
                    "A new version has downloaded. Right-click the tray "
                    "icon and choose \"Restart to Apply\" whenever you're "
                    "ready.")

        threading.Thread(target=_download, daemon=True).start()

    def _restart_to_update(self) -> None:
        if not self._downloaded_update:
            return
        if self._tray_icon:
            self._tray_icon.stop()
        self.net_client.stop()
        updater.apply_update_and_restart(self._downloaded_update)
        self.destroy()

    def _shutdown(self) -> None:
        self.net_client.stop()
        self.destroy()

    def _on_window_close(self) -> None:
        """Closing the history window normally just re-hides it (the tray
        icon is the real way to reach it again). Without a tray icon
        (pystray unavailable), the X button is the only way out, so quit
        for real instead of hiding into an unreachable window."""
        if _TRAY_OK:
            self.withdraw()
        else:
            self._shutdown()

    # ------------------------------------------------------------------

    def _build_history_ui(self) -> None:
        tk.Label(self, text="Session Request History",
                 font=("Segoe UI", 12, "bold")).pack(pady=(12, 6))
        columns = ("uid", "student", "class", "status", "time")
        self.tree = ttk.Treeview(self, columns=columns, show="headings",
                                 height=12)
        for col, text, width in (
            ("uid", "Request ID", 100), ("student", "Student", 160),
            ("class", "Class", 80), ("status", "Status", 90),
            ("time", "Time", 140),
        ):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.status_label = tk.Label(self, text="Connecting…", fg="#d97706")
        self.status_label.pack(pady=(0, 4))

        tk.Button(self, text="Server Settings", font=("Segoe UI", 9),
                  relief="flat", cursor="hand2",
                  command=self._edit_server_settings).pack(pady=(0, 4))

        tk.Label(self, text="UMET Technologies", font=("Segoe UI", 9),
                 fg="gray").pack(pady=(0, 10))

    def _edit_server_settings(self) -> None:
        old_mode = server_settings.load_mode()
        dialog = ServerAddressDialog(self, server_settings.load_settings())
        self.wait_window(dialog)
        if not dialog.result:
            return
        server_settings.save_settings(dialog.result)
        if dialog.result["mode"] != old_mode:
            messagebox.showinfo(
                config.APP_NAME,
                "Connection mode changed - please restart the app for "
                "this to take effect.")
            return
        new_value = (dialog.result["shared_db_path"]
                    if dialog.result["mode"] == config.MODE_SHARED_FOLDER
                    else dialog.result["server_host"])
        self.net_client.set_host(new_value)
        messagebox.showinfo(
            config.APP_NAME,
            "Connection settings updated - reconnecting now.")

    def _add_history(self, data: dict, status: str) -> None:
        self._history.append(data)
        self.tree.insert("", 0, values=(
            data.get("request_uid", ""), data.get("student_name", ""),
            data.get("student_class", ""), status,
            data.get("date_requested", "")))

    # ------------------------------------------------------------------
    # Networking
    # ------------------------------------------------------------------

    def send_decision(self, data: dict, status: str, remarks: str = "") -> None:
        ok = self.net_client.send({
            "type": "decision",
            "request_uid": data.get("request_uid", ""),
            "status": status,
            "approved_by": ICT_NAME,
            "remarks": remarks,
        })
        if ok:
            notification.play_sound(
                "success" if status == config.STATUS_APPROVED else "error")
            # Update the matching history row
            for item in self.tree.get_children():
                if self.tree.item(item, "values")[0] == data.get("request_uid"):
                    values = list(self.tree.item(item, "values"))
                    values[3] = status
                    self.tree.item(item, values=values)
                    break
            logger.info("Decision sent: %s -> %s",
                        data.get("request_uid"), status)
        else:
            notification.notify(
                f"{config.APP_NAME} — Offline",
                "Could not reach the server. The decision was NOT sent. "
                "It will be possible again once the connection is restored.")

    def _process_queue(self) -> None:
        try:
            while True:
                msg = self._msg_queue.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        self.after(150, self._process_queue)

    def _handle(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "_connection":
            connected = msg["connected"]
            self.status_label.config(
                text=f"Connected to {config.APP_NAME} server" if connected
                else "Reconnecting to server…",
                fg="#16a34a" if connected else "#dc2626")
            if connected:
                self.net_client.send({"type": "check_version",
                                     "app": "ict",
                                     "version": config.APP_VERSION})
        elif mtype == "version_info":
            self._on_version_info(msg)
        elif mtype == "incoming_request":
            data = msg.get("data", {})
            logger.info("Incoming request %s", data.get("request_uid"))
            notification.play_sound("info")
            notification.notify(
                "New Lab Permission Request",
                f"{data.get('student_name')} ({data.get('student_class')}) — "
                f"{data.get('reason', '')[:80]}")
            self._add_history(data, config.STATUS_PENDING_ICT)
            RequestPopup(self, data)
        elif mtype == "status_update":
            pass  # confirmation of our own decision; history already updated
        elif mtype == "error":
            messagebox.showerror(config.APP_NAME, msg.get("message", "Unknown error"))

    def destroy(self) -> None:  # graceful shutdown
        self.net_client.stop()
        super().destroy()


if __name__ == "__main__":
    setup_logging()
    ReceiverApp().mainloop()
