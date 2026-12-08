"""
P2P Diagnostic CLI

Command-line tool for testing P2P networking and NAT traversal.
"""

import asyncio
import json
import logging
import sys
from typing import Optional

from zeroclient.p2p import ConnectionState, P2PConnection

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


async def diagnose_stun():
    """Diagnose STUN connectivity."""
    print("\n" + "=" * 60)
    print("STUN DIAGNOSIS")
    print("=" * 60)

    try:
        conn = P2PConnection()
        candidates = await conn.gather_candidates()

        print("\nLocal candidates:")
        for c in candidates:
            print(f"  {c.ip}:{c.port} ({c.candidate_type.value})")

        if conn.transport:
            local_addr = conn.transport.get_local_addr()
            print(f"\nSocket bound to: {local_addr[0]}:{local_addr[1]}")

        print("\n✓ STUN diagnosis complete")
        await conn.close()

    except Exception as e:
        print(f"\n✗ STUN diagnosis failed: {e}")
        return False

    return True


async def diagnose_connectivity(local_port: int = 5555, remote_addr: Optional[tuple] = None):
    """Diagnose connectivity checks."""
    print("\n" + "=" * 60)
    print("CONNECTIVITY DIAGNOSIS")
    print("=" * 60)

    try:
        conn = P2PConnection(local_bind_port=local_port)
        await conn.gather_candidates()

        print(f"\nBound to: {conn.transport.get_local_addr()}")
        print(f"Local candidates: {len(conn.local_candidates)}")

        if remote_addr:
            from zeroclient.p2p.candidate import Candidate, CandidateType

            remote_candidate = Candidate(
                ip=remote_addr[0],
                port=remote_addr[1],
                candidate_type=CandidateType.HOST,
            )
            await conn.candidate_pool.add_remote_candidate(remote_candidate)

            pairs = await conn.candidate_pool.get_pairs_to_check()
            print(f"Candidate pairs: {len(pairs)}")

            for pair in pairs:
                print(f"  {pair}")

        await conn.close()
        print("\n✓ Connectivity diagnosis complete")

    except Exception as e:
        print(f"\n✗ Connectivity diagnosis failed: {e}")
        return False

    return True


async def demo_p2p_flow():
    """Demonstrate full P2P connection flow."""
    print("\n" + "=" * 60)
    print("P2P CONNECTION FLOW DEMO")
    print("=" * 60)

    try:
        print("\n1. Initializing connection...")
        conn = P2PConnection()

        print("2. Gathering candidates...")
        candidates = await conn.gather_candidates()
        print(f"   Found {len(candidates)} candidates")

        print("3. Creating offer...")
        offer = await conn.create_offer()
        print(f"   Session ID: {offer['session_id'][:16]}...")
        print(f"   Candidates in offer: {len(offer['candidates'])}")

        print("\n4. Simulating remote peer...")
        print("   (In real scenario, offer would be sent to remote peer)")

        print("\n5. Setting remote offer...")
        mock_remote_offer = {
            "session_id": offer["session_id"],
            "peer_id": offer["peer_id"],
            "auth_token": offer["auth_token"],
            "candidates": [
                {
                    "ip": "192.168.1.100",
                    "port": 5555,
                    "type": "host",
                }
            ],
        }
        await conn.set_remote_offer(mock_remote_offer)

        print("6. Creating answer...")
        answer = await conn.create_answer()
        print(f"   Answer: {json.dumps(answer, indent=2)}")

        print("\n7. Connection info:")
        info = conn.get_connection_info()
        for key, value in info.items():
            print(f"   {key}: {value}")

        print("\n✓ P2P connection flow demo complete")
        await conn.close()

    except Exception as e:
        print(f"\n✗ P2P connection flow failed: {e}")
        import traceback

        traceback.print_exc()
        return False

    return True


async def test_protocol():
    """Test P2P protocol packet serialization."""
    print("\n" + "=" * 60)
    print("PROTOCOL TEST")
    print("=" * 60)

    try:
        import uuid

        from zeroclient.p2p.protocol import P2PPacket, PacketType

        print("\n1. Creating packet...")
        session_id = uuid.uuid4().bytes
        peer_id = uuid.uuid4().bytes
        secret = b"test_secret_1234567890"

        packet = P2PPacket(
            packet_type=PacketType.CONNECTIVITY_CHECK,
            session_id=session_id,
            peer_id=peer_id,
            sequence=1,
            payload=b"test payload",
        )
        print(f"   {packet}")

        print("2. Serializing packet...")
        serialized = packet.serialize(secret)
        print(f"   Serialized size: {len(serialized)} bytes")

        print("3. Deserializing packet...")
        deserialized = P2PPacket.deserialize(serialized, secret)
        print(f"   {deserialized}")

        print("4. Verifying packet integrity...")
        assert deserialized.packet_type == packet.packet_type
        assert deserialized.session_id == packet.session_id
        assert deserialized.peer_id == packet.peer_id
        assert deserialized.sequence == packet.sequence
        assert deserialized.payload == packet.payload
        print("   ✓ All fields match")

        print("\n✓ Protocol test passed")

    except Exception as e:
        print(f"\n✗ Protocol test failed: {e}")
        import traceback

        traceback.print_exc()
        return False

    return True


async def test_state_machine():
    """Test connection state machine."""
    print("\n" + "=" * 60)
    print("STATE MACHINE TEST")
    print("=" * 60)

    try:
        from zeroclient.p2p.state import ConnectionError, ConnectionState, StateMachine

        print("\n1. Creating state machine...")
        sm = StateMachine()
        print(f"   Initial state: {sm.state.value}")

        print("2. Valid transitions...")
        transitions = [
            ConnectionState.GATHERING,
            ConnectionState.SIGNALING,
            ConnectionState.CHECKING,
            ConnectionState.CONNECTING,
            ConnectionState.CONNECTED,
            ConnectionState.CLOSED,
        ]

        for target_state in transitions:
            await sm.transition(target_state)
            print(f"   ✓ {sm.state.value}")

        print("\n3. Testing invalid transition...")
        sm2 = StateMachine()
        try:
            await sm2.transition(ConnectionState.CONNECTED)  # INIT -> CONNECTED invalid
            print("   ✗ Should have raised error")
        except ValueError as e:
            print(f"   ✓ Correctly rejected: {e}")

        print("\n✓ State machine test passed")

    except Exception as e:
        print(f"\n✗ State machine test failed: {e}")
        import traceback

        traceback.print_exc()
        return False

    return True


async def show_help():
    """Show CLI help."""
    print("""
P2P NAT Traversal Diagnostic Tool

Usage: python -m p2p.cli <command> [options]

Commands:
  diagnose              - Run full diagnostic suite
  stun                  - Test STUN connectivity
  connectivity          - Test connectivity checks
  protocol              - Test packet serialization
  state                 - Test state machine
  demo                  - Demonstrate P2P flow
  help                  - Show this help

Examples:
  python -m p2p.cli diagnose
  python -m p2p.cli stun
  python -m p2p.cli connectivity --port 5555
  python -m p2p.cli demo
""")


async def main():
    """Main CLI entry point."""
    if len(sys.argv) < 2:
        cmd = "help"
    else:
        cmd = sys.argv[1].lower()

    print("P2P NAT Traversal - Diagnostic Tool")
    print("Version 0.1.0")

    try:
        if cmd == "diagnose":
            results = []
            results.append(("STUN", await diagnose_stun()))
            results.append(("Protocol", await test_protocol()))
            results.append(("State Machine", await test_state_machine()))

            print("\n" + "=" * 60)
            print("DIAGNOSIS SUMMARY")
            print("=" * 60)
            for name, result in results:
                status = "✓ PASS" if result else "✗ FAIL"
                print(f"  {name}: {status}")

        elif cmd == "stun":
            await diagnose_stun()

        elif cmd == "connectivity":
            port = 5555
            if "--port" in sys.argv:
                idx = sys.argv.index("--port")
                if idx + 1 < len(sys.argv):
                    port = int(sys.argv[idx + 1])
            await diagnose_connectivity(local_port=port)

        elif cmd == "protocol":
            await test_protocol()

        elif cmd == "state":
            await test_state_machine()

        elif cmd == "demo":
            await demo_p2p_flow()

        elif cmd == "help":
            await show_help()

        else:
            print(f"Unknown command: {cmd}")
            await show_help()

    except KeyboardInterrupt:
        print("\n\nInterrupted by user")
    except Exception as e:
        print(f"\nError: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
