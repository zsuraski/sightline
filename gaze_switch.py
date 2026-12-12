"""
gaze_switch.py - focus the side-by-side window you are looking at, using the webcam.

Console version (the tray app gaze_tray.pyw uses the same Engine).

Keys in the preview window:   C = recalibrate   SPACE = pause/resume   Q / Esc / X = quit
Global hotkey (any app):      Ctrl+Alt+G = pause/resume

Options:
  --camera N        webcam index (default 0)
  --recalibrate     ignore saved calibration
  --dwell SEC       how long you must look at the other side before it switches (default 0.6)
  --idle-lock SEC   no switching for this long after any keyboard/mouse input (default 1.2)
  --no-preview      run without the small preview window
  --dry-run         show what it would switch to, but never change focus
  --fps N           tracking rate (default 10; higher = snappier but more CPU)
"""
import argparse, ctypes, ctypes.wintypes as wt, json, os, threading, time, winsound
import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions
from mediapipe.tasks.python import vision

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "face_landmarker.task")
CALIB = os.path.join(HERE, "calibration.json")
PREVIEW = "Gaze Switch"
CALWIN = "Gaze Switch - calibration"
LO, HI = 0.38, 0.62  # dead zone in the middle of the left(0)..right(1) scale

# ---------------------------------------------------------------- Win32 bits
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
GA_ROOT, SW_RESTORE, SPI_GETWORKAREA = 2, 9, 0x30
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


def window_at(x, y):
    h = user32.WindowFromPoint(wt.POINT(int(x), int(y)))
    h = user32.GetAncestor(h, GA_ROOT) if h else None
    if not h or win_text(h, cls=True) in SHELL_CLASSES or win_text(h) in (PREVIEW, CALWIN):
        return None
    return h


DWMWA_CLOAKED = 14


def _cloaked(h):  # hidden by Windows: other virtual desktop, suspended store app, ...
    v = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(h, DWMWA_CLOAKED, ctypes.byref(v), ctypes.sizeof(v))
    return v.value != 0


def _rect(h):
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _still_there(h, side, cover):
    """Window still usable: exists, shown, on this desktop, still on that side of the screen."""
    if not h or h == cover or not user32.IsWindow(h) or not user32.IsWindowVisible(h):
        return False
    if user32.IsIconic(h) or _cloaked(h):
        return False
    l, t, r, b = work_area()
    x0, _, x1, _ = _rect(h)
    cx, mid = (x0 + x1) / 2, (l + r) / 2
    return cx < mid if side == "L" else cx > mid


# Half + full screen pairing. Only valid while the last focus change was made by Gaze Switch:
#   _handoff = (half window we switched away from, its side, window we switched to)
#   _last_set = window Gaze Switch last brought to the front
# If the foreground window changes any other way (mouse, keyboard, Alt+Tab), both are cleared.
_handoff = None
_last_set = None
_expected = None  # window Gaze Switch is about to bring forward (its own focus event is not "manual")


def expect_switch(target):
    global _expected
    _expected = target


def note_switch(prev, side_of_prev, target):
    """Record a switch made by Gaze Switch (prev -> target)."""
    global _handoff, _last_set, _expected
    _handoff = (prev, side_of_prev, target) if prev and prev != target else None
    _last_set = _expected = target


_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
_watch_started = False


def _on_foreground(hook, event, hwnd, id_obj, id_child, thread, ms):
    global _handoff, _last_set
    root = user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None
    if _last_set and root not in (_last_set, _expected):
        _handoff, _last_set = None, None


_on_foreground_cb = _WINEVENTPROC(_on_foreground)


def start_focus_watch():
    """Windows tells us about every foreground change (even while paused), so no manual switch is missed."""
    global _watch_started
    if _watch_started:
        return
    _watch_started = True

    def pump():
        user32.SetWinEventHook.restype = wt.HANDLE
        user32.SetWinEventHook(3, 3, None, _on_foreground_cb, 0, 0, 0)  # EVENT_SYSTEM_FOREGROUND, out of context
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    threading.Thread(target=pump, daemon=True, name="focus-watch").start()


def check_manual_focus():
    """Call every frame: forget the handoff once the user changes focus themselves."""
    global _handoff, _last_set
    if _last_set and user32.GetForegroundWindow() not in (_last_set, _expected):
        _handoff, _last_set = None, None


def side_windows():
    """(left window, right window) to switch between, or (None, None) if this isn't a split layout.

    Classic split: two different windows visible under the centres of the two halves.
    Half + full screen: one window covers both points. Only if Gaze Switch itself just switched from a
    half-screen window to this one, looking back to that half's side brings the half window back."""
    l, t, r, b = work_area()
    y = (t + b) // 2
    wl, wr = window_at(l + (r - l) * 0.25, y), window_at(l + (r - l) * 0.75, y)
    if wl and wr and wl != wr:
        return wl, wr
    if wl and wl == wr and _handoff:
        half, side, full = _handoff
        if full == wl and _still_there(half, side, wl):
            return (half, wl) if side == "L" else (wl, half)
    return None, None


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
        ok = user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)
    return bool(ok)


def hotkey_down():  # Ctrl+Alt+G (callers detect the press edge)
    down = lambda vk: user32.GetAsyncKeyState(vk) & 0x8000
    return bool(down(0x11) and down(0x12) and down(ord("G")))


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


# ---------------------------------------------------------------- tracking
def features(lm):
    """[head turn, eye turn] - both grow in the same image direction; calibration learns the sign."""
    x = lambda i: lm[i].x
    head = (x(1) - x(234)) / max(x(454) - x(234), 1e-6)                # nose between cheek edges
    eye_r = (x(468) - x(33)) / max(x(133) - x(33), 1e-6)               # iris between eye corners
    eye_l = (x(473) - x(362)) / max(x(263) - x(362), 1e-6)
    return np.array([head, (eye_r + eye_l) / 2])


class CameraError(Exception):
    pass


class Tracker:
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
        ts = max(int((time.monotonic() - self.t0) * 1000), self.last_ts + 1)
        self.last_ts = ts
        img = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        res = self.lmk.detect_for_video(img, ts)
        return frame, (features(res.face_landmarks[0]) if res.face_landmarks else None)

    def close(self):
        self.cap.release()
        self.lmk.close()


def load_calibration():
    try:
        with open(CALIB) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def calibrate(tr):
    """Dot on the left, then the right (twice). Returns (calibration, separation) or None if cancelled."""
    l, t, r, b = work_area()
    w, h = r - l, b - t
    cv2.namedWindow(CALWIN, cv2.WINDOW_NORMAL)
    cv2.setWindowProperty(CALWIN, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    cv2.setWindowProperty(CALWIN, cv2.WND_PROP_TOPMOST, 1)
    samples = {"L": [], "R": []}
    try:
        for i, (side, fx) in enumerate([("L", 0.25), ("R", 0.75), ("L", 0.25), ("R", 0.75)]):
            winsound.Beep(880 if side == "R" else 660, 120)
            start = time.monotonic()
            while (el := time.monotonic() - start) < 3.0:
                canvas = np.zeros((h, w, 3), np.uint8)
                cx, cy = int(w * fx), h // 2
                cv2.circle(canvas, (cx, cy), 26, (0, 200, 255), -1)
                cv2.circle(canvas, (cx, cy), 6, (0, 0, 0), -1)
                msg = (f"Look at the dot ({'LEFT' if side == 'L' else 'RIGHT'}) - turn your head a little, "
                       f"as you would to switch windows.   Esc = cancel")
                cv2.putText(canvas, msg, (40, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
                cv2.imshow(CALWIN, canvas)
                if i == 0 and el < 0.3:
                    focus(user32.FindWindowW(None, CALWIN))
                if cv2.waitKey(1) & 0xFF in (27, ord("q")) or not window_open(CALWIN):
                    return None
                _, f = tr.read()
                if f is not None and el > 0.8:  # skip the moment your eyes are travelling
                    samples[side].append(f)
    finally:
        close_window(CALWIN)
    L, R = np.array(samples["L"]), np.array(samples["R"])
    if len(L) < 15 or len(R) < 15:
        return None
    scale = np.concatenate([L - L.mean(0), R - R.mean(0)]).std(0) + 1e-6  # per-feature noise
    cal = {"left": L.mean(0).tolist(), "right": R.mean(0).tolist(), "scale": scale.tolist()}
    with open(CALIB, "w") as fh:
        json.dump(cal, fh, indent=2)
    return cal, float(np.linalg.norm((R.mean(0) - L.mean(0)) / scale))


class Gaze:
    """Projects features onto the left->right calibration line: 0 = left, 1 = right."""
    def __init__(self, cal):
        s = np.array(cal["scale"])
        self.L, self.R = np.array(cal["left"]) / s, np.array(cal["right"]) / s
        self.s, self.d = s, self.R - self.L
        self.ema = 0.5

    def update(self, f, fps=30):
        alpha = 1 - 0.7 ** (30 / max(fps, 1))  # same smoothing time whatever the frame rate
        p = float(np.dot(f / self.s - self.L, self.d) / np.dot(self.d, self.d))
        self.ema += alpha * (float(np.clip(p, -0.5, 1.5)) - self.ema)
        return self.ema


# ---------------------------------------------------------------- engine
class Engine:
    """The whole loop. Runs in one thread (all OpenCV windows live in that thread).
    Other threads only flip the flags: paused, preview, dry_run, request_recalibrate(), stop()."""

    def __init__(self, camera=0, dwell=0.6, idle_lock=1.2, dry_run=False, preview=True,
                 quit_on_close=False, on_change=None, log=print, notify=None, fps=10):
        self.camera, self.dwell, self.idle_lock, self.fps = camera, dwell, idle_lock, fps
        self.dry_run, self.preview, self.quit_on_close = dry_run, preview, quit_on_close
        self.on_change, self.log, self.notify = on_change, log, notify or log
        self.dead_zone = HI - LO  # width of the neutral band in the middle (0..1 scale)
        self.face_conf = 0.5      # MediaPipe face detection threshold
        self.on_switch = None     # callback(side 'L'/'R') after each switch, e.g. tray arrow
        self._seen = []           # (time, face found?) over the last 10 s, for the face-found readout
        self.paused = False
        self.status = "starting"
        self._recal = False
        self._stop = False

    # -- control (thread-safe enough: plain flag writes)
    def request_recalibrate(self):
        self._recal = True

    def stop(self):
        self._stop = True

    def toggle_pause(self):
        self.paused = not self.paused
        winsound.Beep(440 if self.paused else 990, 100)
        self._set_status("paused" if self.paused else "resuming")

    def _switched(self, look):
        if self.on_switch:
            try:
                self.on_switch(look)
            except Exception:
                pass

    def face_rate(self):
        """Share of frames in the last 10 s where a face was found (None if no data)."""
        return sum(ok for _, ok in self._seen) / len(self._seen) if self._seen else None

    def zone(self):
        half = min(max(self.dead_zone, 0.0), 0.9) / 2
        return 0.5 - half, 0.5 + half

    def _set_status(self, s):
        if s != self.status:
            self.status = s
            if self.on_change:
                self.on_change(self)

    # -- main loop
    def run(self):
        tr, gaze, cal = None, None, load_calibration()
        side, candidate, since, hk_was = None, None, 0.0, False
        split, split_checked, tr_cam = True, 0.0, None
        start_focus_watch()
        try:
            while not self._stop:
                tick = time.monotonic()
                hk = hotkey_down()
                if hk and not hk_was:
                    self.toggle_pause()
                hk_was = hk

                if self.paused and not self._recal:
                    if tr:                                   # release the camera (light off)
                        tr.close(); tr = None
                    close_window(PREVIEW)
                    self._set_status("paused")
                    time.sleep(0.1)
                    continue

                if tr and tr_cam != self.camera:                 # camera changed in settings
                    tr.close(); tr = None
                if tr is None:
                    try:
                        tr, tr_cam = Tracker(self.camera, self.face_conf), self.camera
                    except CameraError as e:
                        self._set_status("camera busy")
                        self.log(str(e))
                        for _ in range(30):                  # retry in 3 s, still polling the hotkey
                            if self._stop or self.paused or hotkey_down():
                                break
                            time.sleep(0.1)
                        continue

                if cal is None or self._recal:
                    self._recal = False
                    self._set_status("calibrating")
                    close_window(PREVIEW)
                    res = calibrate(tr)
                    if res:
                        cal, sep = res
                        self.notify(f"Calibrated - separation {sep:.1f} "
                                    f"({'good' if sep > 4 else 'weak: turn your head a little more'})")
                    elif cal is None:
                        self.notify("Calibration cancelled - paused. Use Recalibrate to try again.")
                        self.paused = True
                        continue
                    gaze, side, candidate = None, None, None
                if gaze is None:
                    gaze = Gaze(cal)

                # No two windows side by side -> nothing to decide; skip the tracking (saves CPU).
                check_manual_focus()
                if tick - split_checked > 1.0:
                    wl, wr = side_windows()
                    split, split_checked = bool(wl and wr and wl != wr), tick
                if not split and not self.preview:
                    self._set_status("idle (no split)")
                    close_window(PREVIEW)
                    time.sleep(0.3)
                    continue

                tr.set_face_conf(self.face_conf)                 # no-op unless changed in settings
                frame, f = tr.read()
                if frame is None:                            # camera unplugged / grabbed
                    tr.close(); tr = None
                    continue
                now = time.monotonic()
                self._seen.append((now, f is not None))
                while self._seen and self._seen[0][0] < now - 10:
                    self._seen.pop(0)

                v, look = None, None
                if f is None:
                    self._set_status("no face")
                else:
                    v = gaze.update(f, self.fps)
                    lo, hi = self.zone()
                    look = "L" if v < lo else "R" if v > hi else None
                    self._set_status("dry run" if self.dry_run else "active")
                    if look != candidate:
                        candidate, since = look, now
                    if look and look != side and now - since >= self.dwell:
                        wl, wr = side_windows()
                        if not (wl and wr and wl != wr):
                            side = look                      # not a side-by-side layout
                        elif seconds_since_input() >= self.idle_lock:
                            target = wl if look == "L" else wr
                            name = win_text(target)[:60]
                            if self.dry_run:
                                self.log(f"would focus {'LEFT' if look == 'L' else 'RIGHT'}: {name}")
                                self._switched(look)
                            elif expect_switch(target) or focus(target):
                                other = "R" if look == "L" else "L"
                                note_switch(wr if look == "L" else wl, other, target)
                                self.log(f"focused {'LEFT' if look == 'L' else 'RIGHT'}: {name}")
                                self._switched(look)
                            side = look

                if self.preview:
                    if not self._show_preview(frame, v, look):
                        if self.quit_on_close:
                            break
                        self.preview = False
                        if self.on_change:
                            self.on_change(self)
                else:
                    close_window(PREVIEW)

                rest = 1.0 / self.fps - (time.monotonic() - tick)  # frame-rate cap
                if rest > 0:
                    time.sleep(rest)
        finally:
            if tr:
                tr.close()
            cv2.destroyAllWindows()

    def _show_preview(self, frame, v, look):
        """Draw the preview; returns False if the user closed it."""
        first = not window_open(PREVIEW)
        if first:
            cv2.namedWindow(PREVIEW, cv2.WINDOW_AUTOSIZE)
            cv2.setWindowProperty(PREVIEW, cv2.WND_PROP_TOPMOST, 1)
            l, t, r, b = work_area()
            cv2.moveWindow(PREVIEW, (l + r) // 2 - 160, b - 300)  # bottom middle, over the split
        small = cv2.resize(frame, (320, 240))
        y = 220
        cv2.rectangle(small, (10, y), (310, y + 12), (60, 60, 60), -1)
        lo, hi = self.zone()
        cv2.rectangle(small, (10 + int(300 * lo), y), (10 + int(300 * hi), y + 12), (90, 90, 90), -1)
        if v is not None:
            cv2.circle(small, (10 + int(300 * float(np.clip(v, 0, 1))), y + 6), 8, (0, 220, 255), -1)
        label = {"L": "LEFT", "R": "RIGHT", None: "middle"}[look] if v is not None else "no face"
        if self.dry_run:
            label += "  (dry run)"
        cv2.putText(small, label, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
        rate = self.face_rate()
        if rate is not None:
            colour = (0, 255, 0) if rate >= 0.95 else (0, 200, 255) if rate >= 0.8 else (0, 0, 255)
            txt = f"face found {rate:.0%} of last 10 s"
            cv2.putText(small, txt, (10, 206), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
            cv2.putText(small, txt, (10, 206), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1)
        cv2.imshow(PREVIEW, small)
        k = cv2.waitKey(1) & 0xFF
        if k == ord(" "):
            self.toggle_pause()
        elif k == ord("c"):
            self.request_recalibrate()
        elif k in (ord("q"), 27):
            return False
        return first or window_open(PREVIEW)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", type=int, default=0)
    ap.add_argument("--recalibrate", action="store_true")
    ap.add_argument("--dwell", type=float, default=0.6)
    ap.add_argument("--idle-lock", type=float, default=1.2)
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fps", type=float, default=10)
    a = ap.parse_args()
    eng = Engine(a.camera, a.dwell, a.idle_lock, a.dry_run, preview=not a.no_preview,
                 quit_on_close=True, fps=a.fps)
    if a.recalibrate:
        eng.request_recalibrate()
    print("Running. Ctrl+Alt+G pauses; Q quits the preview." + (" [DRY RUN]" if a.dry_run else ""))
    try:
        eng.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
