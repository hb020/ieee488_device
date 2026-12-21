"""Fixture serial consoles: the firmware's 115200-baud debug output (`DEBUG 1|2`), read with pyserial.

The console is only an observation channel of the firmware fixture, not a device
under test, so it is opened directly with pyserial rather than through the VISA
provider under test: a provider's serial quirks cannot then affect a verdict.
"""

import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from types import TracebackType

import serial
from serial.tools import list_ports
from typing_extensions import Self
from visatest_outcomes import IncompleteTest

BAUD_RATE = 115200
ECHO_WINDOW_S = 1.0  # Upper bound for the logged exchange to arrive; a complete echo returns at once.
# The firmware's per-byte log at DEBUG 1|2 (testdevice.cpp device_rx/device_tx): control
# characters as 0xHH, others quoted, and " END" on the byte sent or received with EOI.
_LOGGED_BYTE = re.compile(r"(RX|TX) (?:0x([0-9A-F]{2})|'(.)')(?: END)?")


def open_console(port: str, timeout: float = 0.2) -> serial.Serial:
    """Open a fixture console.

    :param port: A serial device (/dev/cu.usbmodem1234, COM3) or a pyserial URL (socket://host:port).
    :param timeout: The read timeout in seconds.
    :returns: The open port.
    :raises serial.SerialException: (an OSError) if the port cannot be opened.
    :raises ValueError: if a setting or URL is invalid.
    """
    return serial.serial_for_url(port, baudrate=BAUD_RATE, timeout=timeout)


class RecordingConsole:
    """A fixture console read by a background thread, which saves each line with its arrival time.

    It offers the subset of the `serial.Serial` reading interface the tests use (`in_waiting`,
    `read`, `readline`, `reset_input_buffer` and `timeout`), served from what the thread
    received. Being the port's only reader in this process, it keeps `verify_echo` valid, while
    the log keeps every line, including those a test discards or never reads.
    """

    POLL_S = 0.05  # Port read timeout of the background thread; bounds close() latency.

    def __init__(
        self,
        port: str,
        log: Path | None = None,
        timeout: float | None = 0.2,
        opener: Callable[..., serial.Serial] = serial.serial_for_url,
    ):
        """Open the port and start recording.

        :param port: A serial device or pyserial URL, as for `open_console`.
        :param log: The file for the timestamped lines, or None to keep no log.
        :param timeout: The read timeout in seconds for `read` and `readline`; None waits indefinitely.
        :param opener: Opens the port; replaceable for unit tests.
        :raises OSError: (including serial.SerialException) if the port or log cannot be opened.
        :raises ValueError: if a setting or URL is invalid.
        """
        self.port, self.path, self.timeout = port, log, timeout
        self._serial = opener(port, baudrate=BAUD_RATE, timeout=self.POLL_S)
        try:
            self._log = log.open("w", encoding="utf-8") if log is not None else None
        except OSError:
            self._serial.close()
            raise
        self._buffer = bytearray()
        self._line = bytearray()
        self._error: OSError | None = None
        self._ready = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._pump, name=f"console {port}", daemon=True
        )
        self._thread.start()

    def _pump(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._serial.read(max(1, self._serial.in_waiting))
            except OSError as exc:
                with self._ready:
                    self._error = exc
                    self._ready.notify_all()
                self._write(f"console read failed: {exc}")
                return
            if data:
                self._record(data)
                with self._ready:
                    self._buffer.extend(data)
                    self._ready.notify_all()

    def _record(self, data: bytes) -> None:
        self._line.extend(data)
        *lines, rest = self._line.split(b"\n")
        self._line = bytearray(rest)
        for line in lines:
            # latin-1 keeps every byte value, as verify_echo reads it.
            self._write(line.rstrip(b"\r").decode("latin-1"))

    def _write(self, text: str) -> None:
        if self._log is not None:
            # The suite's log format, so that lines can be matched with the run log by time.
            now = datetime.now()
            self._log.write(
                f"{now:%Y-%m-%d %H:%M:%S},{now.microsecond // 1000:03d} {text}\n"
            )
            self._log.flush()

    def _wait(self, ready: Callable[[], bool]) -> None:
        deadline = None if self.timeout is None else time.monotonic() + self.timeout
        with self._ready:
            while not ready() and self._error is None:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return
                self._ready.wait(remaining)

    def _take(self, size: int) -> bytes:
        with self._ready:
            if not self._buffer and self._error is not None:
                raise self._error
            data = bytes(self._buffer[:size])
            del self._buffer[:size]
            return data

    @property
    def in_waiting(self) -> int:
        """The number of received bytes not yet read.

        :raises OSError: once the port failed and every byte received before has been read.
        """
        with self._ready:
            if not self._buffer and self._error is not None:
                raise self._error
            return len(self._buffer)

    def read(self, size: int = 1) -> bytes:
        """Read up to `size` bytes, waiting at most `timeout` for all of them."""
        self._wait(lambda: len(self._buffer) >= size)
        return self._take(size)

    def readline(self) -> bytes:
        """Read up to and including a newline, or what arrived within `timeout`."""
        self._wait(lambda: b"\n" in self._buffer)
        with self._ready:
            end = self._buffer.find(b"\n") + 1
        return self._take(end or len(self._buffer))

    def reset_input_buffer(self) -> None:
        """Discard the received bytes not yet read; the log keeps them."""
        with self._ready:
            self._buffer.clear()

    def close(self) -> None:
        """Stop recording, save a final unterminated line, and close the port and log."""
        if self._stop.is_set():
            return
        self._stop.set()
        self._thread.join()
        try:
            if self._line:
                self._write(self._line.decode("latin-1") + " [no newline]")
        finally:
            try:
                self._serial.close()
            finally:
                if self._log is not None:
                    self._log.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()


# Either kind of console the tests read from.
Console = serial.Serial | RecordingConsole


def available_ports() -> str:
    """List the host's serial devices, for error messages."""
    return ", ".join(sorted(p.device for p in list_ports.comports())) or "none"


def check_consoles(
    consoles: dict[str, str], opener: Callable[[str], serial.Serial] = open_console
) -> None:
    """Check, before any test runs, that each fixture console can be opened, and close it again.

    :param consoles: The ADDRESS to PORT mapping from --fixture-console.
    :param opener: Opens one port; replaceable for unit tests.
    :raises ValueError: naming the first console that cannot be opened, and the serial ports found.
    """
    for address, port in consoles.items():
        try:
            opener(port).close()
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"--fixture-console {address}={port}: cannot open the console ({exc}); "
                f"serial ports found: {available_ports()}"
            ) from exc


def record_consoles(
    consoles: dict[str, str],
    directory: Path,
    number: int,
    stack: ExitStack,
    recorder: Callable[[str, Path], RecordingConsole] = RecordingConsole,
) -> dict[str, RecordingConsole]:
    """Record each fixture console during one test, to `DIRECTORY/test-NN-console-<address>-<random>.log`.

    A console that cannot be opened is reported and left unrecorded: the run goes on, and a test
    that needs the console then opens it itself and reports why it is unavailable.

    :param consoles: The ADDRESS to PORT mapping from --fixture-console.
    :param directory: The --fixture-console-log directory.
    :param number: The test number, for the file names.
    :param stack: Closes the recorders at the end of the test.
    :param recorder: Opens one recorder; replaceable for unit tests.
    :returns: The open recorders, by address.
    """
    logger = logging.getLogger(__name__)
    directory.mkdir(parents=True, exist_ok=True)
    streams = {}
    for address, port in consoles.items():
        fd, name = tempfile.mkstemp(
            prefix=f"test-{number:02d}-console-{address.replace(',', '-')}-",
            suffix=".log",
            dir=directory,
        )
        os.close(fd)
        path = Path(name).resolve()
        try:
            streams[address] = stack.enter_context(recorder(port, path))
        except (OSError, ValueError) as exc:  # including serial.SerialException
            path.unlink(missing_ok=True)
            logger.warning(
                "Fixture console %s=%s: cannot record it (%s)", address, port, exc
            )
        else:
            logger.info("Recording fixture console %s=%s: %s", address, port, path)
    return streams


def verify_echo(
    console: Console,
    address: str,
    port: str,
    received: bytes,
    transmitted: bytes,
    window: float = ECHO_WINDOW_S,
) -> None:
    """Check that a verbose console (`DEBUG 2`) logged a GPIB exchange with its fixture.

    Call it after clearing the console input and completing the exchange over GPIB.
    The fixture's `*IDN?` reply includes its address, so a complete `TX` echo proves
    that `port` is this fixture's console. A program that also reads the port (such
    as a serial monitor) takes some or all of the lines, which this check detects.

    :param console: The open console.
    :param address: The fixture's bus address, for messages.
    :param port: The console's port, for messages.
    :param received: The bytes the fixture received (logged as `RX`).
    :param transmitted: The bytes the fixture sent (logged as `TX`).
    :param window: The maximum time in seconds to wait for the log lines.
    :raises IncompleteTest: if the console did not log both byte sequences in full.
    """
    logged = {"RX": bytearray(), "TX": bytearray()}
    pending = b""
    deadline = time.monotonic() + window
    try:
        while True:
            n = console.in_waiting
            if n:
                *lines, pending = (pending + console.read(n)).split(b"\n")
                for line in lines:
                    # latin-1 maps each logged character back to its byte value.
                    match = _LOGGED_BYTE.fullmatch(line.rstrip(b"\r").decode("latin-1"))
                    if match:
                        direction, code, char = match.groups()
                        logged[direction].append(int(code, 16) if code else ord(char))
            if received in logged["RX"] and transmitted in logged["TX"]:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 0.01))
    except OSError as exc:  # including serial.SerialException
        raise IncompleteTest(
            f"console {address}={port} could not be read ({exc}); check the port, cable and access"
        ) from exc
    raise IncompleteTest(
        f"console {address}={port} did not log the exchange with fixture {address}: expected RX {received!r} and "
        f"TX {transmitted!r}, logged RX {bytes(logged['RX'][-64:])!r} and TX {bytes(logged['TX'][-64:])!r}; "
        "check that the port is this fixture's console and that no other program (such as a serial monitor) "
        "is reading it"
    )
