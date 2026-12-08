"""
P2P Signaling Server

WebSocket signaling server for initial P2P session setup.
Only forwards metadata (candidates, offer/answer), not actual data traffic.
"""

import asyncio
import json
import logging
from typing import Dict, List, Optional, Set

import websockets
from websockets.server import WebSocketServerProtocol

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class SignalingSession:
    """Represents a P2P session on the server."""

    def __init__(self, session_id: str, peer_id: str, auth_token: str, ws: WebSocketServerProtocol):
        self.session_id = session_id
        self.peer_id = peer_id
        self.auth_token = auth_token
        self.ws = ws
        self.candidates = []
        self.created_at = asyncio.get_event_loop().time()

    async def is_valid(self) -> bool:
        """Check if session is still connected."""
        return self.ws.open

    def __repr__(self) -> str:
        return f"Session({self.session_id[:8]}..., peer={self.peer_id[:8]}...)"


class SignalingServer:
    """P2P Signaling Server."""

    def __init__(self, host: str = "0.0.0.0", port: int = 8000, max_session_time: float = 300):
        """
        Initialize signaling server.

        Args:
            host: Bind address
            port: Bind port
            max_session_time: Maximum session lifetime (seconds)
        """
        self.host = host
        self.port = port
        self.max_session_time = max_session_time

        # Session tracking: session_id -> {peer_id -> SignalingSession}
        self.sessions: Dict[str, Dict[str, SignalingSession]] = {}
        self._lock = asyncio.Lock()

    async def start(self):
        """Start the signaling server."""
        async with websockets.serve(
            self.handle_connection,
            self.host,
            self.port,
        ):
            logger.info(f"Signaling server started on ws://{self.host}:{self.port}")
            await asyncio.Future()  # Run forever

    async def handle_connection(self, ws: WebSocketServerProtocol, path: str):
        """Handle incoming WebSocket connection."""
        logger.info(f"New connection from {ws.remote_address}")
        current_session = None

        try:
            async for message in ws:
                try:
                    data = json.loads(message)
                    msg_type = data.get("type")

                    if msg_type == "register":
                        current_session = await self._handle_register(data, ws)

                    elif msg_type == "offer":
                        await self._handle_offer(data)

                    elif msg_type == "answer":
                        await self._handle_answer(data)

                    elif msg_type == "candidate":
                        await self._handle_candidate(data)

                    elif msg_type == "ping":
                        await ws.send(json.dumps({"type": "pong"}))

                except json.JSONDecodeError:
                    logger.warning(f"Invalid JSON from {ws.remote_address}")
                except Exception as e:
                    logger.error(f"Message handling error: {e}")

        except websockets.exceptions.ConnectionClosed:
            logger.info(f"Connection closed: {ws.remote_address}")
        finally:
            if current_session:
                await self._cleanup_session(current_session)

    async def _handle_register(self, data: dict, ws: WebSocketServerProtocol) -> SignalingSession:
        """Handle peer registration."""
        session_id = data.get("session_id")
        peer_id = data.get("peer_id")
        auth_token = data.get("auth_token")

        if not all([session_id, peer_id, auth_token]):
            await ws.send(json.dumps({"type": "error", "error": "Missing registration fields"}))
            return None

        async with self._lock:
            if session_id not in self.sessions:
                self.sessions[session_id] = {}

            session = SignalingSession(session_id, peer_id, auth_token, ws)
            self.sessions[session_id][peer_id] = session

            logger.info(f"Registered {session}")

            # Notify other peers in session
            await self._broadcast_to_session(
                session_id,
                {
                    "type": "peer_joined",
                    "session_id": session_id,
                    "peer_id": peer_id,
                },
                exclude_peer_id=peer_id,
            )

            return session

    async def _handle_offer(self, data: dict):
        """Handle offer from peer."""
        session_id = data.get("session_id")
        peer_id = data.get("peer_id")
        remote_peer_id = data.get("remote_peer_id")
        candidates = data.get("candidates", [])

        logger.info(
            f"Offer from {peer_id[:8]}... to {remote_peer_id[:8]}... in session {session_id[:8]}..."
        )

        # Forward to remote peer
        await self._forward_message(
            session_id,
            remote_peer_id,
            {
                "type": "offer",
                "peer_id": peer_id,
                "candidates": candidates,
            },
        )

    async def _handle_answer(self, data: dict):
        """Handle answer from peer."""
        session_id = data.get("session_id")
        peer_id = data.get("peer_id")
        remote_peer_id = data.get("remote_peer_id")

        logger.info(
            f"Answer from {peer_id[:8]}... to {remote_peer_id[:8]}... in session {session_id[:8]}..."
        )

        # Forward to remote peer
        await self._forward_message(
            session_id,
            remote_peer_id,
            {
                "type": "answer",
                "peer_id": peer_id,
            },
        )

    async def _handle_candidate(self, data: dict):
        """Handle candidate from peer."""
        session_id = data.get("session_id")
        peer_id = data.get("peer_id")
        remote_peer_id = data.get("remote_peer_id")
        candidate = data.get("candidate")

        # Forward to remote peer
        await self._forward_message(
            session_id,
            remote_peer_id,
            {
                "type": "candidate",
                "peer_id": peer_id,
                "candidate": candidate,
            },
        )

    async def _forward_message(self, session_id: str, peer_id: str, message: dict):
        """Forward message to specific peer."""
        async with self._lock:
            if session_id not in self.sessions or peer_id not in self.sessions[session_id]:
                logger.warning(f"Peer {peer_id[:8]}... not found in session {session_id[:8]}...")
                return

            session = self.sessions[session_id][peer_id]

            if not await session.is_valid():
                logger.warning(f"Session {session} is no longer valid")
                return

            try:
                await session.ws.send(json.dumps(message))
            except Exception as e:
                logger.error(f"Failed to send message to {session}: {e}")

    async def _broadcast_to_session(
        self,
        session_id: str,
        message: dict,
        exclude_peer_id: Optional[str] = None,
    ):
        """Broadcast message to all peers in session."""
        async with self._lock:
            if session_id not in self.sessions:
                return

            for peer_id, session in self.sessions[session_id].items():
                if exclude_peer_id and peer_id == exclude_peer_id:
                    continue

                if not await session.is_valid():
                    continue

                try:
                    await session.ws.send(json.dumps(message))
                except Exception as e:
                    logger.error(f"Failed to broadcast to {session}: {e}")

    async def _cleanup_session(self, session: SignalingSession):
        """Clean up disconnected session."""
        async with self._lock:
            if session.session_id in self.sessions:
                if session.peer_id in self.sessions[session.session_id]:
                    del self.sessions[session.session_id][session.peer_id]

                # Remove empty session
                if not self.sessions[session.session_id]:
                    del self.sessions[session.session_id]

            logger.info(f"Cleaned up {session}")

    def get_stats(self) -> dict:
        """Get server statistics."""
        total_sessions = len(self.sessions)
        total_peers = sum(len(peers) for peers in self.sessions.values())

        return {
            "total_sessions": total_sessions,
            "total_peers": total_peers,
            "sessions": {
                sid: {
                    "peers": list(peers.keys()),
                }
                for sid, peers in self.sessions.items()
            },
        }


async def main():
    """Run signaling server."""
    import sys

    host = sys.argv[1] if len(sys.argv) > 1 else "0.0.0.0"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000

    server = SignalingServer(host=host, port=port)
    await server.start()


if __name__ == "__main__":
    asyncio.run(main())
