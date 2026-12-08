"""
P2P Connection State Machine.
"""

import asyncio
import inspect
from enum import Enum
from typing import Any, Callable, Optional


class ConnectionState(Enum):
    """P2P connection states."""

    INIT = "INIT"
    GATHERING = "GATHERING"
    SIGNALING = "SIGNALING"
    CHECKING = "CHECKING"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    CLOSED = "CLOSED"
    FAILED = "FAILED"


class ConnectionError(Enum):
    """P2P connection errors."""

    GATHERING_FAILED = "GATHERING_FAILED"
    SIGNALING_FAILED = "SIGNALING_FAILED"
    NO_CANDIDATES = "NO_CANDIDATES"
    NO_DIRECT_PATH = "NO_DIRECT_PATH"
    AUTH_FAILED = "AUTH_FAILED"
    CONNECTION_TIMEOUT = "CONNECTION_TIMEOUT"
    PEER_DISCONNECTED = "PEER_DISCONNECTED"
    UNKNOWN = "UNKNOWN"


class StateMachine:
    """Connection state machine with validation."""

    def __init__(self):
        self._state = ConnectionState.INIT
        self._error = None
        self._state_callbacks = {}
        self._lock = asyncio.Lock()

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def error(self) -> Optional[ConnectionError]:
        return self._error

    def is_state(self, state: ConnectionState) -> bool:
        return self._state == state

    def on_state_change(self, state: ConnectionState, callback: Callable):
        """Register callback for state change."""
        if state not in self._state_callbacks:
            self._state_callbacks[state] = []
        self._state_callbacks[state].append(callback)

    async def transition(self, new_state: ConnectionState):
        """Transition to new state with validation."""
        async with self._lock:
            old_state = self._state

            # Validate state transition
            if not self._is_valid_transition(old_state, new_state):
                raise ValueError(f"Invalid transition: {old_state.value} -> {new_state.value}")

            self._state = new_state
            self._error = None

        # Trigger callbacks
        await self._trigger_callbacks(new_state)

    async def fail(self, error: ConnectionError):
        """Transition to FAILED state with error."""
        async with self._lock:
            self._state = ConnectionState.FAILED
            self._error = error

        await self._trigger_callbacks(ConnectionState.FAILED)

    def _is_valid_transition(self, from_state: ConnectionState, to_state: ConnectionState) -> bool:
        """Validate state transition."""
        valid_transitions = {
            ConnectionState.INIT: {ConnectionState.GATHERING, ConnectionState.FAILED},
            ConnectionState.GATHERING: {
                ConnectionState.SIGNALING,
                ConnectionState.FAILED,
                ConnectionState.CLOSED,
            },
            ConnectionState.SIGNALING: {
                ConnectionState.CHECKING,
                ConnectionState.FAILED,
                ConnectionState.CLOSED,
            },
            ConnectionState.CHECKING: {
                ConnectionState.CONNECTING,
                ConnectionState.SIGNALING,
                ConnectionState.FAILED,
                ConnectionState.CLOSED,
            },
            ConnectionState.CONNECTING: {
                ConnectionState.CONNECTED,
                ConnectionState.CHECKING,
                ConnectionState.FAILED,
                ConnectionState.CLOSED,
            },
            ConnectionState.CONNECTED: {ConnectionState.CLOSED, ConnectionState.FAILED},
            ConnectionState.FAILED: {ConnectionState.CLOSED},
            ConnectionState.CLOSED: set(),
        }

        return to_state in valid_transitions.get(from_state, set())

    async def _trigger_callbacks(self, state: ConnectionState):
        """Trigger all callbacks for state change."""
        callbacks = self._state_callbacks.get(state, [])
        for callback in callbacks:
            if inspect.iscoroutinefunction(callback):
                await callback()
            else:
                callback()

    def __repr__(self) -> str:
        error_str = f", error={self._error.value}" if self._error else ""
        return f"StateMachine(state={self._state.value}{error_str})"
