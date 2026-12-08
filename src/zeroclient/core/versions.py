"""Список версий Minecraft и другие запросы к сети (без блокировки GUI)."""

import re

from .config import load_state, save_state

VERSION_MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FALLBACK_VERSIONS = ["1.21.11", "1.21.1", "1.20.1", "1.19.2", "1.16.5", "1.12.2"]

_cached_versions = None
_cached_version_types = None


def _parse_manifest(manifest):
    version_types = {"release", "snapshot", "old_beta", "old_alpha"}
    return [
        item["id"]
        for item in manifest.get("versions", [])
        if item.get("type") in version_types and isinstance(item.get("id"), str)
    ]


def _parse_version_types(manifest):
    allowed_types = {"release", "snapshot", "old_beta", "old_alpha"}
    return {
        item["id"]: item["type"]
        for item in manifest.get("versions", [])
        if (item.get("type") in allowed_types and isinstance(item.get("id"), str))
    }


def _is_complete_version_cache(versions):
    return any(not re.fullmatch(r"\d+(?:\.\d+)+", version) for version in versions)


def _guess_version_type(version):
    if re.match(r"^a\d", version):
        return "old_alpha"
    if re.match(r"^b\d", version):
        return "old_beta"
    if re.match(r"^\d{2}w\d{2}", version) or re.match(r"^\d+\.\d+(?:\.\d+)?[-_]", version):
        return "snapshot"
    if re.fullmatch(r"\d+(?:\.\d+)+", version):
        return "release"
    return None


def _filter_versions(versions, version_types, show_snapshots, show_beta, show_alpha):
    if show_snapshots and show_beta and show_alpha:
        return list(versions)
    filtered = []
    for version in versions:
        version_type = version_types.get(version) or _guess_version_type(version)
        if version_type == "snapshot" and not show_snapshots:
            continue
        if version_type == "old_beta" and not show_beta:
            continue
        if version_type == "old_alpha" and not show_alpha:
            continue
        filtered.append(version)
    return filtered


def get_clean_version_list(cached_only=False, show_snapshots=True, show_beta=True, show_alpha=True):
    """Список всех типов версий из официального манифеста (кэш или сеть).

    `cached_only=True` не делает сетевых запросов — для мгновенного построения GUI.
    """
    global _cached_versions, _cached_version_types
    if not (_cached_versions and _is_complete_version_cache(_cached_versions)):
        saved = load_state()
        cached_versions = saved.get("versions") or []
        if cached_versions and _is_complete_version_cache(cached_versions):
            _cached_versions = cached_versions
            _cached_version_types = saved.get("version_types") or None

    if _cached_versions and _is_complete_version_cache(_cached_versions):
        if (
            _cached_version_types is not None
            or (show_snapshots and show_beta and show_alpha)
            or cached_only
        ):
            return _filter_versions(
                _cached_versions,
                _cached_version_types or {},
                show_snapshots,
                show_beta,
                show_alpha,
            )
    if cached_only:
        return _filter_versions(
            FALLBACK_VERSIONS,
            {},
            show_snapshots,
            show_beta,
            show_alpha,
        )

    try:
        from .modrinth import _http_json

        manifest = _http_json(VERSION_MANIFEST_URL, timeout=6)
        releases = _parse_manifest(manifest)
        if releases:
            _cached_version_types = _parse_version_types(manifest)
            _cached_versions = releases
            save_state(versions=releases, version_types=_cached_version_types)
            return _filter_versions(
                releases,
                _cached_version_types,
                show_snapshots,
                show_beta,
                show_alpha,
            )
    except Exception:
        pass

    if _cached_versions and _is_complete_version_cache(_cached_versions):
        return _filter_versions(
            _cached_versions,
            _cached_version_types or {},
            show_snapshots,
            show_beta,
            show_alpha,
        )

    _cached_versions = list(FALLBACK_VERSIONS)
    _cached_version_types = {version: "release" for version in _cached_versions}
    return _filter_versions(
        _cached_versions,
        _cached_version_types,
        show_snapshots,
        show_beta,
        show_alpha,
    )


def refresh_version_list():
    """Принудительно обновить список версий из официального манифеста."""
    global _cached_versions, _cached_version_types
    _cached_versions = None
    _cached_version_types = None
    save_state(versions=[], version_types={})
    return get_clean_version_list()
