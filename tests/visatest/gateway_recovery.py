"""VXI-11 per-operation errors, cancellation and reconnection (test 26)."""

import select
import socket
import struct
import time
from contextlib import closing, contextmanager

from gateway_interrupt import _accept, _channel, _enable, _endpoint, _fixtures, _level, _poll, _raise, expect_stream_closed
from gateway_tshark import Trace, flow
from gateway_locking import LOCK_AWARE, _lock_request, _lock_response, _not_early, cleared_peer, partial_read_timeout
from gateway_gpib_decode import accepted_read, accepted_write
from gateway_p1_common import P1Bench, require_error
from gateway_rawrpc import (
    DOCMD_BUS_STATUS, DOCMD_SEND_COMMAND, VXI11_ASYNC_PROGRAM, VXI11_CORE_PROGRAM, IncompleteTest, RpcAcceptError, RpcClient,
    Vxi11Core, XdrReader, XdrWriter, bus_status, expect_read, fixture_id, send_interface_commands, write_all,
    decode_error,
)

def _abort(client: RpcClient, lid: int) -> int:
    return decode_error(client.call(VXI11_ASYNC_PROGRAM, 1, 1, struct.pack(">i", lid)))


def _invalid_links(p: P1Bench) -> None:
    core = p.core
    with p.peer(p.addresses[0]) as expired:
        pass
    # No intervening create_link: the just-destroyed ID cannot have been reused.
    lid = expired.lid
    for proc, name in LOCK_AWARE.items():
        reply = core.rpc.call(VXI11_CORE_PROGRAM, 1, proc, _lock_request(proc, lid, False, 0))
        _lock_response(proc, reply, 4)
        p.logger.info(f"destroyed link: {name} returned error 4")
    require_error(core.unlock(lid), 4, "unlock destroyed link")
    require_error(core.enable_srq(lid, False, b""), 4, "disable SRQ on destroyed link")
    require_error(core.destroy_link(lid), 4, "destroy already destroyed link")


def _unsupported(p: P1Bench) -> None:
    with p.peer(p.addresses[0]) as device, p.interface_link() as interface:
        require_error(p.core.docmd(device.lid, DOCMD_SEND_COMMAND, b"", 1)[0], 8, "device-link docmd")
        for proc in (16, 17):
            require_error(p.core.generic(interface.lid, proc), 8, "interface remote/local")
        require_error(p.core.readstb(interface.lid)[0], 8, "interface readstb")
        require_error(p.core.docmd(interface.lid, DOCMD_BUS_STATUS, b"\x00", 2)[0], 5, "invalid selector length")


def _no_listener(p: P1Bench) -> None:
    with p.interface_link() as interface:
        lid = interface.lid
        address = bus_status(p.core, lid, 8)
        # UNL and address only the gateway to talk. Do not select any external device.
        send_interface_commands(p.core, lid, bytes((0x3f, 0x40 | address)))
        try:
            error, size = p.core.device_write(lid, b"\n", end=True, io_timeout_ms=300)
            require_error(error, 17, "write with no listener (device I/O error)")
            if size:
                raise AssertionError(f"No listener accepted data, but size={size}")
        finally:
            send_interface_commands(p.core, lid, b"\x5f\x3f")


def _abort_operation(p: P1Bench, writing: bool) -> None:
    address = p.addresses[0]
    with p.peer(address) as device, p.link(p.interface) as unrelated, cleared_peer(p.core, device.lid):
        lid = device.lid
        write_all(p.core, lid, b"EOS\n", end=True)
        write_all(p.core, lid, b"SLOWWR 80\n" if writing else b"SLOWRD 80\n", end=True)
        body = XdrWriter()
        payload = bytes(range(96))
        if writing:
            write_all(p.core, lid, b"RAW? ", end=False)
            body.data.extend(struct.pack(">iIIi", lid, 2200, 0, 8))
            body.opaque(payload)
        else:
            write_all(p.core, lid, b"RAWRD? 96\n", end=True)
            body.data.extend(struct.pack(">iIIIii", lid, 98, 2200, 0, 0, 0))
        with RpcClient.connect(p.host, device.abort_port, 3) as abort:
            # Only the async program belongs on this channel; a harmless core
            # NULL RPC must not execute. This is an RPC rejection, not error 8.
            try:
                abort.call(VXI11_CORE_PROGRAM, 1, 0, b"")
            except RpcAcceptError as exc:
                if exc.status not in (1, 3):
                    raise
            else:
                raise AssertionError("Abort channel executed a core procedure")
            with p.peer(address) as expired:
                pass
            require_error(_abort(abort, expired.lid), 4, "abort destroyed link")
            require_error(p.core.lock(lid), 0, "lock before abort")
            start = time.monotonic_ns()
            xid = p.core.rpc.submit(VXI11_CORE_PROGRAM, 1, 11 if writing else 12, bytes(body.data))
            # Unlike unlock, a serial poll is abortable if active. It must not be
            # cancelled along with the transfer just because it was already queued.
            queued = p.core.rpc.submit(VXI11_CORE_PROGRAM, 1, 13, _lock_request(13, lid, False, 0))
            # Bounded time for the fixture to transfer a prefix. Confirm it
            # actually did so below; scheduling a client thread isn't evidence.
            ready, _, _ = select.select([p.core.rpc.sock], [], [], 0.30)
            if not ready:
                require_error(_abort(abort, unrelated.lid), 0, "abort unrelated valid link")
                ready, _, _ = select.select([p.core.rpc.sock], [], [], 0.05)
            if not ready:
                if p.tshark is not None:
                    p.tshark.aborts["write" if writing else "read"] = (flow(p.core.rpc.sock), flow(abort.sock), xid, lid)
                require_error(_abort(abort, lid), 0, "abort locked active link")
            response = XdrReader(p.core.rpc.receive(xid))
            _lock_response(13, p.core.rpc.receive(queued), 0)
            error = response.int()
            if writing:
                count = response.uint()
                total = len(payload)
            else:
                reason = response.int()
                data = response.opaque()
                expected = bytes((i * 37 + 11) & 0xff for i in range(96)) + b"\r\n"
                if not expected.startswith(data):
                    raise AssertionError(f"Aborted read corrupted the {len(data)}-byte prefix")
                count = len(data)
                total = len(expected)
                if (error == 15 and reason) or (error == 0 and reason != 5):
                    raise AssertionError(f"Read returned reason {reason} with error {error}")
            if response.remaining() or count > total:
                raise AssertionError(f"Invalid partial transfer response: {count} bytes")
            if error == 15:
                _not_early(start, 2200, "transfer before abort")
                raise IncompleteTest("transfer timed out before abort; keep it active and issue abort before its "
                                      "RPC timeout")
            if error == 0:
                if count != total:
                    raise AssertionError(f"Completed transfer reported only {count}/{total} bytes")
                raise IncompleteTest("transfer finished before abort; use a peer gated mid-transfer")
            if ready and error == 23:
                raise AssertionError("Transfer was cancelled before a same-link abort was issued")
            require_error(error, 23, "original transfer")
            if not 0 < count < total:
                raise IncompleteTest("no partial transfer remained at abort; gate the peer at a byte boundary")
            if writing:
                p.partial("partial-abort-write", count,
                          count=lambda trace: accepted_write(trace, address, payload, lead=b"RAW? "))
            else:
                p.partial("partial-abort-read", count, count=lambda trace: accepted_read(trace, address, expected))


@contextmanager
def _disconnect_channels(p, core, link, reset):
    with RpcClient.connect(p.host, link.abort_port, 3) as abort, _endpoint(core) as (listener, gateway):
        require_error(_abort(abort, link.lid), 0, "idle abort channel before disconnect")
        require_error(core.create_intr_chan(*listener.getsockname()), 0, "interrupt channel before disconnect")
        with _accept(listener, gateway) as callback:
            if p.tshark is not None:
                p.tshark.disconnects[reset] = flow(core.rpc.sock), flow(abort.sock), flow(callback)
            yield
            expect_stream_closed(callback, "interrupt channel after core disconnect")
            expect_stream_closed(abort.sock, "abort channel after core disconnect")
            if p.tshark is not None:
                # Keep the departed endpoint reserved while a fresh SRQ exercises subscription cleanup.
                with _fixtures(p, 1) as (interface, peers), _endpoint(p.core) as endpoint, _channel(p.core, endpoint) as rx:
                    lid = peers[0][1]
                    _enable(p.core, lid, b"fresh")
                    _raise(p.core, interface, lid)
                    rx.expect(b"fresh")
                    _poll(p.core, lid, 0x40)
                    _level(p.core, interface, 0)
                    p.tshark.probes[reset] = flow(rx.sock)


def _reconnect(p: P1Bench, reset: bool) -> None:
    resource = f"{p.interface},{p.addresses[0]}"
    with closing(Vxi11Core(p.host, 3)) as departing:
        locked = departing.create_link(resource, lock=True)
        require_error(departing.enable_srq(locked.lid, True, b"departing"), 0, "enable before disconnect")
        with p.link(resource) as witness, _disconnect_channels(p, departing, locked, reset):
            require_error(p.core.lock(witness.lid), 11, "witness observes old owner's lock")
            if reset:
                departing.rpc.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            departing.close()
            # Reacquisition proves lock release, independently of ID namespaces.
            require_error(p.core.lock(witness.lid, waitlock=True, lock_timeout_ms=1500), 0, "lock after disconnect")
            require_error(p.core.unlock(witness.lid), 0, "witness unlock")
            require_error(p.core.device_read(locked.lid, 0)[0], 4, "expired link before ID reuse")
    with p.connection() as fresh, p.link(resource, core=fresh, lock=True) as peer:
        write_all(fresh, peer.lid, b"EOS\n", end=True)
        write_all(fresh, peer.lid, b"*IDN?\n", end=True)
        expect_read(fresh, peer.lid, 64, fixture_id(p.addresses[0]), 4)


_WIRE_CHECKS = {
    "abort-reply-order": "Compare send order on a common capture clock: abort reply precedes original error 23",
    "disconnect-channels": "With active abort/interrupt channels, verify teardown/no stale callbacks on close and reset",
}


def assess_recovery_capture(p: P1Bench, trace: Trace) -> None:
    capture = p.tshark
    assert capture is not None
    for key, check in (("abort-reply-order", trace.abort_order), ("disconnect-channels", trace.disconnect_channels)):
        p.case(f"Ch.7 evidence: {key}", lambda: p.evidence(key, _WIRE_CHECKS[key], measured=lambda: check(capture)),
               bus=False)


def run_recovery(p: P1Bench) -> None:
    p.case("B.6 invalid/destroyed link matrix", lambda: _invalid_links(p))
    p.case("B.4/5 unsupported operations and parameter errors", lambda: _unsupported(p))
    p.case("IEEE 488.2 15.2 no-listener indication", lambda: _no_listener(p))
    p.case("B.6.27/30 read timeout reason and partial bytes", lambda: partial_read_timeout(p))
    for writing in (False, True):
        name = "write" if writing else "read"
        p.case(f"B.2.5/6.106–109 abort partial {name}", lambda writing=writing: _abort_operation(p, writing))
    for reset in (False, True):
        p.case(f"B.4.5 recovery after {'reset' if reset else 'orderly close'}", lambda reset=reset: _reconnect(p, reset))
    for key, check in (
        ("abort-reply-order", _WIRE_CHECKS["abort-reply-order"]),
        ("abort-exclusions", "Observe destroy_link, enable_srq and unlock are not cancelled; queued work is unaffected"),
        ("disconnect-channels", _WIRE_CHECKS["disconnect-channels"]),
        ("device-io-errors", "With a controllable peer, verify per-operation I/O error 17, independently of timeout"),
    ):
        if p.tshark is None or key not in _WIRE_CHECKS:
            p.case(f"Ch.7 evidence: {key}", lambda key=key, check=check: p.evidence(key, check), bus=False)
