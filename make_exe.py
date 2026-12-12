"""
make_exe.py - create .venv\\Scripts\\GazeSwitch.exe so Windows shows "Gaze Switch" instead of "Python"
(tray icon settings, Task Manager, startup apps).

It is a copy of the windowed Python interpreter (pythonw.exe) from the base install, put inside the
venv together with the Python DLLs, with its version info renamed. Because .venv\\pyvenv.cfg sits next
to its folder, it runs as the venv's own interpreter, so the scripts stay plain, editable .py files.

Run again after upgrading Python:   .venv\\Scripts\\python.exe make_exe.py
"""
import ctypes, os, shutil, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, ".venv", "Scripts")
EXE = os.path.join(SCRIPTS, "GazeSwitch.exe")
NAME = "Gaze Switch"
VERSION = (1, 0, 0, 0)


def _node(key, value=b"", typ=1, children=b"", vlen=0):
    """One VS_VERSIONINFO-style block: header, key, padding, value, padding, children."""
    k = (key + "\0").encode("utf-16-le")
    body = k + b"\0" * ((4 - (6 + len(k)) % 4) % 4) + value
    if children:
        body += b"\0" * ((4 - (6 + len(body)) % 4) % 4) + children
    return struct.pack("<HHH", 6 + len(body), vlen, typ) + body


def _pad4(b):
    return b + b"\0" * ((4 - len(b) % 4) % 4)


def version_resource():
    ms, ls = (VERSION[0] << 16) | VERSION[1], (VERSION[2] << 16) | VERSION[3]
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x00010000, ms, ls, ms, ls, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    vtxt = ".".join(map(str, VERSION))
    strings = {"CompanyName": "", "FileDescription": NAME, "FileVersion": vtxt, "InternalName": "GazeSwitch",
               "OriginalFilename": "GazeSwitch.exe", "ProductName": NAME, "ProductVersion": vtxt}
    table = b"".join(_pad4(_node(k, (v + "\0").encode("utf-16-le"), vlen=len(v) + 1)) for k, v in strings.items())
    sfi = _node("StringFileInfo", children=_node("040904B0", children=table))
    var = _node("Translation", struct.pack("<HH", 0x0409, 0x04B0), typ=0, vlen=4)
    vfi = _node("VarFileInfo", children=var)
    return _node("VS_VERSION_INFO", fixed, typ=0, children=_pad4(sfi) + vfi, vlen=len(fixed))


def existing_version_langs(path):
    k32 = ctypes.windll.kernel32
    k32.LoadLibraryExW.restype = ctypes.c_void_p
    h = k32.LoadLibraryExW(path, None, 0x2)  # LOAD_LIBRARY_AS_DATAFILE
    langs = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_ushort, ctypes.c_void_p)
    cb = proto(lambda hm, t, n, lang, p: langs.append(lang) or True)
    k32.EnumResourceLanguagesW(ctypes.c_void_p(h), ctypes.c_void_p(16), ctypes.c_void_p(1), cb, None)
    k32.FreeLibrary(ctypes.c_void_p(h))
    return langs


def set_version(path):
    k32 = ctypes.windll.kernel32
    k32.BeginUpdateResourceW.restype = ctypes.c_void_p
    langs = existing_version_langs(path)
    data = version_resource()
    h = k32.BeginUpdateResourceW(path, False)
    if not h:
        raise OSError("BeginUpdateResource failed")
    for lang in langs:  # drop the original "Python" version info
        k32.UpdateResourceW(ctypes.c_void_p(h), ctypes.c_void_p(16), ctypes.c_void_p(1), lang, None, 0)
    buf = ctypes.create_string_buffer(data, len(data))
    if not k32.UpdateResourceW(ctypes.c_void_p(h), ctypes.c_void_p(16), ctypes.c_void_p(1), 0x0409, buf, len(data)):
        raise OSError("UpdateResource failed")
    if not k32.EndUpdateResourceW(ctypes.c_void_p(h), False):
        raise OSError("EndUpdateResource failed")


def main():
    base = sys.base_prefix
    shutil.copy2(os.path.join(base, "pythonw.exe"), EXE)
    for f in os.listdir(base):  # python3xx.dll, python3.dll, vcruntime140*.dll
        if f.lower().endswith(".dll"):
            shutil.copy2(os.path.join(base, f), os.path.join(SCRIPTS, f))
    set_version(EXE)
    print("created", EXE)


if __name__ == "__main__":
    main()
