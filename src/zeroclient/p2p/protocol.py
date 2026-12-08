"""
P2P Protocol - Packet format and serialization.

Connectivity check packet format:
    magic (4 bytes): 0xDEADBEEF
    version (1 byte): 0x01
    packet_type (1 byte): CONNECTIVITY_CHECK=0x01, CONNECTIVITY_RESPONSE=0x02
    session_id (16 bytes): UUID
    peer_id (16 bytes): UUID
    sequence (4 bytes): uint32
    timestamp (8 bytes): uint64 milliseconds
    authentication (32 bytes): HMAC-SHA256
    payload (variable): additional data
"""

import hashlib
import hmac
import struct
from datetime import datetime, timezone
from enum import IntEnum
from typing import Tuple


class PacketType(IntEnum):
    """P2P packet types."""

    CONNECTIVITY_CHECK = 0x01
    CONNECTIVITY_RESPONSE = 0x02
    HEARTBEAT = 0x03
    DATA = 0x04


class P2PPacket:
    """Represents a P2P connectivity check packet."""

    MAGIC = 0xDEADBEEF
    VERSION = 0x01
    HEADER_SIZE = 4 + 1 + 1 + 16 + 16 + 4 + 8 + 32  # 82 bytes
    MAX_PACKET_SIZE = 65507  # UDP MTU - headers

    def __init__(
        self,
        packet_type: PacketType,
        session_id: bytes,
        peer_id: bytes,
        sequence: int,
        timestamp: int = None,
        payload: bytes = b"",
    ):
        if len(session_id) != 16:
            raise ValueError("session_id must be 16 bytes")
        if len(peer_id) != 16:
            raise ValueError("peer_id must be 16 bytes")

        self.packet_type = packet_type
        self.session_id = session_id
        self.peer_id = peer_id
        self.sequence = sequence
        self.timestamp = timestamp or int(datetime.now(timezone.utc).timestamp() * 1000)
        self.payload = payload

    def serialize(self, secret: bytes) -> bytes:
        """Serialize packet with HMAC authentication."""
        if len(self.payload) + self.HEADER_SIZE > self.MAX_PACKET_SIZE:
            raise ValueError(
                f"Packet too large: {len(self.payload) + self.HEADER_SIZE} > {self.MAX_PACKET_SIZE}"
            )

        # Build packet without authentication
        packet_data = struct.pack(
            "!I B B 16s 16s I Q",
            self.MAGIC,
            self.VERSION,
            self.packet_type,
            self.session_id,
            self.peer_id,
            self.sequence,
            self.timestamp,
        )

        # Calculate HMAC
        hmac_obj = hmac.new(secret, packet_data + self.payload, hashlib.sha256)
        auth_data = hmac_obj.digest()

        return packet_data + auth_data + self.payload

    @classmethod
    def deserialize(cls, data: bytes, secret: bytes) -> "P2PPacket":
        """Deserialize and verify packet."""
        if len(data) < cls.HEADER_SIZE:
            raise ValueError(f"Packet too small: {len(data)} < {cls.HEADER_SIZE}")

        # Parse header
        magic, version, packet_type, session_id, peer_id, sequence, timestamp = struct.unpack(
            "!I B B 16s 16s I Q",
            data[: 4 + 1 + 1 + 16 + 16 + 4 + 8],
        )

        if magic != cls.MAGIC:
            raise ValueError(f"Invalid magic: {hex(magic)}")
        if version != cls.VERSION:
            raise ValueError(f"Unsupported version: {version}")

        # Extract authentication and payload
        auth_data = data[4 + 1 + 1 + 16 + 16 + 4 + 8 : 4 + 1 + 1 + 16 + 16 + 4 + 8 + 32]
        payload = data[4 + 1 + 1 + 16 + 16 + 4 + 8 + 32 :]

        # Verify HMAC
        expected_hmac = hmac.new(
            secret,
            data[: 4 + 1 + 1 + 16 + 16 + 4 + 8] + payload,
            hashlib.sha256,
        )
        if not hmac.compare_digest(auth_data, expected_hmac.digest()):
            raise ValueError("Authentication failed")

        return cls(
            packet_type=PacketType(packet_type),
            session_id=session_id,
            peer_id=peer_id,
            sequence=sequence,
            timestamp=timestamp,
            payload=payload,
        )

    def __repr__(self) -> str:
        return (
            f"P2PPacket(type={self.packet_type.name}, seq={self.sequence}, "
            f"payload_len={len(self.payload)})"
        )
