"""
Main P2P Connection class - orchestrates all P2P communication.
"""

import asyncio
import logging
import socket
import struct
import time
import uuid
from typing import Dict, List, Optional, Tuple

from .candidate import Candidate, CandidatePair, CandidatePool, CandidateState, CandidateType
from .connectivity import ConnectivityChecker
from .errors import (
    ConnectionTimeoutError,
    InvalidStateError,
    NoCandidatesError,
    NoDirectPathError,
)
from .protocol import P2PPacket, PacketType
from .state import ConnectionError, ConnectionState, StateMachine
from .stun import STUNCandidate, STUNClient
from .transports.udp import RawUDPTransport

logger = logging.getLogger(__name__)

KEEPALIVE_INTERVAL = 20.0
PEER_TIMEOUT = 60.0


class P2PConnection:
    """Main P2P connection class with NAT traversal."""

    def __init__(
        self,
        local_bind_addr: str = "0.0.0.0",
        local_bind_port: int = 0,
        signaling_url: Optional[str] = None,
        stun_servers: Optional[List] = None,
        connection_timeout: float = 30.0,
    ):
        """
        Initialize P2P connection.

        Args:
            local_bind_addr: Local IP to bind to
            local_bind_port: Local UDP port (0 for auto)
            signaling_url: WebSocket signaling server URL
            stun_servers: List of STUN server addresses
            connection_timeout: Timeout for connection establishment
        """
        self.local_bind_addr = local_bind_addr
        self.local_bind_port = local_bind_port
        self.signaling_url = signaling_url
        self.connection_timeout = connection_timeout

        # Initialize components
        self.state_machine = StateMachine()
        self.stun_client = STUNClient(stun_servers=stun_servers)
        self.candidate_pool = CandidatePool()
        self.signaling_client: Optional[SignalingClient] = None
        self.connectivity_checker: Optional[ConnectivityChecker] = None
        self.transport: Optional[RawUDPTransport] = None

        # Session info
        self.session_id: Optional[bytes] = None
        self.peer_id: Optional[bytes] = None
        self.auth_secret: Optional[bytes] = None
        self.remote_peer_id: Optional[bytes] = None
        self.local_candidates: List[Candidate] = []
        self.remote_candidates: List[Candidate] = []
        self.selected_pair: Optional[CandidatePair] = None

        # Background tasks
        self._check_task = None
        self._keepalive_task = None
        self._last_received_at = time.monotonic()
        self._keepalive_sequence = 0
        self._data_sequence = 0

    async def gather_candidates(self) -> List[Candidate]:
        """
        Gather local candidates (host + STUN).

        Returns:
            List of Candidate objects

        Raises:
            ConnectionError: If gathering fails
        """
        logger.info("Starting candidate gathering...")
        await self.state_machine.transition(ConnectionState.GATHERING)

        try:
            # Initialize transport to get local address
            self.transport = RawUDPTransport((self.local_bind_addr, self.local_bind_port))
            await self.transport.bind(start_receiver=False)
            local_ip, local_port = self.transport.get_local_addr()
            if local_ip in ("0.0.0.0", "", None):
                try:
                    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    probe.connect(("8.8.8.8", 80))
                    local_ip = probe.getsockname()[0]
                except OSError:
                    local_ip = socket.gethostbyname(socket.gethostname())
                finally:
                    if "probe" in locals():
                        probe.close()

            # Add host candidate
            host_candidate = Candidate(
                ip=local_ip,
                port=local_port,
                candidate_type=CandidateType.HOST,
                address_family="IPv4" if ":" not in local_ip else "IPv6",
            )
            self.local_candidates.append(host_candidate)
            await self.candidate_pool.add_local_candidate(host_candidate)
            logger.info(f"Local candidate: {host_candidate}")

            # Get STUN candidate
            try:
                stun_candidate = await self.stun_client.get_candidate(
                    local_ip,
                    local_port,
                    use_ipv6=False,
                    shared_socket=self.transport.socket,
                )
            finally:
                self.transport.start_receiving()
            if stun_candidate:
                srflx_candidate = Candidate(
                    ip=stun_candidate.external_ip,
                    port=stun_candidate.external_port,
                    candidate_type=CandidateType.SRFLX,
                    address_family="IPv4",
                )
                self.local_candidates.append(srflx_candidate)
                await self.candidate_pool.add_local_candidate(srflx_candidate)
                logger.info(f"STUN candidate: {srflx_candidate}")

            if not self.local_candidates:
                raise NoCandidatesError("No candidates gathered")

            await self.state_machine.transition(ConnectionState.SIGNALING)
            return self.local_candidates

        except Exception as e:
            logger.error(f"Candidate gathering failed: {e}")
            if self.transport:
                await self.transport.close()
            await self.state_machine.fail(ConnectionError.GATHERING_FAILED)
            raise

    async def create_offer(self) -> Dict:
        """
        Create offer with local candidates.

        Returns:
            Offer dict to send to peer
        """
        if not self.state_machine.is_state(ConnectionState.SIGNALING):
            raise InvalidStateError(f"Invalid state: {self.state_machine.state.value}")

        # Generate session credentials
        self.session_id = uuid.uuid4().bytes
        self.peer_id = uuid.uuid4().bytes
        self.auth_secret = uuid.uuid4().bytes

        self.connectivity_checker = ConnectivityChecker(
            self.session_id,
            self.peer_id,
            self.auth_secret,
        )

        return {
            "session_id": self.session_id.hex(),
            "peer_id": self.peer_id.hex(),
            "auth_token": self.auth_secret.hex(),
            "candidates": [
                {
                    "ip": c.ip,
                    "port": c.port,
                    "type": c.candidate_type.value,
                }
                for c in self.local_candidates
            ],
        }

    async def set_remote_offer(self, offer: Dict):
        """
        Process remote offer.

        Args:
            offer: Offer dict from remote peer
        """
        if not self.state_machine.is_state(ConnectionState.SIGNALING):
            raise InvalidStateError(f"Invalid state: {self.state_machine.state.value}")

        # Extract remote session info
        session_id = bytes.fromhex(offer["session_id"])
        remote_peer_id = bytes.fromhex(offer["peer_id"])
        auth_secret = bytes.fromhex(offer["auth_token"])
        if len(session_id) != 16 or len(remote_peer_id) != 16 or len(auth_secret) < 16:
            raise ValueError("Invalid P2P offer credentials")
        self.session_id = session_id
        self.remote_peer_id = remote_peer_id
        self.auth_secret = auth_secret

        # Create connectivity checker
        self.connectivity_checker = ConnectivityChecker(
            self.session_id,
            self.peer_id,  # Our peer_id
            self.auth_secret,
        )

        # Add remote candidates
        self.remote_candidates = [
            Candidate(
                ip=c["ip"],
                port=c["port"],
                candidate_type=CandidateType(c["type"]),
            )
            for c in offer.get("candidates", [])
        ]
        await self.candidate_pool.add_remote_candidates(self.remote_candidates)
        logger.info(f"Added {len(self.remote_candidates)} remote candidates")

    async def create_answer(self) -> Dict:
        """
        Create answer with local candidates.

        Returns:
            Answer dict to send to peer
        """
        if not self.state_machine.is_state(ConnectionState.SIGNALING):
            raise InvalidStateError(f"Invalid state: {self.state_machine.state.value}")

        return {
            "session_id": self.session_id.hex(),
            "peer_id": self.peer_id.hex(),
            "candidates": [
                {
                    "ip": c.ip,
                    "port": c.port,
                    "type": c.candidate_type.value,
                }
                for c in self.local_candidates
            ],
        }

    async def set_remote_answer(self, answer: Dict):
        """
        Process remote answer.

        Args:
            answer: Answer dict from remote peer
        """
        if bytes.fromhex(answer["session_id"]) != self.session_id:
            raise ValueError("P2P answer belongs to a different session")
        remote_peer_id = bytes.fromhex(answer["peer_id"])
        if len(remote_peer_id) != 16 or remote_peer_id == self.peer_id:
            raise ValueError("Invalid P2P answer peer ID")
        self.remote_peer_id = remote_peer_id
        # Answer might contain additional candidates
        if "candidates" in answer:
            remote_candidates = [
                Candidate(
                    ip=c["ip"],
                    port=c["port"],
                    candidate_type=CandidateType(c["type"]),
                )
                for c in answer.get("candidates", [])
            ]
            await self.candidate_pool.add_remote_candidates(remote_candidates)

    async def wait_for_peer(self, timeout: float = 180.0):
        """Accept the first signed peer check and establish the host-side UDP path."""
        if not self.state_machine.is_state(ConnectionState.SIGNALING):
            raise InvalidStateError(f"Invalid state: {self.state_machine.state.value}")

        await self.state_machine.transition(ConnectionState.CHECKING)
        deadline = time.time() + timeout

        while time.time() < deadline:
            try:
                packet_bytes, from_addr = await self.transport.recv_raw(
                    timeout=min(1.0, max(0.01, deadline - time.time()))
                )
            except TimeoutError:
                continue
            try:
                packet = P2PPacket.deserialize(packet_bytes, self.auth_secret)
            except ValueError:
                continue
            if (
                packet.packet_type != PacketType.CONNECTIVITY_CHECK
                or packet.session_id != self.session_id
                or packet.peer_id != self.remote_peer_id
            ):
                continue
            logger.info(
                "Host received peer connectivity check from %s:%s", from_addr[0], from_addr[1]
            )

            remote = Candidate(
                ip=from_addr[0],
                port=from_addr[1],
                candidate_type=CandidateType.PRFLX,
                address_family="IPv6" if ":" in from_addr[0] else "IPv4",
            )
            await self.candidate_pool.add_remote_candidate(remote)
            pair = CandidatePair(
                local=self.local_candidates[0],
                remote=remote,
            )
            pair.state = CandidateState.SUCCEEDED
            pair.success_count = 1
            self.selected_pair = pair

            response = P2PPacket(
                packet_type=PacketType.CONNECTIVITY_RESPONSE,
                session_id=self.session_id,
                peer_id=self.peer_id,
                sequence=packet.sequence,
            )
            await self.transport.send_raw(response.serialize(self.auth_secret), from_addr)
            await self.state_machine.transition(ConnectionState.CONNECTING)
            await self.transport.connect(from_addr)
            await self.state_machine.transition(ConnectionState.CONNECTED)
            self._last_received_at = time.monotonic()
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())
            return

        await self.state_machine.fail(ConnectionError.CONNECTION_TIMEOUT)
        raise ConnectionTimeoutError("Timed out waiting for peer")

    async def connect(self):
        """
        Establish P2P connection using hole punching.

        Raises:
            NoDirectPathError: If cannot establish direct connection
            ConnectionTimeoutError: If timeout
        """
        if not self.state_machine.is_state(ConnectionState.SIGNALING):
            raise InvalidStateError(f"Invalid state: {self.state_machine.state.value}")

        logger.info("Starting connectivity checks...")
        await self.state_machine.transition(ConnectionState.CHECKING)

        try:
            # Perform connectivity checks
            success = await self._perform_connectivity_checks()

            if not success:
                await self.state_machine.fail(ConnectionError.NO_DIRECT_PATH)
                raise NoDirectPathError("Cannot establish direct P2P connection")

            # Get best candidate pair
            self.selected_pair = await self.candidate_pool.get_best_pair()
            if not self.selected_pair:
                await self.state_machine.fail(ConnectionError.NO_DIRECT_PATH)
                raise NoDirectPathError("No working candidate pair selected")

            logger.info(f"Selected candidate pair: {self.selected_pair}")

            # Connect transport to selected remote address
            await self.state_machine.transition(ConnectionState.CONNECTING)
            await self.transport.connect(
                (self.selected_pair.remote.ip, self.selected_pair.remote.port)
            )

            await self.state_machine.transition(ConnectionState.CONNECTED)
            self._last_received_at = time.monotonic()
            logger.info(f"P2P connection established via {self.selected_pair}")

            # Start keepalive
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())

        except Exception as e:
            logger.error(f"Connection failed: {e}")
            if not self.state_machine.is_state(ConnectionState.FAILED):
                await self.state_machine.fail(ConnectionError.CONNECTION_TIMEOUT)
            raise

    async def _perform_connectivity_checks(self) -> bool:
        """
        Perform connectivity checks on candidate pairs.

        Returns:
            True if any pair succeeds
        """
        pairs = await self.candidate_pool.get_pairs_to_check()
        if not pairs:
            logger.warning("No candidate pairs to check")
            return False

        logger.info(f"Checking {len(pairs)} candidate pairs...")
        deadline = time.monotonic() + self.connection_timeout
        while time.monotonic() < deadline:
            await self._check_pairs(pairs)
            best = await self.candidate_pool.get_best_pair()
            if best:
                logger.info(f"Connectivity check succeeded: {best}")
                return True

        return False

    async def _check_pairs(self, pairs: List[CandidatePair]):
        """
        Check multiple candidate pairs.

        Args:
            pairs: List of pairs to check
        """
        for pair in pairs:
            pair.state = CandidateState.IN_PROGRESS
            await self._check_single_pair(pair)
            if pair.is_working():
                return

    async def _check_single_pair(self, pair: CandidatePair):
        """Check single candidate pair."""
        sequence = int(time.monotonic() * 1000) & 0xFFFFFFFF
        attempt_started = time.monotonic()
        packet = P2PPacket(
            packet_type=PacketType.CONNECTIVITY_CHECK,
            session_id=self.session_id,
            peer_id=self.peer_id,
            sequence=sequence,
        )
        packet_bytes = packet.serialize(self.auth_secret)
        await self.transport.send_raw(
            packet_bytes,
            (pair.remote.ip, pair.remote.port),
        )

        end_time = attempt_started + 0.6
        while time.monotonic() < end_time:
            try:
                response_bytes, from_addr = await self.transport.recv_raw(
                    timeout=end_time - time.monotonic()
                )
            except TimeoutError:
                break
            try:
                incoming = P2PPacket.deserialize(response_bytes, self.auth_secret)
            except ValueError:
                continue
            if incoming.session_id != self.session_id or incoming.peer_id != self.remote_peer_id:
                continue
            if incoming.packet_type == PacketType.CONNECTIVITY_CHECK:
                response = P2PPacket(
                    packet_type=PacketType.CONNECTIVITY_RESPONSE,
                    session_id=self.session_id,
                    peer_id=self.peer_id,
                    sequence=incoming.sequence,
                )
                await self.transport.send_raw(response.serialize(self.auth_secret), from_addr)
            elif (
                incoming.packet_type == PacketType.CONNECTIVITY_RESPONSE
                and incoming.sequence == sequence
            ):
                pair.remote = Candidate(
                    ip=from_addr[0],
                    port=from_addr[1],
                    candidate_type=CandidateType.PRFLX,
                    address_family="IPv6" if ":" in from_addr[0] else "IPv4",
                )
                await self.candidate_pool.add_remote_candidate(pair.remote)
                pair.update_success(time.monotonic() - attempt_started)
                logger.debug("Pair succeeded via %s", from_addr)
                return

        pair.update_failure()

    async def send(self, data: bytes) -> int:
        """
        Send data to remote peer.

        Args:
            data: Data to send

        Returns:
            Bytes sent

        Raises:
            InvalidStateError: If not connected
        """
        if not self.state_machine.is_state(ConnectionState.CONNECTED):
            raise InvalidStateError(f"Not connected: {self.state_machine.state.value}")

        packet = P2PPacket(
            packet_type=PacketType.DATA,
            session_id=self.session_id,
            peer_id=self.peer_id,
            sequence=self._data_sequence,
            payload=data,
        )
        self._data_sequence = (self._data_sequence + 1) & 0xFFFFFFFF
        await self.transport.send(packet.serialize(self.auth_secret))
        return len(data)

    async def recv(self, timeout: Optional[float] = None) -> bytes:
        """
        Receive data from remote peer.

        Args:
            timeout: Receive timeout

        Returns:
            Received data

        Raises:
            InvalidStateError: If not connected
        """
        if self.state_machine.is_state(ConnectionState.FAILED):
            raise ConnectionError("P2P peer connection failed")
        if not self.state_machine.is_state(ConnectionState.CONNECTED):
            raise InvalidStateError(f"Not connected: {self.state_machine.state.value}")

        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            remaining = None if deadline is None else max(0.01, deadline - time.monotonic())
            data = await self.transport.recv(timeout=remaining)
            if not data.startswith(struct.pack("!I", P2PPacket.MAGIC)):
                continue
            try:
                packet = P2PPacket.deserialize(data, self.auth_secret)
            except ValueError:
                continue
            if packet.session_id != self.session_id or packet.peer_id != self.remote_peer_id:
                continue
            self._last_received_at = time.monotonic()
            if packet.packet_type == PacketType.DATA:
                return packet.payload

    async def close(self):
        """Close P2P connection."""
        if self._keepalive_task:
            self._keepalive_task.cancel()
            try:
                await self._keepalive_task
            except asyncio.CancelledError:
                pass

        if self.transport:
            await self.transport.close()

        await self.state_machine.transition(ConnectionState.CLOSED)
        logger.info("P2P connection closed")

    async def _keepalive_loop(self):
        """Send periodic heartbeats to keep connection alive."""
        try:
            while self.state_machine.is_state(ConnectionState.CONNECTED):
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                if time.monotonic() - self._last_received_at > PEER_TIMEOUT:
                    await self.state_machine.fail(ConnectionError.PEER_DISCONNECTED)
                    return

                try:
                    packet = P2PPacket(
                        packet_type=PacketType.HEARTBEAT,
                        session_id=self.session_id,
                        peer_id=self.peer_id,
                        sequence=self._keepalive_sequence,
                    )
                    self._keepalive_sequence = (self._keepalive_sequence + 1) & 0xFFFFFFFF
                    await self.transport.send(packet.serialize(self.auth_secret))
                except Exception as e:
                    logger.debug(f"Keepalive send failed: {e}")

        except asyncio.CancelledError:
            pass

    def get_connection_info(self) -> Dict:
        """Get connection information."""
        return {
            "state": self.state_machine.state.value,
            "local_candidates": len(self.local_candidates),
            "remote_candidates": len(self.remote_candidates),
            "selected_pair": str(self.selected_pair) if self.selected_pair else None,
            "local_addr": self.transport.get_local_addr() if self.transport else None,
            "remote_addr": self.selected_pair.remote if self.selected_pair else None,
        }

    def __repr__(self) -> str:
        return (
            f"P2PConnection(state={self.state_machine.state.value}, "
            f"local={len(self.local_candidates)}, remote={len(self.remote_candidates)})"
        )
