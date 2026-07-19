"""
Julinote - ctk_common.py
Small CustomTkinter widgets shared between teacher.py and student.py
(both already depend on CustomTkinter). Not imported by receiver.py,
which stays deliberately CTk-free — see receiver.py's module docstring.
"""

from __future__ import annotations

import tkinter.messagebox as messagebox
from tkinter import filedialog
from typing import Optional

import customtkinter as ctk

import config

MODE_LABEL_SERVER = "Network Server"
MODE_LABEL_SHARED = "Shared Folder"


class ServerAddressDialog(ctk.CTkToplevel):
    """Modal connection-settings prompt. Used both as a first-run
    bootstrap (before the main window exists) and later as a "Server
    Settings" dialog opened from within a running app. Offers two
    connection modes (see config.MODE_SERVER / config.MODE_SHARED_FOLDER,
    network.create_client()): connecting to server.py over the LAN (the
    original behaviour), or reading/writing a shared database file
    directly with no server/firewall involved at all."""

    def __init__(self, master, existing: Optional[dict] = None):
        super().__init__(master)
        self.title(f"{config.APP_NAME} — Connection Settings")
        self.geometry("420x420")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.grid_columnconfigure(0, weight=1)
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # must Save to close

        self.result: Optional[dict] = None
        existing = existing or {}
        self._server_host = existing.get("server_host") or ""
        self._shared_db_path = existing.get("shared_db_path") or ""

        ctk.CTkLabel(self, text="How should this app connect?",
                     font=ctk.CTkFont(size=18, weight="bold")
                     ).pack(pady=(24, 4))
        ctk.CTkLabel(self, text="Ask your ICT Department which option to use.",
                     font=ctk.CTkFont(size=12), text_color="gray",
                     wraplength=340, justify="center").pack(pady=(0, 14))

        self.mode_switch = ctk.CTkSegmentedButton(
            self, values=[MODE_LABEL_SERVER, MODE_LABEL_SHARED],
            command=self._on_mode_changed)
        self.mode_switch.set(
            MODE_LABEL_SHARED if existing.get("mode") == config.MODE_SHARED_FOLDER
            else MODE_LABEL_SERVER)
        self.mode_switch.pack(fill="x", padx=24, pady=(0, 14))

        self._server_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._server_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self._server_frame, text="Server IP Address", anchor="w").grid(
            row=0, column=0, sticky="w", pady=(6, 2))
        self.e_host = ctk.CTkEntry(
            self._server_frame, placeholder_text="e.g. 192.168.1.10", height=38,
            font=ctk.CTkFont(size=14))
        self.e_host.grid(row=1, column=0, sticky="ew")
        self.e_host.insert(0, self._server_host)

        self._shared_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._shared_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self._shared_frame, text="Shared Database File", anchor="w").grid(
            row=0, column=0, sticky="w", pady=(6, 2))
        self.e_path = ctk.CTkEntry(
            self._shared_frame, placeholder_text=r"\\server\share\clpms.db",
            height=38, font=ctk.CTkFont(size=14))
        self.e_path.grid(row=1, column=0, sticky="ew")
        self.e_path.insert(0, self._shared_db_path)
        ctk.CTkButton(self._shared_frame, text="Browse…", width=90, height=38,
                      fg_color="gray40", hover_color="gray30",
                      command=self._browse).grid(row=1, column=1, padx=(8, 0))
        ctk.CTkLabel(self._shared_frame,
                     text="Use the full \\\\server\\share\\... path, not a "
                          "mapped drive letter — drive letters aren't "
                          "guaranteed to match on every computer.",
                     font=ctk.CTkFont(size=11), text_color="gray",
                     wraplength=340, justify="left"
                     ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self._mode_container_row = 2
        for frame in (self._server_frame, self._shared_frame):
            frame.pack(fill="x", padx=24)
        self._on_mode_changed(self.mode_switch.get())

        ctk.CTkButton(self, text="Save", height=50,
                      font=ctk.CTkFont(size=15, weight="bold"),
                      fg_color=config.ACCENT_COLOR,
                      hover_color=config.ACCENT_HOVER,
                      command=self._save).pack(fill="x", padx=24, pady=24)

    def _on_mode_changed(self, selected: str) -> None:
        if selected == MODE_LABEL_SHARED:
            self._server_frame.pack_forget()
            self._shared_frame.pack(fill="x", padx=24)
        else:
            self._shared_frame.pack_forget()
            self._server_frame.pack(fill="x", padx=24)

    def _browse(self) -> None:
        path = filedialog.askopenfilename(
            title="Select the shared database file",
            filetypes=[("Julinote database", "*.db"), ("All files", "*.*")])
        if path:
            self.e_path.delete(0, "end")
            self.e_path.insert(0, path)

    def _save(self) -> None:
        shared_mode = self.mode_switch.get() == MODE_LABEL_SHARED
        if shared_mode:
            path = self.e_path.get().strip()
            if not path:
                messagebox.showwarning(
                    config.APP_NAME, "Please choose the shared database file.")
                return
            self._shared_db_path = path
        else:
            host = self.e_host.get().strip()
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
