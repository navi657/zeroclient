import base64
import json
import os
import posixpath
import re
import zipfile

from .paths import (
    get_mods_directory,
    get_project_target_dir,
    get_resource_packs_directory,
    get_shader_packs_directory,
    is_archive,
    list_archives,
)

MAX_META_SIZE = 1024 * 1024
MAX_ICON_SIZE = 256 * 1024
_ICON_MIME_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_VERSION_RE = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+)?)(?![\d.])")


def analyze_mod(file_path, filename):
    info = {
        "display_name": os.path.splitext(filename)[0],
        "versions": [],
        "mod_loader": None,
        "mod_id": None,
        "icon": None,
        "project_url": None,
    }

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            names = set(zf.namelist())
            if "fabric.mod.json" in names:
                info["mod_loader"] = "Fabric"
                try:
                    with zf.open("fabric.mod.json") as handle:
                        if zf.getinfo("fabric.mod.json").file_size <= MAX_META_SIZE:
                            data = json.load(handle)
                            info["display_name"] = data.get("name") or info["display_name"]
                            info["versions"] = (data.get("environment") or {}).get("versions", [])
                            info["mod_id"] = data.get("id")
                            info["icon"] = data.get("icon")
                            info["project_url"] = data.get("contact", {}).get(
                                "homepage"
                            ) or data.get("contact", {}).get("sources")
                except Exception:
                    pass
            elif "quilt.mod.json" in names:
                info["mod_loader"] = "Quilt"
            elif "META-INF/neoforge.mods.toml" in names:
                info["mod_loader"] = "NeoForge"
            elif "META-INF/mods.toml" in names or "META-INF/MANIFEST.MF" in names:
                info["mod_loader"] = "Forge"
            if "pack.mcmeta" in names and info["mod_loader"] is None:
                info["mod_loader"] = "Resourcepack"
    except Exception:
        pass

    return info


def guess_loader(info):
    return info.get("mod_loader") or "JAR"


def _icon_candidates(icon):
    if isinstance(icon, str):
        return [icon]
    if isinstance(icon, dict):

        def size_key(item):
            try:
                return int(item[0])
            except (TypeError, ValueError):
                return 0

        return [
            path
            for _, path in sorted(icon.items(), key=size_key, reverse=True)
            if isinstance(path, str)
        ]
    return []


def _discover_icon_candidates(names, mod_id=None):
    preferred = []
    mod_icon_path = f"assets/{mod_id}/icon.png".casefold() if mod_id else None
    for name in names:
        normalized = name.replace("\\", "/").casefold()
        extension = os.path.splitext(normalized)[1]
        if extension not in _ICON_MIME_TYPES:
            continue
        basename = posixpath.basename(normalized)
        stem = os.path.splitext(basename)[0]
        if normalized == "icon.png":
            priority = 0
        elif normalized == "logo.png":
            priority = 1
        elif mod_icon_path and normalized == mod_icon_path:
            priority = 2
        elif stem == "icon":
            priority = 3
        elif stem == "logo":
            priority = 4
        elif re.search(r"(?:^|[-_])(icon|logo)(?:[-_]|$)", stem):
            priority = 5
        else:
            continue
        preferred.append((priority, normalized, name))
    return [name for _, _, name in sorted(preferred)]


def _valid_image_data(data, extension):
    signatures = {
        ".gif": (b"GIF87a", b"GIF89a"),
        ".jpeg": (b"\xff\xd8\xff",),
        ".jpg": (b"\xff\xd8\xff",),
        ".png": (b"\x89PNG\r\n\x1a\n",),
        ".webp": (b"RIFF",),
    }
    if not any(data.startswith(signature) for signature in signatures[extension]):
        return False
    return extension != ".webp" or data[8:12] == b"WEBP"


def _read_archive_icon(archive_path, icon=None, fallback_names=(), discover=False, mod_id=None):
    candidates = _icon_candidates(icon) + list(fallback_names)
    if not candidates and not discover:
        return None

    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            archive_names = archive.namelist()
            name_lookup = {}
            for name in archive_names:
                name_lookup.setdefault(name.casefold(), name)
            if discover:
                candidates.extend(_discover_icon_candidates(archive_names, mod_id))
            for candidate in candidates:
                if not isinstance(candidate, str):
                    continue
                internal_path = posixpath.normpath(candidate.replace("\\", "/"))
                if internal_path in {".", ".."} or internal_path.startswith(("../", "/")):
                    continue
                extension = os.path.splitext(internal_path)[1].lower()
                mime_type = _ICON_MIME_TYPES.get(extension)
                if not mime_type:
                    continue
                archive_name = name_lookup.get(internal_path.casefold())
                if archive_name is None:
                    continue
                icon_info = archive.getinfo(archive_name)
                if not 0 < icon_info.file_size <= MAX_ICON_SIZE:
                    continue
                with archive.open(icon_info) as icon_file:
                    data = icon_file.read(MAX_ICON_SIZE + 1)
                if len(data) > MAX_ICON_SIZE or not _valid_image_data(data, extension):
                    continue
                encoded = base64.b64encode(data).decode("ascii")
                return f"data:{mime_type};base64,{encoded}"
    except (OSError, zipfile.BadZipFile):
        return None
    return None


def _normalize(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def mod_key_candidates(hit, project=None):
    keys = set()
    for value in (
        hit.get("slug"),
        (project or {}).get("slug"),
        hit.get("title"),
        (project or {}).get("title"),
    ):
        normalized = _normalize(value)
        if normalized:
            keys.add(normalized)
    return keys


def _strip_version_tokens(name):
    base = os.path.splitext(name)[0]
    tokens = re.split(r"[_\-.+ ]+", base)
    return {_normalize(token) for token in tokens if len(token) > 2}


def mark_installed(hits, versions_by_project, local_files=None):

    local_files = local_files if local_files is not None else scan_local_content()
    by_hash = local_files["hashes"]
    by_name = local_files["names"]

    for hit in hits:
        project_id = hit.get("project_id")
        versions = versions_by_project.get(project_id) or []
        installed = False
        installed_version = None

        for ver in versions:
            for file_info in ver.get("files") or []:
                hashes = file_info.get("hashes") or {}
                if hashes.get("sha1") in by_hash or hashes.get("sha512") in by_hash:
                    installed = True
                    break
            if installed:
                break

        if not installed:
            keys = mod_key_candidates(hit)
            for name in by_name:
                tokens = _strip_version_tokens(name)
                if keys & tokens:
                    installed = True
                    break

        hit["installed"] = installed
        hit["installed_version"] = installed_version
    return hits


_local_cache = {"stamp": None, "data": None}


def _content_stamp():
    stamp = []
    for directory in (
        get_mods_directory(),
        get_resource_packs_directory(),
        get_shader_packs_directory(),
    ):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            names = []
        stamp.append((directory, tuple(names)))
    return tuple(stamp)


def scan_local_content(force=False):
    stamp = _content_stamp()
    if not force and _local_cache["stamp"] == stamp and _local_cache["data"] is not None:
        return _local_cache["data"]

    names = set()
    hashes = set()
    for directory in (
        get_mods_directory(),
        get_resource_packs_directory(),
        get_shader_packs_directory(),
    ):
        for name, path, _size in list_archives(directory):
            names.add(name)
            names.add(name.lower())
            sidecar = path + ".sha1"
            if os.path.exists(sidecar):
                try:
                    with open(sidecar, "r", encoding="utf-8", errors="ignore") as handle:
                        for token in handle.read().split():
                            if len(token) in (40, 128):
                                hashes.add(token.lower())
                except OSError:
                    pass

    data = {"names": names, "hashes": hashes}
    _local_cache["stamp"] = stamp
    _local_cache["data"] = data
    return data


def remember_installed(version):
    data = _local_cache["data"]
    if data is None:
        return
    for file_info in version.get("files") or []:
        for value in (file_info.get("hashes") or {}).values():
            if value:
                data["hashes"].add(value.lower())
        if file_info.get("filename"):
            data["names"].add(file_info["filename"])
    _local_cache["stamp"] = None


def invalidate_local_cache():
    _local_cache["stamp"] = None
    _local_cache["data"] = None


def get_installed_mods():
    items = []
    for name, path, size in list_archives(get_mods_directory()):
        mod_info = analyze_mod(path, name)
        items.append(
            {
                "name": name,
                "path": path,
                "size": size,
                "mod_info": mod_info,
                "icon_data": _read_archive_icon(
                    path, mod_info.get("icon"), discover=True, mod_id=mod_info.get("mod_id")
                ),
            }
        )
    return items


def get_installed_resource_packs():
    return [
        {
            "name": name,
            "path": path,
            "size": size,
            "mod_info": {"mod_loader": "Resourcepack"},
            "icon_data": _read_archive_icon(path, fallback_names=("pack.png",)),
        }
        for name, path, size in list_archives(get_resource_packs_directory())
    ]


def get_installed_shader_packs():
    return [
        {
            "name": name,
            "path": path,
            "size": size,
            "mod_info": {"mod_loader": "Shader"},
            "icon_data": _read_archive_icon(path, fallback_names=("pack.png",)),
        }
        for name, path, size in list_archives(get_shader_packs_directory())
    ]


def installed_keys(project_type, local_files=None):
    directory = get_project_target_dir(project_type)
    try:
        return {name.lower() for name in os.listdir(directory) if is_archive(name)}
    except OSError:
        return set()


def is_installed(hit, versions=None, local_files=None):
    local_files = local_files if local_files is not None else scan_local_content()
    by_hash = local_files["hashes"]

    for ver in versions or []:
        for file_info in ver.get("files") or []:
            hashes = file_info.get("hashes") or {}
            if hashes.get("sha1") in by_hash or hashes.get("sha512") in by_hash:
                return True
            filename = (file_info.get("filename") or "").lower()
            if filename and filename in local_files["names"]:
                return True

    keys = mod_key_candidates(hit)
    for name in local_files["names"]:
        if keys & _strip_version_tokens(name):
            return True
    return False


def pick_file_for_loader(files, loader):
    primary = [f for f in files if f.get("primary")] or files
    loader_name = (loader or "").lower()
    if loader_name in {"fabric", "forge", "neoforge", "quilt"}:
        for file_info in primary:
            if loader_name in (file_info.get("filename") or "").lower():
                return file_info
    return primary[0]
