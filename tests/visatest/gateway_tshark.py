"""Optional, passive LAN capture and wire evidence for the recovery test."""

import csv
import io
import itertools
import logging
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal
from ipaddress import IPv4Address
from pathlib import Path
from types import TracebackType

from gateway_rawrpc import IncompleteTest, RpcClient


class CaptureError(Exception):
    """A requested capture could not be made or decoded."""


class Capture:
    def __init__(
        self,
        interface: str,
        directory: Path,
        host: str,
        number: int,
        gateway_side: bool,
    ):
        executable = shutil.which("tshark")
        if not executable:
            bundled = Path("/Applications/Wireshark.app/Contents/MacOS/tshark")
            if not os.access(bundled, os.X_OK):
                raise CaptureError(
                    "TShark not found; install Wireshark or put tshark on PATH"
                )
            executable = str(bundled)
        self.exe = executable
        self.interface, self.directory, self.number = interface, directory, number
        self.host = str(IPv4Address(socket.gethostbyname(host)))
        self.gateway_side = gateway_side
        self.process: subprocess.Popen[bytes] | None = None
        self.dropped_packets: int | None = None
        self.calls: dict[str, tuple[Flow, int, int, int, int]] = {}
        self.overlap: list[tuple[Flow, int]] = []
        self.aborts: dict[str, tuple[Flow, Flow, int, int]] = {}
        self.disconnects: dict[bool, tuple[Flow, Flow, Flow]] = {}
        self.probes: dict[bool, Flow] = {}

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=f"test-{self.number:02d}-",
            suffix=".pcapng",
            dir=self.directory,
            delete=False,
        ) as out:
            self.path = Path(out.name)
        self.stderr = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(
                [
                    self.exe,
                    "-n",
                    "-q",
                    "-i",
                    self.interface,
                    "-f",
                    f"host {self.host}",
                    "-F",
                    "pcapng",
                    "-w",
                    str(self.path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self.stderr,
                start_new_session=True,
            )
            # dumpcap flushes the pcapng section and interface headers when armed.
            # "Capturing on ..." is printed even when opening the interface fails.
            deadline = time.monotonic() + 10
            while self.process.poll() is None:
                if self._has_interface():
                    logging.getLogger(__name__).info(
                        "Capturing host %s on %s: %s",
                        self.host,
                        self.interface,
                        self.path,
                    )
                    return self
                if time.monotonic() >= deadline:
                    raise CaptureError(
                        f"TShark did not become ready on {self.interface} within 10 seconds"
                    )
                time.sleep(0.025)
            raise CaptureError(f"TShark could not start: {self._diagnostic()}")
        except BaseException:
            self._shutdown()
            if self.path.exists() and self.path.stat().st_size == 0:
                self.path.unlink()
            raise

    def _has_interface(self) -> bool:
        try:
            stream = self.path.open("rb")
        except FileNotFoundError:
            # dumpcap can remove the output on startup failure. Preserve its diagnostic.
            return False
        with stream:
            header = stream.read(12)
            if len(header) < 12 or header[:4] != b"\x0a\x0d\x0d\x0a":
                return False
            order = "<" if header[8:12] == b"\x4d\x3c\x2b\x1a" else ">"
            stream.seek(struct.unpack_from(order + "I", header, 4)[0])
            return stream.read(4) == struct.pack(
                order + "I", 1
            )  # pcapng Interface Description Block

    def _diagnostic(self) -> str:
        self.stderr.seek(0)
        return self.stderr.read().decode(errors="replace").strip()

    def _shutdown(self):
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired as exc:
                    self.process.kill()
                    self.process.wait()
                    raise CaptureError(
                        f"TShark did not flush {self.path} on shutdown"
                    ) from exc
            return self._diagnostic()
        finally:
            self.stderr.close()

    def stop(self):
        if self.stderr.closed:
            return
        assert self.process is not None
        # SIGINT can discard the last libpcap/BPF buffer on macOS, even if the
        # application already received the packet. Allow one buffer delivery first.
        time.sleep(0.5)
        premature = self.process.poll() is not None
        diagnostic = self._shutdown()
        self.dropped_packets = _capture_dropped_packets(diagnostic)
        if premature or self.process.returncode != 0:
            raise CaptureError(
                f"TShark stopped unexpectedly ({self.path}): {diagnostic}"
            )
        if self.dropped_packets:
            logging.getLogger(__name__).warning(
                "TShark reports %d dropped capture packets", self.dropped_packets
            )
        logging.getLogger(__name__).info("Saved TShark capture: %s", self.path)

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.stop()

    def read(self):
        self.stop()
        args = [
            self.exe,
            "-n",
            "-2",
            "-r",
            str(self.path),
            "-Y",
            "ip && (tcp || vxi11_intr)",
            "-T",
            "fields",
        ]
        for field in _FIELDS:
            args.extend(["-e", field])
        try:
            result = subprocess.run(
                args, capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CaptureError(
                f"Cannot read TShark capture {self.path}: {exc}"
            ) from exc
        if result.returncode:
            raise CaptureError(
                f"TShark cannot decode {self.path}: {result.stderr.strip()}"
            )
        try:
            return Trace(result.stdout, capture_dropped=self.dropped_packets or 0)
        except (ValueError, ArithmeticError, csv.Error) as exc:
            raise CaptureError(
                f"Invalid TShark field output for {self.path}: {exc}"
            ) from exc

    def note_call(
        self, key: str, rpc: RpcClient, proc: int, lid: int, error: int
    ) -> None:
        assert rpc.last_xid is not None
        self.calls[key] = (flow(rpc.sock), rpc.last_xid, proc, lid, error)


Endpoint = tuple[str, int]
Flow = tuple[Endpoint, Endpoint]


def flow(sock: socket.socket) -> Flow:
    return sock.getsockname(), sock.getpeername()


_FIELDS = (
    "frame.number",
    "frame.time_epoch",
    "ip.src",
    "tcp.srcport",
    "ip.dst",
    "tcp.dstport",
    "tcp.stream",
    "tcp.flags",
    "tcp.len",
    "rpc.xid",
    "rpc.msgtyp",
    "rpc.program",
    "rpc.procedure",
    "vxi11_core.error",
    "vxi11_core.lid",
    "vxi11_intr.handle",
    "tcp.analysis.lost_segment",
    "tcp.analysis.retransmission",
    "tcp.analysis.out_of_order",
    "tcp.analysis.ack_lost_segment",
    "tcp.segment.count",
    "tcp.seq_raw",
    "tcp.payload",
)


@dataclass
class Packet:
    number: int
    timestamp: Decimal
    src: Endpoint
    dst: Endpoint
    stream: str
    flags: int
    size: int
    xid: str
    message: str
    program: str
    procedure: str
    error: str
    lid: str
    handle: str
    lost_segment: bool
    retransmission: bool
    out_of_order: bool
    ack_lost_segment: bool
    segmented: bool
    seq: int | None
    payload: bytes


_CAPTURE_DROP_PATTERNS = (
    re.compile(
        r"Packets received/dropped on interface .+?:\s*\d+/(\d+)\s*\(libpcap\)",
        re.IGNORECASE,
    ),
    re.compile(r"Packets dropped by (?:kernel|interface):\s*(\d+)", re.IGNORECASE),
)


def _capture_dropped_packets(diagnostic: str) -> int | None:
    """Return a reported capture-drop count, or None when the backend gives no count."""
    for pattern in _CAPTURE_DROP_PATTERNS:
        match = pattern.search(diagnostic)
        if match:
            return int(match.group(1))
    return None


def _one(frames: list[Packet], what: str) -> Packet:
    if len(frames) != 1:
        raise IncompleteTest(
            f"expected exactly one {what}, found {len(frames)}; capture the full, unambiguous RPC exchange"
        )
    return frames[0]


class Trace:
    def __init__(self, fields: str, *, capture_dropped: int = 0):
        self.frames: list[Packet] = []
        self.callbacks: list[tuple[int, str, str]] = []
        self.capture_dropped = capture_dropped
        for row in csv.reader(io.StringIO(fields), delimiter="\t"):
            (
                number,
                stamp,
                src,
                sport,
                dst,
                dport,
                stream,
                flags,
                size,
                xid,
                message,
                program,
                proc,
                error,
                lid,
                handle,
                lost,
                retransmission,
                reordered,
                missed_ack_data,
                segments,
                seq,
                payload,
            ) = row
            if program == "395185" and message == "0" and proc == "30":
                self.callbacks.append(
                    (int(number), f"TCP stream {stream}" if stream else "UDP", handle)
                )
            if not stream:
                continue
            payload_bytes = bytes.fromhex(payload.replace(":", "")) if payload else b""
            self.frames.append(
                Packet(
                    int(number),
                    Decimal(stamp),
                    (src, int(sport)),
                    (dst, int(dport)),
                    stream,
                    int(flags, 16),
                    int(size),
                    xid,
                    message,
                    program,
                    proc,
                    error,
                    lid,
                    handle.replace(":", ""),
                    bool(lost),
                    bool(retransmission),
                    bool(reordered),
                    bool(missed_ack_data),
                    bool(segments),
                    int(seq) if seq else None,
                    payload_bytes,
                )
            )

    def _connection(self, endpoints: Flow) -> list[Packet]:
        local, peer = endpoints
        packets = [
            p for p in self.frames if (p.src, p.dst) in ((local, peer), (peer, local))
        ]
        streams = {p.stream for p in packets}
        if len(streams) > 1:
            raise IncompleteTest(
                f"multiple TCP streams used the same endpoints {endpoints}; capture one complete, "
                "non-reused flow including its SYN"
            )
        if not packets or not any(p.flags & 2 for p in packets):
            raise IncompleteTest(
                f"TCP SYN is missing for connection {endpoints}; capture from before the connection "
                "opens on the client/gateway path"
            )
        if self.capture_dropped:
            raise IncompleteTest(
                f"TShark reports {self.capture_dropped} dropped capture packet(s); repeat the capture "
                "with less traffic or a closer capture interface"
            )
        if any(p.ack_lost_segment for p in packets):
            raise IncompleteTest(
                f"TCP ACK confirms data missing from capture on connection {endpoints}; repeat the "
                "capture on the client/gateway path"
            )
        self._validate_tcp_segments(packets, endpoints)
        return packets

    @staticmethod
    def _validate_tcp_segments(packets: list[Packet], endpoints: Flow) -> None:
        directions = {(endpoints[0], endpoints[1]), (endpoints[1], endpoints[0])}
        for direction in directions:
            sent = [p for p in packets if (p.src, p.dst) == direction]
            syn = next((p for p in sent if p.flags & 2), None)
            origin = (
                syn.seq + 1
                if syn and syn.seq is not None
                else next((p.seq for p in sent if p.seq is not None), None)
            )
            byte_map: dict[int, int] = {}
            for packet in sent:
                if packet.seq is None:
                    if packet.size or packet.flags & 2:
                        raise IncompleteTest(
                            f"TCP sequence number is unavailable in frame {packet.number}; "
                            "capture the full RPC exchange"
                        )
                    continue
                if packet.size != len(packet.payload):
                    raise IncompleteTest(
                        f"TCP payload is unavailable or truncated in frame {packet.number}; "
                        "capture the full RPC exchange"
                    )
                offset = (
                    (packet.seq - origin + (1 if packet.flags & 2 else 0)) & 0xFFFFFFFF
                    if origin is not None
                    else 0
                )
                if packet.payload:
                    overlap = False
                    for index, value in enumerate(packet.payload):
                        position = offset + index
                        previous = byte_map.get(position)
                        if previous is not None:
                            overlap = True
                            if previous != value:
                                raise IncompleteTest(
                                    f"conflicting TCP bytes overlap in frame {packet.number}; "
                                    "repeat the capture to verify the RPC exchange"
                                )
                        else:
                            byte_map[position] = value
                    if packet.retransmission and not overlap:
                        raise IncompleteTest(
                            f"TShark flagged frame {packet.number} as a retransmission, but no "
                            "matching earlier TCP bytes were captured"
                        )
                elif packet.retransmission:
                    prior = any(
                        earlier.number < packet.number
                        and earlier.seq == packet.seq
                        and (earlier.flags & 0x07) == (packet.flags & 0x07)
                        for earlier in sent
                    )
                    if not prior:
                        raise IncompleteTest(
                            f"TShark flagged frame {packet.number} as a retransmission, but no "
                            "matching earlier TCP control segment was captured"
                        )

            if any(packet.lost_segment for packet in sent) and not byte_map:
                raise IncompleteTest(
                    f"TShark reports a missing TCP segment on connection {endpoints}, but no "
                    "captured payload can resolve it; repeat the capture on the client/gateway path"
                )
            if byte_map:
                positions = sorted(byte_map)
                gap = (
                    (0, positions[0] - 1)
                    if origin is not None and positions[0]
                    else None
                )
                if gap is None:
                    gap = next(
                        (
                            (left + 1, right - 1)
                            for left, right in itertools.pairwise(positions)
                            if right != left + 1
                        ),
                        None,
                    )
                if gap:
                    raise IncompleteTest(
                        f"TCP data is missing from capture on connection {endpoints} "
                        f"(sequence gap {gap[0]}–{gap[1]}); repeat the capture on the "
                        "client/gateway path"
                    )

    def _rpc(self, endpoints: Flow, xid: int, proc: int) -> tuple[Packet, Packet]:
        packets = [
            p
            for p in self._connection(endpoints)
            if p.program == "395183"
            and p.procedure == str(proc)
            and p.xid
            and "," not in p.xid
            and int(p.xid, 16) == xid
        ]
        call = _one(
            [p for p in packets if p.src == endpoints[0] and p.message == "0"],
            f"call XID {xid:#x}",
        )
        reply = _one(
            [p for p in packets if p.src == endpoints[1] and p.message == "1"],
            f"reply XID {xid:#x}",
        )
        return call, reply

    def check_calls(self, capture: Capture):
        if not capture.calls:
            raise IncompleteTest(
                "no measured RPC calls were captured; start TShark before the test operations"
            )
        for key, (endpoints, xid, proc, lid, error) in capture.calls.items():
            call, reply = self._rpc(endpoints, xid, proc)
            if not call.lid or not reply.error:
                raise IncompleteTest(
                    f"{key}: undecoded link or error in frames {call.number}/{reply.number}"
                )
            if (call.lid, reply.error) != (str(lid), str(error)):
                raise AssertionError(
                    f"{key}: frames {call.number}/{reply.number}: link={call.lid} error={reply.error}, "
                    f"expected link={lid} error={error}"
                )
            logging.getLogger(__name__).info(
                "%s LAN: link %d, XID %#x, frames %d/%d, RPC error %d",
                key,
                lid,
                xid,
                call.number,
                reply.number,
                error,
            )

    def check_overlap(self, capture: Capture):
        if len(capture.overlap) != 2:
            raise IncompleteTest(
                "stage two same-target reads concurrently on independent core connections"
            )
        pairs = [self._rpc(conn, xid, 12) for conn, xid in capture.overlap]
        if max(call.timestamp for call, _ in pairs) >= min(
            reply.timestamp for _, reply in pairs
        ):
            raise IncompleteTest(
                "capture shows no read overlap; capture both calls before either reply"
            )
        logging.getLogger(__name__).info(
            "same-target-order LAN: overlapping read calls/replies in frames %s",
            [(call.number, reply.number) for call, reply in pairs],
        )

    def abort_order(self, capture: Capture):
        if not capture.gateway_side:
            raise IncompleteTest(
                "gateway transmit order requires --tshark-gateway-side at a gateway-side tap"
            )
        missing: list[str] = []
        for kind, proc in (("read", "12"), ("write", "11")):
            if kind not in capture.aborts:
                missing.append(f"no active {kind} abort")
                continue
            core, abort, xid, lid = capture.aborts[kind]
            try:
                async_frames = self._connection(abort)
                call, reply = self._rpc(core, xid, int(proc))
                if call.lid != str(lid) or reply.error != "23":
                    raise IncompleteTest(f"no matching error-23 {kind} transfer")
                cancel = _one(
                    [
                        p
                        for p in async_frames
                        if p.src == abort[0]
                        and p.program == "395184"
                        and p.procedure == "1"
                        and p.message == "0"
                        and p.lid == str(lid)
                    ],
                    "same-link abort call",
                )
                ack = _one(
                    [
                        p
                        for p in async_frames
                        if p.src == abort[1]
                        and p.xid == cancel.xid
                        and p.message == "1"
                        and p.error == "0"
                    ],
                    "successful abort reply",
                )
                if (
                    not call.number < cancel.number < min(ack.number, reply.number)
                    or ack.segmented
                    or reply.segmented
                    or ack.timestamp == reply.timestamp
                ):
                    raise IncompleteTest(f"ambiguous {kind} abort reply timing")
                if (ack.timestamp < reply.timestamp) != (ack.number < reply.number):
                    raise IncompleteTest(
                        f"inconsistent frame/timestamp order for {kind} replies"
                    )
                if ack.timestamp > reply.timestamp:
                    raise AssertionError(
                        f"{kind}: transfer error 23 (frame {reply.number}) preceded abort reply "
                        f"(frame {ack.number})"
                    )
                logging.getLogger(__name__).info(
                    "%s: abort reply frame %d before error 23 frame %d",
                    kind,
                    ack.number,
                    reply.number,
                )
            except IncompleteTest as exc:
                missing.append(str(exc))
        if missing:
            raise IncompleteTest("; ".join(missing))

    def disconnect_channels(self, capture: Capture):
        incomplete: list[str] = []
        for reset in (False, True):
            try:
                self._disconnect(capture, reset)
            except IncompleteTest as exc:
                incomplete.append(str(exc))
        if incomplete:
            raise IncompleteTest("; ".join(incomplete))

    def _disconnect(self, capture: Capture, reset: bool):
        mode = "reset" if reset else "orderly close"
        if reset not in capture.disconnects:
            raise IncompleteTest(
                f"no {mode} scenario was captured; run both orderly-close and reset cases"
            )
        core, abort, callback = capture.disconnects[reset]
        closed = next(
            (
                p
                for p in self._connection(core)
                if p.src == core[0] and p.flags & (4 if reset else 1)
            ),
            None,
        )
        if closed is None:
            raise IncompleteTest(
                f"client {mode} was not captured on the departing core; capture the client's FIN/RST"
            )
        for name, channel in (("abort", abort), ("interrupt", callback)):
            end = next((p for p in self._connection(channel) if p.flags & 5), None)
            if end is None:
                raise IncompleteTest(
                    f"no teardown captured for the {name} channel after {mode}; include its TCP flow"
                )
            if end.src != channel[1] or end.number < closed.number:
                raise AssertionError(
                    f"{mode}: no gateway-initiated {name} teardown following core frame "
                    f"{closed.number}; first FIN/RST on {name} was frame {end.number} from {end.src}"
                )
        if reset not in capture.probes:
            raise IncompleteTest(
                f"no fresh SRQ stimulus was captured after {mode}; trigger a new fixture SRQ"
            )
        fresh = capture.probes[reset]
        notice = _one(
            [
                p
                for p in self._connection(fresh)
                if p.src == fresh[1]
                and p.message == "0"
                and p.program == "395185"
                and p.procedure == "30"
                and p.handle == b"fresh".hex()
                and p.number > closed.number
            ],
            "fresh SRQ callback",
        )
        end_probe = next(
            (
                p
                for p in self.frames
                if p.src == fresh[1]
                and p.dst == fresh[0]
                and p.flags & 5
                and p.number > notice.number
            ),
            None,
        )
        if end_probe is None:
            raise IncompleteTest(
                "fresh callback observation window did not finish; capture through its closing probe"
            )
        for p in self.frames:
            if (
                closed.number < p.number <= end_probe.number
                and p.dst == callback[0]
                and p.src[0] == callback[1][0]
                and (p.flags & 2 or p.size)
            ):
                raise AssertionError(
                    f"{mode}: gateway reused old callback endpoint in frame {p.number}"
                )
        logging.getLogger(__name__).info(
            "%s: both channels released; fresh SRQ frame %d, no stale callback",
            mode,
            notice.number,
        )
