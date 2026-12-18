"""Entry point.

Keep the module level light: pdf2zh-next starts each translation in a spawned
subprocess that re-imports this file as ``__mp_main__``. Only the translator
patches run at import time; the web server starts under ``__main__``.
"""

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("PYTHONUTF8", "1")

# Portable install: the engine keeps layout models, fonts and its translation
# cache under the home directory (~/.cache/babeldoc, ~/.cache/pdf2zh_next,
# ~/.config/pdf2zh). Point home inside the program folder so deleting or moving
# the folder takes everything with it. Spawned workers inherit the setting.
if os.environ.get("PDF_TRANSLATOR_PORTABLE", "1") == "1":
    _home = APP_DIR.parent / "runtime" / "home"
    _home.mkdir(parents=True, exist_ok=True)
    for _name in ("USERPROFILE", "HOME"):  # the updater hands the real ones to the launcher
        os.environ.setdefault(f"PDF_TRANSLATOR_ORIG_{_name}", os.environ.get(_name, ""))
    os.environ["USERPROFILE"] = os.environ["HOME"] = str(_home)

# Started hidden by the launcher: there is no console to read, keep the output.
_console_log = os.environ.get("PDF_TRANSLATOR_CONSOLE_LOG")
if _console_log:
    try:
        Path(_console_log).parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(_console_log, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        pass

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import engine_patches  # noqa: E402

engine_patches.apply()

if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    from app_main import run

    run()
