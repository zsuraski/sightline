"""
sightline.py - focus the side-by-side window you are looking at, using the webcam.

This module holds the whole engine; sightline_tray.pyw (the tray app) and the console version below use it.

Console version:
  Keys in the preview window:   C = recalibrate   SPACE = pause/resume   Q / Esc / X = quit
  Global hotkey (any app):      Ctrl+Alt+G = pause/resume

  Options:
    --camera N        webcam index (default 0)
    --recalibrate     ignore saved calibration
    --dwell SEC       how long you must look at the other side before it switches (default 0.6)
    --idle-lock SEC   no switching for this long after any keyboard/mouse input (default 1.2)
    --fps N           tracking rate (default 10; higher = snappier but more CPU)
    --no-preview      run without the small preview window
    --dry-run         show what it would switch to, but never change focus
"""
import sys

if sys.platform != "win32":
    sys.exit("Sightline only runs on Windows.")

import argparse, collections, ctypes, ctypes.wintypes as wt, json, os, threading, time, winsound
import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions
from mediapipe.tasks.python import vision
import settings_store

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "face_landmarker.task")
CALIB = os.path.join(HERE, "calibration.json")
PREVIEW = "Sightline"
CALWIN = "Sightline - calibration"

# ================================================================ Win32 helpers
user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixel coordinates
except Exception:
    user32.SetProcessDPIAware()

user32.WindowFromPoint.argtypes = [wt.POINT]
user32.WindowFromPoint.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wt.HWND
user32.GetForegroundWindow.restype = wt.HWND
user32.FindWindowW.restype = wt.HWND
user32.SetWinEventHook.restype = wt.HANDLE

GA_ROOT, SW_RESTORE, SPI_GETWORKAREA, DWMWA_CLOAKED = 2, 9, 0x30, 14
WM_HOTKEY, WM_QUIT, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0312, 0x0012, 0x1, 0x2, 0x4000
EVENT_SYSTEM_FOREGROUND = 0x0003
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def seconds_since_input():
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    user32.GetLastInputInfo(ctypes.byref(li))
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def work_area():
    r = wt.RECT()
    user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
    return r.left, r.top, r.right, r.bottom


def win_text(h, cls=False):
    buf = ctypes.create_unicode_buffer(256)
    (user32.GetClassNameW if cls else user32.GetWindowTextW)(h, buf, 256)
    return buf.value


def root_window(h):
    return user32.GetAncestor(h, GA_ROOT) if h else None


def window_at(x, y):
    """Top-level window at a screen point, ignoring the desktop, taskbar and our own windows."""
    h = root_window(user32.WindowFromPoint(wt.POINT(int(x), int(y))))
    if not h or win_text(h, cls=True) in SHELL_CLASSES or win_text(h) in (PREVIEW, CALWIN):
        return None
    return h


def is_cloaked(h):
    """Hidden by Windows: on another virtual desktop, a suspended store app, ..."""
    v = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(h, DWMWA_CLOAKED, ctypes.byref(v), ctypes.sizeof(v))
    return v.value != 0


def window_rect(h):
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


DWMWA_EXTENDED_FRAME_BOUNDS = 9


def visible_rect(h):
    """The window's visible frame (GetWindowRect also counts invisible resize borders on Windows 10/11)."""
    r = wt.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(h, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                                  ctypes.sizeof(r)) != 0:
        return window_rect(h)
    return r.left, r.top, r.right, r.bottom


def snap_state(h, side):
    """How window h occupies the screen, seen from `side` ('L'/'R'):
    'full'    - maximized, or covering the whole work area
    'snapped' - full height, touching that side's screen edge, 20-80% of the width (Windows snap)
    None      - anything else, e.g. a window you just placed or resized by hand."""
    l, t, r, b = work_area()
    W, H = r - l, b - t
    tol = max(16, int(0.015 * max(W, H)))
    x0, y0, x1, y1 = visible_rect(h)
    full_height = abs(y0 - t) <= tol and abs(y1 - b) <= tol
    if user32.IsZoomed(h) or (full_height and abs(x0 - l) <= tol and abs(x1 - r) <= tol):
        return "full"
    edge = abs(x0 - l) <= tol if side == "L" else abs(x1 - r) <= tol
    if full_height and edge and 0.2 * W <= x1 - x0 <= 0.8 * W:
        return "snapped"
    return None


def usable_on_side(h, side, cover):
    """Window still usable: exists, shown, on this desktop, and still snapped to that side of the screen."""
    if not h or h == cover or not user32.IsWindow(h) or not user32.IsWindowVisible(h):
        return False
    if user32.IsIconic(h) or is_cloaked(h):
        return False
    return snap_state(h, side) == "snapped"


def focus(hwnd):
    """Bring hwnd to the front, working around Windows' focus-stealing protection."""
    fg = user32.GetForegroundWindow()
    if not hwnd or fg == hwnd:
        return bool(hwnd)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    me = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(other and other != me and user32.AttachThreadInput(me, other, True))
    try:
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)


_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)


class WinEvents:
    """A background thread with a Windows message loop that delivers
    - the global hotkey Ctrl+Alt+G (RegisterHotKey: never misses a press), and
    - every change of the foreground window (SetWinEventHook), including ones made while paused."""

    def __init__(self, on_hotkey=None, on_foreground=None, log=print):
        self.on_hotkey, self.on_foreground, self.log = on_hotkey, on_foreground, log
        self._cb = _WINEVENTPROC(self._foreground)  # keep a reference: Windows calls it later
        self._thread_id = None

    def start(self):
        ready = threading.Event()
        threading.Thread(target=self._loop, args=(ready,), daemon=True, name="win-events").start()
        ready.wait(2)

    def stop(self):
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _foreground(self, hook, event, hwnd, id_obj, id_child, thread, ms):
        if self.on_foreground:
            self.on_foreground(root_window(hwnd))

    def _loop(self, ready):
        self._thread_id = kernel32.GetCurrentThreadId()
        hotkey = bool(self.on_hotkey) and user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                                                                 ord("G"))
        if self.on_hotkey and not hotkey:
            self.log("Ctrl+Alt+G is already used by another app; pause from the tray icon instead.")
        hook = user32.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._cb, 0, 0, 0)
        ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and self.on_hotkey:
                self.on_hotkey()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if hook:
            user32.UnhookWinEvent(hook)
        if hotkey:
            user32.UnregisterHotKey(None, 1)


# ================================================================ which windows to switch between
class WindowSwitcher:
    """Finds the two windows to switch between and remembers the half + full screen handoff.

    Split: two different windows visible under the centres of the two halves, where at least one is
    snapped to its side and the other is snapped to the other side or fills the screen. Windows merely
    placed or resized by hand never count, so a window floating over a maximized one is left alone.
    Half + full screen: one window covers both points. Only if Sightline itself just switched from a
    half-screen window to it, looking back to that half's side brings the half window back. Any focus
    change made another way (mouse, keyboard, Alt+Tab) cancels that."""

    def __init__(self):
        self.handoff = None   # (half window we switched away from, its side, window we switched to)
        self.last_set = None  # window Sightline last brought to the front
        self.expected = None  # window being brought forward right now (its focus event isn't "manual")

    def foreground_changed(self, hwnd):
        """Called for every foreground change; forgets the handoff if it wasn't us."""
        if self.last_set and hwnd not in (self.last_set, self.expected):
            self.handoff = self.last_set = None

    def pair(self):
        """(left window, right window), or (None, None) if this isn't a layout to switch in."""
        l, t, r, b = work_area()
        y = (t + b) // 2
        wl, wr = window_at(l + (r - l) * 0.25, y), window_at(l + (r - l) * 0.75, y)
        if wl and wr and wl != wr:
            snap_l, snap_r = snap_state(wl, "L"), snap_state(wr, "R")
            if "snapped" in (snap_l, snap_r) and snap_l and snap_r:
                return wl, wr
            return None, None
        if wl and wl == wr and self.handoff:
            half, side, full = self.handoff
            if full == wl and usable_on_side(half, side, wl):
                return (half, wl) if side == "L" else (wl, half)
        return None, None

    def switch(self, look, pair):
        """Bring the window on side `look` ('L'/'R') of `pair` to the front. Returns True on success."""
        target, other = (pair[0], pair[1]) if look == "L" else (pair[1], pair[0])
        self.expected = target
        if not focus(target):
            return False
        self.handoff = (other, "R" if look == "L" else "L", target) if other != target else None
        self.last_set = target
        return True


# ================================================================ OpenCV window helpers
user32.LoadImageW.restype = wt.HANDLE
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_icons = {}


def set_window_icon(title):
    """Give one of our OpenCV windows the Sightline eye instead of the default Windows icon."""
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return
    if not _icons:
        import icons
        path = icons.ensure_ico()
        for which, metric in ((0, 49), (1, 11)):  # ICON_SMALL: SM_CXSMICON, ICON_BIG: SM_CXICON
            size = user32.GetSystemMetrics(metric)
            _icons[which] = user32.LoadImageW(None, path, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
    for which, hicon in _icons.items():
        if hicon:
            user32.SendMessageW(hwnd, 0x0080, which, hicon)  # WM_SETICON



def window_open(name):
    """False once the user closed the window with X (OpenCV would otherwise silently re-create it)."""
    try:
        return cv2.getWindowProperty(name, cv2.WND_PROP_VISIBLE) >= 1
    except cv2.error:
        return False


def close_window(name):
    try:
        cv2.destroyWindow(name)
        cv2.waitKey(1)
    except cv2.error:
        pass


# ================================================================ tracking
def features(lm):
    """[head turn, eye turn] - both grow in the same image direction; calibration learns the sign."""
    x = lambda i: lm[i].x
    head = (x(1) - x(234)) / max(x(454) - x(234), 1e-6)     # nose tip between the cheek edges
    eye_r = (x(468) - x(33)) / max(x(133) - x(33), 1e-6)    # iris between the eye corners
    eye_l = (x(473) - x(362)) / max(x(263) - x(362), 1e-6)
    return np.array([head, (eye_r + eye_l) / 2])


class CameraError(Exception):
    pass


class Tracker:
    """Webcam + MediaPipe Face Landmarker. read() returns (frame, features or None)."""

    def __init__(self, cam, face_conf=0.5):
        self.cap = cv2.VideoCapture(cam, cv2.CAP_DSHOW)
        if not self.cap.isOpened():
            self.cap.release()
            raise CameraError(f"Could not open camera {cam} (in use by another app?)")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # always the newest frame when we read slowly
        self.lmk, self.face_conf = None, None
        self.set_face_conf(face_conf)
        self.t0, self.last_ts = time.monotonic(), -1

    def set_face_conf(self, c):
        """How sure MediaPipe must be that it sees a face (lower = keeps a partly covered face)."""
        c = float(min(max(c, 0.05), 0.95))
        if c == self.face_conf:
            return
        if self.lmk:
            self.lmk.close()
        opts = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=MODEL),
            running_mode=vision.RunningMode.VIDEO, num_faces=1,
            min_face_detection_confidence=c, min_face_presence_confidence=c, min_tracking_confidence=c)
        self.lmk = vision.FaceLandmarker.create_from_options(opts)
        self.face_conf = c

    def read(self):
        """Returns (frame, feature vector or None); frame is None if the camera failed."""
        ok, frame = self.cap.read()
        if not ok:
            return None, None
        frame = cv2.flip(frame, 1)
        ts = max(int((time.monotonic() - self.t0) * 1000), self.last_ts + 1)  # must keep increasing
        self.last_ts = ts
        img = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        res = self.lmk.detect_for_video(img, ts)
        return frame, (features(res.face_landmarks[0]) if res.face_landmarks else None)

    def close(self):
        self.cap.release()
        self.lmk.close()


# ================================================================ calibration
def load_calibration():
    try:
        with open(CALIB) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def fit_calibration(left_samples, right_samples):
    """Calibration from feature samples taken while looking left / right. Returns (calibration, separation);
    separation is the left-right distance in units of noise (above ~4 is good)."""
    L, R = np.array(left_samples), np.array(right_samples)
    scale = np.concatenate([L - L.mean(0), R - R.mean(0)]).std(0) + 1e-6  # per-feature noise
    cal = {"left": L.mean(0).tolist(), "right": R.mean(0).tolist(), "scale": scale.tolist()}
    return cal, float(np.linalg.norm((R.mean(0) - L.mean(0)) / scale))


def calibrate(tr):
    """Dot on the left, then the right (twice). Saves and returns (calibration, separation), or None."""
    l, t, r, b = work_area()
    w, h = r - l, b - t
    cv2.namedWindow(CALWIN, cv2.WINDOW_NORMAL)
    cv2.setWindowProperty(CALWIN, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    cv2.setWindowProperty(CALWIN, cv2.WND_PROP_TOPMOST, 1)
    set_window_icon(CALWIN)
    samples = {"L": [], "R": []}
    try:
        for i, (side, fx) in enumerate([("L", 0.25), ("R", 0.75), ("L", 0.25), ("R", 0.75)]):
            winsound.Beep(880 if side == "R" else 660, 120)
            start = time.monotonic()
            while (elapsed := time.monotonic() - start) < 3.0:
                canvas = np.zeros((h, w, 3), np.uint8)
                cx, cy = int(w * fx), h // 2
                cv2.circle(canvas, (cx, cy), 26, (0, 200, 255), -1)
                cv2.circle(canvas, (cx, cy), 6, (0, 0, 0), -1)
                msg = (f"Look at the dot ({'LEFT' if side == 'L' else 'RIGHT'}) - turn your head a little, "
                       f"as you would to switch windows.   Esc = cancel")
                cv2.putText(canvas, msg, (40, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
                cv2.imshow(CALWIN, canvas)
                if i == 0 and elapsed < 0.3:
                    focus(user32.FindWindowW(None, CALWIN))
                if cv2.waitKey(1) & 0xFF in (27, ord("q")) or not window_open(CALWIN):
                    return None
                _, f = tr.read()
                if f is not None and elapsed > 0.8:  # skip the moment your eyes are travelling
                    samples[side].append(f)
    finally:
        close_window(CALWIN)
    if len(samples["L"]) < 15 or len(samples["R"]) < 15:
        return None
    cal, separation = fit_calibration(samples["L"], samples["R"])
    with open(CALIB, "w") as fh:
        json.dump(cal, fh, indent=2)
    return cal, separation


class Gaze:
    """Projects features onto the left->right calibration line: 0 = left, 1 = right (smoothed)."""

    def __init__(self, cal):
        s = np.array(cal["scale"])
        self.L, self.R = np.array(cal["left"]) / s, np.array(cal["right"]) / s
        self.s, self.d = s, self.R - self.L
        self.value = 0.5

    def update(self, f, fps=30):
        alpha = 1 - 0.7 ** (30 / max(fps, 1))  # same smoothing time whatever the frame rate
        p = float(np.dot(f / self.s - self.L, self.d) / np.dot(self.d, self.d))
        self.value += alpha * (float(np.clip(p, -0.5, 1.5)) - self.value)
        return self.value


# ================================================================ engine
class Engine:
    """The whole loop. Runs in one thread (all OpenCV windows live in that thread).

    Other threads only change settings attributes (camera, fps, dwell, idle_lock, dead_zone, face_conf,
    preview, dry_run) or call toggle_pause(), request_recalibrate() and stop(); the loop picks them up."""

    def __init__(self, on_change=None, log=print, notify=None, quit_on_close=False, **settings):
        for key, value in {**settings_store.DEFAULTS, **settings}.items():
            setattr(self, key, value)
        self.on_change = on_change        # callback(engine) when status / preview changes
        self.on_switch = None             # callback('L'/'R') after each switch, e.g. the tray arrow
        self.log, self.notify = log, notify or log
        self.quit_on_close = quit_on_close
        self.status = "starting"
        self.paused = False
        self.switcher = WindowSwitcher()
        self._seen = collections.deque()  # (time, face found?) over the last 10 s
        self._recalibrate = False
        self._stopped = False

    # ------------------------------------------------ control (from any thread)
    @property
    def stopped(self):
        return self._stopped

    def stop(self):
        self._stopped = True

    def request_recalibrate(self):
        self._recalibrate = True

    def toggle_pause(self):
        self.paused = not self.paused
        winsound.Beep(440 if self.paused else 990, 100)
        self._set_status("paused" if self.paused else "resuming")

    def face_rate(self):
        """Share of frames in the last 10 s where a face was found (None if no data)."""
        return sum(ok for _, ok in self._seen) / len(self._seen) if self._seen else None

    def zone(self):
        """(lo, hi): looking left below lo, right above hi, neutral in between."""
        half = min(max(self.dead_zone, 0.0), 0.9) / 2
        return 0.5 - half, 0.5 + half

    def _set_status(self, s):
        if s != self.status:
            self.status = s
            if self.on_change:
                self.on_change(self)

    # ------------------------------------------------ main loop
    def run(self):
        events = WinEvents(on_hotkey=self.toggle_pause, on_foreground=self.switcher.foreground_changed,
                           log=self.log)
        events.start()
        self._tracker, self._tracker_cam, self._cal, self._gaze = None, None, load_calibration(), None
        self._side, self._candidate, self._since = None, None, 0.0
        self._split, self._split_checked, self._no_split_since = True, 0.0, None
        self._last_pair = None
        try:
            while not self._stopped:
                tick = time.monotonic()
                needs_camera = self._cal is None or self._recalibrate or self._layout_worth_tracking(tick)
                if self.paused and not self._recalibrate:
                    self._idle("paused", release_camera=True, wait=0.1)
                elif not needs_camera:
                    # Nothing side by side: no tracking, and after a grace period no camera either.
                    grace_over = tick - self._no_split_since >= self.CAMERA_GRACE
                    self._idle("idle (no split)", release_camera=grace_over, wait=0.3)
                elif self._ensure_tracker() and self._ensure_calibration():
                    if not self._step():
                        break
                    time.sleep(max(0.0, 1.0 / self.fps - (time.monotonic() - tick)))  # frame-rate cap
        finally:
            events.stop()
            self._release_camera()
            cv2.destroyAllWindows()

    CAMERA_GRACE = 5.0  # seconds without side-by-side windows before the camera is turned off

    def _idle(self, status, wait, release_camera=False):
        if release_camera:
            self._release_camera()  # camera light off
        close_window(PREVIEW)
        self._set_status(status)
        time.sleep(wait)

    def _release_camera(self):
        if self._tracker:
            self._tracker.close()
            self._tracker = None
            self._gaze = None  # start the smoothing fresh when the camera comes back
            self._seen.clear()

    def _ensure_tracker(self):
        """Open the camera (again, if it changed in settings). False if it isn't available."""
        if self._tracker and self._tracker_cam != self.camera:
            self._release_camera()
        if self._tracker:
            return True
        try:
            self._tracker, self._tracker_cam = Tracker(self.camera, self.face_conf), self.camera
            return True
        except CameraError as e:
            self.log(str(e))
            self._set_status("camera busy")
            for _ in range(30):  # try again in 3 s
                if self._stopped or self.paused:
                    break
                time.sleep(0.1)
            return False

    def _ensure_calibration(self):
        """Calibrate if there is no calibration yet or one was requested. False if it was cancelled."""
        if self._cal is not None and not self._recalibrate:
            if self._gaze is None:
                self._gaze = Gaze(self._cal)
            return True
        self._recalibrate = False
        self._set_status("calibrating")
        close_window(PREVIEW)
        result = calibrate(self._tracker)
        if result:
            self._cal, separation = result
            quality = "good" if separation > 4 else "weak: turn your head a little more"
            self.notify(f"Calibrated - separation {separation:.1f} ({quality})")
        elif self._cal is None:
            self.notify("Calibration cancelled - paused. Use Recalibrate to try again.")
            self.paused = True
            return False
        self._gaze, self._side, self._candidate = Gaze(self._cal), None, None
        return True

    def _layout_worth_tracking(self, now):
        """True if there are two windows to switch between (or the preview is on). Checks the window layout
        a few times a second; that needs no camera."""
        if now - self._split_checked > 0.3:
            pair = self.switcher.pair()
            self._split, self._split_checked = pair != (None, None), now
            if pair != self._last_pair:  # log layout changes, so odd switches can be explained later
                self._last_pair = pair
                self.log("layout: " + (f"{win_text(pair[0])[:40]} | {win_text(pair[1])[:40]}"
                                       if self._split else "no side-by-side windows"))
            if self._split:
                self._no_split_since = None
            elif self._no_split_since is None:
                self._no_split_since = now
        return self._split or self.preview

    def _step(self):
        """One frame: track, decide, draw the preview. Returns False to quit (preview closed, console)."""
        self._tracker.set_face_conf(self.face_conf)  # no-op unless changed in settings
        frame, f = self._tracker.read()
        if frame is None:  # camera unplugged or taken by another app
            self._release_camera()
            return True
        now = time.monotonic()
        self._seen.append((now, f is not None))
        while self._seen[0][0] < now - 10:
            self._seen.popleft()

        value, look = None, None
        if f is None:
            self._set_status("no face")
        else:
            value = self._gaze.update(f, self.fps)
            lo, hi = self.zone()
            look = "L" if value < lo else "R" if value > hi else None
            self._set_status("dry run" if self.dry_run else "active")
            self._decide(look, now)

        if not self.preview:
            close_window(PREVIEW)
            return True
        if self._show_preview(frame, value, look):
            return True
        if self.quit_on_close:
            return False
        self.preview = False  # closed with X: remember that
        if self.on_change:
            self.on_change(self)
        return True

    def _decide(self, look, now):
        """Switch once you've looked at the other side for `dwell` seconds.

        `_side` is the side last switched to. A manual focus change doesn't reset it, so Sightline
        doesn't fight you: it switches again only once your gaze moves to the other side."""
        if look != self._candidate:
            self._candidate, self._since = look, now
        if not look or look == self._side or now - self._since < self.dwell:
            return
        pair = self.switcher.pair()
        if pair == (None, None):
            self._side = look  # not a layout to switch in
            return
        if seconds_since_input() < self.idle_lock:
            return  # you're typing / using the mouse: wait
        target = pair[0] if look == "L" else pair[1]
        where = "LEFT" if look == "L" else "RIGHT"
        if self.dry_run:
            self.log(f"would focus {where}: {win_text(target)[:60]}")
        elif self.switcher.switch(look, pair):
            self.log(f"focused {where}: {win_text(target)[:60]}")
        else:
            self.log(f"Windows refused to focus {where}: {win_text(target)[:60]}")
        self._side = look  # also after a refusal: don't retry on every frame
        if self.on_switch:
            try:
                self.on_switch(look)
            except Exception as e:  # a display problem must never stop the engine
                self.log(f"on_switch failed: {e}")

    def _show_preview(self, frame, value, look):
        """Draw the preview; returns False if the user closed it."""
        first = not window_open(PREVIEW)
        if first:
            cv2.namedWindow(PREVIEW, cv2.WINDOW_AUTOSIZE)
            cv2.setWindowProperty(PREVIEW, cv2.WND_PROP_TOPMOST, 1)
            set_window_icon(PREVIEW)
            l, _, r, b = work_area()
            cv2.moveWindow(PREVIEW, (l + r) // 2 - 160, b - 300)  # bottom middle, over the split
        small = cv2.resize(frame, (320, 240))
        y = 220
        lo, hi = self.zone()
        cv2.rectangle(small, (10, y), (310, y + 12), (60, 60, 60), -1)
        cv2.rectangle(small, (10 + int(300 * lo), y), (10 + int(300 * hi), y + 12), (90, 90, 90), -1)
        if value is not None:
            cv2.circle(small, (10 + int(300 * float(np.clip(value, 0, 1))), y + 6), 8, (0, 220, 255), -1)
        label = {"L": "LEFT", "R": "RIGHT", None: "middle"}[look] if value is not None else "no face"
        if self.dry_run:
            label += "  (dry run)"
        cv2.putText(small, label, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
        rate = self.face_rate()
        if rate is not None:
            colour = (0, 255, 0) if rate >= 0.95 else (0, 200, 255) if rate >= 0.8 else (0, 0, 255)
            text = f"face found {rate:.0%} of last 10 s"
            cv2.putText(small, text, (10, 206), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
            cv2.putText(small, text, (10, 206), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1)
        cv2.imshow(PREVIEW, small)
        key = cv2.waitKey(1) & 0xFF
        if key == ord(" "):
            self.toggle_pause()
        elif key == ord("c"):
            self.request_recalibrate()
        elif key in (ord("q"), 27):
            return False
        return first or window_open(PREVIEW)


# ================================================================ console version
def main():
    d = settings_store.DEFAULTS
    ap = argparse.ArgumentParser(description="Focus the side-by-side window you are looking at.")
    ap.add_argument("--camera", type=int, default=d["camera"])
    ap.add_argument("--recalibrate", action="store_true")
    ap.add_argument("--dwell", type=float, default=d["dwell"])
    ap.add_argument("--idle-lock", type=float, default=d["idle_lock"])
    ap.add_argument("--fps", type=float, default=d["fps"])
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    engine = Engine(quit_on_close=True, camera=a.camera, dwell=a.dwell, idle_lock=a.idle_lock, fps=a.fps,
                    preview=not a.no_preview, dry_run=a.dry_run)
    if a.recalibrate:
        engine.request_recalibrate()
    print("Running. Ctrl+Alt+G pauses; Q quits the preview." + (" [DRY RUN]" if a.dry_run else ""))
    try:
        engine.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
