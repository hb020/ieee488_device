import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_rawrpc import IncompleteTest
from gateway_tshark import Trace


class WireTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.client, self.gateway = "192.0.2.1", "192.0.2.2"

    def connection(self, stream, port, remote):
        return ((self.client, port), (self.gateway, remote)), stream

    def packet(
        self,
        connection,
        *,
        incoming=False,
        flags=16,
        rpc=("",) * 7,
        stamp=None,
        size=0,
        seq=None,
        payload=b"",
        lost=False,
        retransmission=False,
        out_of_order=False,
        ack_lost=False,
    ):
        ends, stream = connection
        src, dst = reversed(ends) if incoming else ends
        n = len(self.rows) + 1
        if seq is None:
            seq = 20000 if incoming else 10000
        analysis = (
            "1" if lost else "",
            "1" if retransmission else "",
            "1" if out_of_order else "",
            "1" if ack_lost else "",
        )
        self.rows.append(
            "\t".join(
                map(
                    str,
                    (
                        n,
                        n if stamp is None else stamp,
                        *src,
                        *dst,
                        stream,
                        hex(flags),
                        size,
                        *rpc,
                        *analysis,
                        "",
                        seq,
                        payload.hex(":"),
                    ),
                )
            )
        )

    def test_abort_order_requires_both_same_link_pairs_and_gateway_vantage(self):
        core = self.connection(1, 2001, 9010)
        self.packet(core, flags=2)
        cap = SimpleNamespace(aborts={}, gateway_side=True)
        for i, (kind, proc) in enumerate((("read", 12), ("write", 11)), 1):
            abort = self.connection(1 + i, 3000 + i, 9011)
            self.packet(abort, flags=2)
            self.packet(core, rpc=(hex(i), 0, 395183, proc, "", 7, ""))
            self.packet(abort, rpc=("0x9", 0, 395184, 1, "", 7, ""))
            self.packet(abort, incoming=True, rpc=("0x9", 1, 395184, 1, 0, "", ""))
            self.packet(core, incoming=True, rpc=(hex(i), 1, 395183, proc, 23, "", ""))
            cap.aborts[kind] = (core[0], abort[0], i, 7)
        trace = Trace("\n".join(self.rows))
        trace.abort_order(cap)
        cap.gateway_side = False
        with self.assertRaises(IncompleteTest):
            trace.abort_order(cap)
        cap.gateway_side = True
        rows = self.rows.copy()
        rows[-1], rows[-2] = rows[-2], rows[-1]
        reversed_frames = [
            "\t".join([str(i), str(i), *row.split("\t")[2:]])
            for i, row in enumerate(rows, 1)
        ]
        with self.assertRaisesRegex(AssertionError, "write: transfer error 23"):
            Trace("\n".join(reversed_frames)).abort_order(cap)
        with self.assertRaises(IncompleteTest):
            Trace("\n".join(self.rows[:-1])).abort_order(cap)

    def test_teardown_requires_server_close_both_modes_and_observed_fresh_srq(self):
        cap = SimpleNamespace(disconnects={}, probes={})
        for reset in (False, True):
            base = 100 if reset else 0
            core, abort, old, fresh = [
                self.connection(base + i, 2000 + base + i, 9000 + i) for i in range(4)
            ]
            for conn in (core, abort, old, fresh):
                self.packet(conn, flags=2, incoming=conn in (old, fresh))
            self.packet(core, flags=4 if reset else 1)
            self.packet(old, incoming=True, flags=1)
            self.packet(abort, incoming=True, flags=1)
            self.packet(
                fresh, incoming=True, rpc=("0xf", 0, 395185, 30, "", "", b"fresh".hex())
            )
            self.packet(fresh, incoming=True, flags=1)
            cap.disconnects[reset] = core[0], abort[0], old[0]
            cap.probes[reset] = fresh[0]
        trace = Trace("\n".join(self.rows))
        trace.disconnect_channels(cap)
        del cap.probes[True]
        with self.assertRaisesRegex(IncompleteTest, "no fresh SRQ"):
            trace.disconnect_channels(cap)
        cap.probes[True] = fresh[0]
        stale = self.connection(1000, old[0][0][1], 9999)
        self.rows.pop()
        self.packet(stale, incoming=True, flags=2)
        self.packet(fresh, incoming=True, flags=1)
        with self.assertRaisesRegex(AssertionError, "reused old callback"):
            Trace("\n".join(self.rows)).disconnect_channels(cap)
        abort_fin = trace.frames[-3]
        abort_fin.src, abort_fin.dst = abort_fin.dst, abort_fin.src
        with self.assertRaisesRegex(
            AssertionError, "no gateway-initiated abort teardown"
        ):
            trace.disconnect_channels(cap)

    def test_overlap_requires_two_observed_outstanding_reads_not_just_successes(self):
        left, right = self.connection(1, 2001, 9010), self.connection(2, 2002, 9010)
        cap = SimpleNamespace(overlap=[(left[0], 1), (right[0], 1)])
        for conn in (left, right):
            self.packet(conn, flags=2)
            self.packet(conn, rpc=("0x1", 0, 395183, 12, "", 7, ""))
        for conn in (left, right):
            self.packet(conn, incoming=True, rpc=("0x1", 1, 395183, 12, 0, "", ""))
        trace = Trace("\n".join(self.rows))
        trace.check_overlap(cap)
        trace.check_calls(SimpleNamespace(calls={"read": (right[0], 1, 12, 7, 0)}))
        trace.frames[-2].timestamp = trace.frames[1].timestamp
        with self.assertRaisesRegex(IncompleteTest, "no read overlap"):
            trace.check_overlap(cap)

    def test_ambiguous_connection_message_says_capture_a_complete_unique_flow(self):
        endpoints, _ = self.connection(4, 2004, 9010)
        self.packet((endpoints, 4), flags=16)
        with self.assertRaisesRegex(IncompleteTest, "TCP SYN is missing"):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_exact_retransmission_is_accepted_when_original_bytes_are_in_capture(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(connection, flags=16, seq=101, size=3, payload=b"abc")
        self.packet(
            connection, flags=16, seq=101, size=3, payload=b"abc", retransmission=True
        )
        packets = Trace("\n".join(self.rows))._connection(endpoints)
        self.assertEqual(len(packets), 3)

    def test_reordered_segments_are_accepted_when_the_gap_is_later_filled(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(
            connection,
            flags=16,
            seq=103,
            size=2,
            payload=b"cd",
            lost=True,
            out_of_order=True,
        )
        self.packet(
            connection, flags=16, seq=101, size=2, payload=b"ab", out_of_order=True
        )
        Trace("\n".join(self.rows))._connection(endpoints)

    def test_unfilled_sequence_gap_is_incomplete(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(connection, flags=16, seq=103, size=2, payload=b"cd", lost=True)
        with self.assertRaisesRegex(IncompleteTest, "sequence gap 0–1"):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_conflicting_retransmitted_bytes_are_incomplete(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(connection, flags=16, seq=101, size=3, payload=b"abc")
        self.packet(
            connection, flags=16, seq=101, size=3, payload=b"abX", retransmission=True
        )
        with self.assertRaisesRegex(IncompleteTest, "conflicting TCP bytes"):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_unmatched_retransmission_is_incomplete(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(
            connection, flags=16, seq=101, size=3, payload=b"abc", retransmission=True
        )
        with self.assertRaisesRegex(IncompleteTest, "no matching earlier TCP bytes"):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_acknowledged_missing_data_is_incomplete(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2, seq=100)
        self.packet(connection, incoming=True, flags=16, seq=200, ack_lost=True)
        with self.assertRaisesRegex(IncompleteTest, "TCP ACK confirms data missing"):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_multiple_tcp_streams_have_a_distinct_incomplete_reason(self):
        endpoints, _ = self.connection(4, 2004, 9010)
        self.packet((endpoints, 4), flags=2)
        self.packet((endpoints, 5), flags=2)
        with self.assertRaisesRegex(
            IncompleteTest, "multiple TCP streams used the same endpoints"
        ):
            Trace("\n".join(self.rows))._connection(endpoints)

    def test_capture_drop_count_makes_flow_incomplete(self):
        connection = self.connection(1, 2001, 9010)
        endpoints, _ = connection
        self.packet(connection, flags=2)
        with self.assertRaisesRegex(IncompleteTest, "reports 2 dropped capture packet"):
            Trace("\n".join(self.rows), capture_dropped=2)._connection(endpoints)

    def test_capture_drop_count_parsing(self):
        from gateway_tshark import _capture_dropped_packets

        self.assertEqual(
            _capture_dropped_packets(
                'Packets received/dropped on interface "en0": 100/2 (libpcap)'
            ),
            2,
        )
        self.assertEqual(_capture_dropped_packets("Packets dropped by kernel: 0"), 0)
        self.assertIsNone(
            _capture_dropped_packets("capture stopped without packet statistics")
        )
