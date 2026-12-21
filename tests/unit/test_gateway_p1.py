import json
import logging
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import ANY, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_locking import _not_early, _ordering, _overlap
from gateway_p1_common import BenchUnsafe, P1Bench, require_error
from gateway_rawrpc import (
    IncompleteTest,
    Link,
    RpcAcceptError,
    RpcClient,
    Vxi11Core,
    XdrReader,
)
from gateway_recovery import (
    _abort_operation,
    _device_io_errors,
    _invalid_links,
    _no_listener,
    _reconnect,
)


def bench(core):
    return P1Bench(core, "192.0.2.1", "gpib0", ["5"], {})


class BenchResultsTests(unittest.TestCase):
    def test_incomplete_failure_and_later_pass_remain_distinct(self):
        p = bench(Mock())
        with self.assertLogs("gateway_rawrpc", level="INFO"):
            p.case(
                "missing scope", lambda: p.evidence("no-trace", "observe command order")
            )
            p.case("wrong reply", lambda: require_error(0, 8, "readstb"))
            p.case("later check", lambda: require_error(4, 4, "expired link"))
        self.assertEqual(
            (p.report.passed, p.report.failed, p.report.incomplete), (1, 1, 1)
        )

    def test_partial_count_requires_matching_capture_not_just_a_pass_label(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bench.json"
            path.write_text(
                json.dumps(
                    {
                        "run_id": "trial",
                        "host": "gateway",
                        "interface": "gpib1",
                        "addresses": ["5"],
                        "observations": {
                            "bytes": {
                                "verdict": "pass",
                                "observation": "five handshakes",
                                "capture": "bus.csv",
                                "accepted_bytes": 5,
                            }
                        },
                    }
                )
            )
            args = (Mock(), "gateway", "gpib1", ["5"], {}, str(path))
            with self.assertRaises(ValueError):
                P1Bench(*args, "other")
            p = P1Bench(*args, "trial")
            with self.assertRaises(IncompleteTest):
                p.partial("bytes", 5)
            (path.parent / "bus.csv").write_text("fixture,5")
            with self.assertRaisesRegex(AssertionError, "RPC returned 7"):
                p.partial("bytes", 7)
            p.partial("bytes", 5)

    def test_failed_release_stops_instead_of_running_more_bus_operations(self):
        p = bench(Mock())
        p.core.create_link.return_value = Link(10, 1024, 5000)
        p.core.destroy_link.return_value = 4
        with self.assertRaises(BenchUnsafe), p.peer("5"):
            pass


class CoreWireTests(unittest.TestCase):
    def setUp(self):
        self.core = Vxi11Core.__new__(Vxi11Core)
        self.core.rpc = Mock(spec=RpcClient)

    def test_generic_and_write_use_different_timeout_word_order(self):
        self.core.rpc.call.return_value = struct.pack(">i", 11)
        self.assertEqual(
            self.core.generic(
                3, 14, waitlock=True, io_timeout_ms=700, lock_timeout_ms=100
            ),
            11,
        )
        self.assertEqual(
            struct.unpack(">iiII", self.core.rpc.call.call_args.args[3]),
            (3, 1, 100, 700),
        )
        self.core.rpc.call.return_value = struct.pack(">iI", 0, 0)
        self.core.device_write(3, b"", True, 700, waitlock=True, lock_timeout_ms=100)
        self.assertEqual(
            struct.unpack(">iIIiI", self.core.rpc.call.call_args.args[3]),
            (3, 700, 100, 9, 0),
        )
        self.assertEqual(self.core.rpc.call.call_args.kwargs["io_timeout_ms"], 800)

    def test_interrupt_and_lock_on_create_encoding(self):
        self.core.rpc.call.return_value = b"\0" * 4
        self.core.create_intr_chan("192.0.2.19", 5010)
        self.assertEqual(
            struct.unpack(">IIIII", self.core.rpc.call.call_args.args[3]),
            (0xC0000213, 5010, 395185, 1, 0),
        )
        self.core.enable_srq(7, True, b"a\0b")
        self.assertEqual(
            self.core.rpc.call.call_args.args[3],
            struct.pack(">iiI", 7, 1, 3) + b"a\0b\0",
        )
        self.core.rpc.call.return_value = struct.pack(">iiII", 0, 9, 1234, 8192)
        self.core.create_link("gpib0,5", 12, lock=True, lock_timeout_ms=400)
        r = XdrReader(self.core.rpc.call.call_args.args[3])
        self.assertEqual(
            (r.int(), r.boolean(), r.uint(), r.opaque()), (12, True, 400, b"gpib0,5")
        )

    def test_pipeline_sends_both_requests_before_reading_any_reply(self):
        client_sock, server = socket.socketpair()
        with RpcClient(client_sock) as client, server:
            server.settimeout(1)
            first = client.submit(395183, 1, 18, b"")
            second = client.submit(395183, 1, 19, b"")
            self.assertNotEqual(first, second)
            from gateway_rawrpc import _read_record

            for expected, proc in ((first, 18), (second, 19)):
                raw = _read_record(server)
                self.assertEqual(
                    struct.unpack_from(">6I", raw), (expected, 0, 2, 395183, 1, proc)
                )
            for xid, value in ((first, 11), (second, 12)):
                record = struct.pack(">7I", xid, 1, 0, 0, 0, 0, value)
                server.sendall(struct.pack(">I", 0x80000000 | len(record)) + record)
            self.assertEqual(client.receive(first), struct.pack(">I", 11))
            self.assertEqual(client.receive(second), struct.pack(">I", 12))


class LockRecoveryTests(unittest.TestCase):
    def test_early_server_timeout_is_not_a_pass(self):
        with patch("gateway_locking.time.monotonic_ns", return_value=279_999_999):
            with self.assertRaisesRegex(AssertionError, "requested 200"):
                _not_early(100_000_000, 200, "lock")
            _not_early(99_999_999, 200, "lock")

    def test_out_of_order_lock_effect_fails(self):
        p = Mock(addresses=["5"])
        p.peer.return_value = nullcontext(Link(3, 1024, 4000))
        p.core.rpc.submit.side_effect = range(5)
        p.core.rpc.receive.side_effect = (
            bytes(4),
            RpcAcceptError(1),
            bytes(4),
            bytes(4),
            struct.pack(">i", 12),
        )
        with self.assertRaisesRegex(AssertionError, "expected VXI-11 error 11"):
            _ordering(p)
        self.assertEqual(p.core.rpc.receive.call_count, 5)

    def test_interleaved_reads_are_not_serialized_even_when_each_count_is_right(self):
        p = Mock(addresses=["5"], interface="gpib0", tshark=None)
        other = Mock()
        p.connection.return_value = nullcontext(other)
        p.link.side_effect = [nullcontext(Link(i, 1024, 4000)) for i in (3, 4)]
        p.core.generic.return_value = 0
        p.core.device_write.side_effect = lambda lid, data, **kw: (0, len(data))
        stream = bytes((37 * i + 11) & 255 for i in range(30)) + b"\r\n"
        p.core.rpc.receive.return_value = struct.pack(">iiI", 0, 1, 16) + stream[::2]
        other.rpc.receive.return_value = struct.pack(">iiI", 0, 5, 16) + stream[1::2]
        with self.assertRaisesRegex(AssertionError, "serialized blocks"):
            _overlap(p)

    def test_no_listener_false_success_restores_unaddressed_state(self):
        p = Mock()
        p.interface_link.return_value = nullcontext(Link(9, 1024, 4000))
        p.core.device_write.return_value = (0, 1)
        with (
            patch("gateway_recovery.bus_status", return_value=7),
            patch("gateway_recovery.send_interface_commands") as send,
            self.assertRaisesRegex(AssertionError, "no listener"),
        ):
            _no_listener(p)
        self.assertEqual(send.call_args.args[-1], b"\x5f\x3f")

    def test_destroyed_link_cannot_successfully_unlock(self):
        p = bench(Mock())
        p.core.create_link.return_value = Link(7, 1024, 4000)
        p.core.destroy_link.return_value = 0

        def replies(program, version, proc, args):
            extra = {11: b"\0" * 4, 12: b"\0" * 8, 13: b"\0" * 4, 22: b"\0" * 4}
            return struct.pack(">i", 4) + extra.get(proc, b"")

        p.core.rpc.call.side_effect = replies
        p.core.unlock.return_value = 0
        with self.assertRaisesRegex(AssertionError, "unlock destroyed link"):
            _invalid_links(p)

    def test_disconnect_case_rejects_leaked_lock(self):
        p = bench(Mock())
        p.core.create_link.return_value = Link(8, 1024, 4000)
        p.core.destroy_link.return_value = 0
        p.core.lock.side_effect = [11, 11]
        with (
            patch("gateway_recovery.Vxi11Core") as factory,
            patch("gateway_recovery._disconnect_channels", return_value=nullcontext()),
        ):
            factory.return_value.create_link.return_value = Link(7, 1024, 4000)
            factory.return_value.enable_srq.return_value = 0
            with self.assertRaisesRegex(AssertionError, "lock after disconnect"):
                _reconnect(p, False)

    def test_abort_distinguishes_completion_wrong_link_and_queued_cancellation(self):
        for ready, error, count, queued_error, excluded_error, expected in (
            (True, 0, 96, 0, 0, IncompleteTest),
            (True, 23, 4, 0, 0, AssertionError),
            (True, 4, 0, 0, 0, AssertionError),
            (False, 23, 4, 23, 0, AssertionError),
            (False, 23, 4, 0, 23, AssertionError),
            (False, 23, 4, 0, 0, None),
        ):
            with self.subTest(
                ready=ready, error=error, queued=queued_error, excluded=excluded_error
            ):
                p = Mock(addresses=["5"], tshark=None)
                p.peer.side_effect = [nullcontext(Link(i, 1024, 4000)) for i in (3, 9)]
                p.link.return_value = nullcontext(Link(4, 1024, 4000))
                p.core.generic.return_value = p.core.lock.return_value = (
                    p.core.destroy_link.return_value
                ) = 0
                p.core.create_link.return_value = Link(11, 1024, 4000)
                p.core.device_write.side_effect = lambda lid, data, **kw: (0, len(data))
                p.core.rpc.receive.side_effect = (
                    struct.pack(">iI", error, count),
                    struct.pack(">iI", queued_error, 0),
                    struct.pack(">i", 0),
                    struct.pack(">i", excluded_error),
                    struct.pack(">i", 0),
                )
                exclusions = {}
                with (
                    patch("gateway_recovery.RpcClient.connect") as conn,
                    patch(
                        "gateway_recovery.select.select",
                        return_value=([1] if ready else [], [], []),
                    ),
                    patch(
                        "gateway_recovery._abort",
                        side_effect=lambda _, lid: 4 if lid == 9 else 0,
                    ),
                ):
                    conn.return_value.__enter__.return_value.call.side_effect = (
                        RpcAcceptError(1)
                    )
                    if expected:
                        with self.assertRaises(expected):
                            _abort_operation(p, True, exclusions)
                        p.partial.assert_not_called()
                    else:
                        _abort_operation(p, True, exclusions)
                        p.partial.assert_called_once_with(
                            "partial-abort-write", 4, count=ANY
                        )
                # Only an abort that cancelled the transfer measures the exclusions.
                measured = error == 23 and not queued_error and ready is False
                self.assertEqual("write" in exclusions, measured)
                if measured:
                    self.assertEqual(exclusions["write"] is None, not excluded_error)
                procs = [call.args[2] for call in p.core.rpc.submit.call_args_list]
                self.assertEqual(procs, [11, 13, 20, 19, 23])
                p.core.destroy_link.assert_called_once_with(11)

    def test_off_bus_device_must_report_io_errors_not_success_or_a_late_timeout(self):
        for write, read, delay, expected in (
            (17, 15, 0.0, None),
            (17, 17, 0.0, None),
            (0, 15, 0.0, "reported success"),
            (15, 15, 0.0, "error 17, got 15"),
            (17, 0, 0.0, "device_read .* returned 0"),
            (17, 15, 1.2, "disguised"),
            (17, 15, -3.0, "outlasted"),
        ):
            with self.subTest(write=write, read=read, delay=delay):
                self.check_device_io_errors(write, read, delay, expected)

    def check_device_io_errors(self, write, read, delay, expected):
        now = [100.0]
        p = Mock(addresses=["5"])
        p.peer.return_value = nullcontext(Link(3, 1024, 4000))
        p.core.device_read.side_effect = [(0, 4, b"0\n"), (read, 0, b"")]
        p.core.readstb.return_value = (15, 0)
        # A negative delay makes the trigger and clear each take 3 s instead.
        p.core.generic.side_effect = lambda *a, **k: (
            now.__setitem__(0, now[0] + max(0, -delay)) or 0
        )

        def device_write(lid, data, end, io_timeout_ms):
            if data == b"*IDN?\n" and p.core.generic.call_count == 0:
                now[0] += max(0, delay)
                return write, 0
            return 0, len(data)

        p.core.device_write.side_effect = device_write
        with (
            patch("gateway_recovery.time.monotonic", side_effect=lambda: now[0]),
            patch(
                "gateway_recovery.time.sleep",
                side_effect=lambda s: now.__setitem__(0, now[0] + s),
            ),
            patch("gateway_recovery.expect_read") as recovered,
        ):
            if expected:
                with self.assertRaisesRegex(
                    IncompleteTest if expected == "outlasted" else AssertionError,
                    expected,
                ):
                    _device_io_errors(p)
            else:
                _device_io_errors(p)
                recovered.assert_called_once()
                self.assertGreater(
                    now[0], 105.0
                )  # Waited for the fixture to return to the bus.


class SelectionTests(unittest.TestCase):
    def test_srq_peer_detection_only_uses_configured_addresses(self):
        from gateway_interrupt import identify_srq_peers
        from gateway_rawrpc import fixture_id

        for replies, model in (
            ([(0, 4, b"HEWLETT-PACKARD,66332A,0,A.01.03\n")], b"66332A"),
            ([(0, 4, b"HEWLETT-PACKARD,6634B,0,A.01.04\n")], b"6634B"),
            ([(15, 0, b""), (0, 2, b"HP8594E\n")], b"HP859"),
        ):
            with self.subTest(model=model):
                p = Mock(addresses=["7", "5", "7"])
                p.peer.side_effect = [nullcontext(Link(i, 1024, 4000)) for i in (7, 5)]
                p.core.device_read.side_effect = replies + [(0, 4, fixture_id("5"))]
                with (
                    patch("gateway_interrupt.write_all") as write,
                    patch("gateway_interrupt.expect_read"),
                ):
                    self.assertEqual(identify_srq_peers(p), (["5"], ("7", model)))
                self.assertEqual(
                    [call.args[0] for call in p.peer.call_args_list], ["7", "5"]
                )
                self.assertNotIn(
                    b"EOS\n",
                    [
                        call.args[2]
                        for call in write.call_args_list
                        if call.args[1] == 7
                    ],
                )

    def test_srq_peer_detection_rejects_unlisted_models(self):
        from gateway_interrupt import identify_srq_peers

        p = Mock(addresses=["7"])
        p.peer.return_value = nullcontext(Link(7, 1024, 4000))
        p.core.device_read.return_value = (0, 4, b"Keysight Technologies,34465A,0,1\n")
        with (
            patch("gateway_interrupt.write_all") as write,
            self.assertRaisesRegex(IncompleteTest, "unsupported SRQ"),
        ):
            identify_srq_peers(p)
        write.assert_called_once_with(p.core, 7, b"*IDN?\n", end=True)

    def test_srq_overlap_accepts_hp_status_bits_but_requires_rqs(self):
        from gateway_interrupt import _overlap

        for hp_status, passes in ((0x60, True), (0x20, False)):
            with self.subTest(hp_status=hp_status):
                p = Mock()
                p.core.enable_srq.return_value = 0
                p.core.readstb.side_effect = [
                    (0, stb) for stb in (0x20, 0x40, 0, hp_status, 0x20, 0, 0x60)
                ]
                rx = Mock()
                with (
                    patch(
                        "gateway_interrupt._fixtures",
                        return_value=nullcontext((1, [("5", 5), ("7", 7)])),
                    ),
                    patch(
                        "gateway_interrupt._endpoint", return_value=nullcontext(None)
                    ),
                    patch("gateway_interrupt._channel", return_value=nullcontext(rx)),
                    patch("gateway_interrupt._level"),
                    patch("gateway_interrupt.write_all") as write,
                ):
                    if not passes:
                        with self.assertRaisesRegex(AssertionError, "under mask 0x40"):
                            _overlap(p, ("7", b"66332A"))
                    else:
                        _overlap(p, ("7", b"66332A"))
                        self.assertEqual(
                            [c.args[2] for c in write.call_args_list if c.args[1] == 7],
                            [
                                b"*ESE 254\n",
                                b"*SRE 32\n",
                                b"bla\n",
                                b"*CLS\n",
                                b"*SRE 32\n",
                                b"bla\n",
                            ],
                        )

    def test_log_level_applies_to_gateway_helpers_and_visa(self):
        import run

        logger_names = ("gateway_interrupt", "pyvisa", "pyvisa-py")

        def emit_logs(*_, **_options):
            for name in logger_names:
                logger = logging.getLogger(name)
                logger.debug("Debug message")
                logger.info("Info message")
                logger.warning("Warning message")
            return True

        for level, expected in (
            ("DEBUG", ["DEBUG", "INFO", "WARNING"]),
            ("WARNING", ["WARNING"]),
        ):
            args = ["visatest", "--gateway-isolated-bus", "-T", "27", "-L", level]
            with (
                self.subTest(level=level),
                patch("sys.argv", args),
                patch(
                    "visadevice_gateway_rawrpc.run_gateway_rawrpc",
                    side_effect=emit_logs,
                ),
                self.assertLogs(level="DEBUG") as logs,
            ):
                # Let the runner decide whether the handler receives DEBUG records.
                logging.getLogger().setLevel(logging.INFO)
                run.main()
                for name in logger_names:
                    self.assertEqual(
                        [
                            record.levelname
                            for record in logs.records
                            if record.name == name
                        ],
                        expected,
                        name,
                    )

    def test_log_prefix_covers_test_lifecycle_and_helpers(self):
        import run

        def initialize(tester, *_):
            logging.getLogger("pyvisa").info("Constructor message")
            tester.succeeded = tester.failed = 0
            tester._inst_contexts = {}

        def run_test(_tester, _number):
            logging.getLogger("gateway_rawrpc").warning("Helper message")
            return True

        def close(_tester):
            logging.getLogger("pyvisa-py").info("Cleanup message")

        stream = StringIO()
        handler = logging.StreamHandler(stream)
        original_format = logging.Formatter("%(message)s")
        handler.setFormatter(original_format)
        self.addCleanup(handler.close)
        tester = run.visadevice_base
        args = ["visatest", "-T", "1", "2"]
        with (
            patch("sys.argv", args),
            patch.object(logging.getLogger(), "handlers", [handler]),
            patch.object(
                tester, "testmethods", return_value=["First check", "Second check"]
            ),
            patch.object(tester, "__init__", autospec=True, side_effect=initialize),
            patch.object(tester, "run", autospec=True, side_effect=run_test),
            patch.object(tester, "close", autospec=True, side_effect=close),
        ):
            run.main()

        lines = stream.getvalue().splitlines()
        self.assertIn(" - INFO - - - Using connection:", lines[0])
        self.assertEqual(
            [line.split(" - ", 1)[1] for line in lines[1:-1]],
            [
                "INFO - 1 First check - Constructor message",
                "WARNING - 1 First check - Helper message",
                "INFO - 1 First check - Cleanup message",
                "INFO - 2 Second check - Constructor message",
                "WARNING - 2 Second check - Helper message",
                "INFO - 2 Second check - Cleanup message",
            ],
        )
        self.assertIn(" - INFO - - - All tests completed:", lines[-1])
        self.assertIs(handler.formatter, original_format)
        self.assertFalse(handler.filters)

    def test_srq_callback_keeps_log_prefix_on_visa_thread(self):
        import threading
        from contextvars import ContextVar
        from types import SimpleNamespace

        import pyvisa.constants
        import visadevice_testsrq as srq

        prefix = ContextVar("test_logprefix", default="-")
        stream = StringIO()
        handler = logging.StreamHandler(stream)

        class PrefixFilter(logging.Filter):
            def filter(self, record):
                record.logprefix = prefix.get()
                return True

        handler.addFilter(PrefixFilter())
        handler.setFormatter(logging.Formatter("%(logprefix)s - %(message)s"))
        root = logging.getLogger()
        previous_handlers = root.handlers[:]
        previous_level = root.level
        token = prefix.set("9 SRQ callback")
        srq_called_before = srq.srq_called.get(9876)
        srq.srq_called[9876] = 0
        root.handlers = [handler]
        root.setLevel(logging.INFO)
        try:
            callback = srq._contextualize_handler(srq.handle_event)
            event = SimpleNamespace(
                event_type=pyvisa.constants.EventType.service_request
            )
            threads = [
                threading.Thread(target=callback, args=(None, event, 9876))
                for _ in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            root.handlers = previous_handlers
            root.setLevel(previous_level)
            prefix.reset(token)
            handler.close()
            if srq_called_before is None:
                del srq.srq_called[9876]
            else:
                srq.srq_called[9876] = srq_called_before

        self.assertEqual(
            stream.getvalue().splitlines(),
            [
                "9 SRQ callback - SRQ Event received for instrument 9876",
                "9 SRQ callback - SRQ Event received for instrument 9876",
            ],
        )

    def test_log_file_overwrites_and_redirects_runner_and_test_module_logs(self):
        cli = Path(__file__).resolve().parents[1] / "visatest"
        with tempfile.TemporaryDirectory() as directory:
            log_file = Path(directory) / "visa.log"
            log_file.write_text("Previous run\n", encoding="utf-8")
            command = [sys.executable, str(cli), "-a", "invalid"]
            console_result = subprocess.run(
                command, capture_output=True, text=True, timeout=10, check=False
            )
            result = subprocess.run(
                [*command, "-o", str(log_file)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(console_result.returncode, 1)
            self.assertIn(
                " - ERROR - - - Invalid instrument addresses: invalid",
                console_result.stderr,
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, "")
            contents = log_file.read_text(encoding="utf-8")
            self.assertNotIn("Previous run", contents)
            self.assertIn(
                " - ERROR - - - Invalid instrument address format: invalid", contents
            )
            self.assertIn(
                " - ERROR - - - Invalid instrument addresses: invalid", contents
            )

    def test_unwritable_log_file_is_a_cli_error(self):
        cli = Path(__file__).resolve().parents[1] / "visatest"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, str(cli), "--log-file", directory, "-a", "invalid"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("cannot open log file:", result.stderr)

    def test_fixture_console_needs_a_unique_exact_address_mapping(self):
        cli = Path(__file__).resolve().parents[1] / "visatest"
        for consoles, extra, message in (
            (["/dev/cu.a"], [], "expects ADDRESS=PORT"),
            (["5,0=/dev/cu.a"], [], "is not one of the -a addresses"),
            (["5=/dev/cu.a", "5=/dev/cu.b"], [], "repeats an address or console"),
            (["5=/dev/cu.a", "6=/dev/cu.a"], [], "repeats an address or console"),
            (
                ["5=/dev/cu.a"],
                ["-T", "21"],
                "--fixture-console requires a selected test in",
            ),
            (
                [],
                ["--fixture-console-log", "logs"],
                "--fixture-console-log requires --fixture-console",
            ),
            # With --fixture-console-log any test records the console, so test 21 passes the scope check.
            (
                ["5=/dev/cu.visatest-missing"],
                ["-T", "21", "--fixture-console-log", tempfile.gettempdir()],
                "5=/dev/cu.visatest-missing: cannot open the console",
            ),
            # Opened at startup, before any test: a missing port stops the run.
            (
                ["5=/dev/cu.visatest-missing"],
                ["-T", "20"],
                "5=/dev/cu.visatest-missing: cannot open the console",
            ),
        ):
            with self.subTest(consoles=consoles, extra=extra):
                args = [
                    arg
                    for console in consoles
                    for arg in ("--fixture-console", console)
                ]
                result = subprocess.run(
                    [sys.executable, str(cli), "-a", "5;6", *extra, *args],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)

    def test_fixture_console_check_opens_and_closes_each_port(self):
        from fixture_console import check_consoles

        opened = []

        def opener(port):
            if port == "/dev/cu.gone":
                raise OSError("no such port")
            opened.append(Mock(port=port))
            return opened[-1]

        check_consoles({"5": "/dev/cu.a", "6": "COM3"}, opener)
        self.assertEqual([c.port for c in opened], ["/dev/cu.a", "COM3"])
        for console in opened:
            console.close.assert_called_once()
        with (
            patch("fixture_console.available_ports", return_value="/dev/cu.a"),
            self.assertRaisesRegex(
                ValueError,
                r"6=/dev/cu.gone: cannot open the console \(no such port\); "
                "serial ports found: /dev/cu.a",
            ),
        ):
            check_consoles({"5": "/dev/cu.a", "6": "/dev/cu.gone"}, opener)

    def test_fixture_console_echo_needs_the_whole_logged_exchange(self):
        from fixture_console import verify_echo

        class Console:
            def __init__(self, *chunks):
                self.chunks = list(chunks)

            @property
            def in_waiting(self):
                return len(self.chunks[0]) if self.chunks else 0

            def read(self, n):
                return self.chunks.pop(0)

        def log(direction, data):
            # As testdevice.cpp device_rx/device_tx print each byte at DEBUG 1|2.
            return b"".join(
                f"{direction} ".encode()
                + (f"0x{b:02X}".encode() if b < 32 else b"'" + bytes([b]) + b"'")
                + (b" END" if i == len(data) - 1 else b"")
                + b"\r\n"
                for i, b in enumerate(data)
            )

        identity = b"Bateau,ieee488_device,5,'1.0\r\n"
        echo = b"Remote\r\n" + log("RX", b"*IDN?\n") + log("TX", identity)
        # Lines may arrive split anywhere, between unrelated console output.
        with patch("fixture_console.time.sleep"):
            verify_echo(
                Console(echo[:37], echo[37:]), "5", "/dev/cu.a", b"*IDN?\n", identity
            )
        for console, logged in (
            # Another reader (a serial monitor) took the lines, or took some of them.
            (Console(), r"logged RX b'' and TX b''"),
            (Console(echo.replace(b"TX 'B'\r\n", b"")), r'TX b"ateau'),
            # The port is the console of another fixture.
            (
                Console(
                    log("RX", b"*IDN?\n") + log("TX", identity.replace(b",5,", b",6,"))
                ),
                r"6,",
            ),
        ):
            with (
                self.subTest(logged=logged),
                patch("fixture_console.time.sleep"),
                self.assertRaisesRegex(
                    IncompleteTest,
                    r"console 5=/dev/cu.a did not log the exchange with "
                    rf"fixture 5: .*{logged}.*serial monitor",
                ),
            ):
                verify_echo(console, "5", "/dev/cu.a", b"*IDN?\n", identity, window=0)

    def test_recorded_console_logs_every_line_and_serves_the_test_reads(self):
        from fixture_console import RecordingConsole

        class Port:
            """Delivers the first chunk at once and the others when allowed, then fails like an unplugged port."""

            def __init__(self, *chunks):
                self.chunks = list(chunks)
                self.closed = False
                self.more = threading.Event()

            in_waiting = 0

            def read(self, n):
                if len(self.chunks) < 3:
                    self.more.wait()
                if not self.chunks:
                    raise OSError("device disconnected")
                return self.chunks.pop(0)

            def close(self):
                self.closed = True

        port = Port(b"Remote\r\nRX '*'", b"\r\nTX 0x0A END\r\n", b"partial")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "console.log"
            console = RecordingConsole(
                "/dev/cu.a", path, timeout=1, opener=lambda *a, **k: port
            )
            self.assertEqual(console.readline(), b"Remote\r\n")
            # What a test discards stays in the log.
            console.reset_input_buffer()
            port.more.set()
            # The port failed after its last chunk: the bytes received before are read first.
            self.assertEqual(console.read(100), b"\r\nTX 0x0A END\r\npartial")
            with self.assertRaisesRegex(OSError, "device disconnected"):
                _ = console.in_waiting
            console.close()
            self.assertTrue(port.closed)
            lines = path.read_text(encoding="utf-8").splitlines()
        stamp = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} "
        self.assertEqual(
            [re.sub(stamp, "", line, count=1) for line in lines],
            [
                "Remote",
                "RX '*'",
                "TX 0x0A END",
                "console read failed: device disconnected",
                "partial [no newline]",
            ],
        )
        self.assertTrue(all(re.match(stamp, line) for line in lines))

    def test_record_consoles_names_files_per_test_and_skips_an_unopenable_console(self):
        from fixture_console import record_consoles

        def recorder(port, path):
            if port == "/dev/cu.gone":
                raise OSError("no such port")
            return nullcontext(Mock(port=port, path=path))

        with (
            tempfile.TemporaryDirectory() as temp,
            ExitStack() as stack,
            self.assertLogs(level="INFO") as logs,
        ):
            streams = record_consoles(
                {"5,1": "/dev/cu.a", "6": "/dev/cu.gone"},
                Path(temp),
                3,
                stack,
                recorder,
            )
            self.assertEqual(list(streams), ["5,1"])
            self.assertRegex(streams["5,1"].path.name, r"^test-03-console-5-1-.+\.log$")
            # Only the recorded console keeps a file.
            self.assertEqual(
                [p.name for p in Path(temp).iterdir()], [streams["5,1"].path.name]
            )
        self.assertIn(
            "Fixture console 6=/dev/cu.gone: cannot record it (no such port)",
            "\n".join(logs.output),
        )

    def test_option_help_follows_shifted_test_numbers(self):
        import run

        # Add an earlier test so a hard-coded copy of today's CLI numbers cannot pass.
        expanded = run.visadevice_end.testmethods() + ["Extra end-condition case"]
        output = StringIO()
        with (
            patch.object(run.visadevice_end, "testmethods", return_value=expanded),
            patch("sys.argv", ["visatest", "--help"]),
            redirect_stdout(output),
            self.assertRaises(SystemExit) as exc,
        ):
            run.main()
        self.assertEqual(exc.exception.code, 0)
        help_text = output.getvalue()
        ids = {
            name: n
            for n, name in re.findall(r"^ +(\d+) (.+)$", help_text, re.MULTILINE)
        }
        local = [ids[name] for name in run.visadevice_protocol.testmethods()]
        raw = [ids[name] for name in run.visadevice_gateway_rawrpc.testmethods()]
        for option, scope in (
            ("-cs, --auto-chunk-size", f"tests {ids['Long read']}–{ids['Long write']}"),
            ("--protocol-gpib", f"tests {local[0]}–{local[-1]}"),
            ("--fixture-console", f"test {local[0]}"),
            ("--fixture-console", f"test {raw[0]}"),
            ("--gateway-interface", f"tests {raw[0]}–{raw[-1]}"),
            ("--gateway-isolated-bus", f"tests {raw[0]}–{raw[-1]}"),
            ("--gateway-peer-server", f"test {raw[2]}"),
            ("--gateway-evidence", f"tests {raw[0]}–{raw[3]}"),
            ("--gateway-run-id", f"tests {raw[0]}–{raw[3]}"),
            ("--gateway-pass-control-address", f"test {raw[4]}"),
        ):
            with self.subTest(option=option):
                entry = help_text.split(f"\n  {option}", 1)[1].split("\n  -", 1)[0]
                self.assertIn(scope, entry)

    def test_bus_not_idle_stops_before_p0_handoff(self):
        import run
        import visadevice_gateway_rawrpc as adapter

        args = ["visatest", "--gateway-isolated-bus", "-a", "5", "-T", "27", "23"]
        with (
            patch("sys.argv", args),
            patch.object(adapter, "Vxi11Core"),
            patch.object(
                P1Bench, "link", return_value=nullcontext(Link(3, 1024, 4000))
            ),
            patch.object(adapter, "bus_status", side_effect=[7, 1, 1]),
            patch.object(adapter, "require_fixture") as require,
            patch.object(adapter, "run_gateway_rawrpc") as p0,
            self.assertLogs(level="INFO") as logs,
            self.assertRaises(SystemExit) as exc,
        ):
            run.main()
        require.assert_not_called()
        p0.assert_not_called()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("Run stopped: INCOMPLETE", logs.output[-1])

    def test_all_raw_groups_are_incomplete_without_isolation_even_with_pass_control_peer(
        self,
    ):
        from run import main

        args = [
            "visatest",
            "--type",
            "gateway",
            "--gateway-pass-control-address",
            "21",
            "-T",
            "23",
            "24",
            "25",
            "26",
            "27",
        ]
        with (
            patch("sys.argv", args),
            patch("visadevice_gateway_rawrpc.Vxi11Core") as core,
            patch("visadevice_gateway_rawrpc.run_gateway_rawrpc") as p0,
            self.assertLogs(level="INFO") as logs,
            self.assertRaises(SystemExit) as exc,
        ):
            main()
        core.assert_not_called()
        p0.assert_not_called()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("5 tests incomplete", logs.output[-1])

    def test_a_failed_test_names_its_evidence_or_the_options_that_save_it(self):
        import run

        def failing(t, number):
            t.skipped, t.succeeded, t.failed, t.incomplete = 0, 0, 1, 0
            return False

        failing_base = type(
            "visadevice_base",
            (run.visadevice_base,),
            {
                "__init__": lambda self, *args: None,
                "run": failing,
                "close": lambda self: None,
            },
        )
        with (
            patch.object(run, "visadevice_base", failing_base),
            patch.object(run, "Capture") as capture,
        ):
            capture.return_value.__enter__.return_value.path = Path("net.pcapng")
            for extra, message in (
                (
                    ["--tshark", "en0", "logs"],
                    "Evidence for this test: network capture net.pcapng",
                ),
                (
                    [],
                    (
                        "No evidence files saved for this test; rerun with --tshark, --logic-analyzer, "
                        "--fixture-console-log to save them"
                    ),
                ),
            ):
                with (
                    self.subTest(extra=extra),
                    patch("sys.argv", ["visatest", "-T", "1", *extra]),
                    self.assertLogs(level="INFO") as logs,
                ):
                    run.main()
                self.assertIn(
                    ("ERROR", message),
                    [(r.levelname, r.getMessage()) for r in logs.records],
                )

        # A test outside 23–27 gets one logic analyzer window around the whole test.
        from gateway_logic_analyzer import Window

        analyzer = Mock(windows=[])

        @contextmanager
        def window(label):
            analyzer.windows.append(Window(label, Path("test-01.vcd")))
            yield analyzer.windows[-1]

        analyzer.window.side_effect = window
        with (
            patch.object(run, "visadevice_base", failing_base),
            patch.object(run, "LogicAnalyzer", return_value=analyzer),
            patch.object(run, "load_channel_map"),
            patch.object(run.atexit, "register"),
            patch(
                "sys.argv",
                ["visatest", "-T", "1", "--logic-analyzer", "manual", "logs"],
            ),
            self.assertLogs(level="INFO") as logs,
        ):
            run.main()
        analyzer.window.assert_called_once_with("Basic")
        self.assertIn(
            "Evidence for this test: GPIB trace test-01.vcd",
            [r.getMessage() for r in logs.records],
        )

    def test_all_and_explicit_reversed_selections_run_p0_last(self):
        import run
        import visadevice_gateway_rawrpc as adapter

        calls = []

        def ok(t, number):
            t.skipped, t.succeeded, t.failed = 0, 1, 0
            return True

        with ExitStack() as patches:
            for name, cls in vars(run).copy().items():
                if (
                    name.startswith("visadevice_")
                    and isinstance(cls, type)
                    and cls is not adapter.visadevice_gateway_rawrpc
                ):
                    replacement = type(
                        name,
                        (cls,),
                        {
                            "__init__": lambda self, *args: None,
                            "run": ok,
                            "close": lambda self: None,
                        },
                    )
                    patches.enter_context(patch.object(run, name, replacement))
            patches.enter_context(patch.object(adapter, "Vxi11Core"))
            patches.enter_context(
                patch.object(
                    adapter,
                    "bus_status",
                    side_effect=lambda core, lid, s: {8: 7, 5: 1, 2: 0}[s],
                )
            )
            patches.enter_context(patch.object(adapter, "require_fixture"))
            patches.enter_context(
                patch.object(
                    adapter,
                    "identify_srq_peers",
                    side_effect=lambda p: (p.addresses, None),
                )
            )
            patches.enter_context(
                patch.object(
                    P1Bench, "link", lambda *a, **k: nullcontext(Link(3, 1024, 4000))
                )
            )
            for n, name in enumerate(
                ("run_control", "run_interrupt", "run_locking", "run_recovery"), 23
            ):

                def group(p, *_args, n=n):
                    calls.append(n)
                    p.case("sample", lambda: None)

                patches.enter_context(patch.object(adapter, name, group))
            patches.enter_context(
                patch.object(
                    adapter,
                    "run_gateway_rawrpc",
                    side_effect=lambda *a, **kw: calls.append(27) or True,
                )
            )
            selections = [
                (["0"], [23, 24, 25, 26, 27]),
                (["23", "27"], [23, 27]),
                (["27", "23"], [23, 27]),
            ]
            for selection, expected in selections + [
                ([str(n)], [n]) for n in range(23, 28)
            ]:
                calls.clear()
                with (
                    patch(
                        "sys.argv",
                        [
                            "visatest",
                            "--gateway-isolated-bus",
                            "-a",
                            "5",
                            "-T",
                            *selection,
                        ],
                    ),
                    self.assertLogs(level="INFO"),
                ):
                    run.main()
                self.assertEqual(calls, expected)

            calls.clear()
            with (
                patch.object(run, "Capture") as capture,
                patch.object(adapter, "_assess_capture") as assess,
                patch(
                    "sys.argv",
                    [
                        "visatest",
                        "--gateway-isolated-bus",
                        "-T",
                        "0",
                        "--tshark",
                        "en0",
                        ".",
                    ],
                ),
                self.assertLogs(level="INFO"),
            ):
                run.main()
            self.assertEqual(calls, [23, 24, 25, 26, 27])
            # Only local GPIB tests 20–22 are excluded from LAN capture.
            self.assertEqual(
                [call.args[3] for call in capture.call_args_list],
                [*range(1, 20), *range(23, 28)],
            )
            self.assertEqual(
                [call.args[1] for call in assess.call_args_list], [0, 1, 2, 3]
            )

            calls.clear()
            with (
                patch.object(run, "Capture") as capture,
                patch(
                    "sys.argv",
                    [
                        "visatest",
                        "--gateway-isolated-bus",
                        "-T",
                        "27",
                        "--tshark",
                        "en0",
                        ".",
                        "--fixture-debug",
                    ],
                ),
                self.assertLogs(level="INFO"),
            ):
                run.main()
            self.assertEqual(calls, [27])
            self.assertEqual(capture.call_args.args[3], 27)
            self.assertTrue(
                adapter.run_gateway_rawrpc.call_args.kwargs["fixture_debug"]
            )
