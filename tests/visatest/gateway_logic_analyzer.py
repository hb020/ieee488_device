"""Optional, passive GPIB bus capture through a DSView logic analyzer (dsview-ctl)."""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from gateway_gpib_decode import sigrok_cli
from gateway_rawrpc import IncompleteTest

# Analyzer channel (not connector pin) for each IEEE-488 signal, as wired on the reference bench.
SIGNALS = (
    "ATN",
    "SRQ",
    "IFC",
    "NDAC",
    "NRFD",
    "DAV",
    "EOI",
    "REN",
    "DIO8",
    "DIO7",
    "DIO6",
    "DIO5",
    "DIO4",
    "DIO3",
    "DIO2",
    "DIO1",
)
DEFAULT_CHANNELS = {name: index for index, name in enumerate(SIGNALS)}

# dsview-ctl replies once DSView's session runs; give the hardware time to start sampling.
ARM_DELAY_S = 0.2
CALL_TIMEOUT_S = 30
EXPORT_TIMEOUT_S = 300
_BUNDLED = (
    Path("/Applications/DSView.app/Contents/MacOS/dsview-ctl"),
    Path("/opt/homebrew/opt/dsview/bin/dsview-ctl"),
)

# Settings applied in automatic mode. 20 MHz resolves GPIB handshakes; 60 s covers the longest case.
AUTO_SAMPLERATE_HZ = 20_000_000
AUTO_DURATION_S = 60.0
AUTO_VTH_V = 1.4
START_TIMEOUT_S = 30.0
QUIT_TIMEOUT_S = 15.0
CONTROL_MODES = ("manual", "auto")


class LogicAnalyzerError(Exception):
    """The requested logic-analyzer capture could not be set up, made or saved."""


class IncompleteCapture(IncompleteTest):
    """The saved acquisition does not demonstrably cover the case's bus operations."""


class DSViewUnreachable(LogicAnalyzerError):
    """dsview-ctl could not reach a DSView control server (exit code 3)."""


def load_channel_map(path: str | None) -> dict[str, int]:
    """Return the signal-to-channel map: the reference wiring, or a complete JSON override."""
    if path is None:
        return dict(DEFAULT_CHANNELS)

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        keys = [key for key, _ in pairs]
        duplicate = sorted({key for key in keys if keys.count(key) > 1})
        if duplicate:
            raise ValueError(f"duplicate signal(s) {', '.join(duplicate)}")
        return dict(pairs)

    try:
        data = json.loads(
            Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique
        )
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read channel map {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(  # noqa: TRY004
            f"channel map {path} must be a JSON object of signal name to channel number"
        )
    missing = [name for name in SIGNALS if name not in data]
    unknown = sorted(set(data) - set(SIGNALS))
    if missing or unknown:
        raise ValueError(
            f"channel map {path} must name exactly the 16 signals {', '.join(SIGNALS)}"
            + (f"; missing {', '.join(missing)}" if missing else "")
            + (f"; unknown {', '.join(unknown)}" if unknown else "")
        )
    for name, channel in data.items():
        if type(channel) is not int or channel < 0:
            raise ValueError(
                f"channel map {path}: {name} needs a nonnegative integer channel, got {channel!r}"
            )
    channels = list(data.values())
    if len(set(channels)) != len(channels):
        shared = sorted({c for c in channels if channels.count(c) > 1})
        raise ValueError(
            f"channel map {path}: channel(s) {shared} assigned to more than one signal"
        )
    return {name: data[name] for name in SIGNALS}


@dataclass
class Window:
    """One acquisition around a bounded set of bus operations."""

    label: str
    path: Path | None = None
    complete: bool = False
    reason: str = ""
    samplerate: float | None = None


def _ctl_executable() -> str:
    found = shutil.which("dsview-ctl")
    if found:
        return found
    for candidate in _BUNDLED:
        if os.access(candidate, os.X_OK):
            return str(candidate)
    raise LogicAnalyzerError(
        "dsview-ctl not found; install DSView from https://github.com/mrehkopf/DSView "
        "or put dsview-ctl on PATH"
    )


def _dsview_executable(ctl: str) -> str:
    sibling = Path(ctl).resolve().with_name("DSView")
    candidates = [
        sibling,
        *(Path(p) for p in (shutil.which("DSView"),) if p),
        *(path.with_name("DSView") for path in _BUNDLED),
    ]
    for candidate in candidates:
        if os.access(candidate, os.X_OK):
            return str(candidate)
    raise LogicAnalyzerError(
        "DSView not found next to dsview-ctl or on PATH; install DSView from "
        "https://github.com/mrehkopf/DSView"
    )


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:60] or "window"


class LogicAnalyzer:
    """Captures through DSView's control interface.

    In manual mode the operator starts DSView, selects and sets up the analyzer, and quits it.
    In automatic mode the suite starts a headless DSView if none is running, selects the
    analyzer, applies the capture settings, and quits DSView afterwards if it started it.
    """

    def __init__(
        self,
        directory: Path,
        channels: dict[str, int],
        *,
        socket: str | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        executable: str | None = None,
        arm_delay: float = ARM_DELAY_S,
        control: str = "manual",
        launcher: Callable[..., subprocess.Popen] = subprocess.Popen,
        dsview: str | None = None,
        poll_interval: float = 0.5,
    ):
        if control not in CONTROL_MODES:
            raise ValueError(
                f"logic analyzer control must be one of {', '.join(CONTROL_MODES)}, not {control!r}"
            )
        self.directory = directory
        self.channels = channels
        self.socket = socket
        self._run = runner
        self.exe = executable or _ctl_executable()
        self.arm_delay = arm_delay
        self.control = control
        self._launch = launcher
        self._dsview = dsview
        self._poll_interval = poll_interval
        self.process: subprocess.Popen | None = None
        self.group = 0
        self.windows: list[Window] = []
        self.logger = logging.getLogger(__name__)

    def call(
        self, method: str, params: dict | None = None, timeout: float = CALL_TIMEOUT_S
    ) -> dict:
        args = [self.exe, "--compact"]
        if self.socket:
            args += ["--socket", self.socket]
        args += ["call", method, json.dumps(params or {})]
        try:
            result = self._run(args, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LogicAnalyzerError(f"dsview-ctl {method}: {exc}") from exc
        if result.returncode:
            try:
                message = json.loads(result.stderr).get(
                    "message", result.stderr.strip()
                )
            except (ValueError, AttributeError):
                message = result.stderr.strip()
            hint = (
                "; start DSView with --control or --headless"
                if result.returncode == 3
                else ""
            )
            error = DSViewUnreachable if result.returncode == 3 else LogicAnalyzerError
            raise error(
                f"dsview-ctl {method} (exit {result.returncode}): {message}{hint}"
            )
        try:
            reply = json.loads(result.stdout)
        except ValueError as exc:
            raise LogicAnalyzerError(
                f"dsview-ctl {method}: invalid JSON reply: {exc}"
            ) from exc
        if not isinstance(reply, dict):
            raise LogicAnalyzerError(f"dsview-ctl {method}: unexpected reply {reply!r}")
        return reply

    def preflight(self) -> None:
        """Check DSView before any test traffic, then enable and label the mapped channels.

        In automatic mode, first start DSView if needed, select the analyzer and apply the capture settings.
        """
        if self.control == "auto":
            self._start()
            self._select_analyzer()
            self._configure()
        info = self.call("server.info")
        device = info.get("device") or {}
        if device.get("type") != "hardware":
            raise LogicAnalyzerError(
                f"DSView's current device is {device.get('name') or 'none'} "
                f"({device.get('type') or 'no device'}); select the connected analyzer first"
            )
        if device.get("mode") != "logic":
            raise LogicAnalyzerError(
                f"{device.get('name')} is in {device.get('mode')} mode; select logic analyzer mode"
            )
        if info.get("state") != "idle":
            raise LogicAnalyzerError(
                f"DSView is {info.get('state')}; let the current capture or export finish first"
            )
        listing = self.call("channel.list")
        available = {channel.get("index") for channel in listing.get("channels", [])}
        absent = {name: ch for name, ch in self.channels.items() if ch not in available}
        if absent:
            raise LogicAnalyzerError(f"{device.get('name')} has no channel(s) {absent}")
        limit = listing.get("max_enabled")
        if listing.get("read_only") or (
            isinstance(limit, int) and limit < len(self.channels)
        ):
            raise LogicAnalyzerError(
                f"{device.get('name')} cannot enable {len(self.channels)} channels in its "
                f"current channel mode (max {limit}); choose a 16-channel mode"
            )
        self.call("channel.set", {"enabled": sorted(self.channels.values())})
        for name, channel in self.channels.items():
            self.call("channel.set", {"index": channel, "name": name})
        settings = self.call("config.get").get("values", {})
        self.directory.mkdir(parents=True, exist_ok=True)
        self.logger.info(
            "Logic analyzer %s: channels %s; settings %s; saving to %s",
            device.get("name"),
            ", ".join(f"{ch}={name}" for name, ch in self.channels.items()),
            {
                k: settings[k]
                for k in (
                    "operation_mode",
                    "channel_mode",
                    "samplerate",
                    "duration",
                    "vth",
                    "threshold",
                    "stop_option",
                )
                if k in settings
            },
            self.directory,
        )
        decoder = sigrok_cli()
        if decoder:
            self.logger.info("Logic analyzer: decoding GPIB traces with %s", decoder)
        else:
            self.logger.warning(
                "Logic analyzer: sigrok-cli not found; checks that need a decoded GPIB trace "
                "stay INCOMPLETE (see README)"
            )

    def _start(self) -> None:
        """Use a DSView that already serves the socket, or start a headless one."""
        try:
            info = self.call("server.info")
        except DSViewUnreachable:
            pass
        else:
            self.logger.info(
                "Logic analyzer: using the DSView already running (pid %s); it stays running afterwards",
                info.get("pid"),
            )
            return
        args = [self._dsview or _dsview_executable(self.exe), "--headless"]
        if self.socket:
            args.append(f"--control={self.socket}")
        try:
            self.process = self._launch(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise LogicAnalyzerError(f"cannot start DSView: {exc}") from exc
        deadline = time.monotonic() + START_TIMEOUT_S
        while True:
            status = self.process.poll()
            if status is not None:
                self.process = None
                raise LogicAnalyzerError(
                    f"DSView exited with status {status} while starting"
                    + (
                        "; another DSView serves the control socket"
                        if status == 2
                        else ""
                    )
                )
            try:
                info = self.call("server.info")
                break
            except DSViewUnreachable:
                if time.monotonic() >= deadline:
                    raise LogicAnalyzerError(
                        f"DSView did not open its control socket within {START_TIMEOUT_S:g} s"
                    )
                time.sleep(self._poll_interval)
        self.logger.info(
            "Logic analyzer: started headless DSView (pid %s)",
            info.get("pid", self.process.pid),
        )

    def _select_analyzer(self) -> None:
        """Make the first connected analyzer the current device; DSView may need a moment to find it."""
        if (self.call("server.info").get("device") or {}).get("type") == "hardware":
            return
        tried: set[tuple] = set()
        deadline = time.monotonic() + START_TIMEOUT_S
        while True:
            for entry in self.call("device.list").get("devices", []):
                key = (entry.get("name"), entry.get("unique_id"))
                if entry.get("active") or key in tried:
                    continue
                tried.add(key)
                device = (
                    self.call("device.select", {"index": entry.get("index")}).get(
                        "device"
                    )
                    or {}
                )
                if device.get("type") == "hardware":
                    self.logger.info("Logic analyzer: selected %s", device.get("name"))
                    return
            if time.monotonic() >= deadline:
                raise LogicAnalyzerError(
                    "no logic analyzer found in DSView; connect it and check USB access"
                )
            time.sleep(self._poll_interval)

    def _options(self) -> dict[str, dict]:
        return {
            o.get("key"): o
            for o in self.call("config.list").get("options", [])
            if not o.get("read_only")
        }

    @staticmethod
    def _choice(option: dict | None, wanted: str) -> str | None:
        for choice in (option or {}).get("choices", []):
            if isinstance(choice, str) and choice.casefold() == wanted.casefold():
                return choice
        return None

    def _enough_channels(self) -> bool:
        listing = self.call("channel.list")
        available = {channel.get("index") for channel in listing.get("channels", [])}
        limit = listing.get("max_enabled")
        return (
            set(self.channels.values()) <= available
            and not listing.get("read_only")
            and (not isinstance(limit, int) or limit >= len(self.channels))
        )

    def _configure(self) -> None:
        """Apply the automatic-mode settings: stream mode, 16 channels, 20 MHz, 60 s, TTL threshold."""
        options = self._options()
        stream = self._choice(options.get("operation_mode"), "Stream Mode")
        if stream:
            self.call("config.set", {"operation_mode": stream})
        elif "operation_mode" in options:
            self.logger.warning(
                "Logic analyzer: no stream mode; the buffer limits how long a capture can be"
            )
        if not self._enough_channels():
            for mode in options.get("channel_mode", {}).get("choices", []):
                self.call("config.set", {"channel_mode": mode})
                if self._enough_channels():
                    break
            else:
                raise LogicAnalyzerError(
                    f"no channel mode of this analyzer enables channels "
                    f"{sorted(self.channels.values())}"
                )
        options = self._options()
        settings: dict[str, object] = {}
        keep = self._choice(options.get("stop_option"), "Upload captured data")
        if keep:
            settings["stop_option"] = keep
        level = self._choice(options.get("threshold"), "5.0V Level")
        if "vth" in options:
            settings["vth"] = AUTO_VTH_V
        elif level:
            settings["threshold"] = level
        else:
            self.logger.warning(
                "Logic analyzer: no threshold setting; check that it suits 5 V TTL"
            )
        rates = sorted(
            r
            for r in options.get("samplerate", {}).get("choices", [])
            if isinstance(r, (int, float))
        )
        if rates:
            settings["samplerate"] = max(
                (r for r in rates if r <= AUTO_SAMPLERATE_HZ), default=rates[0]
            )
        if settings:
            self.call("config.set", settings)
        duration = self._options().get("duration", {})
        rle = set(duration.get("rle_choices", []))
        durations = sorted(
            d
            for d in duration.get("choices", [])
            if isinstance(d, (int, float)) and d not in rle
        )
        if durations:
            chosen = min(
                (d for d in durations if d >= AUTO_DURATION_S), default=durations[-1]
            )
            if chosen < AUTO_DURATION_S:
                self.logger.warning(
                    "Logic analyzer: longest capture is %g s; long cases may be INCOMPLETE",
                    chosen,
                )
            self.call("config.set", {"duration": chosen})

    def close(self) -> None:
        """Quit the DSView this analyzer started, if any; a DSView found running is left alone."""
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        try:
            self.call("server.quit")
        except LogicAnalyzerError as exc:
            self.logger.warning("Logic analyzer: %s", exc)
        try:
            process.wait(timeout=QUIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.logger.warning(
                "Logic analyzer: DSView (pid %s) did not quit; terminating it",
                process.pid,
            )
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.logger.info("Logic analyzer: DSView stopped")

    @contextmanager
    def window(self, label: str) -> Iterator[Window]:
        """Capture from before the enclosed bus operations until after them, then export one VCD."""
        record = Window(label)
        self.windows.append(record)
        status = self.call("capture.start", {"instant": True, "wait": False})
        if status.get("state") != "running":
            raise LogicAnalyzerError(f"{label}: capture did not start: {status}")
        time.sleep(self.arm_delay)
        try:
            yield record
        except BaseException:
            # Save what was captured, but never mask the test's own failure or safety stop.
            try:
                self._finish(record)
            except LogicAnalyzerError as exc:
                self.logger.error("Logic analyzer, %s: %s", label, exc)
            raise
        self._finish(record)

    def _finish(self, record: Window) -> None:
        status = self.call("capture.status")
        ended_early = status.get("state") != "running"
        if not ended_early:
            status = self.call("capture.stop", timeout=EXPORT_TIMEOUT_S)
        samples = int(status.get("samples") or 0)
        record.samplerate = status.get("samplerate")
        if status.get("error"):
            record.reason = f"capture failed: {status['error']}"
        elif not status.get("has_data") or not samples:
            record.reason = "no captured data (check the analyzer's stop option)"
        elif ended_early:
            record.reason = (
                f"capture ended after {status.get('duration')} s, before the operations finished; "
                "increase the capture duration or use stream mode"
            )
        record.complete = not record.reason
        if samples and status.get("has_data"):
            self._export(record)
        state = "" if record.complete else "INCOMPLETE "
        self.logger.info(
            "%sLogic analyzer trace for test %d, %s: %s (%s samples at %s Hz)%s",
            state,
            self.group,
            record.label,
            record.path,
            samples,
            status.get("samplerate"),
            f": {record.reason}" if record.reason else "",
        )

    def _export(self, record: Window) -> None:
        suffix = ".vcd" if not record.reason else "-incomplete.vcd"
        fd, name = tempfile.mkstemp(
            prefix=f"test-{self.group:02d}-{len(self.windows):02d}-{_slug(record.label)}-",
            suffix=suffix,
            dir=self.directory,
        )
        os.close(fd)
        path = Path(name).resolve()
        try:
            exported = self.call(
                "export", {"path": str(path), "format": "vcd"}, timeout=EXPORT_TIMEOUT_S
            )
            if (
                not path.is_file()
                or not path.stat().st_size
                or not exported.get("samples")
            ):
                raise LogicAnalyzerError(f"{record.label}: empty export {path}")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        record.path = path

    @staticmethod
    def require(record: Window) -> None:
        """A requested trace that does not cover its operations leaves the check INCOMPLETE."""
        if not record.complete:
            raise IncompleteCapture(
                f"logic analyzer trace incomplete ({record.path}): {record.reason}"
            )
