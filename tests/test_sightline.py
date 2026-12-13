"""Tests for the decision logic. No webcam or real windows needed: those parts are replaced by fakes.

Run:  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import importlib.machinery, importlib.util, json, os, sys, tempfile, threading, time, unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import sightline as sl  # noqa: E402
import settings_store  # noqa: E402

LEFT, RIGHT = np.array([0.40, 0.50]), np.array([0.60, 0.52])
CAL = {"left": LEFT.tolist(), "right": RIGHT.tolist(), "scale": [0.02, 0.02]}


class CalibrationTest(unittest.TestCase):
    def test_fit_and_project(self):
        rng = np.random.default_rng(0)
        cal, separation = sl.fit_calibration(LEFT + rng.normal(0, 0.005, (40, 2)),
                                             RIGHT + rng.normal(0, 0.005, (40, 2)))
        self.assertGreater(separation, 4)
        for target, expected in ((LEFT, 0.0), (RIGHT, 1.0)):
            gaze = sl.Gaze(cal)
            for _ in range(30):
                value = gaze.update(target, fps=10)
            self.assertAlmostEqual(value, expected, delta=0.05)

    def test_smoothing_is_frame_rate_independent(self):
        def after_one_second(fps):
            gaze = sl.Gaze(CAL)
            for _ in range(int(fps)):
                value = gaze.update(RIGHT, fps)
            return value
        self.assertAlmostEqual(after_one_second(10), after_one_second(30), delta=0.02)


class DecideTest(unittest.TestCase):
    """Engine._decide: dwell, typing lock, dry run, layouts that aren't splits."""

    def setUp(self):
        self.engine = sl.Engine(log=lambda *_: None, dwell=0.5, idle_lock=1.0)
        self.engine._side, self.engine._candidate, self.engine._since = None, None, 0.0
        self.switched = []
        self.engine.on_switch = self.switched.append
        self.engine.switcher = mock.Mock()
        self.engine.switcher.pair.return_value = (101, 202)
        self.engine.switcher.switch.return_value = True
        patches = [mock.patch.object(sl, "seconds_since_input", return_value=99),
                   mock.patch.object(sl, "win_text", return_value="window")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_switches_only_after_dwell(self):
        self.engine._decide("R", now=10.0)
        self.engine._decide("R", now=10.3)
        self.assertEqual(self.switched, [])
        self.engine._decide("R", now=10.6)
        self.assertEqual(self.switched, ["R"])
        self.engine.switcher.switch.assert_called_once_with("R", (101, 202))

    def test_glance_back_resets_the_dwell(self):
        self.engine._decide("R", now=10.0)
        self.engine._decide(None, now=10.4)
        self.engine._decide("R", now=10.6)
        self.assertEqual(self.switched, [])

    def test_no_switch_while_typing(self):
        with mock.patch.object(sl, "seconds_since_input", return_value=0.2):
            self.engine._decide("L", now=1.0)
            self.engine._decide("L", now=2.0)
        self.assertEqual(self.switched, [])
        self.engine._decide("L", now=2.1)  # typing stopped
        self.assertEqual(self.switched, ["L"])

    def test_same_side_does_not_switch_again(self):
        for t in (1.0, 2.0, 3.0, 4.0):
            self.engine._decide("L", now=t)
        self.assertEqual(self.switched, ["L"])

    def test_dry_run_never_focuses(self):
        self.engine.dry_run = True
        self.engine._decide("R", now=1.0)
        self.engine._decide("R", now=2.0)
        self.assertEqual(self.switched, ["R"])
        self.engine.switcher.switch.assert_not_called()

    def test_not_a_split_does_nothing(self):
        self.engine.switcher.pair.return_value = (None, None)
        self.engine._decide("R", now=1.0)
        self.engine._decide("R", now=2.0)
        self.assertEqual(self.switched, [])

    def test_dead_zone(self):
        self.engine.dead_zone = 0.24
        self.assertEqual(self.engine.zone(), (0.38, 0.62))


class WindowSwitcherTest(unittest.TestCase):
    """Half + full screen handoff. HALF sits on the left; FULL covers the screen when in front."""
    HALF, FULL = 11, 22

    def setUp(self):
        self.front = self.HALF  # window in front
        self.sw = sl.WindowSwitcher()
        patches = [
            mock.patch.object(sl, "work_area", return_value=(0, 0, 1000, 800)),
            mock.patch.object(sl, "window_at", side_effect=self._window_at),
            mock.patch.object(sl, "usable_on_side", return_value=True),
            mock.patch.object(sl, "focus", side_effect=self._focus),
            mock.patch.object(sl, "visible_rect", side_effect=lambda h: self.rects[h]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.rects = {self.HALF: (0, 0, 500, 800), self.FULL: (0, 0, 1000, 800)}  # snapped left / maximized

    def _window_at(self, x, y):
        x0, _, x1, _ = self.rects[self.HALF]
        return self.HALF if self.front == self.HALF and x0 <= x < x1 else self.FULL

    def test_window_placed_by_hand_is_not_a_split(self):
        """The reported case: a window floating over the right half of a maximized one."""
        self.rects[self.HALF] = (520, 40, 980, 760)
        self.assertEqual(self.sw.pair(), (None, None))

    def test_window_almost_but_not_snapped(self):
        self.rects[self.HALF] = (0, 120, 500, 800)  # touches the left edge but isn't full height
        self.assertEqual(self.sw.pair(), (None, None))

    def test_uneven_snap_counts(self):
        self.rects[self.HALF] = (0, 0, 660, 800)  # Windows 11 two-thirds snap
        self.assertEqual(self.sw.pair(), (self.HALF, self.FULL))

    def test_snapped_on_the_right(self):
        self.rects[self.HALF] = (500, 0, 1000, 800)
        self.assertEqual(self.sw.pair(), (self.FULL, self.HALF))

    def _focus(self, hwnd):
        self.front = hwnd
        self.sw.foreground_changed(hwnd)  # Windows reports our own change too
        return True

    def manual_click(self, hwnd):
        self.front = hwnd
        self.sw.foreground_changed(hwnd)

    def test_classic_split(self):
        self.assertEqual(self.sw.pair(), (self.HALF, self.FULL))

    def test_full_screen_alone_is_not_a_split(self):
        self.front = self.FULL
        self.assertEqual(self.sw.pair(), (None, None))

    def test_handoff_after_our_own_switch(self):
        self.assertTrue(self.sw.switch("R", self.sw.pair()))
        self.assertEqual(self.front, self.FULL)
        self.assertEqual(self.sw.pair(), (self.HALF, self.FULL))   # looking left brings HALF back
        self.sw.switch("L", self.sw.pair())
        self.assertEqual(self.front, self.HALF)

    def test_manual_switch_cancels_handoff(self):
        self.sw.switch("R", self.sw.pair())
        self.manual_click(self.HALF)
        self.manual_click(self.FULL)
        self.assertEqual(self.sw.pair(), (None, None))

    def test_closed_half_window_cancels_handoff(self):
        self.sw.switch("R", self.sw.pair())
        with mock.patch.object(sl, "usable_on_side", return_value=False):
            self.assertEqual(self.sw.pair(), (None, None))


class FakeTracker:
    """Looks left for 1 s, then right."""
    def __init__(self, cam, face_conf=0.5):
        self.t0 = time.monotonic()

    def set_face_conf(self, c):
        pass

    def read(self):
        f = RIGHT if time.monotonic() - self.t0 > 1.0 else LEFT
        return np.zeros((480, 640, 3), np.uint8), f

    def close(self):
        pass


class EngineLoopTest(unittest.TestCase):
    def test_run_loop_switches_both_ways(self):
        logs = []
        with mock.patch.object(sl, "Tracker", FakeTracker), \
                mock.patch.object(sl, "load_calibration", return_value=CAL), \
                mock.patch.object(sl, "seconds_since_input", return_value=99), \
                mock.patch.object(sl, "win_text", side_effect=lambda h, cls=False: f"w{h}"), \
                mock.patch.object(sl.WindowSwitcher, "pair", return_value=(1, 2)):
            engine = sl.Engine(log=logs.append, dry_run=True, preview=False, fps=20, dwell=0.3)
            t = threading.Thread(target=engine.run)
            t.start()
            time.sleep(2.5)
            rate = engine.face_rate()
            engine.stop()
            t.join(5)
        self.assertEqual([m for m in logs if m.startswith("would")], ["would focus LEFT: w1", "would focus RIGHT: w2"])
        self.assertGreater(rate, 0.99)


class CameraReleaseTest(unittest.TestCase):
    """The camera is only on while there are windows side by side (plus a short grace period)."""

    def test_camera_follows_the_layout(self):
        events, split = [], {"on": True}

        class CountingTracker(FakeTracker):
            def __init__(self, cam, face_conf=0.5):
                super().__init__(cam, face_conf)
                events.append("open")

            def close(self):
                events.append("close")

        def pair(_self):
            return (1, 2) if split["on"] else (None, None)

        with mock.patch.object(sl, "Tracker", CountingTracker), \
                mock.patch.object(sl, "load_calibration", return_value=CAL), \
                mock.patch.object(sl, "seconds_since_input", return_value=99), \
                mock.patch.object(sl, "win_text", return_value="w"), \
                mock.patch.object(sl.WindowSwitcher, "pair", pair), \
                mock.patch.object(sl.Engine, "CAMERA_GRACE", 0.6):
            engine = sl.Engine(log=lambda *_: None, dry_run=True, preview=False, fps=20)
            t = threading.Thread(target=engine.run)
            t.start()
            time.sleep(0.5)
            self.assertEqual(events, ["open"])               # split: camera on
            split["on"] = False
            time.sleep(0.4)
            self.assertEqual(events, ["open"])               # within the grace period: still on
            time.sleep(1.0)
            self.assertEqual(events, ["open", "close"])      # grace over: camera off
            self.assertEqual(engine.status, "idle (no split)")
            split["on"] = True
            time.sleep(0.8)
            self.assertEqual(events, ["open", "close", "open"])  # split again: camera back on
            engine.stop()
            t.join(5)


class SettingsStoreTest(unittest.TestCase):
    def test_save_load_round_trip_ignores_unknown_keys(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(settings_store, "SETTINGS", os.path.join(d, "settings.json")):
            self.assertEqual(settings_store.load(), settings_store.DEFAULTS)
            s = settings_store.load()
            s["dwell"] = 0.9
            settings_store.save(s)
            with open(settings_store.SETTINGS) as fh:
                raw = json.load(fh)
            raw["unknown"] = 1
            with open(settings_store.SETTINGS, "w") as fh:
                json.dump(raw, fh)
            loaded = settings_store.load()
            self.assertEqual(loaded["dwell"], 0.9)
            self.assertNotIn("unknown", loaded)


def load_tray():
    loader = importlib.machinery.SourceFileLoader("sightline_tray", os.path.join(HERE, "sightline_tray.pyw"))
    tray = importlib.util.module_from_spec(importlib.util.spec_from_loader("sightline_tray", loader))
    loader.exec_module(tray)
    return tray


class TrayIconTest(unittest.TestCase):
    def test_icons_render(self):
        tray = load_tray()
        for status in ("active", "paused", "no face", "calibrating", "unknown"):
            self.assertEqual(tray.make_icon(status).size, (64, 64))
        for side in "LR":
            self.assertEqual(tray.make_arrow(side, "active").size, (64, 64))

    def test_menu_rebuilt_only_when_it_opens(self):
        """Rebuilding the native menu while it is open breaks its hover highlight."""
        tray = load_tray()
        app = tray.App()
        with mock.patch.object(type(app.icon), "_update_menu") as rebuild, \
                mock.patch.object(tray.pystray.Icon, "_on_notify"):
            app.refresh()                                   # status changes must not rebuild it
            app.engine.status = "no face"
            app.refresh()
            rebuild.assert_not_called()
            app.icon._on_notify(0, tray.WM_RBUTTONUP)        # right-click: rebuild, then show
            rebuild.assert_called_once()


if __name__ == "__main__":
    unittest.main()
