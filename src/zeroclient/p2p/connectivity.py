"""
Connectivity checks between candidate pairs.
"""

import asyncio
import logging
import time
from typing import Callable, Optional

from .candidate import CandidatePair
from .errors import ConnectivityError
from .protocol import P2PPacket, PacketType

logger = logging.getLogger(__name__)


class ConnectivityChecker:
    """Performs connectivity checks between candidate pairs."""

    def __init__(self, session_id: bytes, peer_id: bytes, secret: bytes):
        """
        Initialize connectivity checker.

        Args:
            session_id: 16-byte session ID
            peer_id: 16-byte peer ID
            secret: Shared secret for HMAC
        """
        self.session_id = session_id
        self.peer_id = peer_id
        self.secret = secret
        self.timeout = 2.0
        self.max_retries = 3
        self._sequence = 0
        self._pending_checks = {}
        self._lock = asyncio.Lock()

    async def check_pair(
        self,
        pair: CandidatePair,
        send_callback: Callable,
        recv_callback: Callable,
    ) -> bool:
        """
        Check connectivity of a candidate pair.

        Args:
            pair: Candidate pair to check
            send_callback: Async callback(local_addr, remote_addr, packet_bytes) to send packet
            recv_callback: Async callback(timeout) -> packet_bytes to receive response

        Returns:
            True if connectivity check succeeds
        """
        for attempt in range(self.max_retries):
            try:
                # Get sequence number
                async with self._lock:
                    self._sequence += 1
                    sequence = self._sequence

                # Build check packet
                packet = P2PPacket(
                    packet_type=PacketType.CONNECTIVITY_CHECK,
                    session_id=self.session_id,
                    peer_id=self.peer_id,
                    sequence=sequence,
                )
                packet_bytes = packet.serialize(self.secret)

                # Send check
                await send_callback(
                    (pair.local.ip, pair.local.port),
                    (pair.remote.ip, pair.remote.port),
                    packet_bytes,
                )

                # Wait for response with timeout
                start_time = time.time()
                try:
                    response_bytes = await asyncio.wait_for(
                        recv_callback(self.timeout),
                        timeout=self.timeout,
                    )

                    rtt = (time.time() - start_time) * 1000  # ms

                    # Verify response
                    try:
                        response = P2PPacket.deserialize(response_bytes, self.secret)
                        if response.packet_type == PacketType.CONNECTIVITY_RESPONSE:
                            pair.update_success(rtt)
                            logger.debug(f"Connectivity check SUCCESS: {pair}, RTT={rtt:.1f}ms")
                            return True
                    except Exception as e:
                        logger.debug(f"Failed to verify response: {e}")
                        continue

                except asyncio.TimeoutError:
                    pair.update_failure()
                    logger.debug(
                        f"Connectivity check TIMEOUT: {pair}, attempt {attempt + 1}/{self.max_retries}"
                    )

            except Exception as e:
                logger.error(f"Connectivity check error: {e}")
                pair.update_failure()

        return False

    async def send_response(
        self,
        session_id: bytes,
        peer_id: bytes,
        sequence: int,
        send_callback: Callable,
        local_addr: tuple,
        remote_addr: tuple,
    ):
        """
        Send connectivity check response.

        Args:
            session_id: Originating session ID
            peer_id: Originating peer ID
            sequence: Original packet sequence
            send_callback: Async callback to send packet
            local_addr: Local address (ip, port)
            remote_addr: Remote address (ip, port)
        """
        try:
            packet = P2PPacket(
                packet_type=PacketType.CONNECTIVITY_RESPONSE,
                session_id=session_id,
                peer_id=peer_id,
                sequence=sequence,
            )
            packet_bytes = packet.serialize(self.secret)
            await send_callback(local_addr, remote_addr, packet_bytes)
            logger.debug(f"Sent connectivity response to {remote_addr}")
        except Exception as e:
            logger.error(f"Failed to send connectivity response: {e}")

    async def handle_incoming_packet(
        self,
        packet_bytes: bytes,
        from_addr: tuple,
    ) -> Optional[tuple]:
        """
        Handle incoming connectivity check packet.

        Args:
            packet_bytes: Received packet bytes
            from_addr: Source address (ip, port)

        Returns:
            (session_id, peer_id, sequence, from_addr) if check received, else None
        """
        try:
            packet = P2PPacket.deserialize(packet_bytes, self.secret)

            if packet.packet_type == PacketType.CONNECTIVITY_CHECK:
                logger.debug(f"Received connectivity check from {from_addr}, seq={packet.sequence}")
                return (packet.session_id, packet.peer_id, packet.sequence, from_addr)
            elif packet.packet_type == PacketType.CONNECTIVITY_RESPONSE:
                logger.debug(
                    f"Received connectivity response from {from_addr}, seq={packet.sequence}"
                )
                return None

        except Exception as e:
            logger.debug(f"Failed to parse packet from {from_addr}: {e}")

        return None

    async def check_multiple_pairs(
        self,
        pairs: list,
        send_callback: Callable,
        recv_callback: Callable,
    ) -> bool:
        """
        Check multiple candidate pairs concurrently.

        Args:
            pairs: List of CandidatePair objects
            send_callback: Send callback
            recv_callback: Receive callback

        Returns:
            True if any pair succeeded
        """
        if not pairs:
            return False

        # Run checks concurrently
        tasks = [self.check_pair(pair, send_callback, recv_callback) for pair in pairs]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Check if any succeeded
        return any(r is True for r in results if isinstance(r, bool))
