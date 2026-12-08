"""
P2P NAT Traversal Library

A clean Python library for establishing direct P2P connections between two peers
through NAT using STUN and UDP hole punching.

Main exports and usage examples.
"""

from .candidate import Candidate, CandidatePair, CandidateState, CandidateType
from .connection import P2PConnection
from .errors import (
    AuthenticationError,
    ConnectionTimeoutError,
    NoCandidatesError,
    NoDirectPathError,
    P2PException,
    SignalingError,
)
from .protocol import P2PPacket, PacketType
from .state import ConnectionError, ConnectionState, StateMachine

__version__ = "0.1.0"
__all__ = [
    "P2PConnection",
    "Candidate",
    "CandidateType",
    "CandidatePair",
    "CandidateState",
    "ConnectionState",
    "ConnectionError",
    "StateMachine",
    "P2PException",
    "NoCandidatesError",
    "NoDirectPathError",
    "ConnectionTimeoutError",
    "SignalingError",
    "AuthenticationError",
    "P2PPacket",
    "PacketType",
]


async def create_p2p_connection(
    local_bind_addr: str = "0.0.0.0",
    local_bind_port: int = 0,
    signaling_url: str = None,
    stun_servers: list = None,
) -> P2PConnection:
    """
    Create and initialize a P2P connection.

    Args:
        local_bind_addr: Local IP to bind to (default: 0.0.0.0 - all interfaces)
        local_bind_port: Local UDP port (default: 0 - auto-select)
        signaling_url: WebSocket signaling server URL
        stun_servers: List of STUN server addresses

    Returns:
        Initialized P2PConnection object

    Example:
        >>> conn = await create_p2p_connection()
        >>> candidates = await conn.gather_candidates()
        >>> offer = await conn.create_offer()
        >>> # Send offer to peer via out-of-band signaling
        >>> await conn.set_remote_offer(peer_offer)
        >>> answer = await conn.create_answer()
        >>> # Send answer back to peer
        >>> await conn.connect()
        >>> await conn.send(b"Hello, Peer!")
    """
    connection = P2PConnection(
        local_bind_addr=local_bind_addr,
        local_bind_port=local_bind_port,
        signaling_url=signaling_url,
        stun_servers=stun_servers,
    )
    await connection.gather_candidates()
    return connection
