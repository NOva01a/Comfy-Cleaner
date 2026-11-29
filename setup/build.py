"""
Build step for Comfy Cleaner - run by Setup.bat with the freshly downloaded embedded Python.

1. asks where to install (folder picker) and whether to add a desktop shortcut
2. installs pip temporarily, then the app's libraries (PySide6, send2trash, pylnk3)
3. trims Qt down to what the app uses, removes pip again, checks the app starts
4. copies the finished portable folder to <chosen folder>\\Comfy Cleaner
5. creates a shortcut inside that folder (and on the desktop if wanted)
"""
from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

APP_FOLDER = "Comfy Cleaner"
KIT = Path(__file__).resolve().parent.parent


def read_requirements() -> list[str]:
    """The pinned libraries, from requirements.txt next to Setup.bat (also used by the GitHub build
    to tell the in-app updater when a new version needs different libraries)."""
    lines = (KIT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


REQUIREMENTS = read_requirements()

# Qt parts the app needs; everything else in PySide6 is removed to save ~150 MB
KEEP_DLL = {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6svg.dll", "pyside6.abi3.dll",
            "concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_codecvt_ids.dll",
            "vcruntime140.dll", "vcruntime140_1.dll", "vcomp140.dll"}
KEEP_PYD = {"qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd"}
KEEP_PLUGIN_DIRS = {"platforms", "imageformats", "styles", "iconengines"}
DROP_PLUGINS = {"platforms/qdirect2d.dll", "platforms/qminimal.dll", "platforms/qoffscreen.dll",
                "imageformats/qpdf.dll"}
DROP_DIRS = {"doc", "glue", "include", "lib", "metatypes", "qml", "resources", "scripts",
             "translations", "typesystems", "examples"}

APP_FILES = ["comfy_cleaner.py", "app_tools.py", "comfy_cleaner.ico", "README.txt",   # must be there
             "app_updater.py", "update_dialog.py", "update_helper.py"]
LAUNCHERS = {
    # fallback launcher: works from anywhere, even before the shortcut has been re-pointed
    "Start Comfy Cleaner.bat": '@start "" "%~dp0python\\pythonw.exe" -I -m comfy_cleaner %*\r\n',
    "Create shortcuts.bat": '@"%~dp0python\\python.exe" -I -m app_tools create\r\n@pause\r\n',
    "Uninstall.bat": '@start "" "%~dp0python\\pythonw.exe" -I -m app_tools uninstall\r\n',
}


def step(msg: str):
    print(f"  - {msg}", flush=True)


# ---------------------------------------------------------------- choosing the folder
def pick_folder_dialog(initial: str) -> str | None:
    """Windows 'Browse for folder' dialog via ctypes (no extra libraries needed)."""
    from ctypes import wintypes
    shell32, ole32, user32, kernel32 = ctypes.windll.shell32, ctypes.windll.ole32, ctypes.windll.user32, ctypes.windll.kernel32
    BFFCALLBACK = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.UINT, wintypes.LPARAM, wintypes.LPARAM)

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [("hwndOwner", wintypes.HWND), ("pidlRoot", ctypes.c_void_p),
                    ("pszDisplayName", wintypes.LPWSTR), ("lpszTitle", wintypes.LPCWSTR),
                    ("ulFlags", wintypes.UINT), ("lpfn", BFFCALLBACK), ("lParam", wintypes.LPARAM),
                    ("iImage", ctypes.c_int)]

    BFFM_INITIALIZED, BFFM_SETSELECTIONW = 1, 0x0467
    initial_buf = ctypes.create_unicode_buffer(initial)
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    def callback(hwnd, msg, _lp, data):
        if msg == BFFM_INITIALIZED:
            user32.SendMessageW(hwnd, BFFM_SETSELECTIONW, 1, data)
        return 0
    cb = BFFCALLBACK(callback)

    ole32.CoInitialize(None)
    display = ctypes.create_unicode_buffer(260)
    bi = BROWSEINFOW()
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    bi.hwndOwner = kernel32.GetConsoleWindow()
    bi.pszDisplayName = ctypes.cast(display, wintypes.LPWSTR)
    bi.lpszTitle = (f"Choose where to install Comfy Cleaner.\n"
                    f"A '{APP_FOLDER}' folder will be created inside the folder you pick.")
    bi.ulFlags = 0x0001 | 0x0010 | 0x0040        # file-system dirs only, edit box, new dialog style
    bi.lpfn = cb
    bi.lParam = ctypes.cast(initial_buf, ctypes.c_void_p).value or 0

    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
    pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
    if not pidl:
        return None
    path = ctypes.create_unicode_buffer(1024)
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    ok = shell32.SHGetPathFromIDListW(pidl, path)
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree(pidl)
    return path.value if ok and path.value else None


def is_our_install(p: Path) -> bool:
    return (p / "app" / "comfy_cleaner.py").is_file() and (p / "python").is_dir()


def resolve_dest(chosen: str) -> Path:
    base = Path(chosen).expanduser()
    # picking an existing Comfy Cleaner folder (or its exact name) updates it in place
    if is_our_install(base) or base.name.lower() == APP_FOLDER.lower():
        return base
    return base / APP_FOLDER


def ask_destination(cli_dest: str) -> Path:
    if cli_dest:
        return resolve_dest(cli_dest)
    default = os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "Programs")
    print("\n  Choose the install folder in the window that just opened"
          " (it may be behind this window).", flush=True)
    chosen = None
    try:
        chosen = pick_folder_dialog(default)
    except Exception as ex:  # noqa: BLE001 - fall back to typing a path
        print(f"  (Folder window unavailable: {ex})")
        typed = input(f"  Type a folder to install into [{default}]: ").strip().strip('"')
        chosen = typed or default
    if not chosen:
        raise SystemExit("  No folder chosen - setup cancelled.")
    return resolve_dest(chosen)


def ask_yes_no(question: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    ans = input(f"  {question} {hint} ").strip().lower()
    return default if not ans else ans.startswith("y")


def check_dest(dest: Path):
    if dest.exists() and any(dest.iterdir()) and not is_our_install(dest):
        clash = [n for n in ("python", "app") if (dest / n).exists()]
        if clash:
            raise SystemExit(f"  {dest} already has a '{clash[0]}' folder that isn't Comfy Cleaner's.\n"
                             "  Choose a different folder.")
    probe = dest.parent if not dest.exists() else dest
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not os.access(probe, os.W_OK):
        raise SystemExit(f"  Can't write to {probe}. Choose a folder you have access to "
                         "(Program Files needs admin rights).")


# ---------------------------------------------------------------- building
def run_pip(py: Path, *args: str):
    subprocess.run([str(py), "-m", "pip", "--disable-pip-version-check", *args], check=True)


def install_libraries(py: Path, get_pip: Path):
    step("setting up pip")
    subprocess.run([str(py), str(get_pip), "--no-warn-script-location", "--disable-pip-version-check", "-q"],
                   check=True)
    step("downloading " + ", ".join(REQUIREMENTS))
    run_pip(py, "install", "--no-warn-script-location", "--only-binary=:all:", "-q", *REQUIREMENTS)


def trim_qt(site: Path):
    step("removing unused parts of Qt")
    pyside = site / "PySide6"
    if not pyside.is_dir():
        raise SystemExit("PySide6 was not installed - cannot continue.")
    for f in pyside.iterdir():
        low = f.name.lower()
        if f.is_file():
            if (low.endswith(".dll") and low not in KEEP_DLL) or (low.endswith(".pyd") and low not in KEEP_PYD) \
                    or low.endswith((".exe", ".pyi")):
                f.unlink()
        elif f.is_dir() and low in DROP_DIRS:
            shutil.rmtree(f)
    plugins = pyside / "plugins"
    if plugins.is_dir():
        for d in plugins.iterdir():
            if d.is_dir() and d.name.lower() not in KEEP_PLUGIN_DIRS:
                shutil.rmtree(d)
        for rel in DROP_PLUGINS:
            (plugins / rel).unlink(missing_ok=True)


def remove_pip(py: Path, pyroot: Path):
    step("removing pip (only needed during setup)")
    subprocess.run([str(py), "-m", "pip", "uninstall", "-y", "-q", "pip"], check=False)
    shutil.rmtree(pyroot / "Scripts", ignore_errors=True)
    for p in list(pyroot.rglob("__pycache__")):
        shutil.rmtree(p, ignore_errors=True)


def copy_app(kit: Path, stage: Path):
    app = stage / "app"
    for name in APP_FILES:
        if not (kit / "app" / name).is_file():
            raise SystemExit(f"Missing file in the setup kit: app\\{name}")
    # the whole app folder (including build_info.json from the GitHub build, used by the updater)
    shutil.copytree(kit / "app", app, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name, text in LAUNCHERS.items():
        (stage / name).write_text(text, encoding="ascii")


def smoke_test(stage: Path):
    step("checking the app starts")
    # -m import proves python312._pth finds ..\app, exactly like the shortcuts do
    code = ("import comfy_cleaner, app_tools, app_updater, update_dialog, send2trash, pylnk3; "
            "from PySide6.QtWidgets import QApplication; a = QApplication([]); "
            "w = comfy_cleaner.MainWindow([]); print('ok')")
    res = subprocess.run([str(stage / "python" / "python.exe"), "-I", "-c", code],
                         capture_output=True, text=True, timeout=180, cwd=os.environ.get("TEMP"))
    if "ok" not in res.stdout:
        print(res.stdout, res.stderr)
        raise SystemExit("The built app failed its start-up check (details above).")
    (stage / "settings.ini").unlink(missing_ok=True)   # the test run must not leave settings behind


def install_to(stage: Path, dest: Path):
    step(f"copying to {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("python", "app"):
        target = dest / name
        if target.exists():
            try:
                shutil.rmtree(target)
            except OSError as ex:
                raise SystemExit(f"Couldn't replace the old version ({ex}).\n"
                                 "Close Comfy Cleaner if it's open and run Setup.bat again.")
        shutil.copytree(stage / name, target)
    for name in LAUNCHERS:
        shutil.copy2(stage / name, dest / name)
    for old in ("Comfy Cleaner.bat", "Add shortcuts.bat"):   # launchers from earlier versions
        (dest / old).unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True)
    ap.add_argument("--kit", required=True)
    ap.add_argument("--get-pip", required=True)
    ap.add_argument("--dest", default="")
    a = ap.parse_args()
    stage, kit = Path(a.stage).resolve(), Path(a.kit).resolve()
    pyroot = stage / "python"
    py = pyroot / "python.exe"

    dest = ask_destination(a.dest)
    check_dest(dest)
    print(f"\n  Installing to: {dest}")
    desktop = ask_yes_no("Also create a shortcut on the desktop?")
    print()

    install_libraries(py, Path(a.get_pip))
    trim_qt(pyroot / "Lib" / "site-packages")
    remove_pip(py, pyroot)
    copy_app(kit, stage)
    smoke_test(stage)
    install_to(stage, dest)

    step("creating shortcuts")
    args = [str(dest / "python" / "python.exe"), "-I", "-m", "app_tools", "create"]
    if not desktop:
        args.append("--no-desktop")
    subprocess.run(args, check=True, cwd=str(dest))

    print(f"\n  Done! Comfy Cleaner is in:\n    {dest}\n"
          "  Start it with the 'Comfy Cleaner' shortcut there" + (" or on your desktop." if desktop else "."))
    print("  The folder is portable - copy it to another PC and use it there too.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as ex:
        print(f"\nA setup step failed: {ex}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nCancelled.")
        sys.exit(1)
