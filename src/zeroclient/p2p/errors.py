"""
P2P NAT Traversal - Exception definitions.
"""


class P2PException(Exception):
    """Base exception for all P2P operations."""

    pass


class STUNError(P2PException):
    """STUN protocol errors."""

    pass


class STUNTimeoutError(STUNError):
    """STUN server timeout."""

    pass


class STUNParseError(STUNError):
    """STUN response parse error."""

    pass


class SignalingError(P2PException):
    """Signaling service errors."""

    pass


class SignalingConnectionError(SignalingError):
    """Cannot connect to signaling server."""

    pass


class SignalingTimeoutError(SignalingError):
    """Signaling operation timeout."""

    pass


class ConnectivityError(P2PException):
    """Connectivity check errors."""

    pass


class HOLEPunchError(P2PException):
    """UDP hole punching errors."""

    pass


class AuthenticationError(P2PException):
    """Authentication/validation errors."""

    pass


class SessionAuthError(AuthenticationError):
    """Session ID mismatch or invalid authentication."""

    pass


class NoCandidatesError(P2PException):
    """No valid candidates available."""

    pass


class NoDirectPathError(P2PException):
    """Cannot establish direct P2P path."""

    pass


class ConnectionTimeoutError(P2PException):
    """Connection establishment timeout."""

    pass


class InvalidStateError(P2PException):
    """Invalid state transition."""

    pass


class TransportError(P2PException):
    """Transport layer errors."""

    pass


class InvalidPacketError(P2PException):
    """Invalid or malformed packet."""

    pass
