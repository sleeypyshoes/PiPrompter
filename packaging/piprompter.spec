# PyInstaller's recipe for the Windows and Mac apps. Run by packaging/build_windows.py or build_mac.py, which says where the tools
# and the speech model are. dist/PiPrompter/PiPrompter.exe, with everything else in _internal; on a Mac also dist/PiPrompter.app.
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent
MAC = sys.platform == "darwin"
datas = [
    # every file in the package that isn't Python
    *((str(f), str(f.relative_to(ROOT / "src").parent)) for f in (ROOT / "src/autocue").rglob("*") if f.is_file() and f.suffix not in (".py", ".pyc")),
    (str(ROOT / "LICENSE"), "."),
    (os.environ["PIPROMPTER_TOOLS"], "tools"),
    (os.environ["PIPROMPTER_MODELS"], "models"),
]
# PortAudio alone: its ASIO build holds Steinberg's code, which can't be handed on like this, and the others are for other machines
SOUND = "_sounddevice_data/portaudio-binaries"
PORTAUDIO = "libportaudio.dylib" if MAC else "libportaudio64bit.dll"
binaries = [(str(Path(__import__("_sounddevice_data").__path__[0]).parent / SOUND / PORTAUDIO), SOUND)]
hiddenimports = collect_submodules("autocue")
for name in ("vosk", "bleak", *(("objc", "CoreBluetooth", "Foundation", "libdispatch") if MAC else ("winrt",)), "anthropic", "pyftpdlib", "num2words", "sherpa_onnx", "_sounddevice_data"):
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
    excludes=["tkinter", "setuptools", "pkg_resources", "pytest", "_pytest", "PyInstaller", "_pyinstaller_hooks_contrib", "IPython", "matplotlib", *(["readline"] if MAC else [])],
)
# PyInstaller's own recipe for sounddevice brings them all; on a Mac the Windows ones count as data
a.binaries, a.datas = ([x for x in found if "portaudio" not in Path(x[0]).name or x[0].endswith(PORTAUDIO)] for found in (a.binaries, a.datas))
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="PiPrompter", console=False, upx=False,
          icon=None if MAC else str(ROOT / "packaging/piprompter.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="PiPrompter", upx=False)
if MAC:
    app = BUNDLE(coll, name="PiPrompter.app", icon=os.environ["PIPROMPTER_ICON"], bundle_identifier="uk.gorillagear.piprompter",
                 version=os.environ["PIPROMPTER_VERSION"], info_plist={
                     "CFBundleDisplayName": "PiPrompter", "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True,
                     "LSUIElement": True,       # its window is a browser's, with a place of its own in the Dock
                     "NSMicrophoneUsageDescription": "PiPrompter listens to you read, so that the script follows your voice.",
                     "NSBluetoothAlwaysUsageDescription": "PiPrompter starts and stops your cameras over Bluetooth.",
                     "NSRemovableVolumesUsageDescription": "PiPrompter copies your clips from a camera or its card. It never changes the card.",
                     "NSLocalNetworkUsageDescription": "PiPrompter talks to your phone, tablet and cameras on your network."})
