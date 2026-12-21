"""Live test 23: VXI-11.2 B.4.5–12, on an isolated IEEE-488 fixture bus."""

import random
import time
from contextlib import ExitStack
from functools import cache, partial

from fixture_console import open_console, verify_echo
from gateway_gpib_decode import DCL, GTL, SDC, UNL, UNT, GpibTrace, parse_address
from gateway_gpib_decode import GET as GET_CMD
from gateway_gpib_decode import LLO as LLO_CMD
from gateway_p1_common import BenchUnsafe, P1Bench, require_error
from gateway_rawrpc import (
    DEFAULT_TIMEOUT_MS,
    DOCMD_ATN_CONTROL,
    DOCMD_REN_CONTROL,
    READ_END,
    IncompleteTest,
    RpcError,
    Vxi11Error,
    bus_status,
    expect_docmd,
    expect_read,
    fixture_count,
    fixture_id,
    send_interface_commands,
    write_all,
)

TRIGGER, CLEAR, REMOTE, LOCAL = 14, 15, 16, 17
UNADDRESS = b"\x3f\x5f"  # UNL, UNT
LLO, GET = b"\x11", b"\x08"
RL = {"Remote", "Local", "Remote lockout", "Local lockout"}
WINDOW = 0.4  # Bounded collection window (including silence on excluded consoles).
HOLDS_MS = (
    100,
    400,
    800,
)  # Fixture NDAC holds on the mapped command byte, run in random order.
HOLD_SLACK_S = (
    0.002  # Timer granularity of the fixture's millisecond hold and the host clock.
)
# The command byte whose handshake must complete before the reply (VXI-11.2 B.4.5–12).
HELD = {
    (CLEAR, False): SDC,
    (CLEAR, True): DCL,
    (TRIGGER, False): GET_CMD,
    (TRIGGER, True): GET_CMD,
    (REMOTE, False): LLO_CMD,
    (LOCAL, False): GTL,
}

# Procedure, interface-link?, rule, operation, externally reviewed bus observation.
MAPPINGS = (
    (CLEAR, False, "B.4.5", "clear", "selected SEND SETUP and SDC"),
    (CLEAR, True, "B.4.6", "clear", "universal DCL"),
    (TRIGGER, False, "B.4.7", "trigger", "selected SEND SETUP and GET"),
    (
        TRIGGER,
        True,
        "B.4.8",
        "trigger",
        "GET without changing the existing listener set",
    ),
    (
        REMOTE,
        False,
        "B.4.9",
        "remote",
        "ENABLE REMOTE for the selected listener, then LLO",
    ),
    (
        REMOTE,
        True,
        "B.4.10",
        "remote",
        "no bus action during rejected interface remote",
    ),
    (LOCAL, False, "B.4.11", "local", "selected SEND SETUP and GTL"),
    (LOCAL, True, "B.4.12", "local", "no bus action during rejected interface local"),
)


def _listeners(addresses):
    commands = bytearray(UNADDRESS)
    for address in addresses:
        primary, *secondary = map(int, address.split(","))
        commands.append(0x20 + primary)
        if secondary:
            commands.append(0x60 + secondary[0])
    return bytes(commands)


def _line(p, lid, command, asserted):
    value = int(asserted).to_bytes(2, "big")
    if expect_docmd(p.core, lid, command, value, 2) != value:
        raise AssertionError(f"line control {command:#x} did not echo {int(asserted)}")
    if command == DOCMD_REN_CONTROL and bus_status(p.core, lid, 1) != asserted:
        raise AssertionError(f"Bus Status REN did not follow {int(asserted)}")


def _reset_rl(p, bus):
    send_interface_commands(p.core, bus, UNADDRESS)
    _line(p, bus, DOCMD_REN_CONTROL, False)
    # IEEE 488.2 §16.2.11: leave REN released for at least 100 ms before reassertion.
    time.sleep(0.1)


def restore_idle_bus(p, bus, initial_ren):
    try:
        _reset_rl(p, bus)
        if initial_ren:
            _line(p, bus, DOCMD_REN_CONTROL, True)
        _line(p, bus, DOCMD_ATN_CONTROL, False)
    except (OSError, RpcError, Vxi11Error, AssertionError) as exc:
        raise BenchUnsafe(
            "Could not unaddress peers, clear lockout and restore REN/ATN"
        ) from exc


def _require_peer(addresses):
    if not addresses:
        raise IncompleteTest("add at least one addressed IEEE-488 test fixture with -a")
    return addresses[0]


def _distinct(addresses):
    parts = {tuple(map(int, a.split(","))) for a in addresses}
    if len(parts) != len(addresses) or any(
        len(a) == 2 and a[:1] in parts for a in parts
    ):
        raise IncompleteTest(
            "negative controls need distinct fixture addresses; list each peer with -a"
        )


def _sequence(
    trace: GpibTrace, proc: int, interface: bool, addresses: list[str]
) -> None:
    """The decoded interface messages of one _wire case match its VXI-11.2 mapping."""
    commands = trace.commands()
    listeners = {parse_address(a) for a in addresses}

    def require(message: int, name: str, accept) -> None:
        seen = [heard for code, heard in commands if code == message]
        if not any(accept(heard) for heard in seen):
            shown = "; ".join(sorted(str(sorted(heard)) for heard in seen)) or "none"
            raise AssertionError(
                f"decoded trace has no matching {name} (listeners at each {name}: {shown})"
            )

    if interface and proc in (REMOTE, LOCAL):
        extra = sorted({code for code, _ in commands} - {UNL, UNT})
        if extra:
            raise AssertionError(
                f"rejected interface request put interface messages {[hex(c) for c in extra]} on the bus"
            )
    elif interface and proc == CLEAR:
        require(DCL, "DCL", lambda heard: True)
    elif interface:
        require(GET_CMD, "GET", lambda heard: heard == listeners)
    elif proc == CLEAR:
        require(SDC, "SDC", lambda heard: heard == listeners)
    elif proc == TRIGGER:
        require(GET_CMD, "GET", lambda heard: heard == listeners)
    elif proc == REMOTE:
        require(
            LLO_CMD, "LLO after addressing the device", lambda heard: listeners <= heard
        )
    else:
        require(GTL, "GTL", lambda heard: heard == listeners)


def _wire(p, bus, proc, interface, key):
    selected = (
        p.addresses[:2]
        if interface and proc == TRIGGER
        else []
        if interface
        else p.addresses[:1]
    )
    p.bus_check(
        f"{key}.sequence", lambda trace: _sequence(trace, proc, interface, selected)
    )
    if interface:
        if proc == TRIGGER:
            send_interface_commands(p.core, bus, _listeners(p.addresses[:2]))
        elif proc in (REMOTE, LOCAL):
            _reset_rl(p, bus)
            _line(p, bus, DOCMD_REN_CONTROL, proc == LOCAL)
        expected = 8 if proc in (REMOTE, LOCAL) else 0
        result = p.core.generic(bus, proc)
        if p.tshark is not None:
            p.tshark.note_call(key, p.core.rpc, proc, bus, expected)
        require_error(result, expected, f"interface proc {proc}")
        if proc in (REMOTE, LOCAL) and bus_status(p.core, bus, 1) != (proc == LOCAL):
            raise AssertionError("Rejected interface RPC changed REN")
    else:
        address = _require_peer(p.addresses)
        with p.peer(address) as link:
            if proc in (REMOTE, LOCAL):
                _reset_rl(p, bus)
                if proc == LOCAL:
                    _line(p, bus, DOCMD_REN_CONTROL, True)
                    send_interface_commands(p.core, bus, _listeners([address]) + LLO)
            result = p.core.generic(link.lid, proc)
            if p.tshark is not None:
                p.tshark.note_call(key, p.core.rpc, proc, link.lid, 0)
            require_error(result, 0, f"{address} proc {proc}")


def _setup(p, bus, proc, interface, address):
    """Recreate the bus state _wire uses before the RPC, without the fixture link's own addressing."""
    if interface and proc == TRIGGER:
        send_interface_commands(p.core, bus, _listeners(p.addresses[:2]))
    elif not interface and proc in (REMOTE, LOCAL):
        _reset_rl(p, bus)
        if proc == LOCAL:
            _line(p, bus, DOCMD_REN_CONTROL, True)
            send_interface_commands(p.core, bus, _listeners([address]) + LLO)


def _ordering(
    p,
    bus,
    proc,
    interface,
    *,
    holds=HOLDS_MS,
    clock=time.monotonic,
    shuffle=random.shuffle,
):
    """The reply waits for the mapped command's handshake: the fixture holds NDAC on it for a known time.

    Timing the RPC against holds of different lengths shows the gateway did not reply until the byte
    was accepted, without a trace on the gateway's side of the network.
    """
    address = _require_peer(p.addresses)
    code = HELD[proc, interface]
    order = list(holds)
    shuffle(order)
    margins = []
    with p.peer(address) as fixture:
        fixture_count(p.core, fixture.lid)
        target = bus if interface else fixture.lid
        for hold in order:
            write_all(
                p.core, fixture.lid, f"HOLDCMD {code} {hold}\n".encode(), end=True
            )
            try:
                _setup(p, bus, proc, interface, address)
                started = clock()
                error = p.core.generic(
                    target, proc, io_timeout_ms=hold + DEFAULT_TIMEOUT_MS
                )
                elapsed = clock() - started
            finally:
                count = fixture_count(p.core, fixture.lid)
                if not count:
                    write_all(p.core, fixture.lid, b"HOLDCMD 0 0\n", end=True)
            if not count:
                raise IncompleteTest(
                    f"the gateway sent no {code:#04x} to {address}; consequence of the bus sequence fail above."
                )
            if error:
                raise IncompleteTest(
                    f"proc {proc} returned error {error} during a {hold} ms handshake hold; the "
                    "gateway's bus timeout may be shorter than the hold"
                )
            margin = elapsed - hold / 1000
            margins.append(margin)
            p.logger.info(
                f"proc {proc}: reply {elapsed * 1000:.1f} ms after the request, {hold} ms hold"
            )
            if margin < -HOLD_SLACK_S:
                raise AssertionError(
                    f"proc {proc} replied {elapsed * 1000:.1f} ms after the request, before the "
                    f"{code:#04x} handshake held for {hold} ms completed (VXI-11.2 B.4.5–12)"
                )
    p.logger.info(
        f"proc {proc}: reply {min(margins) * 1000:.1f}–{max(margins) * 1000:.1f} ms after the handshake"
    )


def _status(p, lid, expected, address):
    error, stb = p.core.readstb(lid)
    require_error(error, 0, f"readstb {address}")
    if stb != expected:
        raise AssertionError(
            f"peer {address}: expected STB {expected:#04x}, got {stb:#04x}"
        )


def _clear_fixture(p, address):
    try:
        with p.peer(address) as link:
            write_all(p.core, link.lid, b"*CLS\n", end=True)
            _status(p, link.lid, 0, address)
    except (OSError, RpcError, Vxi11Error, AssertionError) as exc:
        raise BenchUnsafe(f"Could not restore idle fixture {address}") from exc


def _select_verbose(p, address, restores):
    """Select the fixture's verbose console output (`DEBUG 2`); `restores` puts back its previous level."""
    with p.peer(address) as link:
        level = fixture_count(p.core, link.lid, b"DEBUG?\n")
        write_all(p.core, link.lid, b"DEBUG 2\n", end=True)
    restores.callback(_restore_debug, p, address, level)


def _verify_console(p, address, port, stream):
    """Prove that `stream` is the console of fixture `address`, and that nothing else reads it.

    At `DEBUG 2` the fixture logs each byte of an `*IDN?` exchange; its reply names its address.
    """
    stream.reset_input_buffer()
    identity = fixture_id(address)
    with p.peer(address) as link:
        write_all(p.core, link.lid, b"*IDN?\n", end=True)
        expect_read(p.core, link.lid, len(identity) + 1, identity, READ_END)
    verify_echo(stream, address, port, b"*IDN?\n", identity)


def _restore_debug(p, address, level):
    try:
        with p.peer(address) as link:
            write_all(p.core, link.lid, f"DEBUG {level}\n".encode(), end=True)
    except (OSError, RpcError, Vxi11Error, AssertionError) as exc:
        # The console level does not affect bus safety, so only report it.
        p.logger.warning(f"Could not restore DEBUG {level} on fixture {address}: {exc}")


def _clear_effect(p, bus, interface):
    target = _require_peer(p.addresses)
    _distinct(p.addresses)
    with ExitStack() as stack:
        for i, address in enumerate(p.addresses):
            with p.peer(address) as link:
                write_all(p.core, link.lid, b"*IDN?\n", end=True)
                identity = fixture_id(address)
                expect_read(p.core, link.lid, len(identity) + 1, identity, READ_END)
                stack.callback(_clear_fixture, p, address)
                write_all(p.core, link.lid, b"*CLS\n", end=True)
                # The firmware exposes queued output (0x01) independently of a
                # syntax error (0x04); serial poll consumes neither state.
                write_all(
                    p.core, link.lid, b"*IDN?\n" if i % 2 == 0 else b"BOGUS\n", end=True
                )
        for i, address in enumerate(p.addresses):
            with p.peer(address) as link:
                _status(p, link.lid, (1, 4)[i % 2], address)
        if interface:
            require_error(p.core.generic(bus, CLEAR), 0, "clear all staged fixtures")
        else:
            with p.peer(target) as link:
                require_error(
                    p.core.generic(link.lid, CLEAR), 0, f"clear staged fixture {target}"
                )
        for i, address in enumerate(p.addresses):
            with p.peer(address) as link:
                _status(
                    p, link.lid, 0 if interface or not i else (1, 4)[i % 2], address
                )
    if len(p.addresses) < 2:
        raise IncompleteTest(
            "single peer cleared; add a second addressed fixture with -a to distinguish SDC from DCL"
        )


def _collect(consoles, events):
    """Poll the console receive buffers concurrently; never query a peer to learn its RL state."""
    data = [bytearray() for _ in consoles]
    deadline = time.monotonic() + WINDOW
    try:
        while True:
            for console, buf in zip(consoles, data):
                n = console.in_waiting
                if len(buf) + n > 65536:
                    raise IncompleteTest(
                        "console output exceeded 64 KiB; use a dedicated console with only test debug events"
                    )
                if n:
                    buf.extend(console.read(n))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 0.01))
    except OSError as exc:  # including serial.SerialException
        raise IncompleteTest(
            f"console observation unavailable ({exc}); check the console port, cable and access"
        ) from exc
    results = []
    for buf in data:
        if buf and not buf.endswith(b"\n"):
            raise IncompleteTest(
                "console line was truncated at the observation boundary; capture the full "
                "newline-terminated event"
            )
        lines = buf.decode("ascii", "replace").splitlines()
        results.append([s for s in lines if s in events])
    return results


def _observe(consoles, events, expected, addresses, *, setup=False):
    got = _collect(consoles, events)
    if got != expected:
        message = f"consoles {addresses}: expected {expected}, observed {got}"
        if setup:
            raise IncompleteTest(
                f"fixture/console preflight: {message}; map each fixture's own console with --fixture-console"
            )
        raise AssertionError(message)


def _console_peers(p, proc, interface):
    needed = 3 if proc == TRIGGER and interface else 2
    return [a for a in p.addresses if a in p.consoles][:needed], needed


def _serial_effect(p, bus, console, proc, interface):
    addresses, needed = _console_peers(p, proc, interface)
    if not addresses:
        raise IncompleteTest(
            "add an address-mapped serial console with --fixture-console ADDRESS=PORT"
        )
    _distinct(addresses)
    streams = [console(a) for a in addresses]
    if len({s.port for s in streams}) != len(streams):
        raise IncompleteTest(
            "map each observed fixture to its own serial console with --fixture-console"
        )
    _reset_rl(p, bus)
    _collect(streams, set())  # Discard stale lines, including reset-to-local reports.
    events = {"trigger"} if proc == TRIGGER else RL
    if proc != TRIGGER:
        _line(p, bus, DOCMD_REN_CONTROL, True)

    # Exercise each console (including negative controls) by a different path:
    # direct interface commands, not the generic RPC subsequently under test.
    for i, a in enumerate(addresses):
        commands = _listeners([a]) + (GET if proc == TRIGGER else b"")
        send_interface_commands(p.core, bus, commands)
        event = "trigger" if proc == TRIGGER else "Remote"
        _observe(
            streams,
            events,
            [[event] if j == i else [] for j in range(len(streams))],
            addresses,
            setup=True,
        )

    n = len(addresses)
    with p.peer(addresses[0]) as target:
        if proc == TRIGGER:
            # With only two peers preserve an excluded listener; the three-peer
            # multi-listener case is still reported incomplete.
            selected = addresses[:2] if interface and n >= 3 else addresses[:1]
            send_interface_commands(
                p.core, bus, _listeners(selected if interface else addresses[1:])
            )
            expected = [["trigger"] if a in selected else [] for a in addresses]
        else:
            _reset_rl(p, bus)
            _observe(streams, RL, [["Local"] for _ in streams], addresses, setup=True)
            if proc == LOCAL:
                # Put all observed peers in RWLS. GTL must preserve lockout and
                # must not return an unrelated remote peer to local.
                _line(p, bus, DOCMD_REN_CONTROL, True)
                send_interface_commands(p.core, bus, _listeners(addresses) + LLO)
                _observe(
                    streams,
                    RL,
                    [["Remote", "Remote lockout"] for _ in streams],
                    addresses,
                    setup=True,
                )
            if interface:
                expected = [[] for _ in streams]
            elif proc == LOCAL:
                expected = [["Local lockout"]] + [[] for _ in streams[1:]]
            else:
                expected = [["Remote", "Remote lockout"]] + [
                    ["Local lockout"] for _ in streams[1:]
                ]
        rejected = interface and proc in (REMOTE, LOCAL)
        if rejected:
            events = RL | {"trigger", "Addressed", "Unaddressed"}
        require_error(
            p.core.generic(bus if interface else target.lid, proc),
            8 if rejected else 0,
            f"proc {proc}",
        )
        _observe(streams, events, expected, addresses)
    if n < needed:
        raise IncompleteTest(
            f"observed effects on {addresses}; add {needed - n} distinct addressed peer(s) and "
            "map each to its own console with --fixture-console"
        )


def _held_case(p, bus, proc, interface, key, held):
    held[key] = IncompleteTest("the handshake-ordering case did not finish")
    try:
        _ordering(p, bus, proc, interface)
    except (AssertionError, IncompleteTest) as exc:
        held[key] = exc
        raise
    held[key] = None


def _measured(p, key, description, held, rejected):
    """The decoded bus sequence, plus (unless rejected) the reply's wait for the held final handshake."""
    p.bus_result(f"{key}.sequence", description)()
    if rejected:
        return
    outcome = held.get(key, IncompleteTest("the handshake-ordering case did not run"))
    if outcome is not None:
        raise outcome


def run_control(p: P1Bench) -> None:
    held: dict[str, Exception | None] = {}
    with ExitStack() as stack:
        bus = stack.enter_context(p.interface_link()).lid
        initial_ren = bus_status(p.core, bus, 1)
        if initial_ren not in (0, 1):
            raise AssertionError(f"Invalid initial Bus Status REN: {initial_ren}")
        # Restored before the idle bus, so that the DEBUG writes do not leave a peer addressed.
        debug_levels = ExitStack()

        @cache
        def console(address):
            port = p.consoles[address]
            # A console recorded by the runner must be read through its recorder, the port's only reader.
            stream = p.console_streams.get(address)
            if stream is None:
                try:
                    stream = stack.enter_context(open_console(port))
                except (OSError, ValueError) as exc:  # including serial.SerialException
                    raise IncompleteTest(
                        f"cannot open console {address}={port} ({exc}); check the port, cable and access"
                    ) from exc
            _select_verbose(p, address, debug_levels)
            _verify_console(p, address, port, stream)
            return stream

        try:
            for proc, interface, rule, operation, observation in MAPPINGS:
                kind = "interface" if interface else "device"
                name = f"VXI-11.2 {rule} {operation} {kind}"
                resource = (
                    p.interface
                    if interface
                    else f"{p.interface},{next(iter(p.addresses), '?')}"
                )
                error = 8 if interface and proc in (REMOTE, LOCAL) else 0
                key = f"control.{operation}.{kind}"
                p.case(
                    f"{name} {resource} RPC reply={error}",
                    partial(_wire, p, bus, proc, interface, key),
                )
                check = (
                    partial(_clear_effect, p, bus, interface)
                    if proc == CLEAR
                    else partial(_serial_effect, p, bus, console, proc, interface)
                )
                peers = (
                    p.addresses
                    if proc == CLEAR
                    else _console_peers(p, proc, interface)[0]
                )
                p.case(f"{name} fixture effects on {peers}", check)
                if not error:
                    p.case(
                        f"{name} reply after the held {HELD[proc, interface]:#04x} handshake",
                        partial(_held_case, p, bus, proc, interface, key, held),
                        bus=False,
                    )
                description = (
                    f"Correlate {observation} with the {resource} request/XID at the gateway; verify the "
                    "mapped sequence and its final handshake precede the reply, or no bus action for a "
                    "rejected request."
                )
                p.case(
                    f"{name} bus/RPC capture",
                    partial(
                        p.evidence,
                        key,
                        description,
                        measured=partial(
                            _measured, p, key, description, held, bool(error)
                        ),
                    ),
                    bus=False,
                )
        finally:
            try:
                debug_levels.close()
            finally:
                restore_idle_bus(p, bus, initial_ren)
