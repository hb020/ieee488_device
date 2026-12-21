# IEEE-488.1, IEEE-488.2 and VXI-11 gateway requirements and test coverage

## Scope and interpretation

This traceability inventory covers IEEE 488.1-1987, IEEE 488.2-1992, and the
VXI-11 documents present in `docs/`: VXI-11 Revision 1.0, VXI-11.1 Revision
1.0, VXI-11.2 Draft 0.3. VXI-11.3 is irrelevant here. 
Clause references below use the
clause/rule identifiers printed in those files, not PDF page numbers.

The conformance target is the VXI-11.2 gateway, not the PyVISA provider or the
attached instrument. Assume a fully correct PyVISA installation and provider.
The requirements inventory retains the other standards' requirements for
traceability, but only assertions that exercise the gateway via its LAN
interface count in the coverage column. The IEEE-488.1 test device in
[`src/`](../src/) is a controlled peer, not the conformance target. The
opt-in tests 20–22 in [`visatest`](../tests/visatest/) use a local
`GPIB::INTFC` and do not count.

Gateway tests can use PyVISA or direct VXI-11 ONC/RPC. A passive GPIB trace,
serial console, or independently controlled bus peer can verify the effects
of a LAN request. If the required action cannot be driven from the LAN
interface (or is not a request-driven check, such as electrical
qualification), the testability column names the separate tool and subject.
VXI-11.2 RULE B.1 incorporates IEEE 488.1 and IEEE 488.2 §15; other
IEEE 488.2 clauses apply to the gateway where a VXI-11.2 mapping invokes
them, or under a separate product claim.

### Coverage labels

The clause tables below record the baseline used to identify the P0/P1 gaps.
For the additions in raw-RPC tests **23–26**, read the [P1 coverage table](#p1-raw-rpc-coverage)
alongside the original coverage column. These labels describe test assertions,
not observed gateway conformance.

| Label | Meaning |
| --- | --- |
| Covered | The suite asserts the gateway behavior with the IEEE-488.1 fixture. |
| Partial | The suite asserts some gateway-visible outcomes with that fixture; the row states what remains. |
| No | A gateway-driven check is possible, but the suite does not assert it with that fixture. |
| N/A | No gateway-driven conformance assertion for this row; see the testability column. |

## Requirements inventory

Requirements are grouped by clause where the standard specifies numerous
state transitions, timing cases, or enumerated technical values. Every
numbered clause and VXI `RULE` identifier in the scoped documents is
represented; semicolon-separated identifiers are separate requirements with
the summarized subject shown. IEEE 488.2 clause 10 lists every defined common
command individually, grouped by its compliance class. Recommendations and
permissions are identified as such rather than upgraded to mandatory
requirements.

### IEEE 488.1-1987

| Where mentioned | Paragraph / rule identification | Requirement or subject | VXI-11.2 gateway can test it? If not, what can? | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- | --- |
| `IEEE_488_1_1987.pdf` | §§1.1–1.5 | Scope, objects, definitions, system/interface assumptions and references. | Context only. | N/A |
| `IEEE_488_1_1987.pdf` | §§2.1–2.2 | Functional partition, interface-function states, message paths/coding, legal transitions and remote-message transfer conventions. | Partly: LAN-driven transitions can be checked with a GPIB trace. Review gateway logic for unobservable internal states. | No: no LAN-driven transition assertions. |
| `IEEE_488_1_1987.pdf` | §2.3, Tables 2–4 (SH1) | Source handshake state machine; DAV assertion/release, data stability while valid, handshake sequencing, T1/t2 behavior and SH1 subset. | Yes for LAN-driven writes; use a controllable listener and a GPIB analyzer/scope for handshake and timing. | Partial: tests 12–13 check payload and delayed writes, not handshake transitions. |
| `IEEE_488_1_1987.pdf` | §2.4, Tables 5–7 (AH1) | Acceptor handshake state machine; NRFD/NDAC readiness/acceptance, legal transitions, and message acceptance. | Yes for LAN-driven reads; use a controllable talker and a GPIB analyzer/scope for handshake and timing. | Partial: tests 11 and 14 check payload and delayed reads, not handshake transitions. |
| `IEEE_488_1_1987.pdf` | §2.5, Tables 8–12 (T/TE) | Talker and extended-talker state machines, address recognition, primary/secondary addressing, serial-poll mode/status, output/end behavior and user-settable address. | Partly: check gateway talker setup and peer selection with LAN requests and a GPIB trace. Use a peer controller for gateway-as-polled-device cases not driven by those requests. | Partial: ordinary writes and end handling are checked; talker state and command sequencing are not. |
| `IEEE_488_1_1987.pdf` | §2.6, Tables 13–17 (L/LE) | Listener and extended-listener state machines, address recognition, receive behavior, unlisten/untalk and field-changeable address. | Partly: check gateway listener setup and peer selection with LAN requests and a GPIB trace. Use a peer controller for listener cases not driven from LAN. | Partial: ordinary reads are checked; listener state and command sequencing are not. |
| `IEEE_488_1_1987.pdf` | §2.7, Tables 18–20 (SR1) | SRQ assertion, service-pending transitions, serial-poll acknowledgement, and stable RQS during repeated status-byte transfers. | Partly: exercise gateway SRQ sensing and serial polls with a controllable requester. Use a GPIB controller for the requester's SR1 conformance. | Partial: tests 6–10 check selected notifications and RQS before/after a poll; no bus-level poll sequencing. |
| `IEEE_488_1_1987.pdf` | §2.8, Tables 21–23 (RL1) | LOCS/LWLS/REMS/RWLS transitions due to REN, LLO, GTL and local return; local controls and lockout semantics. | Partly: drive REN and selected remote/local operations from LAN; observe the peer on its console. Standalone RL1 tests target the peer using a GPIB controller and local controls. | No: test 19 calls REN operations but does not check the resulting state. |
| `IEEE_488_1_1987.pdf` | §2.9, Tables 24–27 (PP) | Parallel-poll enable/configuration, sense, DIO-line assignment, response truth table, unconfigure and timing. | Partly: Send Command can carry PP configuration bytes, but standard VXI-11.2 has no poll-result operation. Use a local PP-capable interface/controller and analyzer for a complete poll. | No: no LAN-driven PP command assertion. |
| `IEEE_488_1_1987.pdf` | §2.10, Tables 28–30 (DC) | Device clear state/behavior for universal DCL and addressed SDC; device function returns to a defined state. | Yes for gateway routing: use `device_clear`, distinguish SDC/DCL on a GPIB trace and check peer side effects. | No: test 18 calls `clear()` but does not check routing or clear effects. |
| `IEEE_488_1_1987.pdf` | §2.11, Tables 31–33 (DT1) | GET triggers an addressed listener; trigger operation sequencing and one-operation-at-a-time behavior. | Yes for gateway routing: use `device_trigger` with a GPIB trace or observable peer action. | No: test 18 does not assert GET delivery to this fixture. |
| `IEEE_488_1_1987.pdf` | §2.12, Tables 34–37 (C) | Controller state machine, controller-in-charge/system-control rules, IFC/REN, command sequences, parallel poll, and control passing. | Partly: drive exposed operations over LAN with a GPIB analyzer and peer controller. Use the gateway's local bus-control interface for capabilities not exposed over LAN. | No: no LAN assertion for interface-link controller operations or control handoff. |
| `IEEE_488_1_1987.pdf` | §2.13, Tables 38–39 | Remote-message coding, signal-line interpretation, all interface-command encodings and state timing. | Partly: decode LAN-driven commands with a GPIB analyzer; use a peer controller for unexposed bus cases. | Partial: tests 2–5 check end behavior, not on-bus coding. |
| `IEEE_488_1_1987.pdf` | §§3.1–3.2 | Electrical scope and logical-to-electrical voltage mapping for high/low states. | No; measure logic levels at the gateway connector. | N/A |
| `IEEE_488_1_1987.pdf` | §3.3, Tables/figures | Open-collector/three-state driver choices, required open-collector lines, parallel-poll DIO driver requirement, voltage/current drive capabilities. | No; electrical load fixture for gateway driver type and drive limits. | N/A |
| `IEEE_488_1_1987.pdf` | §§3.4–3.5 | Receiver thresholds/noise margin; line termination, negative clamp, composite DC loading and capacitance limits. | No; electrical fixture for gateway receivers and loading. | N/A |
| `IEEE_488_1_1987.pdf` | §§3.6–3.7 | Ground/shield, cable conductor resistance, cable construction/capacitance/shield and EMC-related requirements. | No; cable and bonding measurements; EMC bench. | N/A |
| `IEEE_488_1_1987.pdf` | §3.8, Table 39 | Mandatory t1–t10 transition limits (including t2, t4/t5, controller delays, IFC/REN duration and EOI/DAV delays). | Partly: scope the gateway connector during LAN-driven operations; use a bus fixture for other signal transitions. | No: no connector timing assertions. |
| `IEEE_488_1_1987.pdf` | §§4.1–4.5 | Mechanical connector electrical ratings, geometry, contacts, mounting, cable connectors/locking hardware and cable-length characteristics. | No; inspect and measure gateway connector and cable assembly. | N/A |
| `IEEE_488_1_1987.pdf` | §5.1 | System compatibility and minimum signal/interface requirements; no unstandardized interface functions. | No standalone LAN check; inspect gateway interface declarations and bus setup. | N/A |
| `IEEE_488_1_1987.pdf` | §5.2 | Data-rate guidance and conditions for higher-speed operation. | Partly: measure LAN-driven transfer rate under specified bus loads; measure on-bus rate with a GPIB analyzer. | No: large-payload integrity is checked, not the specified data-rate conditions. |
| `IEEE_488_1_1987.pdf` | §5.3 | Busy-function options and remote/local application guidance. | Partly: drive transfers/remote-local from LAN with an observable peer; inspect local controls on the peer separately. | No: no assertion of the specified busy or remote/local behavior. |
| `IEEE_488_1_1987.pdf` | §5.4 | AND/OR wired bus behavior for NRFD/NDAC and SRQ. | No for electrical qualification; measure aggregate lines with multiple GPIB peers. Gateway SRQ notifications are covered under VXI-11.2 B.4.13–B.4.15. | N/A |
| `IEEE_488_1_1987.pdf` | §5.5 | Address-assignment design guidance. | Partly: test gateway selection over LAN; inspect bus address assignments for uniqueness. | Partial: transfers to configured addresses; no explicit target isolation check. |
| `IEEE_488_1_1987.pdf` | §5.6 | Typical interface-function combinations (informative guidance). | No standalone conformance test. | N/A |
| `IEEE_488_1_1987.pdf` | §5.7 | Handshake but ignore unimplemented/inappropriate interface messages and continue normal operation. | Partly: check gateway forwarding with Send Command. Use a peer controller to verify gateway acceptance/ignore behavior when receiving interface messages. | No: no LAN assertion of command forwarding or recovery. |
| `IEEE_488_1_1987.pdf` | §§6.1–6.2 | User compatibility; maximum 15 devices; minimum system composition; multi-controller system-control and powered-off device conditions. | No standalone LAN check; inspect bus population and measure powered-off loading on a populated bus. | N/A |
| `IEEE_488_1_1987.pdf` | §6.3 | Legal/unique primary talk addresses, listen-address rules and legal/unique secondary addresses. | Partly: LAN tests verify gateway address setting and peer selection; inspect assignments for uniqueness. | Partial: selected valid addressed transfers; no address-boundary or misrouting assertions. |
| `IEEE_488_1_1987.pdf` | §6.4 | Total bus cable length and cable distribution restrictions. | No; measure the installed GPIB cable lengths and layout. | N/A |
| `IEEE_488_1_1987.pdf` | §6.5 | Recommended data transfer, serial poll, control pass, parallel poll, forced remote and IFC sequences. | Partly: trace LAN-driven operations; use a local controller interface and analyzer for unexposed operations. | Partial: transfers and serial-poll results, not recommended bus sequences. |
| `IEEE_488_1_1987.pdf` | Annexes A–G (informative) | Illustrative systems, handshake and poll sequences, subset descriptions, message reference and implementation examples; not additional mandatory requirements. | No additional conformance requirement beyond the referenced clauses. | N/A |
| `IEEE_488_1_1987.pdf` | Annexes H–J (informative) | Recommended capability documentation, labels/indicators and interference-reduction practices. | No; review gateway documentation, labels and EMC measurements. | N/A |

### IEEE 488.2-1992

Instrument commands and status semantics are included for traceability. The
gateway must carry the bytes and map bus operations correctly; it need not
implement the attached instrument's parser, status registers, or operation
timing. Gateway controller sequences are listed separately below.

| Where mentioned | Paragraph / rule identification | Requirement or subject | VXI-11.2 gateway can test it? If not, what can? | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- | --- |
| `IEEE-488.2-1992.pdf` | §§1–3 | Scope, objectives, notation, references, definitions, system traffic and functional-layer model. | Context only. | N/A |
| `IEEE-488.2-1992.pdf` | §4.1 | Required device IEEE-488.1 interface subsets. | No; verify the instrument's subset declaration with a GPIB controller. Gateway subsets: see §15.1. | N/A |
| `IEEE-488.2-1992.pdf` | §§4.2–4.3 | Device message exchange and required program/response formats. | No for device conformance; instrument and GPIB protocol tester. Gateway transport: see VXI-11.2 B.4.1–B.4.4. | N/A |
| `IEEE-488.2-1992.pdf` | §§4.4–4.6 | Device status reporting, common commands and synchronization profile. | No for gateway conformance; command/status tests target the instrument. | N/A |
| `IEEE-488.2-1992.pdf` | §4.7; §§13.1–13.6 | Optional automatic configuration: device discovery, identifier uniqueness and paired `*AAD`/`*DLF` support. | No for VXI-11.2 conformance; GPIB controller/line monitor and address-configurable instruments. | N/A |
| `IEEE-488.2-1992.pdf` | §4.8 | Device controller capability is optional; if implemented it requires C4, `*PCB` and the specified control-passing/requesting protocols. | No for the core gateway profile; test a controller-capable instrument with a peer controller and GPIB analyzer. | N/A |
| `IEEE-488.2-1992.pdf` | §4.9 | Required device documentation, including interface subsets, addresses, power-on, message exchange, syntax and commands. | No; instrument documentation review. | N/A |
| `IEEE-488.2-1992.pdf` | §§5.1–5.4 | Device handshake, address, talker and listener requirements. | No for the instrument subset claim; GPIB controller/analyzer and instrument. Gateway behavior: see §15.1. | N/A |
| `IEEE-488.2-1992.pdf` | §§5.5–5.9 | Device SRQ, remote/local, PP, clear and trigger requirements. | No for the instrument subset claim; GPIB controller and observable instrument. Gateway mapping: see VXI-11.2 B.4.5–B.4.17. | N/A |
| `IEEE-488.2-1992.pdf` | §§5.10–5.12 | Device controller, electrical and power-on requirements. | No; peer controller, electrical bench and instrument power cycle. | N/A |
| `IEEE-488.2-1992.pdf` | §6.1 | Device I/O control, parser, execution control, formatter and buffers. | No for gateway conformance; exercise the instrument with a GPIB protocol tester. | N/A |
| `IEEE-488.2-1992.pdf` | §§6.2–6.5 | Device message-exchange states, protocol rules and exception recovery. | No for gateway conformance; drive instrument states/errors with a GPIB protocol tester. | N/A |
| `IEEE-488.2-1992.pdf` | §§7.1–7.7 | Program-message grammar: terminators, separators, headers and data elements. | The gateway can carry syntax vectors but does not parse them; use an instrument command tester for grammar. | N/A |
| `IEEE-488.2-1992.pdf` | §§8.1–8.7 | Response grammar, headers, separators, terminators and data elements. | The gateway can return response bytes but does not format them; use an instrument response tester for grammar. | N/A |
| `IEEE-488.2-1992.pdf` | §§9.1–9.3 | ASCII, binary integer and binary floating-point encodings. | Check byte transparency over LAN, not interpretation; an instrument/controller format tester verifies encoding semantics. | Partial: ASCII byte transparency is checked; binary payload assertions are absent. |
| `IEEE-488.2-1992.pdf` | §§10.1–10.41; Table 10-2 | Common command/query implementation and behavior; see the inventory below. | No for gateway conformance; command/response tests target an IEEE 488.2 instrument. | N/A |
| `IEEE-488.2-1992.pdf` | §§11.1–11.6 | Device status data structures, service-request enables and PP response. | No for device register/PP semantics; instrument, GPIB controller and analyzer. Gateway must relay the serial-poll byte and SRQ separately. | N/A |
| `IEEE-488.2-1992.pdf` | §§12.1–12.8 | Device sequential/overlapped execution, pending flags, synchronization commands and external control. | No for gateway conformance; instrument with observable pending operations and a command/status tester. | N/A |
| `IEEE-488.2-1992.pdf` | §§14.1–14.5 | Controller compliance: IEEE-488.1 functions, sequences, protocols, syntax handling and documentation. | Partly where VXI-11.2 invokes a sequence; use a controller test harness and product documentation for separate claims. | Partial: ordinary I/O and serial-poll outcomes for mapped sequences only. |
| `IEEE-488.2-1992.pdf` | §§15.1–15.3 | Controller subsets, E2 drivers, low-level bus control, END, SRQ level/edge, status bits, no-listener errors and timeout facilities. | Partly via LAN operations and GPIB observation; use a load fixture for E2 and a gateway-local interface for facilities not exposed over LAN. | Partial: addressed transfers, END, SRQ/status and some wait behavior; no low-level interface-link checks. |
| `IEEE-488.2-1992.pdf` | §§16.1–16.2 | Controller control sequences, including those invoked by VXI-11.2. | Yes for mapped sequences using raw RPC and a GPIB analyzer; see the sequence inventory. | Partial: addressed I/O and `read_stb()` outcomes; no sequence trace or interface-link checks. |
| `IEEE-488.2-1992.pdf` | §§17.1–17.8 | RESET and ALLSPOLL are required IEEE 488.2 controller protocols; FINDRQS, PASSCTL, REQUESTCTL, FINDLSTN, SETADD and TESTSYS are optional. | No as native VXI-11.2 operations; use a controller test harness for a separate controller claim. A client can compose some from mapped primitives. | N/A |
| `IEEE-488.2-1992.pdf` | Annexes A–D (informative) | Compound-header examples, synchronization techniques, auto-configuration example and reset guidelines; explanatory guidance, not additional normative clauses. | No additional conformance test beyond the normative clauses. | N/A |

#### IEEE 488.2 common-command inventory (Clause 10)

Compliance is not “all 41 commands mandatory.” Table 10-2 defines required
commands, commands required only when the corresponding IEEE-488.1 capability
is declared, and optional feature groups. For optional groups, implementing
one command may require implementing the entire group and associated syntax
elements. The §6.1.6.1.1 rule requires a Command Error for an unimplemented
common command. These are instrument requirements, so gateway coverage is
N/A for all rows; common command strings can be used as transfer payloads.

| Command(s) | Standard compliance / key condition | IEEE 488.2 clause(s), in command order |
| --- | --- | --- |
| `*IDN?` | Mandatory; identification response format is specified. | §10.14 |
| `*RST`, `*TST?` | Mandatory; reset and self-test semantics/status are specified. | §§10.32, 10.38 |
| `*OPC`, `*OPC?`, `*WAI` | Mandatory synchronization commands. | §§10.18, 10.19, 10.39 |
| `*CLS`, `*ESE`, `*ESE?`, `*ESR?`, `*SRE`, `*SRE?`, `*STB?` | Mandatory status/event commands. | §§10.3, 10.10–10.12, 10.34–10.36 |
| `*TRG` | Mandatory if the device implements DT1. | §10.37 |
| `*IST?`, `*PRE`, `*PRE?` | Mandatory if PP1 is declared. | §§10.15, 10.23, 10.24 |
| `*DDT`, `*DDT?` | Optional trigger-macro group; requires DT1 and specified block-data elements if implemented. | §§10.4–10.5 |
| `*AAD`, `*DLF` | Optional auto-configure pair; if either is implemented, both and their protocols are required. | §§10.1, 10.6 |
| `*DMC`, `*EMC`, `*EMC?`, `*GMC?`, `*LMC?`, `*PMC` | Optional macro group; if any are implemented, all group commands and related syntax elements are required. | §§10.7–10.9, 10.13, 10.16, 10.22 |
| `*RMC` | Extended optional macro command; requires the macro group. | §10.40 |
| `*RCL`, `*SAV` | Optional stored-settings pair; if either is implemented, both are required. | §§10.29, 10.33 |
| `*SDS` | Extended optional stored-settings command; requires the stored-settings commands. | §10.41 |
| `*CAL?`, `*LRN?` | Individually optional internal-operation queries with specified response/state behavior. | §§10.2, 10.17 |
| `*OPT?`, `*PUD`, `*PUD?`, `*RDT`, `*RDT?`, `*PSC`, `*PSC?` | Optional system data and power-on status controls. | §§10.20, 10.27, 10.28, 10.30, 10.31, 10.25, 10.26 |
| `*PCB` | Mandatory for a device with any controller capability other than C0. | §10.21 |

#### IEEE 488.2 controller-sequence inventory

| Sequence / protocol | IEEE 488.2 reference | VXI-11.2 gateway testability | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- |
| SEND COMMAND | §16.2.1 | Interface-link `device_docmd`; verify bus bytes and echo. | Partial: opt-in raw RPC asserts zero-, one- and 128-byte echoes; GPIB byte/order evidence still needs an analyzer. |
| SEND SETUP, SEND DATA BYTES, SEND, RECEIVE SETUP, RECEIVE RESPONSE MESSAGE, RECEIVE | §§16.2.2–16.2.7 | Addressed SEND/RECEIVE include setup; interface-link write/read operate on existing addressing. Trace command order and END. | Partial: opt-in raw RPC checks addressed and interface-link byte transfers, END, and binary payloads; analyzer-level command ordering remains open. |
| SEND IFC | §16.2.8 | Interface-link IFC Control; scope the gateway's IFC pulse. | Partial: raw RPC checks empty successful response; IFC pulse and bus-state effects require a scope/analyzer. |
| DEVICE CLEAR | §16.2.9 | Device/interface-link `device_clear`; observe selected vs. universal clear. | Incomplete in test 23: a clear was observed on the sole peer, but another peer is needed to distinguish SDC from DCL. |
| ENABLE LOCAL CONTROLS, ENABLE REMOTE, SET RWLS, SEND LLO | §§16.2.10–16.2.13 | `device_local` and `device_remote` map selected operations. For lower-level sequences, use REN Control and Send Command with a trace and peer console. | Failed for `device_remote` in the 2026-12-21 run: success reply but no LLO in the trace and no Remote lockout on the fixture. The remaining multi-peer effects need another peer. |
| PASS CONTROL | §16.2.14 | Optional under IEEE 488.2 alone; mandatory mapping via VXI-11.2 Pass Control. Verify with a peer controller. | Incomplete in the 2026-12-21 run: no separate peer controller was configured, so Pass Control was not tested. |
| PERFORM PARALLEL POLL, PARALLEL POLL CONFIGURE/UNCONFIGURE | §§16.2.15–16.2.17 | Send Command can carry configuration bytes; no standardized poll result. Use a local PP-capable interface/controller for the poll. | No: no LAN-driven PP command assertion. |
| READ STATUS BYTE, TRIGGER | §§16.2.18–16.2.19 | Check device-link serial poll, interface-link rejection of `device_readstb`, and device/interface-link trigger routing. | Partial: test 24 checked the full serial-poll byte/acknowledgement and interface-link rejection. Test 23 observed a trigger effect on one peer, but selected-versus-broadcast routing remained incomplete. |
| RESET, FINDRQS, ALLSPOLL, PASSCTL, REQUESTCTL, FINDLSTN, SETADD, TESTSYS | §§17.1–17.8 | Not native VXI-11.2 RPCs; test separately with a controller harness if applicable to the product. | N/A |

### VXI-11 Revision 1.0 — TCP/IP Instrument Protocol

| Where mentioned | Paragraph / rule identification | Requirement or subject | VXI-11.2 gateway can test it? If not, what can? | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- | --- |
| `vxi-11.pdf` | §§A.1–A.6 | Scope, objectives, terminology and referenced document boundaries. | Context only. | N/A |
| `vxi-11.pdf` | RULE B.1.1; PERMISSION B.1.1 | Ethernet/802.3 and 10BASE-T/RJ-45 support; other layers may additionally be supported. | No at RPC level; test gateway port with a 10BASE-T link partner and inspect the connector. | N/A |
| `vxi-11.pdf` | RULE B.1.2; PERMISSION B.1.2 | IP/TCP stack and TCP transport; UDP is permitted for interrupt channel. | Yes for VXI-11 transport via packet capture; a network tester checks lower-layer compliance. | Partial: raw mode exercises TCP port-map/core calls and probes UDP interrupts in test 24. The 2026-12-21 gateway returned error 8 (unsupported), which is permitted; lower-layer compliance remains open. |
| `vxi-11.pdf` | RULE B.1.3–B.1.5 | ONC/RPC and XDR compatibility, server port mapper, and implementation of all defined VXI-11 messages/data types. | Yes with raw RPC and packet capture. | Partial: local unit tests check RPC record/XDR handling and raw mode exercises port-map/core calls; not all RPC procedures or encodings are covered. |
| `vxi-11.pdf` | RULE B.2.1 | Server implements core, abort and interrupt channels and their establishment sequences; a client may choose not to establish optional channels. | Yes via RPC/channel tests and packet capture. | Partial: the 2026-12-21 run checked TCP interrupt-channel setup/errors, core operation without optional channels, and abort/interrupt-channel teardown after close/reset. |
| `vxi-11.pdf` | RULE B.2.2–B.2.4 | Core RPCs execute in order; reply only after action completes; other program numbers do not interfere; I/O to the same device/interface is serialized. | Yes via ordered/concurrent RPC test clients and timing/side-effect fixtures. | Partial: live test 25 passed core FIFO/program isolation, same-target serialization (decoded VCD), concurrent same-target I/O and timeout lower-bound checks. This does not cover every RPC's completion semantics. |
| `vxi-11.pdf` | RULE B.2.5–B.2.6 | Abort channel carries only `device_abort`; interrupt channel is server-established after `create_intr_chan`. | Yes with raw RPC and packet capture. | Partial: live tests 24 and 26 checked TCP interrupt-channel setup/errors, abort/interrupt-channel teardown and stale-callback behaviour after close/reset. Abort reply transmit order remained incomplete because the capture was client-side; optional UDP was probed and rejected with error 8. |
| `vxi-11.pdf` | RULE B.2.7–B.2.10 | Stable abort port per core connection; core works without abort channel; only one interrupt channel per connection; destroy closes it. | Yes with direct RPC/channel tests. | Partial: live tests 24 and 26 exercised core operation without optional channels and TCP interrupt/abort-channel lifecycle. Stable abort-port and every duplicate/destroy error condition remain open. |
| `vxi-11.pdf` | RULE B.3.1 | Interrupt RPC interface uses defined program/version/procedure and one-way SRQ call. | Yes with direct RPC capture/fixture. | Partial: live test 24 captured TCP SRQ callbacks and checked handles; the two-requester overlap case remained incomplete, so complete callback/SRQ correlation is not established. |
| `vxi-11.pdf` | RULE B.4.1; RECOMMENDATIONS B.4.1–B.4.2 | Links can reach devices accessible through other servers; concurrent server/link capability recommendations. | Yes with multiple clients and configured servers. | No: no cross-server reachability or capacity assertion. |
| `vxi-11.pdf` | RULE B.4.2–B.4.4; PERMISSIONS B.4.1–B.4.2 | I/O timeout lower bound; lock wait and zero-timeout behavior; local client timeout; zero-timeout interpretation and timing precision permissions. | Yes for server timing via concurrent clients and controlled delays. B.4.4 targets the client; it is not a gateway requirement. | Partial: live test 25 passed lock-wait and read/stalled-write/progressing-write timeout lower-bound checks. Client-local timeout conformance and untested timing cases remain open. |
| `vxi-11.pdf` | RULE B.4.5; RECOMMENDATION B.4.3 | Core disconnect releases links, locks, abort and interrupt resources; additional dead-client detection is recommended. | Yes with forced connection termination and reconnect; recommendation requires a crashed-client/network-failure fixture. | Partial: live test 26 checked channel/resource teardown and fresh SRQ operation after orderly close and reset; recommended dead-client detection remains open. |
| `vxi-11.pdf` | §B.4.5; §B.4.6 | Security/authentication is out of scope; concurrent calls may be outstanding and are commonly serialized. | Context; normative ordering/serialization under RULE B.2.2–B.2.4. | N/A |
| `vxi-11.pdf` | §§B.5.1–B.5.7 | Link/error/flag/timeout/generic parameter definitions; 32-bit XDR integer encoding and opaque byte arrays. | Yes with a raw VXI-11 protocol client and malformed/boundary payloads. | No: PyVISA abstracts these fields and the suite does not inspect wire encoding. |
| `vxi-11.pdf` | RULE B.6.1–B.6.2; RULE C.1 | Program/version/procedure identifiers and full RPCL data structures must match the specified protocol. | Yes with RPC conformance vectors and packet capture. | Partial: live tests 24–26 exercised core/interrupt/abort channel procedures and selected XDR fields; full procedure and encoding coverage remains open. |
| `vxi-11.pdf` | RULE B.6.3–B.6.8 (`create_link`) | Optional lock on creation; unique live link ID; `maxRecvSize >= 1024`; abort port returned; client ID does not alter behavior; resource/lock errors; no device-state side effect. | Yes via direct RPC; PyVISA resource opening alone cannot assert all fields or failures. | Partial: live test 27 verified at least 14 usable links and observed error 9 at 16 live links, as well as slot reuse and invalid addresses. Other create-link fields/state effects remain open. |
| `vxi-11.pdf` | RULE B.6.9–B.6.12 (`destroy_link`) | Release link resources/lock/SRQ enable; invalid-link error; no device-state side effect; not abortable. | Yes via direct RPC and post-destroy probes. | Partial: live tests 26–27 exercised invalid/destroyed links and disconnect cleanup; exhaustive lock/SRQ cleanup and no-side-effect cases remain open. |
| `vxi-11.pdf` | RULE B.6.13–B.6.22 (`device_write`) | Bytes and accepted count; END flag on last byte; invalid link/oversize/lock/timeout/I/O/abort error behavior; partial byte count returned on timeout/abort. | Yes with raw RPC and controllable device/bus. | Partial: test 27 checked binary writes, counts and END; test 25 measured an 8-byte partial write on timeout and confirmed it against the decoded trace. Other error combinations remain open. |
| `vxi-11.pdf` | RULE B.6.23–B.6.30 (`device_read`) | END/count/termchar/full-buffer stop reasons, combined reason bits, zero-size read; invalid link/lock/timeout/I/O/abort errors; partial count retained on timeout/abort. | Yes with raw RPC and controllable data/end fixture. | Partial: test 27 passed binary device-link reads and continuity across a zero-reason read. Test 26 decoded and confirmed partial-byte counts for read timeout and read abort; test 25 confirmed the partial write-timeout count. Other error combinations remain open. |
| `vxi-11.pdf` | RULE B.6.31–B.6.38 (`device_readstb`) | Return status byte; unsupported/invalid-link/lock/timeout/I/O/abort errors. | Yes with raw RPC and SRQ-capable device. | Partial: live test 24 checked the full serial-poll byte and acknowledgement; broader error/lock/abort cases remain open. |
| `vxi-11.pdf` | RULE B.6.39–B.6.46 (`device_trigger`) | Trigger completion and unsupported/invalid-link/lock/timeout/I/O/abort behavior. | Yes with raw RPC and an observable peer or bus trace. | Partial: live test 23 exercised device/interface trigger mappings, but one peer could not establish selected-versus-broadcast effects; those checks remained incomplete. |
| `vxi-11.pdf` | RULE B.6.47–B.6.54 (`device_clear`) | Clear side effect and unsupported/invalid-link/lock/timeout/I/O/abort behavior. | Yes with raw RPC and a peer with observable clear effects. | Partial: live test 23 observed a clear on the sole peer, but could not distinguish selected SDC from universal DCL; multi-peer checks remained incomplete. |
| `vxi-11.pdf` | RULE B.6.55–B.6.62 (`device_remote`) | Enter remote; unsupported/invalid-link/lock/timeout/I/O/abort behavior. | Yes with raw RPC and a peer console that reports remote state. | Failed in the 2026-12-21 test 23 run: RPC returned success, but the trace had no LLO and the console showed Remote without Remote lockout. |
| `vxi-11.pdf` | RULE B.6.63–B.6.70 (`device_local`) | Enter local; unsupported/invalid-link/lock/timeout/I/O/abort behavior. | Yes with raw RPC and a peer console that reports local state. | Partial: test 23 attempted device/interface local mappings, but multi-peer effects could not be established with one peer; see the run log. |
| `vxi-11.pdf` | RULE B.6.71–B.6.77 (`device_lock`) | Acquire lock; same-link/other-link handling and waitlock timeout; invalid-link/abort errors; release lock on broken connection. | Yes with at least two links/clients and direct RPC timing. | Partial: tests 16–17 and live test 25 checked selected contention, lock-aware RPC waits, release during wait and timeout lower bounds. Invalid-link/abort cases and all disconnect cleanup remain open. |
| `vxi-11.pdf` | RULE B.6.78–B.6.81 (`device_unlock`) | Unlock held lock; invalid link/no-lock errors; operation is not affected by abort. | Yes via direct RPC and contention fixture. | Partial: live test 25 exercised unlock among lock-aware RPCs and abort-exclusion checks. The complete invalid-link/no-lock/abort matrix remains open. |
| `vxi-11.pdf` | RULE B.6.82–B.6.90 (`create_intr_chan`) | Create TCP interrupt channel; UDP may be supported; unsupported family/protocol/program/version errors; duplicate channel returns 29; operation without channel remains valid. | Yes via raw RPC and interrupt listener. | Partial: live test 24 passed TCP channel setup/lifecycle and setup-error checks; the optional UDP request returned error 8 (unsupported). |
| `vxi-11.pdf` | RULE B.6.91–B.6.92 (`destroy_intr_chan`) | Close interrupt channel; report channel-not-established when absent. | Yes with raw RPC and notification listener. | Partial: live tests 24 and 26 checked channel teardown and cleanup after close/reset; not every absent-channel error case is claimed. |
| `vxi-11.pdf` | RULE B.6.93–B.6.95 (`device_enable_srq`) | Enable/disable per link; echo opaque handle unchanged; invalid-link error; works whether or not link holds lock. | Yes via direct RPC and callback capture. | Partial: live test 24 checked SRQ enable gates and exact handles. Two-requester overlap and complete physical correlation remained incomplete; lock independence is not established. |
| `vxi-11.pdf` | RULE B.6.96–B.6.105 (`device_docmd`) | Supported command execution/results; unsupported/invalid-link/lock/timeout/I/O/abort errors; endian conversion according to `network_order` and `datasize`. | Yes with raw RPC. | Partial: local unit tests check wire-field encoding; raw mode tests interface command results plus selected invalid command/link/parameter errors. Full error and endian-conversion matrix remains open. |
| `vxi-11.pdf` | RULE B.6.106–B.6.109 (`device_abort`) | Abort active same-link RPC except destroy/enable/unlock; original call returns abort; invalid-link error; locking does not block abort. | Yes only with a dedicated abort channel and controllable long-running operations. | Partial: live test 26 passed abort-exclusion and channel-cleanup checks. Abort-reply transmit order remained incomplete because the capture was client-side; not every invalid-link/locking case is claimed. |
| `vxi-11.pdf` | RULE B.6.110–B.6.111 (`device_intr_srq`) | Send SRQ only when enabled and channel exists; preserve opaque handle exactly. | Yes via direct RPC callback capture. | Partial: live test 24 captured SRQ callbacks and checked handles/gates; two-requester overlap and full callback-to-SRQ correlation remained incomplete. |
| `vxi-11.pdf` | Annex C, RULE C.1 | Implement all specified RPCL types, programs and procedures for core, abort and interrupt channels. | Yes with protocol-level conformance suite. | No |

### VXI-11.1 — TCP/IP-VXIbus interface

The project is testing a GPIB/VXI-11.2 gateway, not a VXIbus interface device;
VXI-11.1 is included in the repository’s VXI-11 document set but its VXIbus
mapping is not normally a gateway requirement.

| Where mentioned | Paragraph / rule identification | Requirement or subject | VXI-11.2 gateway can test it? If not, what can? | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- | --- |
| `vxi-11_1.pdf` | §§A.1–A.6 | VXIbus-interface scope, definitions, objectives and references. | Context only. | N/A |
| `vxi-11_1.pdf` | RULE B.1–B.5 | Message-Based Commander, signal receipt, Interrupt Handler, backplane bus-error mapping to error 17, at least 64 concurrent links/server; recommendations for multiple servers/resources. | No; raw RPC and a VXIbus mainframe/instrument. | N/A |
| `vxi-11_1.pdf` | RULE B.1.1–B.1.4 | `vxiN[,logical_addr]` device string parsing, interface command-processor link, sequential interface naming and inaccessible-device error. | No; raw `create_link` on a VXIbus interface. | N/A |
| `vxi-11_1.pdf` | RULE B.2.1–B.2.2; PERMISSIONS B.2.1–B.2.2 | Full VXI-11 protocol stack and Ethernet/10BASE-T; other LAN/physical protocols may additionally be supported. | No for this profile; RPC and Ethernet tester on a VXIbus interface. | N/A |
| `vxi-11_1.pdf` | RULE B.3.1–B.3.4 | Link, interrupt channel and lock operations implemented within interface; abort active operations. | No; raw RPC on a VXIbus interface. | N/A |
| `vxi-11_1.pdf` | RULE B.4.1–B.4.2; RECOMMENDATION/PERMISSION B.4.1 | Logical partition, report word-serial transaction errors; optional/recommended Fast Data Channel behavior. | No; VXIbus protocol analyzer, instrument and raw VXI-11 client required. | N/A |
| `vxi-11_1.pdf` | RULE B.4.3–B.4.6 | Map device writes/reads to Byte or Message Transfer Protocol; honor END and transfer termination. | No; VXIbus device and analyzer. | N/A |
| `vxi-11_1.pdf` | RULE B.4.7–B.4.9 | Device clear, trigger and trigger readiness/DIR behavior. | No; raw RPC with a VXIbus instrument fixture. | N/A |
| `vxi-11_1.pdf` | RULE B.4.10–B.4.11; PERMISSION B.4.3 | Remote/local map to Set Lock/Clear Lock; operation-not-supported where absent. | No; raw RPC with a VXIbus instrument. | N/A |
| `vxi-11_1.pdf` | RULE B.4.12–B.4.15; RECOMMENDATION B.4.2 | Per-device RQS state and SRQ edge/enable notifications, with no unsolicited repeats. | No; VXIbus service-request generator and RPC capture. | N/A |
| `vxi-11_1.pdf` | RULE B.4.16–B.4.18 | Read STB from supported device; otherwise return RQS in bit 6 and clear other bits. | No; VXIbus instrument and raw RPC. | N/A |
| `vxi-11_1.pdf` | RULE B.5.1–B.5.2 | VXI-5 command processor per interface and VXI-5 compliance. | No; VXIbus interface command processor test client. | N/A |
| `vxi-11_1.pdf` | RULE B.6.1 | Reject `device_docmd` with error 8. | No; raw RPC on a VXI-11.1 interface. | N/A |

### VXI-11.2 — TCP/IP-IEEE 488.1 interface

| Where mentioned | Paragraph / rule identification | Requirement or subject | VXI-11.2 gateway can test it? If not, what can? | Existing Python suite + IEEE-488.1 test device |
| --- | --- | --- | --- | --- |
| `vxi-11_2.pdf` | §§A.1–A.6 | Scope, mapping objectives, terms and related standards. | Context only. | N/A |
| `vxi-11_2.pdf` | RULE B.1–B.5; PERMISSION B.1; RECOMMENDATIONS B.1–B.2 | IEEE 488.1 and IEEE 488.2 §15; T5–T8 and L3/L4; replies wait for action completion; at least 14 links per server; REN true after power-on. Optional `rsc` control; recommended two or more servers and resource-based capacity. | Partly: raw RPC and bus capture check controller behavior and capacity. Observe REN at the gateway connector on power-up before issuing LAN or GPIB commands. | Partial: live test 27 verified at least 14 usable links and observed error 9 at 16 live links. Power-on REN, controller subsets and full bus-completion correlation remain bench-only. The log does not record a power-on capture. |
| `vxi-11_2.pdf` | RULE B.1.1–B.1.4; RECOMMENDATION B.1.1 | `gpibN[,primary[,secondary]]` naming; interface and addressed device links; use interface links with care. | Yes with raw `create_link`, distinguish routes using device IDs or a bus trace. | Partial: configured interfaces and preceding sequential names, fixture identity on both link types, mismatched secondaries where available and invalid primary/secondary bounds. Exact bus selection still needs a trace. |
| `vxi-11_2.pdf` | RULE B.2.1–B.2.2; PERMISSIONS B.2.1–B.2.2 | Full VXI-11 RPC stack and Ethernet/10BASE-T support; other protocols/layers permitted. | Partly: raw RPC and packet capture for protocol; 10BASE-T link partner and connector inspection for the physical port. | Partial: the 2026-12-21 run exercised TCP core/interrupt/abort channel behavior; physical Ethernet and connector checks remain open. The optional UDP interrupt request returned error 8 (unsupported). |
| `vxi-11_2.pdf` | RULE B.3.1–B.3.4 | Create/destroy links and interrupt channels, locks and abort are maintained in the interface device; abort active link operations. | Yes with raw VXI-11 RPC and a GPIB trace to check isolation. | Partial: live tests 24–26 exercised TCP channel lifecycle, locking, abort exclusions and disconnect cleanup. Abort-reply transmit order remained incomplete; the second-server case was not configured. |
| `vxi-11_2.pdf` | RULE B.4.1–B.4.2 | Device writes use addressed SEND control sequence; interface-link writes use SEND DATA BYTES; END flag applied to last byte. | Yes with raw RPC and bus analyzer; establish interface-link addressing via Send Command. | Partial: live test 27 passed device/interface-link binary I/O; suite checks split transfers, counts and END. The saved VCDs are acquisitions, so exact command order and EOI timing remain unverified. |
| `vxi-11_2.pdf` | RULE B.4.3–B.4.4 | Device reads use addressed RECEIVE; interface reads use RECEIVE RESPONSE MESSAGE; termination condition stops bus handshaking. | Yes with raw RPC, addressed device and bus capture. | Partial: live test 27 passed device/interface-link reads and zero-reason byte continuity; other END/count/character reasons are exercised by the suite. Bus stopping point is not decoded from this run's traces. |
| `vxi-11_2.pdf` | RULE B.4.5–B.4.6 | `device_clear`: selected device uses DEVICE CLEAR; interface link uses DEVICE CLEAR for all devices. | Yes with raw RPC, addressed and interface links, and multiple peers. | Incomplete: test 23 observed a clear on the sole peer, but could not distinguish selected SDC from universal DCL without another peer. |
| `vxi-11_2.pdf` | RULE B.4.7–B.4.8 | `device_trigger`: trigger selected device or all addressed devices through the respective control sequence. | Yes with raw RPC and observable trigger effects on multiple peers. | Incomplete: test 23 observed trigger effects on the sole peer, but could not establish selected-versus-broadcast routing; a second distinct peer is required. |
| `vxi-11_2.pdf` | RULE B.4.9–B.4.12 | `device_remote` sets RWLS; interface-link remote/local operations return error 8; `device_local` enables local controls for selected device. | Yes with raw RPC and independently observable RL state. | Failed for B.4.9 in test 23: the RPC returned success without an LLO in the trace, and the fixture reported Remote without Remote lockout. Other multi-peer fixture-effect cases were incomplete with one peer. |
| `vxi-11_2.pdf` | RULE B.4.13–B.4.15; RECOMMENDATION B.4.1 | Per-link SRQ notification on false-to-true edge or late enable while SRQ true; no notifications in other cases. | Yes with RPC listener and independently controlled SRQ line. | Partial: test 24 passed SRQ enable gates and exact handles. Two-requester overlap and complete callback/SRQ correlation remained incomplete because only one peer was configured. |
| `vxi-11_2.pdf` | RULE B.4.16–B.4.17 | Device-link `device_readstb` performs READ STATUS BYTE and returns status/RQS; interface-link readstb returns error 8. | Yes with raw RPC, a controllable status source and a GPIB trace. | Partial: test 24 passed full serial-poll byte/acknowledgement and interface-link poll rejection; decoded evidence confirmed sequence/SRQ observations for the available single requester. Overlap remains incomplete. |
| `vxi-11_2.pdf` | RULE B.5.1–B.5.4; Table B.1 | `device_docmd` command whitelist, interface-link-only restriction, parameter-length/datasize validation, unsigned integer representation. | Yes with raw VXI-11 `device_docmd` on both link types. | Partial: live test 27 exercised all seven command values and checked selected device-link, unsupported-command and invalid-parameter errors. Exact bus effects and all error combinations are not established. |
| `vxi-11_2.pdf` | RULE B.5.5; command `0x020000` | Send Command runs SEND COMMAND; echoes input data as output. | Yes via direct RPC and a bus analyzer. | Partial: live test 27 passed zero-, one- and 128-byte echoes. The saved VCDs are acquisitions; decoded command bytes/order remain unverified. |
| `vxi-11_2.pdf` | RULE B.5.6; Table B.2; command `0x020001` | Bus Status supports REMOTE (REN), SRQ, NDAC, system controller, CIC, talker, listener and bus-address queries; returns 2-byte result. | Yes via direct RPC and known bus states. | Partial: live test 27 passed all selectors; physical NDAC/line observations and post-Pass-Control CIC state remain open. Pass Control was not run. |
| `vxi-11_2.pdf` | RULE B.5.7; command `0x020002` | ATN Control asserts/deasserts ATN and echoes the input. | Yes via direct RPC and bus analyzer. | Partial: live test 27 passed zero/nonzero echo checks; physical ATN state was not decoded from the saved trace. |
| `vxi-11_2.pdf` | RULE B.5.8; command `0x020003` | REN Control sets/clears the send-remote-enable message and echoes the input. | Yes via direct RPC and bus analyzer. | Partial: live test 27 passed zero/nonzero echo checks. Bus-line timing and power-on REN remain unverified. |
| `vxi-11_2.pdf` | RULE B.5.9; command `0x020004` | Pass Control performs IEEE-488.2 PASS CONTROL to the indicated talk address and echoes input. | Yes via direct RPC; needs a second controller-capable GPIB device. | Incomplete in the 2026-12-21 run: no peer-controller address was supplied, so neither the echo nor TCT/handoff was tested. |
| `vxi-11_2.pdf` | RULE B.5.10; command `0x02000A` | Bus Address accepts 0–30, rejects other values with error 5, and echoes valid input. | Yes via direct RPC; verify address and error result. | Partial: live test 27 passed legal-bound, status and restoration checks; suite also checks both byte orders and rejected values. Physical bus address use needs decoded trace evidence. |
| `vxi-11_2.pdf` | RULE B.5.11; command `0x020010` | IFC Control executes SEND IFC and returns an empty output. | Yes via direct RPC and scope on IFC. | Partial: live test 27 passed empty-response checks with arbitrary `datasize`; the saved VCD is not a decoded pulse measurement, so IFC pulse and bus-state effect need scope/analyzer. |

## Current gateway baseline

Run the registered cases in [`run.py`](../tests/visatest/run.py) with
`--type gateway` and the IEEE-488.1 fixture. Only the following assertions
count toward the gateway baseline:

| Test | Gateway evidence with the IEEE-488.1 fixture |
| --- | --- |
| Basic and end conditions (1–5) | Addressed query/read/write, termination and counted/chunked reads. |
| SRQ (6–10) | Selected early/late and repeat event/status behaviour; multi-device cases require a second SRQ-capable peer. |
| Long and delayed I/O (11–15) | 500,000-byte payloads and selected write/read/reply delays. |
| Locking (16–17) | Selected lock-on-open and post-open contention outcomes. |
| Raw-RPC P0 (27) | Device/interface-link routing and I/O, link capacity, selected Table B.1 commands and invalid-parameter/error cases; Pass Control needs a separate peer controller. |

Tests 18–19 make trigger/clear and remote/local calls, but do not assert
the fixture effects. Test 23 adds those observations; a successful RPC is
not a pass for those mappings.

The 2026-12-21 live run used one gateway and one fixture address; its local,
git-ignored log is `tests/logs/LANGPIB-WCH_full.txt` (not distributed with
the repository). Tests 23–26 reported respectively
20 passed/3 failed/8 incomplete, 6 passed/0 failed/2 incomplete,
18 passed/0 failed/1 incomplete and 13 passed/0 failed/1 incomplete.
These are session outcomes, not blanket conformance claims. Test 27 exercised
device/interface-link I/O, link capacity (14 usable links; error 9 at 16
live links), interface commands and selected parameter errors, but remained
incomplete because Pass Control had no peer controller. Network, VCD and
console evidence paths are recorded in the log.

### P1 raw-RPC coverage

| Test | Clauses added to the baseline | What runs on the gateway | What still requires independent evidence |
|---|---|---|---|
| 23 — control | VXI-11 B.6.39–70; VXI-11.2 B.3, B.4.5–12; IEEE 488.1 §§2.8, 2.10–11 | Compare selected vs universal clear on peers; count GET on selected and excluded consoles; observe remote/local state and rejected interface calls. | GPIB command order and completion relative to each RPC reply. Multiple fixtures and separate consoles are needed for routing. The 2026-12-21 one-peer run failed B.4.9: `device_remote` returned success but the trace showed no LLO and the console showed Remote without Remote lockout. Other multi-peer fixture-effect cases were incomplete with one peer. |
| 24 — interrupts | VXI-11 B.2.6, B.2.9–10, B.3.1, B.6.31–38, B.6.82–95, B.6.110–111; VXI-11.2 B.4.13–17 | Check TCP channel setup/teardown, callback headers, exact handles and per-link counts, late enable, overlapping requests, full status byte and interface-link rejection. Test optional UDP. | The 2026-12-21 run passed TCP channel lifecycle/setup, full serial-poll byte/acknowledgement, SRQ gates/handles, interface-poll rejection and UDP probing (error 8, unsupported). Two-requester overlap and complete physical SRQ/callback correlation were incomplete with one peer. |
| 25 — locking and ordering | VXI-11 B.2.2–4, B.4.1–3, B.6.3–7, B.6.71–81 and per-RPC locking rules; IEEE 488.2 §15.2 | Exercise lock ownership on separate cores, lock-aware RPC waits, timing lower bounds, pipelined lock effects and overlapping reads. Check a second server when configured. | The 2026-12-21 run passed lock-aware RPC checks, core FIFO/program isolation, same-target serialization and an 8-byte partial-write count confirmed by the decoded trace. No second server was configured. `timeout-disable` remained incomplete pending a facility applicability determination and evidence. |
| 26 — recovery | VXI-11 B.2.5–8, B.4.5, per-RPC errors in B.6, especially B.6.106–109; VXI-11.2 B.3.4 | Check destroyed links, no listener, partial read timeout and read/write abort, queued operations and cleanup after orderly close and TCP reset. | The 2026-12-21 run passed abort exclusions, device I/O errors and disconnect/channel cleanup after close/reset. It measured partial-timeout-read LAN details. Abort reply transmit order remained incomplete: the client-side capture cannot establish gateway transmit order. |

Test **27** is the former test 23 (P0 chapters 1–3) and runs last.
See the [bench setup and evidence keys](VXI-11_GATEWAY_RAWRPC_PLAN.md#p1-groups-2326).
Offline unit regressions supplement these live results but do not replace
bench evidence. No blanket conformance verdict is recorded here.

## Gateway test plans

**P0** is a core interoperability or mandatory mapping check. **P1** covers
other required behavior and applicable declared capabilities. **P2** covers
recommendations separately. In the plans below, **Python** changes the test
driver or assertions; **IEEE-488.1 fixture** means changes to the attached
test device only. Extra bus peers and instruments are listed separately.

Use the raw ONC/RPC groups in [`visatest`](../tests/visatest/) for checks
that need wire fields, simultaneous channels or interface links. Keep the
PyVISA tests for end-to-end assertions. Analyzers and consoles observe
LAN-driven actions; they do not replace the gateway with a local controller.
Record the rule, LAN link type, request/reply and any bus or fixture evidence
for each result. A missing fixture leaves a test unverified; a missing
mandatory mapping is a gateway failure, not a feature skip.

The [raw-RPC plan](./VXI-11_GATEWAY_RAWRPC_PLAN.md) documents both P0 and P1
setup, selection, restart steps and bench evidence. `-T 0` selects all groups;
both P0 and P1 require `--gateway-isolated-bus` to confirm an isolated bus.

### Chapter 1 — RPC transport, links and routing (P0)

**Applies to:** VXI-11 §§B.1–B.2, B.5, RULE B.6.1–B.6.12 and Annex C;
VXI-11.2 RULE B.3–B.4, B.1.1–B.1.4 and B.2.1–B.3.2.

**Python:** Query the port mapper; verify transport, RPC IDs and XDR
request/reply shapes using the RPCL and procedure tables. Open the core
without abort/interrupt channels, then check their establishment and
lifecycle (see Chapters 5 and 7). Verify `gpib0` and any additional
sequential `gpibN` names. Test interface links, primary and
primary/secondary links, including addresses 0 and 30 where configured,
invalid strings and mismatched secondaries. Identify targets independently
and verify that interface links do not select an instrument. Hold at least
14 links open per server and exercise them before closing; check unique live
IDs across connections, `maxRecvSize >= 1024`, stable `abortPort` per core
connection, client-ID independence and error 9 when link resources are
exhausted. Check that create/destroy leave bus and peer state undisturbed
and that a destroyed link no longer works or owns a lock/SRQ subscription.
Check the multi-server and cross-server reachability cases with multiple
servers where available; report capacity recommendations separately (P2).

**IEEE-488.1 fixture:** No firmware change for addressing or capacity.
Configure distinct addresses/secondaries on multiple peers and use known
replies; link capacity does not require 14 separate peers.

**Other tooling:** RPC capture and a passive bus trace for link side
effects and target selection.

### Chapter 2 — Interface-link commands and controller duties (P0)

**Applies to:** VXI-11.2 RULE B.1–B.3 and B.5.1–B.5.11; IEEE 488.1
§§2.12–2.13; IEEE 488.2 §§15.1–15.2 and mapped §16.2 sequences.

**Python:** Run all seven Table B.1 commands on an interface link and
assert the exact reply and bus action:

| Operation | Gateway assertions |
| --- | --- |
| Send Command | Lengths 0, 1 and 128, including addressing and unaddressing commands; exact byte echo and ATN-true command order. Check that an ordinary data transfer still works after sending bus commands the peer ignores. |
| Bus Status | All eight selectors; check each Boolean against independently known bus states and verify the two-byte unsigned result, including the gateway's current GPIB address. |
| ATN and REN Control | Zero and nonzero inputs; exact echo and specified line/effect. For ATN, cover synchronous take-control while data transfer is staged at a handshake boundary. |
| Pass Control | Exact echo, specified TCT sequence and peer becoming controller-in-charge; reclaim control with IFC. |
| Bus Address | Legal 0 and 30 set and echo the address; unsigned out-of-range values return error 5 without changing it. Verify the gateway uses the new address on the bus. |
| IFC Control | Empty reply data; check the specified IFC pulse and bus state, including removal of existing addressing and return of control to the system controller. |

Reject unlisted commands and attempts on device links with error 8 and
no bus action. Test bad lengths and `datasize` with error 5, and confirm
that IFC accepts arbitrary `datasize` as Table B.1 specifies. Use known
multi-byte values to check `network_order` and unsigned representation.
Correlate RPC replies with completion of the mapped actions, not with
completion of arbitrary instrument application work.

**IEEE-488.1 fixture:** No controller-function implementation needed.
Existing addressed-state output can help corroborate Send Command results.

**Other tooling:** GPIB analyzer/scope for command and line timing; a
separate controller-capable peer for handoff and Bus Status state changes.

### Chapter 3 — Read/write mapping, boundaries and handshakes (P0)

**Applies to:** VXI-11 RULE B.6.13–B.6.30; VXI-11.2 RULE B.3 and
B.4.1–B.4.4; IEEE 488.1 §§2.3–2.6, 2.13 and 3.8; mapped IEEE 488.2
§§15.1–15.2 and 16.2.2–16.2.7.

**Python:** Compare addressed SEND/RECEIVE with interface-link read/write
after explicit addressing via Send Command. Verify that only the addressed
variants supply their own setup, including required primary/secondary
command bytes. Check raw bytes and counts for 1 byte, `maxRecvSize`,
`maxRecvSize + 1` (error 5, no bytes sent), and multi-RPC transfers; retain
the 500 kB checks and verify that empty writes send no bytes. Include bytes
such as `0x00`, `0x0A`, `0x80` and `0xFF` without text decoding. On writes
assert EOI only on the last byte when END is requested and no EOI when it
is not. On reads cover zero count (`REQCNT`, no bus data accepted),
count-only, END-only, `CHR` with the flag
enabled, the same character with it disabled, simultaneous reasons, and the
zero-reason full-response-buffer case where reachable. Verify returned bytes,
reason bits and where bus handshaking stops. With a delaying peer, correlate
reply arrival with the final bus handshake. For both gateway source and
acceptor roles, check DAV/data stability, NRFD/NDAC sequencing and applicable
timing limits. Measure the gateway's on-bus rate under controlled loading
if evaluating the IEEE 488.1 data-rate guidance (P2).

**IEEE-488.1 fixture:** Reuse the current delay and long-transfer controls.
Add a deterministic raw byte source/sink only if needed for exact binary
payloads, selectable EOI placement and known byte counts. No IEEE 488.2
grammar or common-command implementation is needed.

**Other tooling:** Passive GPIB analyzer and scope; a programmable GPIB
peer if the existing fixture cannot stage a particular handshake state.

### Chapter 4 — Clear, trigger and remote/local mapping (P1)

**Applies to:** VXI-11.2 RULE B.3 and B.4.5–B.4.12; VXI-11
RULE B.6.39–B.6.70; mapped IEEE 488.2 §§16.2.9–16.2.13 and 16.2.19.

**Python (test 23):** Complement tests 18–19 with observable side effects
on both link types. Preload known clearable state on two peers:
device-link clear must issue SDC to the selected peer, and interface-link
clear must issue DCL to all peers. Check GET goes only to the selected
peer on a device link and only to previously addressed listeners on an
interface link; use an unaddressed peer as a negative control. Verify that
`device_remote` executes SET RWLS and `device_local` issues the selected
local-control sequence, without changing unrelated peers except as specified
by the bus messages. Check peer console states with REN and lockout
controlled; don't query the peer on GPIB to infer local state. On an
interface link, remote/local must return error 8 without bus side effects.
Assert that replies follow completion of the required bus sequences.

**IEEE-488.1 fixture:** Use existing clearable buffers/error state, `trigger`
console messages and verbose remote/lockout messages. Add a console clear
event or counter only if the selected/universal effect cannot be observed
reliably with the current state and bus trace.

**Other tooling:** Multiple peers with separate serial consoles and a
GPIB analyzer. Use at least one peer excluded from a multi-listener trigger.

### Chapter 5 — Interrupt channel, SRQ and serial poll (P1)

**Applies to:** VXI-11 §§B.2–B.3, RULE B.6.31–B.6.38, B.6.82–B.6.95
and B.6.110–B.6.111; VXI-11.2 RULE B.4.13–B.4.17; IEEE 488.2 §15.2
and READ STATUS BYTE (§16.2.18).

**Python (test 24):** Complement VISA tests 6–10 with a raw interrupt receiver
that counts callbacks, independent of provider filtering. Verify TCP channel establishment, one per core
connection, duplicate creation (29), destroy with/without a channel and
the specified setup errors. Test UDP only if supported. Check the one-way
`device_intr_srq` call and byte-for-byte opaque handle. Test SRQ low/high,
an enabled link on a rising edge, late enable on an already-high line,
enable with no channel, repeat enable, and disable/destroy. Each eligible
enabled link on the interface must be notified even if a different device
asserted SRQ. With overlapping requesters, verify that a second requester
does not create another line edge while SRQ remains high. Use Bus Status
to check the SRQ level. On `device_readstb` verify the full byte, RQS
before and after acknowledgement and correct target and bus sequence.
Interface-link read-STB must return error 8 without a poll.

**IEEE-488.1 fixture:** Start with the existing delayed SRQ and known
status bits on two peers. Add console-controlled SRQ and selectable
non-RQS status bits only if needed to set exact line/byte states without
sending additional GPIB data.

**Other tooling:** GPIB analyzer for event/serial-poll correlation.

### Chapter 6 — Locking, timeouts and execution order (P1)

**Applies to:** VXI-11 RULE B.2.2–B.2.4, B.4.1–B.4.3, B.6.3–B.6.7
and the per-operation lock rules, including B.6.71–B.6.81;
VXI-11.2 RULE B.3 and B.3.3; IEEE 488.2 §15.2.

**Python (test 25):** Complement tests 16–17 with independent connections and raw
RPCs. Assert lock-on-create versus opening without a lock, same-link
double-lock (11), unlock by a non-owner (12), normal release and subsequent
access. For each lock-aware RPC, test `waitlock` off, release during wait,
and zero/nonzero lock timeouts; cover cross-server conflicts where multiple
servers are provided. Measure nonzero server lock and I/O timeout lower
bounds separately with a monotonic clock and a longer local RPC timeout.
Fail early server timeouts rather than just logging them. Exercise write
timeouts with a stalled transfer and with progress spread across the
transaction. Where a timeout-disable facility is LAN-accessible, verify it
with a safely bounded stall and a recovery path. Pipeline requests on one
core connection and overlap requests for the same device/interface across
connections; assert processing order, serialization and that another RPC
program number does not disturb VXI-11 core replies. Do not require
parallel execution across different devices.

**IEEE-488.1 fixture:** Reuse the current read/write/reply delays for
initial timing and ordering cases. Add gated byte acceptance or a
distinctive operation marker only if the current controls cannot
deterministically establish the blocked phase.

**Other tooling:** Monotonic LAN timestamps and a GPIB trace wherever the
ordering or completion of bus actions is the assertion.

### Chapter 7 — Errors, abort and disconnect recovery (P1)

**Applies to:** VXI-11 RULE B.2.5–B.2.10, B.4.5 and B.6.3–B.6.109
as applicable; VXI-11.2 RULE B.3.4; IEEE 488.2 §15.2 no-listener
detection and error reporting.

**Python (test 26):** Use a per-RPC error matrix from the specification tables.
Check invalid and destroyed link IDs, unsupported operations, invalid
parameters, lock rejection, I/O timeout and device I/O error where
applicable. Attempt an interface-link data write with no active acceptor
and verify that the gateway reports the no-listener condition to the
client rather than false success. Use a peer that stops mid-transfer to
compare the accepted write count and partial read payload on timeout and
abort against the bus trace. On read timeout verify `reason == 0`. Use the
abort channel to stop an active same-link RPC, require the abort reply before the original
call's error 23, and check lock independence, wrong link, queued work and
the exclusions (`destroy_link`, `device_enable_srq`, `device_unlock`).
Verify the abort channel does not execute core procedures and that core I/O
works without an abort connection. Close and reset the core connection
while links/locks/channels are active; assert that resources are released,
stale links no longer act on the bus, and a fresh client can lock and
transfer. Check recommended dead-client detection separately (P2).

**IEEE-488.1 fixture:** Use existing delay controls when they provide a
known blocked phase. If not, add an out-of-band stall/release at a chosen
byte boundary. Do not make the fixture responsible for producing RPC
errors or abort replies.

**Other tooling:** Isolated no-listener bus, programmable bus peer for
device-side error/stall conditions, and packet/bus capture for reply order
and partial counts.

## Gateway checks requiring separate tooling

These are not LAN-suite assertions. Retain the applicable bench or review
results alongside the LAN results before claiming full gateway conformance.

| Subject | Tool or test setup |
| --- | --- |
| Power-on REN (VXI-11.2 RULE B.5) and power-on IFC where applicable | Power cycle the gateway while scoping the GPIB lines; capture startup before any LAN or GPIB commands. |
| Gateway electrical/E2, connector, cable/load and installed bus limits | Scope, load/threshold fixture and physical inspection of the gateway port and bus. Use an EMC bench where applicable. |
| Gateway bus states and controller facilities not exposed through VXI-11.2 | Peer controller and analyzer, or gateway-local control/test interface; inspect implementation and subset declarations for unobservable states. |
| Actual parallel polling, if applicable to the gateway's IEEE-488.1 capabilities | Gateway-local controller interface and a PP-capable peer/analyzer. A separate controller can qualify the peer, but cannot prove the gateway's poll implementation. |
| Ethernet/10BASE-T and connector support | 10BASE-T link partner and inspection of the gateway port. |
