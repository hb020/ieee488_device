"""Case results and isolated-bench resources shared by raw-RPC tests 23–26."""

import json
import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from evidence_files import describe
from gateway_gpib_decode import GpibTrace, decode
from gateway_logic_analyzer import IncompleteCapture, LogicAnalyzer, Window
from gateway_rawrpc import (
    DEFAULT_TIMEOUT_MS,
    IncompleteTest,
    Link,
    RpcError,
    Vxi11Core,
    Vxi11Error,
)
from gateway_tshark import Capture

BusCheck = Callable[[GpibTrace], None]


class BenchUnsafe(Exception):
    """Bus state is unknown: do not start another live group on this run."""


def require_error(actual: int, expected: int, operation: str) -> None:
    if actual != expected:
        raise AssertionError(
            f"{operation}: expected VXI-11 error {expected}, got {actual}"
        )


@dataclass
class Results:
    passed: int = 0
    failed: int = 0
    incomplete: int = 0


class P1Bench:
    def __init__(
        self,
        core: Vxi11Core,
        host: str,
        interface: str,
        addresses: list[str],
        consoles: dict[str, str],
        evidence_file: str | None = None,
        run_id: str | None = None,
        peer_server: str | None = None,
    ):
        self.core = core
        self.host = host
        self.interface = interface
        self.addresses = addresses
        self.consoles = consoles
        self.peer_server = peer_server
        self.report = Results()
        self.tshark: Capture | None = None
        self.logic: LogicAnalyzer | None = None
        # Consoles recorded by the runner (--fixture-console-log), by address; tests read through them.
        self.console_streams: dict = {}
        self.logger = logging.getLogger("gateway_rawrpc")
        self.decoder: Callable[[Path, float | None], GpibTrace] = decode
        self._window_checks: list[tuple[str, BusCheck]] | None = (
            None  # None outside a capture window
        )
        self._after: list[Callable[[], None]] = []
        self._bus: dict[str, BaseException | None] = {}
        self._evidence_dir = Path(".")
        self._observations = {}
        if evidence_file is not None:
            path = Path(evidence_file)
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or not run_id
                or any(
                    data.get(k) != v
                    for k, v in (
                        ("run_id", run_id),
                        ("host", host),
                        ("interface", interface),
                        ("addresses", addresses),
                    )
                )
            ):
                raise ValueError(
                    "Evidence must match this run ID, host, interface and ordered peer addresses"
                )
            if not isinstance(data.get("observations"), dict):
                raise ValueError("Evidence manifest lacks an observations object")
            self._observations = data["observations"]
            self._evidence_dir = path.parent

    def evidence(
        self, key: str, description: str, *, measured: Callable[[], None] | None = None
    ) -> None:
        """Report an independently reviewed bench observation, never infer it from RPC success."""
        obs = self._observations.get(key)
        if measured is not None:
            try:
                measured()
            except IncompleteTest as exc:
                if obs is None:
                    raise IncompleteTest(f"{key}: {exc}") from exc
                self.logger.info("%s: %s; checking reviewed evidence", key, exc)
            else:
                if obs is None:
                    return
        if obs is None:
            raise IncompleteTest(
                f"{key}: {description}; add a reviewed --gateway-evidence entry with a nonempty capture, "
                "observation and verdict=pass"
            )
        if (
            not isinstance(obs, dict)
            or not isinstance(obs.get("observation"), str)
            or not obs["observation"].strip()
        ):
            raise ValueError(f"{key}: missing review observation")
        if not isinstance(obs.get("capture"), str):
            raise ValueError(f"{key}: missing capture path")  # noqa: TRY004
        capture = self._evidence_dir / obs["capture"]
        if not capture.is_file() or not capture.stat().st_size:
            raise IncompleteTest(
                f"{key}: capture is missing or empty ({capture}); provide a nonempty file named by the "
                "--gateway-evidence entry"
            )
        if obs.get("verdict") == "fail":
            raise AssertionError(f"{key}: {obs['observation']} ({capture})")
        if obs.get("verdict") != "pass":
            raise ValueError(f"{key}: review verdict must be pass or fail")
        self.logger.info(f"REVIEWED {key}: {obs['observation']} ({capture})")

    def bus_check(self, key: str, check: BusCheck) -> None:
        """Run `check` on the decoded GPIB trace once the current case's capture is saved.

        Without a capture window (no --logic-analyzer, or a case with bus=False) there is no result.
        A failing check fails the case that registered it.
        """
        self._bus.pop(key, None)
        if self._window_checks is not None:
            self._window_checks.append((key, check))

    def bus_result(self, key: str, description: str) -> Callable[[], None]:
        """A `measured` callback for evidence(): the outcome of an earlier bus_check."""

        def measured() -> None:
            if key not in self._bus:
                if self.logic is None:
                    reason = "needs a decoded GPIB trace; run with --logic-analyzer and install sigrok-cli"
                else:
                    reason = "no case produced a decoded result for it"
                raise IncompleteTest(
                    f"{reason}; or add a reviewed --gateway-evidence entry: {description}"
                )
            outcome = self._bus[key]
            if isinstance(outcome, IncompleteTest):
                raise IncompleteTest(
                    f"{outcome}; or add a reviewed --gateway-evidence entry: {description}"
                )
            if outcome is not None:
                raise outcome

        return measured

    def partial(
        self, key: str, actual: int, count: Callable[[GpibTrace], int] | None = None
    ) -> None:
        """Compare an RPC's partial byte count with the bytes accepted on the bus.

        `count` reads them from the decoded trace; otherwise a reviewed accepted_bytes entry is needed.
        """
        self.logger.info(f"{key}: RPC returned {actual:d} bytes")
        description = f"count accepted GPIB bytes and set accepted_bytes={actual} in the reviewed entry"
        if count is not None:

            def compare(trace: GpibTrace) -> None:
                observed = count(trace)
                self.logger.info(
                    f"{key}: decoded trace shows {observed:d} accepted bytes"
                )
                if observed != actual:
                    raise AssertionError(
                        f"{key}: trace records {observed} accepted bytes, RPC returned {actual}"
                    )

            self.bus_check(key, compare)

        def resolve() -> None:
            self.evidence(
                key,
                description,
                measured=self.bus_result(key, description) if count else None,
            )
            obs = self._observations.get(key)
            if obs is None:
                return
            observed = obs.get("accepted_bytes")
            if type(observed) is not int or observed < 0:
                raise ValueError(
                    f"{key}: supply the independent capture count in accepted_bytes"
                )
            if observed != actual:
                raise AssertionError(
                    f"{key}: trace records {observed} accepted bytes, RPC returned {actual}"
                )

        if self._window_checks is not None:
            self._after.append(resolve)
        else:
            resolve()

    def _decoded_checks(
        self, window: Window, checks: list[tuple[str, BusCheck]]
    ) -> None:
        if not checks:
            return
        try:
            trace = self.decoder(window.path, window.samplerate)
        except IncompleteTest as exc:
            self.logger.info(f"GPIB decode: {exc}")
            self._bus.update((key, exc) for key, _ in checks)
            return
        failure = None
        incomplete_capture = None
        for key, check in checks:
            try:
                check(trace)
            except (AssertionError, IncompleteTest) as exc:
                self._bus[key] = exc
                if isinstance(exc, AssertionError):
                    failure = failure or exc
                elif isinstance(exc, IncompleteCapture):
                    incomplete_capture = exc
                else:
                    self.logger.info(f"{key}: {exc}")
            else:
                self._bus[key] = None
                self.logger.info(f"DECODED {key}: confirmed by {window.path}")
        if failure is not None:
            raise failure
        if incomplete_capture is not None:
            raise incomplete_capture

    def _unchecked(self, keys: Iterable[str], reason: str) -> None:
        """Record why trace checks got no decoded result, for the evidence cases that read them."""
        for key in keys:
            self._bus.setdefault(key, IncompleteTest(reason))

    def _evidence_note(self, window: Window | None) -> str:
        """Where to look for the evidence of a failed or incomplete case."""
        text = describe(
            network=getattr(self.tshark, "path", None),
            traces=[window.path]
            if window is not None and window.path is not None
            else [],
            consoles={
                a: c.path
                for a, c in self.console_streams.items()
                if getattr(c, "path", None) is not None
            },
        )
        return f" [evidence: {text}]" if text else ""

    def case(
        self,
        name: str,
        check: Callable[[], None],
        *,
        bus: bool = True,
        checks: tuple[str, ...] = (),
    ) -> None:
        """Run one check; with --logic-analyzer, a case that drives the bus gets its own trace window.

        `checks` names the bus checks the case registers once its bus activity is done, so that a case
        stopping earlier leaves its reason, rather than a missing result, for the evidence that reads them.
        A failed or incomplete case names its saved evidence files.
        """
        self._after = []
        for key in checks:
            self._bus.pop(key, None)
        window: Window | None = None
        try:
            if bus and self.logic is not None:
                self._window_checks = []
                try:
                    with self.logic.window(name) as window:
                        check()
                except (IncompleteTest, AssertionError, Vxi11Error) as exc:
                    verdict = (
                        "INCOMPLETE" if isinstance(exc, IncompleteTest) else "FAILED"
                    )
                    self._unchecked(
                        [*checks, *(key for key, _ in self._window_checks)],
                        f"case '{name}' was {verdict} before its trace could be checked: {exc}",
                    )
                    raise
                finally:
                    registered, self._window_checks = self._window_checks, None
                try:
                    self.logic.require(window)
                except IncompleteTest as exc:
                    self._unchecked(
                        [*checks, *(key for key, _ in registered)], str(exc)
                    )
                    raise
                self._decoded_checks(window, registered)
            else:
                check()
            for resolve in self._after:
                resolve()
        except IncompleteTest as exc:
            self.report.incomplete += 1
            self.logger.warning(
                f"INCOMPLETE {name}: {exc}{self._evidence_note(window)}"
            )
        except (AssertionError, Vxi11Error) as exc:
            self.report.failed += 1
            self.logger.error(f"FAIL {name}: {exc}{self._evidence_note(window)}")
        else:
            self.report.passed += 1
            self.logger.info(f"PASS {name}")

    @contextmanager
    def link(
        self,
        resource: str,
        *,
        core: Vxi11Core | None = None,
        lock: bool = False,
        lock_timeout_ms: int = 0,
    ) -> Iterator[Link]:
        owner = self.core if core is None else core
        link = owner.create_link(resource, lock=lock, lock_timeout_ms=lock_timeout_ms)
        try:
            yield link
        finally:
            try:
                error = owner.destroy_link(link.lid)
            except (OSError, RpcError) as exc:
                raise BenchUnsafe(
                    f"Could not confirm release of {resource} link {link.lid}"
                ) from exc
            if error:
                raise BenchUnsafe(
                    f"destroy_link({link.lid}) on {resource}: error {error}"
                )

    def peer(self, address: str):
        return self.link(f"{self.interface},{address}")

    def interface_link(self):
        return self.link(self.interface)

    @contextmanager
    def connection(self) -> Iterator[Vxi11Core]:
        core = Vxi11Core(self.host, DEFAULT_TIMEOUT_MS / 1000)
        try:
            yield core
        finally:
            core.close()
