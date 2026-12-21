"""VXI-11.2 interrupt callbacks and serial polls on an isolated fixture bus."""

import logging
import re
import select
import socket
import struct
import time
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace

from gateway_gpib_decode import GpibTrace, Poll, parse_address
from gateway_logic_analyzer import IncompleteCapture
from gateway_p1_common import BenchUnsafe, P1Bench, require_error
from gateway_rawrpc import (
    READ_CHR,
    READ_END,
    IncompleteTest,
    RpcError,
    Vxi11Error,
    XdrReader,
    bus_status,
    expect_read,
    fixture_id,
    write_all,
)

_PROGRAM = 0x0607B1
_WAIT = 3.0
_QUIET = 0.25
_OVERLAP_CAPTURE_TAIL_S = 0.5
_MAX_RECORD = 4096
_A, _B, _INTERFACE = b"A\0srq", b"B\0irq\xff", b"interface\0"
_RQS = 0x40


def _identity(core, lid, command):
    write_all(core, lid, command, end=True)
    error, reason, data = core.device_read(lid, 256, term_char=10, io_timeout_ms=1000)
    if error == 15 and not data:
        return b""
    require_error(error, 0, "read instrument identity")
    if not reason & (READ_END | READ_CHR):
        raise AssertionError(f"Incomplete instrument identity: {data!r}")
    return data.strip()


def identify_srq_peers(p: P1Bench) -> tuple[list[str], tuple[str, bytes] | None]:
    fixtures = []
    hp_peer = None
    for address in dict.fromkeys(p.addresses):
        with p.peer(address) as link:
            identity = _identity(p.core, link.lid, b"*IDN?\n")
            if identity == fixture_id(address).strip():
                write_all(p.core, link.lid, b"EOS\n", end=True)
                write_all(p.core, link.lid, b"*IDN?\n", end=True)
                expect_read(p.core, link.lid, 64, fixture_id(address), READ_END)
                fixtures.append(address)
                continue
            fields = identity.upper().split(b",")
            if (
                len(fields) >= 2
                and fields[0] == b"HEWLETT-PACKARD"
                and fields[1] in (b"66332A", b"6634B")
            ):
                model = fields[1]
            else:
                if not identity:
                    identity = _identity(p.core, link.lid, b"*ID?\n")
                if not re.fullmatch(rb"HP859[0-9][A-Z]?", identity.upper()):
                    raise IncompleteTest(
                        f"{address}: unsupported SRQ instrument {identity!r}; use an ieee488_device fixture "
                        "or a supported HP 66332A/6634B/859x peer"
                    )
                model = b"HP859"
            if hp_peer is None:
                hp_peer = address, model
            p.logger.info(
                f"{address}: identified SRQ peer {identity.decode('ascii', errors='backslashreplace')}"
            )
    if not fixtures:
        raise IncompleteTest(
            "add an ieee488_device firmware fixture address with -a for test 24"
        )
    return fixtures, hp_peer


def _handle(record: bytes) -> bytes:
    r = XdrReader(record)
    r.uint()  # xid: a one-way call, never replied to
    header = tuple(r.uint() for _ in range(5))
    if header != (0, 2, _PROGRAM, 1, 30):
        raise RpcError(
            f"Expected RPC v2 CALL to DEVICE_INTR v1 device_intr_srq; got {header}"
        )
    for _ in range(2):  # opaque_auth credential and verifier
        r.uint()
        r.opaque()
    handle = r.opaque()
    if len(handle) > 40 or r.remaining():
        raise RpcError("Unexpected device_intr_srq argument data")
    return handle


def _ready(sock, deadline):
    remaining = deadline - time.monotonic()
    return remaining > 0 and bool(select.select([sock], [], [], remaining)[0])


def _record(sock):
    deadline = time.monotonic() + _WAIT

    def exact(size):
        data = bytearray()
        while len(data) < size:
            if not _ready(sock, deadline):
                raise RpcError("Interrupt RPC record did not finish in time")
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise RpcError("Interrupt channel closed during callback")
            data.extend(chunk)
        return data

    record = bytearray()
    for _ in range(64):
        (marker,) = struct.unpack(">I", exact(4))
        size = marker & 0x7FFFFFFF
        if size > _MAX_RECORD - len(record):
            raise RpcError("Interrupt RPC record exceeds receiver limit")
        record.extend(exact(size))
        if marker & 0x80000000:
            return bytes(record)
    raise RpcError("Interrupt RPC exceeds fragment limit")


class _Callbacks:
    def __init__(self, sock, udp, gateway):
        self.sock, self.udp, self.gateway = sock, udp, gateway

    def expect(self, *handles, quiet=None):
        """One arrival window for the whole multiset, then check for duplicates."""
        missing = Counter(handles)
        quiet = _QUIET if quiet is None else quiet
        deadline = time.monotonic() + (_WAIT if missing else quiet)
        while _ready(self.sock, deadline):
            if self.udp:
                record, peer = self.sock.recvfrom(_MAX_RECORD + 1)
                if peer[0] != self.gateway:
                    continue
                if len(record) > _MAX_RECORD:
                    raise RpcError("Oversize interrupt datagram")
            else:
                record = _record(self.sock)
            handle = _handle(record)
            if not missing[handle]:
                raise AssertionError(
                    f"Unexpected interrupt handle {handle!r}; still expected {dict(missing)}"
                )
            missing[handle] -= 1
            if not missing[handle]:
                del missing[handle]
            if not missing:
                deadline = time.monotonic() + quiet
        if missing:
            if self.udp:
                raise IncompleteTest(
                    f"Missing UDP callback(s) {dict(missing)}; allow gateway-to-host UDP and "
                    "check the capture for packet loss"
                )
            raise AssertionError(f"Missing interrupt callback(s): {dict(missing)}")


@contextmanager
def _endpoint(core, udp=False):
    # Use the *connected* core's route, not a wildcard, DNS or a user-supplied callback address.
    core_sock = core.rpc.sock
    if core_sock.family != socket.AF_INET:
        raise IncompleteTest(
            "interrupt callbacks require an IPv4 core connection; connect to the gateway over IPv4"
        )
    with socket.socket(
        socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
    ) as listener:
        listener.bind((core_sock.getsockname()[0], 0))
        if not udp:
            listener.listen(1)
        yield listener, core_sock.getpeername()[0]


def _accept(listener, gateway):
    deadline = time.monotonic() + _WAIT
    while _ready(listener, deadline):
        conn, peer = listener.accept()
        if peer[0] == gateway:
            return conn
        conn.close()
    raise AssertionError("Gateway reported successful TCP create but did not connect")


def _restore(operation, *args, **kwargs):
    try:
        operation(*args, **kwargs)
    except (AssertionError, OSError, RpcError, Vxi11Error) as exc:
        raise BenchUnsafe(
            f"Interrupt test cleanup could not confirm {operation.__name__}: {exc}"
        ) from exc


def _destroy(core):
    require_error(core.destroy_intr_chan(), 0, "destroy_intr_chan")


def expect_stream_closed(sock, name):
    if not _ready(sock, time.monotonic() + _WAIT):
        raise BenchUnsafe(f"{name}: TCP stream still open at cleanup deadline")
    try:
        extra = sock.recv(1)
    except ConnectionResetError:
        return  # Both orderly closure and a reset release the stream.
    if extra:
        raise AssertionError(f"{name}: unexpected data before TCP teardown")


@contextmanager
def _channel(core, endpoint, udp=False):
    listener, gateway = endpoint
    error = core.create_intr_chan(*listener.getsockname(), family=int(udp))
    if udp and error == 8:
        logging.getLogger(__name__).info(
            "Optional UDP interrupt transport unsupported (error 8)"
        )
        yield None
        return
    require_error(error, 0, "create_intr_chan(UDP)" if udp else "create_intr_chan(TCP)")
    with ExitStack() as stack:
        try:
            sock = listener if udp else stack.enter_context(_accept(listener, gateway))
            yield _Callbacks(sock, udp, gateway)
        finally:
            _restore(_destroy, core)
        if not udp:
            expect_stream_closed(sock, "destroy_intr_chan")


def _reject_create(core, address, error, **params):
    result = core.create_intr_chan(*address, **params)
    try:
        require_error(result, error, f"create_intr_chan({params})")
    finally:
        if result == 0:
            _restore(_destroy, core)


def _setup(p):
    core = p.core
    require_error(core.destroy_intr_chan(), 6, "destroy_intr_chan without channel")
    with _endpoint(core) as endpoint:
        listener, _ = endpoint
        for unsupported in ({"family": 2}, {"program": _PROGRAM + 1}, {"version": 2}):
            _reject_create(core, listener.getsockname(), 8, **unsupported)
        # Reserve a port on our own core-facing IP, deliberately without listening.
        with socket.socket() as reserved:
            reserved.bind((listener.getsockname()[0], 0))
            _reject_create(core, reserved.getsockname(), 6)
        with _channel(core, endpoint) as callbacks:
            require_error(
                core.create_intr_chan(*listener.getsockname()),
                29,
                "duplicate create_intr_chan",
            )
            callbacks.expect()
        require_error(core.destroy_intr_chan(), 6, "destroy_intr_chan after destroy")


def _level(core, interface, expected):
    deadline = time.monotonic() + _WAIT
    while True:
        actual = bus_status(core, interface, 2)
        if actual == expected:
            return
        if actual not in (0, 1) or time.monotonic() >= deadline:
            raise AssertionError(f"Bus Status SRQ expected {expected}, got {actual}")
        time.sleep(0.01)


def _poll(core, lid, expected, *, mask=0xFF):
    error, stb = core.readstb(lid)
    require_error(error, 0, f"device_readstb link {lid}")
    if stb & mask != expected:
        masked = f" under mask {mask:#04x}" if mask != 0xFF else ""
        raise AssertionError(
            f"Serial poll link {lid}: expected {expected:#04x}{masked}, got {stb:#04x}"
        )


def _enable(core, lid, handle, enabled=True):
    require_error(
        core.enable_srq(lid, enabled, handle), 0, f"device_enable_srq({lid}, {enabled})"
    )


def _raise(core, interface, lid):
    write_all(core, lid, b"SRQ\n", end=True)
    _level(core, interface, 1)


@contextmanager
def _fixtures(p, count, hp_peer=None):
    addresses = list({fixture_id(addr): addr for addr in p.addresses}.values())
    if len(addresses) + (hp_peer is not None) < count:
        raise IncompleteTest(
            f"requires {count} distinct addressed IEEE-488.1 requesters; add another fixture "
            "or supported HP peer and include its address with -a"
        )
    core = p.core
    with p.interface_link() as interface, ExitStack() as links, ExitStack() as reset:
        peers = []
        for address in addresses[:count]:
            link = links.enter_context(p.peer(address))
            reply = fixture_id(address)
            write_all(core, link.lid, b"*IDN?\n", end=True)
            expect_read(core, link.lid, len(reply) + 1, reply, READ_END)
            peers.append((address, link.lid))
        reset.callback(_restore, _level, core, interface.lid, 0)
        for _, lid in peers:
            reset.callback(_restore, write_all, core, lid, b"*CLS\n", end=True)
            reset.callback(_restore, _enable, core, lid, b"", False)
            write_all(core, lid, b"*CLS\n", end=True)
        if len(peers) < count and hp_peer is not None:
            address, model = hp_peer
            link = links.enter_context(p.peer(address))
            lid = link.lid
            # Use the same SRQ stimuli as the VISA SRQ tests, without resetting the instrument.
            clear = (
                (b"RQS 0\n", b"CLS\n")
                if model == b"HP859"
                else (b"*SRE 0\n", b"*CLS\n")
            )
            reset.callback(_restore, _enable, core, lid, b"", False)
            for command in reversed(clear):
                reset.callback(_restore, write_all, core, lid, command, end=True)
            for command in clear:
                write_all(core, lid, command, end=True)
            peers.append((address, lid))
        _level(core, interface.lid, 0)
        yield interface.lid, peers


@contextmanager
def _pending_id(core, address, lid):
    reply = fixture_id(address)
    write_all(core, lid, b"*IDN?\n", end=True)  # Fixture bit 0: a reply is pending.
    try:
        yield
    finally:
        _restore(expect_read, core, lid, len(reply) + 1, reply, READ_END)


def _serial_poll(p):
    core = p.core
    with _fixtures(p, 1) as (interface, peers):
        address, lid = peers[0]
        _poll(core, lid, 0)
        _raise(core, interface, lid)
        with _pending_id(core, address, lid):
            error, _ = core.readstb(interface)
            if p.tshark is not None:
                p.tshark.note_call(
                    "interrupt.serial_poll_trace: interface poll",
                    core.rpc,
                    13,
                    interface,
                    8,
                )
            require_error(error, 8, "device_readstb(interface) while SRQ high")
            _level(core, interface, 1)
            _poll(core, lid, 0x41)
            _level(core, interface, 0)
            _poll(core, lid, 0x01)
        _poll(core, lid, 0)
    p.bus_check(
        "interrupt.serial_poll_sequence", lambda trace: _poll_sequence(trace, address)
    )
    # IEEE 488.1 SR: the requester holds SRQ until polled, and releases it as it sends the RQS status byte.
    p.bus_check(
        "interrupt.serial_poll_srq",
        lambda trace: _srq_sequence(
            trace,
            "serial poll",
            [(False, False), (True, False), (False, False), (False, False)],
            assertions=1,
        ),
    )


def _srq_sequence(
    trace: GpibTrace,
    label: str,
    expected: list[tuple[bool, bool]],
    *,
    assertions: int | None = None,
) -> None:
    """Compare SRQ before and after each decoded serial poll, and optionally the SRQ assertion count."""
    polls = trace.srq_polls()
    actual = [(poll.srq_before, poll.srq_after) for poll in polls]

    def shown(pairs):
        return ", ".join(
            f"{'H' if before else 'L'}{'H' if after else 'L'}"
            for before, after in pairs
        )

    if actual != expected:
        raise AssertionError(
            f"{label}: SRQ before/after each poll is [{shown(actual)}], expected [{shown(expected)}] "
            "(H = asserted)"
        )
    if assertions is not None and (count := trace.assertions("SRQ")) != assertions:
        raise AssertionError(
            f"{label}: SRQ asserted {count} times, expected {assertions}"
        )


def _poll_sequence(trace: GpibTrace, address: str) -> None:
    """Every poll addresses the device, RQS is acknowledged, and interface error 8 polls nothing."""
    device = parse_address(address)
    expected = [(device, status) for status in (0x00, 0x41, 0x01, 0x00)]
    polls = trace.polls()
    if polls != expected:

        def name(talker):
            return (
                "?"
                if talker is None
                else ",".join(str(part) for part in talker if part is not None)
            )

        shown = ", ".join(f"{name(talker)}: {status:02x}" for talker, status in polls)
        raise AssertionError(
            f"decoded serial polls are [{shown}], expected {address}: 00, 41, 01, 00"
        )


def _gates(p):
    core = p.core
    with _fixtures(p, 1) as (interface, peers), _endpoint(core) as endpoint:
        _, lid = peers[0]
        _enable(core, lid, _A)
        _raise(core, interface, lid)  # No channel: this event must not be replayed.
        with _channel(core, endpoint) as rx:
            rx.expect()
            _enable(core, lid, _B)  # Already enabled; replace handle but don't notify.
            rx.expect()
            _poll(core, lid, 0x40)
            _level(core, interface, 0)
            _raise(core, interface, lid)
            rx.expect(_B)
            _enable(core, lid, _B, False)
            _poll(core, lid, 0x40)
            _level(core, interface, 0)
            _raise(core, interface, lid)
            rx.expect()
            _enable(core, lid, _A)  # Previously disabled, line already asserted.
            rx.expect(_A)
            _poll(core, lid, 0x40)
            _level(core, interface, 0)
        _raise(core, interface, lid)  # Destroy does not reset the enable state.
        listener, gateway = endpoint
        deadline = time.monotonic() + _QUIET
        while _ready(listener, deadline):
            conn, peer = listener.accept()
            with conn:
                if peer[0] == gateway:
                    raise AssertionError("Gateway reconnected without create_intr_chan")
        with _channel(core, endpoint) as rx:
            rx.expect()
            _poll(core, lid, 0x40)
            _level(core, interface, 0)
            _raise(core, interface, lid)
            rx.expect(_A)
    # Five requests, four acknowledged by a poll; the last is cleared by *CLS on exit.
    p.bus_check(
        "interrupt.gates_srq",
        lambda trace: _srq_sequence(
            trace, "SRQ gates", [(True, False)] * 4, assertions=5
        ),
    )


def _overlap_cleanup_seen(trace: GpibTrace, address_a: str) -> bool:
    """Distinguish A's final addressed *CLS from the identical write during setup."""
    a = parse_address(address_a)
    past_setup = False
    message = bytearray()
    for byte in trace.data:
        if byte.poll:
            past_setup = True
        elif a in byte.listeners:
            message.append(byte.value)
            if byte.eoi:
                if past_setup and message == b"*CLS\n":
                    return True
                if message == b"SRQ\n":
                    past_setup = True
                message.clear()
    return False


def _overlap_polls(
    trace: GpibTrace, address_a: str, address_b: str, *, hp: bool
) -> None:
    """Check observable polls first; only a missing suffix needs the cleanup marker."""
    a, b = parse_address(address_a), parse_address(address_b)
    expected = [
        Poll(b, 0, True, True),
        Poll(a, _RQS, True, True),
        Poll(a, 0, True, True),
        Poll(b, _RQS if hp else 0x41, True, False),
        Poll(b, 0 if hp else 0x01, False, False),
        Poll(a, 0, True, True),
        Poll(b, _RQS, True, False),
    ]
    polls = trace.srq_polls()
    for i, (actual, wanted) in enumerate(zip(polls, expected), 1):
        # HP peers may set model-specific status bits; only RQS is controlled.
        observed = (
            replace(actual, status=actual.status & _RQS)
            if hp and wanted.talker == b
            else actual
        )
        if observed != wanted:
            raise AssertionError(
                f"two requesters: poll {i} was {actual}, expected {wanted}"
            )
    if len(polls) == len(expected):
        return
    detail = f"two requesters: captured {len(polls)} of {len(expected)} expected polls"
    if len(polls) < len(expected) and not _overlap_cleanup_seen(trace, address_a):
        raise IncompleteCapture(
            f"{detail}; no final *CLS to {address_a} in the trace. "
            "Repeat with a capture covering fixture cleanup"
        )
    raise AssertionError(detail)


def _overlap(p, hp_peer=None):
    core = p.core
    with (
        _fixtures(p, 2, hp_peer) as (interface, peers),
        _endpoint(core) as endpoint,
        _channel(core, endpoint) as rx,
    ):
        (address_a, a), (address_b, b) = peers
        hp_model = hp_peer[1] if hp_peer and address_b == hp_peer[0] else None
        mask = _RQS if hp_model else 0xFF
        stimulus = b"SRQ\n"
        if hp_model == b"HP859":
            write_all(core, b, b"RQS 40\n", end=True)
            stimulus = b"SRQ 8\n"
        elif hp_model:
            write_all(core, b, b"*ESE 254\n", end=True)
            write_all(core, b, b"*SRE 32\n", end=True)
            stimulus = b"bla\n"
        _level(core, interface, 0)
        _enable(core, a, _A)
        _enable(core, b, _B)
        _enable(core, interface, _INTERFACE)
        rx.expect()
        _raise(core, interface, a)
        rx.expect(
            _A, _B, _INTERFACE
        )  # One per enabled link, irrespective of order or requester.
        _enable(core, interface, _INTERFACE, False)
        _poll(core, b, 0, mask=mask)
        _level(core, interface, 1)
        write_all(core, b, stimulus, end=True)
        # Bus Status cannot distinguish a second requester on an already high line.
        # Allow its delayed request to mature, then poll only A and verify B held SRQ.
        rx.expect(quiet=_WAIT)
        with nullcontext() if hp_model else _pending_id(core, address_b, b):
            _poll(core, a, 0x40)
            _level(core, interface, 1)
            _poll(core, a, 0)
            _poll(core, b, _RQS if hp_model else 0x41, mask=mask)
            _level(core, interface, 0)
            _poll(core, b, 0 if hp_model else 0x01, mask=mask)
        rx.expect()
        _enable(core, b, _B, False)
        if hp_model == b"HP859":
            write_all(core, b, b"CLS\n", end=True)
            write_all(core, b, b"RQS 40\n", end=True)
        elif hp_model:
            write_all(core, b, b"*CLS\n", end=True)
            write_all(core, b, b"*SRE 32\n", end=True)
        write_all(core, b, stimulus, end=True)
        _level(core, interface, 1)
        rx.expect(_A)
        _poll(core, a, 0)
        _poll(core, b, _RQS, mask=mask)
        _level(core, interface, 0)
        rx.expect()
    if p.logic is not None:
        # _fixtures has just sent the cleanup marker. Let streamed samples arrive before capture.stop.
        time.sleep(_OVERLAP_CAPTURE_TAIL_S)
    p.bus_check(
        "interrupt.overlap_srq",
        lambda trace: _overlap_polls(trace, address_a, address_b, hp=bool(hp_model)),
    )


def _udp(p):
    with (
        _endpoint(p.core, udp=True) as endpoint,
        _channel(p.core, endpoint, udp=True) as rx,
    ):
        if rx is not None:
            with _fixtures(p, 1) as (interface, peers):
                _, lid = peers[0]
                _enable(p.core, lid, _A)
                rx.expect()
                _raise(p.core, interface, lid)
                rx.expect(_A)
                _poll(p.core, lid, 0x40)
                _level(p.core, interface, 0)
                rx.expect()
            rx.expect()


def run_interrupt(p: P1Bench, hp_peer: tuple[str, bytes] | None = None) -> None:
    def interface_poll():
        with p.interface_link() as link:
            require_error(p.core.readstb(link.lid)[0], 8, "device_readstb(interface)")

    p.case(
        "VXI-11 B.2.9–10/B.6.82–92 TCP callback channel lifecycle and setup errors",
        lambda: _setup(p),
    )
    p.case("VXI-11.2 B.4.17 interface-link poll rejection", interface_poll)
    p.case(
        "VXI-11 B.6.31/VXI-11.2 B.4.16–17 full serial-poll byte and acknowledgement",
        lambda: _serial_poll(p),
        checks=("interrupt.serial_poll_sequence", "interrupt.serial_poll_srq"),
    )
    p.case(
        "VXI-11.2 B.4.13–15 TCP SRQ enable/channel gates and exact handles",
        lambda: _gates(p),
        checks=("interrupt.gates_srq",),
    )
    p.case(
        "VXI-11 B.6.110–111/VXI-11.2 B.4.13–16 two requesters and per-link counts",
        lambda: _overlap(p, hp_peer),
        checks=("interrupt.overlap_srq",),
    )
    p.case("VXI-11 B.3.1/B.6.86 optional UDP interrupt transport", lambda: _udp(p))

    def correlation():
        description = (
            "correlate the callbacks with SRQ edges, including two overlapping requesters, the addressed "
            "READ STATUS BYTE sequence, RQS acknowledgement, and no poll on interface error 8"
        )

        def measured():
            # Each callback is already checked to follow a Bus Status SRQ high; the trace ties those to the bus.
            for key in (
                "interrupt.serial_poll_sequence",
                "interrupt.serial_poll_srq",
                "interrupt.gates_srq",
                "interrupt.overlap_srq",
            ):
                try:
                    p.bus_result(key, description)()
                except (IncompleteTest, AssertionError) as exc:
                    raise type(exc)(f"{key}: {exc}") from exc

        p.evidence("interrupt.serial_poll_trace", description, measured=measured)

    p.case(
        "IEEE 488.2 §16.2.18 serial-poll and SRQ physical correlation",
        correlation,
        bus=False,
    )
