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

    def packet(self, connection, *, incoming=False, flags=16, rpc=("",) * 7, stamp=None, size=0):
        ends, stream = connection
        src, dst = reversed(ends) if incoming else ends
        n = len(self.rows) + 1
        self.rows.append("\t".join(map(str, (n, n if stamp is None else stamp, *src, *dst, stream, hex(flags),
                                             size, *rpc, "", "", "", "", ""))))

    def test_abort_order_requires_both_same_link_pairs_and_gateway_vantage(self):
        core = self.connection(1, 2001, 9010)
        self.packet(core, flags=2)
        cap = SimpleNamespace(aborts={}, gateway_side=True)
        for i, (kind, proc) in enumerate((("read", 12), ("write", 11)), 1):
            abort = self.connection(1+i, 3000+i, 9011)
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
        reversed_frames = ["\t".join([str(i), str(i), *row.split("\t")[2:]]) for i, row in enumerate(rows, 1)]
        with self.assertRaisesRegex(AssertionError, "write: transfer error 23"):
            Trace("\n".join(reversed_frames)).abort_order(cap)
        with self.assertRaises(IncompleteTest):
            Trace("\n".join(self.rows[:-1])).abort_order(cap)

    def test_teardown_requires_server_close_both_modes_and_observed_fresh_srq(self):
        cap = SimpleNamespace(disconnects={}, probes={})
        for reset in (False, True):
            base = 100 if reset else 0
            core, abort, old, fresh = [self.connection(base+i, 2000+base+i, 9000+i) for i in range(4)]
            for conn in (core, abort, old, fresh):
                self.packet(conn, flags=2, incoming=conn in (old, fresh))
            self.packet(core, flags=4 if reset else 1)
            self.packet(old, incoming=True, flags=1)
            self.packet(abort, incoming=True, flags=1)
            self.packet(fresh, incoming=True, rpc=("0xf", 0, 395185, 30, "", "", b"fresh".hex()))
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
        with self.assertRaisesRegex(AssertionError, "no gateway-initiated abort teardown"):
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
        with self.assertRaisesRegex(IncompleteTest, "capture one complete, non-reused flow including its SYN"):
            Trace("\n".join(self.rows))._connection(endpoints)
