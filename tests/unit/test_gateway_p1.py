import json
import re
import socket
import struct
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_locking import _not_early, _ordering, _overlap
from gateway_p1_common import BenchUnsafe, P1Bench, require_error
from gateway_rawrpc import IncompleteCheck, Link, RpcAcceptError, RpcClient, Vxi11Core, XdrReader
from gateway_recovery import _abort_operation, _invalid_links, _no_listener, _reconnect


def bench(core):
    return P1Bench(core, "192.0.2.1", "gpib0", ["5"], None, {})


class BenchResultsTests(unittest.TestCase):
    def test_incomplete_failure_and_later_pass_remain_distinct(self):
        p = bench(Mock())
        with self.assertLogs("gateway_rawrpc", level="INFO"):
            p.case("missing scope", lambda: p.evidence("no-trace", "observe command order"))
            p.case("wrong reply", lambda: require_error(0, 8, "readstb"))
            p.case("later check", lambda: require_error(4, 4, "expired link"))
        self.assertEqual((p.report.passed, p.report.failed, p.report.incomplete), (1, 1, 1))

    def test_partial_count_requires_matching_capture_not_just_a_pass_label(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bench.json"
            path.write_text(json.dumps({
                "run_id": "trial", "host": "gateway", "interface": "gpib1", "addresses": ["5"],
                "observations": {"bytes": {"verdict": "pass", "observation": "five handshakes",
                                           "capture": "bus.csv", "accepted_bytes": 5}},
            }))
            args = (Mock(), "gateway", "gpib1", ["5"], None, {}, str(path))
            with self.assertRaises(ValueError):
                P1Bench(*args, "other")
            p = P1Bench(*args, "trial")
            with self.assertRaises(IncompleteCheck):
                p.partial("bytes", 5)
            (path.parent / "bus.csv").write_text("fixture,5")
            with self.assertRaisesRegex(AssertionError, "RPC returned 7"):
                p.partial("bytes", 7)
            p.partial("bytes", 5)

    def test_failed_release_stops_instead_of_running_more_bus_operations(self):
        p = bench(Mock())
        p.core.create_link.return_value = Link(10, 1024, 5000)
        p.core.destroy_link.return_value = 4
        with self.assertRaises(BenchUnsafe):
            with p.peer("5"):
                pass


class CoreWireTests(unittest.TestCase):
    def setUp(self):
        self.core = Vxi11Core.__new__(Vxi11Core)
        self.core.rpc = Mock(spec=RpcClient)

    def test_generic_and_write_use_different_timeout_word_order(self):
        self.core.rpc.call.return_value = struct.pack(">i", 11)
        self.assertEqual(self.core.generic(3, 14, waitlock=True, io_timeout_ms=700, lock_timeout_ms=100), 11)
        self.assertEqual(struct.unpack(">iiII", self.core.rpc.call.call_args.args[3]), (3, 1, 100, 700))
        self.core.rpc.call.return_value = struct.pack(">iI", 0, 0)
        self.core.device_write(3, b"", True, 700, waitlock=True, lock_timeout_ms=100)
        self.assertEqual(struct.unpack(">iIIiI", self.core.rpc.call.call_args.args[3]), (3, 700, 100, 9, 0))
        self.assertEqual(self.core.rpc.call.call_args.kwargs["io_timeout_ms"], 800)

    def test_interrupt_and_lock_on_create_encoding(self):
        self.core.rpc.call.return_value = b"\0" * 4
        self.core.create_intr_chan("192.0.2.19", 5010)
        self.assertEqual(struct.unpack(">IIIII", self.core.rpc.call.call_args.args[3]), (0xc0000213, 5010, 395185, 1, 0))
        self.core.enable_srq(7, True, b"a\0b")
        self.assertEqual(self.core.rpc.call.call_args.args[3], struct.pack(">iiI", 7, 1, 3) + b"a\0b\0")
        self.core.rpc.call.return_value = struct.pack(">iiII", 0, 9, 1234, 8192)
        self.core.create_link("gpib0,5", 12, lock=True, lock_timeout_ms=400)
        r = XdrReader(self.core.rpc.call.call_args.args[3])
        self.assertEqual((r.int(), r.boolean(), r.uint(), r.opaque()), (12, True, 400, b"gpib0,5"))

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
                self.assertEqual(struct.unpack_from(">6I", raw), (expected, 0, 2, 395183, 1, proc))
            for xid, value in ((first, 11), (second, 12)):
                record = struct.pack(">7I", xid, 1, 0, 0, 0, 0, value)
                server.sendall(struct.pack(">I", 0x80000000 | len(record)) + record)
            self.assertEqual(client.receive(first), struct.pack(">I", 11))
            self.assertEqual(client.receive(second), struct.pack(">I", 12))


class LockRecoveryTests(unittest.TestCase):
    def test_early_server_timeout_is_not_a_pass(self):
        with patch("gateway_locking.time.monotonic_ns", return_value=299_999_999):
            with self.assertRaisesRegex(AssertionError, "requested 200"):
                _not_early(100_000_000, 200, "lock")
            _not_early(99_999_999, 200, "lock")

    def test_out_of_order_lock_effect_fails(self):
        p = Mock(addresses=["5"])
        p.peer.return_value = nullcontext(Link(3, 1024, 4000))
        p.core.rpc.submit.side_effect = range(5)
        p.core.rpc.receive.side_effect = (bytes(4), RpcAcceptError(1), bytes(4), bytes(4), struct.pack(">i", 12))
        with self.assertRaisesRegex(AssertionError, "expected VXI-11 error 11"):
            _ordering(p)
        self.assertEqual(p.core.rpc.receive.call_count, 5)

    def test_interleaved_reads_are_not_serialized_even_when_each_count_is_right(self):
        p = Mock(addresses=["5"], interface="gpib0")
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
        with patch("gateway_recovery.bus_status", return_value=7), patch("gateway_recovery.send_interface_commands") as send:
            with self.assertRaisesRegex(AssertionError, "no listener"):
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
        with patch("gateway_recovery.Vxi11Core") as factory, \
                patch("gateway_recovery._disconnect_channels", return_value=nullcontext()):
            factory.return_value.create_link.return_value = Link(7, 1024, 4000)
            factory.return_value.enable_srq.return_value = 0
            with self.assertRaisesRegex(AssertionError, "lock after disconnect"):
                _reconnect(p, False)

    def test_abort_distinguishes_completion_wrong_link_and_queued_cancellation(self):
        for ready, error, count, queued_error, expected in (
            (True, 0, 96, 0, IncompleteCheck), (True, 23, 4, 0, AssertionError),
            (True, 4, 0, 0, AssertionError), (False, 23, 4, 23, AssertionError),
            (False, 23, 4, 0, None),
        ):
            with self.subTest(ready=ready, error=error, queued=queued_error):
                p = Mock(addresses=["5"])
                p.peer.side_effect = [nullcontext(Link(i, 1024, 4000)) for i in (3, 9)]
                p.link.return_value = nullcontext(Link(4, 1024, 4000))
                p.core.generic.return_value = p.core.lock.return_value = 0
                p.core.device_write.side_effect = lambda lid, data, **kw: (0, len(data))
                p.core.rpc.receive.side_effect = (struct.pack(">iI", error, count), struct.pack(">iI", queued_error, 0))
                with patch("gateway_recovery.RpcClient.connect") as conn, \
                        patch("gateway_recovery.select.select", return_value=([1] if ready else [], [], [])), \
                        patch("gateway_recovery._abort", side_effect=lambda _, lid: 4 if lid == 9 else 0):
                    conn.return_value.__enter__.return_value.call.side_effect = RpcAcceptError(1)
                    if expected:
                        with self.assertRaises(expected):
                            _abort_operation(p, writing=True)
                        p.partial.assert_not_called()
                    else:
                        _abort_operation(p, writing=True)
                        p.partial.assert_called_once_with("partial-abort-write", 4)


class SelectionTests(unittest.TestCase):
    def test_option_help_follows_shifted_test_numbers(self):
        import run

        # Add an earlier test so a hard-coded copy of today's CLI numbers cannot pass.
        expanded = run.visadevice_end.testmethods() + ["Extra end-condition case"]
        output = StringIO()
        with patch.object(run.visadevice_end, "testmethods", return_value=expanded), \
                patch("sys.argv", ["visatest", "--help"]), redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            run.main()
        self.assertEqual(exc.exception.code, 0)
        help_text = output.getvalue()
        ids = {name: n for n, name in re.findall(r"^ +(\d+) (.+)$", help_text, re.MULTILINE)}
        local = [ids[name] for name in run.visadevice_protocol.testmethods()]
        raw = [ids[name] for name in run.visadevice_gateway_rawrpc.testmethods()]
        for option, scope in (
            ("-cs, --auto-chunk-size", f"tests {ids['Long read']}–{ids['Long write']}"),
            ("--protocol-gpib", f"tests {local[0]}–{local[-1]}"),
            ("--protocol-console", f"test {local[0]}"),
            ("--gateway-interface", f"tests {raw[0]}–{raw[-1]}"),
            ("--gateway-isolated-bus", f"tests {raw[0]}–{raw[-1]}"),
            ("--gateway-console", f"test {raw[0]}"),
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
        with patch("sys.argv", args), patch.object(adapter, "Vxi11Core"), \
                patch.object(P1Bench, "link", return_value=nullcontext(Link(3, 1024, 4000))), \
                patch.object(adapter, "bus_status", side_effect=[7, 1, 1]), \
                patch.object(adapter, "write_all") as write, patch.object(adapter, "run_gateway_rawrpc") as p0, \
                self.assertLogs(level="INFO") as logs, self.assertRaises(SystemExit) as exc:
            run.main()
        write.assert_not_called()
        p0.assert_not_called()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("Run stopped: INCOMPLETE", logs.output[-1])

    def test_all_raw_groups_are_incomplete_without_isolation_even_with_pass_control_peer(self):
        from run import main
        args = ["visatest", "--type", "gateway", "--gateway-pass-control-address", "21", "-T", "23", "24", "25", "26", "27"]
        with patch("sys.argv", args), patch("visadevice_gateway_rawrpc.Vxi11Core") as core, \
                patch("visadevice_gateway_rawrpc.run_gateway_rawrpc") as p0, \
                self.assertLogs(level="INFO") as logs, self.assertRaises(SystemExit) as exc:
            main()
        core.assert_not_called()
        p0.assert_not_called()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("5 tests incomplete", logs.output[-1])

    def test_all_and_explicit_reversed_selections_run_p0_last(self):
        import run
        import visadevice_gateway_rawrpc as adapter

        calls = []
        def ok(t, number):
            t.skipped, t.succeeded, t.failed = 0, 1, 0
            return True

        with ExitStack() as patches:
            for name, cls in vars(run).copy().items():
                if name.startswith("visadevice_") and isinstance(cls, type) and cls is not adapter.visadevice_gateway_rawrpc:
                    replacement = type(name, (cls,), {
                        "__init__": lambda self, *args: None, "run": ok, "close": lambda self: None,
                    })
                    patches.enter_context(patch.object(run, name, replacement))
            patches.enter_context(patch.object(adapter, "Vxi11Core"))
            patches.enter_context(patch.object(adapter, "bus_status", side_effect=lambda core, lid, s: {8: 7, 5: 1, 2: 0}[s]))
            patches.enter_context(patch.object(adapter, "write_all"))
            patches.enter_context(patch.object(adapter, "expect_read"))
            patches.enter_context(patch.object(P1Bench, "link", lambda *a, **k: nullcontext(Link(3, 1024, 4000))))
            for n, name in enumerate(("run_control", "run_interrupt", "run_locking", "run_recovery"), 23):
                def group(p, n=n):
                    calls.append(n)
                    p.case("sample", lambda: None)
                patches.enter_context(patch.object(adapter, name, group))
            patches.enter_context(patch.object(adapter, "run_gateway_rawrpc", side_effect=lambda *a: calls.append(27) or True))
            selections = [(["0"], [23, 24, 25, 26, 27]), (["27", "23"], [23, 27])]
            for selection, expected in selections + [([str(n)], [n]) for n in range(23, 28)]:
                calls.clear()
                with patch("sys.argv", ["visatest", "--gateway-isolated-bus", "-a", "5", "-T", *selection]), \
                        self.assertLogs(level="INFO"):
                    run.main()
                self.assertEqual(calls, expected)
