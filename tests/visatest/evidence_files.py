"""Pointers to the evidence files saved for a failed or incomplete check."""

from collections.abc import Mapping, Sequence
from pathlib import Path

LIST_LIMIT = 3  # Longer trace lists are given as their first and last file.


def describe(
    network: Path | None = None,
    traces: Sequence[Path] = (),
    consoles: Mapping[str, Path] | None = None,
) -> str:
    """Name the saved evidence files, for a log message.

    :param network: The TShark pcapng of the test.
    :param traces: The logic analyzer VCDs, in capture order.
    :param consoles: Each fixture console log, by fixture address.
    :returns: The files as "kind path" items separated by "; ", or "" if there are none.
    """
    parts = []
    if traces:
        if len(traces) <= LIST_LIMIT:
            parts.append(
                f"GPIB trace{'s' if len(traces) > 1 else ''} {', '.join(map(str, traces))}"
            )
        else:
            parts.append(f"{len(traces)} GPIB traces, {traces[0]} to {traces[-1]}")
    if network is not None:
        parts.append(f"network capture {network}")
    parts.extend(
        f"console {address} log {path}" for address, path in (consoles or {}).items()
    )
    return "; ".join(parts)
