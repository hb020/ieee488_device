"""VXI-11.2 gateway P0 conformance checks (test 27)."""

import logging
import struct
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack, nullcontext

from gateway_logic_analyzer import LogicAnalyzer
from gateway_rawrpc import (
    DEFAULT_TIMEOUT_MS,
    DOCMD_ATN_CONTROL,
    DOCMD_BUS_ADDRESS,
    DOCMD_BUS_STATUS,
    DOCMD_IFC_CONTROL,
    DOCMD_PASS_CONTROL,
    DOCMD_REN_CONTROL,
    DOCMD_SEND_COMMAND,
    READ_CHR,
    READ_COUNT,
    READ_END,
    IncompleteTest,
    Link,
    RpcError,
    Vxi11Core,
    Vxi11Error,
    bus_status,
    enable_fixture_debug,
    expect_docmd,
    expect_read,
    fixture_id,
    require_fixture,
    send_interface_commands,
    write_all,
)

MIN_INTERFACE_LINKS = 14
LINK_PROBE_LIMIT = 32


def _raw_reply(payload: bytes) -> bytes:
    # The fixture prints 32-bit FNV-1a as eight zero-padded hex digits.
    # Start at the FNV offset basis, multiply by its prime and wrap after each byte.
    checksum = 2166136261
    for byte in payload:
        checksum = ((checksum ^ byte) * 16777619) & 0xFFFFFFFF
    return f"{len(payload)},{checksum:08X}\r\n".encode("ascii")


def _check_srq_status(core: Vxi11Core, lid: int) -> None:
    # Table B.2 selector 2 follows the fixture's SRQ, not the gateway's REN.
    # The fixture raises SRQ from its idle loop, after accepting the command.
    write_all(core, lid, b"*CLS\n", end=True)
    if bus_status(core, lid, 2) != 0:
        raise AssertionError("Expected SRQ released on the idle fixture bus")
    try:
        write_all(core, lid, b"SRQ\n", end=True)
        deadline = time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
        while bus_status(core, lid, 2) != 1:
            if time.monotonic() >= deadline:
                raise AssertionError(
                    "Bus Status never reported the fixture's service request"
                )
            time.sleep(0.01)
    finally:
        write_all(core, lid, b"*CLS\n", end=True)
    if bus_status(core, lid, 2) != 0:
        raise AssertionError("Bus Status still reported SRQ after clearing the fixture")


def _run_interface_io_checks(
    core: Vxi11Core,
    lid: int,
    addresses: list[str],
    controller_address: int,
    logger: logging.Logger,
) -> None:
    for address in addresses:
        parts = [int(value) for value in address.split(",")]
        primary = parts[0]
        secondary = parts[1] if len(parts) == 2 else None
        # Bus setup, not a gateway assertion: the peer and gateway need distinct
        # primary addresses so one can talk while the other listens.
        if primary == controller_address:
            raise AssertionError(
                f"Test device {address} uses the gateway's GPIB address {controller_address}; select distinct addresses"
            )

        # Interface links do not select a peer. Use Send Command (VXI-11.2
        # B.5.5, which also requires the echo checked by the helper) to address it.
        # IEEE 488.1 command bytes: 0x3F unlistens all; 0x20, 0x40 and 0x60
        # carry listen, talk and secondary addresses respectively in the low five bits.
        listener = bytes([0x3F, 0x40 | controller_address, 0x20 | primary])
        talker = bytes([0x3F, 0x20 | controller_address, 0x40 | primary])
        if secondary is not None:
            listener += bytes([0x60 | secondary])
            talker += bytes([0x60 | secondary])

        # 0x10 is an undefined universal command: the fixture ignores it;
        # the ordinary transfer after it must still work.
        send_interface_commands(core, lid, b"\x10")
        send_interface_commands(core, lid, listener)
        # VXI-11.2 Table B.2: selector 6 asks if the gateway is the talker,
        # selector 7 if it is a listener. Only the gateway should talk here.
        if (bus_status(core, lid, 6), bus_status(core, lid, 7)) != (1, 0):
            raise AssertionError(
                "Bus Status did not report the gateway addressed as talker only"
            )
        # Fixture setup: EOS without an argument selects EOI, not a character,
        # to end binary input; replies end in CR/LF with EOI on LF. VXI-11
        # B.6.13 requires each successful write to report the bytes accepted
        # (four here, including LF).
        error, size = core.device_write(lid, b"EOS\n", end=True)
        if error or size != 4:
            raise AssertionError(
                f"Interface-link EOS setup failed: error {error}, size {size}"
            )
        _check_srq_status(core, lid)

        # RAW? makes the fixture count and hash every payload octet, including
        # NUL, LF and high-bit bytes. The 256 values cover the full byte range.
        payload = bytes(range(256))
        prefix = b"RAW? "
        error, size = core.device_write(lid, prefix, end=False)
        if error or size != len(prefix):
            raise AssertionError(
                f"Interface-link binary sink command failed: error {error}, size {size}"
            )
        # VXI-11.2 B.4.2 (SEND DATA BYTES) and VXI-11 B.6.14: the prefix and
        # first chunk continue the message; only the last byte gets EOI. The
        # split at 73 is arbitrary: an RPC boundary must not end the message.
        for chunk, end in ((payload[:73], False), (payload[73:], True)):
            error, size = core.device_write(lid, chunk, end=end)
            if error or size != len(chunk):
                raise AssertionError(
                    f"Interface-link binary write expected {len(chunk)} bytes, got error {error}, size {size}"
                )

        # The fixture returns count and 32-bit FNV-1a, not the payload itself.
        send_interface_commands(core, lid, talker)
        # The peer now talks: the same selectors must show the gateway only listening.
        if (bus_status(core, lid, 6), bus_status(core, lid, 7)) != (0, 1):
            raise AssertionError(
                "Bus Status did not report the gateway addressed as listener only"
            )
        # With the peer talking and gateway listening, VXI-11.2 B.4.4 maps the
        # read to RECEIVE RESPONSE MESSAGE. Request 64 bytes (more than the
        # reply) with no term char: EOI must set the END reason bit (mask 4)
        # under VXI-11 B.6.23. The exact reply checks what the peer received.
        expect_read(core, lid, 64, _raw_reply(payload), READ_END)

        send_interface_commands(core, lid, listener)
        write_all(core, lid, b"*IDN?\n", end=True)
        if secondary is not None:
            # On the isolated fixture bus an unconfigured secondary must not
            # talk. Queue a known reply first so silence alone cannot pass.
            used = {
                int(s)
                for p, s in (a.split(",") for a in addresses if "," in a)
                if int(p) == primary
            }
            # Legal GPIB secondary addresses are 0 through 30; range(31) excludes 31.
            unused = next((s for s in range(31) if s not in used), None)
            if unused is not None:
                send_interface_commands(core, lid, talker[:-1] + bytes([0x60 | unused]))
                # Even one byte would reveal a wrongly selected talker. Request a
                # 500 ms wait for this probe, not a protocol-mandated interval.
                # With no byte available, VXI-11 B.6.27 requires error 15 (I/O timeout).
                error, _, data = core.device_read(lid, 1, io_timeout_ms=500)
                if error != 15 or data:
                    raise AssertionError(
                        f"Unused secondary {primary},{unused}: expected timeout/no data, got {error}/{data!r}"
                    )
        # Select the intended talker: its queued identity must still be intact.
        send_interface_commands(core, lid, talker)
        expect_read(core, lid, 64, fixture_id(address), READ_END)
        logger.info(f"PASS: interface-link data write/read mapping for peer {address}")


def _check_link_capacity(
    core: Vxi11Core, host: str, interface: str, logger: logging.Logger
) -> None:
    links: list[Link] = []
    try:
        # B.4 requires 14, not 15. Beyond the minimum, B.6.5 requires error 9
        # on exhaustion. Never keep allocating just to force that condition.
        for i in range(LINK_PROBE_LIMIT):
            try:
                links.append(core.create_link(interface, client_id=i % 2))
            except Vxi11Error as exc:
                if exc.error != 9 or i < MIN_INTERFACE_LINKS:
                    raise
                logger.info(
                    f"PASS: create_link returned out-of-resources at {i:d} live links"
                )
                break
        else:
            logger.info(
                f"Exhaustion not observed within the {LINK_PROBE_LIMIT:d}-link probe limit"
            )
        ids = {link.lid for link in links}
        if len(ids) != len(links):
            raise AssertionError(
                f"Expected {len(links)} distinct link IDs, got {len(ids)}"
            )
        if any(link.max_receive_size < 1024 for link in links):
            raise AssertionError("VXI-11.2 requires maxRecvSize of at least 1024 bytes")
        if len({link.abort_port for link in links}) != 1:
            raise AssertionError(
                "create_link returned inconsistent abort ports on one core connection"
            )
        address = bus_status(core, links[0].lid, 8)
        if address > 30 or any(
            bus_status(core, link.lid, 8) != address for link in links[1:]
        ):
            raise AssertionError(
                "Live interface links do not report the same legal bus address"
            )

        # Leave room for the second connection even on a 14-link gateway.
        while len(links) >= MIN_INTERFACE_LINKS:
            link = links[-1]
            if core.destroy_link(link.lid):
                raise AssertionError(
                    f"Could not release capacity probe link {link.lid}"
                )
            links.pop()
            ids.remove(link.lid)
        other_core = Vxi11Core(host, DEFAULT_TIMEOUT_MS / 1000)
        try:
            other_link = other_core.create_link(interface, client_id=0)
            try:
                if other_link.lid in ids:
                    raise AssertionError(
                        "Link ID was reused while a link on another core connection remained active"
                    )
                if (
                    other_link.max_receive_size < 1024
                    or bus_status(other_core, other_link.lid, 8) != address
                ):
                    raise AssertionError(
                        "Second core connection did not return a usable link to the same interface"
                    )
            finally:
                if other_core.destroy_link(other_link.lid):
                    raise AssertionError(
                        "Could not destroy the link from the second core connection"
                    )
        finally:
            other_core.close()
        logger.info(
            f"PASS: at least {MIN_INTERFACE_LINKS:d} usable interface links; slot reusable across connections"
        )
    finally:
        destroy_failures: list[tuple[int, int]] = []
        for link in links:
            error = core.destroy_link(link.lid)
            if error:
                logger.error(
                    f"destroy_link({link.lid:d}) returned VXI-11 error {error:d}"
                )
                destroy_failures.append((link.lid, error))
        if destroy_failures:
            raise AssertionError(
                f"Could not destroy active interface links: {destroy_failures}"
            )


def _check_bus_address(core: Vxi11Core, lid: int) -> None:
    original = bus_status(core, lid, 8)
    try:
        # A nonzero little-endian address tests byte-swapping independently of
        # the big-endian Bus Status query; a symmetric value such as 0 cannot.
        for address, order in ((0, ">"), (30, "<")):
            data = struct.pack(f"{order}I", address)
            error, echo = core.docmd(
                lid, DOCMD_BUS_ADDRESS, data, 4, network_order=(order == ">")
            )
            if error or echo != data or bus_status(core, lid, 8) != address:
                raise AssertionError(
                    f"Bus Address {address} did not match its echo/status: {error}/{echo!r}"
                )
        for invalid in (31, 0xFFFFFFFF):
            error, _ = core.docmd(lid, DOCMD_BUS_ADDRESS, struct.pack(">I", invalid), 4)
            if error != 5 or bus_status(core, lid, 8) != 30:
                raise AssertionError(
                    f"Illegal Bus Address {invalid} must return error 5 and leave address 30 intact"
                )
    finally:
        data = struct.pack(">I", original)
        error, echo = core.docmd(lid, DOCMD_BUS_ADDRESS, data, 4)
        if error or echo != data or bus_status(core, lid, 8) != original:
            raise AssertionError(
                f"Could not restore original bus address {original}: error {error}"
            )


def _run_interface_link_tests(
    core: Vxi11Core,
    host: str,
    interface: str,
    addresses: list[str],
    pass_control_address: int | None,
    logger: logging.Logger,
    trace: Callable[[str], AbstractContextManager] = lambda _label: nullcontext(),
    debug_restores: ExitStack | None = None,
) -> None:
    _check_link_capacity(core, host, interface, logger)
    link = core.create_link(interface)
    try:
        lid = link.lid
        with trace("interface-link I/O"):
            _run_interface_io_checks(
                core, lid, addresses, bus_status(core, lid, 8), logger
            )

        original_ren = bus_status(core, lid, 1)
        with trace("Send Command and Bus Status"):
            payloads = (b"", b"\x3f", b"\x3f" * 128)
            for payload in payloads:
                result = expect_docmd(core, lid, DOCMD_SEND_COMMAND, payload, 1)
                if result != payload:
                    raise AssertionError(
                        f"Send Command echo mismatch: expected {payload!r}, got {result!r}"
                    )

            for selector in range(1, 9):
                value = bus_status(core, lid, selector)
                if selector in (1, 2, 3, 4, 5, 6, 7) and value not in (0, 1):
                    raise AssertionError(
                        f"Bus Status selector {selector} returned non-boolean value {value}"
                    )
                if selector == 8 and value > 30:
                    raise AssertionError(
                        f"Bus Address returned illegal address {value}"
                    )
            # B.6.99: RPC/XDR stays big-endian, but the selector and result
            # in the opaque data fields follow the client's declared byte order.
            error, result = core.docmd(
                lid, DOCMD_BUS_STATUS, struct.pack("<H", 8), 2, network_order=False
            )
            if error or result != struct.pack("<H", bus_status(core, lid, 8)):
                raise AssertionError(
                    f"Little-endian Bus Status returned {error}/{result!r}"
                )
        logger.info("PASS: Send Command lengths/echo and all Bus Status selectors")

        with trace("ATN and REN Control"):
            for command in (DOCMD_ATN_CONTROL, DOCMD_REN_CONTROL):
                restore_value = original_ren if command == DOCMD_REN_CONTROL else 0
                try:
                    for value in (0, 1, 0x0100):
                        data_in = struct.pack(">H", value)
                        result = expect_docmd(core, lid, command, data_in, 2)
                        if result != data_in:
                            raise AssertionError(
                                f"device_docmd({command:#x}) echo mismatch"
                            )
                        if command == DOCMD_REN_CONTROL and bus_status(
                            core, lid, 1
                        ) != int(bool(value)):
                            raise AssertionError(
                                f"REN Control set {value}, but REMOTE status did not follow"
                            )
                finally:
                    data_in = struct.pack(">H", restore_value)
                    error, result = core.docmd(lid, command, data_in, 2)
                    if error or result != data_in:
                        raise AssertionError(
                            f"Could not restore device_docmd({command:#x}) state"
                        )
        logger.info("PASS: ATN Control and REN Control accept zero and nonzero values")

        _check_bus_address(core, lid)
        logger.info("PASS: Bus Address legal bounds, status and restoration")

        invalid_error, _ = core.docmd(lid, 0x020005, b"", 1)
        if invalid_error != 8:
            raise AssertionError(
                f"Unsupported device_docmd should return error 8, got {invalid_error}"
            )
        for command, data, size in (
            (DOCMD_BUS_STATUS, b"\x00", 2),
            (DOCMD_BUS_STATUS, b"\x00\x01", 1),
            (DOCMD_SEND_COMMAND, b"\x3f" * 129, 1),
            (DOCMD_IFC_CONTROL, b"\x00", 1),
        ):
            error, _ = core.docmd(lid, command, data, size)
            if error != 5:
                raise AssertionError(
                    f"Invalid command {command:#x} length {len(data)}/datasize {size} returned {error}"
                )
        logger.info("PASS: unsupported command and invalid parameter errors")

        # Restore via device links while still in control; IFC then clears addressing.
        if debug_restores is not None:
            debug_restores.close()
        with trace("IFC Control"):
            error, size = core.device_write(lid, b"", end=True)
            if error or size != 0:
                raise AssertionError(
                    f"Empty device_write expected success/0 bytes, got error {error}, size {size}"
                )

            for data_size in (0, 4):
                error, data_out = core.docmd(lid, DOCMD_IFC_CONTROL, b"", data_size)
                if error or data_out:
                    raise AssertionError(
                        f"IFC Control with datasize={data_size} expected empty success, got error {error}, "
                        f"data {data_out!r}"
                    )
                # IFC returns control to the system controller and removes addressing.
                if tuple(bus_status(core, lid, s) for s in (4, 5, 6, 7)) != (
                    1,
                    1,
                    0,
                    0,
                ):
                    raise AssertionError(
                        "After IFC, expected system controller/CIC and neither talker nor listener"
                    )
        logger.info("PASS: IFC Control completed with empty response")

        if pass_control_address is None:
            raise IncompleteTest(
                "Pass Control not tested; add --gateway-pass-control-address for a separate, independently "
                "controlled peer controller on this bus"
            )
        if pass_control_address == bus_status(core, lid, 8):
            raise IncompleteTest(
                "Pass Control peer address must differ from the gateway's bus address"
            )
        with trace("Pass Control"):
            data_in = struct.pack(">I", pass_control_address)
            result = expect_docmd(core, lid, DOCMD_PASS_CONTROL, data_in, 4)
            if result != data_in:
                raise AssertionError(
                    "Pass Control response did not echo the peer address"
                )
            if bus_status(core, lid, 5) != 0:
                raise AssertionError(
                    "Gateway still reports controller-in-charge after Pass Control"
                )
        logger.info(
            "PASS: Pass Control returned the requested echo; verify TCT and handoff on a GPIB trace"
        )
    finally:
        error = core.destroy_link(link.lid)
        if error:
            raise Vxi11Error("destroy_link", error)


def _check_write_limits(core: Vxi11Core, link: Link) -> None:
    limit = link.max_receive_size
    if limit < 1024:
        raise AssertionError(
            f"Device link {link.lid} advertised maxRecvSize {limit} below 1024"
        )
    if limit + 1 > 1024 * 1024:
        raise IncompleteTest(
            f"maxRecvSize + 1 is {limit + 1} bytes, above the 1 MiB safety cap; use a "
            "gateway/link advertising maxRecvSize below 1 MiB"
        )
    payload = (bytes(range(256)) * ((limit + 255) // 256))[:limit]
    write_all(core, link.lid, b"RAW? ", end=False)
    # B.6.13/B.6.16: neither the empty nor the rejected write may put
    # bytes on the bus. The fixture's final count/hash can detect leakage.
    write_all(core, link.lid, b"", end=True)
    error, size = core.device_write(link.lid, payload + b"\x00", end=True)
    if error != 5 or size != 0:
        raise AssertionError(
            f"device_write(maxRecvSize + 1) expected error 5/0 bytes, got {error}/{size}"
        )
    write_all(core, link.lid, payload, end=True)
    expect_read(core, link.lid, 64, _raw_reply(payload), READ_END)


def _check_read_reasons(core: Vxi11Core, lid: int, logger: logging.Logger) -> None:
    # Request a bounded stream larger than many RPC reply buffers. B.6.23
    # allows (but does not require) short replies with no reason bits set.
    length = 64 * 1024
    command = f"RAWRD? {length}\n".encode("ascii")
    expected = (
        bytes((i * 37 + 11) & 0xFF for i in range(256)) * (length // 256) + b"\r\n"
    )
    # Use NUL: device_read encodes termChar=0 even when termchrset is off.
    split = expected.index(0) + 1
    write_all(core, lid, command, end=True)
    fragmented = expect_read(
        core, lid, len(expected), expected[:split], READ_CHR, term_char=0
    )
    fragmented |= expect_read(
        core, lid, len(expected) - split, expected[split:], READ_COUNT | READ_END
    )
    write_all(core, lid, command, end=True)
    fragmented |= expect_read(core, lid, len(expected) + 1, expected, READ_END)
    if fragmented:
        logger.info(
            "PASS: continued a zero-reason read without losing or duplicating data"
        )
    else:
        logger.info(
            f"Full-response-buffer termination not observed with a {len(expected):d}-byte stream"
        )


def _run_device_link_io_checks(
    core: Vxi11Core,
    interface: str,
    addresses: list[str],
    logger: logging.Logger,
    trace: Callable[[str], AbstractContextManager] = lambda _label: nullcontext(),
    debug_restores: ExitStack | None = None,
) -> None:
    for address in addresses:
        with trace(f"device link {interface},{address}"):
            device = f"{interface},{address}"
            link = core.create_link(device)
            link_id = link.lid
            try:
                require_fixture(core, link.lid, address)
                if debug_restores is not None:
                    enable_fixture_debug(core, link.lid, device, logger, debug_restores)
                error, _ = core.docmd(link.lid, DOCMD_SEND_COMMAND, b"", 1)
                if error != 8:
                    raise AssertionError(
                        f"device_docmd on device link {device} should return 8, got {error}"
                    )

                error, reason, data = core.device_read(link.lid, 0)
                if error or data or reason != 1:
                    raise AssertionError(
                        f"device_read(0) expected success/REQCNT/empty, got error {error}, reason {reason:#x}, {data!r}"
                    )

                error, size = core.device_write(link.lid, b"EOS\n", end=True)
                if error or size != 4:
                    raise AssertionError(
                        f"EOS setup write expected 4 bytes, got error {error}, size {size}"
                    )

                command = b"*IDN?\n"
                error, size = core.device_write(link.lid, command[:-1], end=False)
                if error or size != len(command) - 1:
                    raise AssertionError(
                        f"First partial device_write expected {len(command) - 1} bytes, got error {error}, size {size}"
                    )
                error, size = core.device_write(link.lid, command[-1:], end=True)
                if error or size != 1:
                    raise AssertionError(
                        f"Final device_write expected 1 byte, got error {error}, size {size}"
                    )

                # B.6.8/B.6.11: opening and closing an interface link must leave
                # the fixture's queued reply intact, including its own address.
                temporary = core.create_link(interface)
                error = core.destroy_link(temporary.lid)
                if error:
                    raise Vxi11Error("destroy_link", error)
                identity = fixture_id(address)
                expect_read(core, link.lid, 1, identity[:1], READ_COUNT)
                expect_read(core, link.lid, 256, identity[1:], READ_END)
                _check_write_limits(core, link)
                _check_read_reasons(core, link.lid, logger)
                logger.info(
                    f"PASS: device link {device} routes I/O, split writes, END, and binary payloads"
                )
            finally:
                error = core.destroy_link(link.lid)
                if error:
                    raise Vxi11Error("destroy_link", error)
            error, size = core.device_write(link_id, b"", end=True)
            if error != 4 or size != 0:
                raise AssertionError(
                    f"device_write on destroyed link {link_id} should return error 4/0 bytes, got {error}/{size}"
                )
            error, _ = core.docmd(link_id, DOCMD_SEND_COMMAND, b"", 1)
            if error != 4:
                raise AssertionError(
                    f"device_docmd on destroyed link {link_id} should return error 4, got {error}"
                )

    for invalid_resource in (f"{interface},31", f"{interface},0,31"):
        try:
            unexpected_link = core.create_link(invalid_resource)
        except Vxi11Error as exc:
            if exc.error != 21:
                raise AssertionError(
                    f"{invalid_resource} expected invalid address (21), got {exc.error}"
                ) from exc
        else:
            error = core.destroy_link(unexpected_link.lid)
            if error:
                raise Vxi11Error("destroy_link", error)
            raise AssertionError(
                f"Invalid resource {invalid_resource!r} unexpectedly created a link"
            )
    logger.info("PASS: invalid primary and secondary addresses rejected")


def _check_interface_names(core: Vxi11Core, interface: str) -> None:
    # B.1.2: if gpibN is fitted, gpib0 through gpib(N-1) must exist.
    # Only query status on these buses; the fixtures are on the selected bus.
    index = interface.removeprefix("gpib")
    preceding = (
        int(index)
        if index != interface and index.isascii() and index.isdecimal()
        else 1
    )
    for i in range(preceding):
        name = f"gpib{i}"
        link = core.create_link(name)
        try:
            if bus_status(core, link.lid, 8) > 30:
                raise AssertionError(f"{name} did not return a legal GPIB address")
        finally:
            error = core.destroy_link(link.lid)
            if error:
                raise Vxi11Error("destroy_link", error)


def run_gateway_rawrpc(
    host: str,
    interface: str,
    addresses: list[str],
    pass_control_address: int | None,
    logic: LogicAnalyzer | None = None,
    *,
    fixture_debug: bool = False,
) -> bool:
    logger = logging.getLogger("gateway_rawrpc")
    core = None

    def trace(label: str) -> AbstractContextManager:
        if logic is None:
            return nullcontext()
        return logic.window(label)

    try:
        if not addresses:
            raise ValueError("At least one device address is required by --addresses")
        if pass_control_address is not None:
            fixture_addresses = {int(address.split(",")[0]) for address in addresses}
            if pass_control_address in fixture_addresses:
                raise IncompleteTest(
                    "Pass Control address overlaps a test-device address; choose a separate controller address"
                )
        core = Vxi11Core(host, DEFAULT_TIMEOUT_MS / 1000)
        logger.info(f"Connected to VXI-11 core RPC service on {host}")
        _check_interface_names(core, interface)
        start = len(logic.windows) if logic is not None else 0
        with ExitStack() as restores:
            debug_restores = restores if fixture_debug else None
            _run_device_link_io_checks(
                core, interface, addresses, logger, trace, debug_restores
            )
            _run_interface_link_tests(
                core,
                host,
                interface,
                addresses,
                pass_control_address,
                logger,
                trace,
                debug_restores,
            )
        if logic is not None:
            for window in logic.windows[start:]:
                logic.require(window)
    except (
        AssertionError,
        OSError,
        RpcError,
        ValueError,
        Vxi11Error,
        struct.error,
    ) as exc:
        logger.error(f"FAIL: VXI-11.2 gateway P0 checks: {exc}")
        return False
    finally:
        if core is not None:
            core.close()
    logger.info("PASS: VXI-11.2 gateway P0 checks")
    return True
