"""
Signaling client for exchanging P2P session metadata.
"""

import asyncio
import json
import logging
import uuid
from typing import Callable, Dict, List, Optional

from .candidate import Candidate, CandidateType
from .errors import SignalingConnectionError, SignalingError, SignalingTimeoutError

logger = logging.getLogger(__name__)


try:
    import websockets
except ImportError:
    websockets = None


class SignalingClient:
    """Signaling client for P2P session management via WebSocket."""

    def __init__(self, server_url: str):
        """
        Initialize signaling client.

        Args:
            server_url: WebSocket server URL (e.g., ws://localhost:8000)
        """
        self.server_url = server_url
        self.session_id = None
        self.peer_id = None
        self.auth_token = None
        self.ws = None  # WebSocket connection
        self.timeout = 10.0
        self._message_handlers: Dict[str, Callable] = {}
        self._connected = False

    async def connect(self) -> tuple:
        """
        Connect to signaling server and register session.

        Returns:
            (session_id, peer_id, auth_token)

        Raises:
            SignalingConnectionError: If connection fails
        """
        if not websockets:
            raise SignalingConnectionError(
                "websockets library not installed: pip install websockets"
            )

        try:
            # Generate IDs
            self.session_id = uuid.uuid4().bytes
            self.peer_id = uuid.uuid4().bytes
            self.auth_token = uuid.uuid4().hex

            # Connect to WebSocket
            try:
                self.ws = await asyncio.wait_for(
                    websockets.connect(self.server_url),
                    timeout=self.timeout,
                )
            except asyncio.TimeoutError:
                raise SignalingConnectionError(f"Cannot connect to {self.server_url}: timeout")
            except Exception as e:
                raise SignalingConnectionError(f"Cannot connect to {self.server_url}: {e}")

            self._connected = True

            # Register session
            await self._send_message(
                {
                    "type": "register",
                    "session_id": self.session_id.hex(),
                    "peer_id": self.peer_id.hex(),
                    "auth_token": self.auth_token,
                }
            )

            # Start receiving messages
            asyncio.create_task(self._receive_loop())

            logger.info(f"Signaling connected: {self.server_url}")
            return self.session_id, self.peer_id, self.auth_token

        except SignalingError:
            raise
        except Exception as e:
            raise SignalingConnectionError(f"Signaling registration failed: {e}")

    async def register_handler(self, message_type: str, handler: Callable):
        """Register handler for incoming message type."""
        self._message_handlers[message_type] = handler

    async def send_offer(self, remote_peer_id: bytes, candidates: List[Candidate]):
        """
        Send offer to remote peer with local candidates.

        Args:
            remote_peer_id: Target peer ID
            candidates: List of local Candidate objects
        """
        await self._send_message(
            {
                "type": "offer",
                "session_id": self.session_id.hex(),
                "peer_id": self.peer_id.hex(),
                "remote_peer_id": remote_peer_id.hex(),
                "candidates": [self._serialize_candidate(c) for c in candidates],
            }
        )
        logger.debug(f"Sent offer to {remote_peer_id.hex()[:8]}")

    async def send_answer(self, remote_peer_id: bytes, candidates: List[Candidate]):
        """
        Send answer to remote peer with local candidates.

        Args:
            remote_peer_id: Target peer ID
            candidates: List of local Candidate objects
        """
        await self._send_message(
            {
                "type": "answer",
                "session_id": self.session_id.hex(),
                "peer_id": self.peer_id.hex(),
                "remote_peer_id": remote_peer_id.hex(),
                "candidates": [self._serialize_candidate(c) for c in candidates],
            }
        )
        logger.debug(f"Sent answer to {remote_peer_id.hex()[:8]}")

    async def send_candidate(self, remote_peer_id: bytes, candidate: Candidate):
        """Send additional candidate to remote peer."""
        await self._send_message(
            {
                "type": "candidate",
                "session_id": self.session_id.hex(),
                "peer_id": self.peer_id.hex(),
                "remote_peer_id": remote_peer_id.hex(),
                "candidate": self._serialize_candidate(candidate),
            }
        )

    async def close(self):
        """Close signaling connection."""
        self._connected = False
        if self.ws:
            await self.ws.close()
        logger.info("Signaling closed")

    async def _send_message(self, message: dict):
        """Send JSON message to server."""
        if not self._connected or not self.ws:
            raise SignalingError("Not connected to signaling server")

        try:
            await self.ws.send(json.dumps(message))
        except Exception as e:
            self._connected = False
            raise SignalingError(f"Failed to send message: {e}")

    async def _receive_loop(self):
        """Receive and dispatch messages from server."""
        try:
            while self._connected and self.ws:
                try:
                    message = await asyncio.wait_for(self.ws.recv(), timeout=30)
                    await self._handle_message(json.loads(message))
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    logger.error(f"Receive error: {e}")
                    break
        finally:
            self._connected = False

    async def _handle_message(self, message: dict):
        """Handle incoming message from server."""
        msg_type = message.get("type")
        handler = self._message_handlers.get(msg_type)

        if handler:
            try:
                await handler(message)
            except Exception as e:
                logger.error(f"Message handler error: {e}")
        else:
            logger.debug(f"No handler for message type: {msg_type}")

    @staticmethod
    def _serialize_candidate(candidate: Candidate) -> dict:
        """Serialize Candidate to dict."""
        return {
            "ip": candidate.ip,
            "port": candidate.port,
            "type": candidate.candidate_type.value,
            "priority": candidate.priority,
            "address_family": candidate.address_family,
        }

    @staticmethod
    def _deserialize_candidate(data: dict) -> Candidate:
        """Deserialize Candidate from dict."""
        return Candidate(
            ip=data["ip"],
            port=data["port"],
            candidate_type=CandidateType(data["type"]),
            priority=data.get("priority"),
            address_family=data.get("address_family", "IPv4"),
        )
