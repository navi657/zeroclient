"""Список серверов Minecraft (servers.dat).

Файл `servers.dat` — NBT в формате Java: строки хранятся как big-endian
short-длина + UTF-8. Файл разбирается построчно, чтобы уже существующие
серверы (иконки, id, настройки) пережили запись, и затем пишется заново.
"""

import os
import shutil

DEFAULT_SERVERS = (("ECHOES OF THE WILD", "play.eotw.eu.cc"),)

_TAG_END = 0
_TAG_BYTE = 1
_TAG_SHORT = 2
_TAG_INT = 3
_TAG_LONG = 4
_TAG_FLOAT = 5
_TAG_DOUBLE = 6
_TAG_BYTE_ARRAY = 7
_TAG_STRING = 8
_TAG_LIST = 9
_TAG_COMPOUND = 10
_TAG_INT_ARRAY = 11
_TAG_LONG_ARRAY = 12

# В заголовке списка хранится тип элемента, как есть: Compound == 10.
_TAG_TYPE_COMPOUND = 10

# Предохранитель от бесконечного разбора мусора как NBT (испорченный файл)
_MAX_ITEMS = 10000


class ServersParseError(ValueError):
    """servers.dat повреждён или в неизвестном формате."""


def _read_ushort(data, pos):
    raw = data[pos : pos + 2]
    if len(raw) < 2:
        raise ServersParseError("Обрезанное число в servers.dat")
    return int.from_bytes(raw, "big", signed=False), pos + 2


def _read_int(data, pos):
    raw = data[pos : pos + 4]
    if len(raw) < 4:
        raise ServersParseError("Обрезанное число в servers.dat")
    return int.from_bytes(raw, "big", signed=True), pos + 4


def _read_string(data, pos):
    """Строка NBT: 2-байтовая длина + UTF-8."""
    length, pos = _read_ushort(data, pos)
    if pos + length > len(data):
        raise ServersParseError("Обрезанная строка в servers.dat")
    return data[pos : pos + length].decode("utf-8", errors="replace"), pos + length


def _read_list_header(data, pos):
    """Заголовок списка: <тип элемента> <количество int> → (тип, число, позиция)."""
    if pos >= len(data):
        raise ServersParseError("Обрезанный список в servers.dat")
    item_type = data[pos]
    count, pos = _read_int(data, pos + 1)
    if not 0 <= count <= _MAX_ITEMS:
        raise ServersParseError("Неправдоподобное количество элементов списка")
    return item_type, count, pos


def _skip_payload(data, pos, tag_type):
    """Позиция сразу за тегом (без имени). Незнакомые данные — ServersParseError."""
    if tag_type == _TAG_BYTE:
        return pos + 1
    if tag_type == _TAG_SHORT:
        return pos + 2
    if tag_type in (_TAG_INT, _TAG_FLOAT):
        return pos + 4
    if tag_type in (_TAG_LONG, _TAG_DOUBLE):
        return pos + 8
    if tag_type == _TAG_STRING:
        return _read_string(data, pos)[1]
    if tag_type == _TAG_BYTE_ARRAY:
        length, pos = _read_int(data, pos)
        return pos + length
    if tag_type == _TAG_INT_ARRAY:
        length, pos = _read_int(data, pos)
        return pos + length * 4
    if tag_type == _TAG_LONG_ARRAY:
        length, pos = _read_int(data, pos)
        return pos + length * 8
    if tag_type == _TAG_LIST:
        item_type, count, pos = _read_list_header(data, pos)
        for _ in range(count):
            pos = _skip_payload(data, pos, item_type)
        return pos
    if tag_type == _TAG_COMPOUND:
        while True:
            if pos >= len(data):
                raise ServersParseError("Незакрытый Compound в servers.dat")
            inner_type = data[pos]
            if inner_type == _TAG_END:
                return pos + 1
            pos = _read_string(data, pos + 1)[1]
            pos = _skip_payload(data, pos, inner_type)
    raise ServersParseError(f"Неизвестный тип NBT-тега: {tag_type}")


def _parse_entry(data, pos, with_type=True):
    """Одна запись сервера: Compound внутри списка (у элемента нет имени)."""
    if with_type:
        if data[pos] != _TAG_COMPOUND:
            raise ServersParseError(
                f"Элемент списка servers — не Compound: {pos} {data[pos:pos + 4]}"
            )
        pos += 1
    entry = {"_order": []}
    while True:
        if pos >= len(data):
            raise ServersParseError("Незакрытая запись сервера в servers.dat")
        tag_type = data[pos]
        if tag_type == _TAG_END:
            return entry, pos + 1
        key, pos = _read_string(data, pos + 1)
        if not entry["_order"] or entry["_order"][-1] != key:
            entry["_order"].append(key)
        if tag_type == _TAG_STRING:
            entry[key], pos = _read_string(data, pos)
        elif tag_type == _TAG_BYTE:
            entry[key] = bool(data[pos])
            pos += 1
        else:
            # Незнакомые поля (icon, hidden, acceptTextures…) храним байт в байт
            start = pos
            pos = _skip_payload(data, pos, tag_type)
            entry[key] = ("raw", tag_type, data[start:pos])


def _parse_servers(data):
    """Разбирает servers.dat: → (записи серверов, прочие байты после списка)."""
    if not data or data[0] != _TAG_COMPOUND:
        raise ServersParseError("Корень servers.dat — не Compound")
    pos = _read_string(data, 1)[1]  # имя корня, обычно пустое
    servers = []
    parsed_servers = False
    extra_start = None
    while pos < len(data) and data[pos] != _TAG_END:
        tag = pos
        tag_type = data[pos]
        key, pos = _read_string(data, pos + 1)
        if not parsed_servers and tag_type == _TAG_LIST and key == "servers":
            item_type, count, pos = _read_list_header(data, pos)
            if count and item_type != _TAG_TYPE_COMPOUND:
                raise ServersParseError(f"Список servers содержит не Compound: {item_type}")
            for _ in range(count):
                entry, pos = _parse_entry(data, pos, with_type=True)
                servers.append(entry)

            parsed_servers = True
            continue
        if extra_start is None:
            extra_start = tag
        pos = _skip_payload(data, pos, tag_type)
    if not parsed_servers:
        raise ServersParseError("В servers.dat нет списка servers")
    extra = data[extra_start:pos] if extra_start is not None else None
    return servers, extra


def parse_servers(data):
    """Список серверов из содержимого servers.dat."""
    return _parse_servers(data)[0]


def _write_string(value):
    raw = str(value).encode("utf-8")
    return len(raw).to_bytes(2, "big") + raw


def _serialize_servers(servers, extra=None):
    """Собирает servers.dat из списка серверов, сохраняя чужие поля записей."""
    body = bytearray(b"\x0a\x00\x00")  # корень: Compound с пустым именем
    body += b"\x09" + _write_string("servers") + bytes([_TAG_TYPE_COMPOUND])
    body += len(servers).to_bytes(4, "big", signed=True)

    def serialize_entry(entry):
        # У элемента списка нет имени: сразу тело Compound
        out = bytearray(b"\x0a")
        for key in entry.get("_order", []):
            value = entry.get(key)
            if isinstance(value, bool):
                out += b"\x01" + _write_string(key) + (b"\x01" if value else b"\x00")
            elif isinstance(value, tuple) and value and value[0] == "raw":
                out += bytes([value[1]]) + _write_string(key) + value[2]
            elif isinstance(value, int):
                out += b"\x03" + _write_string(key) + value.to_bytes(4, "big", signed=True)
            elif value is not None:
                out += b"\x08" + _write_string(key) + _write_string(value)
        out += b"\x00"
        return out

    for entry in servers:
        body += serialize_entry(entry)
    if extra:
        body += extra
    body += b"\x00"
    return bytes(body)


def _entry_ip(entry):
    """Адрес сервера из разобранной записи (ip бывает строкой или raw-байтами)."""
    value = entry.get("ip")
    if isinstance(value, tuple) and len(value) == 3 and value[0] == "raw":
        payload = value[2]
        if value[1] == _TAG_STRING and len(payload) >= 2:
            length = int.from_bytes(payload[:2], "big")
            return payload[2 : 2 + length].decode("utf-8", errors="replace")
        return ""
    if value is None or isinstance(value, bool):
        return ""
    return str(value)


def ensure_servers_file(path, servers=DEFAULT_SERVERS):
    """Добавляет серверы в servers.dat, не дублируя уже существующие адреса."""
    entries = []
    extra = None
    if os.path.isfile(path):
        try:
            with open(path, "rb") as handle:
                entries, extra = _parse_servers(handle.read())
        except (OSError, ServersParseError):
            entries, extra = [], None

    known = {_entry_ip(entry).strip().lower() for entry in entries}
    added = 0
    for name, ip in servers:
        if ip.strip().lower() in known:
            continue
        entries.append({"_order": ["name", "ip"], "name": name, "ip": ip})
        known.add(ip.strip().lower())
        added += 1

    if not added and entries:
        return 0

    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    backup = path + "_old"
    if os.path.isfile(path) and not os.path.isfile(backup):
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass

    temp_path = path + ".tmp"
    try:
        with open(temp_path, "wb") as handle:
            handle.write(_serialize_servers(entries, extra))
        os.replace(temp_path, path)
    except OSError:
        # Файл занят игрой — список допишется при следующем запуске
        try:
            os.remove(temp_path)
        except OSError:
            pass
        return 0
    return added


def add_default_servers(game_directory, servers=DEFAULT_SERVERS):
    """Прописывает серверы в рабочую директорию игры и соседние .minecraft* папки."""
    launcher_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    total = ensure_servers_file(os.path.join(game_directory, "servers.dat"), servers)
    try:
        for entry in os.listdir(launcher_root):
            if not entry.startswith(".minecraft"):
                continue
            other_root = os.path.join(launcher_root, entry)
            if not os.path.isdir(other_root):
                continue
            if os.path.abspath(other_root) == os.path.abspath(game_directory):
                continue
            total += ensure_servers_file(os.path.join(other_root, "servers.dat"), servers)
    except OSError:
        pass
    return total
