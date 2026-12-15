# Comfy Cleaner

A small Windows app that finds leftover files from ComfyUI / Comfy Desktop (generation temp files, the app window's caches, installer downloads, logs, the uv package cache) and lets you review them before deleting, to the Recycle Bin by default. Works with Comfy Desktop 1.2+ (reads its build list and folder settings, any drive) and the older ComfyUI Desktop. Models, custom nodes, the ComfyUI Python environment, snapshots and saved workflows are never touched.

## [⬇ Download: go to the Releases page](https://github.com/NOva01a/Comfy-Cleaner/releases)

## Install
1. Download **ComfyCleaner-Setup v… .zip** from [Releases](https://github.com/NOva01a/Comfy-Cleaner/releases) and unzip it.
2. Run **Setup.bat** and pick a folder. It downloads the official Python from python.org and the libraries in `requirements.txt`, and builds a portable "Comfy Cleaner" folder. No Python install needed, and it works with Windows Smart App Control on.

## Updates
Inside the app: **More > Check for updates...** Stable releases or test builds, update and restart, or go back to the previous version. See `app/README.txt` for details.

## Repository layout
```
Setup.bat, setup/build.py   the installer (setup/build.py runs with the downloaded Python)
requirements.txt            pinned libraries
app/                        the program (comfy_cleaner.py, app_tools.py for shortcuts/uninstall)
app/app_updater.py,         in-app updates, shared with Desktop Gallery and Audio Converter:
  update_dialog.py,           GitHub lookup + checks, the Updates window,
  update_helper.py            and the folder swap after the app closes
tools/                      smoke_test.py, scan_test.py, update_test.py, make_release.py (used by the build)
.github/workflows/build.yml tests on Windows; every push publishes the pre-release test-<branch>,
                            a tag v<APP_VERSION> publishes a release
```
