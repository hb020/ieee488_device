"""Decode exported GPIB traces with sigrok-cli's ieee488 protocol decoder."""

import itertools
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
_CHANNELS = {
    **{f"dio{n}": f"DIO{n}" for n in range(1, 9)},
    "eoi": "EOI",
    "dav": "DAV",
    "nrfd": "NRFD",
    "ndac": "NDAC",
    "ifc": "IFC",
    "srq": "SRQ",
    "atn": "ATN",
    "ren": "REN",
}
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
    """One completed DAV handshake; ATN marks an interface message, EOI the end of a message.

    `start` and `end` are the decoder samples at which DAV was asserted and released.
    """

    start: int
    value: int
    atn: bool
    eoi: bool
    end: int = -1


@dataclass(frozen=True)
class Poll:
    """A serial poll status byte, with the SRQ line at the poll's last ATN byte and after the status byte."""

    talker: Address | None
    status: int
    srq_before: bool
    srq_after: bool


@dataclass(frozen=True)
class DataByte:
    value: int
    eoi: bool
    talker: Address | None
    listeners: frozenset[Address]
    poll: bool  # status byte of a serial poll
    index: (
        int  # position among all bus bytes; a gap means interface messages came between
    )


class GpibTrace:
    """Bus bytes of one capture, with the talker and listeners each data byte was sent under."""

    def __init__(
        self,
        path: Path,
        raw: list[BusByte],
        *,
        ticks_per_sample: float = 1,
        levels: dict[str, list[tuple[int, int]]] | None = None,
    ):
        self.path = path
        self.raw = raw
        self.ticks_per_sample = (
            ticks_per_sample  # VCD timescale ticks per decoder sample
        )
        self._levels = levels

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
        return [
            DataByte(b.value, b.eoi, talker, listeners, polling, i)
            for i, (b, (talker, listeners, polling)) in enumerate(
                zip(self.raw, self._states)
            )
            if not b.atn
        ]

    def commands(self) -> list[tuple[int, frozenset[Address]]]:
        """Each interface message (ATN byte), with the listeners in effect after it."""
        return [
            (b.value & 0x7F, listeners)
            for b, (_, listeners, _) in zip(self.raw, self._states)
            if b.atn
        ]

    def sent_to(self, address: str) -> list[DataByte]:
        target = parse_address(address)
        return [b for b in self.data if not b.poll and target in b.listeners]

    def sent_by(self, address: str) -> list[DataByte]:
        target = parse_address(address)
        return [b for b in self.data if not b.poll and b.talker == target]

    def polls(self) -> list[tuple[Address | None, int]]:
        return [(b.talker, b.value) for b in self.data if b.poll]

    def levels(self, signal: str) -> list[tuple[int, int]]:
        """(tick, level) changes of one VCD signal, which sigrok's decoder doesn't annotate."""
        if self._levels is None:
            self._levels = read_levels(
                self.path, set(_CHANNELS.values()) - {f"DIO{n}" for n in range(1, 9)}
            )
        if signal not in self._levels or not self._levels[signal]:
            raise IncompleteTest(
                f"{self.path} has no {signal} signal; check the analyzer channel map"
            )
        return self._levels[signal]

    def asserted(self, signal: str, sample: int) -> bool:
        """Whether an active-low bus line was asserted at a decoder sample."""
        changes = self.levels(signal)
        i = (
            bisect_right([tick for tick, _ in changes], sample * self.ticks_per_sample)
            - 1
        )
        return i >= 0 and changes[i][1] == 0

    def assertions(self, signal: str) -> int:
        """Number of times an active-low line went from released to asserted."""
        changes = self.levels(signal)
        return sum(
            1
            for (_, before), (_, after) in itertools.pairwise(changes)
            if before and not after
        )

    def srq_polls(self) -> list[Poll]:
        """Serial polls with the SRQ line before (at the last ATN byte) and after (at DAV release) each status byte.

        A requester holds SRQ until it is polled, and releases it when it becomes the serial-poll talker.
        """
        polls = []
        for byte in self.data:
            if not byte.poll:
                continue
            command = next(
                b for b in reversed(self.raw[: byte.index]) if b.atn
            )  # SPE or the talk address
            status = self.raw[byte.index]
            polls.append(
                Poll(
                    byte.talker,
                    byte.value,
                    self.asserted("SRQ", command.start),
                    self.asserted(
                        "SRQ", status.end if status.end >= 0 else status.start
                    ),
                )
            )
        return polls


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


def read_levels(path: Path, signals: set[str]) -> dict[str, list[tuple[int, int]]]:
    """(tick, level) changes of the named scalar signals of a VCD, 'x' and 'z' read as released (1)."""
    ids: dict[str, str] = {}
    levels: dict[str, list[tuple[int, int]]] = {}
    time = 0
    try:
        with path.open("r", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("$var"):
                    parts = line.split()
                    if len(parts) >= 5 and parts[4] in signals:
                        ids[parts[3]] = parts[4]
                        levels[parts[4]] = []
                    continue
                for token in line.split():
                    if token[0] == "#":
                        time = int(token[1:])
                    elif token[0] in "01xXzZ" and token[1:] in ids:
                        changes = levels[ids[token[1:]]]
                        level = 0 if token[0] == "0" else 1
                        if not changes or changes[-1][1] != level:
                            changes.append((time, level))
    except (OSError, ValueError) as exc:
        raise IncompleteTest(f"cannot read line levels from {path}: {exc}") from exc
    return levels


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
            raws.append((start, int(raw[2], 16), bool(raw[1]), end))
    eois.sort()
    starts = [s for s, _ in eois]

    def with_eoi(sample: int) -> bool:
        i = bisect_right(starts, sample)
        return i > 0 and eois[i - 1][1] >= sample

    return [
        BusByte(start, value, atn, with_eoi(start), end)
        for start, value, atn, end in sorted(raws, key=lambda r: r[0])
    ]


def decode(
    path: Path,
    samplerate: float | None = None,
    *,
    executable: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> GpibTrace:
    """Decode a DSView VCD; a missing tool or unreadable trace leaves dependent checks INCOMPLETE."""
    exe = executable or sigrok_cli()
    if exe is None:
        raise IncompleteTest(
            "sigrok-cli not found; install it to decode GPIB traces (see README)"
        )
    # DSView writes 1 ns timestamps; importing at that rate makes decoding ~50x slower than at the capture rate.
    ticks = _ticks_per_second(path)
    downsample = max(1, int(ticks // samplerate)) if ticks and samplerate else 1
    channels = ":".join(f"{pin}={name}" for pin, name in _CHANNELS.items())
    args = [
        exe,
        "-I",
        f"vcd:downsample={downsample}:skip=0",
        "-i",
        str(path),
        "-P",
        f"ieee488:{channels}",
        "-A",
        "ieee488=raws:eois",
        "--protocol-decoder-samplenum",
    ]
    try:
        result = runner(args, capture_output=True, text=True, timeout=DECODE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise IncompleteTest(f"sigrok-cli could not decode {path}: {exc}") from exc
    if result.returncode:
        raise IncompleteTest(
            f"sigrok-cli could not decode {path}: {result.stderr.strip() or result.returncode}"
        )
    return GpibTrace(path, parse(result.stdout), ticks_per_sample=downsample)


def accepted_write(
    trace: GpibTrace, address: str, payload: bytes, *, lead: bytes = b""
) -> int:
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
    if count < len(payload) and any(b.eoi for b in sent[len(sent) - count :]):
        raise AssertionError(
            f"EOI sent to {address} with an incomplete write of {count}/{len(payload)} bytes"
        )
    return count


def accepted_read(trace: GpibTrace, address: str, expected: bytes) -> int:
    """Number of bytes the talker sent, which must be a prefix of what it was asked to send."""
    data = bytes(b.value for b in trace.sent_by(address))
    if not expected.startswith(data):
        raise AssertionError(
            f"talker {address} sent {data!r}, not a prefix of {expected!r}"
        )
    return len(data)


def serialized_reads(
    trace: GpibTrace, address: str, expected: bytes, sizes: list[int]
) -> None:
    """The talker's bytes are the expected stream, with interface messages only between reads."""
    sent = trace.sent_by(address)
    data = bytes(b.value for b in sent)
    if data != expected:
        raise AssertionError(f"talker {address} sent {data!r}, expected {expected!r}")
    boundaries = {sum(sizes[:n]) for n in range(1, len(sizes))}
    for position in range(1, len(sent)):
        if (
            sent[position].index != sent[position - 1].index + 1
            and position not in boundaries
        ):
            raise AssertionError(
                f"interface messages interleaved within a read, before byte {position}"
            )
