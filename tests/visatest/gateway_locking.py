"""VXI-11 lock ownership, timeout and ordering cases (test 25)."""

import select
import struct
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager

from gateway_control import restore_idle_bus
from gateway_gpib_decode import accepted_read, accepted_write, serialized_reads
from gateway_p1_common import BenchUnsafe, P1Bench, require_error
from gateway_rawrpc import (
    DOCMD_BUS_STATUS,
    PORTMAP_PROGRAM,
    PORTMAP_VERSION,
    VXI11_CORE_PROGRAM,
    VXI11_CORE_VERSION,
    IncompleteTest,
    RpcAcceptError,
    Vxi11Core,
    Vxi11Error,
    XdrReader,
    XdrWriter,
    bus_status,
    decode_error,
    expect_read,
    fixture_id,
    write_all,
)
from gateway_tshark import flow

LOCK_AWARE = {
    11: "write",
    12: "read",
    13: "readstb",
    14: "trigger",
    15: "clear",
    16: "remote",
    17: "local",
    18: "lock",
    22: "docmd",
}
IO_MS = 1500


def _lock_request(proc: int, lid: int, wait: bool, lock_ms: int) -> bytes:
    # Generic procedures put lock_timeout first; read/write/docmd put io_timeout first.
    flags = int(wait)
    if proc == 18:
        return struct.pack(">iiI", lid, flags, lock_ms)
    if proc in (13, 14, 15, 16, 17):
        return struct.pack(">iiII", lid, flags, lock_ms, IO_MS)
    if proc == 11:
        return struct.pack(">iIIiI", lid, IO_MS, lock_ms, flags | 8, 0)
    if proc == 12:
        return struct.pack(">iIIIii", lid, 0, IO_MS, lock_ms, flags, 0)
    if proc == 22:
        selector = XdrWriter()
        selector.opaque(struct.pack(">H", 8))
        return struct.pack(
            ">iiIIiii", lid, flags, IO_MS, lock_ms, DOCMD_BUS_STATUS, 1, 2
        ) + bytes(selector.data)
    raise ValueError(f"No lock test vector for procedure {proc}")


def _lock_response(proc: int, reply: bytes, expected: int) -> None:
    r = XdrReader(reply)
    require_error(r.int(), expected, LOCK_AWARE[proc])
    if proc == 11 and r.uint() != 0:
        raise AssertionError("Empty write reported data transferred")
    if proc == 12:
        reason, data = r.int(), r.opaque()
        if data or (expected == 0 and reason != 1):
            raise AssertionError(
                "Zero-size read returned data or an incorrect success reason"
            )
    if proc == 13 and r.uint() > 255:
        raise AssertionError("Invalid status byte")
    if proc == 22:
        data = r.opaque()
        if expected == 0 and (len(data) != 2 or int.from_bytes(data, "big") > 30):
            raise AssertionError(
                "Bus Status did not return a valid address after release"
            )
    if r.remaining():
        raise AssertionError("Unexpected trailing lock test response data")


def _not_early(start: int, timeout_ms: int, what: str) -> None:
    elapsed_ns = time.monotonic_ns() - start
    if (
        elapsed_ns < timeout_ms * 1_000_000 * 0.9
    ):  # Allow a 10% margin for early completion
        raise AssertionError(
            f"{what}: timed out after {elapsed_ns / 1e6:.2f} ms, requested {timeout_ms} ms"
        )


@contextmanager
def cleared_peer(core: Vxi11Core, lid: int) -> Iterator[None]:
    require_error(core.generic(lid, 15), 0, "SDC setup")
    try:
        yield
    finally:
        if core.generic(lid, 15):
            raise BenchUnsafe(
                "Could not clear the fixture's I/O delays and pending data"
            )


def _wait_matrix(p: P1Bench, proc: int) -> None:
    resource = p.interface if proc == 22 else f"{p.interface},{p.addresses[0]}"
    with (
        p.connection() as rival,
        p.link(resource, lock=True) as owner,
        p.link(resource, core=rival) as other,
    ):
        for wait, timeout in ((False, 250), (True, 0), (True, 120)):
            args = _lock_request(proc, other.lid, wait, timeout)
            start = time.monotonic_ns()
            reply = rival.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                proc,
                args,
                io_timeout_ms=IO_MS + timeout,
            )
            _lock_response(proc, reply, 11)
            if wait and timeout:
                _not_early(start, timeout, LOCK_AWARE[proc])

        # Submit on the waiting core before unlocking on the owning connection.
        xid = rival.rpc.submit(
            VXI11_CORE_PROGRAM,
            VXI11_CORE_VERSION,
            proc,
            _lock_request(proc, other.lid, True, 1500),
        )
        ready, _, _ = select.select([rival.rpc.sock], [], [], 0.05)
        if ready:
            rival.rpc.receive(xid)
            raise AssertionError(
                f"{LOCK_AWARE[proc]} replied while another link still held the lock"
            )
        require_error(p.core.unlock(owner.lid), 0, "release during wait")
        _lock_response(proc, rival.rpc.receive(xid), 0)
        if proc == 18:
            require_error(rival.unlock(other.lid), 0, "release acquired lock")


def _ownership(p: P1Bench) -> None:
    resource = f"{p.interface},{p.addresses[0]}"
    with (
        p.connection() as rival,
        p.link(resource, lock=True) as owner,
        p.link(resource, core=rival) as other,
    ):
        require_error(p.core.lock(owner.lid), 11, "same-link relock")
        require_error(rival.unlock(other.lid), 12, "non-owner unlock")
        # B.6.95: changing the rival link's subscription is not device I/O
        # and must not require or transfer ownership of the device lock.
        require_error(
            rival.enable_srq(other.lid, True, b"rival"),
            0,
            "enable SRQ under another link's lock",
        )
        require_error(
            rival.enable_srq(other.lid, False, b""),
            0,
            "disable SRQ under another link's lock",
        )
        start = time.monotonic_ns()
        try:
            with p.link(resource, core=rival, lock=True, lock_timeout_ms=120):
                raise AssertionError(
                    "lock-on-create succeeded while another link held the lock"
                )
        except Vxi11Error as exc:
            require_error(exc.error, 11, "lock-on-create")
            _not_early(start, 120, "lock-on-create")
        require_error(p.core.unlock(owner.lid), 0, "owner unlock")
        require_error(rival.lock(other.lid), 0, "subsequent acquire")
        require_error(rival.unlock(other.lid), 0, "subsequent release")


def _ordering(p: P1Bench) -> None:
    with p.peer(p.addresses[0]) as link:
        rpc, lid = p.core.rpc, link.lid
        # No receive between submissions. Relock must see the first lock,
        # and a second unlock must see the first unlock's effect.
        lock = _lock_request(18, lid, False, 0)
        first = rpc.submit(VXI11_CORE_PROGRAM, 1, 18, lock)
        other = rpc.submit(PORTMAP_PROGRAM, PORTMAP_VERSION, 0, b"")
        tail = [
            rpc.submit(
                VXI11_CORE_PROGRAM,
                1,
                proc,
                lock if proc == 18 else struct.pack(">i", lid),
            )
            for proc in (18, 19, 19)
        ]
        replies = [rpc.receive(first)]
        try:
            null_reply = rpc.receive(other)
        except RpcAcceptError as exc:
            if exc.status not in (1, 2, 3):
                raise
            p.logger.info(
                "Other program not served on this core; checking that its rejection preserves core state"
            )
            null_reply = b""
        # Drain the pipeline before checking effects so an assertion cannot leave
        # an old reply in front of destroy_link on the same connection.
        replies.extend(rpc.receive(xid) for xid in tail)
        if null_reply:
            raise AssertionError("Unexpected payload on portmapper NULL reply")
        for reply, expected in zip(replies, (0, 11, 0, 12)):
            require_error(decode_error(reply), expected, "pipelined lock/unlock")
        require_error(p.core.readstb(lid)[0], 0, "core after unrelated NULL RPC")


def _overlap(p: P1Bench) -> None:
    resource = f"{p.interface},{p.addresses[0]}"
    with (
        p.connection() as rival,
        p.link(resource) as left,
        p.link(resource, core=rival) as right,
        cleared_peer(p.core, left.lid),
    ):
        write_all(p.core, left.lid, b"EOS\n", end=True)
        write_all(p.core, left.lid, b"SLOWRD 10\n", end=True)
        write_all(p.core, left.lid, b"RAWRD? 30\n", end=True)
        pending = [
            (
                core,
                core.rpc.submit(
                    VXI11_CORE_PROGRAM,
                    1,
                    12,
                    struct.pack(">iIIIii", lid, 16, 2000, 0, 0, 0),
                ),
            )
            for core, lid in ((p.core, left.lid), (rival, right.lid))
        ]
        if p.tshark is not None:
            p.tshark.overlap = [(flow(core.rpc.sock), xid) for core, xid in pending]
        records = []
        for core, xid in pending:
            r = XdrReader(core.rpc.receive(xid))
            require_error(r.int(), 0, "overlapping device reads")
            records.append((r.int(), r.opaque()))
            if r.remaining():
                raise AssertionError("Trailing bytes after overlapped read")
        stream = bytes((37 * i + 11) & 255 for i in range(30)) + b"\r\n"
        if sorted(records) != [(1, stream[:16]), (5, stream[16:])]:
            raise AssertionError(
                f"Overlapping reads did not return two intact serialized blocks: {records!r}"
            )
        address = p.addresses[0]
        p.bus_check(
            "same-target-order",
            lambda trace: serialized_reads(trace, address, stream, [16, 16]),
        )


def _cross_server(p: P1Bench) -> None:
    if not p.peer_server:
        p.logger.info(
            "Not applicable without a second configured LAN server (--gateway-peer-server)"
        )
        return
    address = p.addresses[0]
    with (
        closing(Vxi11Core(p.peer_server, 3)) as other,
        p.link(f"{p.interface},{address}", core=other) as remote,
    ):
        write_all(other, remote.lid, b"EOS\n", end=True)
        write_all(other, remote.lid, b"*IDN?\n", end=True)
        expect_read(other, remote.lid, 64, fixture_id(address), 4)
        with p.link(f"{p.interface},{address}", lock=True):
            require_error(other.lock(remote.lid), 11, "cross-server lock conflict")
        require_error(other.lock(remote.lid), 0, "cross-server lock release")
        require_error(other.unlock(remote.lid), 0, "cross-server cleanup")


def _io_timeout(p: P1Bench, mode: str) -> None:
    with p.peer(p.addresses[0]) as peer, cleared_peer(p.core, peer.lid):
        lid = peer.lid
        if mode == "read":
            write_all(p.core, lid, b"DELAYRD 1200\n", end=True)
            write_all(p.core, lid, b"*IDN?\n", end=True)
            start = time.monotonic_ns()
            error, reason, data = p.core.device_read(lid, 64, io_timeout_ms=120)
            if not error and data == fixture_id(p.addresses[0]) and reason == 4:
                _not_early(start, 120, mode)
                raise IncompleteTest(
                    "fixture released the read before the server timeout; gate the peer until after "
                    "the timeout"
                )
            require_error(error, 15, "delayed read")
            expected = fixture_id(p.addresses[0])
            problems = []
            if reason:
                problems.append(f"expected reason 0, got {reason} (0x{reason:08x})")
            if not expected.startswith(data):
                problems.append(
                    f"returned {len(data)} bytes {data!r}, not a prefix of {expected!r}"
                )
            if problems:
                raise AssertionError(f"Read timeout: {'; '.join(problems)}")
        else:
            # One long interbyte pause vs progress at intervals below the timeout.
            delay = 700 if mode == "stalled write" else 15
            write_all(p.core, lid, f"SLOWWR {delay}\n".encode(), end=True)
            payload = b"RAW? " + bytes(range(96))
            start = time.monotonic_ns()
            error, count = p.core.device_write(
                lid, payload, end=True, io_timeout_ms=120
            )
            if mode == "progressing write" and p.tshark is not None and error == 15:
                p.tshark.note_call("partial-timeout-write", p.core.rpc, 11, lid, 15)
            if not error and count == len(payload):
                _not_early(start, 120, mode)
                raise IncompleteTest(
                    "fixture completed the write before the server timeout; gate the peer until "
                    "after the timeout"
                )
            require_error(error, 15, mode)
            if not 0 <= count < len(payload):
                raise AssertionError(
                    f"Write timeout reported an impossible partial size: {count}"
                )
            p.logger.info(f"{mode}: RPC accepted {count:d}/{len(payload):d} bytes")
        _not_early(start, 120, mode)
        if mode == "progressing write":
            if not count:
                raise IncompleteTest(
                    "no write bytes arrived before timeout; stage a byte, then gate the next byte "
                    "past the timeout"
                )
            address = p.addresses[0]
            p.partial(
                "partial-timeout-write",
                count,
                count=lambda trace: accepted_write(trace, address, payload),
            )


def partial_read_timeout(p: P1Bench) -> None:
    with p.peer(p.addresses[0]) as peer, cleared_peer(p.core, peer.lid):
        write_all(p.core, peer.lid, b"EOS\n", end=True)
        write_all(p.core, peer.lid, b"SLOWRD 40\n", end=True)
        write_all(p.core, peer.lid, b"RAWRD? 64\n", end=True)
        start = time.monotonic_ns()
        error, reason, data = p.core.device_read(peer.lid, 66, io_timeout_ms=240)
        if p.tshark is not None and error == 15:
            p.tshark.note_call("partial-timeout-read", p.core.rpc, 12, peer.lid, 15)
        _not_early(start, 240, "partial read")
        stream = bytes((37 * i + 11) & 255 for i in range(64)) + b"\r\n"
        if error == 0 and reason == 5 and data == stream:
            raise IncompleteTest(
                "fixture stream finished before the rounded timeout; gate the peer after a prefix"
            )
        require_error(error, 15, "partial read")
        if reason or not stream.startswith(data) or len(data) >= len(stream):
            raise AssertionError(
                f"Partial read timeout reason {reason}, unexpected data {data!r}"
            )
        if not data:
            raise IncompleteTest(
                "no read prefix arrived before timeout; stage a prefix, then gate the peer"
            )
        address = p.addresses[0]
        p.partial(
            "partial-timeout-read",
            len(data),
            count=lambda trace: accepted_read(trace, address, stream),
        )


def run_locking(p: P1Bench) -> None:
    p.case(
        "B.6.3–7/71–81 lock ownership across independent connections",
        lambda: _ownership(p),
    )
    with p.interface_link() as interface:
        ren = bus_status(p.core, interface.lid, 1)
        try:
            for proc, name in LOCK_AWARE.items():
                p.case(
                    f"B.4.3 {name}: lock rejection, timeout and release during wait",
                    lambda proc=proc: _wait_matrix(p, proc),
                )
        finally:
            restore_idle_bus(p, interface.lid, ren)
    p.case("B.2.2–3 core FIFO and program isolation", lambda: _ordering(p))
    p.case(
        "B.2.4 concurrent same-target I/O",
        lambda: _overlap(p),
        checks=("same-target-order",),
    )
    for mode in ("read", "stalled write", "progressing write"):
        p.case(
            f"B.4.2/B.6.19/27 {mode} timeout lower bound",
            lambda mode=mode: _io_timeout(p, mode),
        )
    order = "Correlate overlapping same-target I/O on independent cores with noninterleaved bus actions"
    p.case(
        "B.2.4 same-target serialization",
        lambda: p.evidence(
            "same-target-order",
            order,
            measured=p.bus_result("same-target-order", order),
        ),
        bus=False,
    )
    if p.peer_server:
        p.case("B.4.1 multiple servers", lambda: _cross_server(p))
    else:
        p.logger.info("N/A cross-server case: no second LAN server configured")
    p.case(
        "IEEE 488.2 15.2 timeout disable",
        lambda: p.evidence(
            "timeout-disable",
            "Verify bounded stall/release and recovery if a LAN timeout-disable facility exists, "
            "otherwise document non-applicability",
        ),
        bus=False,
    )
