"""VXI-11 raw RPC client and fixture helpers shared by the P0 and P1 gateway tests."""

import logging
import random
import socket
import struct
from contextlib import ExitStack
from dataclasses import dataclass

from typing_extensions import Self
from visatest_outcomes import IncompleteTest

logger = logging.getLogger(__name__)

PORTMAP_PROGRAM = 100000
PORTMAP_VERSION = 2
PORTMAP_GETPORT = 3
VXI11_CORE_PROGRAM = 0x0607AF
VXI11_ASYNC_PROGRAM = 0x0607B0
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
READ_COUNT, READ_CHR, READ_END = 1, 2, 4

DOCMD_SEND_COMMAND = 0x020000
DOCMD_BUS_STATUS = 0x020001
DOCMD_ATN_CONTROL = 0x020002
DOCMD_REN_CONTROL = 0x020003
DOCMD_PASS_CONTROL = 0x020004
DOCMD_BUS_ADDRESS = 0x02000A
DOCMD_IFC_CONTROL = 0x020010

_RPC_NAMES = {
    PORTMAP_PROGRAM: ("Portmapper", {PORTMAP_GETPORT: "PMAPPROC_GETPORT"}),
    VXI11_CORE_PROGRAM: (
        "VXI-11 Core",
        {
            VXI11_CREATE_LINK: "CREATE_LINK",
            VXI11_DEVICE_WRITE: "DEVICE_WRITE",
            VXI11_DEVICE_READ: "DEVICE_READ",
            13: "DEVICE_READSTB",
            14: "DEVICE_TRIGGER",
            15: "DEVICE_CLEAR",
            16: "DEVICE_REMOTE",
            17: "DEVICE_LOCAL",
            18: "DEVICE_LOCK",
            19: "DEVICE_UNLOCK",
            20: "DEVICE_ENABLE_SRQ",
            VXI11_DOCMD: "DEVICE_DOCMD",
            VXI11_DESTROY_LINK: "DESTROY_LINK",
            25: "CREATE_INTR_CHAN",
            26: "DESTROY_INTR_CHAN",
        },
    ),
    VXI11_ASYNC_PROGRAM: ("VXI-11 Async", {1: "DEVICE_ABORT"}),
}


class RpcError(Exception):
    """An ONC/RPC transport or protocol error."""


class RpcAcceptError(RpcError):
    def __init__(self, status: int):
        super().__init__(f"ONC/RPC call rejected with accept status {status}")
        self.status = status


class Vxi11Error(Exception):
    """A VXI-11 operation returned a nonzero device error."""

    def __init__(self, operation: str, error: int):
        super().__init__(f"{operation} returned VXI-11 error {error}")
        self.operation = operation
        self.error = error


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
        value = self.data[self.offset : end]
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
        return self.data[self.offset :]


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
        self._next_xid = random.getrandbits(32)
        self.last_xid: int | None = None

    @classmethod
    def connect(cls, host: str, port: int, timeout: float) -> "RpcClient":
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        return cls(sock)

    def close(self) -> None:
        self.sock.close()

    def call(
        self,
        program: int,
        version: int,
        procedure: int,
        arguments: bytes,
        *,
        io_timeout_ms: int | None = None,
    ) -> bytes:
        if io_timeout_ms is None:
            return self._call(program, version, procedure, arguments)
        # Allow the server its full bus timeout plus time to deliver the reply.
        original = self.sock.gettimeout()
        self.sock.settimeout((io_timeout_ms + DEFAULT_TIMEOUT_MS) / 1000)
        try:
            return self._call(program, version, procedure, arguments)
        finally:
            self.sock.settimeout(original)

    def _call(
        self, program: int, version: int, procedure: int, arguments: bytes
    ) -> bytes:
        return self.receive(self.submit(program, version, procedure, arguments))

    def submit(
        self, program: int, version: int, procedure: int, arguments: bytes
    ) -> int:
        xid = self._next_xid
        self._next_xid = (xid + 1) & 0xFFFFFFFF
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
        self.last_xid = xid
        if logger.isEnabledFor(logging.DEBUG):
            program_name, procedures = _RPC_NAMES.get(program, ("Unknown program", {}))
            procedure_name = (
                "NULL"
                if procedure == 0
                else procedures.get(procedure, "Unknown procedure")
            )
            logger.debug(
                f"RPC TX {program_name} {procedure_name} ({len(arguments)} bytes): {arguments.hex()}"
            )
        return xid

    def receive(self, xid: int) -> bytes:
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
            raise RpcAcceptError(accept_status)
        return reader.remaining()

    @classmethod
    def connect_via_portmap(
        cls, host: str, program: int, version: int, timeout: float
    ) -> "RpcClient":
        with cls.connect(host, PORTMAP_PORT, timeout) as portmap:
            args = XdrWriter()
            args.uint(program)
            args.uint(version)
            args.uint(6)  # IPPROTO_TCP
            args.uint(0)
            response = XdrReader(
                portmap.call(
                    PORTMAP_PROGRAM, PORTMAP_VERSION, PORTMAP_GETPORT, bytes(args.data)
                )
            )
            port = response.uint()
        if port == 0:
            raise RpcError(
                f"Portmapper has no TCP port for program {program:#x} version {version}"
            )
        if port > 65535:
            raise RpcError(f"Portmapper returned invalid TCP port {port}")
        return cls.connect(host, port, timeout)

    def __enter__(self) -> Self:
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
        self.rpc = RpcClient.connect_via_portmap(
            host, VXI11_CORE_PROGRAM, VXI11_CORE_VERSION, timeout
        )

    def close(self) -> None:
        self.rpc.close()

    def create_link(
        self,
        device: str,
        client_id: int = 1,
        *,
        lock: bool = False,
        lock_timeout_ms: int = 0,
    ) -> Link:
        args = XdrWriter()
        args.int(client_id)
        args.boolean(lock)
        args.uint(lock_timeout_ms)
        args.string(device)
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                VXI11_CREATE_LINK,
                bytes(args.data),
                io_timeout_ms=lock_timeout_ms,
            )
        )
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
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                VXI11_DESTROY_LINK,
                bytes(args.data),
            )
        )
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
        *,
        waitlock: bool = False,
        lock_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, int]:
        args = XdrWriter()
        args.int(lid)
        args.uint(io_timeout_ms)
        args.uint(lock_timeout_ms)
        args.int((8 if end else 0) | int(waitlock))
        args.opaque(data)
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                VXI11_DEVICE_WRITE,
                bytes(args.data),
                io_timeout_ms=io_timeout_ms + (lock_timeout_ms if waitlock else 0),
            )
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
        *,
        waitlock: bool = False,
        lock_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, int, bytes]:
        args = XdrWriter()
        args.int(lid)
        args.uint(request_size)
        args.uint(io_timeout_ms)
        args.uint(lock_timeout_ms)
        args.int((128 if term_char is not None else 0) | int(waitlock))
        if term_char is None:
            args.int(0)
        elif 0 <= term_char <= 255:
            args.int(term_char if term_char < 128 else term_char - 256)
        else:
            raise ValueError(
                f"VXI-11 termination character is not an octet: {term_char}"
            )
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                VXI11_DEVICE_READ,
                bytes(args.data),
                io_timeout_ms=io_timeout_ms + (lock_timeout_ms if waitlock else 0),
            )
        )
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
        *,
        network_order: bool = True,
        waitlock: bool = False,
        lock_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, bytes]:
        args = XdrWriter()
        args.int(lid)
        args.int(int(waitlock))
        args.uint(io_timeout_ms)
        args.uint(lock_timeout_ms)
        args.int(command)
        args.boolean(network_order)
        args.int(data_size)
        args.opaque(data_in)
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                VXI11_DOCMD,
                bytes(args.data),
                io_timeout_ms=io_timeout_ms + (lock_timeout_ms if waitlock else 0),
            )
        )
        error = response.int()
        data_out = response.opaque()
        if response.remaining():
            raise RpcError("Unexpected trailing data in device_docmd response")
        return error, data_out

    def _error_call(
        self, proc: int, args: bytes, timeout_ms: int = DEFAULT_TIMEOUT_MS
    ) -> int:
        return decode_error(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                proc,
                args,
                io_timeout_ms=timeout_ms,
            )
        )

    def generic(
        self,
        lid: int,
        procedure: int,
        *,
        waitlock: bool = False,
        lock_timeout_ms: int = 0,
        io_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> int:
        if procedure not in (14, 15, 16, 17):
            raise ValueError(f"Not a generic control procedure: {procedure}")
        return self._error_call(
            procedure,
            struct.pack(">iiII", lid, int(waitlock), lock_timeout_ms, io_timeout_ms),
            io_timeout_ms + lock_timeout_ms,
        )

    def readstb(
        self,
        lid: int,
        *,
        waitlock: bool = False,
        lock_timeout_ms: int = 0,
        io_timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> tuple[int, int]:
        args = struct.pack(">iiII", lid, int(waitlock), lock_timeout_ms, io_timeout_ms)
        response = XdrReader(
            self.rpc.call(
                VXI11_CORE_PROGRAM,
                VXI11_CORE_VERSION,
                13,
                args,
                io_timeout_ms=io_timeout_ms + lock_timeout_ms,
            )
        )
        error, stb = response.int(), response.uint()
        if response.remaining() or stb > 255:
            raise RpcError("Invalid device_readstb response")
        return error, stb

    def lock(
        self, lid: int, *, waitlock: bool = False, lock_timeout_ms: int = 0
    ) -> int:
        return self._error_call(
            18,
            struct.pack(">iiI", lid, int(waitlock), lock_timeout_ms),
            lock_timeout_ms,
        )

    def unlock(self, lid: int) -> int:
        return self._error_call(19, struct.pack(">i", lid))

    def enable_srq(self, lid: int, enable: bool, handle: bytes) -> int:
        if len(handle) > 40:
            raise ValueError("An SRQ handle is limited to 40 bytes")
        args = XdrWriter()
        args.int(lid)
        args.boolean(enable)
        args.opaque(handle)
        return self._error_call(20, bytes(args.data))

    def create_intr_chan(
        self,
        host: str,
        port: int,
        *,
        family: int = 0,
        program: int = 0x0607B1,
        version: int = 1,
    ) -> int:
        args = socket.inet_pton(socket.AF_INET, host) + struct.pack(
            ">IIII", port, program, version, family
        )
        return self._error_call(25, args)

    def destroy_intr_chan(self) -> int:
        return self._error_call(26, b"")


def decode_error(reply: bytes) -> int:
    if len(reply) != 4:
        raise RpcError(f"Expected a single VXI-11 error word, got {len(reply)} bytes")
    return struct.unpack(">i", reply)[0]


def expect_docmd(
    core: Vxi11Core, lid: int, command: int, value: bytes, data_size: int
) -> bytes:
    error, data_out = core.docmd(lid, command, value, data_size)
    if error:
        raise Vxi11Error(f"device_docmd({command:#x})", error)
    return data_out


def bus_status(core: Vxi11Core, lid: int, selector: int) -> int:
    response = expect_docmd(core, lid, DOCMD_BUS_STATUS, struct.pack(">H", selector), 2)
    if len(response) != 2:
        raise AssertionError(
            f"Bus Status selector {selector} returned {len(response)} bytes"
        )
    return struct.unpack(">H", response)[0]


def send_interface_commands(core: Vxi11Core, lid: int, commands: bytes) -> None:
    response = expect_docmd(core, lid, DOCMD_SEND_COMMAND, commands, 1)
    if response != commands:
        raise AssertionError(
            f"Send Command echo mismatch: expected {commands!r}, got {response!r}"
        )


def write_all(core: Vxi11Core, lid: int, data: bytes, end: bool) -> None:
    error, size = core.device_write(
        lid, data, end=end, io_timeout_ms=_transfer_timeout_ms(len(data))
    )
    if error or size != len(data):
        raise AssertionError(
            f"device_write expected {len(data)} bytes, got error {error}, size {size}"
        )


def _transfer_timeout_ms(size: int) -> int:
    # Allow 0.2 ms per byte, as in the long-read fixture test.
    return DEFAULT_TIMEOUT_MS + (size + 4) // 5


def expect_read(
    core: Vxi11Core,
    lid: int,
    request_size: int,
    expected: bytes,
    expected_reason: int,
    term_char: int | None = None,
) -> bool:
    """Check bytes and exact reasons across RPCs; return whether a server buffer filled."""
    offset = 0
    while True:
        remaining = request_size - offset
        error, reason, data = core.device_read(
            lid,
            remaining,
            term_char=term_char,
            io_timeout_ms=_transfer_timeout_ms(remaining),
        )
        wanted = expected[offset : offset + len(data)]
        if error or len(data) > remaining or data != wanted:
            raise AssertionError(
                f"device_read({remaining}) at offset {offset}: error {error}, {len(data)} bytes; "
                f"expected prefix {wanted[:48]!r}, got {data[:48]!r}"
            )
        offset += len(data)
        if reason == expected_reason and offset == len(expected):
            return offset > len(data)
        # VXI-11 B.6.23: reason 0 alone permits a short, buffer-limited reply.
        # It cannot hide a count, matching character or the fixture's final EOI.
        if (
            reason
            or not data
            or offset >= len(expected)
            or offset >= request_size
            or (term_char is not None and term_char in data)
        ):
            raise AssertionError(
                f"device_read stopped at {offset}/{len(expected)} bytes with reason {reason:#x}; "
                f"expected final reason {expected_reason:#x}"
            )


def fixture_count(core: Vxi11Core, lid: int, query: bytes = b"HOLDCMD?\n") -> int:
    """Read a fixture counter or setting; old firmware without the query leaves the test INCOMPLETE."""
    write_all(core, lid, query, end=True)
    error, _, data = core.device_read(lid, 64, term_char=10, io_timeout_ms=1000)
    if error or not data.strip().isdigit():
        write_all(core, lid, b"*CLS\n", end=True)
        raise IncompleteTest(
            f"fixture did not answer {query.strip().decode()} (error {error}, {data!r}); reflash it "
            "with the current firmware"
        )
    return int(data)


def _restore_fixture_debug(
    core: Vxi11Core, resource: str, level: int, logger: logging.Logger
) -> None:
    try:
        link = core.create_link(resource)
        try:
            write_all(core, link.lid, f"DEBUG {level}\n".encode(), end=True)
        finally:
            error = core.destroy_link(link.lid)
            if error:
                raise Vxi11Error("destroy_link", error)
    except (OSError, RpcError, Vxi11Error, AssertionError) as exc:
        logger.warning(f"Could not restore DEBUG {level} on fixture {resource}: {exc}")


def enable_fixture_debug(
    core: Vxi11Core,
    lid: int,
    resource: str,
    logger: logging.Logger,
    restores: ExitStack,
) -> None:
    """Set DEBUG 2 on an identified fixture and schedule restoration on the same connection.

    :raises IncompleteTest: if the previous fixture level cannot be determined.
    """
    level = fixture_count(core, lid, b"DEBUG?\n")
    if not 0 <= level <= 2:
        raise IncompleteTest(
            f"{resource}: unexpected DEBUG? level {level}; check the fixture firmware"
        )
    restores.callback(_restore_fixture_debug, core, resource, level, logger)
    write_all(core, lid, b"DEBUG 2\n", end=True)


def fixture_id(address: str) -> bytes:
    # The fixture reports its own primary[.secondary] in the serial-number field.
    serial = ".".join(str(int(part)) for part in address.split(","))
    return f"Bateau,ieee488_device,{serial},1.0\r\n".encode("ascii")


def require_fixture(core: Vxi11Core, lid: int, address: str) -> None:
    """Confirm an IEEE-488 address is running this repository's fixture firmware."""
    for data in (b"EOS\n", b"*IDN?\n"):
        error, size = core.device_write(
            lid, data, end=True, io_timeout_ms=_transfer_timeout_ms(len(data))
        )
        if error == 15:
            raise IncompleteTest(
                f"{address}: fixture did not acknowledge preflight; connect an ieee488_device firmware fixture"
            )
        if error:
            raise Vxi11Error("write fixture preflight", error)
        if size != len(data):
            raise AssertionError(
                f"{address}: fixture preflight wrote {size}/{len(data)} bytes"
            )
    error, reason, data = core.device_read(lid, 256, io_timeout_ms=DEFAULT_TIMEOUT_MS)
    if error == 15:
        raise IncompleteTest(
            f"{address}: no ieee488_device firmware fixture responded to *IDN?; connect one at this address"
        )
    if error:
        raise Vxi11Error("read fixture identity", error)
    expected = fixture_id(address)
    if data != expected:
        raise IncompleteTest(
            f"{address}: expected ieee488_device firmware fixture identity {expected!r}, got {data!r}"
        )
    if reason != READ_END:
        raise AssertionError(
            f"{address}: fixture identity ended with reason {reason:#x}, expected {READ_END:#x}"
        )
