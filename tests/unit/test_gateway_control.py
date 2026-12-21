import sys
import unittest
from pathlib import Path
from unittest.mock import ANY, MagicMock, Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

import gateway_control as control
from gateway_p1_common import BenchUnsafe, P1Bench
from gateway_rawrpc import (
    DOCMD_BUS_STATUS,
    DOCMD_REN_CONTROL,
    DOCMD_SEND_COMMAND,
    IncompleteTest,
    Link,
    Vxi11Core,
)


class ScriptedConsole:
    """Release one console window at a time (the tests set the quiet window to zero)."""

    def __init__(self, address, windows):
        self.port = f"/dev/cu.fixture{address}"
        self.windows = iter(windows)

    @property
    def in_waiting(self):
        self.data = "".join(f"{line}\r\n" for line in next(self.windows)).encode()
        return len(self.data)

    def read(self, n):
        return self.data[:n]


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.core = Mock(spec=Vxi11Core)
        addresses = ["5", "6,1", "7"]
        self.p = P1Bench(
            self.core, "localhost", "gpib0", addresses, dict.fromkeys(addresses, "")
        )
        self.bus = 20
        self.peers = {"gpib0": self.bus, "gpib0,5": 21, "gpib0,6,1": 22, "gpib0,7": 23}
        self.core.create_link.side_effect = lambda name, **_: Link(
            self.peers[name], 1024, 4000
        )
        self.core.destroy_link.return_value = 0
        self.ren = 1
        self.core.docmd.side_effect = self.docmd
        self.core.generic.side_effect = lambda lid, proc: (
            8 if lid == self.bus and proc in (16, 17) else 0
        )
        for stub in (
            patch.object(control, "WINDOW", 0),
            patch.object(control.time, "sleep"),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def docmd(self, lid, cmd, data, size):
        self.assertEqual(lid, self.bus)
        if cmd == DOCMD_BUS_STATUS:
            return 0, self.ren.to_bytes(2, "big")
        if cmd == DOCMD_REN_CONTROL:
            self.ren = int.from_bytes(data, "big")
        return 0, data

    def observe(self, proc, interface, windows):
        consoles = {
            a: ScriptedConsole(a, w) for a, w in zip(self.p.addresses, zip(*windows))
        }
        control._serial_effect(self.p, self.bus, consoles.__getitem__, proc, interface)

    def test_clear_requires_distinct_preloads_and_detects_broadcast_or_noop(self):
        self.p.addresses = self.p.addresses[:2]
        for interface in (False, True):
            for faulty in (False, True):
                with self.subTest(interface=interface, faulty=faulty):
                    self.check_clear_effect(interface, faulty)

    def check_clear_effect(self, interface, faulty):
        states = {21: 0, 22: 0}

        def write(lid, data, **kwargs):
            states[lid] = {b"*CLS\n": 0, b"BOGUS\n": 4, b"*IDN?\n": 1}[data]
            return 0, len(data)

        def read(lid, count, **kwargs):
            states[lid] = 0
            addr = {21: "5", 22: "6.1"}[lid]
            return 0, 4, f"Bateau,ieee488_device,{addr},1.0\r\n".encode()

        def clear(lid, proc):
            self.assertEqual((lid, proc), (self.bus if interface else 21, 15))
            self.assertEqual(states, {21: 1, 22: 4})
            for k in states:
                if (interface and not faulty) or (
                    not interface and (k == lid or faulty)
                ):
                    states[k] = 0
            return 0

        self.core.device_write.side_effect = write
        self.core.device_read.side_effect = read
        self.core.readstb.side_effect = lambda lid: (0, states[lid])
        self.core.generic.side_effect = clear
        if faulty:
            with self.assertRaisesRegex(AssertionError, "expected STB"):
                control._clear_effect(self.p, self.bus, interface)
        else:
            control._clear_effect(self.p, self.bus, interface)
        self.assertEqual(states, {21: 0, 22: 0})

    def test_interface_get_keeps_two_addressed_and_one_excluded(self):
        empty, hit = [], ["trigger"]
        preflight = [
            [hit, hit, hit],
            [hit, empty, empty],
            [empty, hit, empty],
            [empty, empty, hit],
        ]
        for last in (
            [hit, hit, empty],
            [hit, hit, hit],
            [hit, empty, empty],
            [hit * 2, hit, empty],
        ):
            with self.subTest(last=last):
                windows = preflight + [last]
                if last == [hit, hit, empty]:
                    self.observe(14, True, windows)
                else:
                    with self.assertRaisesRegex(AssertionError, "consoles"):
                        self.observe(14, True, windows)
                self.assertEqual(
                    self.core.docmd.call_args,
                    call(self.bus, DOCMD_SEND_COMMAND, b"\x3f\x5f\x25\x26\x61", 1),
                )
                self.core.generic.assert_called_with(self.bus, 14)

    def test_selected_get_uses_target_link_not_previous_listener(self):
        empty, hit = [], ["trigger"]
        windows = [[empty, empty], [hit, empty], [empty, hit], [empty, hit]]
        with self.assertRaisesRegex(AssertionError, "expected"):
            self.observe(14, False, windows)
        self.assertEqual(
            self.core.docmd.call_args,
            call(self.bus, DOCMD_SEND_COMMAND, b"\x3f\x5f\x26\x61", 1),
        )
        self.core.generic.assert_called_once_with(21, 14)

    def test_dead_negative_control_is_incomplete_not_silence_as_proof(self):
        windows = [[[], []], [["trigger"], []], [[], []]]
        with self.assertRaisesRegex(IncompleteTest, "console preflight"):
            self.observe(14, False, windows)
        self.core.generic.assert_not_called()

    def test_rl_transitions_allow_universal_lockout_but_not_universal_gtl(self):
        preflight = [
            [[], []],
            [["Remote"], []],
            [[], ["Remote"]],
            [["Local"], ["Local"]],
        ]
        rwls, lwls = ["Remote", "Remote lockout"], ["Local lockout"]
        self.observe(16, False, preflight + [[rwls, lwls]])
        with self.assertRaisesRegex(AssertionError, "consoles"):
            self.observe(16, False, preflight + [[rwls, ["Remote lockout"]]])
        self.observe(17, False, preflight + [[rwls, rwls], [lwls, []]])
        with self.assertRaisesRegex(AssertionError, "consoles"):
            self.observe(17, False, preflight + [[rwls, rwls], [lwls, lwls]])
        for proc, extra in ((16, []), (17, [[rwls, rwls]])):
            self.observe(proc, True, preflight + extra + [[[], []]])
            with self.assertRaisesRegex(AssertionError, "consoles"):
                self.observe(proc, True, preflight + extra + [[["Addressed"], []]])
        self.core.device_write.assert_not_called()
        self.core.readstb.assert_not_called()

    def test_without_peers_still_checks_interface_replies_and_restores_bus(self):
        self.p.addresses = []
        self.p.consoles = {}
        self.p.evidence = Mock(side_effect=IncompleteTest("no trace"))
        with (
            patch.object(control, "open_console") as opener,
            self.assertLogs(level="WARNING"),
        ):
            control.run_control(self.p)
        opener.assert_not_called()
        self.assertEqual(
            self.core.generic.call_args_list,
            [call(self.bus, n) for n in (15, 14, 16, 17)],
        )
        self.assertEqual(self.p.report.failed, 0)
        self.assertEqual(self.p.report.passed, 4)
        self.assertEqual(
            self.p.report.incomplete, 26
        )  # Includes the six handshake-ordering cases.
        self.assertEqual(
            {args.args[0] for args in self.p.evidence.call_args_list},
            {
                f"control.{op}.{kind}"
                for op in ("clear", "trigger", "remote", "local")
                for kind in ("interface", "device")
            },
        )
        self.assertEqual(self.ren, 1)
        self.assertIn(
            call(self.bus, DOCMD_SEND_COMMAND, b"\x3f\x5f", 1),
            self.core.docmd.call_args_list[-6:],
        )
        self.core.destroy_link.assert_called_once_with(self.bus)

    def test_console_opens_lazily_once_selects_verbose_and_closes(self):
        self.p.consoles = {"5": "/dev/cu.fixture5"}
        stream = MagicMock()
        stream.__enter__.return_value = stream
        self.core.device_write.side_effect = lambda lid, data, **_: (0, len(data))
        identity = b"Bateau,ieee488_device,5,1.0\r\n"
        self.core.device_read.side_effect = [(0, 4, b"1\r\n"), (0, 4, identity)]

        def partial_observation(p, bus, console, proc, interface):
            self.assertIs(console("5"), stream)
            self.assertIs(console("5"), stream)
            raise IncompleteTest("remaining peers missing")

        real_restore = control.restore_idle_bus

        def restore_after_debug(*args):
            self.assertIn(
                call(21, b"DEBUG 1\n", end=True, io_timeout_ms=ANY),
                self.core.device_write.call_args_list,
            )
            real_restore(*args)

        with (
            patch.object(control, "open_console", return_value=stream) as opener,
            patch.object(control, "verify_echo") as echo,
            patch.object(control, "_serial_effect", side_effect=partial_observation),
            patch.object(control, "_clear_effect"),
            patch.object(control, "_ordering"),
            patch.object(
                control, "restore_idle_bus", side_effect=restore_after_debug
            ) as restore,
            self.assertLogs(level="WARNING"),
        ):
            control.run_control(self.p)
        opener.assert_called_once_with("/dev/cu.fixture5")
        # Read the previous level, select verbose once, prove the console by its logged *IDN?
        # exchange, and restore the level before the idle bus.
        self.assertEqual(
            [c.args[1] for c in self.core.device_write.call_args_list],
            [b"DEBUG?\n", b"DEBUG 2\n", b"*IDN?\n", b"DEBUG 1\n"],
        )
        stream.reset_input_buffer.assert_called_once()
        echo.assert_called_once_with(
            stream, "5", "/dev/cu.fixture5", b"*IDN?\n", identity
        )
        restore.assert_called_once()
        stream.__exit__.assert_called_once()

    def test_unopenable_console_is_incomplete(self):
        self.p.consoles = {"5": "/dev/cu.gone"}

        def observation(p, bus, console, proc, interface):
            with self.assertRaisesRegex(
                IncompleteTest, "cannot open console 5=/dev/cu.gone"
            ):
                console("5")
            raise IncompleteTest("checked")

        with (
            patch.object(control, "open_console", side_effect=OSError("no such port")),
            patch.object(control, "_serial_effect", side_effect=observation) as effect,
            patch.object(control, "_clear_effect"),
            patch.object(control, "_ordering"),
            self.assertLogs(level="WARNING"),
        ):
            control.run_control(self.p)
        self.assertTrue(effect.called)
        self.core.device_write.assert_not_called()

    def test_decoded_sequences_need_the_mapped_command_for_the_selected_listeners(self):
        from test_gateway_logic_analyzer import trace

        control._sequence(
            trace("/3f", "/25", "/04", "/3f"), control.CLEAR, False, ["5"]
        )
        control._sequence(trace("/3f", "/5f"), control.LOCAL, True, [])
        for commands, proc, interface, message in (
            (
                ("/3f", "/25", "/26", "/04"),
                control.CLEAR,
                False,
                r"SDC \(listeners at each SDC: \[\(5, None\), \(6",
            ),
            (("/3f", "/25", "/3f"), control.REMOTE, False, "no matching LLO"),
            (("/3f", "/5f", "/25"), control.REMOTE, True, "0x25"),
        ):
            with self.subTest(message), self.assertRaisesRegex(AssertionError, message):
                control._sequence(trace(*commands), proc, interface, ["5"])

    def test_uncertain_bus_restoration_stops_group_and_releases_link(self):
        def docmd(lid, cmd, data, size):
            if cmd == DOCMD_REN_CONTROL:
                raise OSError("no reply")
            return self.docmd(lid, cmd, data, size)

        self.core.docmd.side_effect = docmd
        with (
            patch.object(
                self.p, "case", side_effect=AssertionError("stop after first check")
            ),
            self.assertRaises(BenchUnsafe),
        ):
            control.run_control(self.p)
        self.core.destroy_link.assert_called_once_with(self.bus)

    def held_gateway(self, early_ms=0.0, count=1, error=0):
        """A fake gateway replying `early_ms` before the fixture's hold ends, and a fake host clock."""
        now = [0.0]
        holds = []

        def write(lid, data, **kwargs):
            if data.startswith(b"HOLDCMD ") and data != b"HOLDCMD 0 0\n":
                holds.append(int(data.split()[2]))
            return 0, len(data)

        def generic(lid, proc, io_timeout_ms):
            now[0] += max(0, holds[-1] - early_ms) / 1000
            return error

        self.core.reset_mock()
        self.core.device_write.side_effect = write
        self.core.device_read.side_effect = lambda *a, **k: (
            0,
            4,
            f"{count}\n".encode(),
        )
        self.core.generic.side_effect = generic
        return now, holds

    def test_ordering_requires_the_reply_after_each_held_handshake(self):
        for early_ms, expected in ((0.0, None), (1.0, None), (50.0, AssertionError)):
            with self.subTest(early_ms=early_ms):
                now, holds = self.held_gateway(early_ms)
                run = lambda now=now: control._ordering(
                    self.p,
                    self.bus,
                    control.CLEAR,
                    False,
                    holds=(100, 400),
                    clock=lambda: now[0],
                    shuffle=lambda order: order.reverse(),
                )
                if expected:
                    with self.assertRaisesRegex(
                        expected, "before the 0x04 handshake held for 400 ms"
                    ):
                        run()
                else:
                    run()
                    self.assertEqual(holds, [400, 100])
                    self.core.generic.assert_called_with(
                        21, control.CLEAR, io_timeout_ms=3100
                    )

    def test_ordering_is_incomplete_without_the_command_or_on_a_bus_timeout(self):
        for count, error, message in (
            (0, 0, "sent no 0x08"),
            (1, 15, "error 15 during a 100 ms"),
        ):
            with self.subTest(count=count, error=error):
                now, _ = self.held_gateway(count=count, error=error)
                with self.assertRaisesRegex(IncompleteTest, message):
                    control._ordering(
                        self.p,
                        self.bus,
                        control.TRIGGER,
                        True,
                        holds=(100,),
                        clock=lambda now=now: now[0],
                    )
                disarmed = (
                    call(21, b"HOLDCMD 0 0\n", end=True, io_timeout_ms=ANY)
                    in self.core.device_write.call_args_list
                )
                self.assertEqual(disarmed, not count)
        self.core.device_read.side_effect = lambda *a, **k: (15, 0, b"")
        with self.assertRaisesRegex(IncompleteTest, "reflash"):
            control._ordering(self.p, self.bus, control.CLEAR, False)

    def test_capture_evidence_needs_the_sequence_and_the_held_handshake(self):
        sequence = Mock()
        self.p.bus_result = Mock(return_value=sequence)
        control._measured(self.p, "control.local.interface", "", {}, True)
        for held, expected in (
            ({}, IncompleteTest),
            ({"k": AssertionError("early")}, AssertionError),
            ({"k": None}, None),
        ):
            with self.subTest(held=held):
                if expected:
                    with self.assertRaises(expected):
                        control._measured(self.p, "k", "", held, False)
                else:
                    control._measured(self.p, "k", "", held, False)
        self.assertEqual(sequence.call_count, 4)
