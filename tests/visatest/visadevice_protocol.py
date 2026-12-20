import time

from pyvisa.constants import ATNLineOperation, LineState, RENLineOperation, ResourceAttribute, StatusCode
from pyvisa.errors import VisaIOError
from pyvisa.resources import GPIBInterface, SerialInstrument

from gateway_rawrpc import fixture_id
from visadevice_base import visadevice_base
from visatest_outcomes import IncompleteTest


LLO, SPE, SPD, UNL, UNT = 0x11, 0x18, 0x19, 0x3F, 0x5F
LAD, TAD, SAD = 0x20, 0x40, 0x60
RQS = 0x40
IO_TIMEOUT_MS = 1000
RL_STATES = {"Local", "Local lockout", "Remote", "Remote lockout"}


def send_commands(bus: GPIBInterface, commands: bytes) -> None:
    count, _ = bus.send_command(commands)
    if count != len(commands):
        raise ValueError(f"GPIB command transfer was short: {count}/{len(commands)} bytes")


def write_device(bus: GPIBInterface, listener: bytes, data: bytes) -> None:
    send_commands(bus, bytes([UNL, TAD + bus.primary_address]) + listener)
    bus.control_atn(ATNLineOperation.deassert)
    if bus.write_raw(data) != len(data):
        raise ValueError(f"Short GPIB data write: {data!r}")


def expect_rl_state(console: SerialInstrument, expected: str) -> None:
    deadline = time.monotonic() + IO_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        console.timeout = max(1, int((deadline - time.monotonic()) * 1000))
        try:
            line = console.read().strip()
        except VisaIOError as exc:
            if exc.error_code != StatusCode.error_timeout:
                raise
            break
        if line in RL_STATES:
            if line != expected:
                raise ValueError(f"Expected {expected!r} from device console, got {line!r}")
            return
    raise ValueError(f"Device console did not report {expected!r}")


def check_ren_lockout(bus: GPIBInterface, listener: bytes, console: SerialInstrument) -> None:
    console.baud_rate = 115200
    console.read_termination = "\n"
    buffered = console.bytes_in_buffer
    if buffered:
        console.read_bytes(buffered)
    bus.control_ren(RENLineOperation.asrt)
    send_commands(bus, bytes([UNL]) + listener)
    expect_rl_state(console, "Remote")
    send_commands(bus, bytes([LLO]))
    expect_rl_state(console, "Remote lockout")
    bus.control_ren(RENLineOperation.deassert)
    expect_rl_state(console, "Local")

    bus.control_ren(RENLineOperation.asrt)
    send_commands(bus, bytes([LLO]))
    expect_rl_state(console, "Local lockout")
    bus.control_ren(RENLineOperation.deassert)
    expect_rl_state(console, "Local")


def check_serial_poll(bus: GPIBInterface, listener: bytes, talker: bytes) -> None:
    write_device(bus, listener, b"*CLS\n")
    write_device(bus, listener, b"SRQ\n")
    deadline = time.monotonic() + IO_TIMEOUT_MS / 1000
    while bus.get_visa_attribute(ResourceAttribute.gpib_srq_state) != LineState.asserted:
        if time.monotonic() >= deadline:
            raise ValueError("Device did not assert SRQ before the serial poll")
        time.sleep(0.01)

    send_commands(bus, bytes([UNL, LAD + bus.primary_address, SPE]) + talker)
    try:
        bus.control_atn(ATNLineOperation.deassert_handshake)
        # read_stb() would start a fresh poll on each call.
        first = bus.read_bytes(1)[0]
        second = bus.read_bytes(1)[0]
        if not (first & RQS and second & RQS):
            raise ValueError(f"Expected RQS in both status bytes, got {first:#04x} then {second:#04x}")
    finally:
        send_commands(bus, bytes([SPD, UNT, UNL]))


def check_extended_talker(bus: GPIBInterface, listener: bytes, talker: bytes) -> None:
    write_device(bus, listener, b"*IDN?\n")
    controller_listen = bytes([UNL, LAD + bus.primary_address])
    other_secondary = SAD + ((talker[1] - SAD + 1) % 31)
    send_commands(bus, controller_listen + talker + bytes([talker[0], other_secondary]))
    bus.control_atn(ATNLineOperation.deassert_handshake)
    try:
        unexpected = bus.read_bytes(1)
    except VisaIOError as exc:
        if exc.error_code != StatusCode.error_timeout:
            raise
    else:
        raise ValueError(f"Talker sent data after a nonmatching secondary address: {unexpected!r}")

    # Prove the timeout was not caused by an empty reply or a broken read path.
    send_commands(bus, controller_listen + talker)
    bus.control_atn(ATNLineOperation.deassert_handshake)
    reply = bus.read_raw()
    if not reply.startswith(b"Bateau,ieee488_device,"):
        raise IncompleteTest(f"expected an ieee488_device firmware fixture at this address, got {reply!r}")


def require_fixture(bus: GPIBInterface, listener: bytes, address: str) -> None:
    try:
        write_device(bus, listener, b"*IDN?\n")
        identity = bus.read_raw()
    except VisaIOError as exc:
        if exc.error_code == StatusCode.error_timeout:
            raise IncompleteTest(
                f"{address}: no ieee488_device firmware fixture responded; connect one at this address"
            ) from exc
        raise

    expected = fixture_id(address)
    if identity.strip() != expected.strip():
        raise IncompleteTest(
            f"{address}: expected ieee488_device firmware fixture identity {expected.strip()!r}, "
            f"got {identity.strip()!r}"
        )


class visadevice_protocol(visadevice_base):
    @classmethod
    def testmethods(cls) -> list[str]:
        return ["Protocol: REN clears lockout", "Protocol: repeated serial poll RQS", "Protocol: extended talker OSA"]

    def run(self, test: int) -> bool:
        name = self.testmethods()[test]
        interface = self.options.get("protocol_gpib")
        console_name = self.options.get("protocol_console")
        self.skipped = self.succeeded = self.failed = 0
        self.incomplete = 0
        for address in self.inst_addresses:
            parts = [int(part) for part in address.split(",")]
            try:
                if not interface:
                    raise IncompleteTest("select a dedicated GPIB interface with --protocol-gpib")
                if test == 0 and not console_name:
                    raise IncompleteTest("select the fixture's verbose serial console with --protocol-console")
                if test == 2 and len(parts) != 2:
                    raise IncompleteTest("configure a secondary address with -a primary,secondary")

                secondary = bytes([SAD + parts[1]]) if len(parts) == 2 else b""
                listener = bytes([LAD + parts[0]]) + secondary
                talker = bytes([TAD + parts[0]]) + secondary
                with self.rm.open_resource(interface) as bus:
                    if not isinstance(bus, GPIBInterface):
                        raise ValueError("--protocol-gpib must name a GPIB INTFC resource")
                    if parts[0] == bus.primary_address:
                        raise ValueError("Controller and instrument primary addresses must differ")
                    bus.timeout = IO_TIMEOUT_MS
                    bus.send_ifc()
                    try:
                        bus.control_ren(RENLineOperation.deassert)
                        require_fixture(bus, listener, address)
                        if test == 0:
                            with self.rm.open_resource(console_name) as console:
                                if not isinstance(console, SerialInstrument):
                                    raise ValueError("--protocol-console must name a VISA ASRL resource")
                                check_ren_lockout(bus, listener, console)
                        elif test == 1:
                            check_serial_poll(bus, listener, talker)
                        else:
                            check_extended_talker(bus, listener, talker)
                    finally:
                        bus.control_ren(RENLineOperation.deassert)
                        bus.send_ifc()
            except IncompleteTest as exc:
                self.logger.warning(f"{name} ({address}): INCOMPLETE: {exc}")
                self.incomplete += 1
            except (ValueError, VisaIOError) as exc:
                self.logger.error(f"{name} ({address}): FAILED: {exc}")
                self.failed += 1
            else:
                self.logger.info(f"{name} ({address}): OK")
                self.succeeded += 1
        return self.failed == 0 and self.incomplete == 0
