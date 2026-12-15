"""
Comfy Cleaner - find, review and clean leftover files from the ComfyUI / Comfy Desktop app.

Scans the places Comfy Desktop (and the older ComfyUI Desktop app) keep temporary
and generated files, lists them by category with a type, size and description,
previews images (including the prompt / model / seed embedded in ComfyUI PNGs),
and deletes only what you leave ticked - to the Recycle Bin by default.

Requirements:  pip install PySide6 send2trash
Run:           python comfy_cleaner.py  [extra ComfyUI folder ...]
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QFont, QIcon, QImageReader, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QComboBox, QLineEdit, QMainWindow, QMenu, QToolButton, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
    QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

try:
    from send2trash import send2trash
    HAVE_TRASH = True
except ImportError:  # app still works, but only permanent delete is possible
    HAVE_TRASH = False

APP_NAME = "Comfy Cleaner"
APP_VERSION = "1.4.0"

# key: (label, ticked by default, explanation)
CATEGORIES: dict[str, tuple[str, bool, str]] = {
    "temp": ("Generation temp & previews", True,
             "Preview images and intermediate files from generations. ComfyUI recreates these; safe to delete."),
    "browser": ("App window cache", True,
                "Chromium caches used by the desktop app's window (page, code and shader caches). Rebuilt automatically."),
    "download": ("Installer download cache", False,
                 "ComfyUI bundles kept so new installs skip the download. Safe to delete; the next install downloads again."),
    "logs": ("Log files", False,
             "Desktop app and ComfyUI logs. Only useful for troubleshooting."),
    "uv": ("Python package cache (uv)", False,
           "Downloaded Python packages. Shared with other uv-based tools; packages re-download when needed."),
    "input": ("Input folder (your uploads)", False,
              "Images you uploaded, pasted or edited in the mask editor. Saved workflows that use them will need them re-added."),
    "output": ("Output folder (saved generations)", False,
               "Your saved images and videos. Review before deleting!"),
}
PROTECTED = {"input", "output"}

BROWSER_CACHE_DIRS = [
    "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
    "GrShaderCache", "GraphiteDawnCache", "ShaderCache",
    "Service Worker/CacheStorage", "Service Worker/ScriptCache", "blob_storage",
]

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".avi"}
AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".opus"}
MODEL3D_EXT = {".glb", ".gltf", ".obj", ".fbx", ".ply", ".stl"}
TYPE_NAMES = {
    ".png": "PNG image", ".jpg": "JPEG image", ".jpeg": "JPEG image", ".webp": "WebP image",
    ".gif": "GIF animation", ".bmp": "Bitmap image", ".tif": "TIFF image", ".tiff": "TIFF image",
    ".mp4": "MP4 video", ".webm": "WebM video", ".mov": "QuickTime video", ".mkv": "MKV video",
    ".avi": "AVI video", ".wav": "WAV audio", ".mp3": "MP3 audio", ".flac": "FLAC audio",
    ".ogg": "Ogg audio", ".m4a": "M4A audio", ".opus": "Opus audio",
    ".glb": "3D model (glTF binary)", ".gltf": "3D model (glTF)", ".obj": "3D model (OBJ)",
    ".fbx": "3D model (FBX)", ".ply": "Point cloud / mesh (PLY)", ".stl": "3D model (STL)",
    ".latent": "Latent tensor", ".safetensors": "Safetensors data", ".json": "JSON file",
    ".txt": "Text file", ".log": "Log file", ".npy": "NumPy array", ".npz": "NumPy archive",
    ".zip": "ZIP archive", ".tar": "TAR archive", ".gz": "Compressed archive", ".7z": "7-Zip archive",
}

SORT_ROLE = Qt.UserRole + 1
ENTRY_ROLE = Qt.UserRole


# ======================================================================== data / scanning
@dataclass
class Entry:
    category: str
    path: str
    name: str             # what the list shows
    kind: str             # file type text
    desc: str
    size: int
    mtime: float
    folder_contents: bool = False   # True = row stands for everything inside a folder
    count: int = 1
    base: str = ""                  # the scanned folder this entry must stay inside


# ---------------------------------------------------------------- safety rules
# Folder names inside a ComfyUI install / shared folder that are never touched.
FORBIDDEN_DIR_NAMES = {"models", "custom_nodes", ".venv", "venv", "python_embeded", "python_embedded",
                       "comfy", "comfy_extras", "app", "web", "ComfyUI-Manager",
                       ".snapshots", ".desktop2-downloads"}   # Comfy Desktop 1.2 snapshots / model downloads in progress
# Model weights are never deleted unless they sit in output/ (e.g. Save Checkpoint / Save LoRA nodes).
MODEL_EXT = {".safetensors", ".sft", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx", ".pkl", ".engine"}
FORBIDDEN_ROOTS: set[str] = set()   # filled in by the scanner


def real(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def is_link_or_junction(path: str) -> bool:
    try:
        if os.path.islink(path):
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):
            return True
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return True  # can't inspect it -> treat as unsafe


def within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def is_safe_target(target: str, e: "Entry") -> tuple[bool, str]:
    """Last line of defence, checked right before anything is deleted."""
    r = real(target)
    if not e.base or not within(r, real(e.base)):
        return False, "outside the folder it was found in"
    for fr in FORBIDDEN_ROOTS:
        if within(r, fr):
            return False, "inside a protected installation/model folder"
    if os.path.splitext(r)[1].lower() in MODEL_EXT and e.category != "output":
        return False, "model weights file"
    return True, ""


def env_path(var: str, *parts: str) -> Path | None:
    base = os.environ.get(var)
    return Path(base, *parts) if base else None


def safe_dirs(p: Path) -> list[Path]:
    try:
        return [c for c in p.iterdir() if c.is_dir()]
    except OSError:
        return []


def is_comfy_root(p: Path) -> bool:
    return (p / "main.py").is_file() or ((p / "input").is_dir() and (p / "output").is_dir())


# Names Comfy Desktop has used for its app-data folder (newest first). The older
# ComfyUI Desktop ("Legacy Desktop") used "ComfyUI".
DESKTOP_APPDATA_NAMES = ["Comfy Desktop", "ComfyUI Desktop 2.0", "ComfyUI Launcher", "comfyui-desktop-2",
                         "comfyui-launcher", "ComfyUI"]


def app_data_dirs() -> list[Path]:
    home = Path.home()
    cands = [env_path("APPDATA", n) for n in DESKTOP_APPDATA_NAMES] + [
        home / "Library/Application Support/Comfy Desktop", home / "Library/Application Support/ComfyUI",
        home / ".config/comfyui-desktop-2", home / ".config/Comfy Desktop", home / ".config/ComfyUI",
        home / ".local/share/comfyui-desktop-2",
    ]
    out, seen = [], set()
    for p in cands:
        if p and p.is_dir() and real(str(p)) not in seen:
            seen.add(real(str(p)))
            out.append(p)
    return out


def _read_json(path: Path):
    for p in (path, path.with_name(path.name + ".bak")):   # Comfy Desktop keeps a .bak copy
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def _arg_value(args: str, flag: str) -> str | None:
    """Value of a ComfyUI command-line flag in a startup-arguments string (last one wins)."""
    try:
        import shlex
        parts = shlex.split(args, posix=(os.name != "nt"))
    except ValueError:
        parts = args.split()
    val = None
    for i, a in enumerate(parts):
        if a == flag and i + 1 < len(parts):
            val = parts[i + 1]
        elif a.startswith(flag + "="):
            val = a.split("=", 1)[1]
    return val.strip('"') if val else None


def data_roots() -> list[Path]:
    """Where Comfy Desktop 1.2+ keeps ComfyUI-Installs / ComfyUI-Shared / ComfyUI-Cache.
    System drive: %LOCALAPPDATA%\\Comfy-Desktop (older setups: the user folder).
    App installed on another drive: <drive>:\\Comfy-Desktop."""
    roots = [env_path("LOCALAPPDATA", "Comfy-Desktop"), Path.home()]
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            p = Path(f"{letter}:\\Comfy-Desktop")
            try:
                if p.is_dir():
                    roots.append(p)
            except OSError:
                pass
    return [r for r in roots if r]


@dataclass
class DesktopInfo:
    """What Comfy Desktop's own settings.json and installations.json say."""
    builds: list[dict]            # {"name", "path", "temp", "input", "output"}
    shared_input: list[Path]
    shared_output: list[Path]
    model_dirs: list[Path]        # never touched
    cache_dirs: list[Path]        # installer download cache
    install_dirs: list[Path]      # folders new builds go into


def desktop_info() -> DesktopInfo:
    info = DesktopInfo([], [], [], [], [], [])
    for ad in app_data_dirs():
        st = _read_json(ad / "settings.json")
        if isinstance(st, dict):
            for key, lst in (("inputDir", info.shared_input), ("outputDir", info.shared_output),
                             ("cacheDir", info.cache_dirs), ("installDir", info.install_dirs)):
                if isinstance(st.get(key), str) and st[key].strip():
                    lst.append(Path(st[key]))
            for m in st.get("modelsDirs") or []:
                if isinstance(m, str) and m.strip():
                    info.model_dirs.append(Path(m))
        recs = _read_json(ad / "installations.json")
        for rec in recs if isinstance(recs, list) else []:
            if not isinstance(rec, dict) or not isinstance(rec.get("installPath"), str) or not rec["installPath"]:
                continue   # Comfy Cloud / remote builds have no local folder
            for key in ("modelDirs",):
                for m in rec.get(key) or []:
                    if isinstance(m, str) and m.strip():
                        info.model_dirs.append(Path(m))
            if isinstance(rec.get("modelDirsPrimary"), str) and rec["modelDirsPrimary"]:
                info.model_dirs.append(Path(rec["modelDirsPrimary"]))
            args = rec.get("launchArgs") if isinstance(rec.get("launchArgs"), str) else ""
            b = {"name": str(rec.get("name") or Path(rec["installPath"]).name), "path": Path(rec["installPath"]),
                 "id": str(rec.get("id") or ""),
                 "base": Path(rec["adoptedBaseDir"]) if isinstance(rec.get("adoptedBaseDir"), str)
                 and rec.get("adoptedBaseDir") else None}
            for key, flag in (("temp", "--temp-directory"), ("input", "--input-directory"),
                              ("output", "--output-directory")):
                v = _arg_value(args, flag) if args else None
                b[key] = Path(v) if v else None
            if b["input"] is None and rec.get("useSharedInput") is False and isinstance(rec.get("inputDir"), str) \
                    and rec["inputDir"]:
                b["input"] = Path(rec["inputDir"])
            if b["output"] is None and rec.get("useSharedOutput") is False and isinstance(rec.get("outputDir"), str) \
                    and rec["outputDir"]:
                b["output"] = Path(rec["outputDir"])
            info.builds.append(b)
    for r in data_roots():
        info.model_dirs.append(r / "ComfyUI-Shared" / "models")
        info.cache_dirs.append(r / "ComfyUI-Cache" / "download-cache")
        info.install_dirs.append(r / "ComfyUI-Installs")
    return info


def too_broad(p: Path) -> bool:
    """A drive root, the user folder or one of its direct parents is never cleaned as a whole."""
    try:
        r = Path(real(str(p)))
        home = Path(real(str(Path.home())))
    except OSError:
        return True
    return r.parent == r or r == home or within(str(home), str(r))


def find_installs(extra: list[str], info: DesktopInfo | None = None) -> list[Path]:
    home = Path.home()
    info = info or desktop_info()
    cands: list[Path] = []
    # Legacy (1.x) ComfyUI Desktop stores its data folder in config.json -> basePath
    for d in app_data_dirs():
        cfg = d / "config.json"
        if cfg.is_file():
            try:
                bp = json.loads(cfg.read_text(encoding="utf-8")).get("basePath")
                if bp:
                    cands.append(Path(bp))
            except (OSError, ValueError, AttributeError):
                pass
    cands.append(home / "Documents" / "ComfyUI")
    # Comfy Desktop builds listed in its installations.json (any drive / any chosen folder)
    for b in info.builds:
        cands += [b["path"], b["path"] / "ComfyUI"]
        if b["base"]:
            cands.append(b["base"])
    # Comfy Desktop (multi-install): one folder per installation, ComfyUI may be one level down
    parents = [*info.install_dirs, home / "ComfyUI-Installs", home / "ComfyUI-Shared",
               env_path("LOCALAPPDATA", "Comfy-Desktop", "ComfyUI-Installs"),
               env_path("LOCALAPPDATA", "Comfy-Desktop", "ComfyUI-Shared"),
               *[r / "ComfyUI-Shared" for r in data_roots()]]
    for parent in parents:
        if parent and parent.is_dir():
            cands.append(parent)
            for inst in safe_dirs(parent):
                cands.append(inst)
                cands.extend(safe_dirs(inst))
    roots, seen = [], set()
    for c in cands:
        try:
            r = c.resolve()
        except OSError:
            continue
        if r not in seen and r.is_dir() and is_comfy_root(r):
            seen.add(r)
            roots.append(r)
    for e in extra:  # folders the user added are taken as-is
        r = Path(e).resolve()
        if r not in seen and r.is_dir():
            seen.add(r)
            roots.append(r)
    return roots


def walk_files(root: Path):
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if is_link_or_junction(e.path):
                            continue  # never follow links/junctions (could point at models)
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            yield e.path, e.stat(follow_symlinks=False)
                    except OSError:
                        pass
        except OSError:
            pass


def dir_stats(root: Path) -> tuple[int, int, float]:
    total = n = 0
    newest = 0.0
    for _, st in walk_files(root):
        total += st.st_size
        n += 1
        newest = max(newest, st.st_mtime)
    return total, n, newest


def type_name(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in TYPE_NAMES:
        return TYPE_NAMES[ext]
    return f"{ext[1:].upper()} file" if ext else "File"


def is_placeholder(name: str) -> bool:
    # ComfyUI ships "_output_images_will_be_put_here"-style marker files
    return name.startswith("_") and name.endswith("_here")


def describe(category: str, rel: str) -> str:
    name = os.path.basename(rel)
    ext = os.path.splitext(name)[1].lower()
    parts = [p.lower() for p in Path(rel).parts[:-1]]
    if category == "temp":
        if name.startswith("ComfyUI_temp_") or "_temp_" in name:
            return "Preview from a Preview Image node (temporary)"
        if ext in VIDEO_EXT or ext == ".gif":
            return "Temporary preview animation/video"
        return "Temporary file created during a generation"
    if category == "input":
        if "clipspace" in parts:
            return "Mask editor / clipspace copy of an image"
        if "pasted" in parts:
            return "Image pasted into a Load Image node"
        if "webcam" in parts:
            return "Webcam capture"
        if "3d" in parts or ext in MODEL3D_EXT:
            return "3D file uploaded to a Load 3D node"
        if ext in AUDIO_EXT:
            return "Audio uploaded to a Load Audio node"
        if ext in VIDEO_EXT:
            return "Video uploaded to a Load Video node"
        return "File uploaded to a Load node"
    if category == "output":
        # ComfyUI names saves "<prefix>_00001_.png" - strip the counter to show the prefix
        prefix = re.sub(r"_?\d+_?$", "", os.path.splitext(name)[0]) or os.path.splitext(name)[0]
        if ext in MODEL_EXT:
            what = "MODEL FILE saved by a Save Checkpoint/LoRA/model node - keep unless you're sure"
        elif ext == ".latent":
            what = "Saved latent (Save Latent node)"
        elif ext in VIDEO_EXT or ext in {".gif"} or (ext == ".webp" and "anim" in name.lower()):
            what = "Saved video/animation"
        elif ext in AUDIO_EXT:
            what = "Saved audio"
        elif ext in MODEL3D_EXT:
            what = "Saved 3D model"
        elif ext in IMAGE_EXT:
            what = "Saved generation"
        else:
            what = "Saved output file"
        where = f" in '{'/'.join(Path(rel).parts[:-1])}'" if parts else ""
        return f"{what}{where} - prefix '{prefix}'"
    if category == "logs":
        return "Desktop app log" if "app" in name.lower() else "ComfyUI server log"
    return ""


class Scanner(QThread):
    progress = Signal(str)
    done = Signal(list, list)

    def __init__(self, extra: list[str]):
        super().__init__()
        self.extra = extra

    def _files(self, out: list[Entry], cat: str, folder: Path, label: str):
        if not folder or not folder.is_dir():
            return
        key = real(str(folder))
        if key in self.scanned or too_broad(folder) or any(within(key, fr) for fr in FORBIDDEN_ROOTS):
            return
        self.scanned.add(key)
        self.progress.emit(f"Scanning {folder} ...")
        for path, st in walk_files(folder):
            rel = os.path.relpath(path, folder)
            if is_placeholder(os.path.basename(path)):
                continue
            if cat != "output" and os.path.splitext(path)[1].lower() in MODEL_EXT:
                continue  # never offer model weights for deletion outside output/
            out.append(Entry(cat, path, f"{label}{rel}", type_name(path), describe(cat, rel),
                             st.st_size, st.st_mtime, base=str(folder)))

    def _folder(self, out: list[Entry], cat: str, folder: Path, name: str, desc: str):
        if not folder or not folder.is_dir():
            return
        key = real(str(folder))
        if key in self.scanned or too_broad(folder) or any(within(key, fr) for fr in FORBIDDEN_ROOTS):
            return
        self.scanned.add(key)
        self.progress.emit(f"Measuring {folder} ...")
        size, n, newest = dir_stats(folder)
        if n:
            out.append(Entry(cat, str(folder), name, f"Folder ({n:,} files)", desc, size, newest,
                             folder_contents=True, count=n, base=str(folder)))

    def _logs(self, out: list[Entry], folder: Path, pattern: str, label: str, shown_from: Path):
        try:
            files = list(folder.glob(pattern)) if folder.is_dir() else []
        except OSError:
            files = []
        for f in files:
            k = real(str(f))
            if k in self.scanned or not f.is_file():
                continue
            self.scanned.add(k)
            try:
                st = f.stat()
            except OSError:
                continue
            out.append(Entry("logs", str(f), f"{label}{f.relative_to(shown_from)}", "Log file",
                             describe("logs", f.name), st.st_size, st.st_mtime, base=str(f)))

    def run(self):
        out: list[Entry] = []
        self.scanned: set[str] = set()
        info = desktop_info()
        installs = find_installs(self.extra, info)
        multi = len(installs) > 1
        FORBIDDEN_ROOTS.clear()
        home = Path.home()
        shared = [env_path("LOCALAPPDATA", "Comfy-Desktop", "ComfyUI-Shared"), home / "ComfyUI-Shared",
                  *[r / "ComfyUI-Shared" for r in data_roots()]]
        builds_by_dir = {}
        for b in info.builds:
            for d in (b["path"], b["path"] / "ComfyUI", b["base"]):
                if d:
                    builds_by_dir.setdefault(real(str(d)), b)
        build_dirs = [b["path"] for b in info.builds] + [b["base"] for b in info.builds if b["base"]]
        for r in [*installs, *build_dirs, *[s for s in shared if s]]:
            for name in FORBIDDEN_DIR_NAMES:
                if (r / name).exists():
                    FORBIDDEN_ROOTS.add(real(str(r / name)))
        for m in info.model_dirs:   # model folders from Comfy Desktop's settings, wherever they are
            FORBIDDEN_ROOTS.add(real(str(m)))
        for s in shared:  # shared folder holds models etc.; only its temp/input/output may be cleaned
            if s and s.is_dir():
                for c in safe_dirs(s):
                    if c.name.lower() not in ("temp", "input", "output"):
                        FORBIDDEN_ROOTS.add(real(str(c)))
        for root in installs:
            b = builds_by_dir.get(real(str(root)))
            if b and multi:
                label = f"[{b['name']}] "
            else:
                label = f"[{root.parent.name}/{root.name}] " if multi and root.name.lower() == "comfyui" else (
                    f"[{root.name}] " if multi else "")
            self._files(out, "temp", root / "temp", label)
            self._files(out, "input", root / "input", label)
            self._files(out, "output", root / "output", label)
            for logdir in (root, root / "user"):
                self._logs(out, logdir, "comfyui*.log*", label, root)

        # Comfy Desktop builds: folders set by the build's startup arguments, and its own logs folder
        for b in info.builds:
            label = f"[{b['name']}] "
            for cat in ("temp", "input", "output"):
                if b.get(cat):
                    self._files(out, cat, b[cat], label)
            self._logs(out, b["path"] / "logs", "comfyui*.log*", label, b["path"])
        # Shared input/output folders chosen in Comfy Desktop's settings
        shared_label = "[Shared] " if multi or info.builds else ""
        for d in info.shared_input:
            self._files(out, "input", d, shared_label)
        for d in info.shared_output:
            self._files(out, "output", d, shared_label)

        appdirs = app_data_dirs()
        for ad in appdirs:
            for sub in BROWSER_CACHE_DIRS:
                self._folder(out, "browser", ad / sub, f"{ad.name}/{sub}",
                             "Desktop app window cache - rebuilt automatically")
            # Comfy Desktop 1.2+: each build / Cloud / sign-in window has its own browser profile.
            # Only the cache folders are offered - sign-ins, settings and local storage stay.
            names = {b["id"]: b["name"] for b in info.builds if b["id"]}
            for part in safe_dirs(ad / "Partitions"):
                who = names.get(part.name, part.name)
                for sub in BROWSER_CACHE_DIRS:
                    self._folder(out, "browser", part / sub, f"{ad.name}/Partitions/{part.name}/{sub}",
                                 f"Window cache for '{who}' - rebuilt automatically")
        log_dirs = [ad / "logs" for ad in appdirs] + [home / "Library/Logs/Comfy Desktop"]
        for ld in log_dirs:
            if ld.is_dir():
                for path, st in walk_files(ld):
                    if real(path) in self.scanned:
                        continue
                    self.scanned.add(real(path))
                    out.append(Entry("logs", path, f"{ld.parent.name}/logs/{os.path.relpath(path, ld)}",
                                     "Log file", describe("logs", os.path.basename(path)), st.st_size, st.st_mtime,
                                     base=str(ld)))

        for c in info.cache_dirs:  # where Comfy Desktop's settings / defaults put the download cache
            self._folder(out, "download", c, str(c), "Downloaded ComfyUI bundles for new installs")
        dl_bases = [env_path("LOCALAPPDATA", "Comfy-Desktop"), home / ".cache/comfyui-desktop-2",
                    home / "Library/Caches/Comfy Desktop", *appdirs, *data_roots()]
        for base in dl_bases:
            if not base or not base.is_dir() or base == home:
                continue
            for d in [base, *safe_dirs(base)]:
                for c in safe_dirs(d):
                    if "download-cache" in c.name.lower():
                        self._folder(out, "download", c, str(c), "Downloaded ComfyUI bundles for new installs")
        # Comfy Desktop's own app-update downloads
        for upd in (env_path("LOCALAPPDATA", "comfyui-desktop-2-updater"), home / ".cache/comfyui-desktop-2-updater",
                    home / "Library/Caches/comfyui-desktop-2-updater"):
            if upd:
                self._folder(out, "download", upd, str(upd), "Downloaded Comfy Desktop app updates")

        for uv in (env_path("LOCALAPPDATA", "uv", "cache"), home / ".cache/uv", home / "Library/Caches/uv"):
            if uv:
                self._folder(out, "uv", uv, str(uv), "uv package cache (wheels, archives, git checkouts)")

        self.done.emit(out, [str(r) for r in installs])


# ======================================================================== helpers
def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def comfy_processes() -> list[str]:
    if os.name != "nt":
        return []
    try:
        res = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    names = {line.split(",")[0].strip('"') for line in res.stdout.splitlines() if line}
    return sorted(n for n in names if "comfy" in n.lower())


def show_in_folder(path: str):
    if os.name == "nt":
        if os.path.isdir(path):
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
    else:
        target = path if os.path.isdir(path) else os.path.dirname(path)
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))


def _force_remove(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def delete_path(path: str, to_trash: bool):
    if to_trash:
        send2trash(path)
    elif os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, onerror=_force_remove)
    else:
        try:
            os.remove(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)


def comfy_metadata(path: str) -> list[str]:
    """Pull the useful bits out of the prompt/workflow ComfyUI embeds in saved PNGs."""
    reader = QImageReader(path)
    keys = reader.textKeys()
    lines: list[str] = []
    size = reader.size()
    if size.isValid():
        lines.append(f"Resolution: {size.width()} x {size.height()}")
    if "prompt" not in keys and "workflow" not in keys:
        if "parameters" in keys:
            lines.append("Contains A1111-style generation parameters:")
            lines.append(reader.text("parameters")[:800])
        elif lines:
            lines.append("No ComfyUI workflow embedded.")
        return lines
    lines.append("Contains a ComfyUI workflow - drag it onto ComfyUI to reload it.")
    try:
        graph = json.loads(reader.text("prompt")) if "prompt" in keys else {}
    except ValueError:
        graph = {}
    models, loras, seeds, texts, samplers = [], [], [], [], []
    for node in graph.values() if isinstance(graph, dict) else []:
        if not isinstance(node, dict):
            continue
        ins = node.get("inputs", {}) or {}
        ct = str(node.get("class_type", ""))
        for k in ("ckpt_name", "unet_name", "model_name", "clip_name", "vae_name"):
            if isinstance(ins.get(k), str):
                models.append(ins[k])
        if isinstance(ins.get("lora_name"), str):
            loras.append(ins["lora_name"])
        for k in ("seed", "noise_seed"):
            if isinstance(ins.get(k), (int, float)):
                seeds.append(str(int(ins[k])))
        if "TextEncode" in ct and isinstance(ins.get("text"), str) and ins["text"].strip():
            texts.append(ins["text"].strip())
        if ct.startswith("KSampler") or ct == "SamplerCustom":
            samplers.append(f"{ins.get('sampler_name', '?')} / {ins.get('scheduler', '?')}, "
                            f"{ins.get('steps', '?')} steps, cfg {ins.get('cfg', '?')}")

    def uniq(xs):
        return list(dict.fromkeys(xs))
    if models:
        lines.append("Models: " + ", ".join(uniq(models)))
    if loras:
        lines.append("LoRAs: " + ", ".join(uniq(loras)))
    if samplers:
        lines.append("Sampler: " + "; ".join(uniq(samplers)))
    if seeds:
        lines.append("Seed: " + ", ".join(uniq(seeds)))
    for i, t in enumerate(uniq(texts)[:3]):
        lines.append(f"Prompt {i + 1}: {t[:400]}{'...' if len(t) > 400 else ''}")
    return lines


# ======================================================================== portable settings / theme
APP_ROOT = Path(__file__).resolve().parent.parent          # the installed "Comfy Cleaner" folder
PORTABLE = (APP_ROOT / "python" / "pythonw.exe").is_file()


def make_settings() -> QSettings:
    # Installed copy: settings live in the app folder, so they travel with it to another PC.
    if PORTABLE:
        return QSettings(str(APP_ROOT / "settings.ini"), QSettings.IniFormat)
    return QSettings("ComfyCleaner", "ComfyCleaner")


# ======================================================================== in-app updates
UPDATE_REPO = "NOva01a/Comfy-Cleaner"          # fixed: updates only ever come from here


def update_config():
    import app_updater
    return app_updater.UpdateConfig(app_id="comfy-cleaner", app_name=APP_NAME, repo=UPDATE_REPO, root=APP_ROOT,
                                    launch=["{root}/python/pythonw.exe", "-I", "-m", "comfy_cleaner"])


class UpdatePrefs:
    """The updater's settings, kept in settings.ini with the app's other settings."""

    def __init__(self, qs: QSettings):
        self.qs = qs

    def get(self, key, default=None):
        v = self.qs.value(key, None)
        return default if v in (None, "") else v

    def set(self, key, value):
        self.qs.setValue(key, value)
        self.qs.sync()


THEMES = ["System", "Dark", "Light"]


def dark_palette() -> QPalette:
    p = QPalette()
    window, base, alt, button = QColor(37, 37, 41), QColor(27, 27, 30), QColor(33, 33, 37), QColor(48, 48, 54)
    text, dim, accent = QColor(226, 226, 232), QColor(128, 128, 138), QColor(123, 92, 255)
    roles = {
        QPalette.Window: window, QPalette.WindowText: text, QPalette.Base: base,
        QPalette.AlternateBase: alt, QPalette.ToolTipBase: QColor(52, 52, 58), QPalette.ToolTipText: text,
        QPalette.PlaceholderText: dim, QPalette.Text: text, QPalette.Button: button,
        QPalette.ButtonText: text, QPalette.BrightText: QColor(255, 99, 99), QPalette.Highlight: accent,
        QPalette.HighlightedText: QColor(255, 255, 255), QPalette.Link: QColor(160, 140, 255),
        QPalette.Light: QColor(70, 70, 78), QPalette.Midlight: QColor(58, 58, 65), QPalette.Mid: QColor(44, 44, 50),
        QPalette.Dark: QColor(20, 20, 23), QPalette.Shadow: QColor(0, 0, 0),
    }
    for role, col in roles.items():
        p.setColor(role, col)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.HighlightedText):
        p.setColor(QPalette.Disabled, role, dim)
    p.setColor(QPalette.Disabled, QPalette.Button, QColor(40, 40, 45))
    p.setColor(QPalette.Disabled, QPalette.Highlight, QColor(70, 70, 78))
    return p


def light_palette() -> QPalette:
    p = QApplication.style().standardPalette()
    p.setColor(QPalette.Highlight, QColor(108, 76, 240))
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    return p


def system_is_dark() -> bool:
    try:
        return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


_CHECK_DIR: str | None = None


def _indicator_images() -> str:
    """Small SVGs for clearly visible tick boxes in dark mode (written once to a temp folder)."""
    global _CHECK_DIR
    if _CHECK_DIR is None:
        import tempfile
        _CHECK_DIR = tempfile.mkdtemp(prefix="comfycleaner_")
        svgs = {
            "check.svg": '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14"><path d="M3 7.5 6 10.5 11 4"'
                         ' fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
            "dash.svg": '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14"><path d="M3.5 7h7"'
                        ' stroke="#ffffff" stroke-width="2" stroke-linecap="round"/></svg>',
        }
        for name, svg in svgs.items():
            with open(os.path.join(_CHECK_DIR, name), "w", encoding="utf-8") as fh:
                fh.write(svg)
    return _CHECK_DIR.replace("\\", "/")


def dark_stylesheet() -> str:
    d = _indicator_images()
    return f"""
    QTreeView::indicator, QCheckBox::indicator {{
        width: 13px; height: 13px; border: 1px solid #8c8c99; border-radius: 3px; background: #1b1b1e; }}
    QTreeView::indicator:hover, QCheckBox::indicator:hover {{ border-color: #b3a3ff; }}
    QTreeView::indicator:checked, QCheckBox::indicator:checked {{
        background: #7b5cff; border-color: #7b5cff; image: url({d}/check.svg); }}
    QTreeView::indicator:indeterminate {{
        background: #5a46b8; border-color: #7b5cff; image: url({d}/dash.svg); }}
    QTreeView::indicator:disabled, QCheckBox::indicator:disabled {{ border-color: #55555f; background: #26262a; }}
    QToolTip {{ color: #e2e2e8; background: #34343a; border: 1px solid #55555f; }}
    """


def apply_theme(mode: str) -> bool:
    """Apply 'System' | 'Dark' | 'Light'. Returns True when the result is dark."""
    dark = system_is_dark() if mode == "System" else mode == "Dark"
    hints = QApplication.styleHints()
    if hasattr(hints, "setColorScheme"):  # Qt 6.8+: also gives Windows 11 a dark title bar
        try:
            hints.setColorScheme({"Dark": Qt.ColorScheme.Dark, "Light": Qt.ColorScheme.Light}
                                 .get(mode, Qt.ColorScheme.Unknown))
        except Exception:  # noqa: BLE001
            pass
    QApplication.setPalette(dark_palette() if dark else light_palette())
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(dark_stylesheet() if dark else "")
    return dark


# ======================================================================== UI
class Item(QTreeWidgetItem):
    def __lt__(self, other):
        tree = self.treeWidget()
        col = tree.sortColumn() if tree else 0
        a, b = self.data(col, SORT_ROLE), other.data(col, SORT_ROLE)
        if a is not None and b is not None:
            return a < b
        return self.text(col).lower() < other.text(col).lower()


COLS = ["Name", "Type", "Size", "Modified", "Description", "Location"]


class MainWindow(QMainWindow):
    def __init__(self, extra_cli: list[str]):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1400, 820)
        self.settings = make_settings()
        saved = self.settings.value("extra_folders", [], list) or []
        self.extra = list(dict.fromkeys([*saved, *extra_cli]))
        self.entries: list[Entry] = []
        self.cat_items: dict[str, QTreeWidgetItem] = {}
        self.scanner: Scanner | None = None

        # --- toolbar row
        self.rescan_btn = QPushButton("Rescan")
        self.add_btn = QPushButton("Add ComfyUI folder...")
        self.filter_edit = QLineEdit(placeholderText="Filter by name, type, description or path...")
        self.check_vis_btn = QPushButton("Tick visible")
        self.uncheck_vis_btn = QPushButton("Untick visible")
        self.defaults_btn = QPushButton("Reset ticks to defaults")
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(THEMES)
        self.theme_combo.setToolTip("Colour theme - System follows your Windows setting")
        saved_theme = str(self.settings.value("theme", "System"))
        self.theme_combo.setCurrentText(saved_theme if saved_theme in THEMES else "System")
        self.more_btn = QToolButton(text="More \u25BE", popupMode=QToolButton.InstantPopup)
        more = QMenu(self.more_btn)
        act_desktop = more.addAction("Create desktop shortcut")
        act_desktop.triggered.connect(self.create_desktop_shortcut)
        act_desktop.setEnabled(PORTABLE and os.name == "nt")
        act_folder = more.addAction("Open app folder")
        act_folder.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(APP_ROOT))))
        act_folder.setEnabled(PORTABLE)
        act_updates = more.addAction("Check for updates...")
        act_updates.setToolTip("Update Comfy Cleaner from its GitHub page, or go back to the previous version")
        act_updates.triggered.connect(self.show_updates)
        more.setToolTipsVisible(True)
        more.addSeparator()
        more.addAction(f"{APP_NAME} {APP_VERSION}").setEnabled(False)
        self.more_btn.setMenu(more)
        top = QHBoxLayout()
        for w in (self.rescan_btn, self.add_btn):
            top.addWidget(w)
        top.addWidget(self.filter_edit, 1)
        for w in (self.check_vis_btn, self.uncheck_vis_btn, self.defaults_btn):
            top.addWidget(w)
        top.addSpacing(12)
        top.addWidget(QLabel("Theme:"))
        top.addWidget(self.theme_combo)
        top.addWidget(self.more_btn)

        # --- tree
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLS))
        self.tree.setHeaderLabels(COLS)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.AscendingOrder)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        for col, w in enumerate((380, 140, 85, 135, 360, 400)):
            self.tree.setColumnWidth(col, w)

        # --- preview panel
        self.preview = QLabel("Select a file to preview it")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(320, 320)
        self.preview.setStyleSheet("QLabel { background: palette(base); border: 1px solid palette(mid); }")
        self.details = QPlainTextEdit(readOnly=True)
        self.open_btn = QPushButton("Open")
        self.reveal_btn = QPushButton("Show in folder")
        btns = QHBoxLayout()
        btns.addWidget(self.open_btn)
        btns.addWidget(self.reveal_btn)
        side = QVBoxLayout()
        side.addWidget(self.preview, 3)
        side.addWidget(self.details, 2)
        side.addLayout(btns)
        side_w = QWidget()
        side_w.setLayout(side)

        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(side_w)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([1030, 370])

        # --- bottom bar
        self.status = QLabel("")
        self.trash_cb = QCheckBox("Send to Recycle Bin (recommended)")
        self.trash_cb.setChecked(HAVE_TRASH)
        self.trash_cb.setEnabled(HAVE_TRASH)
        if not HAVE_TRASH:
            self.trash_cb.setToolTip("Install it with:  pip install send2trash")
            self.trash_cb.setText("Send to Recycle Bin (needs 'pip install send2trash')")
        self.clean_btn = QPushButton("Clean up ticked items")
        self.clean_btn.setStyleSheet("QPushButton { font-weight: bold; padding: 6px 16px; }")
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.trash_cb)
        bottom.addWidget(self.clean_btn)

        lay = QVBoxLayout()
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        central = QWidget()
        central.setLayout(lay)
        self.setCentralWidget(central)

        self.summary_timer = QTimer(self, singleShot=True, interval=120)
        self.summary_timer.timeout.connect(self.update_summary)
        self.filter_timer = QTimer(self, singleShot=True, interval=200)
        self.filter_timer.timeout.connect(self.apply_filter)

        self.rescan_btn.clicked.connect(self.rescan)
        self.add_btn.clicked.connect(self.add_folder)
        self.filter_edit.textChanged.connect(lambda _: self.filter_timer.start())
        self.check_vis_btn.clicked.connect(lambda: self.set_visible_checked(True))
        self.uncheck_vis_btn.clicked.connect(lambda: self.set_visible_checked(False))
        self.defaults_btn.clicked.connect(self.reset_defaults)
        self.tree.itemChanged.connect(lambda *_: self.summary_timer.start())
        self.tree.currentItemChanged.connect(self.show_preview)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.open_item(it))
        self.tree.customContextMenuRequested.connect(self.context_menu)
        self.open_btn.clicked.connect(lambda: self.open_item(self.tree.currentItem()))
        self.reveal_btn.clicked.connect(lambda: self.reveal_item(self.tree.currentItem()))
        self.clean_btn.clicked.connect(self.cleanup)
        self.theme_combo.currentTextChanged.connect(self.set_theme)
        try:  # follow Windows when it switches between light and dark
            QApplication.styleHints().colorSchemeChanged.connect(self.on_system_scheme_changed)
        except AttributeError:
            pass
        self.set_theme(self.theme_combo.currentText(), save=False)

        QTimer.singleShot(0, self.rescan)

    # ---------------------------------------------------------------- updates
    def show_updates(self):
        from update_dialog import open_updates
        open_updates(update_config(), UpdatePrefs(self.settings), self, self.close)

    def update_startup(self):
        try:
            from update_dialog import on_startup
            on_startup(update_config(), UpdatePrefs(self.settings), self, self.close)
        except Exception:  # noqa: BLE001 - never block start-up on updates
            pass

    # ---------------------------------------------------------------- theme / shortcuts
    def set_theme(self, mode: str, save: bool = True):
        self._applying_theme = True
        dark = apply_theme(mode)
        self._applying_theme = False
        self.is_dark = dark
        self.preview.setStyleSheet("QLabel { background: palette(base); border: 1px solid palette(mid); }")
        self.recolor_categories()
        if save:
            self.settings.setValue("theme", mode)

    def on_system_scheme_changed(self, *_):
        if self.theme_combo.currentText() == "System" and not getattr(self, "_applying_theme", False):
            QTimer.singleShot(0, lambda: self.set_theme("System", save=False))

    def recolor_categories(self):
        dark = getattr(self, "is_dark", False)
        warn = QColor("#f0a04b") if dark else QColor("#c2621a")
        empty = QColor(120, 120, 128) if dark else QColor("gray")
        for cat, top in self.cat_items.items():
            if not top.childCount():
                top.setForeground(0, QBrush(empty))
            elif cat in PROTECTED:
                top.setForeground(0, QBrush(warn))

    def create_desktop_shortcut(self):
        try:
            import app_tools
            path = app_tools.create_desktop_shortcut()
            QMessageBox.information(self, APP_NAME, f"Shortcut created:\n{path}")
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, f"Couldn't create the shortcut:\n{ex}")

    # ---------------------------------------------------------------- scanning
    def rescan(self):
        if self.scanner and self.scanner.isRunning():
            return
        self.set_busy(True)
        self.tree.clear()
        self.cat_items.clear()
        self.status.setText("Scanning...")
        self.scanner = Scanner(self.extra)
        self.scanner.progress.connect(self.status.setText)
        self.scanner.done.connect(self.populate)
        self.scanner.start()

    def set_busy(self, busy: bool):
        for w in (self.rescan_btn, self.add_btn, self.clean_btn, self.check_vis_btn,
                  self.uncheck_vis_btn, self.defaults_btn):
            w.setEnabled(not busy)

    def add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Choose a ComfyUI folder (the one containing input/output/temp)")
        if d and d not in self.extra:
            self.extra.append(d)
            self.settings.setValue("extra_folders", self.extra)
            self.rescan()

    def populate(self, entries: list[Entry], installs: list[str]):
        self.entries = entries
        self.installs = installs
        self.tree.setSortingEnabled(False)
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        bold = QFont()
        bold.setBold(True)
        by_cat: dict[str, list[int]] = {k: [] for k in CATEGORIES}
        for i, e in enumerate(entries):
            by_cat[e.category].append(i)
        for order, (cat, (label, default, desc)) in enumerate(CATEGORIES.items()):
            idxs = by_cat[cat]
            total = sum(entries[i].size for i in idxs)
            nfiles = sum(entries[i].count for i in idxs)
            top = Item([f"{label}  ({nfiles:,} files)" if idxs else f"{label}  (nothing found)",
                        "Category", human(total) if idxs else "", "", desc, ""])
            top.setData(0, SORT_ROLE, order)
            top.setData(2, SORT_ROLE, total)
            for c in range(len(COLS)):
                top.setFont(c, bold)
            if idxs:
                top.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate | Qt.ItemIsSelectable)
            else:
                top.setFlags(Qt.ItemIsEnabled)
            self.tree.addTopLevelItem(top)
            self.cat_items[cat] = top
            children = []
            for i in idxs:
                e = entries[i]
                mod = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.mtime)) if e.mtime else ""
                it = Item([e.name, e.kind, human(e.size), mod, e.desc, e.path])
                it.setData(0, ENTRY_ROLE, i)
                it.setData(2, SORT_ROLE, e.size)
                it.setData(3, SORT_ROLE, e.mtime)
                it.setToolTip(0, e.path)
                it.setToolTip(4, e.desc)
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
                it.setCheckState(0, Qt.Checked if default else Qt.Unchecked)
                children.append(it)
            top.addChildren(children)
            if idxs:
                top.setCheckState(0, Qt.Checked if default else Qt.Unchecked)
            top.setExpanded(bool(idxs) and cat not in ("temp", "output", "input") and len(idxs) < 50)
        self.recolor_categories()
        self.tree.blockSignals(False)
        self.tree.setUpdatesEnabled(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.AscendingOrder)
        self.set_busy(False)
        self.apply_filter()
        self.update_summary()

    # ---------------------------------------------------------------- ticking / filter
    def children(self):
        for cat, top in self.cat_items.items():
            for j in range(top.childCount()):
                yield cat, top.child(j)

    def checked_entries(self) -> list[Entry]:
        return [self.entries[it.data(0, ENTRY_ROLE)] for _, it in self.children()
                if it.checkState(0) == Qt.Checked]

    def update_summary(self):
        chosen = self.checked_entries()
        size = sum(e.size for e in chosen)
        files = sum(e.count for e in chosen)
        total = sum(e.size for e in self.entries)
        inst = getattr(self, "installs", [])
        where = f"{len(inst)} ComfyUI install(s) found" if inst else "No ComfyUI install found - use 'Add ComfyUI folder...'"
        self.status.setText(f"{where}   |   Ticked: {files:,} files, {human(size)}   (of {human(total)} found)")

    def _bulk_check(self, items, state):
        self.tree.blockSignals(True)
        for it in items:
            it.setCheckState(0, state)
        self.tree.blockSignals(False)
        for top in self.cat_items.values():  # refresh tristate parents
            if top.childCount():
                states = {top.child(j).checkState(0) for j in range(top.childCount())}
                top.setCheckState(0, states.pop() if len(states) == 1 else Qt.PartiallyChecked)
        self.update_summary()

    def set_visible_checked(self, on: bool):
        self._bulk_check([it for _, it in self.children() if not it.isHidden()],
                         Qt.Checked if on else Qt.Unchecked)

    def reset_defaults(self):
        self.tree.blockSignals(True)
        for cat, it in self.children():
            it.setCheckState(0, Qt.Checked if CATEGORIES[cat][1] else Qt.Unchecked)
        self.tree.blockSignals(False)
        self._bulk_check([], Qt.Checked)

    def apply_filter(self):
        q = self.filter_edit.text().strip().lower()
        for top in self.cat_items.values():
            shown = 0
            for j in range(top.childCount()):
                it = top.child(j)
                hit = not q or any(q in it.text(c).lower() for c in (0, 1, 4, 5))
                it.setHidden(not hit)
                shown += hit
            if q and shown:
                top.setExpanded(True)

    # ---------------------------------------------------------------- preview
    def entry_of(self, it) -> Entry | None:
        if it is None:
            return None
        idx = it.data(0, ENTRY_ROLE)
        return self.entries[idx] if idx is not None else None

    def show_preview(self, it, _prev=None):
        e = self.entry_of(it)
        self.preview.setPixmap(QPixmap())
        if e is None:
            if it is not None:
                cat = next((k for k, v in self.cat_items.items() if v is it), None)
                if cat:
                    self.preview.setText(CATEGORIES[cat][0])
                    self.details.setPlainText(CATEGORIES[cat][2])
                    return
            self.preview.setText("Select a file to preview it")
            self.details.clear()
            return
        lines = [e.name, f"{e.kind}  -  {human(e.size)}", e.desc, "", e.path]
        ext = os.path.splitext(e.path)[1].lower()
        if e.folder_contents:
            self.preview.setText(f"Folder\n{e.count:,} files")
            lines.append("\nCleaning this row empties the folder but keeps the folder itself.")
        elif ext in IMAGE_EXT:
            pm = QPixmap(e.path)
            if pm.isNull():
                self.preview.setText("Can't preview this image")
            else:
                self.preview.setPixmap(pm.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            if ext in {".png", ".webp", ".jpg", ".jpeg"}:
                meta = comfy_metadata(e.path)
                if meta:
                    lines += ["", *meta]
        elif ext in VIDEO_EXT:
            self.preview.setText("Video\n(double-click to play)")
        elif ext in AUDIO_EXT:
            self.preview.setText("Audio\n(double-click to play)")
        elif ext in {".log", ".txt", ".json"} and e.size < 2_000_000:
            try:
                with open(e.path, "r", encoding="utf-8", errors="replace") as fh:
                    tail = fh.read()[-4000:]
                self.preview.setText(e.kind)
                lines += ["", "--- end of file ---", tail]
            except OSError:
                self.preview.setText(e.kind)
        else:
            self.preview.setText(e.kind)
        self.details.setPlainText("\n".join(lines))

    def open_item(self, it):
        e = self.entry_of(it)
        if e and os.path.exists(e.path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(e.path))

    def reveal_item(self, it):
        e = self.entry_of(it)
        if e and os.path.exists(e.path):
            show_in_folder(e.path)

    def context_menu(self, pos):
        it = self.tree.itemAt(pos)
        menu = QMenu(self)
        sel = [s for s in self.tree.selectedItems() if s.data(0, ENTRY_ROLE) is not None]
        if sel:
            a = QAction(f"Tick {len(sel)} selected", menu)
            a.triggered.connect(lambda: self._bulk_check(sel, Qt.Checked))
            b = QAction(f"Untick {len(sel)} selected", menu)
            b.triggered.connect(lambda: self._bulk_check(sel, Qt.Unchecked))
            menu.addActions([a, b])
            menu.addSeparator()
        if self.entry_of(it):
            o = QAction("Open", menu)
            o.triggered.connect(lambda: self.open_item(it))
            r = QAction("Show in folder", menu)
            r.triggered.connect(lambda: self.reveal_item(it))
            menu.addActions([o, r])
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    # ---------------------------------------------------------------- cleanup
    def cleanup(self):
        chosen = self.checked_entries()
        if not chosen:
            QMessageBox.information(self, APP_NAME, "Nothing is ticked.")
            return
        running = comfy_processes()
        if running:
            r = QMessageBox.warning(
                self, APP_NAME,
                "Comfy Desktop seems to be running (" + ", ".join(running) + ").\n\n"
                "Quit it fully (menu > Quit) first, otherwise files in use can't be removed "
                "and caches may be rewritten.\n\nContinue anyway?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return
        to_trash = self.trash_cb.isChecked() and HAVE_TRASH
        per_cat: dict[str, list[Entry]] = {}
        for e in chosen:
            per_cat.setdefault(e.category, []).append(e)
        lines = [f"  - {CATEGORIES[c][0]}: {sum(x.count for x in es):,} files, {human(sum(x.size for x in es))}"
                 for c, es in per_cat.items()]
        msg = "This will remove:\n\n" + "\n".join(lines)
        msg += "\n\nThey go to the Recycle Bin." if to_trash else "\n\nThey will be deleted PERMANENTLY."
        icon = QMessageBox.Question
        if PROTECTED & per_cat.keys():
            msg += "\n\nWARNING: this includes files from your input/output folders."
            icon = QMessageBox.Warning
        box = QMessageBox(icon, APP_NAME, msg, QMessageBox.Yes | QMessageBox.Cancel, self)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Yes:
            return

        # build the actual list of paths; folder rows mean "everything inside"
        targets: list[tuple[str, Entry]] = []
        for e in chosen:
            if e.folder_contents:
                try:
                    targets += [(os.path.join(e.path, n), e) for n in os.listdir(e.path)]
                except OSError:
                    pass
            else:
                targets.append((e.path, e))

        prog = QProgressDialog("Cleaning up...", "Stop", 0, len(targets), self)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(300)
        errors: list[str] = []
        done = 0
        skipped: list[str] = []
        for i, (p, e) in enumerate(targets):
            if prog.wasCanceled():
                break
            prog.setValue(i)
            if i % 25 == 0:
                QApplication.processEvents()
            if not os.path.lexists(p):
                done += 1
                continue
            if is_link_or_junction(p):
                skipped.append(f"{p}: is a link/junction (left alone)")
                continue
            ok, why = is_safe_target(p, e)
            if not ok:
                skipped.append(f"{p}: {why}")
                continue
            try:
                delete_path(p, to_trash)
                done += 1
            except Exception as ex:  # noqa: BLE001 - report everything that failed
                errors.append(f"{p}: {ex}")
        prog.setValue(len(targets))

        text = f"Removed {done:,} of {len(targets):,} items."
        if errors:
            text += f"\n\n{len(errors)} couldn't be removed (in use or no permission). First few:\n" + \
                    "\n".join(errors[:8])
        if skipped:
            text += f"\n\n{len(skipped)} skipped by the safety checks. First few:\n" + "\n".join(skipped[:8])
        QMessageBox.information(self, APP_NAME, text)
        self.rescan()


def main():
    if os.name == "nt":  # own taskbar icon/grouping instead of Python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ComfyCleaner.App")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    icon = Path(__file__).with_name("comfy_cleaner.ico")
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    win = MainWindow([a for a in sys.argv[1:] if os.path.isdir(a)])
    win.show()
    if PORTABLE and os.name == "nt":  # folder moved/copied? point the shortcuts at the new location
        def _repair():
            try:
                import app_tools
                app_tools.repair()
            except Exception:  # noqa: BLE001 - never block start-up on this
                pass
        QTimer.singleShot(500, _repair)
    QTimer.singleShot(1000, win.update_startup)     # last update's result; optional update check
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
