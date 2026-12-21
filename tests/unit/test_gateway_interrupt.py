import select
import socket
import struct
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

import gateway_interrupt as intr
from gateway_rawrpc import DOCMD_BUS_STATUS, IncompleteTest, Link
from test_gateway_logic_analyzer import trace


class Bench:
    """Two controlled requesters; the callback RPC actually traverses loopback."""

    def __init__(self, *, udp=True):
        self.addresses = ["5", "6"]
        self.tshark = None
        self.logic = None
        self.core = self
        route = Mock(family=socket.AF_INET)
        route.getsockname.return_value = ("127.0.0.1", 4100)
        route.getpeername.return_value = ("127.0.0.1", 4101)
        self.rpc = SimpleNamespace(sock=route)
        self.udp_supported = udp
        self.channel = None
        self.enabled = {}
        self.requests = set()
        self.output = {}
        self.active_links = set()
        self.keys = []
        self.bus_checks = {}
        self.fault = None

    def case(self, name, op, bus=True, checks=()):
        op()

    def evidence(self, key, description, *, measured=None):
        self.keys.append(key)
        if measured is not None:
            try:
                measured()
            except IncompleteTest:
                pass

    def bus_check(self, key, check):
        self.bus_checks[key] = check

    def bus_result(self, key, description):
        def measured():
            raise IncompleteTest("not decoded")

        return measured

    @contextmanager
    def peer(self, address):
        lid = int(address)
        self.active_links.add(lid)
        try:
            yield Link(lid, 1024, 4000)
        finally:
            self.enabled.pop(lid, None)
            self.active_links.remove(lid)

    @contextmanager
    def interface_link(self):
        try:
            yield Link(1, 1024, 4000)
        finally:
            self.enabled.pop(1, None)

    def create_intr_chan(self, host, port, *, family=0, program=0x0607B1, version=1):
        if host != "127.0.0.1":
            raise AssertionError("Offline test permits only loopback")
        if self.channel is not None:
            return 29
        if (
            program != 0x0607B1
            or version != 1
            or family not in (0, 1)
            or (family and not self.udp_supported)
        ):
            return 8
        sock = socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM if family else socket.SOCK_STREAM
        )
        try:
            sock.settimeout(1)
            sock.connect((host, port))
        except (ConnectionRefusedError, TimeoutError):
            sock.close()
            return 6
        except BaseException:
            sock.close()
            raise
        self.channel = sock
        return 0

    def destroy_intr_chan(self):
        if self.channel is None:
            return 6
        sock, self.channel = self.channel, None
        with sock:
            if select.select([sock], [], [], 0)[0] and sock.recv(1):
                raise AssertionError("Client replied to a one-way call")
        return 0

    def emit(self, handle):
        if self.channel is None:
            return
        # Independent RPCL encoding, with a record split inside the opaque for TCP.
        data = struct.pack(">11I", 37, 0, 2, 0x0607B1, 1, 30, 0, 0, 0, 0, len(handle))
        data += handle + b"\0" * (-len(handle) % 4)
        if self.channel.type == socket.SOCK_STREAM:
            data = (
                struct.pack(">I", 45)
                + data[:45]
                + struct.pack(">I", 0x80000000 | (len(data) - 45))
                + data[45:]
            )
        self.channel.sendall(data)

    def enable_srq(self, lid, enable, handle):
        if enable:
            was_off = lid not in self.enabled
            self.enabled[lid] = handle
            if self.requests and (was_off or self.fault == "repeated enable"):
                self.emit(handle)
        else:
            self.enabled.pop(lid, None)
        return 0

    def device_write(self, lid, data, **kwargs):
        if lid not in self.active_links:
            raise AssertionError("Fixture command sent on wrong link")
        if data == b"*IDN?\n":
            self.output[lid] = f"Bateau,ieee488_device,{lid},1.0\r\n".encode("ascii")
        elif data == b"*CLS\n":
            self.requests.discard(lid)
            self.output.pop(lid, None)
        elif data == b"SRQ\n":
            rising = not self.requests
            self.requests.add(lid)
            if rising:
                for target, handle in reversed(self.enabled.items()):
                    if self.fault == "requester only" and target != lid:
                        continue
                    self.emit(b"incorrect" if self.fault == "wrong handle" else handle)
                    if self.fault == "duplicate":
                        self.emit(handle)
            elif self.fault == "per-requester edge":
                for handle in self.enabled.values():
                    self.emit(handle)
        else:
            raise AssertionError(f"Unknown fixture command {data!r}")
        return 0, len(data)

    def device_read(self, lid, size, **kwargs):
        return 0, 4, self.output.pop(lid)

    def docmd(self, lid, cmd, selector, size):
        if (lid, cmd, selector, size) != (1, DOCMD_BUS_STATUS, b"\x00\x02", 2):
            raise AssertionError("Expected interface Bus Status SRQ selector")
        return 0, struct.pack(">H", bool(self.requests))

    def readstb(self, lid):
        if lid == 1:
            return 8, 0
        stb = 0x40 if lid in self.requests else 0
        self.requests.discard(lid)
        if lid in self.output and self.fault != "RQS only":
            stb |= 1
        return 0, stb


class InterruptTests(unittest.TestCase):
    def setUp(self):
        timers = patch.multiple(intr, _WAIT=0.15, _QUIET=0.005)
        timers.start()
        self.addCleanup(timers.stop)

    def assert_restored(self, bench):
        self.assertIsNone(bench.channel)
        self.assertFalse(
            bench.active_links or bench.requests or bench.enabled or bench.output
        )

    def test_channels_serial_poll_gates_and_evidence(self):
        bench = Bench()
        bench.logic = Mock()
        with patch.object(
            intr.time, "sleep", side_effect=lambda _: self.assert_restored(bench)
        ) as sleep:
            intr.run_interrupt(bench)
        sleep.assert_called_once_with(intr._OVERLAP_CAPTURE_TAIL_S)
        self.assertEqual(bench.keys, ["interrupt.serial_poll_trace"])
        self.assert_restored(bench)
        check = bench.bus_checks["interrupt.serial_poll_sequence"]
        poll = lambda status: ("/18", "/45", f"{status:02x}!", "/19", "/5f")
        check(trace(*poll(0), *poll(0x41), *poll(1), *poll(0)))
        with self.assertRaisesRegex(
            AssertionError, r"\[5: 00, 5: 41, 5: 41, 5: 01, 5: 00\]"
        ):  # interface error 8 also polled
            check(trace(*poll(0), *poll(0x41), *poll(0x41), *poll(1), *poll(0)))

        # Item n spans samples 100n-100n+50; each poll has five items. SRQ is asserted before the second poll.
        polls = (*poll(0), *poll(0x41), *poll(1), *poll(0))
        srq = bench.bus_checks["interrupt.serial_poll_srq"]
        srq(trace(*polls, srq=[(0, 1), (300, 0), (720, 1)]))
        with self.assertRaisesRegex(
            AssertionError, r"\[LL, HH, HL, LL\]"
        ):  # released only at the next poll
            srq(trace(*polls, srq=[(0, 1), (300, 0), (1220, 1)]))
        with self.assertRaisesRegex(AssertionError, "asserted 2 times"):
            srq(trace(*polls, srq=[(0, 1), (300, 0), (720, 1), (1460, 0), (1480, 1)]))
        gates = bench.bus_checks["interrupt.gates_srq"]
        with self.assertRaisesRegex(
            AssertionError, r"\[HL\], expected \[HL, HL, HL, HL\]"
        ):
            gates(trace(*poll(0x40), srq=[(0, 1), (10, 0), (220, 1)]))

    def test_overlap_distinguishes_a_missing_tail_from_missing_polls(self):
        clear = ("2a", "43", "4c", "53", "0a!")
        a = ("/3f", "/40", "/25")
        b = ("/3f", "/40", "/26", "/61")
        setup = (*a, *clear, "53", "52", "51", "0a!")
        first = ("/18", "/46", "/61", "00!", "/19")

        def check(*items):
            intr._overlap_polls(trace(*items, srq=[(0, 0)]), "5", "6,1", hp=False)

        for tail in ((), (*b, *clear), (*a, *clear[:-1])):
            with (
                self.subTest(tail=tail),
                self.assertRaisesRegex(IncompleteTest, "1 of 7.*no final"),
            ):
                check(*setup, *first, *tail)
        with self.assertRaisesRegex(AssertionError, "1 of 7"):
            check(*setup, *first, *a, *clear)
        with self.assertRaisesRegex(AssertionError, "0 of 7"):
            check(*setup, *a, *clear)

        # A visible contradiction takes precedence even without cleanup.
        for wrong in (("/18", "/45", "00!"), ("/18", "/46", "/61", "40!")):
            with (
                self.subTest(wrong=wrong),
                self.assertRaisesRegex(AssertionError, "poll 1"),
            ):
                check(*setup, *wrong)
        with self.assertRaisesRegex(AssertionError, "poll 1"):
            intr._overlap_polls(trace(*first, srq=[(0, 1)]), "5", "6,1", hp=False)

    def test_complete_overlap_including_hp_status_mask_and_extra_poll(self):
        def poll(talker, status):
            return ("/18", talker, status, "/19")

        for hp in (False, True):
            items = (
                *poll("/46", "20" if hp else "00"),
                *poll("/45", "40"),
                *poll("/45", "00"),
                *poll("/46", "60" if hp else "41"),
                *poll("/46", "20" if hp else "01"),
                *poll("/45", "00"),
                *poll("/46", "60" if hp else "40"),
            )
            # Release during poll 4, reassert before poll 6, release during poll 7.
            levels = [(0, 0), (1420, 1), (1960, 0), (2620, 1)]
            with self.subTest(hp=hp):
                intr._overlap_polls(trace(*items, srq=levels), "5", "6", hp=hp)
                with self.assertRaisesRegex(AssertionError, "8 of 7"):
                    intr._overlap_polls(
                        trace(*items, *poll("/46", "00"), srq=levels), "5", "6", hp=hp
                    )

    def test_optional_udp_rejection_does_not_need_a_requester(self):
        bench = Bench(udp=False)
        bench.addresses.clear()
        with self.assertLogs("gateway_interrupt", "INFO") as logs:
            intr._udp(bench)
        self.assertIn("unsupported", logs.output[0])
        self.assert_restored(bench)

    def test_two_peer_case_needs_distinct_fixture_addresses(self):
        bench = Bench()
        bench.addresses = ["5", "05"]
        with self.assertRaises(IncompleteTest):
            intr._overlap(bench)
        self.assert_restored(bench)

    def test_accept_discards_an_unselected_peer(self):
        wrong, right = Mock(), Mock()
        listener = Mock()
        listener.accept.side_effect = [
            (wrong, ("127.0.0.2", 5001)),
            (right, ("127.0.0.1", 5002)),
        ]
        with patch.object(intr, "_ready", return_value=True):
            self.assertIs(intr._accept(listener, "127.0.0.1"), right)
        wrong.close.assert_called_once_with()
        right.close.assert_not_called()

    def test_repeated_enable_while_high_is_not_a_late_enable(self):
        bench = Bench()
        bench.fault = "repeated enable"
        with self.assertRaisesRegex(AssertionError, "Unexpected interrupt handle"):
            intr._gates(bench)
        self.assert_restored(bench)

    def test_rejects_missing_wrong_extra_and_spurious_overlap_events(self):
        for fault, expected in (
            ("requester only", "Missing"),
            ("wrong handle", "Unexpected"),
            ("duplicate", "Unexpected"),
            ("per-requester edge", "Unexpected"),
        ):
            with self.subTest(fault=fault):
                bench = Bench()
                bench.fault = fault
                with self.assertRaisesRegex(AssertionError, expected):
                    intr._overlap(bench)
                self.assert_restored(bench)

    def test_poll_must_preserve_non_rqs_status_bits(self):
        bench = Bench()
        bench.fault = "RQS only"
        with self.assertRaisesRegex(AssertionError, "expected 0x41, got 0x40"):
            intr._serial_poll(bench)
        self.assert_restored(bench)
