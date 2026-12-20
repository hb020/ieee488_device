"""Decode exported GPIB traces with sigrok-cli's ieee488 protocol decoder."""

import re
import shutil
import subprocess
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from visatest_outcomes import IncompleteTest

DECODE_TIMEOUT_S = 300
_FALLBACKS = (Path("/opt/homebrew/bin/sigrok-cli"), Path("/usr/local/bin/sigrok-cli"))
# Decoder input -> VCD signal name, as named by the analyzer preflight.
_CHANNELS = {**{f"dio{n}": f"DIO{n}" for n in range(1, 9)},
             "eoi": "EOI", "dav": "DAV", "nrfd": "NRFD", "ndac": "NDAC",
             "ifc": "IFC", "srq": "SRQ", "atn": "ATN", "ren": "REN"}
_LINE = re.compile(r"^(\d+)-(\d+) \S+: (.*)$")
_RAW = re.compile(r"(/?)([0-9a-f]{2})")
_UNITS = {"s": 1, "ms": 1e3, "us": 1e6, "ns": 1e9, "ps": 1e12, "fs": 1e15}

UNL, UNT, SPE, SPD = 0x3F, 0x5F, 0x18, 0x19
GTL, SDC, GET, LLO, DCL = 0x01, 0x04, 0x08, 0x11, 0x14

Address = tuple[int, int | None]


def sigrok_cli() -> str | None:
    found = shutil.which("sigrok-cli")
    if found:
        return found
    return next((str(path) for path in _FALLBACKS if path.is_file()), None)


def parse_address(address: str) -> Address:
    primary, *secondary = (int(part) for part in address.split(","))
    return primary, (secondary[0] if secondary else None)


@dataclass(frozen=True)
class BusByte:
    """One completed DAV handshake; ATN marks an interface message, EOI the end of a message."""
    start: int
    value: int
    atn: bool
    eoi: bool


@dataclass(frozen=True)
class DataByte:
    value: int
    eoi: bool
    talker: Address | None
    listeners: frozenset[Address]
    poll: bool  # status byte of a serial poll
    index: int  # position among all bus bytes; a gap means interface messages came between


class GpibTrace:
    """Bus bytes of one capture, with the talker and listeners each data byte was sent under."""

    def __init__(self, path: Path, raw: list[BusByte]):
        self.path = path
        self.raw = raw

    @cached_property
    def _states(self) -> list[tuple[Address | None, frozenset[Address], bool]]:
        """Talker, listeners and serial-poll state in effect for each bus byte."""
        talker: Address | None = None
        listeners: set[Address] = set()
        last: tuple[str, int] | None = None
        polling = False
        states = []
        for byte in self.raw:
            command = byte.value & 0x7F
            if not byte.atn:
                pass
            elif command == UNL:
                listeners.clear()
                last = None
            elif command == UNT:
                talker = last = None
            elif 0x20 <= command < UNL:
                listeners.add((command - 0x20, None))
                last = ("L", command - 0x20)
            elif 0x40 <= command < UNT:
                talker = (command - 0x40, None)
                last = ("T", command - 0x40)
            elif 0x60 <= command < 0x7F and last is not None:
                role, primary = last
                if role == "T":
                    talker = (primary, command - 0x60)
                else:
                    listeners.discard((primary, None))
                    listeners.add((primary, command - 0x60))
            elif command == SPE:
                polling = True
            elif command == SPD:
                polling = False
            states.append((talker, frozenset(listeners), polling))
        return states

    @cached_property
    def data(self) -> list[DataByte]:
        return [DataByte(b.value, b.eoi, talker, listeners, polling, i)
                for i, (b, (talker, listeners, polling)) in enumerate(zip(self.raw, self._states)) if not b.atn]

    def commands(self) -> list[tuple[int, frozenset[Address]]]:
        """Each interface message (ATN byte), with the listeners in effect after it."""
        return [(b.value & 0x7F, listeners) for b, (_, listeners, _) in zip(self.raw, self._states) if b.atn]

    def sent_to(self, address: str) -> list[DataByte]:
        target = parse_address(address)
        return [b for b in self.data if not b.poll and target in b.listeners]

    def sent_by(self, address: str) -> list[DataByte]:
        target = parse_address(address)
        return [b for b in self.data if not b.poll and b.talker == target]

    def polls(self) -> list[tuple[Address | None, int]]:
        return [(b.talker, b.value) for b in self.data if b.poll]


def _ticks_per_second(path: Path) -> float | None:
    header = b""
    with path.open("rb") as f:
        while b"$enddefinitions" not in header and len(header) < 65536:
            chunk = f.read(4096)
            if not chunk:
                break
            header += chunk
    match = re.search(rb"\$timescale\s+(\d+)\s*([munpf]?s)\s+\$end", header)
    if not match:
        return None
    return _UNITS[match[2].decode()] / int(match[1])


def parse(text: str) -> list[BusByte]:
    raws, eois = [], []
    for line in text.splitlines():
        match = _LINE.match(line.strip())
        if not match:
            continue
        start, end, label = int(match[1]), int(match[2]), match[3]
        if label == "EOI":
            eois.append((start, end))
        elif raw := _RAW.fullmatch(label):
            raws.append((start, int(raw[2], 16), bool(raw[1])))
    eois.sort()
    starts = [s for s, _ in eois]

    def with_eoi(sample: int) -> bool:
        i = bisect_right(starts, sample)
        return i > 0 and eois[i - 1][1] >= sample

    return [BusByte(start, value, atn, with_eoi(start)) for start, value, atn in sorted(raws, key=lambda r: r[0])]


def decode(path: Path, samplerate: float | None = None, *, executable: str | None = None,
           runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> GpibTrace:
    """Decode a DSView VCD; a missing tool or unreadable trace leaves dependent checks INCOMPLETE."""
    exe = executable or sigrok_cli()
    if exe is None:
        raise IncompleteTest("sigrok-cli not found; install it to decode GPIB traces (see README)")
    # DSView writes 1 ns timestamps; importing at that rate makes decoding ~50x slower than at the capture rate.
    ticks = _ticks_per_second(path)
    downsample = max(1, int(ticks // samplerate)) if ticks and samplerate else 1
    channels = ":".join(f"{pin}={name}" for pin, name in _CHANNELS.items())
    args = [exe, "-I", f"vcd:downsample={downsample}:skip=0", "-i", str(path), "-P", f"ieee488:{channels}",
            "-A", "ieee488=raws:eois", "--protocol-decoder-samplenum"]
    try:
        result = runner(args, capture_output=True, text=True, timeout=DECODE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise IncompleteTest(f"sigrok-cli could not decode {path}: {exc}") from exc
    if result.returncode:
        raise IncompleteTest(f"sigrok-cli could not decode {path}: {result.stderr.strip() or result.returncode}")
    return GpibTrace(path, parse(result.stdout))


def accepted_write(trace: GpibTrace, address: str, payload: bytes, *, lead: bytes = b"") -> int:
    """Number of payload bytes the listener accepted, from the end of the bytes sent to it.

    `lead` is data sent just before the payload in the same message, without END.
    """
    sent = trace.sent_to(address)
    stream = bytes(b.value for b in sent)
    for count in range(len(payload), -1, -1):
        if stream.endswith(lead + payload[:count]):
            break
    else:
        raise AssertionError(f"no {lead!r} sent to {address} before the partial write")
    if count < len(payload) and any(b.eoi for b in sent[len(sent) - count:]):
        raise AssertionError(f"EOI sent to {address} with an incomplete write of {count}/{len(payload)} bytes")
    return count


def accepted_read(trace: GpibTrace, address: str, expected: bytes) -> int:
    """Number of bytes the talker sent, which must be a prefix of what it was asked to send."""
    data = bytes(b.value for b in trace.sent_by(address))
    if not expected.startswith(data):
        raise AssertionError(f"talker {address} sent {data!r}, not a prefix of {expected!r}")
    return len(data)


def serialized_reads(trace: GpibTrace, address: str, expected: bytes, sizes: list[int]) -> None:
    """The talker's bytes are the expected stream, with interface messages only between reads."""
    sent = trace.sent_by(address)
    data = bytes(b.value for b in sent)
    if data != expected:
        raise AssertionError(f"talker {address} sent {data!r}, expected {expected!r}")
    boundaries = {sum(sizes[:n]) for n in range(1, len(sizes))}
    for position in range(1, len(sent)):
        if sent[position].index != sent[position - 1].index + 1 and position not in boundaries:
            raise AssertionError(f"interface messages interleaved within a read, before byte {position}")
