Comfy Cleaner 1.3.0
===================
Finds leftover ComfyUI / Comfy Desktop files and lets you review them before deleting
(to the Recycle Bin by default). Light, dark or "follow Windows" theme: top-right of the window.

Ticked by default:   temp/preview images, the desktop app window's cache
Optional (unticked): installer download cache, logs, uv package cache, input folder, output folder
Never touched:       models (checkpoints, diffusion models, VAE, text encoders, LoRAs, ...),
                     custom_nodes, the ComfyUI Python environment, saved workflows/settings,
                     and anything reached through a link/junction.

In the Comfy Cleaner folder
  Comfy Cleaner (shortcut)   start the app
  Start Comfy Cleaner.bat    also starts the app - use this if the shortcut ever won't open
  Create shortcuts.bat       makes the folder shortcut + a desktop shortcut (e.g. on a new PC)
  Uninstall.bat              deletes this folder and its desktop shortcut
  settings.ini               your settings (theme, extra ComfyUI folders) - travel with the folder

Moving / copying to another PC
  Copy the whole folder anywhere. The first time you start it from the new location the app
  re-points its shortcut(s) at the new place. On another PC, run "Create shortcuts.bat" if you
  want a desktop shortcut there too (or use More > Create desktop shortcut inside the app).

Updates (More > Check for updates...)
  Asks the app's GitHub page whether there's a newer version and shows what's new. "Update and
  restart" downloads it, checks it, closes the app, swaps in the new files and starts it again.
  - Only the app\ folder is replaced. Python, the libraries and settings.ini aren't touched.
  - The version you had is kept (app.previous): "Go back to the previous version" swaps back.
  - Stable releases or Test builds (newer, for trying changes before they're released).
  - It only connects when you check, or at start-up if you turn that on (off by default).
    "Never connect to the internet" turns it off completely.
  - Safety: only GitHub, over HTTPS; only this app's repository (fixed in the app); the download
    must match the release's checksum and may only contain the app's own files, or nothing changes.
  - If a new version needs different libraries, it says so: run the full setup again instead
    and pick this same folder.
