# Sightline

Focus the window you're looking at. Sightline uses an ordinary webcam to tell whether you are
looking at the left or the right half of the screen, and when you have two windows side by side,
it brings the one you look at to the front, so you can type into it without reaching for the mouse.

Windows 10/11 only. Everything runs locally: no camera image is stored or sent anywhere.

## How it works

- **Tracking:** Google's [MediaPipe Face Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker)
  finds your face in the webcam image. Sightline combines how far your head is turned with where
  your irises sit in your eyes, and a short calibration learns what "left" and "right" look like for you.
- **Switching:** when you've looked at the other half for a moment, it finds the window there and
  brings it to the front.
- **Not getting in your way:**
  - It waits a short delay before switching.
  - It never switches while you're typing or using the mouse.
  - A neutral zone in the middle stops it flickering between sides.
  - It does nothing unless two different windows really are side by side.

### Only snapped windows count

A layout counts as side by side only when at least one window is snapped to its side of the screen
(Win+Left / Win+Right, or Snap layouts, including uneven ones like 2/3 + 1/3), and the other is
snapped to the other side or fills the screen. A window you've placed or resized by hand never
counts, so a window floating over a maximized one is left alone.

### The camera is only on when needed

The camera is used only while two windows are side by side. About 5 seconds after that stops being
the case (for example, you maximise a window), the camera is turned off and its light goes out. When
a split appears again, it comes back on; the first switch then takes about a second longer while the
camera starts. It is also off while paused.

### It doesn't fight you

If you switch windows yourself (mouse, keyboard, Alt+Tab), Sightline keeps out of it. It switches
again only when your gaze moves to the other side.

### Half screen + full screen

If one app fills half the screen and the app you switch to fills the whole screen, looking back
toward the half-screen app's side brings it back. This works only when Sightline made the
half-to-full switch itself. If you switch to the full-screen app with the mouse or keyboard, Gaze
Switch leaves it alone, so you can look anywhere on it.

## Requirements

- Windows 10 or 11
- Python 3.11 or newer ([python.org](https://www.python.org/downloads/)); tested with 3.14
- A webcam, ideally above or on top of the monitor, facing you

## Install and run

```powershell
git clone <this repository's URL>
cd <repository folder>
.\start_tray.bat
```

The first run creates a Python environment (`.venv`) and installs the libraries, which takes a few
minutes. It then starts the full-screen calibration: look at the dot on the left, then on the
right, twice, turning your head slightly as you would to switch windows.

After that an eye icon appears in the system tray (it may be under the **^** arrow).

| Icon | Meaning |
|---|---|
| Green iris | Active |
| Grey iris | Paused, or no side-by-side windows (nothing to do; the camera turns off after 5 s) |
| Orange iris | No face found, or the camera is in use by another app |
| Blue iris | Calibrating |
| Thin arrow above the eye | It just switched left / right |

## Controls

- **Left-click the tray icon** or press **Ctrl+Alt+G** anywhere: pause / resume. While paused, the
  camera is released and its light goes off. If another app already uses Ctrl+Alt+G, the log says
  so; use the tray icon instead.
- **Right-click the tray icon:**
  - **Recalibrate**
  - **Settings...**
  - **Open log**
  - **Quit**
  - It also shows the status and how often your face was found in the last 10 seconds.

### Settings

All settings apply immediately and are saved in `settings.json`.

| Setting | Default | What it does |
|---|---|---|
| Switch delay | 0.6 s | How long you must look at the other side before it switches |
| Pause after typing / mouse | 1.2 s | No switching for this long after any keyboard or mouse input |
| Tracking rate | 10 fps | Higher reacts a little faster but uses more CPU |
| Middle zone | 24% | Neutral band between left and right; wider means you need a clearer look |
| Face detection threshold | 50% | Lower keeps tracking a partly covered face (e.g. chin on hand) |
| Camera number | 0 | Which webcam to use |
| Show live camera preview | off | Small preview with the left/right indicator and face-found rate |
| Dry run | off | Report what it would switch to, but never switch |
| Start with Windows | off | Adds a per-user startup entry (`HKCU\...\Run\Sightline`) |
| Shortcut in the Start menu | off | Adds "Sightline" to your Start menu, to start it on demand |

### Console version

To try it out or debug it, run it in a console with the preview window:

```powershell
.\run.bat --dry-run        # show decisions without switching
.\run.bat --recalibrate    # redo calibration
.\run.bat --help           # all options
```

In the preview: **C** recalibrates, **Space** pauses, **Q**, **Esc** or the window's **X** quits.

## "Sightline" instead of "Python" in Windows

Windows names tray icons after the program that runs them, which would normally be "Python".
`start_tray.bat` runs `make_exe.py` once. That script copies the windowed Python interpreter into
`.venv\Scripts\Sightline.exe`, renames it in its version info, and gives it the eye icon. Run `make_exe.py` again after
upgrading Python.

## Files

| File | Purpose |
|---|---|
| `sightline.py` | Tracking, calibration, window switching (also the console version) |
| `sightline_tray.pyw` | Tray app |
| `sightline_settings.pyw` | Settings window |
| `settings_store.py` | Settings file and start-with-Windows entry |
| `make_exe.py` | Creates `Sightline.exe` (see above) |
| `icons.py`, `sightline.ico` | The eye icon: tray images and the icon of its windows and exe |
| `face_landmarker.task` | MediaPipe face model (Apache 2.0, see `THIRD_PARTY_NOTICES.md`) |
| `start_tray.bat`, `run.bat` | Launchers that also set up the environment on first run |
| `tests/` | Automated tests (no webcam needed) |

Created when it runs, and kept out of git: `settings.json`, `calibration.json` and
`sightline.log`. The log records the titles of the windows it switched to.

## Tests

The decision logic is tested with a simulated camera and simulated windows:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

GitHub runs them on every push (`.github/workflows/tests.yml`).

## Known limitations

- Only the primary monitor's work area is used; multiple monitors are not supported yet.
- It distinguishes left from right, not finer positions.
- Bad lighting, strong backlight or a face mostly covered by a hand reduce accuracy. Try lowering
  the face detection threshold, or recalibrating in the posture you usually sit in.
- Uses roughly a third of one CPU core while tracking at 10 fps, and much less when paused or when
  no windows are side by side.

## License

MIT, see [LICENSE](LICENSE). The bundled face model is Apache 2.0, see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
