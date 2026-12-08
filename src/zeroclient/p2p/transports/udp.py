"""
Raw UDP P2P transport with hole punching.
"""

import asyncio
import logging
import socket
from typing import Optional, Tuple

from ..candidate import CandidatePair
from ..errors import TransportError
from ..protocol import P2PPacket

logger = logging.getLogger(__name__)


class RawUDPTransport:
    """Raw UDP transport for P2P communication with NAT hole punching."""

    def __init__(self, local_addr: Tuple[str, int], buffer_size: int = 65536):
        """
        Initialize UDP transport.

        Args:
            local_addr: (ip, port) to bind to
            buffer_size: UDP receive buffer size
        """
        self.local_addr = local_addr
        self.buffer_size = buffer_size
        self.remote_addr: Optional[Tuple[str, int]] = None
        self.socket: Optional[socket.socket] = None
        self._receive_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1024)
        self._raw_queue: asyncio.Queue[Tuple[bytes, tuple]] = asyncio.Queue(maxsize=1024)
        self._source_queues: dict[Tuple[str, int], asyncio.Queue[bytes]] = {}
        self._send_lock = asyncio.Lock()
        self._is_connected = False
        self._receive_task = None

    async def bind(self, *, start_receiver: bool = True):
        """Bind UDP socket to local address."""
        try:
            family = socket.AF_INET6 if ":" in self.local_addr[0] else socket.AF_INET
            self.socket = socket.socket(family, socket.SOCK_DGRAM)
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(self.local_addr)
            self.socket.setblocking(False)
            logger.info(f"UDP transport bound to {self.local_addr}")
            if start_receiver:
                self.start_receiving()

        except Exception as e:
            if self.socket:
                self.socket.close()
                self.socket = None
            raise TransportError(f"Failed to bind UDP socket: {e}")

    def start_receiving(self):
        if self.socket is None:
            raise TransportError("Socket not initialized")
        if self._receive_task is None or self._receive_task.done():
            self._receive_task = asyncio.create_task(self._receive_loop())

    async def connect(self, remote_addr: Tuple[str, int]):
        """
        Set up connection to remote address.

        Args:
            remote_addr: (ip, port) of remote peer
        """
        self.remote_addr = remote_addr
        self._is_connected = True
        logger.info(f"UDP transport connected to {remote_addr}")

    async def send(self, data: bytes) -> int:
        """
        Send data to remote peer.

        Args:
            data: Data to send

        Returns:
            Number of bytes sent

        Raises:
            TransportError: If not connected or send fails
        """
        if not self._is_connected or not self.remote_addr:
            raise TransportError("Transport not connected")

        async with self._send_lock:
            try:
                loop = asyncio.get_event_loop()
                bytes_sent = await loop.sock_sendto(self.socket, data, self.remote_addr)
                logger.debug(f"Sent {bytes_sent} bytes to {self.remote_addr}")
                return bytes_sent
            except Exception as e:
                raise TransportError(f"Send failed: {e}")

    async def recv(self, timeout: Optional[float] = None) -> bytes:
        """
        Receive data from remote peer.

        Args:
            timeout: Receive timeout in seconds

        Returns:
            Received data

        Raises:
            TransportError: If not connected or receive fails
        """
        if timeout is None:
            return await self._receive_queue.get()
        try:
            return await asyncio.wait_for(self._receive_queue.get(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"Receive timeout after {timeout}s") from exc

    def register(self, addr: Tuple[str, int]) -> asyncio.Queue[bytes]:
        """Create or return the queue dedicated to one remote source address."""
        key = (addr[0], addr[1])
        return self._source_queues.setdefault(key, asyncio.Queue(maxsize=256))

    async def recv_from(
        self,
        addr: Tuple[str, int],
        timeout: Optional[float] = None,
    ) -> bytes:
        """Receive a packet from one source without consuming another source's data."""
        queue = self.register(addr)
        if timeout is None:
            return await queue.get()
        try:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"Receive timeout after {timeout}s from {addr}") from exc

    async def send_raw(self, data: bytes, remote_addr: Tuple[str, int]) -> int:
        """
        Send raw UDP data to any address (for hole punching).

        Args:
            data: Data to send
            remote_addr: (ip, port)

        Returns:
            Number of bytes sent
        """
        if not self.socket:
            raise TransportError("Socket not initialized")

        async with self._send_lock:
            try:
                loop = asyncio.get_event_loop()
                bytes_sent = await loop.sock_sendto(self.socket, data, remote_addr)
                logger.debug(f"Sent {bytes_sent} raw bytes to {remote_addr}")
                return bytes_sent
            except Exception as e:
                raise TransportError(f"Raw send failed: {e}")

    async def recv_raw(self, timeout: Optional[float] = None) -> Tuple[bytes, Tuple[str, int]]:
        """
        Receive raw UDP data from any source.

        Args:
            timeout: Receive timeout in seconds

        Returns:
            (data, (ip, port))
        """
        if not self.socket:
            raise TransportError("Socket not initialized")

        if timeout is None:
            return await self._raw_queue.get()
        try:
            return await asyncio.wait_for(self._raw_queue.get(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"Receive timeout after {timeout}s") from exc

    async def close(self):
        """Close UDP transport."""
        self._is_connected = False

        if self._receive_task:
            self._receive_task.cancel()
            try:
                await self._receive_task
            except asyncio.CancelledError:
                pass

        if self.socket:
            self.socket.close()
            self.socket = None

        logger.info("UDP transport closed")

    @staticmethod
    def _enqueue(queue: asyncio.Queue, item):
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        queue.put_nowait(item)

    async def _receive_loop(self):
        """Background loop to receive incoming data."""
        try:
            while True:
                try:
                    loop = asyncio.get_event_loop()
                    data, addr = await asyncio.wait_for(
                        loop.sock_recvfrom(self.socket, self.buffer_size),
                        timeout=1.0,
                    )

                    source = (addr[0], addr[1])
                    self._enqueue(self._raw_queue, (data, source))
                    source_queue = self._source_queues.get(source)
                    if source_queue:
                        self._enqueue(source_queue, data)
                    if self._is_connected and self.remote_addr == source:
                        self._enqueue(self._receive_queue, data)

                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    logger.error(f"Receive loop error: {e}")
                    await asyncio.sleep(0.1)

        except asyncio.CancelledError:
            pass

    def get_local_addr(self) -> Tuple[str, int]:
        """Get actual local address (after bind)."""
        if self.socket:
            return self.socket.getsockname()[:2]
        return self.local_addr

    def __repr__(self) -> str:
        status = "CONNECTED" if self._is_connected else "BOUND" if self.socket else "CLOSED"
        return f"RawUDPTransport({self.local_addr}, status={status})"
