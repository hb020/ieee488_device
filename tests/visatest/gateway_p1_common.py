"""Case results and isolated-bench resources shared by raw-RPC tests 23–26."""

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from gateway_logic_analyzer import LogicAnalyzer
from gateway_rawrpc import DEFAULT_TIMEOUT_MS, IncompleteTest, Link, RpcError, Vxi11Core, Vxi11Error
from gateway_tshark import Capture


class BenchUnsafe(Exception):
    """Bus state is unknown: do not start another live group on this run."""


def require_error(actual: int, expected: int, operation: str) -> None:
    if actual != expected:
        raise AssertionError(f"{operation}: expected VXI-11 error {expected}, got {actual}")


@dataclass
class Results:
    passed: int = 0
    failed: int = 0
    incomplete: int = 0


class P1Bench:
    def __init__(
        self, core: Vxi11Core, host: str, interface: str, addresses: list[str], provider: str | None,
        consoles: dict[str, str], evidence_file: str | None = None, run_id: str | None = None,
        peer_server: str | None = None,
    ):
        self.core = core
        self.host = host
        self.interface = interface
        self.addresses = addresses
        self.provider = provider
        self.consoles = consoles
        self.peer_server = peer_server
        self.report = Results()
        self.tshark: Capture | None = None
        self.logic: LogicAnalyzer | None = None
        self.logger = logging.getLogger("gateway_rawrpc")
        self._evidence_dir = Path(".")
        self._observations = {}
        if evidence_file is not None:
            path = Path(evidence_file)
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not run_id or any(data.get(k) != v for k, v in (
                ("run_id", run_id), ("host", host), ("interface", interface), ("addresses", addresses),
            )):
                raise ValueError("Evidence must match this run ID, host, interface and ordered peer addresses")
            if not isinstance(data.get("observations"), dict):
                raise ValueError("Evidence manifest lacks an observations object")
            self._observations = data["observations"]
            self._evidence_dir = path.parent

    def evidence(self, key: str, description: str, *, measured: Callable[[], None] | None = None) -> None:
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
        if not isinstance(obs, dict) or not isinstance(obs.get("observation"), str) or not obs["observation"].strip():
            raise ValueError(f"{key}: missing review observation")
        if not isinstance(obs.get("capture"), str):
            raise ValueError(f"{key}: missing capture path")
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

    def partial(self, key: str, actual: int) -> None:
        self.logger.info(f"{key}: RPC returned {actual:d} bytes")
        self.evidence(key, f"count accepted GPIB bytes and set accepted_bytes={actual} in the reviewed entry")
        observed = self._observations[key].get("accepted_bytes")
        if type(observed) is not int or observed < 0:
            raise ValueError(f"{key}: supply the independent capture count in accepted_bytes")
        if observed != actual:
            raise AssertionError(f"{key}: trace records {observed} accepted bytes, RPC returned {actual}")

    def case(self, name: str, check: Callable[[], None], *, bus: bool = True) -> None:
        """Run one check; with --logic-analyzer, a case that drives the bus gets its own trace window."""
        try:
            if bus and self.logic is not None:
                with self.logic.window(name) as window:
                    check()
                self.logic.require(window)
            else:
                check()
        except IncompleteTest as exc:
            self.report.incomplete += 1
            self.logger.warning(f"INCOMPLETE {name}: {exc}")
        except (AssertionError, Vxi11Error) as exc:
            self.report.failed += 1
            self.logger.error(f"FAIL {name}: {exc}")
        else:
            self.report.passed += 1
            self.logger.info(f"PASS {name}")

    @contextmanager
    def link(self, resource: str, *, core: Vxi11Core | None = None, lock: bool = False,
             lock_timeout_ms: int = 0) -> Iterator[Link]:
        owner = self.core if core is None else core
        link = owner.create_link(resource, lock=lock, lock_timeout_ms=lock_timeout_ms)
        try:
            yield link
        finally:
            try:
                error = owner.destroy_link(link.lid)
            except (OSError, RpcError) as exc:
                raise BenchUnsafe(f"Could not confirm release of {resource} link {link.lid}") from exc
            if error:
                raise BenchUnsafe(f"destroy_link({link.lid}) on {resource}: error {error}")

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
