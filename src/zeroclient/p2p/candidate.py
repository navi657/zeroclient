"""
ICE Candidates management and prioritization.
"""

import asyncio
import random
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional


class CandidateType(Enum):
    """ICE candidate types."""

    HOST = "host"
    SRFLX = "srflx"  # server reflexive (from STUN)
    PRFLX = "prflx"  # peer reflexive


class CandidateState(Enum):
    """ICE candidate pair state."""

    FROZEN = "FROZEN"
    WAITING = "WAITING"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


@dataclass
class Candidate:
    """ICE Candidate."""

    ip: str
    port: int
    candidate_type: CandidateType
    priority: int = field(default=None)
    address_family: str = "IPv4"  # IPv4 or IPv6

    def __post_init__(self):
        if self.priority is None:
            self.priority = self._calculate_priority()

    def _calculate_priority(self) -> int:
        """Calculate candidate priority (higher = more preferred)."""
        type_preference = {
            CandidateType.HOST: 126,
            CandidateType.SRFLX: 100,
            CandidateType.PRFLX: 50,
        }

        # Basic priority calculation (simplified RFC 5245)
        type_pref = type_preference.get(self.candidate_type, 0)
        local_pref = (256 - self.port % 256) % 256
        component = 1

        return (type_pref << 24) + (local_pref << 8) + component

    def __eq__(self, other):
        if not isinstance(other, Candidate):
            return False
        return self.ip == other.ip and self.port == other.port

    def __hash__(self):
        return hash((self.ip, self.port))

    def __repr__(self) -> str:
        return f"Candidate({self.ip}:{self.port}, type={self.candidate_type.value}, pri={self.priority})"


@dataclass
class CandidatePair:
    """Pair of local and remote ICE candidates."""

    local: Candidate
    remote: Candidate
    state: CandidateState = CandidateState.FROZEN
    priority: int = field(default=None)
    rtt: Optional[float] = None
    last_success: Optional[datetime] = None
    failures: int = 0
    success_count: int = 0

    def __post_init__(self):
        if self.priority is None:
            self.priority = self._calculate_priority()

    def _calculate_priority(self) -> int:
        """Calculate pair priority (combination of both candidates)."""
        # Simplified pair priority (higher local pref first)
        return (self.local.priority << 16) + self.remote.priority

    def update_success(self, rtt: float):
        """Record a successful check and its round-trip time in seconds."""
        self.state = CandidateState.SUCCEEDED
        self.rtt = rtt
        self.last_success = datetime.now(timezone.utc)
        self.success_count += 1
        self.failures = 0

    def update_failure(self):
        """Update candidate pair on failed connectivity check."""
        self.failures += 1
        if self.failures >= 3:
            self.state = CandidateState.FAILED
        elif self.state == CandidateState.FROZEN:
            self.state = CandidateState.WAITING

    def is_working(self) -> bool:
        """Check if pair is in SUCCEEDED state."""
        return self.state == CandidateState.SUCCEEDED

    def __repr__(self) -> str:
        rtt_ms = f"{self.rtt * 1000:.1f}" if self.rtt is not None else "unknown"
        return (
            f"CandidatePair({self.local.ip}:{self.local.port} -> "
            f"{self.remote.ip}:{self.remote.port}, state={self.state.value}, rtt={rtt_ms}ms)"
        )


class CandidatePool:
    """Manages local and remote candidates."""

    def __init__(self):
        self.local_candidates: List[Candidate] = []
        self.remote_candidates: List[Candidate] = []
        self.candidate_pairs: List[CandidatePair] = []
        self._lock = asyncio.Lock()

    async def add_local_candidate(self, candidate: Candidate):
        """Add local candidate."""
        async with self._lock:
            if candidate not in self.local_candidates:
                self.local_candidates.append(candidate)
                # Create pairs with existing remote candidates
                await self._update_pairs()

    async def add_remote_candidate(self, candidate: Candidate):
        """Add remote candidate."""
        async with self._lock:
            if candidate not in self.remote_candidates:
                self.remote_candidates.append(candidate)
                # Create pairs with all local candidates
                await self._update_pairs()

    async def add_local_candidates(self, candidates: List[Candidate]):
        """Add multiple local candidates."""
        async with self._lock:
            for candidate in candidates:
                if candidate not in self.local_candidates:
                    self.local_candidates.append(candidate)
            await self._update_pairs()

    async def add_remote_candidates(self, candidates: List[Candidate]):
        """Add multiple remote candidates."""
        async with self._lock:
            for candidate in candidates:
                if candidate not in self.remote_candidates:
                    self.remote_candidates.append(candidate)
            await self._update_pairs()

    async def _update_pairs(self):
        """Update candidate pairs (called after adding candidates)."""
        new_pairs = []
        for local in self.local_candidates:
            for remote in self.remote_candidates:
                pair = CandidatePair(local=local, remote=remote)
                if pair not in self.candidate_pairs:
                    new_pairs.append(pair)

        # Add new pairs and sort by priority
        self.candidate_pairs.extend(new_pairs)
        self.candidate_pairs.sort(key=lambda p: p.priority, reverse=True)

    async def get_working_pairs(self) -> List[CandidatePair]:
        """Get all working candidate pairs."""
        async with self._lock:
            return [p for p in self.candidate_pairs if p.state == CandidateState.SUCCEEDED]

    async def get_best_pair(self) -> Optional[CandidatePair]:
        """Get best working candidate pair."""
        async with self._lock:
            working = [p for p in self.candidate_pairs if p.state == CandidateState.SUCCEEDED]
            if working:
                # Sort by success count and RTT
                working.sort(key=lambda p: (-p.success_count, p.rtt or float("inf")))
                return working[0]
        return None

    async def get_pairs_to_check(self) -> List[CandidatePair]:
        """Get candidate pairs to check (FROZEN or WAITING)."""
        async with self._lock:
            to_check = [
                p
                for p in self.candidate_pairs
                if p.state in (CandidateState.FROZEN, CandidateState.WAITING)
            ]
            # Randomize for simultaneous checks
            random.shuffle(to_check)
            return to_check[:10]  # Limit to 10 pairs per round

    async def update_pair_state(
        self,
        local_ip: str,
        local_port: int,
        remote_ip: str,
        remote_port: int,
        success: bool,
        rtt: Optional[float] = None,
    ):
        """Update candidate pair state after connectivity check."""
        async with self._lock:
            for pair in self.candidate_pairs:
                if (
                    pair.local.ip == local_ip
                    and pair.local.port == local_port
                    and pair.remote.ip == remote_ip
                    and pair.remote.port == remote_port
                ):
                    if success:
                        pair.update_success(rtt or 0)
                    else:
                        pair.update_failure()
                    break

    async def clear_remote(self):
        """Clear remote candidates and pairs."""
        async with self._lock:
            self.remote_candidates.clear()
            self.candidate_pairs.clear()

    def __repr__(self) -> str:
        return (
            f"CandidatePool(local={len(self.local_candidates)}, "
            f"remote={len(self.remote_candidates)}, pairs={len(self.candidate_pairs)})"
        )
