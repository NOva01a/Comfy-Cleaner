"""
Comfy Cleaner shortcut / uninstall helpers (Windows). The app folder is portable: it can be
copied or moved anywhere, and the app re-points its shortcuts at the new location on start-up.

    python.exe -I -m app_tools create [--no-desktop]   shortcut in the app folder (+ on the desktop)
    pythonw.exe -I -m app_tools uninstall              remove the desktop shortcut and the app folder
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

APP = "Comfy Cleaner"
LNK_NAME = f"{APP}.lnk"
DESCRIPTION = "Review and clean up ComfyUI leftovers"
ARGS = "-I -m comfy_cleaner"        # no absolute path - python312._pth puts ..\app on sys.path

ROOT = Path(__file__).resolve().parent.parent     # ...\Comfy Cleaner
PYTHONW = ROOT / "python" / "pythonw.exe"
ICON = ROOT / "app" / "comfy_cleaner.ico"
CSIDL_DESKTOPDIRECTORY = 0x10


def is_installed_copy() -> bool:
    return os.name == "nt" and PYTHONW.is_file() and (ROOT / "app" / "comfy_cleaner.py").is_file()


def desktop_dir() -> Path:
    """Real Desktop folder (follows OneDrive desktop redirection)."""
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_DESKTOPDIRECTORY, None, 0, buf)
    return Path(buf.value)


def folder_shortcut() -> Path:
    return ROOT / LNK_NAME


def desktop_shortcut() -> Path:
    return desktop_dir() / LNK_NAME


def make_shortcut(lnk: Path, relative: bool = False):
    import pylnk3
    lnk.parent.mkdir(parents=True, exist_ok=True)
    link = pylnk3.for_file(str(PYTHONW), None, arguments=ARGS, description=DESCRIPTION,
                           icon_file=str(ICON), work_dir=str(ROOT))
    if relative:  # lets Windows find the target even if the whole folder was moved
        link.relative_path = ".\\python\\pythonw.exe"
    link.save(str(lnk))


def shortcut_target(lnk: Path) -> str | None:
    try:
        import pylnk3
        link = pylnk3.parse(str(lnk))
        if link.description != DESCRIPTION:   # not one of ours
            return None
        return link.path
    except Exception:  # noqa: BLE001 - unreadable/foreign shortcut
        return None


def same_path(a: str | None, b: Path) -> bool:
    return bool(a) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(str(b)))


def create(desktop: bool = True):
    make_shortcut(folder_shortcut(), relative=True)
    print(f"  - Shortcut in app folder: {folder_shortcut()}")
    if desktop:
        make_shortcut(desktop_shortcut())
        print(f"  - Desktop shortcut:       {desktop_shortcut()}")


def create_desktop_shortcut() -> Path:
    make_shortcut(desktop_shortcut())
    return desktop_shortcut()


def repair() -> list[str]:
    """Called on every start: fix shortcuts after the folder was moved or copied to another PC."""
    fixed = []
    if not is_installed_copy():
        return fixed
    fl = folder_shortcut()
    if not same_path(shortcut_target(fl), PYTHONW):
        make_shortcut(fl, relative=True)
        fixed.append(str(fl))
    dl = desktop_shortcut()
    if dl.exists():
        target = shortcut_target(dl)
        # only repair our own shortcut, and only if its target no longer exists (folder was moved);
        # a shortcut to another working copy of the app is left alone
        if target is not None and not same_path(target, PYTHONW) and not os.path.exists(target):
            make_shortcut(dl)
            fixed.append(str(dl))
    return fixed


def message(text: str, flags: int) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, APP, flags)


def uninstall(quiet: bool = False):
    MB_YESNO, MB_ICONQUESTION, MB_ICONINFO, IDYES = 0x4, 0x20, 0x40, 6
    if not is_installed_copy():
        return
    if not quiet and message(f"Remove {APP} from this PC?\n\nThis deletes:\n{ROOT}\nand its desktop shortcut.\n\n"
                             "Your ComfyUI files are not touched.", MB_YESNO | MB_ICONQUESTION) != IDYES:
        return
    dl = desktop_shortcut()
    if same_path(shortcut_target(dl), PYTHONW):
        dl.unlink(missing_ok=True)
    # delete the folder after this process has exited
    subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & rmdir /s /q "{ROOT}"',
                     cwd=os.environ.get("TEMP", "C:\\"),
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW)
    if not quiet:
        message(f"{APP} has been removed.", MB_ICONINFO)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["create"]:
        create(desktop="--no-desktop" not in args)
    elif args[:1] == ["uninstall"]:
        uninstall(quiet="--quiet" in args)
    else:
        print(__doc__)
