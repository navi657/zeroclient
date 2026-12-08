"""
STUN (Session Traversal Utilities for NAT) client.

RFC 5389: STUN protocol implementation.
"""

import asyncio
import random
import socket
import struct
from dataclasses import dataclass
from typing import Optional, Tuple

from .candidate import CandidateType
from .errors import STUNError, STUNParseError, STUNTimeoutError


@dataclass
class STUNCandidate:
    """STUN candidate (external address)."""

    local_ip: str
    local_port: int
    external_ip: str
    external_port: int
    address_family: str  # "IPv4" or "IPv6"

    def __repr__(self) -> str:
        return (
            f"STUNCandidate(local={self.local_ip}:{self.local_port}, "
            f"external={self.external_ip}:{self.external_port})"
        )


class STUNClient:
    """STUN client for NAT traversal."""

    # STUN message types
    BINDING_REQUEST = 0x0001
    BINDING_RESPONSE = 0x0101
    BINDING_ERROR_RESPONSE = 0x0111

    # STUN attributes
    MAPPED_ADDRESS = 0x0001
    RESPONSE_ADDRESS = 0x0002
    CHANGE_REQUEST = 0x0003
    SOURCE_ADDRESS = 0x0004
    CHANGED_ADDRESS = 0x0005
    USERNAME = 0x0006
    PASSWORD = 0x0007
    MESSAGE_INTEGRITY = 0x0008
    ERROR_CODE = 0x0009
    UNKNOWN_ATTRIBUTES = 0x000A
    REFLECTED_FROM = 0x000B
    REALM = 0x0014
    NONCE = 0x0015
    XOR_MAPPED_ADDRESS = 0x0020
    SOFTWARE = 0x8022
    ALTERNATE_SERVER = 0x8023
    FINGERPRINT = 0x8028

    # Magic cookie
    MAGIC_COOKIE = 0x2112A442

    def __init__(self, stun_servers: Optional[list] = None):
        """
        Initialize STUN client.

        Args:
            stun_servers: List of (host, port) tuples. Defaults to public STUN servers.
        """
        self.stun_servers = stun_servers or [
            ("stun.l.google.com", 19302),
            ("stun1.l.google.com", 19302),
            ("stun2.l.google.com", 19302),
            ("stun3.l.google.com", 19302),
            ("stun4.l.google.com", 19302),
        ]
        self.timeout = 5.0

    async def get_candidate(
        self,
        local_ip: str,
        local_port: int,
        use_ipv6: bool = False,
        shared_socket: Optional[socket.socket] = None,
    ) -> Optional[STUNCandidate]:
        """
        Get STUN candidate (external address) for given local address.

        Args:
            local_ip: Local IP address
            local_port: Local UDP port
            use_ipv6: Use IPv6
            shared_socket: Existing bound UDP socket to use for STUN.
                Its receive loop must be paused until this method returns.

        Returns:
            STUNCandidate or None if failed
        """
        family = socket.AF_INET6 if use_ipv6 else socket.AF_INET

        for stun_host, stun_port in self.stun_servers:
            try:
                # Resolve STUN server address
                try:
                    loop = asyncio.get_running_loop()
                    addr_info = await loop.getaddrinfo(
                        stun_host, stun_port, family=family, type=socket.SOCK_DGRAM
                    )
                    if not addr_info:
                        continue
                    stun_addr = addr_info[0][4][0]
                except (socket.gaierror, OSError):
                    continue

                owns_socket = shared_socket is None
                sock = shared_socket or socket.socket(family, socket.SOCK_DGRAM)
                if sock.family != family:
                    return None
                if owns_socket:
                    sock.setblocking(False)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

                try:
                    if owns_socket:
                        sock.bind(
                            (local_ip, local_port)
                            if local_ip
                            else ("" if not use_ipv6 else "::", 0)
                        )
                    actual_local_ip, actual_local_port = sock.getsockname()[:2]

                    request = self._build_binding_request()
                    transaction_id = request[8:20]
                    await loop.sock_sendto(sock, request, (stun_addr, stun_port))

                    response, source = await asyncio.wait_for(
                        loop.sock_recvfrom(sock, 1024), timeout=self.timeout
                    )
                    if source[0] != stun_addr or source[1] != stun_port:
                        continue

                    external_ip, external_port = self._parse_binding_response(
                        response, expected_transaction_id=transaction_id
                    )

                    if external_ip and external_port:
                        address_family = "IPv6" if use_ipv6 else "IPv4"
                        return STUNCandidate(
                            local_ip=actual_local_ip,
                            local_port=actual_local_port,
                            external_ip=external_ip,
                            external_port=external_port,
                            address_family=address_family,
                        )
                finally:
                    if owns_socket:
                        sock.close()

            except (OSError, asyncio.TimeoutError, STUNParseError):
                continue

        return None

    def _build_binding_request(self) -> bytes:
        """Build STUN BINDING REQUEST message."""
        # Message type (BINDING REQUEST)
        msg_type = self.BINDING_REQUEST
        # Message length (no attributes for simple request)
        msg_length = 0

        # Header (20 bytes): type, length, magic cookie, transaction id
        header = struct.pack(
            "!HHI12s",
            msg_type,
            msg_length,
            self.MAGIC_COOKIE,
            random.randbytes(12),
        )

        return header

    def _parse_binding_response(
        self,
        data: bytes,
        expected_transaction_id: Optional[bytes] = None,
    ) -> Tuple[Optional[str], Optional[int]]:
        """Parse STUN BINDING RESPONSE message."""
        if len(data) < 20:
            raise STUNParseError("Response too short")

        # Parse header
        msg_type, msg_length, magic_cookie = struct.unpack("!H H I", data[:8])

        if magic_cookie != self.MAGIC_COOKIE:
            raise STUNParseError("Invalid magic cookie")
        if expected_transaction_id is not None and data[8:20] != expected_transaction_id:
            raise STUNParseError("Transaction ID does not match request")

        if msg_type != self.BINDING_RESPONSE:
            raise STUNParseError(f"Unexpected message type: {hex(msg_type)}")

        # Parse attributes
        attributes_start = 20
        attributes_end = 20 + msg_length

        if len(data) < attributes_end:
            raise STUNParseError("Incomplete response")

        external_ip = None
        external_port = None

        pos = attributes_start
        while pos < attributes_end:
            if pos + 4 > attributes_end:
                break

            attr_type, attr_length = struct.unpack("!H H", data[pos : pos + 4])
            attr_value = data[pos + 4 : pos + 4 + attr_length]

            # Round up to 4-byte boundary
            padded_length = ((attr_length + 3) // 4) * 4

            if attr_type == self.MAPPED_ADDRESS:
                external_ip, external_port = self._parse_address_attribute(attr_value)
            elif attr_type == self.XOR_MAPPED_ADDRESS:
                external_ip, external_port = self._parse_xor_address_attribute(
                    attr_value, data[12:16]
                )

            pos += 4 + padded_length

        return external_ip, external_port

    def _parse_address_attribute(self, data: bytes) -> Tuple[Optional[str], Optional[int]]:
        """Parse MAPPED-ADDRESS or CHANGED-ADDRESS attribute."""
        if len(data) < 4:
            return None, None

        family = data[1]
        port = struct.unpack("!H", data[2:4])[0]

        if family == 0x01:  # IPv4
            if len(data) < 8:
                return None, None
            ip_bytes = data[4:8]
            ip = ".".join(str(b) for b in ip_bytes)
            return ip, port
        elif family == 0x02:  # IPv6
            if len(data) < 20:
                return None, None
            ip_bytes = data[4:20]
            ip = ":".join(f"{int.from_bytes(ip_bytes[i:i+2], 'big'):x}" for i in range(0, 16, 2))
            return ip, port

        return None, None

    def _parse_xor_address_attribute(
        self, data: bytes, transaction_id: bytes
    ) -> Tuple[Optional[str], Optional[int]]:
        """Parse XOR-MAPPED-ADDRESS attribute."""
        if len(data) < 4:
            return None, None

        family = data[1]
        port = struct.unpack("!H", data[2:4])[0]
        port ^= (self.MAGIC_COOKIE >> 16) & 0xFFFF

        if family == 0x01:  # IPv4
            if len(data) < 8:
                return None, None
            magic_bytes = struct.pack("!I", self.MAGIC_COOKIE)
            ip_bytes = bytes(data[4 + i] ^ magic_bytes[i % 4] for i in range(4))
            ip = ".".join(str(b) for b in ip_bytes)
            return ip, port
        elif family == 0x02:  # IPv6
            if len(data) < 20:
                return None, None
            magic_bytes = struct.pack("!I", self.MAGIC_COOKIE) + transaction_id
            ip_bytes = bytes(data[4 + i] ^ magic_bytes[i % 16] for i in range(16))
            ip = ":".join(f"{int.from_bytes(ip_bytes[i:i+2], 'big'):x}" for i in range(0, 16, 2))
            return ip, port

        return None, None
