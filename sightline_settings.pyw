"""
sightline_settings.pyw - settings window for Sightline.

Every change is written to settings.json straight away; the running tray app picks it up within a second.
Opened from the tray icon (Settings...), or on its own with .venv\\Scripts\\pythonw.exe sightline_settings.pyw
"""
import ctypes, tkinter as tk
from tkinter import ttk
import settings_store as store

TITLE = "Sightline - Settings"

# key, label, min, max, step, format, help text
SLIDERS = [
    ("Timing", [
        ("dwell", "Switch delay", 0.2, 2.0, 0.05, "{:.2f} s",
         "How long you must look at the other side before it switches."),
        ("idle_lock", "Pause after typing / mouse", 0.0, 3.0, 0.1, "{:.1f} s",
         "No switching for this long after any keyboard or mouse input."),
        ("fps", "Tracking rate", 5, 30, 1, "{:.0f} fps",
         "Higher reacts a little faster but uses more CPU."),
    ]),
    ("Detection", [
        ("dead_zone", "Middle zone", 0.0, 0.6, 0.02, "{:.0%}",
         "Neutral band between left and right. Wider = you need a clearer look to count as a side."),
        ("face_conf", "Face detection threshold", 0.1, 0.8, 0.05, "{:.0%}",
         "How sure it must be that it sees your face. Lower keeps tracking when your face is partly "
         "covered (e.g. chin on hand); too low may track things that aren't a face. Watch 'face found' "
         "in the preview while you adjust it."),
    ]),
]


class SettingsWindow:
    def __init__(self):
        self.s = store.load()
        self.root = tk.Tk()
        self.root.title(TITLE)
        try:
            import icons
            self.root.iconbitmap(default=icons.ensure_ico())
        except Exception:
            pass  # cosmetic only
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self._pending = None
        self.vars, self.labels = {}, {}

        frm = ttk.Frame(self.root, padding=16)
        frm.grid(sticky="nsew")
        row = 0
        for section, items in SLIDERS:
            ttk.Label(frm, text=section, font=("Segoe UI", 11, "bold")).grid(row=row, column=0, sticky="w",
                                                                              pady=(8 if row else 0, 4))
            row += 1
            for key, label, lo, hi, step, fmt, help_ in items:
                row = self.slider(frm, row, key, label, lo, hi, step, fmt, help_)

        ttk.Label(frm, text="Camera & behaviour", font=("Segoe UI", 11, "bold")).grid(
            row=row, column=0, sticky="w", pady=(8, 4))
        row += 1
        cam = ttk.Frame(frm)
        cam.grid(row=row, column=0, columnspan=3, sticky="w")
        ttk.Label(cam, text="Camera number").pack(side="left")
        self.cam = tk.IntVar(value=self.s["camera"])
        ttk.Spinbox(cam, from_=0, to=5, width=4, textvariable=self.cam, state="readonly",
                    command=lambda: self.set("camera", self.cam.get())).pack(side="left", padx=8)
        ttk.Label(cam, text="(0 = first webcam; try 1 if the wrong one is used)", foreground="#666").pack(side="left")
        row += 1

        self.checks = {}
        for key, label in [("preview", "Show live camera preview (also when Sightline starts)"),
                           ("dry_run", "Dry run - report only, never switch")]:
            v = tk.BooleanVar(value=self.s[key])
            ttk.Checkbutton(frm, text=label, variable=v, command=lambda k=key, v=v: self.set(k, v.get())).grid(
                row=row, column=0, columnspan=3, sticky="w", pady=2)
            self.checks[key] = v
            row += 1
        self.startup = tk.BooleanVar(value=store.startup_enabled())
        ttk.Checkbutton(frm, text="Start with Windows", variable=self.startup,
                        command=lambda: store.set_startup(self.startup.get())).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=2)
        row += 1
        self.start_menu = tk.BooleanVar(value=store.start_menu_enabled())
        ttk.Checkbutton(frm, text="Shortcut in the Start menu", variable=self.start_menu,
                        command=lambda: store.set_start_menu(self.start_menu.get())).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=2)
        row += 1

        ttk.Label(frm, text="Recalibrate and Pause are in the tray icon's menu. Ctrl+Alt+G pauses from anywhere.",
                  foreground="#666").grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 0))
        row += 1
        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="Reset to defaults", command=self.reset).pack(side="left", padx=4)
        ttk.Button(btns, text="Close", command=self.close).pack(side="left")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", lambda e: self.close())

    def slider(self, frm, row, key, label, lo, hi, step, fmt, help_):
        ttk.Label(frm, text=label).grid(row=row, column=0, sticky="w")
        v = tk.DoubleVar(value=self.s[key])
        val = ttk.Label(frm, width=8, anchor="e")
        val.grid(row=row, column=2, sticky="e")

        def moved(_=None):
            x = round(round(v.get() / step) * step, 3)
            if step >= 1:
                x = int(x)
            val.config(text=fmt.format(x))
            if x != self.s[key]:
                self.set(key, x)

        ttk.Scale(frm, from_=lo, to=hi, variable=v, length=260, command=moved).grid(row=row, column=1, padx=10)
        ttk.Label(frm, text=help_, foreground="#666", wraplength=520).grid(row=row + 1, column=0, columnspan=3,
                                                                           sticky="w", pady=(0, 6))
        self.vars[key], self.labels[key] = v, (val, fmt)
        val.config(text=fmt.format(self.s[key]))
        return row + 2

    def set(self, key, value):
        self.s[key] = value
        if self._pending:
            self.root.after_cancel(self._pending)
        self._pending = self.root.after(250, self.flush)  # don't hammer the file while dragging

    def flush(self):
        self._pending = None
        store.save(self.s)

    def reset(self):
        self.s = dict(store.DEFAULTS)
        for k, v in self.vars.items():
            v.set(self.s[k])
            lbl, fmt = self.labels[k]
            lbl.config(text=fmt.format(self.s[k]))
        for k, v in self.checks.items():
            v.set(self.s[k])
        self.cam.set(self.s["camera"])
        self.flush()

    def close(self):
        if self._pending:
            self.root.after_cancel(self._pending)
            self.flush()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


_mutex = None


def main():
    global _mutex
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    _mutex = k32.CreateMutexW(None, False, "Local\\SightlineSettings")  # held until exit
    if k32.GetLastError() == 183:  # already open: bring it forward instead
        h = u32.FindWindowW(None, TITLE)
        if h:
            u32.ShowWindow(h, 9)  # SW_RESTORE
            u32.SetForegroundWindow(h)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on scaled displays
    except Exception:
        pass
    SettingsWindow().run()


if __name__ == "__main__":
    main()
