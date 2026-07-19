# CLPMS — Computer Laboratory Permission Management System

A LAN-based client–server desktop system that replaces the paper permission
process between the Economics teacher and the ICT Department.

- **Server** (`server.py`) — multi-threaded TCP server + SQLite database.
- **Teacher app** (`teacher.py`) — modern CustomTkinter dashboard for
  creating requests, tracking status, searching, and exporting PDF/Excel.
- **ICT receiver** (`receiver.py`) — lightweight, silent, portable popup
  receiver with APPROVE / DENY buttons. Uses only the Python standard
  library for its UI plus Plyer for toasts.

## 1. Requirements

- Windows 10/11 (also runs on Linux/macOS for development)
- Python 3.13+
- Both machines on the same LAN

```bash
pip install -r requirements.txt
```

The receiver machine only needs `plyer` (everything else in its code is
standard library) — or use the packaged `.exe` and install nothing.

## 2. Configure the LAN address

Nothing to configure by hand in the normal case. `server.py` binds every
network interface and answers LAN discovery broadcasts, and every client
(teacher/ICT/student) auto-discovers it on first launch and remembers the
address it found — see `network.py` / `discovery.py`.

The installer also opens the firewall ports the server needs (one UAC
prompt during install, server component only); `server.py` retries this
itself on every startup as a fallback if it's later run elevated. If you
installed before this was added, or Windows Firewall still blocks
connections, add an inbound rule by hand: TCP 5555 and 5557, UDP 55556.

Manual server address entry is still available (each app's "Server
Settings" dialog) for networks where broadcast can't reach — VLANs,
Wi-Fi client isolation, etc. Find the server machine's IP with
`ipconfig` (IPv4 Address) if you need it for that dialog.

## 3. Run

On the server machine (can be the teacher's PC):

```bash
python server.py
```

On the teacher's PC:

```bash
python teacher.py
```

On the ICT Department PC (silent, no console window):

```bash
pythonw receiver.py
```

Workflow: fill the New Request form → **SEND REQUEST** → ICT sees a popup
with the student's details and clicks **APPROVE** or **DENY** → the teacher
instantly receives a *Permission Approved / Denied* popup, sound and toast.
All requests are stored in `database/clpms.db` with automatic timestamps and
unique request IDs (`REQ-XXXXXX`).

## 4. Build portable executables (PyInstaller)

Each platform has its own build script under `installer/`. **PyInstaller
cannot cross-compile** — each script must be run on a machine actually
running that OS; you can't produce a macOS build from Windows, etc.

**Windows** (full installer via Inno Setup):

```powershell
powershell -File installer\build.ps1
```

Produces `installer_output\JulinoteSetup.exe` — a proper installer with
a component picker (Server/Teacher/ICT/Student), Start Menu shortcuts,
and an optional "start with Windows" task. See sections 1-3 above.

**Linux** (simple portable build, no `.deb`/AppImage):

```bash
bash installer/build_linux.sh
bash dist/install.sh
```

Installs to `~/.local/share/julinote` and adds Teacher/ICT
Receiver/Student to your application menu via `.desktop` launchers.
`server` has no launcher by design (see section 5) — the install
script prints how to run it. Needs `python3-tk` from your distro's
package manager (not pip). The ICT receiver's system tray icon needs an
AppIndicator-capable desktop (GNOME needs an extension for this; most
others work out of the box) — see `pystray`'s own docs; without it the
app still runs, just without the tray icon.

**macOS** (simple portable build, no `.dmg`) — **untested**, written
without access to a Mac; treat as best-effort until verified:

```bash
bash installer/build_macos.sh
bash dist/install.sh
```

Installs Teacher/ICT Receiver/Student as `.app` bundles in
`/Applications`. Since these builds aren't code-signed or notarized,
Gatekeeper will likely block the first launch of each — the install
script prints the `xattr -cr` workaround.

> CustomTkinter note: if a build reports missing theme assets, add
> `--collect-all customtkinter` to the relevant PyInstaller command.

## 5. Auto-start the receiver with Windows

1. Press `Win + R`, type `shell:startup`, press Enter.
2. Copy a shortcut of `CLPMS-Receiver.exe` into that folder.

Because it was built with `--noconsole`, it starts silently at logon, sits
idle (event-driven, near-zero CPU) and pops up only when a request arrives.
It reconnects automatically if the server restarts or the network drops.

## 6. Project structure

```
CLPMS/
├── server.py         # TCP server, request handler, broadcasts
├── database.py       # thread-safe SQLite manager
├── config.py         # network + app configuration
├── teacher.py        # CustomTkinter teacher dashboard
├── receiver.py       # lightweight ICT popup receiver
├── network.py        # JSON-over-TCP protocol + reconnecting client
├── notification.py   # Plyer toasts + Windows sounds
├── models.py         # PermissionRequest dataclass
├── database/         # clpms.db (created automatically)
├── logs/             # rotating log files for all three programs
├── assets/icons/     # place custom icons here (optional)
├── assets/images/
├── README.md
└── requirements.txt
```

## 7. Database schema

Table `requests`: `id`, `request_uid`, `student_name`, `admission_number`,
`student_class`, `reason`, `duration`, `lab`, `teacher`,
`status` (Pending / Approved / Denied), `remarks`, `date_requested`,
`date_approved`, `approved_by`.

## 8. Troubleshooting

- **Teacher shows "Reconnecting…"** — check that `server.py` is running
  on the same LAN, and that the firewall rule exists (`server.log` warns
  if it couldn't add one automatically — see section 2). Same-subnet
  broadcast discovery won't cross VLANs or Wi-Fi client isolation; use
  the app's "Server Settings" dialog to enter the server's IP manually
  in that case.
- **Only some clients get live updates, others seem stuck** — check
  Task Manager for more than one `server.exe`. Only one instance can run
  at a time (starting a second now fails with a clear "port already in
  use" message instead of silently starting); having both the "start
  with Windows" option and a manual launch running together is the
  usual cause. Close the extras and restart the one you keep.
- **No toast notifications** — Windows Focus Assist can suppress toasts;
  the Approve/Deny popup window still appears regardless.
- **Two teachers?** — just run `teacher.py` on more machines; the server
  broadcasts decisions to every connected teacher client.
