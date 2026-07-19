"""
Julinote - window_sizing.py
Sizes a window relative to the actual screen it's running on, so it
never opens larger than a small laptop screen can show, or awkwardly
small on a large monitor.

Pure Tkinter (tk.Tk and ctk.CTk both expose winfo_screenwidth/height and
geometry()) - no CustomTkinter dependency, so this is safe to import from
receiver.py's deliberately CTk-free build too.
"""

from __future__ import annotations


def size_to_screen(window, design_width: int, design_height: int,
                   min_width: int, min_height: int,
                   fraction: float = 0.85) -> None:
    """Set window's geometry to `fraction` of the screen's size, never
    larger than (design_width, design_height) - the size the layout was
    actually designed for - and never smaller than (min_width, min_height).
    Centers the window on screen."""
    window.update_idletasks()
    screen_w = window.winfo_screenwidth()
    screen_h = window.winfo_screenheight()

    width = max(min_width, min(design_width, int(screen_w * fraction)))
    height = max(min_height, min(design_height, int(screen_h * fraction)))

    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 2)
    window.geometry(f"{width}x{height}+{x}+{y}")
    window.minsize(min_width, min_height)
