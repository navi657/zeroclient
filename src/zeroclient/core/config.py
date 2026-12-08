import configparser
import configparser
import json
import os
import re
import shutil
import sys

APP_NAME = "ZeroClient"
APP_SLUG = "zeroclient"


def _install_root():

    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    project_root = os.path.dirname(package_root)
    if os.path.basename(package_root) != "src":
        return package_root
    if os.path.basename(project_root) == "src":
        return os.path.dirname(project_root)
    return project_root


APP_ROOT = _install_root()
CONFIG_DIR = os.environ.get("ZEROCLIENT_CONFIG_DIR") or APP_ROOT
DATA_DIR = os.environ.get("ZEROCLIENT_DATA_DIR") or APP_ROOT
CACHE_DIR = os.environ.get("ZEROCLIENT_CACHE_DIR") or os.path.join(APP_ROOT, "cache")
CONFIG_FILE = os.path.join(CONFIG_DIR, "launcher_config.ini")
DEFAULT_CONFIG_FILE = CONFIG_FILE
ACCOUNTS_FILE = os.path.join(CONFIG_DIR, "launcher_accounts.ini")
DEFAULT_ACCOUNTS_FILE = ACCOUNTS_FILE
DEFAULT_GAME_DIR = os.path.join(DATA_DIR, "game")
DEFAULT_JVM_ARGS = "-Xms4G -Xmx4G"
DEFAULT_VERSION = "1.21.1"
DEFAULT_LOADER = "Vanilla"
DEFAULT_SECONDARY_COLOR = "#78b6ff"
STATE_KEY = "launcher_cache"
USER_AGENT = "ZeroClient/1.1"


def resolve_user_file(filename, path, default_path):
    if os.path.exists(path) or os.path.abspath(path) != os.path.abspath(default_path):
        return path

    candidates = (
        os.path.join(os.getcwd(), filename),
        os.path.join(APP_ROOT, filename),
    )
    for legacy_path in candidates:
        if os.path.abspath(legacy_path) == os.path.abspath(path):
            continue
        if os.path.isfile(legacy_path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.copy2(legacy_path, path)
            return path
    return path


def normalize_secondary_color(value):
    if not isinstance(value, str) or re.fullmatch(r"#[0-9a-fA-F]{6}", value) is None:
        raise ValueError("Цвет должен быть в формате #RRGGBB")
    return value.lower()


def cache_file(name):
    """Путь к файлу кэша (кэш создаётся по требованию)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, name)


def load_saved_data():
    defaults = {
        "username": "",
        "version": DEFAULT_VERSION,
        "loader": DEFAULT_LOADER,
        "jvm_args": DEFAULT_JVM_ARGS,
        "fullscreen": False,
        "auto_copy_local_mods": True,
        "keep_launcher_open": False,
        "show_snapshots": True,
        "show_beta": True,
        "show_alpha": True,
        "game_directory": DEFAULT_GAME_DIR,
        "java_path": "",
        "secondary_color": DEFAULT_SECONDARY_COLOR,
    }
    config = _read_config()
    if not config.has_section("Launcher"):
        return defaults
    secondary_color = config.get("Launcher", "secondary_color", fallback=DEFAULT_SECONDARY_COLOR)
    try:
        secondary_color = normalize_secondary_color(secondary_color)
    except ValueError:
        secondary_color = DEFAULT_SECONDARY_COLOR
    legacy_show_test_versions = config.getboolean("Launcher", "show_test_versions", fallback=True)

    return {
        "username": config.get("Launcher", "last_username", fallback=""),
        "version": config.get("Launcher", "last_version", fallback=DEFAULT_VERSION),
        "loader": config.get("Launcher", "last_loader", fallback=DEFAULT_LOADER),
        "jvm_args": config.get("Launcher", "jvm_args", fallback=DEFAULT_JVM_ARGS),
        "fullscreen": config.getboolean("Launcher", "fullscreen", fallback=False),
        "auto_copy_local_mods": config.getboolean(
            "Launcher", "auto_copy_local_mods", fallback=True
        ),
        "keep_launcher_open": config.getboolean("Launcher", "keep_launcher_open", fallback=False),
        "show_snapshots": config.getboolean(
            "Launcher", "show_snapshots", fallback=legacy_show_test_versions
        ),
        "show_beta": config.getboolean("Launcher", "show_beta", fallback=legacy_show_test_versions),
        "show_alpha": config.getboolean(
            "Launcher", "show_alpha", fallback=legacy_show_test_versions
        ),
        "game_directory": config.get("Launcher", "game_directory", fallback=DEFAULT_GAME_DIR),
        "java_path": config.get("Launcher", "java_path", fallback=""),
        "secondary_color": secondary_color,
    }


def _read_config():
    config = configparser.ConfigParser()
    config_path = resolve_user_file(
        "launcher_config.ini",
        CONFIG_FILE,
        DEFAULT_CONFIG_FILE,
    )
    if os.path.exists(config_path):
        config.read(config_path, encoding="utf-8")
    return config


def _write_config(config):
    os.makedirs(os.path.dirname(os.path.abspath(CONFIG_FILE)), exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as configfile:
        config.write(configfile)


def save_data(
    username,
    version,
    loader,
    jvm_args=DEFAULT_JVM_ARGS,
    fullscreen=False,
    auto_copy_local_mods=True,
    keep_launcher_open=False,
    game_directory=None,
    java_path="",
    secondary_color=None,
    show_snapshots=None,
    show_beta=None,
    show_alpha=None,
):
    config = _read_config()
    if secondary_color is None:
        secondary_color = config.get(
            "Launcher", "secondary_color", fallback=DEFAULT_SECONDARY_COLOR
        )
        try:
            secondary_color = normalize_secondary_color(secondary_color)
        except ValueError:
            secondary_color = DEFAULT_SECONDARY_COLOR
    else:
        secondary_color = normalize_secondary_color(secondary_color)
    legacy_show_test_versions = config.getboolean("Launcher", "show_test_versions", fallback=True)
    if show_snapshots is None:
        show_snapshots = config.getboolean(
            "Launcher", "show_snapshots", fallback=legacy_show_test_versions
        )
    if show_beta is None:
        show_beta = config.getboolean("Launcher", "show_beta", fallback=legacy_show_test_versions)
    if show_alpha is None:
        show_alpha = config.getboolean("Launcher", "show_alpha", fallback=legacy_show_test_versions)
    config["Launcher"] = {
        "last_username": username,
        "last_version": version,
        "last_loader": loader,
        "jvm_args": jvm_args,
        "fullscreen": str(bool(fullscreen)),
        "auto_copy_local_mods": str(bool(auto_copy_local_mods)),
        "keep_launcher_open": str(bool(keep_launcher_open)),
        "show_snapshots": str(bool(show_snapshots)),
        "show_beta": str(bool(show_beta)),
        "show_alpha": str(bool(show_alpha)),
        "show_test_versions": str(bool(show_snapshots and show_beta and show_alpha)),
        "game_directory": game_directory or DEFAULT_GAME_DIR,
        "java_path": java_path or "",
        "secondary_color": secondary_color,
    }
    _write_config(config)


def _get_state(config=None):
    config = config or _read_config()
    return config[STATE_KEY] if config.has_section(STATE_KEY) else {}


def load_state():

    state = _get_state()
    installed = state.get("installed_ids", "")
    try:
        version_types = json.loads(state.get("version_types", "{}"))
    except (json.JSONDecodeError, TypeError):
        version_types = {}
    if not isinstance(version_types, dict):
        version_types = {}
    return {
        "installed_ids": {item for item in installed.split(",") if item},
        "versions": [v for v in state.get("versions", "").split(",") if v],
        "version_types": {
            version: version_type
            for version, version_type in version_types.items()
            if isinstance(version, str) and isinstance(version_type, str)
        },
    }


def save_state(installed_ids=None, versions=None, version_types=None):

    config = _read_config()
    if not config.has_section(STATE_KEY):
        config.add_section(STATE_KEY)
    if installed_ids is not None:
        config.set(STATE_KEY, "installed_ids", ",".join(sorted(i for i in installed_ids if i)))
    if versions is not None:
        config.set(STATE_KEY, "versions", ",".join(versions))
    if version_types is not None:
        config.set(
            STATE_KEY,
            "version_types",
            json.dumps(version_types, ensure_ascii=False, separators=(",", ":")),
        )
    try:
        _write_config(config)
    except OSError:
        pass
