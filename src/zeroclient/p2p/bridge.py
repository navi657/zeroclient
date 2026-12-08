import asyncio
import errno
import logging
import struct
import threading
import time
import uuid
from typing import Callable, Dict, Optional

from zeroclient.p2p import P2PConnection
from zeroclient.p2p.mqtt_signaling import (
    MQTTClient,
    connect_public_broker,
    decode_signal_message,
    encode_signal_message,
    generate_room_code,
    normalize_room_code,
    room_topic,
)

logger = logging.getLogger(__name__)


DATA_PACKET = 1
ACK_PACKET = 2
REJECT_PACKET = 3
HEADER = struct.Struct("!BIB")
CHUNK_SIZE = 1200
MAX_TUNNEL_WINDOW = 64
MAX_PACKET_RETRIES = 10


class ReliableTunnel:
    def __init__(
        self,
        connection: P2PConnection,
        on_tcp_data: Callable[[bytes], None],
        on_error: Optional[Callable[[Exception], None]] = None,
    ):
        self.connection = connection
        self.on_tcp_data = on_tcp_data
        self.on_error = on_error
        self.loop = asyncio.get_running_loop()
        self.next_seq = 0
        self.receive_seq = 0
        self.pending: Dict[int, tuple[bytes, float, int]] = {}
        self.receive_buffer: Dict[int, bytes] = {}
        self.bytes_sent = 0
        self.bytes_received = 0
        self.closed = False
        self._window_available = asyncio.Event()
        self._window_available.set()
        self.receiver_task = asyncio.create_task(self._receive_loop())
        self.retransmit_task = asyncio.create_task(self._retransmit_loop())

    async def send(self, data: bytes):
        self.bytes_sent += len(data)
        for offset in range(0, len(data), CHUNK_SIZE):
            while len(self.pending) >= MAX_TUNNEL_WINDOW and not self.closed:
                self._window_available.clear()
                if len(self.pending) < MAX_TUNNEL_WINDOW:
                    self._window_available.set()
                    break
                await self._window_available.wait()
            if self.closed:
                raise ConnectionError("P2P tunnel is closed")
            chunk = data[offset : offset + CHUNK_SIZE]
            seq = self.next_seq
            self.next_seq = (self.next_seq + 1) & 0xFFFFFFFF
            frag_flag = 1 if offset + CHUNK_SIZE < len(data) else 0
            packet = HEADER.pack(DATA_PACKET, seq, frag_flag) + chunk
            self.pending[seq] = (packet, time.monotonic(), 0)
            try:
                await self.connection.send(packet)
            except Exception as exc:
                self._report_failure(exc)
                raise

    async def _receive_loop(self):
        while not self.closed:
            try:
                packet = await self.connection.recv(timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except ConnectionError as exc:
                self._report_failure(exc)
                return
            except Exception as exc:
                self._report_failure(exc)
                return
            if len(packet) < HEADER.size:
                continue
            packet_type, seq, frag_flag = HEADER.unpack(packet[: HEADER.size])
            payload = packet[HEADER.size :]
            if packet_type == ACK_PACKET:
                self.pending.pop(seq, None)
                self._window_available.set()
            elif packet_type == REJECT_PACKET:
                pending = self.pending.get(seq)
                if pending:
                    packet, _sent_at, retries = pending
                    self.pending[seq] = (packet, 0.0, retries)
            elif packet_type == DATA_PACKET:
                distance = (seq - self.receive_seq) & 0xFFFFFFFF
                if distance >= 0x80000000:
                    await self.connection.send(HEADER.pack(ACK_PACKET, seq, frag_flag))
                    continue
                if distance >= MAX_TUNNEL_WINDOW or (
                    len(self.receive_buffer) >= MAX_TUNNEL_WINDOW and seq != self.receive_seq
                ):
                    await self.connection.send(HEADER.pack(REJECT_PACKET, seq, frag_flag))
                    continue
                await self.connection.send(HEADER.pack(ACK_PACKET, seq, frag_flag))
                if seq not in self.receive_buffer:
                    self.receive_buffer[seq] = payload
                while self.receive_seq in self.receive_buffer:
                    chunk = self.receive_buffer.pop(self.receive_seq)
                    self.receive_seq = (self.receive_seq + 1) & 0xFFFFFFFF
                    self.bytes_received += len(chunk)
                    self.loop.call_soon_threadsafe(self.on_tcp_data, chunk)

    async def _retransmit_loop(self):
        while not self.closed:
            now = time.monotonic()
            for seq, (packet, sent_at, retries) in list(self.pending.items()):
                if now - sent_at >= 0.150:
                    if retries >= MAX_PACKET_RETRIES:
                        self._report_failure(
                            ConnectionError(f"P2P packet {seq} exceeded retry limit")
                        )
                        return
                    try:
                        await self.connection.send(packet)
                        if seq in self.pending:
                            self.pending[seq] = (packet, now, retries + 1)
                    except Exception as exc:
                        self._report_failure(exc)
                        return
            await asyncio.sleep(0.050)

    def _report_failure(self, error: Exception):
        if self.closed:
            return
        self.closed = True
        self._window_available.set()
        if self.on_error:
            self.loop.call_soon(self.on_error, error)

    async def close(self):
        self.closed = True
        self._window_available.set()
        for task in (self.receiver_task, self.retransmit_task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


class P2PManager:
    def __init__(self):
        self.role = None
        self.status = "Ожидание"
        self.state = "idle"
        self.invite_code = ""
        self.confirmation_code = ""
        self.ping_ms = None
        self.error = None
        self.lan_port = None
        self.local_tcp_port = None
        self.nat_type = "unknown"
        self._room_deadline = None
        self._lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="ZeroClient-P2P", daemon=True)
        self._thread.start()
        self.connection: Optional[P2PConnection] = None
        self.tunnel: Optional[ReliableTunnel] = None
        self.mqtt_client: Optional[MQTTClient] = None
        self._session_tasks: set[asyncio.Task] = set()
        self._tcp_server = None
        self._tcp_writer = None
        self._tcp_reader = None
        self._host_reader = None
        self._host_writer = None
        self._lan_socket = None

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro):
        if not self._loop.is_running():
            raise RuntimeError("P2P-поток не запущен")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=210)

    def snapshot(self):
        with self._lock:
            return {
                "role": self.role,
                "status": self.status,
                "state": self.state,
                "room_code": self.invite_code,
                "invite_code": self.invite_code,
                "confirmation_code": self.confirmation_code,
                "ping_ms": self.ping_ms,
                "rtt_ms": self.ping_ms,
                "nat_type": self.nat_type,
                "seconds_left": (
                    max(0, int(self._room_deadline - time.monotonic()))
                    if self._room_deadline is not None
                    else None
                ),
                "local_tcp_addr": (
                    f"127.0.0.1:{self.local_tcp_port}" if self.local_tcp_port is not None else None
                ),
                "bytes_in": self.tunnel.bytes_received if self.tunnel else 0,
                "bytes_out": self.tunnel.bytes_sent if self.tunnel else 0,
                "lan_port": self.lan_port,
                "error": self.error,
                "error_reason": self.error,
            }

    def set_status(self, status, error=None):
        with self._lock:
            self.status = status
            if status == "Ожидание":
                self.state = "idle"
            elif status.startswith("Ошибка"):
                self.state = "failed"
            elif status.startswith("Сбор"):
                self.state = "creating"
            elif status.startswith("Пробитие"):
                self.state = "punching"
            elif status.startswith("Подключено"):
                self.state = "connected"
            else:
                self.state = "waiting_peer"
            if error is not None:
                self.error = error
            elif status not in ("Ошибка", "FAILED"):
                self.error = None

    def start_host(self, lan_port: int) -> dict:
        if not 1 <= lan_port <= 65535:
            raise ValueError("Порт LAN мира должен быть от 1 до 65535")
        self.disconnect()
        self.role = "host"
        self.lan_port = lan_port
        self.set_status("Сбор кандидатов (STUN)...")
        return self._submit(self._start_host())

    async def _start_host(self):
        try:
            self.connection = P2PConnection(connection_timeout=180)
            await self.connection.gather_candidates()
            offer = await self.connection.create_offer()
            room_code = generate_room_code()
            self.mqtt_client, broker = await connect_public_broker()
            answer_topic = room_topic(room_code, "answer")
            await self.mqtt_client.subscribe(answer_topic)
            await self.mqtt_client.publish(
                room_topic(room_code, "offer"),
                encode_signal_message("offer", offer),
            )
            with self._lock:
                self.invite_code = room_code
                self._room_deadline = time.monotonic() + 180
            self.set_status(f"Комната создана; сигнализация через {broker.host}")
            self._spawn(self._wait_host_peer())
            return {"invite_code": room_code}
        except Exception:
            await self._clear_room_messages()
            await self._close_signaling()
            if self.connection:
                await self.connection.close()
                self.connection = None
            raise

    async def _wait_host_peer(self):
        try:
            answer = await self._wait_signal("answer", timeout=180)
            await self.connection.set_remote_answer(answer)
            self.set_status("Пробитие NAT (прямой UDP)...")
            await self.connection.wait_for_peer(timeout=180)
            await self._clear_room_messages()
            await self._close_signaling()
            await self._mark_connected()
            await self._start_host_proxy()
        except Exception as exc:
            self._fail(exc)
            await self._clear_room_messages()
            await self._close_signaling()
            await self._close_data_plane()

    def accept_invitation(self, code: str) -> dict:
        code = normalize_room_code(code)
        self.disconnect()
        self.role = "client"
        with self._lock:
            self.invite_code = code
            self._room_deadline = time.monotonic() + 180
        self.set_status("Сбор кандидатов (STUN)...")
        return self._submit(self._accept_invitation(code))

    async def _accept_invitation(self, code):
        try:
            self.connection = P2PConnection(connection_timeout=180)
            await self.connection.gather_candidates()
            self.connection.peer_id = uuid.uuid4().bytes
            self.mqtt_client, broker = await connect_public_broker()
            await self.mqtt_client.subscribe(room_topic(code, "offer"))
            self.set_status(f"Ожидание комнаты через {broker.host}")
            self._spawn(self._connect_client())
            return {"ok": True, "room_code": code}
        except Exception:
            await self._close_signaling()
            if self.connection:
                await self.connection.close()
                self.connection = None
            raise

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._session_tasks.add(task)
        task.add_done_callback(self._session_tasks.discard)
        return task

    async def _connect_client(self):
        try:
            offer = await self._wait_signal("offer", timeout=180)
            await self.connection.set_remote_offer(offer)
            answer = await self.connection.create_answer()
            answer_topic = room_topic(self.invite_code, "answer")
            await self.mqtt_client.publish(
                answer_topic,
                encode_signal_message("answer", answer),
            )
            self.set_status("Пробитие NAT (прямой UDP)...")
            await self.connection.connect()
            await self._close_signaling()
            await self._mark_connected()
            await self._start_client_proxy()
        except Exception as exc:
            self._fail(exc)
            await self._close_signaling()
            await self._close_data_plane()

    async def _wait_signal(self, kind: str, *, timeout: float) -> dict:
        if not self.mqtt_client:
            raise RuntimeError("Нет подключения к MQTT-сигнализации")
        topic = room_topic(self.invite_code, kind)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            payload = await self.mqtt_client.wait_message(
                topic,
                timeout=max(0.1, deadline - time.monotonic()),
            )
            try:
                message = decode_signal_message(payload, expected_kind=kind)
            except ValueError:
                continue
            if kind == "answer":
                await self.mqtt_client.publish(topic, b"", retain=True)
            return message
        raise asyncio.TimeoutError(f"Истекло время ожидания сообщения {kind}")

    async def _close_signaling(self):
        if self.mqtt_client:
            client, self.mqtt_client = self.mqtt_client, None
            await client.close()

    async def _close_data_plane(self):
        if self.tunnel:
            await self.tunnel.close()
            self.tunnel = None
        if self.connection:
            await self.connection.close()
            self.connection = None
        await self._close_tcp_server()
        for writer_attr in ("_tcp_writer", "_host_writer"):
            writer = getattr(self, writer_attr)
            if writer:
                writer.close()
                setattr(self, writer_attr, None)

    async def _clear_room_messages(self):
        if not self.mqtt_client or not self.invite_code:
            return
        for kind in ("offer", "answer"):
            try:
                await self.mqtt_client.publish(
                    room_topic(self.invite_code, kind),
                    b"",
                    retain=True,
                )
            except Exception:
                logger.warning("Unable to clear retained P2P %s message", kind, exc_info=True)

    async def _mark_connected(self):
        tcp_callback = self._tcp_push if self.role == "client" else self._tcp_pull_host
        self.tunnel = ReliableTunnel(self.connection, tcp_callback, self._fail)
        pair = getattr(self.connection, "selected_pair", None)
        if pair:
            elapsed = getattr(pair, "rtt", None)
            if isinstance(elapsed, (int, float)):
                self.ping_ms = max(1, round(elapsed * 1000))
        self.set_status(
            "Подключено (Direct P2P)"
            + (f", пинг: {self.ping_ms} мс" if self.ping_ms is not None else "")
        )

    def _tcp_push(self, data):
        if self._tcp_writer:
            self._tcp_writer.write(data)
            asyncio.create_task(self._tcp_writer.drain())

    async def _start_client_proxy(self):
        await self._close_tcp_server()
        bind_error = None
        for port in range(25565, 25576):
            try:
                self._tcp_server = await asyncio.start_server(
                    self._handle_minecraft_client,
                    "127.0.0.1",
                    port,
                )
                self.local_tcp_port = port
                return
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
                bind_error = exc
        raise OSError("Не удалось найти свободный localhost-порт 25565-25575") from bind_error

    async def _handle_minecraft_client(self, reader, writer):
        self._tcp_reader = reader
        self._tcp_writer = writer

        async def read_tcp():
            try:
                while not reader.at_eof():
                    data = await reader.read(16384)
                    if data and self.tunnel:
                        await self.tunnel.send(data)
            except (ConnectionError, asyncio.CancelledError):
                pass

        async def relay_until_closed():
            await read_tcp()
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

        asyncio.create_task(relay_until_closed())

    async def _start_host_proxy(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.lan_port)
        self._host_reader = reader
        self._host_writer = writer

        async def read_tcp():
            try:
                while not reader.at_eof():
                    data = await reader.read(16384)
                    if data and self.tunnel:
                        await self.tunnel.send(data)
            except (ConnectionError, asyncio.CancelledError):
                pass

        async def relay_until_closed():
            await read_tcp()
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

        asyncio.create_task(relay_until_closed())

    def _tcp_pull_host(self, data):
        if self._host_writer:
            self._host_writer.write(data)
            asyncio.create_task(self._host_writer.drain())

    def _fail(self, exc):
        message = str(exc)
        is_timeout = (
            isinstance(exc, (TimeoutError, asyncio.TimeoutError))
            or "timeout" in message.lower()
            or "timed out" in message.lower()
            or "direct p2p connection" in message.lower()
        )
        recommendation = (
            "Не удалось установить прямой UDP-маршрут. CGNAT, симметричный NAT "
            "или правила сети могут блокировать P2P. Попробуйте поменяться ролями "
            "или использовать другую сеть. Игровой трафик через ретранслятор не передаётся."
            if is_timeout
            else message
        )
        self.set_status(
            "Ошибка (прямой P2P недоступен)" if is_timeout else "Ошибка", recommendation
        )

    async def _close_tcp_server(self):
        if self._tcp_server:
            self._tcp_server.close()
            await self._tcp_server.wait_closed()
            self._tcp_server = None
        self.local_tcp_port = None

    async def _disconnect_async(self):
        current_task = asyncio.current_task()
        tasks = [task for task in self._session_tasks if task is not current_task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._session_tasks.clear()
        if self.role == "host":
            await self._clear_room_messages()
        await self._close_signaling()
        if self.tunnel:
            await self.tunnel.close()
            self.tunnel = None
        if self.connection:
            await self.connection.close()
            self.connection = None
        await self._close_tcp_server()
        if self._tcp_writer:
            self._tcp_writer.close()
            self._tcp_writer = None
        if self._host_writer:
            self._host_writer.close()
            self._host_writer = None

    def disconnect(self):
        try:
            if self._loop.is_running():
                future = asyncio.run_coroutine_threadsafe(self._disconnect_async(), self._loop)
                future.result(timeout=5)
        except Exception:
            pass
        with self._lock:
            self.role = None
            self.status = "Ожидание"
            self.invite_code = ""
            self.confirmation_code = ""
            self.ping_ms = None
            self.error = None
            self.lan_port = None
            self.local_tcp_port = None
            self._room_deadline = None

    def close(self):
        self.disconnect()
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=2)
