"""Checks the scanner against a fake Comfy Desktop 1.2 layout (builds, shared folders, caches).

Run from the repository root:   python tools/scan_test.py
Nothing outside a temporary folder is read or changed.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
failures = []


def check(name, cond, info=""):
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"   [{info}]"))
    if not cond:
        failures.append(name)


def touch(p: Path, data=b"x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="cc-scan-")))   # long names, not RUNNER~1
home, appdata, local = tmp / "home", tmp / "home/AppData/Roaming", tmp / "home/AppData/Local"
other = tmp / "D"                                    # stands in for another drive
for var, val in (("HOME", home), ("USERPROFILE", home), ("APPDATA", appdata), ("LOCALAPPDATA", local)):
    os.environ[var] = str(val)
ad = appdata / "Comfy Desktop"
cd_root = local / "Comfy-Desktop"

# Default build in %LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Installs
b1 = cd_root / "ComfyUI-Installs" / "ComfyUI"
touch(b1 / "ComfyUI/main.py")
touch(b1 / "ComfyUI/temp/ComfyUI_temp_abc_00001_.png")
touch(b1 / "logs/comfyui.log")
touch(b1 / "logs/comfyui.log_2026-12-01T10-00-00-000Z.log")
touch(b1 / ".venv/Lib/site.py")
# Build the user put on another drive, with its own temp folder from the startup arguments
b2 = other / "My Builds" / "Flux test"
touch(b2 / "ComfyUI/main.py")
touch(b2 / "ComfyUI/temp/t.png")
custom_temp = other / "Comfy temp"
touch(custom_temp / "preview_1.png")
own_out = other / "flux-out"
touch(own_out / "ComfyUI_00001_.png")
# Shared folders moved in Desktop settings
sh_in, sh_out = other / "Shared/in", other / "Shared/out"
touch(sh_in / "pasted/img.png")
touch(sh_out / "gen_00001_.png")
touch(cd_root / "ComfyUI-Shared/models/checkpoints/m.safetensors")
custom_models = other / "Models"
touch(custom_models / "loras/thumb.png")
touch(custom_models / "vae/v.safetensors")
# Migrated Legacy Desktop data folder
legacy = home / "Documents/ComfyUI"
touch(legacy / "input/a.png")
touch(legacy / "output/b.png")
touch(legacy / "temp/c.png")
touch(legacy / ".snapshots/legacy-adopted-1.json")
touch(legacy / ".desktop2-downloads/123-model.safetensors.tmp")
touch(legacy / "models/checkpoints/x.safetensors")
b3 = cd_root / "ComfyUI-Installs" / "ComfyUI (1)"
touch(b3 / "ComfyUI/main.py")
# A build whose startup arguments point temp at a model folder (must be refused)
b4 = other / "Bad"
touch(b4 / "ComfyUI/main.py")
# Caches
touch(cd_root / "ComfyUI-Cache/download-cache/bundle/x.zip")
touch(other / "dlcache/bundle2/y.zip")
touch(local / "comfyui-desktop-2-updater/installer.exe")
touch(ad / "Cache/Cache_Data/f")
touch(ad / "Partitions/inst-2/Cache/Cache_Data/f")
touch(ad / "Partitions/inst-2/Local Storage/leveldb/keep")
touch(ad / "Partitions/huggingface/Code Cache/js/f")
touch(ad / "logs/app.log")
touch(appdata / "ComfyUI/config.json", json.dumps({"basePath": str(legacy)}).encode())

touch(ad / "settings.json", json.dumps({
    "inputDir": str(sh_in), "outputDir": str(sh_out), "cacheDir": str(other / "dlcache"),
    "modelsDirs": [str(cd_root / "ComfyUI-Shared/models"), str(custom_models)],
}).encode())
touch(ad / "installations.json", json.dumps([
    {"id": "inst-1", "name": "ComfyUI", "installPath": str(b1), "sourceId": "standalone"},
    {"id": "inst-2", "name": "Flux test", "installPath": str(b2), "sourceId": "standalone",
     "launchArgs": f'--listen --temp-directory "{custom_temp}"', "useSharedOutput": False,
     "outputDir": str(own_out), "browserPartition": "unique"},
    {"id": "inst-3", "name": "Migrated", "installPath": str(b3), "adopted": True,
     "adoptedBaseDir": str(legacy), "sourceId": "standalone"},
    {"id": "inst-4", "name": "Bad", "installPath": str(b4), "launchArgs": f'--temp-directory "{custom_models}"'},
    {"id": "cloud", "name": "Comfy Cloud", "installPath": "", "sourceId": "cloud"},
]).encode())

from PySide6.QtCore import QCoreApplication  # noqa: E402
app = QCoreApplication([])
import comfy_cleaner as cc  # noqa: E402

result = {}
sc = cc.Scanner([])
sc.done.connect(lambda entries, installs: result.update(entries=entries, installs=installs))
sc.run()
entries = result["entries"]


def found(sub, cat=None):
    sub = os.path.normcase(os.path.realpath(str(sub)) if os.path.isabs(str(sub)) else str(sub))
    return [e for e in entries if sub in cc.real(e.path) and (cat is None or e.category == cat)]


paths = [cc.real(e.path) for e in entries]
check("no duplicate rows", len(paths) == len(set(paths)), [p for p in paths if paths.count(p) > 1][:3])
check("default build temp", found(b1 / "ComfyUI/temp", "temp"))
check("default build logs folder (comfyui.log + rotated)", len(found(b1 / "logs", "logs")) == 2)
check("build on another drive found via installations.json", found(b2 / "ComfyUI/temp", "temp"))
check("--temp-directory from startup arguments", found(custom_temp, "temp"))
check("build's own output folder", found(own_out, "output"))
check("shared input moved in settings", found(sh_in, "input"))
check("shared output moved in settings", found(sh_out, "output"))
check("migrated Legacy data folder temp/input/output",
      found(legacy / "temp", "temp") and found(legacy / "input", "input") and found(legacy / "output", "output"))
check("download cache in ComfyUI-Cache", found(cd_root / "ComfyUI-Cache/download-cache", "download"))
check("download cache moved in settings", found(other / "dlcache", "download"))
check("Comfy Desktop update downloads", found(local / "comfyui-desktop-2-updater", "download"))
check("main window cache", found(ad / "Cache", "browser"))
check("per-build window cache (Partitions)", found(ad / "Partitions/inst-2/Cache", "browser"))
check("sign-in window cache (Partitions)", found(ad / "Partitions/huggingface/Code Cache", "browser"))
check("partition name shown as build name", any("Flux test" in e.desc for e in found(ad / "Partitions/inst-2")))
check("app log", found(ad / "logs", "logs"))
check("never: Local Storage / sign-ins", not found("Local Storage"))
check("never: model folders, even as a build's temp folder", not found(custom_models))
check("never: shared models", not found(cd_root / "ComfyUI-Shared/models"))
check("never: snapshots / model downloads in progress / .venv",
      not found(".snapshots") and not found(".desktop2-downloads") and not found(".venv"))
check("never: any model weights", not any(e.path.endswith(".safetensors") for e in entries))
check("build names used as labels", any(e.name.startswith("[Flux test]") for e in entries))
fake = cc.Entry("temp", str(custom_models / "vae/v.safetensors"), "", "", "", 0, 0, base=str(custom_models))
check("delete guard refuses a model folder", not cc.is_safe_target(fake.path, fake)[0])
fake2 = cc.Entry("temp", str(legacy / ".snapshots/legacy-adopted-1.json"), "", "", "", 0, 0, base=str(legacy))
check("delete guard refuses snapshots", not cc.is_safe_target(fake2.path, fake2)[0])
check("too_broad: drive root / home", cc.too_broad(Path(home.anchor)) and cc.too_broad(home))

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("All checks passed")
