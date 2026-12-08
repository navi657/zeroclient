import json
import os
import threading
import uuid

from .config import DATA_DIR, load_saved_data, resolve_user_file, save_data

INSTANCE_FILE = os.path.join(DATA_DIR, "launcher_instances.json")
DEFAULT_INSTANCE_FILE = INSTANCE_FILE
SUPPORTED_LOADERS = {"Vanilla", "Fabric", "Forge"}
_LOCK = threading.Lock()


def _write_registry(registry):
    path = os.path.abspath(INSTANCE_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary_path = f"{path}.tmp"
    with open(temporary_path, "w", encoding="utf-8") as handle:
        json.dump(registry, handle, ensure_ascii=False, indent=2)
    os.replace(temporary_path, path)


def _initial_registry():
    saved = load_saved_data()
    registry = {
        "active_id": "default",
        "instances": [
            {
                "id": "default",
                "name": "Основной",
                "game_directory": os.path.abspath(saved["game_directory"]),
                "version": saved["version"],
                "loader": saved["loader"],
            }
        ],
    }
    _write_registry(registry)
    return registry


def _read_registry():
    registry_path = resolve_user_file(
        "launcher_instances.json",
        INSTANCE_FILE,
        DEFAULT_INSTANCE_FILE,
    )
    if not os.path.exists(registry_path):
        return _initial_registry()
    try:
        with open(registry_path, "r", encoding="utf-8") as handle:
            registry = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Не удалось прочитать список инстансов: {exc}") from exc
    instances = registry.get("instances")
    if not isinstance(instances, list) or not instances:
        raise RuntimeError("Список инстансов пуст или повреждён")
    active_id = registry.get("active_id")
    if not any(item.get("id") == active_id for item in instances):
        raise RuntimeError("Активный инстанс не найден в списке")
    return registry


def get_instance_state():
    with _LOCK:
        registry = _read_registry()
        instances = [dict(instance) for instance in registry["instances"]]
        active = next(item for item in instances if item["id"] == registry["active_id"])
    return {"instances": instances, "active_instance": active}


def _save_active_settings(instance):
    saved = load_saved_data()
    save_data(
        saved["username"],
        instance["version"],
        instance["loader"],
        jvm_args=saved["jvm_args"],
        fullscreen=saved["fullscreen"],
        auto_copy_local_mods=saved["auto_copy_local_mods"],
        keep_launcher_open=saved["keep_launcher_open"],
        game_directory=instance["game_directory"],
        java_path=saved["java_path"],
        secondary_color=saved["secondary_color"],
    )


def activate_instance(instance_id):
    with _LOCK:
        registry = _read_registry()
        instance = next(
            (item for item in registry["instances"] if item.get("id") == instance_id),
            None,
        )
        if instance is None:
            raise ValueError("Инстанс не найден")
        registry["active_id"] = instance["id"]
        _write_registry(registry)
        active = dict(instance)
        _save_active_settings(active)
    return get_instance_state()


def create_instance(name, version, loader):
    name = str(name).strip()
    if not name or len(name) > 32:
        raise ValueError("Название инстанса должно содержать от 1 до 32 символов")
    if loader not in SUPPORTED_LOADERS:
        raise ValueError("Неизвестный загрузчик")
    with _LOCK:
        registry = _read_registry()
        if any(item["name"].casefold() == name.casefold() for item in registry["instances"]):
            raise ValueError("Инстанс с таким названием уже существует")
        instance_id = uuid.uuid4().hex
        directory = os.path.join(
            os.path.dirname(os.path.abspath(INSTANCE_FILE)), "instances", instance_id
        )
        instance = {
            "id": instance_id,
            "name": name,
            "game_directory": os.path.abspath(directory),
            "version": str(version).strip(),
            "loader": loader,
        }
        registry["instances"].append(instance)
        registry["active_id"] = instance_id
        _write_registry(registry)
        _save_active_settings(instance)
    return get_instance_state()


def update_active_instance(version, loader, game_directory):
    if loader not in SUPPORTED_LOADERS:
        raise ValueError("Неизвестный загрузчик")
    if not str(version).strip():
        raise ValueError("Выберите версию Minecraft")
    with _LOCK:
        registry = _read_registry()
        instance = next(
            item for item in registry["instances"] if item["id"] == registry["active_id"]
        )
        instance["version"] = str(version).strip()
        instance["loader"] = loader
        instance["game_directory"] = os.path.abspath(game_directory)
        _write_registry(registry)
        return dict(instance)
