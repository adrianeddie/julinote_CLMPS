"""
CLPMS - teacher.py
Economics Teacher desktop application (CustomTkinter).

    python teacher.py

Features:
- Modern sidebar navigation (Dashboard / Book Lab / To Review / Pending ICT /
  Approved / Denied / History)
- Statistics status cards with live auto-refresh
- "Book Lab" lets the teacher request the lab for themselves, straight to ICT
- "To Review" lists student requests routed to the teacher; the teacher's
  decision there is only a recommendation, always forwarded to ICT
- Instant popup + sound when the ICT Department makes a final decision on a
  request the teacher has a stake in (their own booking, or one they
  recommended on)
- Search and filter, scrollable tables
- Export visible requests to PDF and Excel
- Dark / Light theme toggle
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import queue
import threading
import tkinter as tk
import tkinter.filedialog as filedialog
import tkinter.messagebox as messagebox
from datetime import datetime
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
        os.path.join(config.LOGS_DIR, "teacher.log"),
        maxBytes=500_000, backupCount=2, encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[handler],
    )


logger = logging.getLogger("clpms.teacher")


# ---------------------------------------------------------------------------
# Local profile persistence
# ---------------------------------------------------------------------------

def load_profile() -> Optional[dict]:
    if not os.path.exists(config.TEACHER_PROFILE_PATH):
        return None
    try:
        with open(config.TEACHER_PROFILE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("name") and data.get("subject"):
            return data
    except (OSError, json.JSONDecodeError):
        logger.exception("Failed to read teacher profile")
    return None


def save_profile(data: dict) -> None:
    with open(config.TEACHER_PROFILE_PATH, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


# ---------------------------------------------------------------------------
# Profile dialog (first run, or "Edit Profile")
# ---------------------------------------------------------------------------

class TeacherProfileDialog(ctk.CTkToplevel):
    """Modal profile editor: name + subject taught. Blocks the caller
    until Save is pressed. Mirrors student.py's ProfileDialog - each
    teacher.py instance now signs in locally instead of every teacher
    sharing one hardcoded identity; students see this name/subject when
    choosing who to route a request to (see the teachers directory in
    database.py, populated via network.create_client()'s subject param)."""

    def __init__(self, master, existing: Optional[dict] = None):
        super().__init__(master)
        self.title(f"{config.APP_NAME} — Your Details")
        self.geometry("420x400")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.grid_columnconfigure(0, weight=1)
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # must Save to close

        self.result: Optional[dict] = None
        existing = existing or {}

        ctk.CTkLabel(self, text="Tell us who you are",
                     font=ctk.CTkFont(size=18, weight="bold")
                     ).pack(pady=(20, 4))
        ctk.CTkLabel(self, text="Saved on this device and reused every time "
                                "you open the app. Students see your name "
                                "and subject when choosing who to send a "
                                "request to.",
                     font=ctk.CTkFont(size=12), text_color="gray",
                     wraplength=340, justify="center").pack(pady=(0, 14))

        form = ctk.CTkFrame(self, fg_color="transparent")
        form.pack(fill="x", padx=24)
        form.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(form, text="Full Name", font=ctk.CTkFont(size=13),
                     anchor="w").grid(row=0, column=0, sticky="w", pady=(6, 2))
        self.e_name = ctk.CTkEntry(form, placeholder_text="e.g. Juma Hassan",
                                   height=38, font=ctk.CTkFont(size=14))
        self.e_name.grid(row=1, column=0, sticky="ew")
        self.e_name.insert(0, existing.get("name", ""))

        ctk.CTkLabel(form, text="Subject", font=ctk.CTkFont(size=13),
                     anchor="w").grid(row=2, column=0, sticky="w", pady=(10, 2))
        self.e_subject = ctk.CTkEntry(form, placeholder_text="e.g. Economics",
                                      height=38, font=ctk.CTkFont(size=14))
        self.e_subject.grid(row=3, column=0, sticky="ew")
        self.e_subject.insert(0, existing.get("subject", ""))

        ctk.CTkButton(self, text="Save", height=50,
                      font=ctk.CTkFont(size=15, weight="bold"),
                      fg_color=config.ACCENT_COLOR,
                      hover_color=config.ACCENT_HOVER,
                      command=self._save).pack(fill="x", padx=24, pady=24)

    def _save(self) -> None:
        name = self.e_name.get().strip()
        subject = self.e_subject.get().strip()
        if not name:
            messagebox.showwarning(config.APP_NAME, "Please fill in your Name.")
            return
        if not subject:
            messagebox.showwarning(config.APP_NAME, "Please fill in your Subject.")
            return
        self.result = {"name": name, "subject": subject}
        self.destroy()


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

def export_pdf(path: str, requests: List[PermissionRequest], title: str) -> None:
    """Write a professional PDF report of the given requests."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)

    doc = SimpleDocTemplate(path, pagesize=landscape(A4),
                            leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph(config.APP_TITLE, styles["Title"]),
        Paragraph(f"{title} — generated "
                  f"{datetime.now().strftime('%Y-%m-%d %H:%M')}",
                  styles["Normal"]),
        Spacer(1, 6 * mm),
    ]

    header = ["Request ID", "Student", "Adm No", "Class", "Reason",
              "Duration", "Lab", "Status", "Requested", "Decided By"]
    rows = [header] + [
        [r.request_uid, r.student_name, r.admission_number, r.student_class,
         (r.reason[:40] + "…") if len(r.reason) > 40 else r.reason,
         r.duration, r.lab, r.status, r.date_requested, r.approved_by]
        for r in requests
    ]
    table = Table(rows, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563eb")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#eef2ff")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.append(table)
    doc.build(elements)


def export_excel(path: str, requests: List[PermissionRequest]) -> None:
    """Write an Excel workbook of the given requests."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Requests"
    header = ["Request ID", "Student Name", "Admission No", "Class", "Reason",
              "Duration", "Lab", "Teacher", "Status", "Remarks",
              "Date Requested", "Date Decided", "Decided By"]
    ws.append(header)
    fill = PatternFill("solid", fgColor="2563EB")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
    for r in requests:
        ws.append([r.request_uid, r.student_name, r.admission_number,
                   r.student_class, r.reason, r.duration, r.lab, r.teacher,
                   r.status, r.remarks, r.date_requested, r.date_approved,
                   r.approved_by])
    for column in ws.columns:
        width = max(len(str(c.value or "")) for c in column) + 2
        ws.column_dimensions[column[0].column_letter].width = min(width, 45)
    wb.save(path)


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
    ("book", "📅  Book Lab (Direct to ICT)"),
    ("review", "👩‍🏫  To Review"),
    ("pending_ict", "⏳  Pending ICT"),
    ("approved", "✅  Approved"),
    ("denied", "❌  Denied"),
    ("history", "🗂  History"),
]


class RecommendDialog(ctk.CTkToplevel):
    """Modal for the teacher to recommend Approve/Deny on a request a
    student routed to them. This is never final — it always forwards
    the request to the ICT Department for the real decision."""

    def __init__(self, app: "TeacherApp", req: PermissionRequest):
        super().__init__(app)
        self.app = app
        self.req = req

        self.title("Review Request")
        self.geometry("440x440")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.grid_columnconfigure(0, weight=1)

        info = (f"{req.student_name}  ({req.student_class} · "
                f"{req.admission_number})\n\n"
                f"Reason: {req.reason}\n"
                f"Lab: {req.lab}     Duration: {req.duration}\n"
                f"Requested: {req.date_requested}")
        ctk.CTkLabel(self, text=info, justify="left", anchor="w",
                     wraplength=380).grid(row=0, column=0, sticky="w",
                                          padx=18, pady=(18, 10))

        ctk.CTkLabel(self, text="Remarks (required if recommending Deny)",
                     anchor="w").grid(row=1, column=0, sticky="w", padx=18)
        self.remarks_box = ctk.CTkTextbox(self, height=100)
        self.remarks_box.grid(row=2, column=0, sticky="ew", padx=18, pady=(4, 14))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=3, column=0, pady=(0, 18))
        ctk.CTkButton(buttons, text="✔  Recommend Approve", width=180,
                      fg_color=config.SUCCESS_COLOR, hover_color="#15803d",
                      command=lambda: self._submit(config.STATUS_APPROVED)
                      ).pack(side="left", padx=8)
        ctk.CTkButton(buttons, text="✖  Recommend Deny", width=180,
                      fg_color=config.DANGER_COLOR, hover_color="#b91c1c",
                      command=lambda: self._submit(config.STATUS_DENIED)
                      ).pack(side="left", padx=8)

    def _submit(self, recommendation: str) -> None:
        remarks = self.remarks_box.get("1.0", "end").strip()
        if recommendation == config.STATUS_DENIED and not remarks:
            messagebox.showwarning(
                config.APP_NAME,
                "Please provide a reason for recommending denial.")
            return

        ok = self.app.net_client.send({
            "type": "recommend",
            "request_uid": self.req.request_uid,
            "recommendation": recommendation,
            "remarks": remarks,
            "recommended_by": self.app.profile["name"],
        })
        if ok:
            self.destroy()
        else:
            messagebox.showerror(config.APP_NAME, "Failed to send recommendation.")


class TeacherApp(ctk.CTk):
    def __init__(self, profile: dict):
        super().__init__()
        self.profile = profile
        ctk.set_appearance_mode(config.THEME_MODE_DEFAULT)
        ctk.set_default_color_theme("blue")

        try:
            # iconphoto() (not iconbitmap()) works correctly cross-platform:
            # iconbitmap() only takes full-color .ico files on Windows -
            # on Linux/macOS Tk expects XBM there instead. iconphoto()
            # takes a PNG via PhotoImage everywhere. The PhotoImage must
            # be kept referenced for the window's lifetime or Tkinter can
            # garbage-collect it out from under the icon.
            self._icon_photo = tk.PhotoImage(file=config.ICON_PNG_PATH)
            self.iconphoto(True, self._icon_photo)
        except Exception:
            logger.debug("Could not set window icon", exc_info=True)

        self.title(f"{config.APP_NAME} — Teacher")
        window_sizing.size_to_screen(self, design_width=1180, design_height=850,
                                     min_width=980, min_height=750)

        # Thread-safe queue: network thread -> UI thread
        self._msg_queue: "queue.Queue[dict]" = queue.Queue()
        self._current_view = "dashboard"
        self._stats = {s: 0 for s in config.ALL_STATUSES} | {"Total": 0}
        self._table_rows: List[PermissionRequest] = []
        self._downloaded_update = None  # Path once verified and ready to apply

        # Networking - ReconnectingClient finds the server on the LAN
        # automatically (see network.py); no address needed here. subject
        # registers this teacher in the shared directory (database.py's
        # teachers table) so student.py can list them.
        self.net_client = network.create_client(
            role="teacher",
            name=profile["name"],
            on_message=self._msg_queue.put,
            on_state=lambda ok: self._msg_queue.put(
                {"type": "_connection", "connected": ok}),
            subject=profile.get("subject", ""),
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

        # ---------------- Sidebar ----------------
        self.sidebar = ctk.CTkFrame(self, width=220, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        ctk.CTkLabel(self.sidebar, text=config.APP_NAME,
                     font=ctk.CTkFont(size=26, weight="bold")
                     ).pack(pady=(24, 0))
        ctk.CTkLabel(self.sidebar, text="Lab Permission System",
                     font=ctk.CTkFont(size=12),
                     text_color="gray").pack(pady=(0, 18))

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        for key, label in NAV_ITEMS:
            btn = ctk.CTkButton(
                self.sidebar, text=label, anchor="w", height=42,
                corner_radius=8, fg_color="transparent",
                text_color=("gray10", "gray90"),
                hover_color=("gray80", "gray25"),
                font=ctk.CTkFont(size=14),
                command=lambda k=key: self._show_view(k),
            )
            btn.pack(fill="x", padx=14, pady=3)
            self._nav_buttons[key] = btn

        # Push footer items to the bottom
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

        # ---------------- Content ----------------
        self.content = ctk.CTkFrame(self, corner_radius=0,
                                    fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew", padx=18, pady=18)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(1, weight=1)

    def _edit_profile(self) -> None:
        dialog = TeacherProfileDialog(self, self.profile)
        self.wait_window(dialog)
        if dialog.result:
            self.profile = dialog.result
            save_profile(self.profile)
            messagebox.showinfo(
                config.APP_NAME,
                "Profile updated - please restart the app for this to "
                "take effect.")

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
                    padx=14, pady=(0, 4), fill="x"))

        threading.Thread(target=_download, daemon=True).start()

    def _restart_to_update(self) -> None:
        if not self._downloaded_update:
            return
        self.net_client.stop()
        updater.apply_update_and_restart(self._downloaded_update)
        self.destroy()

    def _toggle_theme(self) -> None:
        ctk.set_appearance_mode(
            "light" if self.theme_switch.get() else "dark")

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
        elif key == "book":
            self._build_book_request()
        elif key == "review":
            self._build_review_view()
        else:
            status = {"pending_ict": config.STATUS_PENDING_ICT,
                      "approved": config.STATUS_APPROVED,
                      "denied": config.STATUS_DENIED,
                      "history": None}[key]
            self._build_table_view(status)

    # ----------------------------- Dashboard --------------------------

    def _build_dashboard(self) -> None:
        ctk.CTkLabel(self.content, text="Dashboard",
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))

        cards = ctk.CTkFrame(self.content, fg_color="transparent")
        cards.grid(row=1, column=0, sticky="new")
        for i in range(5):
            cards.grid_columnconfigure(i, weight=1)

        self._card_labels: dict[str, ctk.CTkLabel] = {}
        specs = [("Total", config.ACCENT_COLOR, "📊"),
                 (config.STATUS_PENDING_TEACHER, config.WARNING_COLOR, "👩‍🏫"),
                 (config.STATUS_PENDING_ICT, config.WARNING_COLOR, "⏳"),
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
                  "•  Use “Book Lab” to request the lab for yourself — it "
                  "goes straight to the ICT Department.\n"
                  "•  “To Review” lists student requests routed to you. "
                  "Your decision there is a recommendation only — it is "
                  "always forwarded to ICT for the final call.\n"
                  "•  You'll get an instant popup when ICT makes a final "
                  "decision on something you have a stake in.\n"
                  "•  Statistics on this page refresh automatically."),
            font=ctk.CTkFont(size=14),
        ).pack(anchor="w")

        self._refresh_stats()

    def _apply_stats(self) -> None:
        if self._current_view != "dashboard":
            return
        for name, label in getattr(self, "_card_labels", {}).items():
            if label.winfo_exists():
                label.configure(text=str(self._stats.get(name, 0)))

    # ----------------------------- Book lab (teacher's own) -----------

    def _build_book_request(self) -> None:
        ctk.CTkLabel(self.content, text="Book Lab — Direct to ICT",
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))
        ctk.CTkLabel(
            self.content,
            text="Use this to request the lab for yourself (e.g. a class "
                 "demonstration). This goes straight to the ICT Department "
                 "for a decision — there is no separate review step.",
            font=ctk.CTkFont(size=13), text_color="gray", justify="left",
            wraplength=700).grid(row=1, column=0, sticky="w", pady=(0, 8))

        form = ctk.CTkFrame(self.content, corner_radius=14)
        form.grid(row=2, column=0, sticky="new")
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

        self.send_btn = ctk.CTkButton(
            form, text="📨  SEND TO ICT", height=46,
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=config.ACCENT_COLOR, hover_color=config.ACCENT_HOVER,
            command=self._send_booking)
        self.send_btn.grid(row=3, column=0, columnspan=2,
                           sticky="ew", padx=20, pady=(14, 20))

    def _send_booking(self) -> None:
        reason = self.e_reason.get("1.0", "end").strip()

        if not reason:
            messagebox.showwarning(config.APP_NAME, "Please fill in a Reason.")
            return
        if not self.net_client.connected:
            messagebox.showerror(
                config.APP_NAME,
                f"Not connected to the {config.APP_NAME} server.\n"
                "The request will be sent once the connection is restored — "
                "or check that server.py is running and SERVER_HOST in "
                "config.py points to it.")
            return

        req = PermissionRequest(
            student_name=self.profile["name"], admission_number="",
            student_class="", reason=reason,
            duration=self.e_duration.get(), lab=self.e_lab.get(),
            teacher=self.profile["name"],
            origin=config.ORIGIN_TEACHER, route=config.ROUTE_ICT_DIRECT,
        )
        if self.net_client.send({"type": "new_request", "data": req.to_dict()}):
            # Small "animated" feedback on the button
            self.send_btn.configure(text="✓  SENT", fg_color=config.SUCCESS_COLOR)
            self.after(1600, lambda: (
                self.send_btn.winfo_exists() and self.send_btn.configure(
                    text="📨  SEND TO ICT", fg_color=config.ACCENT_COLOR)))
            notification.play_sound("info")
            self.e_reason.delete("1.0", "end")
            logger.info("Sent booking %s", req.request_uid)
        else:
            messagebox.showerror(config.APP_NAME, "Failed to send request.")

    # ----------------------------- Review (student -> teacher) --------

    def _build_review_view(self) -> None:
        ctk.CTkLabel(self.content, text="Requests To Review",
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))
        ctk.CTkLabel(
            self.content,
            text="Students who routed their request to you. Your decision "
                 "here is a recommendation only — it is forwarded to the "
                 "ICT Department, who makes the final call.",
            font=ctk.CTkFont(size=13), text_color="gray", justify="left",
            wraplength=700).grid(row=1, column=0, sticky="w", pady=(0, 8))

        bar = ctk.CTkFrame(self.content, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="new")
        ctk.CTkButton(bar, text="⟳ Refresh", width=90,
                      fg_color="gray40", hover_color="gray30",
                      command=self._fetch_review).grid(row=0, column=0)

        self.review_list = ctk.CTkScrollableFrame(self.content, corner_radius=14)
        self.review_list.grid(row=3, column=0, sticky="nsew", pady=(12, 0))
        self.content.grid_rowconfigure(3, weight=1)
        self.review_list.grid_columnconfigure(0, weight=1)

        self._fetch_review()

    def _fetch_review(self) -> None:
        self.net_client.send({
            "type": "fetch_requests",
            "status": config.STATUS_PENDING_TEACHER,
            "search": "", "teacher": self.profile["name"],
        })

    def _render_review(self, items: List[PermissionRequest]) -> None:
        if self._current_view != "review":
            return
        if not hasattr(self, "review_list") or not self.review_list.winfo_exists():
            return
        for widget in self.review_list.winfo_children():
            widget.destroy()

        if not items:
            ctk.CTkLabel(self.review_list, text="Nothing awaiting your review.",
                         text_color="gray").pack(pady=24)
            return

        for req in items:
            card = ctk.CTkFrame(self.review_list, corner_radius=12)
            card.pack(fill="x", padx=6, pady=6)
            card.grid_columnconfigure(0, weight=1)

            info = (f"{req.student_name}  ({req.student_class} · "
                    f"{req.admission_number})\n{req.reason}\n"
                    f"{req.lab} · {req.duration} · {req.date_requested}")
            ctk.CTkLabel(card, text=info, justify="left", anchor="w"
                         ).grid(row=0, column=0, sticky="w", padx=14, pady=10)
            ctk.CTkButton(card, text="Review", width=90,
                          fg_color=config.ACCENT_COLOR,
                          hover_color=config.ACCENT_HOVER,
                          command=lambda r=req: self._open_recommend_dialog(r)
                          ).grid(row=0, column=1, padx=14, pady=10)

    def _open_recommend_dialog(self, req: PermissionRequest) -> None:
        RecommendDialog(self, req)

    # ------------------------------------------------------------------

    # ----------------------------- Tables -----------------------------

    def _build_table_view(self, status: Optional[str]) -> None:
        title = f"{status} Requests" if status else "Request History"
        ctk.CTkLabel(self.content, text=title,
                     font=ctk.CTkFont(size=24, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 12))

        # Toolbar: search + export
        bar = ctk.CTkFrame(self.content, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="new")
        bar.grid_columnconfigure(0, weight=1)

        self.search_entry = ctk.CTkEntry(
            bar, placeholder_text="🔍  Search name, admission no, class…")
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.search_entry.bind(
            "<Return>", lambda e: self._fetch_table(status))

        ctk.CTkButton(bar, text="Search", width=90,
                      command=lambda: self._fetch_table(status)
                      ).grid(row=0, column=1, padx=4)
        ctk.CTkButton(bar, text="⟳ Refresh", width=90,
                      fg_color="gray40", hover_color="gray30",
                      command=lambda: self._fetch_table(status)
                      ).grid(row=0, column=2, padx=4)
        ctk.CTkButton(bar, text="📄 PDF", width=80,
                      fg_color=config.DANGER_COLOR, hover_color="#b91c1c",
                      command=lambda: self._export("pdf", title)
                      ).grid(row=0, column=3, padx=4)
        ctk.CTkButton(bar, text="📊 Excel", width=80,
                      fg_color=config.SUCCESS_COLOR, hover_color="#15803d",
                      command=lambda: self._export("excel", title)
                      ).grid(row=0, column=4, padx=(4, 0))

        # Scrollable table
        self.table = ctk.CTkScrollableFrame(self.content, corner_radius=14)
        self.table.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        self.content.grid_rowconfigure(2, weight=1)
        for i, weight in enumerate((2, 3, 2, 2, 4, 2, 2, 3)):
            self.table.grid_columnconfigure(i, weight=weight)

        self._fetch_table(status)

    def _fetch_table(self, status: Optional[str]) -> None:
        self._table_status = status
        self.net_client.send({
            "type": "fetch_requests",
            "status": status,
            "search": self.search_entry.get().strip()
            if hasattr(self, "search_entry") and self.search_entry.winfo_exists()
            else "",
            "teacher": self.profile["name"],
        })

    def _render_table(self, items: List[PermissionRequest]) -> None:
        if self._current_view in ("dashboard", "book", "review"):
            return
        if not hasattr(self, "table") or not self.table.winfo_exists():
            return
        self._table_rows = items
        for widget in self.table.winfo_children():
            widget.destroy()

        headers = ["Request ID", "Student", "Adm No", "Class",
                   "Reason", "Lab", "Status", "Requested"]
        for c, text in enumerate(headers):
            ctk.CTkLabel(self.table, text=text,
                         font=ctk.CTkFont(size=13, weight="bold")
                         ).grid(row=0, column=c, sticky="w", padx=8, pady=6)

        if not items:
            ctk.CTkLabel(self.table, text="No requests found.",
                         text_color="gray").grid(
                row=1, column=0, columnspan=8, pady=24)
            return

        for r, req in enumerate(items, start=1):
            values = [req.request_uid, req.student_name,
                      req.admission_number, req.student_class,
                      (req.reason[:38] + "…") if len(req.reason) > 38
                      else req.reason,
                      req.lab, req.status, req.date_requested]
            for c, value in enumerate(values):
                color = STATUS_COLORS.get(value) if c == 6 else None
                ctk.CTkLabel(self.table, text=value,
                             font=ctk.CTkFont(size=12),
                             text_color=color or ("gray10", "gray90")
                             ).grid(row=r, column=c, sticky="w",
                                    padx=8, pady=4)

    def _export(self, kind: str, title: str) -> None:
        if not self._table_rows:
            messagebox.showinfo(config.APP_NAME, "Nothing to export.")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        if kind == "pdf":
            path = filedialog.asksaveasfilename(
                defaultextension=".pdf",
                initialfile=f"{config.APP_NAME}_Report_{stamp}.pdf",
                filetypes=[("PDF files", "*.pdf")])
            if path:
                try:
                    export_pdf(path, self._table_rows, title)
                    messagebox.showinfo(config.APP_NAME,
                                        f"PDF report saved:\n{path}")
                except Exception as exc:
                    logger.exception("PDF export failed")
                    messagebox.showerror(config.APP_NAME,
                                         f"PDF export failed:\n{exc}")
        else:
            path = filedialog.asksaveasfilename(
                defaultextension=".xlsx",
                initialfile=f"{config.APP_NAME}_Report_{stamp}.xlsx",
                filetypes=[("Excel files", "*.xlsx")])
            if path:
                try:
                    export_excel(path, self._table_rows)
                    messagebox.showinfo(config.APP_NAME,
                                        f"Excel report saved:\n{path}")
                except Exception as exc:
                    logger.exception("Excel export failed")
                    messagebox.showerror(config.APP_NAME,
                                         f"Excel export failed:\n{exc}")

    # ------------------------------------------------------------------
    # Networking (UI thread side)
    # ------------------------------------------------------------------

    def _refresh_stats(self) -> None:
        self.net_client.send({"type": "fetch_stats",
                          "teacher": self.profile["name"]})

    def _auto_refresh(self) -> None:
        """Periodic live refresh of the current view."""
        if self.net_client.connected:
            if self._current_view == "dashboard":
                self._refresh_stats()
            elif self._current_view == "review":
                self._fetch_review()
            elif self._current_view in ("pending_ict", "approved",
                                        "denied", "history"):
                self._fetch_table(getattr(self, "_table_status", None))
        self.after(config.AUTO_REFRESH_MS, self._auto_refresh)

    def _process_queue(self) -> None:
        """Drain messages pushed by the network thread."""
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
                self.net_client.send({"type": "check_version",
                                     "app": "teacher",
                                     "version": config.APP_VERSION})

        elif mtype == "version_info":
            self._on_version_info(msg)

        elif mtype == "stats":
            self._stats = msg.get("data", self._stats)
            self._apply_stats()

        elif mtype == "requests_list":
            items = [PermissionRequest.from_dict(d)
                     for d in msg.get("data", [])]
            if self._current_view == "review":
                self._render_review(items)
            else:
                self._render_table(items)

        elif mtype == "request_saved":
            data = msg.get("data", {})
            destination = ("ICT Department" if data.get("route") ==
                          config.ROUTE_ICT_DIRECT else "your review queue")
            notification.notify(
                "Request Sent",
                f"Request {data.get('request_uid')} was sent to {destination}.")
            self._refresh_stats()

        elif mtype == "recommendation_saved":
            notification.notify(
                "Recommendation Sent",
                f"Your recommendation for {msg.get('data', {}).get('request_uid')} "
                "was forwarded to the ICT Department.")
            self._refresh_stats()
            if self._current_view == "review":
                self._fetch_review()

        elif mtype == "status_update":
            self._on_decision(msg.get("data", {}))

        elif mtype == "error":
            logger.warning("Server error: %s", msg.get("message"))
            messagebox.showerror(config.APP_NAME, msg.get("message", "Unknown error"))

    def _has_stake(self, data: dict) -> bool:
        """Whether this teacher should be alerted about a final decision:
        either it's their own booking, or a request that was routed to
        them for a recommendation."""
        if data.get("teacher") != self.profile["name"]:
            return False
        return (data.get("origin") == config.ORIGIN_TEACHER
                or data.get("route") == config.ROUTE_TEACHER)

    def _on_decision(self, data: dict) -> None:
        """ICT Department approved/denied a request, or a request routed
        to us just moved from Pending Teacher to Pending ICT."""
        self._refresh_stats()
        if self._current_view == "review":
            self._fetch_review()
        elif self._current_view in ("pending_ict", "approved", "denied", "history"):
            self._fetch_table(getattr(self, "_table_status", None))

        if not self._has_stake(data):
            return

        status = data.get("status")
        if status not in (config.STATUS_APPROVED, config.STATUS_DENIED):
            return  # only alert on the final decision, not intermediate forwarding

        student = data.get("student_name", "")
        uid = data.get("request_uid", "")
        remarks = data.get("remarks", "")

        approved = status == config.STATUS_APPROVED
        title = "Permission Approved ✅" if approved else "Permission Denied ❌"
        body = f"{student}  ({uid})"
        if remarks:
            body += f"\nRemarks: {remarks}"

        notification.play_sound("success" if approved else "error")
        notification.notify(title, body)
        messagebox.showinfo(title, body)

    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        self.net_client.stop()
        self.destroy()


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
        dialog = TeacherProfileDialog(bootstrap)
        bootstrap.wait_window(dialog)
        if not dialog.result:
            bootstrap.destroy()
            return
        profile = dialog.result
        save_profile(profile)
        bootstrap.destroy()

    TeacherApp(profile).mainloop()


if __name__ == "__main__":
    main()
