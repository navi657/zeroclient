import gzip
import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .config import USER_AGENT, cache_file, load_state, save_state

API_BASE = "https://api.modrinth.com/v2/"
CACHE_TTL = 600 
LONG_CACHE_TTL = 3600 
MAX_WORKERS = 12
EPOCH = time.time()

PROJECT_TYPES = {"mod", "resourcepack", "shader", "shaderpack", "datapack"}
TYPE_ALIASES = {"mods": "mod", "resourcepacks": "resourcepack", "shaders": "shader"}

_CACHE = {}
_CACHE_LOCK = threading.Lock()

def _decode(response, raw):
    encoding = (response.headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip":
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    return json.loads(raw.decode("utf-8"))


def _http_json(url, timeout=12, retries=2):
    last_error = None
    for attempt in range(retries + 1):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Encoding": "gzip",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.build_opener().open(request, timeout=timeout) as response:
                return _decode(response, response.read())
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(0.25 * (attempt + 1))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_error = exc
            if attempt >= retries:
                if isinstance(exc, (urllib.error.URLError, OSError)):
                    raise ConnectionError(
                        "Не удалось подключиться к Modrinth (api.modrinth.com). "
                        "Проверьте интернет, настройки VPN/прокси и доступность сервиса. "
                        f"Детали: {exc}"
                    ) from exc
                raise
    raise last_error


def _cache_get(key):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at and expires_at < time.time():
            _CACHE.pop(key, None)
            return None
        return value


def _cache_put(key, value, ttl):
    with _CACHE_LOCK:
        _CACHE[key] = ((time.time() + ttl) if ttl else None, value)


def modrinth_api_request(endpoint, params=None, ttl=LONG_CACHE_TTL):
    url = API_BASE + endpoint.lstrip("/")
    if params:
        url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"

    cached = _cache_get(url)
    if cached is not None:
        return cached

    payload = _http_json(url)
    _cache_put(url, payload, ttl)
    return payload


def parallel_map(func, items, workers=MAX_WORKERS):
    items = list(items)
    if not items:
        return []
    workers = max(1, min(workers, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(func, items))

def _normalize_type(project_type):
    project_type = TYPE_ALIASES.get(
        (project_type or "mod").lower(), (project_type or "mod").lower()
    )
    if project_type == "shaderpack":
        project_type = "shader"
    return project_type if project_type in PROJECT_TYPES else "mod"


def _search_facets(project_type, version, loader):
    facets = [[f"project_type:{_normalize_type(project_type)}"]]
    if version:
        facets.append([f"versions:{version}"])
    return facets


def search_modrinth_projects(
    query="", version="1.21.1", loader="Vanilla", limit=20, project_type="mod", index=None
):
    facets = _search_facets(project_type, version, loader)

    if not query and index is None:
        index = "downloads"

    payload = _search(query, version, facets, limit, index)
    if not payload.get("hits") and len(facets) > 1:

        payload = _search(query, None, facets[:1], limit, index)
    return payload.get("hits", [])


def _search(query, version, facets, limit, index):
    params = {
        "query": query,
        "limit": str(limit),
        "offset": "0",
        "index": index or "relevance",
        "facets": json.dumps(facets),
    }
    return modrinth_api_request("search", params, ttl=CACHE_TTL)

def is_version_compatible(ver, version, loader, project_type):
    """Подходит ли версия под текущий профиль (загрузчик + версия игры)."""
    game_versions = set(ver.get("game_versions") or [])
    loaders = {item.lower() for item in (ver.get("loaders") or [])}
    loader_name = (loader or "").lower()
    project_type = _normalize_type(project_type)

    if version and version not in game_versions:
        return False

    if project_type == "mod":
        if loader_name == "fabric":
            return bool({"fabric", "quilt"} & loaders)
        if loader_name == "forge":
            return "forge" in loaders
        if loader_name == "neoforge":
            return "neoforge" in loaders
        if loader_name in {"quilt"}:
            return "quilt" in loaders
    if project_type == "shader":
        return bool({"iris", "optifine", "canvas", "vanilla"} & loaders) or not loaders
    return True


def pick_best_version(versions, version="1.21.1", loader="Vanilla", project_type="mod"):
    if not versions:
        return None
    for ver in versions:
        if is_version_compatible(ver, version, loader, project_type):
            return ver
    return versions[0]


def get_project(project_id):
    return modrinth_api_request(f"project/{project_id}")


def get_modrinth_version(version_id):
    version_id = urllib.parse.quote(str(version_id), safe="")
    return modrinth_api_request(f"version/{version_id}")


def list_project_versions(project_id, version=None, loader=None, project_type="mod"):
    params = {}
    if version:
        params["game_versions"] = json.dumps([version])
    loader_name = (loader or "").lower()
    if _normalize_type(project_type) == "mod" and loader_name in {
        "fabric",
        "forge",
        "neoforge",
        "quilt",
    }:
        params["loaders"] = json.dumps([loader_name])
    return modrinth_api_request(f"project/{project_id}/version", params)


def fetch_versions_for_hits(hits, version, loader, project_type="mod"):

    def load(hit):
        project_id = hit.get("project_id") or hit.get("slug")
        if not project_id:
            return []
        return list_project_versions(project_id, version, loader, project_type)

    return parallel_map(load, hits, workers=10)


def get_best_modrinth_version(project_slug, version="1.21.1", loader="Vanilla", project_type="mod"):
    try:
        versions = list_project_versions(project_slug, version, loader, project_type)
        if not versions and version:
            versions = list_project_versions(project_slug, None, loader, project_type)
        return pick_best_version(versions, version, loader, project_type)
    except Exception:
        return None
