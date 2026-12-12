"""
gaze_tray.pyw - Gaze Switch as a tray app (no console window).

Start:  double-click start_tray.bat (or run .venv\\Scripts\\GazeSwitch.exe gaze_tray.pyw)
Tray icon colour: green = active, grey = paused / idle, orange = no face / camera busy, blue = calibrating.
Left-click the icon = pause/resume (Ctrl+Alt+G does the same from anywhere).
Settings... opens gaze_settings.pyw; changes there apply live. The log is gaze_switch.log.
"""
import ctypes, logging, os, subprocess, sys, threading, time
from logging.handlers import RotatingFileHandler

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import pystray
from PIL import Image, ImageDraw
import gaze_switch as gs
import settings_store as store

log = logging.getLogger("gaze")

# ---------------------------------------------------------------- icon
COLOURS = {"active": (46, 204, 113), "dry run": (46, 204, 113), "paused": (140, 140, 140),
           "idle (no split)": (140, 140, 140), "no face": (230, 126, 34), "camera busy": (230, 126, 34),
           "calibrating": (52, 152, 219)}


def make_icon(status):
    c = COLOURS.get(status, (200, 200, 200))
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 14, 62, 50), fill=(250, 250, 250), outline=(40, 40, 40), width=3)  # eye
    d.ellipse((20, 14, 44, 50), fill=c)                                               # iris
    d.ellipse((27, 25, 37, 39), fill=(20, 20, 20))                                    # pupil
    if status == "paused":
        d.line((6, 58, 58, 6), fill=(200, 40, 40), width=6)
    return img


def _dark_taskbar():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 0
    except OSError:
        return False


def make_arrow(side, status, dry=False):
    """The normal eye with a thin arrow above it, shown for a moment after a switch.
    Black on a light taskbar, white on a dark one; grey when it was only a dry run."""
    img = make_icon(status)
    d = ImageDraw.Draw(img)
    colour = (128, 128, 128) if dry else (235, 235, 235) if _dark_taskbar() else (0, 0, 0)
    y, x0, x1 = 4, 14, 50  # as high as fits: the arrowhead touches the top edge of the icon
    tip, tail = (x0, x1) if side == "L" else (x1, x0)
    back = tip + (7 if side == "L" else -7)
    d.line((tail, y, tip, y), fill=colour, width=3)
    d.line((back, y - 4, tip, y, back, y + 4), fill=colour, width=3, joint="curve")
    return img


# ---------------------------------------------------------------- app
WM_RBUTTONUP = 0x0205


class TrayIcon(pystray.Icon):
    """Rebuilds the menu only at the moment it opens. pystray's update_menu() destroys and recreates the
    native menu, and doing that while the menu is open kills its hover highlight; rebuilding on
    right-click still shows the current status and face-found rate."""

    def _on_notify(self, wparam, lparam):
        if lparam == WM_RBUTTONUP:
            self._update_menu()
        super()._on_notify(wparam, lparam)


class App:
    def __init__(self):
        self.s = store.load()
        self.engine = gs.Engine(on_change=self.refresh, log=log.info, notify=self.notify, **self.s)
        self.engine.on_switch = self.flash_arrow
        self._flash_until = 0.0
        self.mtime = store.mtime()
        self.icon = TrayIcon("GazeSwitch", make_icon("starting"), "Gaze Switch - starting", menu=self.menu())

    def apply(self, s):
        for key in store.DEFAULTS:
            setattr(self.engine, key, s[key])

    def menu(self):
        M = pystray.MenuItem
        return pystray.Menu(
            M(lambda i: f"Status: {self.engine.status}", None, enabled=False),
            M(lambda i: self.face_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            M("Paused  (Ctrl+Alt+G)", lambda: self.engine.toggle_pause(),
              checked=lambda i: self.engine.paused, default=True),   # default = left-click on the icon
            M("Recalibrate", lambda: self.engine.request_recalibrate()),
            M("Settings...", self.open_settings),
            M("Open log", lambda: os.startfile(os.path.join(HERE, "gaze_switch.log"))),
            pystray.Menu.SEPARATOR,
            M("Quit", self.quit),
        )

    def face_text(self):
        r = self.engine.face_rate()
        return "Face found: -" if r is None else f"Face found: {r:.0%} of last 10 s"

    def open_settings(self):
        subprocess.Popen([store.launcher(), os.path.join(HERE, "gaze_settings.pyw")], cwd=HERE)

    def watch_settings(self):
        """Pick up changes the settings window writes to settings.json."""
        while not self.engine.stopped:
            m = store.mtime()
            if m != self.mtime:
                self.mtime = m
                new = store.load()
                changed = {k: v for k, v in new.items() if self.s.get(k) != v}
                if changed:
                    self.s = new
                    self.apply(new)
                    log.info("settings: " + ", ".join(f"{k}={v}" for k, v in changed.items()))
            time.sleep(0.5)

    def flash_arrow(self, side):
        """Show an arrow for the direction it just switched, then go back to the eye."""
        self.icon.icon = make_arrow(side, self.engine.status, dry=self.engine.dry_run)
        self._flash_until = time.monotonic() + 1.2
        threading.Timer(1.25, self._end_flash).start()

    def _end_flash(self):
        if time.monotonic() >= self._flash_until:  # a newer flash keeps its own time
            self.icon.icon = make_icon(self.engine.status)

    def refresh(self, eng=None):
        st = self.engine.status
        if time.monotonic() >= self._flash_until:
            self.icon.icon = make_icon(st)
        self.icon.title = f"Gaze Switch - {st}"
        if self.engine.preview != self.s["preview"]:  # preview closed with X: remember that
            self.s["preview"] = self.engine.preview
            store.save(self.s)
            self.mtime = store.mtime()

    def notify(self, msg):
        log.info(msg)
        try:
            self.icon.notify(msg, "Gaze Switch")
        except Exception:
            pass

    def quit(self):
        self.engine.stop()
        self.worker.join(timeout=5)
        self.icon.stop()

    def run_engine(self):
        try:
            self.engine.run()
        except Exception:
            log.exception("engine crashed")
            self.notify("Gaze Switch stopped after an error - see the log.")

    def run(self):
        log.info("tray started")
        self.worker = threading.Thread(target=self.run_engine, daemon=True)
        self.worker.start()
        threading.Thread(target=self.watch_settings, daemon=True).start()
        self.icon.run()
        log.info("tray stopped")


def setup_logging():
    handler = RotatingFileHandler(os.path.join(HERE, "gaze_switch.log"), maxBytes=1_000_000, backupCount=1,
                                  encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


_mutex = None


def already_running():
    """One copy only: a second one couldn't open the camera anyway."""
    global _mutex
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\GazeSwitchTray")  # held until exit
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def main():
    if already_running():
        ctypes.windll.user32.MessageBoxW(None, "Gaze Switch is already running - look for the eye icon in the tray.",
                                         "Gaze Switch", 0x40)
        return
    setup_logging()
    if store.startup_enabled():  # keep the Windows startup entry pointing at the current launcher
        store.set_startup(True)
    App().run()


if __name__ == "__main__":
    main()
