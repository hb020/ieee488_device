# VXI-11.2 Gateway Raw-RPC Tests

## Goal

Test the P0 and P1 gaps listed in
[`VXI-11_GATEWAY_TRACEABILITY.md`](./VXI-11_GATEWAY_TRACEABILITY.md) for a
GPIB VXI-11.2 gateway. Treat the gateway as the conformance target and assume
a correct PyVISA installation. Keep fixture-subset evidence and physical
bench evidence separate from gateway RPC results.

## P0 group (27)

The [P0 checks](../tests/visatest/gateway_p0.py) use the same
[raw RPC client and fixture helpers](../tests/visatest/gateway_rawrpc.py) as P1.

**Requirements:** VXI-11 §§B.2, B.5, B.6.1–B.6.30 and Annex C; VXI-11.2
RULES B.1–B.5.11; mapped IEEE 488.1 §§2.3–2.6, 2.12–2.13 and IEEE 488.2
§§15–16.

- Use opt-in raw ONC/RPC tests for XDR fields, link identity/capacity,
  resource routing, `device_docmd`, and device/interface-link I/O.
- Check the seven VXI-11.2 Table B.1 commands, specified errors and
  completion responses; verify bytes/counts/END/reason bits with known peers.
- Keep VISA end-to-end tests, but do not count local `GPIB::INTFC` cases as
  gateway evidence.

**Expected outcome:** a reproducible LAN-driven P0 run reports the gateway
behavior and failures without conflating VISA-provider or fixture defects.

**Status:** one live gateway run was captured on 2026-12-21; its local,
git-ignored log is `tests/logs/LANGPIB-WCH_full.txt` (not distributed with
the repository).
Test 27 exercised device- and interface-link I/O, link capacity, the
interface commands and selected parameter/error cases. The overall P0 run
remained incomplete because Pass Control was not tested; it requires a
separate controller. This run is evidence for that bench session, not a
general conformance result. The over-limit write probe is capped at 1 MiB
and reports the run as incomplete if `maxRecvSize + 1` exceeds that limit.

Test 27 checks the exact maximum write and the rejected neighboring size
against the fixture's byte count and hash. It repeats a 64 KiB binary read
with NUL termination enabled and disabled, checks combined count/END and
continues zero-reason replies if the server's reply buffer fills. It exercises
at least 14 live links and checks error 9 if capacity is reached within the
32-link probe. Neither resource exhaustion nor a full reply buffer is claimed
as observed on gateways that do not reach those conditions during the probes.

Both link types check the address returned by the fixture. The suite also
checks secondary-address mismatch where an unused secondary exists, sequential
interface names through the selected bus, the fixture's SRQ transitions,
talker/listener status, IFC status, byte order, and preservation of the bus
address after a rejected change. These are software assertions; the
2026-12-21 run additionally saved logic-analyzer traces for device-link I/O,
interface-link I/O, Send Command/Bus Status, ATN/REN Control and IFC Control.
Those acquisitions do not establish physical line timing or electrical
compliance.

## IEEE-488.1 test device

**Requirements:** IEEE 488.1 §§2.3–2.11 and 2.13 for the declared SH1, AH1,
T/TE, L/LE, SR1, RL1, PP1, DC1 and DT1 subsets; do not claim Controller C.

- Keep the fixture a controlled peer, not a full IEEE 488.2 instrument.
- Provide deterministic binary source/sink stimuli with verifiable count,
  checksum and END behavior for gateway read/write tests.
- Validate the declared device subsets with a GPIB controller and analyzer;
  document any subset restriction if implementation evidence disagrees.

**Expected outcome:** the fixture supports repeatable, byte-exact gateway
transfer tests, and its own IEEE-488.1 profile has separate evidence.

**Status:** binary stimuli are implemented in source and were exercised by
the 2026-12-21 gateway run. That run does not establish conformance of every
declared IEEE-488.1 subset or timing requirement; those remain open for
dedicated validation.

## Physical gateway bench

**Requirements:** IEEE 488.1 §§3.1–3.8 and 6.4; IEEE 488.2 §15.1 E2
drivers; VXI-11.2 RULE B.5 power-on REN and RULE B.2.2 Ethernet/10BASE-T.

- Capture power-on REN/IFC before any LAN or GPIB commands.
- Trace LAN-driven command, ATN/REN, IFC, END/EOI and handshake effects;
  measure the applicable timing and electrical limits at the connector.
- Qualify connector, loading, bus/cable limits and the 10BASE-T interface.

**Expected outcome:** saved traces and measurements establish the physical
requirements that RPC responses cannot prove.

**Status:** a partial gateway bench run was captured on 2026-12-21, with
network and GPIB logic-analyzer captures. It did not capture power-on REN
before commands or measure electrical/timing limits, connector loading or
10BASE-T physical compliance. Those checks remain open and require the
specified scope, analyzer and network equipment.

## P1 groups (23–26)

The four groups implement the P1 chapters of the [traceability inventory](VXI-11_GATEWAY_TRACEABILITY.md).
Only use `--gateway-isolated-bus` on a quiescent, dedicated bus whose
fixtures may be cleared, triggered, delayed and put into remote lockout.
Start with the gateway controller-in-charge; configure unique fixture addresses
and enable verbose consoles. Confirm the idle state and restore control before
restarting a run interrupted by loss of communication. Test 27 also requires
`--gateway-isolated-bus` and runs last under `-T 0` or any mixed selection.
Update older P0 scripts to use `-T 27 --gateway-isolated-bus`.
Non-gateway types skip these five groups.

| Test | Software checks | Additional bench evidence |
|---|---|---|
| 23 — device control | Clearable status on peers, selected versus universal effects, trigger counts and remote/local state observations, including rejected interface operations. | Separate `--fixture-console ADDRESS=PORT` per observed peer; use three peers for the multi-listener negative control. Capture the eight device/interface sequences and RPC completion (`control.{clear,trigger,remote,local}.{device,interface}`). With `HOLDCMD` fixture firmware, each accepted mapping is also timed against held handshakes of its final command byte, which measures RPC completion without a gateway-side capture. |
| 24 — interrupts | TCP channel establishment/teardown/errors, one-way callback framing and exact handles/counts, late enable, overlapping requesters, full serial-poll byte, optional UDP. | Allow return connections from the selected gateway to the client's core-facing IPv4 address. Use two peers for overlapping requests. `interrupt.serial_poll_trace` correlates callback and SRQ edges, serial-poll handshakes and absence of an interface poll; with a decoded trace, the SRQ line is read from the VCD at each poll. The latest 2026-12-21 run passed overlap and physical callback/SRQ correlation with two requesters. Optional UDP returned error 8 (unsupported), which is permitted. |
| 25 — locking and ordering | Lock ownership, release-during-wait and timeout for lock-aware RPCs, nonzero lower bounds, staged I/O, pipelined same-core order, concurrent same-target reads. `--gateway-peer-server HOST` adds reachability/lock checks for a second server serving the same instrument. | `same-target-order`: trace overlapping same-target I/O and serialized handshakes. `partial-timeout-write`: independent byte count. `timeout-disable`: if supported, record the LAN facility, bounded stall/release and recovery; otherwise record the capability determination. No cross-device parallelism requirement. |
| 26 — error and recovery | Invalid-link/unsupported/parameter cases, no-listener write, partial read timeout and active-link abort, queued operations and lock release, fresh-client I/O after both orderly close and client reset. | `partial-timeout-read`, `partial-abort-read`, `partial-abort-write`: count accepted bytes on the trace. `abort-reply-order`: capture at the gateway; receiving two streams on different threads is not evidence of transmit order. `abort-exclusions`: measured by queuing `device_enable_srq`, `device_unlock` and another link's `destroy_link` behind an aborted transfer. `disconnect-channels`: released channel resources/no stale callbacks. `device-io-errors`: measured with the fixture's `OFFBUS`. Use a gated peer where the built-in finite delays cannot stage the required transfer phase. |

### Optional TShark capture

`--tshark INTERFACE DIRECTORY` records a separate pcapng for each selected
raw-RPC test (23–27), starting before its portmapper lookup and stopping after
the core connection closes. Test 27 and LAN VISA tests 1–19 save captures for
review without automated RPC analysis. A `FAIL` or `INCOMPLETE` result names the
capture together with its other evidence files (see the README's
[Evidence files](../README.md#evidence-files)).
Select the capture interface with `tshark -D`; run with normal Wireshark
capture permissions. The suite does not elevate privileges. It creates the
directory if needed, uses unique filenames, and logs their paths. The capture
filter is `host <gateway IPv4 address>`, not a fixed port: core, abort and
reverse callback ports can vary. The files include instrument payloads.

- **23:** Match the measured clear/trigger/remote/local calls and replies
  by TCP endpoints, XID, procedure, link and error. Frame numbers identify
  the LAN half for later GPIB correlation.
- **24:** Identify the rejected interface serial poll and list captured TCP/UDP
  SRQ callbacks and opaque handles. A pcap cannot prove an SRQ edge or the
  absence of a physical serial poll.
- **25:** Check that both same-target reads were outstanding on the wire;
  identify the partial write timeout reply. Neither result proves physical
  serialization or counts handshakes.
- **26:** Identify the partial read timeout and evaluate `disconnect-channels`
  on orderly close and reset, including which peer initiated each FIN/RST.
  With capture enabled, after successful teardown a fresh subscription and
  fixture SRQ exercise the stale-callback check while the old endpoint is
  still reserved. For `abort-reply-order`, both the read and write aborts must
  be identified. Add `--tshark-gateway-side` **only** if this interface is
  observing gateway egress directly (for example a gateway-side tap). An
  ordinary client capture does not establish transmit order across streams.

### Optional GPIB logic-analyzer capture

`--logic-analyzer {manual,auto} DIRECTORY` records the bus side with a DSView logic
analyzer through `dsview-ctl`: one VCD per case of 23–26 and per bus phase
of 27 (other tests get one VCD each, which the suite does not check). A trace that ended before its operations finished leaves the check
`INCOMPLETE`. Installation, wiring, the channel-map override and which checks
need a trace are in the README section
[GPIB bus traces with a logic analyzer](../README.md#gpib-bus-traces-with-a-logic-analyzer).
With [sigrok-cli](../README.md#decoding-traces-with-sigrok-cli) installed,
the suite decodes the VCD of each case that has bus checks, after its capture
is saved: the four partial byte counts and `same-target-order` are then
measured, so their manifest entries are optional. The 23 control sequences
are checked, and together with the fixture's `HOLDCMD` timing they measure the
`control.*` entries. The 24 serial-poll sequence and the SRQ level at each
poll, read from the VCD, measure `interrupt.serial_poll_trace` when two
requesters are present. A decoded mismatch fails the case. Other
VCDs are acquisitions to review and cite in the evidence manifest.

Capture results never substitute for physical evidence. Missing or ambiguous
wire observations cannot pass a check; a matching reviewed manifest can
supplement an inconclusive observation, but cannot override an observed
failure. `abort-exclusions` and `device-io-errors` are measured from RPC
results, with the fixture off the bus for the latter. A safety stop is not downgraded by capture analysis.

`--gateway-evidence FILE --gateway-run-id ID` associates **reviewed external
observations** with a bench run; it does not analyze a capture or turn a mock
into conformance evidence. Use the same host, interface, ordered addresses and a
unique ID for that bench session. Retain the logs and captures identifying each
RPC/link/XID and peer. Missing required evidence yields `INCOMPLETE`; an observed
mismatch yields `FAIL`. A cleanup/transport failure can stop remaining bus tests.
No live gateway results are claimed by the offline suite.

Example manifest shape (each capture must exist and be nonempty; use your actual
observations and counts, never these example values):

```json
{
  "run_id": "bench-A",
  "host": "192.0.2.10",
  "interface": "gpib0",
  "addresses": ["5", "6", "7"],
  "observations": {
    "partial-abort-read": {
      "verdict": "pass", "capture": "bus-and-lan.csv",
      "observation": "Four data handshakes before read cancellation on peer 5",
      "accepted_bytes": 4
    }
  }
}
```

For partial-count cases the observed number (from the manifest, or decoded from
the trace) is compared to the RPC count or payload length; a `pass` label alone is insufficient. Report verified live
results separately from `python3 -m unittest discover -s tests/unit`.

## Outstanding actions

These are the remaining actions from the 2026-12-21 live run recorded in
`tests/logs/LANGPIB-WCH_full.txt`. Tests 19–23 and 25–27 were incomplete for
the reasons below; B.4.9 in test 23 passed. Keep actions open until the stated
evidence is captured and reviewed.

- [ ] **Test 19 — verify Remote/Local effects.** Manually observe and record
  that both fixtures react to the remote and local commands; command
  acceptance alone did not establish the reaction.
- [ ] **Tests 20–22 — provide a dedicated GPIB interface.** Rerun with
  `--protocol-gpib GPIB0::INTFC` set to the dedicated local GPIB controller
  interface. Test 22 also requires an instrument configured with a secondary
  address and that address supplied via `-a primary,secondary`.
- [ ] **Test 23 — complete B.4.8 fixture-effect coverage.** Add one distinct
  addressed fixture and map its console with `--fixture-console`; the current
  run observed effects on both existing fixtures but needs a third peer.
  B.4.9 passed in this run and is no longer an outstanding action.
- [ ] **Test 25 — resolve `timeout-disable`.** Determine whether the gateway
  has a LAN-accessible timeout-disable facility. If present, capture a
  safely bounded stall, release and recovery; otherwise record evidence for
  non-applicability in a reviewed `--gateway-evidence` entry. Exercise the
  cross-server case if a second LAN server serving the same instrument is
  available.
- [ ] **Test 26 — verify abort reply order.** Capture at a gateway-side tap
  and establish that each abort reply precedes the original read/write
  operation's error 23. The client-side capture from the last run cannot
  establish gateway transmit order. The partial timeout/read-abort/write-abort
  byte counts were already confirmed against decoded GPIB traces.
- [ ] **Test 27 — test Pass Control.** Supply a separate controller-capable
  peer using `--gateway-pass-control-address`; verify the Pass Control echo,
  TCT/handoff and safe return of control.
- [ ] **Physical gateway — capture power-on state.** Capture REN (and IFC
  where applicable) at power-on before any LAN or GPIB commands.
- [ ] **Physical gateway — qualify bus electrical behaviour.** Use a scope
  and GPIB analyzer to measure applicable timing/electrical limits, line
  effects, connector loading and the bus/cable setup; retain the measurements.
- [ ] **Physical gateway — qualify Ethernet hardware.** Verify the 10BASE-T
  link and RJ-45/physical interface with suitable network test equipment.
- [ ] **IEEE-488.1 fixture — validate declared subsets.** Use a GPIB
  controller and analyzer to validate the fixture's declared device
  functions and timing; document any subset restriction supported by the
  evidence. Do not claim Controller C.

## Restart sequence

1. Run `python3 -m unittest discover -s tests/unit` and
   `python3 -m compileall -q tests/visatest tests/unit`.
2. Build the fixture firmware with `pio run -e teensy41`; resolve build
   failures before connecting it to the bus.
3. On an isolated bus, run
   `python3 tests/visatest <gateway-ip> --type gateway -a <device-address> -T 27 --gateway-isolated-bus`
   with `--gateway-pass-control-address <peer-address>` when a separate
   controller can safely accept and return control.
4. Capture gateway and fixture results against the requirement references
   above. Keep physical checks open until measurements are recorded.

