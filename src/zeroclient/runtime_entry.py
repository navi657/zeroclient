import sys
from pathlib import Path

APP_ROOT = Path(sys.executable).resolve().parent
if getattr(sys, "frozen", False):
    sys.argv[0] = str(APP_ROOT / "ZeroClient.exe")

try:
    import zeroclient.__main__ as entry

    entry.main()
except SystemExit:
    pass
except BaseException:
    # Сборка без консоли: трейсбек уходит в logs/runtime.log
    import traceback

    log_directory = APP_ROOT / "logs"
    log_directory.mkdir(exist_ok=True)
    with open(log_directory / "runtime.log", "a", encoding="utf-8") as log_file:
        log_file.write(traceback.format_exc() + "\n")
    raise
