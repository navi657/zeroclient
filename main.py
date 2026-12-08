import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
APP_ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent

if not FROZEN:
    _SRC = APP_ROOT / "src"
    if _SRC.is_dir() and str(_SRC) not in sys.path:
        sys.path.insert(0, str(_SRC))

from zeroclient.__main__ import main

if __name__ == "__main__":
    if not FROZEN:
        main()
    else:
        try:
            main()
        except Exception:
            import traceback

            log_directory = APP_ROOT / "logs"
            log_directory.mkdir(exist_ok=True)
            with open(log_directory / "runtime.log", "a", encoding="utf-8") as log_file:
                log_file.write(traceback.format_exc() + "\n")
            raise
