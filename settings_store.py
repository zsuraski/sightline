"""Settings shared by the tray app and the settings window (settings.json + start with Windows)."""
import json, os, sys, winreg

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "settings.json")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "GazeSwitch"
DEFAULTS = {"camera": 0, "fps": 10, "dwell": 0.6, "idle_lock": 1.2, "dead_zone": 0.24, "face_conf": 0.5,
            "preview": False, "dry_run": False}


def load():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS) as fh:
            s.update({k: v for k, v in json.load(fh).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return s


def save(s):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({k: s[k] for k in DEFAULTS}, fh, indent=2)
    os.replace(tmp, SETTINGS)  # atomic: the tray never reads a half-written file


def mtime():
    try:
        return os.path.getmtime(SETTINGS)
    except OSError:
        return 0.0


def launcher():
    """GazeSwitch.exe (shows as "Gaze Switch" in Windows) if make_exe.py built it, else plain pythonw.exe."""
    exe = os.path.join(HERE, ".venv", "Scripts", "GazeSwitch.exe")
    return exe if os.path.exists(exe) else os.path.join(os.path.dirname(sys.executable), "pythonw.exe")


def startup_command():
    return f'"{launcher()}" "{os.path.join(HERE, "gaze_tray.pyw")}"'


START_MENU_LINK = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs",
                               "Gaze Switch.lnk")


def start_menu_enabled():
    return os.path.exists(START_MENU_LINK)


def set_start_menu(on):
    """Add or remove a "Gaze Switch" shortcut in the Start menu (for this user only)."""
    if not on:
        if os.path.exists(START_MENU_LINK):
            os.remove(START_MENU_LINK)
        return
    import subprocess
    import icons
    # Values travel as environment variables, so paths with spaces or quotes need no escaping.
    env = dict(os.environ, GS_LINK=START_MENU_LINK, GS_TARGET=launcher(),
               GS_ARGS=f'"{os.path.join(HERE, "gaze_tray.pyw")}"', GS_DIR=HERE, GS_ICON=icons.ensure_ico())
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:GS_LINK); "
              "$s.TargetPath = $env:GS_TARGET; $s.Arguments = $env:GS_ARGS; $s.WorkingDirectory = $env:GS_DIR; "
              "$s.IconLocation = $env:GS_ICON; $s.Description = 'Focus the window you are looking at'; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env, check=True,
                   creationflags=0x08000000)  # CREATE_NO_WINDOW


def startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_startup(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass
