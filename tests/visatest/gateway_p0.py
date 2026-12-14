"""Raw ONC/RPC checks for VXI-11.2 gateways."""

import logging
import random
import socket
import struct
from dataclasses import dataclass


PORTMAP_PROGRAM = 100000
PORTMAP_VERSION = 2
PORTMAP_GETPORT = 3
VXI11_CORE_PROGRAM = 0x0607AF
VXI11_CORE_VERSION = 1
VXI11_CREATE_LINK = 10
VXI11_DEVICE_WRITE = 11
VXI11_DEVICE_READ = 12
VXI11_DOCMD = 22
VXI11_DESTROY_LINK = 23
PORTMAP_PORT = 111
RPC_CALL = 0
RPC_REPLY = 1
RPC_VERSION = 2
RPC_SUCCESS = 0
DEFAULT_TIMEOUT_MS = 3000
MIN_INTERFACE_LINKS = 14

DOCMD_SEND_COMMAND = 0x020000
DOCMD_BUS_STATUS = 0x020001
DOCMD_ATN_CONTROL = 0x020002
DOCMD_REN_CONTROL = 0x020003
DOCMD_PASS_CONTROL = 0x020004
DOCMD_BUS_ADDRESS = 0x02000A
DOCMD_IFC_CONTROL = 0x020010


class RpcError(Exception):
    """An ONC/RPC transport or protocol error."""


class Vxi11Error(Exception):
    """A VXI-11 operation returned a nonzero device error."""

    def __init__(self, operation: str, error: int):
        super().__init__(f"{operation} returned VXI-11 error {error}")
        self.operation = operation
        self.error = error


class IncompleteCheck(Exception):
    """A P0 case could not run because its required test setup is missing."""


class XdrWriter:
    def __init__(self):
        self.data = bytearray()

    def uint(self, value: int) -> None:
        self.data.extend(struct.pack(">I", value))

    def int(self, value: int) -> None:
        self.data.extend(struct.pack(">i", value))

    def boolean(self, value: bool) -> None:
        self.uint(1 if value else 0)

    def opaque(self, value: bytes) -> None:
        self.uint(len(value))
        self.data.extend(value)
        self.data.extend(b"\0" * (-len(value) % 4))

    def string(self, value: str) -> None:
        self.opaque(value.encode("ascii"))


class XdrReader:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0

    def _take(self, size: int) -> bytes:
        end = self.offset + size
        if end > len(self.data):
            raise RpcError("Truncated XDR value")
        value = self.data[self.offset:end]
        self.offset = end
        return value

    def uint(self) -> int:
        return struct.unpack(">I", self._take(4))[0]

    def int(self) -> int:
        return struct.unpack(">i", self._take(4))[0]

    def boolean(self) -> bool:
        value = self.uint()
        if value not in (0, 1):
            raise RpcError(f"Invalid XDR boolean {value}")
        return value == 1

    def opaque(self) -> bytes:
        size = self.uint()
        value = self._take(size)
        self._take(-size % 4)
        return value

    def remaining(self) -> bytes:
        return self.data[self.offset:]


def _read_exact(sock: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise RpcError("Connection closed during ONC/RPC record")
        chunks.extend(chunk)
    return bytes(chunks)


def _read_record(sock: socket.socket) -> bytes:
    fragments = bytearray()
    while True:
        marker = struct.unpack(">I", _read_exact(sock, 4))[0]
        fragment_size = marker & 0x7FFFFFFF
        fragments.extend(_read_exact(sock, fragment_size))
        if marker & 0x80000000:
            return bytes(fragments)


class RpcClient:
    def __init__(self, sock: socket.socket):
        self.sock = sock

    @classmethod
    def connect(cls, host: str, port: int, timeout: float) -> "RpcClient":
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        return cls(sock)

    def close(self) -> None:
        self.sock.close()

    def call(self, program: int, version: int, procedure: int, arguments: bytes) -> bytes:
        xid = random.getrandbits(32)
        message = XdrWriter()
        message.uint(xid)
        message.uint(RPC_CALL)
        message.uint(RPC_VERSION)
        message.uint(program)
        message.uint(version)
        message.uint(procedure)
        message.uint(0)  # AUTH_NULL credential flavor
        message.opaque(b"")
        message.uint(0)  # AUTH_NULL verifier flavor
        message.opaque(b"")
        message.data.extend(arguments)

        payload = bytes(message.data)
        self.sock.sendall(struct.pack(">I", 0x80000000 | len(payload)) + payload)
        reader = XdrReader(_read_record(self.sock))
        reply_xid = reader.uint()
        if reply_xid != xid:
            raise RpcError(f"ONC/RPC XID mismatch: sent {xid}, received {reply_xid}")
        if reader.uint() != RPC_REPLY:
            raise RpcError("ONC/RPC response is not a reply")

        reply_status = reader.uint()
        if reply_status != RPC_SUCCESS:
            raise RpcError(f"ONC/RPC message rejected with status {reply_status}")
        reader.uint()  # verifier flavor
        reader.opaque()  # verifier body
        accept_status = reader.uint()
        if accept_status != RPC_SUCCESS:
            raise RpcError(f"ONC/RPC call rejected with status {accept_status}")
        return reader.remaining()

    @classmethod
    def connect_via_portmap(cls, host: str, program: int, version: int, timeout: float) -> "RpcClient":
        with cls.connect(host, PORTMAP_PORT, timeout) as portmap:
            args = XdrWriter()
            args.uint(program)
            args.uint(version)
            args.uint(6)  # IPPROTO_TCP
            args.uint(0)
            response = XdrReader(portmap.call(PORTMAP_PROGRAM, PORTMAP_VERSION, PORTMAP_GETPORT, bytes(args.data)))
            port = response.uint()
        if port == 0:
            raise RpcError(f"Portmapper has no TCP port for program {program:#x} version {version}")
        if port > 65535:
            raise RpcError(f"Portmapper returned invalid TCP port {port}")
        return cls.connect(host, port, timeout)

    def __enter__(self) -> "RpcClient":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


@dataclass(frozen=True)
class Link:
    lid: int
    max_receive_size: int
    abort_port: int


class Vxi11Core:
    def __init__(self, host: str, timeout: float):
        self.rpc = RpcClient.connect_via_portmap(host, VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, timeout)

    def close(self) -> None:
        self.rpc.close()

    def create_link(self, device: str, client_id: int = 1) -> Link:
        args = XdrWriter()
        args.int(client_id)
        args.boolean(False)
        args.int(0)
        args.string(device)
        response = XdrReader(self.rpc.call(VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, VXI11_CREATE_LINK, bytes(args.data)))
        error = response.int()
        lid = response.int()
        abort_port = response.uint()
        max_receive_size = response.uint()
        if error:
            raise Vxi11Error("create_link", error)
        if response.remaining():
            raise RpcError("Unexpected trailing data in create_link response")
        return Link(lid, max_receive_size, abort_port)

    def destroy_link(self, lid: int) -> int:
        args = XdrWriter()
        args.int(lid)
        response = XdrReader(self.rpc.call(VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, VXI11_DESTROY_LINK, bytes(args.data)))
        error = response.int()
        if response.remaining():
            raise RpcError("Unexpected trailing data in destroy_link response")
        return error

    def device_write(
        self,
        lid: int,
        data: bytes,
        end: bool,
        io_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, int]:
        args = XdrWriter()
        args.int(lid)
        args.uint(io_timeout_ms)
        args.uint(DEFAULT_TIMEOUT_MS)
        args.int(8 if end else 0)
        args.opaque(data)
        response = XdrReader(
            self.rpc.call(VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, VXI11_DEVICE_WRITE, bytes(args.data))
        )
        error = response.int()
        size = response.uint()
        if response.remaining():
            raise RpcError("Unexpected trailing data in device_write response")
        return error, size

    def device_read(
        self,
        lid: int,
        request_size: int,
        term_char: int | None = None,
        io_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, int, bytes]:
        args = XdrWriter()
        args.int(lid)
        args.uint(request_size)
        args.uint(io_timeout_ms)
        args.uint(DEFAULT_TIMEOUT_MS)
        args.int(128 if term_char is not None else 0)
        if term_char is None:
            args.int(0)
        elif 0 <= term_char <= 255:
            args.int(term_char if term_char < 128 else term_char - 256)
        else:
            raise ValueError(f"VXI-11 termination character is not an octet: {term_char}")
        response = XdrReader(self.rpc.call(VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, VXI11_DEVICE_READ, bytes(args.data)))
        error = response.int()
        reason = response.int()
        data = response.opaque()
        if response.remaining():
            raise RpcError("Unexpected trailing data in device_read response")
        return error, reason, data

    def docmd(
        self,
        lid: int,
        command: int,
        data_in: bytes = b"",
        data_size: int = 1,
        io_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, bytes]:
        args = XdrWriter()
        args.int(lid)
        args.int(0)
        args.uint(io_timeout_ms)
        args.uint(DEFAULT_TIMEOUT_MS)
        args.int(command)
        args.boolean(True)
        args.int(data_size)
        args.opaque(data_in)
        response = XdrReader(self.rpc.call(VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, VXI11_DOCMD, bytes(args.data)))
        error = response.int()
        data_out = response.opaque()
        if response.remaining():
            raise RpcError("Unexpected trailing data in device_docmd response")
        return error, data_out


def _expect_docmd(core: Vxi11Core, lid: int, command: int, value: bytes, data_size: int) -> bytes:
    error, data_out = core.docmd(lid, command, value, data_size)
    if error:
        raise Vxi11Error(f"device_docmd({command:#x})", error)
    return data_out


def _bus_status(core: Vxi11Core, lid: int, selector: int) -> int:
    response = _expect_docmd(core, lid, DOCMD_BUS_STATUS, struct.pack(">H", selector), 2)
    if len(response) != 2:
        raise AssertionError(f"Bus Status selector {selector} returned {len(response)} bytes")
    return struct.unpack(">H", response)[0]


def _send_interface_commands(core: Vxi11Core, lid: int, commands: bytes) -> None:
    response = _expect_docmd(core, lid, DOCMD_SEND_COMMAND, commands, 1)
    if response != commands:
        raise AssertionError(f"Send Command echo mismatch: expected {commands!r}, got {response!r}")


def _run_interface_io_checks(
    core: Vxi11Core, lid: int, addresses: list[str], controller_address: int, logger: logging.Logger
) -> None:
    for address in addresses:
        parts = [int(value) for value in address.split(",")]
        primary = parts[0]
        secondary = parts[1] if len(parts) == 2 else None
        if primary == controller_address:
            raise AssertionError(
                f"Test device {address} uses the gateway's GPIB address {controller_address}; select distinct addresses"
            )

        listener = bytes([0x3F, 0x20 | primary])
        talker = bytes([0x3F, 0x20 | controller_address, 0x40 | primary])
        if secondary is not None:
            listener += bytes([0x60 | secondary])
            talker += bytes([0x60 | secondary])

        _send_interface_commands(core, lid, listener)
        error, size = core.device_write(lid, b"EOS\n", end=True)
        if error or size != 4:
            raise AssertionError(f"Interface-link EOS setup failed: error {error}, size {size}")

        payload = bytes(range(256))
        prefix = b"RAW? "
        error, size = core.device_write(lid, prefix, end=False)
        if error or size != len(prefix):
            raise AssertionError(f"Interface-link binary sink command failed: error {error}, size {size}")
        for chunk, end in ((payload[:73], False), (payload[73:], True)):
            error, size = core.device_write(lid, chunk, end=end)
            if error or size != len(chunk):
                raise AssertionError(
                    f"Interface-link binary write expected {len(chunk)} bytes, got error {error}, size {size}"
                )

        checksum = 2166136261
        for byte in payload:
            checksum = ((checksum ^ byte) * 16777619) & 0xFFFFFFFF
        expected_reply = f"{len(payload)},{checksum:08X}\r\n".encode("ascii")
        _send_interface_commands(core, lid, talker)
        error, reason, response = core.device_read(lid, 64)
        if error or not reason & 4 or response != expected_reply:
            raise AssertionError(
                f"Interface-link read mismatch for {address}: error {error}, reason {reason:#x}, "
                f"expected {expected_reply!r}, got {response!r}"
            )
        logger.info("PASS: interface-link data write/read mapping for peer %s", address)


def _run_interface_link_tests(
    core: Vxi11Core,
    host: str,
    interface: str,
    addresses: list[str],
    pass_control_address: int | None,
    logger: logging.Logger,
) -> None:
    links: list[Link] = []
    try:
        for _ in range(MIN_INTERFACE_LINKS):
            links.append(core.create_link(interface, client_id=random.getrandbits(31)))
        ids = {link.lid for link in links}
        if len(ids) != MIN_INTERFACE_LINKS:
            raise AssertionError(f"Expected {MIN_INTERFACE_LINKS} distinct link IDs, got {len(ids)}")
        if any(link.max_receive_size < 1024 for link in links):
            raise AssertionError("VXI-11.2 requires maxRecvSize of at least 1024 bytes")
        if len({link.abort_port for link in links}) != 1:
            raise AssertionError("create_link returned inconsistent abort ports on one core connection")
        for link in links:
            if _bus_status(core, link.lid, 8) > 30:
                raise AssertionError(f"Interface link {link.lid} did not operate while 14 links were active")

        other_core = Vxi11Core(host, DEFAULT_TIMEOUT_MS / 1000)
        try:
            other_link = other_core.create_link(interface, client_id=0)
            if other_link.lid in ids:
                raise AssertionError("Link ID was reused while a link on another core connection remained active")
            if other_link.max_receive_size < 1024:
                raise AssertionError("Second core connection returned maxRecvSize below 1024 bytes")
            if other_core.destroy_link(other_link.lid):
                raise AssertionError("Could not destroy the link from the second core connection")
        finally:
            other_core.close()
        logger.info("PASS: %d simultaneous interface links; distinct IDs; maxRecvSize >= 1024", len(ids))
    finally:
        destroy_failures = []
        for link in links:
            error = core.destroy_link(link.lid)
            if error:
                logger.error("destroy_link(%d) returned VXI-11 error %d", link.lid, error)
                destroy_failures.append((link.lid, error))
        if destroy_failures:
            raise AssertionError(f"Could not destroy active interface links: {destroy_failures}")

    link = core.create_link(interface)
    try:
        lid = link.lid
        _run_interface_io_checks(core, lid, addresses, _bus_status(core, lid, 8), logger)

        original_ren = _bus_status(core, lid, 1)
        payloads = (b"", b"\x3f", b"\x3f" * 128)
        for payload in payloads:
            result = _expect_docmd(core, lid, DOCMD_SEND_COMMAND, payload, 1)
            if result != payload:
                raise AssertionError(f"Send Command echo mismatch: expected {payload!r}, got {result!r}")

        for selector in range(1, 9):
            value = _bus_status(core, lid, selector)
            if selector in (1, 2, 3, 4, 5, 6, 7) and value not in (0, 1):
                raise AssertionError(f"Bus Status selector {selector} returned non-boolean value {value}")
            if selector == 8 and value > 30:
                raise AssertionError(f"Bus Address returned illegal address {value}")
        logger.info("PASS: Send Command lengths/echo and all Bus Status selectors")

        for command in (DOCMD_ATN_CONTROL, DOCMD_REN_CONTROL):
            restore_value = original_ren if command == DOCMD_REN_CONTROL else 0
            try:
                for value in (0, 1):
                    data_in = struct.pack(">H", value)
                    result = _expect_docmd(core, lid, command, data_in, 2)
                    if result != data_in:
                        raise AssertionError(f"device_docmd({command:#x}) echo mismatch")
                    if command == DOCMD_REN_CONTROL and _bus_status(core, lid, 1) != value:
                        raise AssertionError(f"REN Control set {value}, but REMOTE status did not follow")
            finally:
                data_in = struct.pack(">H", restore_value)
                error, result = core.docmd(lid, command, data_in, 2)
                if error or result != data_in:
                    raise AssertionError(f"Could not restore device_docmd({command:#x}) state")
        logger.info("PASS: ATN Control and REN Control accept both values")

        address = _bus_status(core, lid, 8)
        try:
            for new_address in (30, 0):
                data_in = struct.pack(">I", new_address)
                result = _expect_docmd(core, lid, DOCMD_BUS_ADDRESS, data_in, 4)
                if result != data_in:
                    raise AssertionError("Bus Address response did not echo the requested address")
                current = _bus_status(core, lid, 8)
                if current != new_address:
                    raise AssertionError(f"Bus Address set {new_address}, Bus Status reported {current}")
            invalid_error, _ = core.docmd(lid, DOCMD_BUS_ADDRESS, struct.pack(">I", 31), 4)
            if invalid_error != 5:
                raise AssertionError(f"Illegal Bus Address should return error 5, got {invalid_error}")
        finally:
            restore_data = struct.pack(">I", address)
            restore_error, restore_out = core.docmd(lid, DOCMD_BUS_ADDRESS, restore_data, 4)
            if restore_error or restore_out != restore_data:
                raise AssertionError(f"Could not restore original bus address {address}: error {restore_error}")
        logger.info("PASS: Bus Address legal bounds, status and restoration")

        invalid_error, _ = core.docmd(lid, 0x020005, b"", 1)
        if invalid_error != 8:
            raise AssertionError(f"Unsupported device_docmd should return error 8, got {invalid_error}")
        invalid_error, _ = core.docmd(lid, DOCMD_BUS_STATUS, b"\x00", 2)
        if invalid_error != 5:
            raise AssertionError(f"Bad Bus Status data length should return error 5, got {invalid_error}")
        invalid_error, _ = core.docmd(lid, DOCMD_BUS_STATUS, b"\x00\x01", 1)
        if invalid_error != 5:
            raise AssertionError(f"Bad Bus Status datasize should return error 5, got {invalid_error}")
        logger.info("PASS: unsupported command and invalid parameter errors")

        error, size = core.device_write(lid, b"", end=True)
        if error or size != 0:
            raise AssertionError(f"Empty device_write expected success/0 bytes, got error {error}, size {size}")

        for data_size in (0, 4):
            error, data_out = core.docmd(lid, DOCMD_IFC_CONTROL, b"", data_size)
            if error or data_out:
                raise AssertionError(
                    f"IFC Control with datasize={data_size} expected empty success, got error {error}, "
                    f"data {data_out!r}"
                )
        logger.info("PASS: IFC Control completed with empty response")

        if pass_control_address is None:
            raise IncompleteCheck(
                "Pass Control not tested: provide --gateway-pass-control-address for an independently "
                "controlled bus with a peer controller at that address"
            )
        if pass_control_address == _bus_status(core, lid, 8):
            raise IncompleteCheck("Pass Control peer address must differ from the gateway's bus address")
        data_in = struct.pack(">I", pass_control_address)
        result = _expect_docmd(core, lid, DOCMD_PASS_CONTROL, data_in, 4)
        if result != data_in:
            raise AssertionError("Pass Control response did not echo the peer address")
        logger.info(
            "PASS: Pass Control returned the requested echo; verify TCT and handoff on a GPIB trace"
        )
    finally:
        error = core.destroy_link(link.lid)
        if error:
            raise Vxi11Error("destroy_link", error)


def _run_device_link_io_checks(core: Vxi11Core, interface: str, addresses: list[str], logger: logging.Logger) -> None:
    for address in addresses:
        device = f"{interface},{address}"
        link = core.create_link(device)
        link_id = link.lid
        try:
            error, _ = core.docmd(link.lid, DOCMD_SEND_COMMAND, b"", 1)
            if error != 8:
                raise AssertionError(f"device_docmd on device link {device} should return 8, got {error}")

            error, reason, data = core.device_read(link.lid, 0)
            if error or data or reason != 1:
                raise AssertionError(
                    f"device_read(0) expected success/REQCNT/empty, got error {error}, reason {reason:#x}, {data!r}"
                )

            error, size = core.device_write(link.lid, b"", end=True)
            if error or size:
                raise AssertionError(f"Empty device_write expected success/0 bytes, got error {error}, size {size}")
            oversize = link.max_receive_size + 1
            if oversize > 1024 * 1024:
                raise IncompleteCheck(
                    f"maxRecvSize + 1 is {oversize} bytes; the safe over-limit probe is capped at 1 MiB"
                )
            error, size = core.device_write(link.lid, b"\x00" * oversize, end=True)
            if error != 5 or size != 0:
                raise AssertionError(
                    f"device_write(maxRecvSize + 1) should return error 5/0 bytes, got {error}/{size}"
                )

            error, size = core.device_write(link.lid, b"EOS\n", end=True)
            if error or size != 4:
                raise AssertionError(f"EOS setup write expected 4 bytes, got error {error}, size {size}")

            command = b"*IDN?\n"
            error, size = core.device_write(link.lid, command[:-1], end=False)
            if error or size != len(command) - 1:
                raise AssertionError(
                    f"First partial device_write expected {len(command) - 1} bytes, got error {error}, size {size}"
                )
            error, size = core.device_write(link.lid, command[-1:], end=True)
            if error or size != 1:
                raise AssertionError(f"Final device_write expected 1 byte, got error {error}, size {size}")

            error, reason, first = core.device_read(link.lid, 1)
            if error or len(first) != 1 or not reason & 1:
                raise AssertionError(
                    f"device_read(1) expected one byte/REQCNT, got error {error}, reason {reason:#x}, {first!r}"
                )
            error, reason, remainder = core.device_read(link.lid, 256)
            if error or not reason & 4:
                raise AssertionError(
                    f"device_read remainder expected END, got error {error}, reason {reason:#x}, {remainder!r}"
                )
            response = first + remainder
            if not response.startswith(b"Bateau,ieee488_device,"):
                raise AssertionError(f"Unexpected *IDN? response via {device}: {response!r}")

            payload = bytes(range(256))
            error, size = core.device_write(link.lid, b"RAW? ", end=False)
            if error or size != 5:
                raise AssertionError(f"Binary sink command expected 5 bytes, got error {error}, size {size}")
            for chunk, end in ((payload[:73], False), (payload[73:], True)):
                error, size = core.device_write(link.lid, chunk, end=end)
                if error or size != len(chunk):
                    raise AssertionError(
                        f"Binary sink write expected {len(chunk)} bytes, got error {error}, size {size}"
                    )
            checksum = 2166136261
            for byte in payload:
                checksum = ((checksum ^ byte) * 16777619) & 0xFFFFFFFF
            expected_reply = f"{len(payload)},{checksum:08X}\r\n".encode("ascii")
            error, reason, reply = core.device_read(link.lid, 64)
            if error or not reason & 4 or reply != expected_reply:
                raise AssertionError(
                    f"Binary sink response mismatch: error {error}, reason {reason:#x}, "
                    f"expected {expected_reply!r}, got {reply!r}"
                )

            raw_read_size = 256
            raw_read_command = f"RAWRD? {raw_read_size}\n".encode("ascii")
            error, size = core.device_write(link.lid, raw_read_command, end=True)
            if error or size != len(raw_read_command):
                raise AssertionError(f"Binary source setup write failed: error {error}, size {size}")
            expected_raw = bytes((index * 37 + 11) & 0xFF for index in range(raw_read_size)) + b"\r\n"
            error, reason, first = core.device_read(link.lid, raw_read_size + 2, term_char=expected_raw[0])
            if error or not reason & 2 or first != expected_raw[:1]:
                raise AssertionError(
                    f"Term-character read expected CHR/one byte, got error {error}, reason {reason:#x}, {first!r}"
                )
            error, reason, remainder = core.device_read(link.lid, raw_read_size + 1)
            if error or not reason & 4 or first + remainder != expected_raw:
                raise AssertionError(
                    f"Binary read mismatch: error {error}, reason {reason:#x}, "
                    f"expected {len(expected_raw)} bytes, got {len(first + remainder)}"
                )
            logger.info("PASS: device link %s routes I/O, split writes, END, and binary payloads", device)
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
            raise AssertionError(f"device_docmd on destroyed link {link_id} should return error 4, got {error}")

    invalid_resource = f"{interface},31"
    try:
        unexpected_link = core.create_link(invalid_resource)
    except Vxi11Error as exc:
        if exc.error != 21:
            raise AssertionError(f"Invalid primary address should return create_link error 21, got {exc.error}") from exc
    else:
        core.destroy_link(unexpected_link.lid)
        raise AssertionError(f"Invalid resource {invalid_resource!r} unexpectedly created a link")
    logger.info("PASS: invalid primary address is rejected")


def run_gateway_p0(
    host: str, interface: str, addresses: list[str], pass_control_address: int | None
) -> bool:
    logger = logging.getLogger("gateway_p0")
    core = None
    try:
        if not addresses:
            raise ValueError("At least one device address is required by --addresses")
        if pass_control_address is not None:
            fixture_addresses = {int(address.split(",")[0]) for address in addresses}
            if pass_control_address in fixture_addresses:
                raise IncompleteCheck(
                    "Pass Control address overlaps a test-device address; choose a separate controller address"
                )
        core = Vxi11Core(host, DEFAULT_TIMEOUT_MS / 1000)
        logger.info("Connected to VXI-11 core RPC service on %s", host)
        _run_device_link_io_checks(core, interface, addresses, logger)
        _run_interface_link_tests(core, host, interface, addresses, pass_control_address, logger)
    except IncompleteCheck as exc:
        logger.error("INCOMPLETE: VXI-11.2 gateway P0 checks: %s", exc)
        return False
    except (AssertionError, OSError, RpcError, ValueError, Vxi11Error, struct.error) as exc:
        logger.error("FAIL: VXI-11.2 gateway P0 checks: %s", exc)
        return False
    finally:
        if core is not None:
            core.close()
    logger.info("PASS: VXI-11.2 gateway P0 checks")
    return True
