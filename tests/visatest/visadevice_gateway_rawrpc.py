import logging
import struct
from contextlib import ExitStack, closing

from gateway_control import run_control
from gateway_interrupt import identify_srq_peers, run_interrupt
from gateway_locking import run_locking
from gateway_p0 import run_gateway_rawrpc
from gateway_p1_common import BenchUnsafe, P1Bench
from gateway_rawrpc import (
    DEFAULT_TIMEOUT_MS,
    IncompleteTest,
    RpcError,
    Vxi11Core,
    Vxi11Error,
    bus_status,
    enable_fixture_debug,
    require_fixture,
)
from gateway_recovery import assess_recovery_capture, run_recovery
from gateway_tshark import CaptureError
from visadevice_base import visadevice_base


def _assess_capture(bench: P1Bench, test: int):
    capture = bench.tshark
    assert capture is not None
    # Offline packet analysis after disconnect: there is no bus activity to trace.
    bench.logic = None
    try:
        trace = capture.read()
    except CaptureError as exc:
        # Preserve a concurrent bus-safety STOP when this exit callback runs.
        bench.report.failed += 1
        bench.logger.error("FAIL TShark capture: %s", exc)
        return
    if test != 3 or capture.calls:
        bench.case(
            "TShark: measured RPC calls/replies (LAN evidence only)",
            lambda: trace.check_calls(capture),
        )
    if test == 1:
        for number, transport, handle in trace.callbacks:
            bench.logger.info(
                "SRQ callback: frame %d, %s, handle %s", number, transport, handle
            )
    if test == 2:
        bench.case(
            "TShark: same-target requests overlap (LAN evidence only)",
            lambda: trace.check_overlap(capture),
        )
    if test == 3:
        assess_recovery_capture(bench, trace)


class visadevice_gateway_rawrpc:
    def __init__(
        self,
        visa_provider: str | None,
        device_ip: str,
        inst_addresses: str,
        resource_type: str,
        port: int,
        options: dict,
    ) -> None:
        self.device_ip = device_ip
        self.visa_provider = visa_provider
        self.inst_addresses = inst_addresses
        self.resource_type = resource_type
        self.options = options
        self.skipped = self.succeeded = self.failed = self.incomplete = 0
        self.stop_bus = False

    @classmethod
    def testmethods(cls) -> list[str]:
        return [
            "Gateway: raw VXI-11.2 P1 check: clear, trigger and remote/local",
            "Gateway: raw VXI-11.2 P1 check: interrupts, SRQ and serial poll",
            "Gateway: raw VXI-11.2 P1 check: locks, timeouts and ordering",
            "Gateway: raw VXI-11.2 P1 check: errors, abort and disconnect recovery",
            "Gateway: raw VXI-11.2 P0 checks",
        ]

    def run(self, test: int) -> bool:
        name = self.testmethods()[test]
        logger = logging.getLogger(__name__)
        self.skipped = self.succeeded = self.failed = self.incomplete = 0
        self.stop_bus = False
        if self.resource_type != "gateway":
            logger.info(f"{name}: skipped (requires --type gateway)")
            self.skipped = 1
            return True

        addresses = visadevice_base.validate_instrument_addresses(
            self.inst_addresses, self.resource_type
        )
        if addresses is None:
            logger.error(f"{name}: invalid instrument addresses: {self.inst_addresses}")
            self.failed = 1
            return False
        interface = self.options["gateway_interface"]
        try:
            if not self.options.get("gateway_isolated_bus"):
                raise IncompleteTest(
                    "confirm the isolated, quiescent fixture bus with --gateway-isolated-bus"
                )
            if test == 4:
                success = run_gateway_rawrpc(
                    self.device_ip,
                    interface,
                    addresses,
                    self.options.get("gateway_pass_control_address"),
                    self.options.get("logic_analyzer"),
                    fixture_debug=bool(self.options.get("fixture_debug")),
                )
                self.succeeded = int(success)
                self.failed = int(not success)
                return success
            consoles = self.options.get("fixture_console") or {}
            with (
                ExitStack() as after_disconnect,
                closing(Vxi11Core(self.device_ip, DEFAULT_TIMEOUT_MS / 1000)) as core,
            ):
                bench = P1Bench(
                    core,
                    self.device_ip,
                    interface,
                    addresses,
                    consoles,
                    self.options.get("gateway_evidence"),
                    self.options.get("gateway_run_id"),
                    self.options.get("gateway_peer_server"),
                )
                bench.tshark = self.options.get("tshark")
                bench.logic = self.options.get("logic_analyzer")
                bench.console_streams = (
                    self.options.get("fixture_console_streams") or {}
                )
                if bench.tshark is not None:
                    after_disconnect.callback(_assess_capture, bench, test)
                # Do not let a later group (notably P0's handoff) drive an
                # unidentified fixture or a bus that failed the idle checks.
                self.stop_bus = True
                with bench.interface_link() as bus:
                    gateway = bus_status(core, bus.lid, 8)
                    if any(int(a.split(",")[0]) == gateway for a in addresses):
                        raise IncompleteTest(
                            "fixture primary address collides with gateway"
                        )
                    if bus_status(core, bus.lid, 5) != 1:
                        raise IncompleteTest(
                            "gateway is not controller-in-charge; restore control first"
                        )
                    if bus_status(core, bus.lid, 2) != 0:
                        raise IncompleteTest(
                            "SRQ already asserted; restore the idle fixture bus first"
                        )
                if test == 1:
                    bench.addresses, hp_peer = identify_srq_peers(bench)
                else:
                    for address in addresses:
                        with bench.peer(address) as peer:
                            require_fixture(core, peer.lid, address)
                self.stop_bus = False
                with ExitStack() as debug_restores:
                    if test != 0 and self.options.get("fixture_debug"):
                        for address in dict.fromkeys(bench.addresses):
                            with bench.peer(address) as peer:
                                enable_fixture_debug(
                                    core,
                                    peer.lid,
                                    f"{interface},{address}",
                                    logger,
                                    debug_restores,
                                )
                    if test == 1:
                        run_interrupt(bench, hp_peer)
                    else:
                        {0: run_control, 2: run_locking, 3: run_recovery}[test](bench)
            result = bench.report
            logger.info(
                f"{name}: {result.passed:d} cases passed, {result.failed:d} failed, {result.incomplete:d} incomplete"
            )
            self.failed = int(bool(result.failed))
            self.incomplete = int(not self.failed and bool(result.incomplete))
            self.succeeded = int(not self.failed and not self.incomplete)
        except IncompleteTest as exc:
            logger.warning(f"INCOMPLETE {name}: {exc}")
            self.incomplete = 1
        except (BenchUnsafe, OSError, RpcError, struct.error) as exc:
            logger.error(f"STOP {name}: {exc}; confirm bus state before reuse")
            self.stop_bus = True
            self.failed = 1
        except (AssertionError, Vxi11Error, ValueError) as exc:
            logger.error(f"FAIL {name}: {exc}")
            self.failed = 1
        return bool(self.succeeded)

    def close(self) -> None:
        # The raw checks close their own RPC connection; no VISA session is opened.
        pass
