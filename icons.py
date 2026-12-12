"""The Gaze Switch eye: tray icon images and the app icon (gaze_switch.ico) used by its windows and exe."""
import os
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ICO = os.path.join(HERE, "gaze_switch.ico")
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]

COLOURS = {"active": (46, 204, 113), "dry run": (46, 204, 113), "paused": (140, 140, 140),
           "idle (no split)": (140, 140, 140), "no face": (230, 126, 34), "camera busy": (230, 126, 34),
           "calibrating": (52, 152, 219)}


def make_icon(status="active", size=64):
    """The eye, with the iris coloured by status. Drawn 4x larger and scaled down for smooth edges."""
    k = 4  # the design grid is 64 px; draw at 256 px
    c = COLOURS.get(status, (200, 200, 200))
    img = Image.new("RGBA", (64 * k, 64 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    box = lambda x0, y0, x1, y1: (x0 * k, y0 * k, x1 * k, y1 * k)
    d.ellipse(box(2, 14, 62, 50), fill=(250, 250, 250), outline=(40, 40, 40), width=3 * k)  # eye
    d.ellipse(box(20, 14, 44, 50), fill=c)                                                  # iris
    d.ellipse(box(27, 25, 37, 39), fill=(20, 20, 20))                                       # pupil
    if status == "paused":
        d.line(box(6, 58, 58, 6), fill=(200, 40, 40), width=6 * k)
    return img.resize((size, size), Image.LANCZOS)


def ensure_ico():
    """Path of gaze_switch.ico, creating it if it is missing."""
    if not os.path.exists(ICO):
        make_icon("active", 256).save(ICO, sizes=[(n, n) for n in ICO_SIZES])
    return ICO


if __name__ == "__main__":
    if os.path.exists(ICO):
        os.remove(ICO)
    print("wrote", ensure_ico())
