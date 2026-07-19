"""
CLPMS - student.py
Economics Student desktop application (CustomTkinter).

    python student.py

Features:
- One-time local profile (Name / Admission Number / Class), saved to
  student_profile.json and reused on every future launch.
- New Request form: reason, duration, lab, and a choice of where the
  request goes — to the Economics Teacher first, or directly to ICT.
- "Pending" / "Approved" / "Denied" / "History" tabs scoped to the
  student's own requests, showing the teacher's recommendation (if any).
- Instant popup + sound when ICT makes a final decision on one of the
  student's own requests; a lighter notification when a request the
  student routed to the teacher is forwarded on to ICT.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import queue
import threading
import tkinter as tk
import tkinter.messagebox as messagebox
from typing import List, Optional

import customtkinter as ctk

import config
import network
import notification
import server_settings
import updater
import window_sizing
from ctk_common import ServerAddressDialog
from models import PermissionRequest


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(
        os.path.join(config.LOGS_DIR, "student.log"),
        maxBytes=500_000, backupCount=2, encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[handler],
    )


logger = logging.getLogger("clpms.student")


# ---------------------------------------------------------------------------
# Local profile persistence
# ---------------------------------------------------------------------------

def load_profile() -> Optional[dict]:
    if not os.path.exists(config.STUDENT_PROFILE_PATH):
        return None
    try:
        with open(config.STUDENT_PROFILE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("name") and data.get("admission_number"):
            return data
    except (OSError, json.JSONDecodeError):
        logger.exception("Failed to read student profile")
    return None


def save_profile(data: dict) -> None:
    with open(config.STUDENT_PROFILE_PATH, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


# ---------------------------------------------------------------------------
# Profile dialog (first run, or "Edit Profile")
# ---------------------------------------------------------------------------

class ProfileDialog(ctk.CTkToplevel):
    """Modal profile editor. Blocks the caller until Save is pressed."""

    def __init__(self, master, existing: Optional[dict] = None):
        super().__init__(master)
        self.title(f"{config.APP_NAME} — Your Details")
        self.geometry("420x480")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.grid_columnconfigure(0, weight=1)
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # must Save to close

        self.result: Optional[dict] = None
        existing = existing or {}

        ctk.CTkLabel(self, text="Tell us who you are",
                     font=ctk.CTkFont(size=18, weight="bold")
                     ).pack(pady=(20, 4))
        ctk.CTkLabel(self, text="This is saved on this device and reused "
                                "every time you open the app.",
                     font=ctk.CTkFont(size=12), text_color="gray",
                     wraplength=320).pack(pady=(0, 14))

        form = ctk.CTkFrame(self, fg_color="transparent")
        form.pack(fill="x", padx=24)
        form.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(form, text="Full Name", font=ctk.CTkFont(size=13),
                     anchor="w").grid(row=0, column=0, sticky="w", pady=(6, 2))
        self.e_name = ctk.CTkEntry(form, placeholder_text="e.g. Neema John",
                                   height=38, font=ctk.CTkFont(size=14))
        self.e_name.grid(row=1, column=0, sticky="ew")
        self.e_name.insert(0, existing.get("name", ""))

        ctk.CTkLabel(form, text="Class", font=ctk.CTkFont(size=13),
                     anchor="w").grid(row=2, column=0, sticky="w", pady=(10, 2))
        self.e_class = ctk.CTkComboBox(form, values=config.CLASSES,
                                       height=38, font=ctk.CTkFont(size=14))
        self.e_class.set(existing.get("student_class") or config.CLASSES[0])
        self.e_class.grid(row=3, column=0, sticky="ew")

        ctk.CTkButton(self, text="Save", height=50,
                      font=ctk.CTkFont(size=15, weight="bold"),
                      fg_color=config.ACCENT_COLOR,
                      hover_color=config.ACCENT_HOVER,
                      command=self._save).pack(fill="x", padx=24, pady=24)

    def _save(self) -> None:
        name = self.e_name.get().strip()
        if not name:
            messagebox.showwarning(config.APP_NAME, "Please fill in your Name.")
            return
        self.result = {
            # No separate admission-number field in the UI — the student's
            # name doubles as their identifier for scoping "my requests".
            "name": name, "admission_number": name,
            "student_class": self.e_class.get(),
        }
        self.destroy()


# ---------------------------------------------------------------------------
# Main application window
# ---------------------------------------------------------------------------

STATUS_COLORS = {
    config.STATUS_PENDING_TEACHER: config.WARNING_COLOR,
    config.STATUS_PENDING_ICT: config.WARNING_COLOR,
    config.STATUS_APPROVED: config.SUCCESS_COLOR,
    config.STATUS_DENIED: config.DANGER_COLOR,
}

NAV_ITEMS = [
    ("dashboard", "🏠  Dashboard"),
    ("new", "📝  New Request"),
    ("pending", "⏳  Pending"),
    ("approved", "✅  Approved"),
    ("denied", "❌  Denied"),
    ("history", "🗂  History"),
]

ROUTE_LABELS = {
    config.ROUTE_TEACHER: "Send to Teacher first",
    config.ROUTE_ICT_DIRECT: "Send directly to ICT",
}


class StudentApp(ctk.CTk):
    def __init__(self, profile: dict):
        super().__init__()
        self.profile = profile
        ctk.set_appearance_mode(config.THEME_MODE_DEFAULT)
        ctk.set_default_color_theme("blue")

        try:
            # iconphoto(), not iconbitmap() - see teacher.py's identical
            # comment for why this is the cross-platform-correct choice.
            self._icon_photo = tk.PhotoImage(file=config.ICON_PNG_PATH)
            self.iconphoto(True, self._icon_photo)
        except Exception:
            logger.debug("Could not set window icon", exc_info=True)

        self.title(f"{config.APP_NAME} — Student")
        window_sizing.size_to_screen(self, design_width=1100, design_height=850,
                                     min_width=940, min_height=750)

        self._msg_queue: "queue.Queue[dict]" = queue.Queue()
        self._current_view = "dashboard"
        self._stats = {s: 0 for s in config.ALL_STATUSES} | {"Total": 0}
        self._all_requests: List[PermissionRequest] = []
        self._teachers: List[dict] = []
        self._teacher_label_to_name: dict = {}
        self._downloaded_update = None  # Path once verified and ready to apply

        self.net_client = network.create_client(
            role="student",
            name=profile["name"],
            on_message=self._msg_queue.put,
            on_state=lambda ok: self._msg_queue.put(
                {"type": "_connection", "connected": ok}),
        )

        self._build_layout()
        self._show_view("dashboard")

        self.net_client.start()

        self.after(100, self._process_queue)
        self.after(1000, self._auto_refresh)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(self, width=220, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        ctk.CTkLabel(self.sidebar, text=config.APP_NAME,
                     font=ctk.CTkFont(size=26, weight="bold")
                     ).pack(pady=(24, 0))
        ctk.CTkLabel(self.sidebar, text=self.profile["name"],
                     font=ctk.CTkFont(size=13, weight="bold")
                     ).pack(pady=(4, 0))
        ctk.CTkLabel(self.sidebar, text=self.profile["student_class"],
                     font=ctk.CTkFont(size=11), text_color="gray"
                     ).pack(pady=(0, 16))

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        for key, label in NAV_ITEMS:
            btn = ctk.CTkButton(
                self.sidebar, text=label, anchor="w", height=46,
                corner_radius=8, fg_color="transparent",
                text_color=("gray10", "gray90"),
                hover_color=("gray80", "gray25"),
                font=ctk.CTkFont(size=15),
                command=lambda k=key: self._show_view(k),
            )
            btn.pack(fill="x", padx=14, pady=3)
            self._nav_buttons[key] = btn

        spacer = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        spacer.pack(fill="both", expand=True)

        # Hidden until an update is actually downloaded and verified
        # (see _on_version_info / _restart_to_update).
        self._update_button = ctk.CTkButton(
            self.sidebar, text="⬇  Update Ready — Restart", height=38,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=config.SUCCESS_COLOR, hover_color="#15803d",
            command=self._restart_to_update)

        ctk.CTkButton(self.sidebar, text="✏️  Edit Profile", height=38,
                      font=ctk.CTkFont(size=13),
                      fg_color="transparent",
                      text_color=("gray10", "gray90"),
                      hover_color=("gray80", "gray25"),
                      command=self._edit_profile
                      ).pack(padx=14, pady=(0, 2), fill="x")

        ctk.CTkButton(self.sidebar, text="🌐  Server Settings", height=38,
                      font=ctk.CTkFont(size=13),
                      fg_color="transparent",
                      text_color=("gray10", "gray90"),
                      hover_color=("gray80", "gray25"),
                      command=self._edit_server_settings
                      ).pack(padx=14, pady=(0, 4), fill="x")

        self.theme_switch = ctk.CTkSwitch(
            self.sidebar, text="Light mode", command=self._toggle_theme)
        self.theme_switch.pack(padx=16, pady=6, anchor="w")
        if config.THEME_MODE_DEFAULT == "light":
            self.theme_switch.select()

        self.conn_label = ctk.CTkLabel(
            self.sidebar, text="●  Connecting…",
            text_color=config.WARNING_COLOR, font=ctk.CTkFont(size=12))
        self.conn_label.pack(pady=(4, 2))

        ctk.CTkLabel(self.sidebar, text="UMET Technologies",
                     font=ctk.CTkFont(size=10), text_color="gray"
                     ).pack(pady=(0, 12))

        self.content = ctk.CTkFrame(self, corner_radius=0,
                                    fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew", padx=18, pady=18)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(1, weight=1)

    def _toggle_theme(self) -> None:
        ctk.set_appearance_mode(
            "light" if self.theme_switch.get() else "dark")

    def _edit_profile(self) -> None:
        dialog = ProfileDialog(self, self.profile)
        self.wait_window(dialog)
        if dialog.result:
            self.profile = dialog.result
            save_profile(self.profile)
            self._show_view("dashboard")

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
                self.after(0, lambda: self._update_button.pack(
                    padx=14, pady=(0, 2), fill="x"))

        threading.Thread(target=_download, daemon=True).start()

    def _restart_to_update(self) -> None:
        if not self._downloaded_update:
            return
        self.net_client.stop()
        updater.apply_update_and_restart(self._downloaded_update)
        self.destroy()

    def _clear_content(self) -> None:
        for widget in self.content.winfo_children():
            widget.destroy()

    def _highlight_nav(self, key: str) -> None:
        for k, btn in self._nav_buttons.items():
            btn.configure(
                fg_color=config.ACCENT_COLOR if k == key else "transparent",
                text_color="white" if k == key else ("gray10", "gray90"),
            )

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    def _show_view(self, key: str) -> None:
        self._current_view = key
        self._highlight_nav(key)
        self._clear_content()
        if key == "dashboard":
            self._build_dashboard()
        elif key == "new":
            self._build_new_request()
        else:
            self._build_table_view(key)

    # ----------------------------- Dashboard --------------------------

    def _build_dashboard(self) -> None:
        ctk.CTkLabel(self.content, text="Dashboard",
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))

        cards = ctk.CTkFrame(self.content, fg_color="transparent")
        cards.grid(row=1, column=0, sticky="new")
        for i in range(4):
            cards.grid_columnconfigure(i, weight=1)

        self._card_labels: dict[str, ctk.CTkLabel] = {}
        specs = [("Total", config.ACCENT_COLOR, "📊"),
                 ("Pending", config.WARNING_COLOR, "⏳"),
                 (config.STATUS_APPROVED, config.SUCCESS_COLOR, "✅"),
                 (config.STATUS_DENIED, config.DANGER_COLOR, "❌")]
        for i, (name, color, icon) in enumerate(specs):
            card = ctk.CTkFrame(cards, corner_radius=14, height=120)
            card.grid(row=0, column=i, padx=8, pady=4, sticky="ew")
            ctk.CTkLabel(card, text=f"{icon}  {name}",
                         font=ctk.CTkFont(size=14),
                         text_color=color).pack(pady=(18, 2))
            value = ctk.CTkLabel(card, text="0",
                                 font=ctk.CTkFont(size=34, weight="bold"))
            value.pack(pady=(0, 16))
            self._card_labels[name] = value

        info = ctk.CTkFrame(self.content, corner_radius=14)
        info.grid(row=2, column=0, sticky="ew", pady=18)
        ctk.CTkLabel(
            info, justify="left", padx=18, pady=16,
            text=(f"Welcome to {config.APP_NAME}.\n\n"
                  "•  Use “New Request” to ask for lab access — send it to "
                  "the Economics Teacher first, or directly to the ICT "
                  "Department.\n"
                  "•  If it goes to your teacher first, their decision is "
                  "a recommendation; the ICT Department always makes the "
                  "final call.\n"
                  "•  You'll get an instant popup as soon as ICT approves "
                  "or denies your request."),
            font=ctk.CTkFont(size=14),
        ).pack(anchor="w")

        self._refresh_stats()

    def _apply_stats(self) -> None:
        if self._current_view != "dashboard":
            return
        pending = (self._stats.get(config.STATUS_PENDING_TEACHER, 0)
                  + self._stats.get(config.STATUS_PENDING_ICT, 0))
        display = dict(self._stats)
        display["Pending"] = pending
        for name, label in getattr(self, "_card_labels", {}).items():
            if label.winfo_exists():
                label.configure(text=str(display.get(name, 0)))

    # ----------------------------- New request ------------------------

    def _build_new_request(self) -> None:
        ctk.CTkLabel(self.content, text="New Permission Request",
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))

        form = ctk.CTkFrame(self.content, corner_radius=14)
        form.grid(row=1, column=0, sticky="new")
        form.grid_columnconfigure(1, weight=1)

        def row(r: int, label: str):
            ctk.CTkLabel(form, text=label, font=ctk.CTkFont(size=14)
                         ).grid(row=r, column=0, sticky="w",
                                padx=(20, 12), pady=10)

        row(0, "Reason")
        self.e_reason = ctk.CTkTextbox(form, height=80)
        self.e_reason.grid(row=0, column=1, sticky="ew", padx=(0, 20), pady=10)

        row(1, "Requested Duration")
        self.e_duration = ctk.CTkComboBox(form, values=config.DURATIONS)
        self.e_duration.set(config.DURATIONS[2])
        self.e_duration.grid(row=1, column=1, sticky="ew",
                             padx=(0, 20), pady=10)

        row(2, "Lab Number")
        self.e_lab = ctk.CTkComboBox(form, values=config.LABS)
        self.e_lab.set(config.LABS[0])
        self.e_lab.grid(row=2, column=1, sticky="ew", padx=(0, 20), pady=10)

        row(3, "Send To")
        self.e_route = ctk.CTkSegmentedButton(
            form, values=[ROUTE_LABELS[config.ROUTE_TEACHER],
                         ROUTE_LABELS[config.ROUTE_ICT_DIRECT]],
            command=self._on_route_changed)
        self.e_route.set(ROUTE_LABELS[config.ROUTE_TEACHER])
        self.e_route.grid(row=3, column=1, sticky="ew", padx=(0, 20), pady=10)

        self._teacher_row_label = ctk.CTkLabel(
            form, text="Teacher", font=ctk.CTkFont(size=14))
        self._teacher_row_label.grid(row=4, column=0, sticky="w",
                                     padx=(20, 12), pady=10)
        self.e_teacher = ctk.CTkComboBox(form, values=[])
        self.e_teacher.grid(row=4, column=1, sticky="ew", padx=(0, 20), pady=10)

        self.send_btn = ctk.CTkButton(
            form, text="📨  SEND REQUEST", height=46,
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=config.ACCENT_COLOR, hover_color=config.ACCENT_HOVER,
            command=self._send_request)
        self.send_btn.grid(row=5, column=0, columnspan=2,
                           sticky="ew", padx=20, pady=(14, 20))

        self._populate_teacher_picker()
        self._on_route_changed(self.e_route.get())
        self.net_client.send({"type": "fetch_teachers"})

    def _on_route_changed(self, value: str) -> None:
        if not hasattr(self, "e_teacher") or not self.e_teacher.winfo_exists():
            return
        if value == ROUTE_LABELS[config.ROUTE_TEACHER]:
            self._teacher_row_label.grid()
            self.e_teacher.grid()
        else:
            self._teacher_row_label.grid_remove()
            self.e_teacher.grid_remove()

    def _populate_teacher_picker(self) -> None:
        if not hasattr(self, "e_teacher") or not self.e_teacher.winfo_exists():
            return
        self._teacher_label_to_name = {
            f"{t['name']} — {t['subject']}": t["name"] for t in self._teachers
        }
        labels = list(self._teacher_label_to_name)
        if labels:
            current = self.e_teacher.get()
            self.e_teacher.configure(values=labels)
            if current not in labels:
                self.e_teacher.set(labels[0])
        else:
            self.e_teacher.configure(values=["No teachers registered yet"])
            self.e_teacher.set("No teachers registered yet")

    def _send_request(self) -> None:
        reason = self.e_reason.get("1.0", "end").strip()

        if not reason:
            messagebox.showwarning(config.APP_NAME, "Please fill in a Reason.")
            return
        if not self.net_client.connected:
            messagebox.showerror(
                config.APP_NAME,
                f"Not connected to the {config.APP_NAME} server.\n"
                "Check that server.py is running and SERVER_HOST in "
                "config.py points to it.")
            return

        route = (config.ROUTE_TEACHER
                if self.e_route.get() == ROUTE_LABELS[config.ROUTE_TEACHER]
                else config.ROUTE_ICT_DIRECT)

        teacher_name = ""
        if route == config.ROUTE_TEACHER:
            teacher_name = self._teacher_label_to_name.get(self.e_teacher.get(), "")
            if not teacher_name:
                messagebox.showwarning(
                    config.APP_NAME,
                    "No teachers are registered yet - ask a teacher to "
                    "sign in first, or send directly to ICT.")
                return

        req = PermissionRequest(
            student_name=self.profile["name"],
            admission_number=self.profile["admission_number"],
            student_class=self.profile["student_class"],
            reason=reason, duration=self.e_duration.get(), lab=self.e_lab.get(),
            teacher=teacher_name,
            origin=config.ORIGIN_STUDENT, route=route,
        )
        if self.net_client.send({"type": "new_request", "data": req.to_dict()}):
            self.send_btn.configure(text="✓  SENT", fg_color=config.SUCCESS_COLOR)
            self.after(1600, lambda: (
                self.send_btn.winfo_exists() and self.send_btn.configure(
                    text="📨  SEND REQUEST", fg_color=config.ACCENT_COLOR)))
            notification.play_sound("info")
            self.e_reason.delete("1.0", "end")
            logger.info("Sent request %s", req.request_uid)
        else:
            messagebox.showerror(config.APP_NAME, "Failed to send request.")

    # ----------------------------- Tables -----------------------------

    def _build_table_view(self, key: str) -> None:
        title = {"pending": "Pending Requests", "approved": "Approved Requests",
                 "denied": "Denied Requests", "history": "Request History"}[key]
        ctk.CTkLabel(self.content, text=title,
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))

        bar = ctk.CTkFrame(self.content, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="new")
        ctk.CTkButton(bar, text="⟳ Refresh", width=100, height=36,
                      font=ctk.CTkFont(size=13),
                      fg_color="gray40", hover_color="gray30",
                      command=self._fetch_requests
                      ).grid(row=0, column=0)

        self.table = ctk.CTkScrollableFrame(self.content, corner_radius=14)
        self.table.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        self.content.grid_rowconfigure(2, weight=1)
        for i, weight in enumerate((2, 4, 2, 2, 2, 2, 3, 2)):
            self.table.grid_columnconfigure(i, weight=weight)

        self._fetch_requests()

    def _fetch_requests(self) -> None:
        self.net_client.send({
            "type": "fetch_requests",
            "status": None, "search": "",
            "admission_number": self.profile["admission_number"],
        })

    def _render_table(self, items: List[PermissionRequest]) -> None:
        self._all_requests = items
        if self._current_view not in ("pending", "approved", "denied", "history"):
            return
        if not hasattr(self, "table") or not self.table.winfo_exists():
            return

        if self._current_view == "pending":
            rows = [r for r in items if r.status in
                    (config.STATUS_PENDING_TEACHER, config.STATUS_PENDING_ICT)]
        elif self._current_view == "approved":
            rows = [r for r in items if r.status == config.STATUS_APPROVED]
        elif self._current_view == "denied":
            rows = [r for r in items if r.status == config.STATUS_DENIED]
        else:
            rows = items

        for widget in self.table.winfo_children():
            widget.destroy()

        headers = ["Request ID", "Reason", "Lab", "Duration", "Route",
                   "Status", "Teacher Recommendation", "Requested"]
        for c, text in enumerate(headers):
            ctk.CTkLabel(self.table, text=text,
                         font=ctk.CTkFont(size=13, weight="bold")
                         ).grid(row=0, column=c, sticky="w", padx=8, pady=6)

        if not rows:
            ctk.CTkLabel(self.table, text="No requests found.",
                         text_color="gray").grid(
                row=1, column=0, columnspan=8, pady=24)
            return

        for r, req in enumerate(rows, start=1):
            route_label = ("Teacher" if req.route == config.ROUTE_TEACHER
                          else "ICT Direct")
            recommendation = (f"{req.recommendation} — {req.recommendation_remarks}"
                              if req.recommendation else "")
            values = [req.request_uid,
                      (req.reason[:38] + "…") if len(req.reason) > 38
                      else req.reason,
                      req.lab, req.duration, route_label, req.status,
                      recommendation, req.date_requested]
            for c, value in enumerate(values):
                color = STATUS_COLORS.get(value) if c == 5 else None
                ctk.CTkLabel(self.table, text=value,
                             font=ctk.CTkFont(size=12),
                             text_color=color or ("gray10", "gray90")
                             ).grid(row=r, column=c, sticky="w",
                                    padx=8, pady=4)

    # ------------------------------------------------------------------
    # Networking (UI thread side)
    # ------------------------------------------------------------------

    def _refresh_stats(self) -> None:
        self.net_client.send({"type": "fetch_stats",
                          "admission_number": self.profile["admission_number"]})

    def _auto_refresh(self) -> None:
        if self.net_client.connected:
            if self._current_view == "dashboard":
                self._refresh_stats()
            elif self._current_view == "new":
                self.net_client.send({"type": "fetch_teachers"})
            elif self._current_view in ("pending", "approved",
                                        "denied", "history"):
                self._fetch_requests()
        self.after(config.AUTO_REFRESH_MS, self._auto_refresh)

    def _process_queue(self) -> None:
        try:
            while True:
                msg = self._msg_queue.get_nowait()
                self._handle_server_message(msg)
        except queue.Empty:
            pass
        self.after(100, self._process_queue)

    def _handle_server_message(self, msg: dict) -> None:
        mtype = msg.get("type")

        if mtype == "_connection":
            connected = msg["connected"]
            self.conn_label.configure(
                text="●  Connected" if connected else "●  Reconnecting…",
                text_color=config.SUCCESS_COLOR if connected
                else config.DANGER_COLOR)
            if connected:
                self._refresh_stats()
                self.net_client.send({"type": "fetch_teachers"})
                self.net_client.send({"type": "check_version",
                                     "app": "student",
                                     "version": config.APP_VERSION})

        elif mtype == "version_info":
            self._on_version_info(msg)

        elif mtype == "stats":
            self._stats = msg.get("data", self._stats)
            self._apply_stats()

        elif mtype == "teachers_list":
            self._teachers = msg.get("data", [])
            self._populate_teacher_picker()

        elif mtype == "requests_list":
            items = [PermissionRequest.from_dict(d)
                     for d in msg.get("data", [])]
            self._render_table(items)

        elif mtype == "request_saved":
            data = msg.get("data", {})
            destination = ("the ICT Department" if data.get("route") ==
                          config.ROUTE_ICT_DIRECT else "your teacher")
            notification.notify(
                "Request Sent",
                f"Request {data.get('request_uid')} was sent to {destination}.")
            self._refresh_stats()

        elif mtype == "status_update":
            self._on_status_update(msg.get("data", {}))

        elif mtype == "error":
            logger.warning("Server error: %s", msg.get("message"))
            messagebox.showerror(config.APP_NAME, msg.get("message", "Unknown error"))

    def _on_status_update(self, data: dict) -> None:
        """A request concerning us changed status. Broadcasts are unfiltered
        server-side, so first check this is actually about our own request."""
        if data.get("admission_number") != self.profile["admission_number"]:
            self._maybe_refresh_current_view()
            return

        status = data.get("status")
        uid = data.get("request_uid", "")

        if status in (config.STATUS_APPROVED, config.STATUS_DENIED):
            approved = status == config.STATUS_APPROVED
            title = "Permission Approved ✅" if approved else "Permission Denied ❌"
            body = f"Request {uid}"
            remarks = data.get("remarks", "")
            if remarks:
                body += f"\nRemarks: {remarks}"
            notification.play_sound("success" if approved else "error")
            notification.notify(title, body)
            messagebox.showinfo(title, body)
        elif status == config.STATUS_PENDING_ICT and data.get("recommendation"):
            # Forwarded by the teacher — a lighter, non-blocking nudge.
            notification.play_sound("info")
            notification.notify(
                "Request Forwarded to ICT",
                f"Your teacher reviewed request {uid} and forwarded it to "
                "the ICT Department for a final decision.")

        self._refresh_stats()
        self._maybe_refresh_current_view()

    def _maybe_refresh_current_view(self) -> None:
        if self._current_view in ("pending", "approved", "denied", "history"):
            self._fetch_requests()

    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        self.net_client.stop()
        self.destroy()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    setup_logging()

    profile = load_profile()
    if profile is None:
        bootstrap = ctk.CTk()
        bootstrap.withdraw()
        try:
            bootstrap._icon_photo = tk.PhotoImage(file=config.ICON_PNG_PATH)
            bootstrap.iconphoto(True, bootstrap._icon_photo)
        except Exception:
            logger.debug("Could not set window icon", exc_info=True)
        ctk.set_appearance_mode(config.THEME_MODE_DEFAULT)
        dialog = ProfileDialog(bootstrap)
        bootstrap.wait_window(dialog)
        if not dialog.result:
            bootstrap.destroy()
            return
        profile = dialog.result
        save_profile(profile)
        bootstrap.destroy()

    # No server-address prompt here - ReconnectingClient finds the server
    # on the LAN automatically (see network.py); "Server Settings" in the
    # sidebar remains available for manual override if discovery fails.
    StudentApp(profile).mainloop()


if __name__ == "__main__":
    main()
