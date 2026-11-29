"""Quick automated check that Comfy Cleaner still loads (no windows are shown).

Run from the repository root:   python tools/smoke_test.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
failures = []


def check(name, cond, info=""):
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"   [{info}]"))
    if not cond:
        failures.append(name)


from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
import app_tools  # noqa: E402,F401
import comfy_cleaner as cc  # noqa: E402
import update_dialog  # noqa: E402

win = cc.MainWindow([])
check("main window builds", win.windowTitle().startswith("Comfy Cleaner"))
check("version set", cc.APP_VERSION.count(".") == 2)
acts = [a.text() for a in win.more_btn.menu().actions()]
check("'Check for updates' in the More menu", any("updates" in t.lower() for t in acts), acts)
cfg = cc.update_config()
check("updates come from this repo", cfg.repo == "NOva01a/Comfy-Cleaner" and cfg.app_id == "comfy-cleaner")
dlg = update_dialog.UpdateDialog(cfg, cc.UpdatePrefs(win.settings), win, win.close)
check("updates window builds", dlg.windowTitle() == "Comfy Cleaner updates")
check("source copy can't update itself", not dlg.b_check.isEnabled() and "can't update" in dlg.lbl_status.text())
check("categories intact", "temp" in cc.CATEGORIES and cc.PROTECTED == {"input", "output"})
win.settings.clear()
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("All checks passed")
