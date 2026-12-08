"""Small asyncio MQTT 3.1.1 client for P2P room signaling."""

import asyncio
import hashlib
import json
import secrets
import ssl
import struct
import time
from dataclasses import dataclass
from typing import Optional

MAX_SIGNAL_SIZE = 4096
MAX_MQTT_PACKET_SIZE = 8192
ROOM_CODE_LENGTH = 6
ROOM_TTL_SECONDS = 180


@dataclass(frozen=True)
class MQTTBroker:
    host: str
    port: int = 8883
    use_tls: bool = True


PUBLIC_BROKERS = (
    MQTTBroker("broker.hivemq.com"),
    MQTTBroker("test.mosquitto.org"),
    MQTTBroker("broker.emqx.io"),
)


class MQTTError(ConnectionError):
    """MQTT protocol or broker error."""


def normalize_room_code(code: str) -> str:
    if not isinstance(code, str):
        raise ValueError("Код комнаты должен содержать шесть цифр")
    digits = code.strip().replace("-", "").replace(" ", "")
    if len(digits) != ROOM_CODE_LENGTH or not digits.isascii() or not digits.isdigit():
        raise ValueError("Введите код комнаты в формате 000-000")
    return f"{digits[:3]}-{digits[3:]}"


def generate_room_code() -> str:
    excluded = {
        "000000",
        "111111",
        "222222",
        "333333",
        "444444",
        "555555",
        "666666",
        "777777",
        "888888",
        "999999",
        "123456",
        "654321",
    }
    while True:
        digits = f"{secrets.randbelow(1_000_000):06d}"
        if digits not in excluded:
            return f"{digits[:3]}-{digits[3:]}"


def room_topic(code: str, kind: str) -> str:
    if kind not in {"offer", "answer"}:
        raise ValueError("Неизвестный тип сообщения P2P")
    normalized = normalize_room_code(code)
    room_hash = hashlib.sha256(("zc_salt_" + normalized).encode("ascii")).hexdigest()[:24]
    return f"zeroclient/p2p/v1/{room_hash}/{kind}"


def encode_signal_message(kind: str, payload: dict, *, timestamp: Optional[int] = None) -> bytes:
    if kind not in {"offer", "answer"} or not isinstance(payload, dict):
        raise ValueError("Неверный формат сообщения P2P")
    message = {
        "v": 1,
        "ts": int(time.time()) if timestamp is None else int(timestamp),
        "kind": kind,
        "payload": payload,
    }
    encoded = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if len(encoded) > MAX_SIGNAL_SIZE:
        raise ValueError("Сообщение P2P превышает допустимый размер")
    return encoded


def decode_signal_message(
    payload: bytes,
    *,
    expected_kind: str,
    now: Optional[int] = None,
) -> dict:
    if len(payload) > MAX_SIGNAL_SIZE:
        raise ValueError("Сообщение P2P превышает допустимый размер")
    try:
        message = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Получено повреждённое сообщение P2P") from exc
    if not isinstance(message, dict) or type(message.get("v")) is not int or message["v"] != 1:
        raise ValueError("Неподдерживаемая версия сообщения P2P")
    if message.get("kind") != expected_kind or not isinstance(message.get("payload"), dict):
        raise ValueError("Тип сообщения P2P не совпадает с ожиданием")
    timestamp = message.get("ts")
    if type(timestamp) is not int:
        raise ValueError("В сообщении P2P отсутствует время создания")
    current_time = int(time.time()) if now is None else now
    if abs(current_time - timestamp) > ROOM_TTL_SECONDS:
        raise ValueError("Срок действия кода комнаты истёк")
    return message["payload"]


def _mqtt_string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    if len(encoded) > 65535:
        raise ValueError("Строка MQTT слишком длинная")
    return struct.pack("!H", len(encoded)) + encoded


def _remaining_length(value: int) -> bytes:
    if not 0 <= value <= 268_435_455:
        raise ValueError("Некорректный размер пакета MQTT")
    encoded = bytearray()
    while True:
        digit = value % 128
        value //= 128
        if value:
            digit |= 0x80
        encoded.append(digit)
        if not value:
            return bytes(encoded)


def _mqtt_packet(header: int, body: bytes) -> bytes:
    return bytes((header,)) + _remaining_length(len(body)) + body


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = (await reader.readexactly(1))[0]
    remaining = 0
    multiplier = 1
    for _ in range(4):
        digit = (await reader.readexactly(1))[0]
        remaining += (digit & 0x7F) * multiplier
        if not digit & 0x80:
            break
        multiplier *= 128
    else:
        raise MQTTError("Некорректная длина пакета MQTT")
    if remaining > MAX_MQTT_PACKET_SIZE:
        raise MQTTError("Пакет MQTT превышает допустимый размер")
    return header, await reader.readexactly(remaining)


class MQTTClient:
    """A minimal MQTT client supporting retained QoS 0 room messages."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        keepalive: int = 30,
    ):
        self.reader = reader
        self.writer = writer
        self.keepalive = keepalive
        self._write_lock = asyncio.Lock()
        self._packet_id = 0
        self._acks: dict[int, asyncio.Future[bytes]] = {}
        self._messages: dict[str, asyncio.Queue[bytes]] = {}
        self._ping_response = asyncio.Event()
        self._reader_error: Optional[BaseException] = None
        self._closed = False
        self._reader_task = asyncio.create_task(self._reader_loop())
        self._keepalive_task = asyncio.create_task(self._keepalive_loop())

    @classmethod
    async def open(
        cls,
        broker: MQTTBroker,
        *,
        timeout: float = 2.0,
    ) -> "MQTTClient":
        context = ssl.create_default_context() if broker.use_tls else None
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    broker.host,
                    broker.port,
                    ssl=context,
                    server_hostname=broker.host if context else None,
                ),
                timeout=timeout,
            )
            client_id = "zc-" + secrets.token_hex(8)
            body = (
                _mqtt_string("MQTT")
                + bytes((4, 0x02))
                + struct.pack("!H", 30)
                + _mqtt_string(client_id)
            )
            writer.write(_mqtt_packet(0x10, body))
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            header, response = await asyncio.wait_for(_read_packet(reader), timeout=timeout)
            if header >> 4 != 2 or len(response) != 2 or response[1] != 0:
                raise MQTTError("Публичный MQTT-брокер отклонил подключение")
            return cls(reader, writer)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, MQTTError):
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
            raise

    async def _write(self, packet: bytes):
        if self._closed or self.writer.is_closing():
            raise MQTTError("Соединение с MQTT-брокером закрыто")
        async with self._write_lock:
            self.writer.write(packet)
            await self.writer.drain()

    def _next_packet_id(self) -> int:
        self._packet_id = self._packet_id % 65535 + 1
        while self._packet_id in self._acks:
            self._packet_id = self._packet_id % 65535 + 1
        return self._packet_id

    async def subscribe(self, topic: str):
        self._messages.setdefault(topic, asyncio.Queue(maxsize=8))
        packet_id = self._next_packet_id()
        future = asyncio.get_running_loop().create_future()
        self._acks[packet_id] = future
        body = struct.pack("!H", packet_id) + _mqtt_string(topic) + b"\x00"
        try:
            await self._write(_mqtt_packet(0x82, body))
            response = await asyncio.wait_for(future, timeout=5)
        finally:
            self._acks.pop(packet_id, None)
        if len(response) < 3 or response[2] == 0x80:
            raise MQTTError("MQTT-брокер не принял подписку")

    async def publish(self, topic: str, payload: bytes, *, retain: bool = True):
        if len(payload) > MAX_SIGNAL_SIZE:
            raise ValueError("Сообщение P2P превышает допустимый размер")
        body = _mqtt_string(topic) + payload
        await self._write(_mqtt_packet(0x30 | int(retain), body))

    async def wait_message(self, topic: str, *, timeout: float) -> bytes:
        queue = self._messages.setdefault(topic, asyncio.Queue(maxsize=8))
        get_task = asyncio.create_task(queue.get())
        try:
            done, _ = await asyncio.wait(
                (get_task, self._reader_task, self._keepalive_task),
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if get_task in done:
                return get_task.result()
            if self._reader_task in done or self._keepalive_task in done:
                if self._reader_error:
                    raise MQTTError("Соединение с MQTT-брокером потеряно") from self._reader_error
                raise MQTTError("Соединение с MQTT-брокером закрыто")
            raise asyncio.TimeoutError
        finally:
            if not get_task.done():
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)

    async def _reader_loop(self):
        try:
            while not self._closed:
                header, body = await _read_packet(self.reader)
                packet_type = header >> 4
                if packet_type == 3:
                    await self._handle_publish(header, body)
                elif packet_type in (4, 9):
                    if len(body) >= 2:
                        packet_id = struct.unpack("!H", body[:2])[0]
                        future = self._acks.get(packet_id)
                        if future and not future.done():
                            future.set_result(body)
                elif packet_type == 13:
                    self._ping_response.set()
                elif packet_type == 14:
                    return
        except asyncio.CancelledError:
            raise
        except (
            OSError,
            asyncio.IncompleteReadError,
            MQTTError,
            UnicodeDecodeError,
            struct.error,
        ) as exc:
            self._reader_error = exc
            for future in self._acks.values():
                if not future.done():
                    future.set_exception(MQTTError("Соединение с MQTT-брокером потеряно"))

    async def _handle_publish(self, header: int, body: bytes):
        if len(body) < 2:
            raise MQTTError("Получен повреждённый PUBLISH MQTT")
        topic_length = struct.unpack("!H", body[:2])[0]
        if 2 + topic_length > len(body):
            raise MQTTError("Получен повреждённый топик MQTT")
        try:
            topic = body[2 : 2 + topic_length].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MQTTError("Получен некорректный UTF-8 топик MQTT") from exc
        qos = (header >> 1) & 0x03
        offset = 2 + topic_length
        packet_id = None
        if qos:
            if qos != 1 or offset + 2 > len(body):
                raise MQTTError("Неподдерживаемый QoS MQTT")
            packet_id = struct.unpack("!H", body[offset : offset + 2])[0]
            offset += 2
        payload = body[offset:]
        if len(payload) > MAX_SIGNAL_SIZE:
            raise MQTTError("Сообщение P2P превышает допустимый размер")
        queue = self._messages.setdefault(topic, asyncio.Queue(maxsize=8))
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)
        if packet_id is not None:
            await self._write(_mqtt_packet(0x40, struct.pack("!H", packet_id)))

    async def _keepalive_loop(self):
        try:
            while not self._closed:
                await asyncio.sleep(self.keepalive / 2)
                self._ping_response.clear()
                await self._write(_mqtt_packet(0xC0, b""))
                await asyncio.wait_for(self._ping_response.wait(), timeout=6)
        except asyncio.CancelledError:
            raise
        except (OSError, asyncio.TimeoutError, MQTTError) as exc:
            self._reader_error = exc

    async def close(self):
        if self._closed:
            return
        self._closed = True
        if not self.writer.is_closing():
            try:
                self.writer.write(_mqtt_packet(0xE0, b""))
                await self.writer.drain()
            except OSError:
                pass
        for task in (self._keepalive_task, self._reader_task):
            task.cancel()
        await asyncio.gather(self._keepalive_task, self._reader_task, return_exceptions=True)
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except OSError:
            pass


async def connect_public_broker(
    brokers: tuple[MQTTBroker, ...] = PUBLIC_BROKERS,
    *,
    timeout: float = 2.0,
) -> tuple[MQTTClient, MQTTBroker]:
    errors = []
    for broker in brokers:
        try:
            return await MQTTClient.open(broker, timeout=timeout), broker
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, MQTTError) as exc:
            errors.append(f"{broker.host}: {exc}")
    detail = "; ".join(errors)
    raise MQTTError(f"Не удалось подключиться к публичным MQTT-брокерам: {detail}")
