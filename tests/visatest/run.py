# This is a test of the various devices, via a VXI-11.2 gateway or any other VISA device.
# It tests both the devices, the gateway/device and the IVI backends to pyvisa-py
#
# Tests performed:
# 1. basic communication with the device
# 2. EOI/EOS handling
# 3. the ability to read and write large sets of data to and from the device
# 4. SRQ handling
# .....
#
# .. all via a choice of IVI backends:
# * pyvisa-py (use at least 0.8.2 or the github versions from after 2026-07-30)
# * NI-Visa
# * Keyight visa
# * R&S visa
#
# TODO:
# ppoll, via DOCMD. Few gateways support that.
#

import argparse
import atexit
import logging
import sys
from contextlib import ExitStack
from contextvars import ContextVar
from pathlib import Path

import pyvisa.util
from evidence_files import describe
from fixture_console import check_consoles, record_consoles
from gateway_logic_analyzer import (
    CONTROL_MODES,
    SIGNALS,
    LogicAnalyzer,
    LogicAnalyzerError,
    load_channel_map,
)
from gateway_tshark import Capture, CaptureError
from visadevice_attributes import visadevice_attributes
from visadevice_base import visadevice_base
from visadevice_delay import visadevice_delay
from visadevice_end import visadevice_end
from visadevice_gateway_rawrpc import visadevice_gateway_rawrpc
from visadevice_lock import visadevice_lock
from visadevice_longrd import visadevice_longrd
from visadevice_longwr import visadevice_longwr
from visadevice_protocol import visadevice_protocol
from visadevice_remotelocal import visadevice_remotelocal
from visadevice_testsrq import visadevice_testsrq
from visadevice_trigger import visadevice_trigger

DEFAULT_IP = "192.168.7.116"
DEFAULT_INST = 0
DEFAULT_PROVIDER = ""
DEFAULT_TEST = 0
DEFAULT_TYPE = "gateway"  # "vxi11", "hislip", "socket", "gateway"
# DEFAULT_IP = "127.0.0.1"
# DEFAULT_INST = 0
# DEFAULT_PROVIDER = "py"
# DEFAULT_TEST = 8

LOG_FORMAT = "%(asctime)s - %(levelname)s - %(logprefix)s - %(message)s"
logger = logging.getLogger(__name__)


def _number_ranges(numbers: list[int]) -> str:
    """Format registered test numbers, grouping only consecutive ones."""
    ranges: list[tuple[int, int]] = []
    for number in sorted(numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], number)
        else:
            ranges.append((number, number))
    return ", ".join(
        str(start) if start == end else f"{start}–{end}" for start, end in ranges
    )


def _log_evidence(level: int, files: str, options: list[str]) -> None:
    """After a failed or incomplete test, name its saved evidence files, or the options that save them."""
    if files:
        logger.log(level, f"Evidence for this test: {files}")
    elif options:
        logger.log(
            level,
            f"No evidence files saved for this test; rerun with {', '.join(options)} to save them",
        )
    else:
        logger.log(
            level,
            "No evidence files saved for this test; see the capture messages above",
        )


def main():
    with ExitStack() as cleanup:
        _main(cleanup)


def _main(cleanup: ExitStack):
    # Parse command line arguments

    # The names to use for the tests, indexed by test number. The first test is 0, which means all tests.
    # Use 2 digits for the number, so that the list is nicely aligned. The first test is 0, which means all tests.
    test_names = " 0 All\n"
    # The test classes to use
    testers = [
        visadevice_base,
        visadevice_end,
        visadevice_testsrq,
        visadevice_longrd,
        visadevice_longwr,
        visadevice_delay,
        visadevice_lock,
        visadevice_trigger,
        visadevice_remotelocal,
        visadevice_protocol,
        visadevice_gateway_rawrpc,
        # visadevice_attributes, # not included in the tests
    ]
    # the array of testers, indexed by test number. The first tester is the base tests, the second is the SRQ tests.
    test_steps = []
    global_test_nr = 1
    for tester in testers:
        tester_steps = tester.testmethods()
        for local_test_nr, step in enumerate(tester_steps):
            test_steps.append((tester, step, global_test_nr, local_test_nr))
            test_names = test_names + f"{global_test_nr:2} {step}\n"
            global_test_nr += 1

    def numbers_for(*groups: type) -> list[int]:
        return [number for tester, _, number, _ in test_steps if tester in groups]

    # Lists follow the same local indices that each tester's run() dispatches.
    local_gpib = numbers_for(visadevice_protocol)
    raw_rpc = numbers_for(visadevice_gateway_rawrpc)
    lan_visa = numbers_for(
        *(
            t
            for t in testers
            if t not in (visadevice_protocol, visadevice_gateway_rawrpc)
        )
    )
    raw_tests = _number_ranges(raw_rpc)
    control_test, interrupt_test, locking_test, recovery_test, p0_test = raw_rpc
    p1_tests = _number_ranges(raw_rpc[:-1])
    # Tests with LAN traffic to capture: tests 20–22 use a local GPIB interface.
    tshark_tests = lan_visa + raw_rpc
    # all_tests = _number_ranges(numbers_for(*testers))

    parser = argparse.ArgumentParser(
        description="Test VXI-11.2 gateways and other VISA devices",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "device_ip",
        type=str,
        nargs="?",
        default=DEFAULT_IP,
        help=f"Device or gateway IP for LAN tests {_number_ranges(lan_visa + raw_rpc)} and --attributes. Default: {DEFAULT_IP}.",
    )
    parser.add_argument(
        "-t",
        "--type",
        type=str,
        default=DEFAULT_TYPE,
        choices=["vxi11", "hislip", "socket", "gateway"],
        help=f"Device type for all tests and --attributes. Default: '{DEFAULT_TYPE}'.\n"
        f"Raw-RPC tests {raw_tests} run only with 'gateway'.",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=0,
        help=f"Override the port for socket or HiSLIP connections in tests {_number_ranges(lan_visa)} and --attributes.\n"
        "Default: 0 uses the transport default (socket: 5025; HiSLIP: 4880).",
    )
    parser.add_argument(
        "-a",
        "--addresses",
        type=str,
        default=str(DEFAULT_INST),
        help=f"Bus addresses for all tests and --attributes. If you specify multiple addresses, separate them by ';' and surround the entire set with quotes. Default: {DEFAULT_INST}.\n"
        f"Use 'primary,secondary' for extended addressing (required by test {local_gpib[2]}).\n"
        "Examples: '1' or '1;2,0;2,1'. Ignored for socket; normally 0 for HiSLIP and VXI-11.",
    )
    parser.add_argument(
        "-V",
        "--visa-provider",
        type=str,
        default=DEFAULT_PROVIDER,
        choices=visadevice_base.get_possible_visa_providers(),
        help=f"Select the VISA provider for tests {_number_ranges(lan_visa + local_gpib)}, --discover and --attributes.\n"
        "Default: system provider.\n"
        "Use 'py' for pyvisa-py, 'ni' for NI-VISA, 'keysight' for Keysight VISA, 'rs' for R&S VISA.\n"
        "Use --info or pyvisa-info to list available providers.",
    )

    parser.add_argument(
        "-T",
        "--test",
        metavar="TEST",
        nargs="+",
        type=int,
        choices=range(len(test_steps) + 1),
        default=[DEFAULT_TEST],
        help=f"One or more test numbers to run (separated by spaces). Valid values are 0, or 1..{len(test_steps)}.\n{test_names}",
    )
    parser.add_argument(
        "-cs",
        "--auto-chunk-size",
        action="store_true",
        help=f"Optional for long-transfer tests {_number_ranges(numbers_for(visadevice_longrd, visadevice_longwr))}: "
        "adjust the chunk size for gateways that need it.",
    )
    parser.add_argument(
        "--protocol-gpib",
        metavar="GPIB0::INTFC",
        help=f"Required for local GPIB tests {_number_ranges(local_gpib)}: select a dedicated bus (uses IFC and changes REN).",
    )
    parser.add_argument(
        "--fixture-console",
        action="append",
        default=[],
        metavar="ADDRESS=PORT",
        help=f"For REN lockout test {local_gpib[0]}, the trigger and remote/local observations in test {control_test},\n"
        "and --fixture-console-log: map each fixture's 115200-baud serial console to its address,\n"
        "exactly as given with -a. Repeat per fixture.\n"
        "PORT is a serial device (e.g. /dev/cu.usbmodem1234 or COM3) or a pyserial URL; it does not use VISA.\n"
        "Each console is opened once at startup to check it; a failure lists the serial ports found.\n"
        "The tests select verbose console output with the fixture's DEBUG command, and restore it afterwards.\n"
        "They then require the console to log an *IDN? exchange in full, which proves that the port is that\n"
        "fixture's console and that no other program (such as a serial monitor) is reading it.",
    )
    parser.add_argument(
        "--fixture-console-log",
        metavar="DIRECTORY",
        help="Save the output of each --fixture-console during each selected test, as one timestamped log\n"
        "per test and fixture. Off by default. Unless a test sets its own level or --fixture-debug is used,\n"
        "the log reflects the fixture's current DEBUG level.",
    )
    parser.add_argument(
        "--fixture-debug",
        action="store_true",
        help="For debugging only: temporarily set DEBUG 2 on identified firmware fixtures in tests\n"
        f"that do not set their own level (tests {local_gpib[0]} and {control_test} manage their own).\n"
        "Does not work on other instruments. Verbose output may change timing and cause test errors.",
    )
    parser.add_argument(
        "--gateway-interface",
        default="gpib0",
        help=f"Select the gateway SICL interface, including raw-RPC tests {raw_tests}. Default: gpib0.",
    )
    parser.add_argument(
        "--gateway-pass-control-address",
        metavar="ADDRESS",
        type=int,
        choices=range(31),
        help=f"Required for the final Pass Control check in test {p0_test}: supply the peer controller address (0–30).\n"
        "Restore control outside the suite before reuse.",
    )
    parser.add_argument(
        "--gateway-isolated-bus",
        action="store_true",
        help=f"Required for live raw-RPC tests {raw_tests}: confirm an isolated, quiescent fixture bus.",
    )
    parser.add_argument(
        "--gateway-peer-server",
        metavar="HOST",
        help=f"Optional for test {locking_test}: supply a second LAN server for the cross-server lock check.",
    )
    parser.add_argument(
        "--gateway-evidence",
        metavar="JSON",
        help=f"Supply a reviewed evidence manifest for tests {p1_tests}; missing evidence leaves a check INCOMPLETE.\n"
        "Each entry needs a capture file, observation and verdict; partial transfers also need accepted_bytes.\n"
        "Partial counts and same-target order decoded from --logic-analyzer traces need no entry.\n"
        f"  {control_test}: GPIB control commands/handshakes correlated with RPC requests and replies.\n"
        f"  {interrupt_test}: physical SRQ edges and serial polls correlated with LAN callbacks.\n"
        f"  {locking_test}: GPIB serialization, partial-write count and timeout-disable behavior or non-applicability.\n"
        f"  {recovery_test}: GPIB partial counts, abort exclusions, device I/O faults, channel teardown and abort reply order.\n"
        "TShark can supply the last two network observations; see the capture options below.",
    )
    parser.add_argument(
        "--gateway-run-id",
        help=f"Required with --gateway-evidence for tests {p1_tests}. The manifest must match this run ID,\n"
        "gateway host, GPIB interface and ordered device addresses. Not required for --tshark alone.",
    )
    parser.add_argument(
        "--tshark",
        nargs=2,
        metavar=("INTERFACE", "DIRECTORY"),
        help=f"Save one LAN pcapng per selected LAN test ({_number_ranges(tshark_tests)}). Off by default.\n"
        f"Tests {p1_tests} also check RPC calls in it. A client capture can establish disconnect-channels\n"
        f"in test {recovery_test}, not gateway transmit order.\n"
        "No LAN capture replaces physical GPIB traces, fixture observations or controlled fault tests.",
    )
    parser.add_argument(
        "--tshark-gateway-side",
        action="store_true",
        help=f"Let test {recovery_test} verify from the capture the exact packet order at the gateway.\n"
        "Use only with a gateway-link tap or an order-preserving mirror of the gateway port,\n"
        "specifying otherwise may lead to false test results.",
    )
    parser.add_argument(
        "--logic-analyzer",
        nargs=2,
        metavar=("{manual,auto}", "DIRECTORY"),
        help="Trace the GPIB bus with a DSView logic analyzer (dsview-ctl) in each selected test. Off by default.\n"
        f"Saves one VCD per case of {p1_tests}, per bus phase of {p0_test} and per test otherwise.\n"
        "Use 'manual' to start and set up DSView yourself, or 'auto' to let the suite do it.\n"
        f"In tests {raw_tests}, a trace that does not cover its operations leaves the check INCOMPLETE.\n"
        "With sigrok-cli installed, the traces are decoded to check partial byte counts,\n"
        "serialization, serial polls and control sequences automatically.",
    )
    parser.add_argument(
        "--logic-analyzer-map",
        metavar="JSON",
        help="Override the analyzer wiring with a JSON object mapping each of the 16 signals\n"
        f"({', '.join(SIGNALS)}) to an analyzer channel.\n"
        "Default: channels 0–15 in that order.",
    )
    parser.add_argument(
        "-L",
        "--log-level",
        type=str.upper,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Set logging verbosity for the runner, test modules and VISA backends. Default: INFO.",
    )
    parser.add_argument(
        "-o",
        "--log-file",
        metavar="FILE",
        help="Write log messages to FILE instead of logging to the console.",
    )
    parser.add_argument(
        "--discover",
        type=str,
        nargs="?",
        const=None,
        default=False,
        choices=["id"],
        metavar="id",
        help="Discover VISA devices and exit without running numbered tests. Uses --log-level and --visa-provider.\n"
        "Specify 'id' to also query *IDN?; this may disturb older devices.",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Show available VISA providers and exit without running numbered tests (equivalent to pyvisa-info).",
    )

    parser.add_argument(
        "--attributes",
        action="store_true",
        help="Show VISA instrument attributes and exit without running numbered tests. Uses the VISA connection options.",
    )

    options = {}
    args = parser.parse_args()
    fixture_consoles: dict[str, str] = {}
    for entry in args.fixture_console:
        address, sep, console = entry.partition("=")
        if not sep or not address or not console:
            parser.error(f"--fixture-console expects ADDRESS=PORT, got {entry!r}")
        if address not in args.addresses.split(";"):
            parser.error(
                f"--fixture-console address {address!r} is not one of the -a addresses {args.addresses!r}"
            )
        if address in fixture_consoles or console in fixture_consoles.values():
            parser.error(f"--fixture-console {entry!r} repeats an address or console")
        fixture_consoles[address] = console
    if args.tshark_gateway_side and not args.tshark:
        parser.error("--tshark-gateway-side requires --tshark")
    no_tests = args.info or args.discover is not False or args.attributes
    if args.tshark and (
        no_tests or not any(n == 0 or n in tshark_tests for n in args.test)
    ):
        parser.error(
            f"--tshark requires a selected test in {_number_ranges(tshark_tests)}"
        )
    if args.logic_analyzer_map and not args.logic_analyzer:
        parser.error("--logic-analyzer-map requires --logic-analyzer")
    if args.logic_analyzer and no_tests:
        parser.error(
            "--logic-analyzer requires numbered tests, not --info, --discover or --attributes"
        )
    analyzer = None
    if args.logic_analyzer:
        control, directory = args.logic_analyzer
        if control not in CONTROL_MODES:
            parser.error(
                f"--logic-analyzer control must be one of {', '.join(CONTROL_MODES)}"
            )
        try:
            analyzer = LogicAnalyzer(
                Path(directory),
                load_channel_map(args.logic_analyzer_map),
                control=control,
            )
        except (ValueError, LogicAnalyzerError) as exc:
            parser.error(str(exc))
    console_tests = (local_gpib[0], control_test)
    if args.fixture_console_log and (not fixture_consoles or no_tests):
        parser.error(
            "--fixture-console-log requires --fixture-console and numbered tests"
        )
    if (
        fixture_consoles
        and not args.fixture_console_log
        and (no_tests or not any(n == 0 or n in console_tests for n in args.test))
    ):
        parser.error(
            f"--fixture-console requires a selected test in {_number_ranges(list(console_tests))}, "
            "or --fixture-console-log"
        )
    if args.fixture_console_log:
        try:
            Path(args.fixture_console_log).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            parser.error(f"--fixture-console-log: cannot create the directory ({exc})")
    if fixture_consoles:
        try:
            check_consoles(fixture_consoles)
        except ValueError as exc:
            parser.error(str(exc))
    logprefix = ContextVar("logprefix", default="-")

    def add_logprefix(record: logging.LogRecord) -> bool:
        record.__dict__["logprefix"] = logprefix.get()
        return True

    root_logger = logging.getLogger()
    handler: logging.Handler | None = None
    if args.log_file is not None:
        try:
            handler = logging.FileHandler(args.log_file, encoding="utf-8", mode="w")
        except OSError as exc:
            parser.error(f"cannot open log file: {exc}")
        for existing_handler in root_logger.handlers[:]:
            root_logger.removeHandler(existing_handler)
            cleanup.callback(root_logger.addHandler, existing_handler)
    elif not root_logger.handlers:
        handler = logging.StreamHandler()

    if handler is not None:
        cleanup.callback(handler.close)
        root_logger.addHandler(handler)
        cleanup.callback(root_logger.removeHandler, handler)

    formatter = logging.Formatter(LOG_FORMAT)
    for active_handler in root_logger.handlers:
        cleanup.callback(active_handler.setFormatter, active_handler.formatter)
        active_handler.setFormatter(formatter)
        active_handler.addFilter(add_logprefix)
        cleanup.callback(active_handler.removeFilter, add_logprefix)

    for configured_logger in (
        root_logger,
        logging.getLogger("pyvisa"),
        logging.getLogger("pyvisa-py"),
    ):
        cleanup.callback(configured_logger.setLevel, configured_logger.level)
        configured_logger.setLevel(args.log_level)

    if args.info:
        # This is the same as pyvisa-info()
        pyvisa.util.get_debug_info(True)
        sys.exit(0)

    visa_provider = args.visa_provider
    if len(visa_provider) == 0:
        visa_provider = None

    if args.discover is not False:
        logger.info(
            f"Discovering VISA devices using VISA provider '{visa_provider if visa_provider else 'default'}'..."
        )
        try:
            # the visadevice_base class is used to discover the devices,
            # because it has the discover_visa_devices() method. The Ip address etc are just dummy values
            t = visadevice_base(visa_provider, "127.0.0.1", "0", "gateway", 0, {})
        except Exception as e:  # noqa: BLE001
            logger.error(
                f"Failed to get resource manager for VISA provider '{visa_provider if visa_provider else 'default'}': {e}"
            )
            sys.exit(1)

        devices = t.discover_visa_devices(args.discover == "id")
        if len(devices) == 0:
            logger.info("No VISA devices found.")
        else:
            print(f"Found {len(devices)} VISA devices:")
            for device in devices:
                print(f"  {device}")
        sys.exit(0)

    options["auto_chunk_size"] = args.auto_chunk_size
    options["protocol_gpib"] = args.protocol_gpib
    options["fixture_console"] = fixture_consoles
    options["gateway_interface"] = args.gateway_interface
    options["gateway_pass_control_address"] = args.gateway_pass_control_address
    for key in (
        "gateway_isolated_bus",
        "gateway_peer_server",
        "gateway_evidence",
        "gateway_run_id",
    ):
        options[key] = getattr(args, key)

    addresses = args.addresses

    tests_to_run = args.test

    device_ip = args.device_ip
    resource_type = args.type
    port = args.port
    if resource_type == "socket":
        addresses = "0"  # socket type does not use addresses, but we need to pass something to the test classes.

    if isinstance(addresses, int):
        addresses = str(addresses)
    address_list = visadevice_base.validate_instrument_addresses(
        addresses, resource_type
    )
    if address_list is None:
        logger.error(f"Invalid instrument addresses: {addresses}")
        sys.exit(1)

    base_connstring = visadevice_base.get_resourcename_for_instrument(
        device_ip,
        visa_provider if visa_provider else "default",
        "{addr}",
        resource_type,
        port,
        args.gateway_interface,
    )
    logger.info(
        f"Using connection: '{base_connstring}', addresses: '{addresses}', VISA provider: '{visa_provider if visa_provider else 'default'}', tests to run: {tests_to_run if tests_to_run != [0] else 'all'}, auto chunk size: {options['auto_chunk_size']}, log level: {args.log_level}"
    )

    if args.attributes:
        # connect
        try:
            t = visadevice_attributes(
                visa_provider, device_ip, addresses, resource_type, port, options
            )
        except Exception as e:  # noqa: BLE001
            logger.error(
                f"Failed to get resource manager for VISA provider '{visa_provider if visa_provider else 'default'}': {e}"
            )
            sys.exit(1)
        t.run(0)
        t.close()

        sys.exit(0)

    options["fixture_debug"] = args.fixture_debug
    # determine tests to run
    if analyzer is not None:
        # Also runs on sys.exit and on an interrupt, so a DSView started here is always quit.
        atexit.register(analyzer.close)
        try:
            analyzer.preflight()
        except (LogicAnalyzerError, OSError) as exc:
            logger.error("Logic analyzer: %s", exc)
            sys.exit(1)
    ok = True
    gateway_rawrpc_failed = False
    skipped = 0
    failed = 0
    succeeded = 0
    incomplete = 0
    stopped = False
    for tester, step, global_test_nr, local_test_nr in test_steps:
        if global_test_nr not in tests_to_run and 0 not in tests_to_run:
            continue
        token = logprefix.set(f"{global_test_nr} {step}")
        capture_stack = ExitStack()
        capture = None
        streams = {}
        first_window = len(analyzer.windows) if analyzer is not None else 0
        t = None
        try:
            # Raw-RPC tests send no LAN traffic without --type gateway.
            if args.tshark and (
                global_test_nr in lan_visa
                or (global_test_nr in raw_rpc and resource_type == "gateway")
            ):
                try:
                    capture = capture_stack.enter_context(
                        Capture(
                            args.tshark[0],
                            Path(args.tshark[1]),
                            device_ip,
                            global_test_nr,
                            args.tshark_gateway_side,
                        )
                    )
                    options["tshark"] = capture
                except (CaptureError, OSError) as exc:
                    parser.error(f"cannot start requested capture: {exc}")
            if args.fixture_console_log:
                streams = record_consoles(
                    fixture_consoles,
                    Path(args.fixture_console_log),
                    global_test_nr,
                    capture_stack,
                )
                options["fixture_console_streams"] = streams
            if analyzer is not None:
                analyzer.group = global_test_nr
                if global_test_nr in raw_rpc:
                    options["logic_analyzer"] = (
                        analyzer  # one window per case or bus phase
                    )
                else:
                    capture_stack.enter_context(analyzer.window(step))
            try:
                t = tester(
                    visa_provider, device_ip, addresses, resource_type, port, options
                )
            except Exception as e:  # noqa: BLE001
                logger.error(
                    f"Failed to get resource manager for VISA provider '{visa_provider if visa_provider else 'default'}': {e}"
                )
                sys.exit(1)

            t.skipped = 0
            if not t.run(local_test_nr):
                ok = False
                gateway_rawrpc_failed |= tester is visadevice_gateway_rawrpc
            skipped += t.skipped
            succeeded += t.succeeded
            failed += t.failed
            incomplete += getattr(t, "incomplete", 0)
            t.close()
            if getattr(t, "stop_bus", False):
                stopped = True
                logger.error(
                    "Stopping remaining tests: the bus state could not be confirmed"
                )
                break
        except CaptureError as exc:
            logger.error("TShark: %s", exc)
            sys.exit(1)
        except LogicAnalyzerError as exc:
            logger.error("Logic analyzer: %s", exc)
            sys.exit(1)
        finally:
            try:
                capture_stack.close()
            except CaptureError as exc:
                logger.error("TShark: %s", exc)
                sys.exit(1)
            except LogicAnalyzerError as exc:
                logger.error("Logic analyzer: %s", exc)
                sys.exit(1)
            else:
                if t is not None and (t.failed or getattr(t, "incomplete", 0)):
                    traces = (
                        [w.path for w in analyzer.windows[first_window:] if w.path]
                        if analyzer
                        else []
                    )
                    _log_evidence(
                        logging.ERROR if t.failed else logging.WARNING,
                        describe(
                            network=capture.path if capture is not None else None,
                            traces=traces,
                            consoles={a: c.path for a, c in streams.items()},
                        ),
                        [
                            option
                            for option, missing in (
                                (
                                    "--tshark",
                                    global_test_nr in tshark_tests and not args.tshark,
                                ),
                                ("--logic-analyzer", not args.logic_analyzer),
                                ("--fixture-console-log", not args.fixture_console_log),
                            )
                            if missing
                        ],
                    )
            finally:
                options.pop("tshark", None)
                options.pop("logic_analyzer", None)
                options.pop("fixture_console_streams", None)
                logprefix.reset(token)

    verdict = "OK" if ok else ("INCOMPLETE" if incomplete and not failed else "FAILED")
    extra = f", {incomplete} tests incomplete" if incomplete else ""
    logger.info(
        f"{'Run stopped' if stopped else 'All tests completed'}: {verdict}, {skipped} tests skipped, {succeeded} tests succeeded, {failed} tests failed{extra}."
    )
    if gateway_rawrpc_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
