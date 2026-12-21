import logging
import socket
import struct
import sys
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, call, patch

# Match the import path of scripts launched with `python3 tests/visatest`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_p0 import (
    _check_bus_address,
    _check_interface_names,
    _check_link_capacity,
    _check_read_reasons,
    _check_write_limits,
    _run_interface_io_checks,
    run_gateway_rawrpc,
)
from gateway_p1_common import P1Bench
from gateway_rawrpc import (
    DOCMD_BUS_STATUS,
    READ_COUNT,
    READ_END,
    RPC_CALL,
    RPC_REPLY,
    RPC_SUCCESS,
    VXI11_DEVICE_READ,
    VXI11_DEVICE_WRITE,
    VXI11_DOCMD,
    IncompleteTest,
    Link,
    RpcClient,
    RpcError,
    Vxi11Core,
    Vxi11Error,
    XdrReader,
    XdrWriter,
    enable_fixture_debug,
    expect_read,
)
from run import main


class GatewayP0TesterTests(unittest.TestCase):
    @patch(
        "visadevice_base.visadevice_base.get_resource_manager",
        side_effect=AssertionError("Unexpected VISA access"),
    )
    @patch("visadevice_gateway_rawrpc.run_gateway_rawrpc")
    def test_selected_non_gateway_skips_without_rpc_or_visa(
        self, run_checks, get_resource_manager
    ):
        argv = ["visatest", "--type", "socket", "-T", "27"]
        with patch("sys.argv", argv), self.assertLogs(level="INFO") as logs:
            main()

        run_checks.assert_not_called()
        get_resource_manager.assert_not_called()
        self.assertIn(
            "1 tests skipped, 0 tests succeeded, 0 tests failed", logs.output[-1]
        )

    @patch("visadevice_gateway_rawrpc.run_gateway_rawrpc", return_value=True)
    def test_selected_gateway_uses_default_interface(self, run_checks):
        argv = [
            "visatest",
            "192.0.2.10",
            "--type",
            "gateway",
            "-a",
            "5",
            "-T",
            "27",
            "--gateway-isolated-bus",
        ]
        with patch("sys.argv", argv), self.assertLogs(level="INFO") as logs:
            main()

        run_checks.assert_called_once_with(
            "192.0.2.10", "gpib0", ["5"], None, None, fixture_debug=False
        )
        self.assertIn(
            "0 tests skipped, 1 tests succeeded, 0 tests failed", logs.output[-1]
        )

    def test_p0_incomplete_condition_propagates_as_incomplete(self):
        with self.assertRaisesRegex(IncompleteTest, "address overlaps"):
            run_gateway_rawrpc("192.0.2.10", "gpib0", ["5"], 5)

    def test_raw_debug_restores_the_original_level_on_a_fresh_link(self):
        core = Mock(spec=Vxi11Core)
        core.device_write.side_effect = lambda _lid, data, **kw: (0, len(data))
        core.device_read.return_value = (0, READ_END, b"1\r\n")
        core.create_link.return_value = Link(2, 1024, 4000)
        core.destroy_link.return_value = 0
        with ExitStack() as restores:
            enable_fixture_debug(
                core, 1, "gpib0,6,1", logging.getLogger(__name__), restores
            )
            core.create_link.assert_not_called()
        core.create_link.assert_called_once_with("gpib0,6,1")
        core.destroy_link.assert_called_once_with(2)
        self.assertEqual(
            [action.args[:2] for action in core.device_write.call_args_list],
            [(1, b"DEBUG?\n"), (1, b"DEBUG 2\n"), (2, b"DEBUG 1\n")],
        )

    def test_missing_gateway_fixture_is_incomplete(self):
        from gateway_rawrpc import require_fixture

        class Core:
            def device_write(self, _lid, data, **_kwargs):
                return 0, len(data)

            def device_read(self, _lid, _count, **_kwargs):
                return 15, 0, b""

        with self.assertRaisesRegex(
            IncompleteTest, "no ieee488_device firmware fixture responded"
        ):
            require_fixture(Core(), 1, "5")

    def test_wrong_gateway_fixture_identity_is_incomplete(self):
        from gateway_rawrpc import require_fixture

        class Core:
            def device_write(self, _lid, data, **_kwargs):
                return 0, len(data)

            def device_read(self, _lid, _count, **_kwargs):
                return 0, READ_END, b"Other,Instrument,Model,1.0\r\n"

        with self.assertRaisesRegex(
            IncompleteTest, "expected ieee488_device firmware fixture identity"
        ):
            require_fixture(Core(), 1, "5")

    @patch("visadevice_gateway_rawrpc.run_gateway_rawrpc", return_value=False)
    def test_numbered_gateway_failure_is_reported_in_summary_and_exit_status(
        self, run_checks
    ):
        argv = [
            "visatest",
            "192.0.2.10",
            "-T",
            "27",
            "-a",
            "5;6,1",
            "--gateway-interface",
            "gpib1",
            "--gateway-isolated-bus",
            "--gateway-pass-control-address",
            "21",
        ]
        with (
            patch("sys.argv", argv),
            self.assertLogs(level="INFO") as logs,
            self.assertRaises(SystemExit) as exc,
        ):
            main()

        run_checks.assert_called_once_with(
            "192.0.2.10", "gpib1", ["5", "6,1"], 21, None, fixture_debug=False
        )
        self.assertEqual(exc.exception.code, 1)
        self.assertIn(
            "0 tests skipped, 0 tests succeeded, 1 tests failed", logs.output[-1]
        )

    @patch(
        "visadevice_gateway_rawrpc.run_gateway_rawrpc",
        side_effect=IncompleteTest("add a second fixture"),
    )
    def test_numbered_gateway_incomplete_is_not_counted_as_failure(self, run_checks):
        argv = [
            "visatest",
            "192.0.2.10",
            "--type",
            "gateway",
            "-a",
            "5",
            "-T",
            "27",
            "--gateway-isolated-bus",
        ]
        with (
            patch("sys.argv", argv),
            self.assertLogs(level="INFO") as logs,
            self.assertRaises(SystemExit) as exc,
        ):
            main()

        self.assertEqual(exc.exception.code, 1)
        self.assertIn(
            "0 tests skipped, 0 tests succeeded, 0 tests failed, 1 tests incomplete",
            logs.output[-1],
        )


class GatewayEvidenceTests(unittest.TestCase):
    def test_partial_incomplete_message_gives_manifest_and_count_requirements(self):
        bench = P1Bench(None, "192.0.2.10", "gpib0", ["5"], {})
        with self.assertRaisesRegex(
            IncompleteTest,
            r"partial-timeout-write: count accepted GPIB bytes and set accepted_bytes=8.*"
            r"--gateway-evidence entry with a nonempty capture, observation and verdict=pass",
        ):
            bench.partial("partial-timeout-write", 8)


class GatewayProbeTests(unittest.TestCase):
    def test_capacity_boundary_and_cleanup(self):
        for capacity, exhausted_error, should_pass in (
            (14, 9, True),
            (18, 9, True),
            (40, 9, True),
            (13, 9, False),
            (14, 5, False),
        ):
            with self.subTest(capacity=capacity, error=exhausted_error):
                self.check_capacity(capacity, exhausted_error, should_pass)

    def check_capacity(self, capacity, exhausted_error, should_pass):
        active = set()
        peak = 0

        def create(interface, client_id):
            nonlocal peak
            if len(active) == capacity:
                raise Vxi11Error("create_link", exhausted_error)
            lid = next(i for i in range(capacity) if i not in active)
            active.add(lid)
            peak = max(peak, len(active))
            return Link(lid, 1024, 4000)

        def destroy(lid):
            active.remove(lid)
            return 0

        core = Mock(spec=Vxi11Core)
        core.create_link.side_effect = create
        core.destroy_link.side_effect = destroy
        core.docmd.return_value = (0, b"\x00\x07")
        with patch("gateway_p0.Vxi11Core", return_value=core):
            if should_pass:
                _check_link_capacity(
                    core, "localhost", "gpib0", logging.getLogger(__name__)
                )
                core.close.assert_called_once()
            else:
                with self.assertRaises(Vxi11Error):
                    _check_link_capacity(
                        core, "localhost", "gpib0", logging.getLogger(__name__)
                    )
        self.assertEqual(peak, min(capacity, 32))
        self.assertFalse(active)

    def test_non_aligned_max_write_in_one_rpc(self):
        core = Mock(spec=Vxi11Core)
        core.device_write.side_effect = [(0, 5), (0, 0), (5, 0), (0, 1025)]
        core.device_read.return_value = (0, 4, b"1025,9691E11F\r\n")
        _check_write_limits(core, Link(1, 1025, 4000))
        sizes = [len(c.args[1]) for c in core.device_write.call_args_list]
        self.assertEqual(sizes, [5, 0, 1026, 1025])
        self.assertTrue(core.device_write.call_args.kwargs["end"])

    def test_repeated_stream_with_and_without_nul_termination(self):
        core = Mock(spec=Vxi11Core)
        cycle = bytes((11 + 37 * i) % 256 for i in range(256))
        stream = cycle * 256 + b"\r\n"
        cut = stream.index(0) + 1
        core.device_write.return_value = (0, len(b"RAWRD? 65536\n"))
        core.device_read.side_effect = [
            (0, 2, stream[:cut]),
            (0, 0, stream[cut:1024]),
            (0, 5, stream[1024:]),
            (0, 4, stream),
        ]
        _check_read_reasons(core, 1, logging.getLogger(__name__))
        reads = core.device_read.call_args_list
        self.assertEqual([c.kwargs["term_char"] for c in reads], [0, None, None, None])
        self.assertEqual(
            [c.args[1] for c in reads],
            [len(stream), len(stream) - cut, len(stream) - 1024, len(stream) + 1],
        )

    def test_read_rejects_missing_count_spurious_reason_and_empty_fragment(self):
        core = Mock(spec=Vxi11Core)
        for reply in ((0, 4, b"ab"), (0, 7, b"ab"), (0, 0, b""), (0, 0, b"ab")):
            with self.subTest(reply=reply), self.assertRaises(AssertionError):
                core.device_read.return_value = reply
                expect_read(core, 1, 2, b"ab", READ_COUNT | READ_END)

    def test_additional_interface_requires_each_preceding_bus(self):
        core = Mock(spec=Vxi11Core)
        core.create_link.side_effect = [
            Link(8, 1024, 4000),
            Vxi11Error("create_link", 21),
        ]
        core.docmd.return_value = (0, b"\x00\x03")
        core.destroy_link.return_value = 0
        with self.assertRaises(Vxi11Error):
            _check_interface_names(core, "gpib2")
        self.assertEqual(
            core.create_link.call_args_list, [call("gpib0"), call("gpib1")]
        )
        core.destroy_link.assert_called_once_with(8)

    def test_illegal_address_side_effect_is_caught_and_original_restored(self):
        address = 7

        def docmd(lid, command, data, size, network_order=True):
            nonlocal address
            if command == DOCMD_BUS_STATUS:
                return 0, struct.pack(">H", address)
            new = int.from_bytes(data, "big" if network_order else "little")
            if new > 30:
                address = 0  # Fault: the gateway returns the correct error but resets its address.
                return 5, b""
            address = new
            return 0, data

        core = Mock(spec=Vxi11Core)
        core.docmd.side_effect = docmd
        with self.assertRaisesRegex(AssertionError, "leave address 30 intact"):
            _check_bus_address(core, 1)
        self.assertEqual(address, 7)

    @patch("gateway_p0._check_srq_status")
    def test_extended_routing_rejects_another_fixture_with_the_same_model(self, _srq):
        core = Mock(spec=Vxi11Core)
        core.docmd.side_effect = lambda lid, cmd, data, size: (0, data)
        core.device_write.side_effect = lambda lid, data, **kwargs: (0, len(data))
        core.device_read.side_effect = [
            (0, 4, b"256,90A458C5\r\n"),
            (15, 0, b""),
            (0, 4, b"Bateau,ieee488_device,5.2,1.0\r\n"),
        ]
        with (
            patch("gateway_p0.bus_status", side_effect=[1, 0, 0, 1]),
            self.assertRaisesRegex(AssertionError, r"5\.1.*5\.2"),
        ):
            _run_interface_io_checks(core, 1, ["5,1"], 7, logging.getLogger(__name__))
        commands = [c.args[2] for c in core.docmd.call_args_list]
        self.assertEqual(commands[-2:], [b"\x3f\x27\x45\x60", b"\x3f\x27\x45\x61"])


class XdrTests(unittest.TestCase):
    def test_round_trips_primitives_and_padded_opaque(self):
        writer = XdrWriter()
        writer.int(-7)
        writer.uint(42)
        writer.boolean(True)
        writer.opaque(b"abc")
        reader = XdrReader(bytes(writer.data))
        self.assertEqual(reader.int(), -7)
        self.assertEqual(reader.uint(), 42)
        self.assertTrue(reader.boolean())
        self.assertEqual(reader.opaque(), b"abc")
        self.assertEqual(reader.remaining(), b"")

    def test_rejects_truncated_opaque(self):
        with self.assertRaises(RpcError):
            XdrReader(struct.pack(">I", 4) + b"x").opaque()

    def test_rejects_noncanonical_boolean(self):
        with self.assertRaises(RpcError):
            XdrReader(struct.pack(">I", 2)).boolean()


class RpcClientTests(unittest.TestCase):
    def test_submit_logs_named_procedures_and_only_their_payload_at_debug_level(self):
        sender, receiver = socket.socketpair()
        with RpcClient(sender) as client, receiver:
            receiver.settimeout(1)
            arguments = bytes(range(256)) * 2
            with self.assertLogs("gateway_rawrpc", level="DEBUG") as logs:
                client.submit(100000, 2, 3, arguments)
                client.submit(0x0607AF, 1, 20, b"\x00\x01")
                client.submit(0x0607B0, 1, 1, b"\x00\x00\x00\x05")
                client.submit(0x0607AF, 1, 0, b"")
            with receiver.makefile("rb") as wire:
                marker = wire.read(4)
                size = struct.unpack(">I", marker)[0] & 0x7FFFFFFF
                self.assertEqual(wire.read(size)[40:], arguments)
            self.assertEqual(
                [record.getMessage() for record in logs.records],
                [
                    f"RPC TX Portmapper PMAPPROC_GETPORT (512 bytes): {arguments.hex()}",
                    "RPC TX VXI-11 Core DEVICE_ENABLE_SRQ (2 bytes): 0001",
                    "RPC TX VXI-11 Async DEVICE_ABORT (4 bytes): 00000005",
                    "RPC TX VXI-11 Core NULL (0 bytes): ",
                ],
            )

    def test_call_uses_record_marking_and_decodes_accepted_reply(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        host, port = server.getsockname()
        observed = []

        def recv_exact(connection, size):
            chunks = bytearray()
            while len(chunks) < size:
                chunk = connection.recv(size - len(chunks))
                if not chunk:
                    raise RpcError(
                        "Test server connection closed before request was complete"
                    )
                chunks.extend(chunk)
            return bytes(chunks)

        def serve():
            connection, _ = server.accept()
            with connection:
                marker = struct.unpack(">I", recv_exact(connection, 4))[0]
                request = XdrReader(recv_exact(connection, marker & 0x7FFFFFFF))
                xid = request.uint()
                observed.extend(
                    [
                        xid,
                        request.uint(),
                        request.uint(),
                        request.uint(),
                        request.uint(),
                        request.uint(),
                    ]
                )
                request.uint()
                request.opaque()
                request.uint()
                request.opaque()
                observed.append(request.uint())
                reply = XdrWriter()
                reply.uint(xid)
                reply.uint(RPC_REPLY)
                reply.uint(RPC_SUCCESS)
                reply.uint(0)
                reply.opaque(b"")
                reply.uint(RPC_SUCCESS)
                reply.uint(1234)
                payload = bytes(reply.data)
                connection.sendall(
                    struct.pack(">I", 0x80000000 | len(payload)) + payload
                )
            server.close()

        worker = threading.Thread(target=serve)
        worker.start()
        with RpcClient.connect(host, port, 1) as client:
            self.assertEqual(
                client.call(0x0607AF, 1, 10, struct.pack(">I", 9), io_timeout_ms=3000),
                struct.pack(">I", 1234),
            )
            self.assertEqual(client.sock.gettimeout(), 1)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(observed[1:6], [RPC_CALL, 2, 0x0607AF, 1, 10])
        self.assertEqual(observed[6], 9)


class Vxi11EncodingTests(unittest.TestCase):
    class FakeRpc:
        def __init__(self, response):
            self.response = response
            self.procedure = None
            self.arguments = None

        def call(self, program, version, procedure, arguments, *, io_timeout_ms=None):
            self.procedure = procedure
            self.arguments = arguments
            return self.response

    def test_device_write_encodes_end_and_opaque_payload(self):
        response = XdrWriter()
        response.int(0)
        response.uint(3)
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        self.assertEqual(core.device_write(8, b"a\x00b", end=True), (0, 3))
        request = XdrReader(core.rpc.arguments)
        self.assertEqual(request.int(), 8)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.int(), 8)
        self.assertEqual(request.opaque(), b"a\x00b")
        self.assertEqual(core.rpc.procedure, VXI11_DEVICE_WRITE)

    def test_device_read_encodes_term_character_and_decodes_reason(self):
        response = XdrWriter()
        response.int(0)
        response.int(2)
        response.opaque(b"\n")
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        self.assertEqual(core.device_read(9, 20, term_char=10), (0, 2, b"\n"))
        request = XdrReader(core.rpc.arguments)
        self.assertEqual(request.int(), 9)
        self.assertEqual(request.uint(), 20)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.int(), 128)
        self.assertEqual(request.int(), 10)
        self.assertEqual(core.rpc.procedure, VXI11_DEVICE_READ)

    def test_docmd_encodes_network_order_and_data_size(self):
        response = XdrWriter()
        response.int(0)
        response.opaque(b"\x00\x01")
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        for network_order, selector in ((True, b"\x00\x01"), (False, b"\x01\x00")):
            with self.subTest(network_order=network_order):
                self.assertEqual(
                    core.docmd(4, 0x020001, selector, 2, network_order=network_order),
                    (0, b"\x00\x01"),
                )
                request = XdrReader(core.rpc.arguments)
                self.assertEqual(request.int(), 4)
                self.assertEqual(request.int(), 0)
                self.assertEqual(request.uint(), 3000)
                self.assertEqual(request.uint(), 3000)
                self.assertEqual(request.int(), 0x020001)
                self.assertEqual(request.boolean(), network_order)
                self.assertEqual(request.int(), 2)
                self.assertEqual(request.opaque(), selector)
                self.assertEqual(core.rpc.procedure, VXI11_DOCMD)


if __name__ == "__main__":
    unittest.main()
