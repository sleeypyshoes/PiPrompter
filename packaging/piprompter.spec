# PyInstaller's recipe for the Windows app. Run by packaging/build_windows.py, which says where the tools and the speech model are.
# dist/PiPrompter/PiPrompter.exe, with everything else in _internal.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent
datas = [
    # every file in the package that isn't Python
    *((str(f), str(f.relative_to(ROOT / "src").parent)) for f in (ROOT / "src/autocue").rglob("*") if f.is_file() and f.suffix not in (".py", ".pyc")),
    (str(ROOT / "LICENSE"), "."),
    (os.environ["PIPROMPTER_TOOLS"], "tools"),
    (os.environ["PIPROMPTER_MODELS"], "models"),
]
# PortAudio alone: its ASIO build holds Steinberg's code, which can't be handed on like this, and the others are for other machines
SOUND = "_sounddevice_data/portaudio-binaries"
binaries = [(str(Path(__import__("_sounddevice_data").__path__[0]).parent / SOUND / "libportaudio64bit.dll"), SOUND)]
hiddenimports = collect_submodules("autocue")
for name in ("vosk", "bleak", "winrt", "anthropic", "pyftpdlib", "num2words", "_sounddevice_data"):
    d, b, h = collect_all(name)
    d, b = ([x for x in found if "pyinstaller" not in x[0].lower() and (Path(x[0]).suffix not in (".dll", ".dylib") or name != "_sounddevice_data")] for found in (d, b))
    datas += d
    binaries += b
    hiddenimports += [x for x in h if "pyinstaller" not in x.lower()]

a = Analysis(
    [str(ROOT / "packaging/start.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries, datas=datas, hiddenimports=hiddenimports,
    # num2words is under the LGPL: left as files of its own, which a person may change
    module_collection_mode={"num2words": "py"},
    # PyInstaller's own code is GPL (only the starter in the .exe may go in any app)
    excludes=["tkinter", "setuptools", "pkg_resources", "pytest", "_pytest", "PyInstaller", "_pyinstaller_hooks_contrib", "sherpa_onnx", "IPython", "matplotlib"],
)
a.binaries = [x for x in a.binaries if "portaudio" not in x[0] or x[0].endswith("libportaudio64bit.dll")]
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="PiPrompter", console=False, upx=False,
          icon=str(ROOT / "packaging/piprompter.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="PiPrompter", upx=False)
