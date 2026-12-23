# IEEE-488.1 (GPIB) device and testing tools <!-- omit in toc -->

**Table of Contents**

- [Why](#why)
- [Directory structure](#directory-structure)
- [IEEE-488.1 (GPIB) device](#ieee-4881-gpib-device)
  - [Status](#status)
  - [Platforms available](#platforms-available)
    - [ATmega4809](#atmega4809)
    - [Teensy 4.1](#teensy-41)
  - [Compatibility of the device with gateways](#compatibility-of-the-device-with-gateways)
    - [E5810A](#e5810a)
    - [AR488](#ar488)
    - [Side quests on "find"](#side-quests-on-find)
  - [Supported GPIB functions/capabilities](#supported-gpib-functionscapabilities)
  - [Supported GPIB command set](#supported-gpib-command-set)
  - [Other GPIB conformance notes](#other-gpib-conformance-notes)
  - [Customisation/Integration](#customisationintegration)
    - [Electrical/HAL assumptions](#electricalhal-assumptions)
  - [IEEE-488.1 SCPI test commands](#ieee-4881-scpi-test-commands)
  - [Building and flashing](#building-and-flashing)
- [IEEE488 Logic Analyzer connector](#ieee488-logic-analyzer-connector)
- [VISA Test tools](#visa-test-tools)
    - [Test outcomes](#test-outcomes)
    - [Evidence files](#evidence-files)
    - [Tests 20–22: local GPIB protocol](#tests-2022-local-gpib-protocol)
    - [Tests 23–27: LAN gateway raw-RPC checks](#tests-2327-lan-gateway-raw-rpc-checks)
      - [Clearing `INCOMPLETE` gateway checks](#clearing-incomplete-gateway-checks)
      - [GPIB bus traces with a logic analyzer](#gpib-bus-traces-with-a-logic-analyzer)
        - [When the logic analyzer is needed](#when-the-logic-analyzer-is-needed)
        - [Installation](#installation)
        - [Decoding traces with sigrok-cli](#decoding-traces-with-sigrok-cli)
        - [Starting and stopping DSView](#starting-and-stopping-dsview)
        - [Connecting the analyzer](#connecting-the-analyzer)
        - [Running](#running)
        - [Manual traces for other tests](#manual-traces-for-other-tests)
      - [Creating evidence the suite cannot measure](#creating-evidence-the-suite-cannot-measure)
      - [Evidence needed for a pass](#evidence-needed-for-a-pass)
  - [Linting before each commit](#linting-before-each-commit)
- [TODO](#todo)
- [AI disclaimer](#ai-disclaimer)

# Why

The main goal of this repository to provide a set of tools to test VXI-11.2 gateways. It holds a test device to be connected to the IEEE488 (GPIB) bus, and can perform network and logic analyzer captures to complete the tests.

It also provides tests for other devices via VISA, whether they are connected via socket, HiSLIP or VXI-11.

# Directory structure

- IEEE-488.1 (GPIB) device
  - Device firmware: `/src`, `/lib`, `/include`
  - Teensy 4.1 test fixture: `/hw/ieee488_device`
- IEEE-488.1 (GPIB) Logic Analyzer connector
  - `/hw/ieee488_LA_connector`
- VISA Software test suite: `/tests/visatest` (and unit tests etc...)
- Documentation: `/docs`. Various relevant documentation that mostly no longer has an official web site.

# IEEE-488.1 (GPIB) device

Portable gnu-11 implementation of an IEEE-488.1 **device-side** interface, excluding the Controller (`C`) interface function.

This can be used to create a standalone test device for GPIB controllers, or client programs.

This is the main use case. It supports:

- standard identification
- arbitrarily large writes
- arbitrarily large reads
- customisable inter-character delay during write
- customisable inter-character delay during read
- customisable delay for reply
- delayed or immediate srq generation
- live address change, including secondary addresses
- EOI/EOS configuration and live change between EOI/EOS modes
- T1 and T3 configuration
- deterministic binary byte sink/source for raw VXI-11.2 transfer tests
- Various SCPI commands for testing
- control over bus timing (T1 and T3)
- serial interface for debugging and configuration
- TODO: ppol, but VXI-11 and ppoll do not go well together, so that is only with specific gateways

And after slight modification (that means: deactivation  of the test device code), you could use this code to create:

- a GPIB interface to any device
- a GPIB-to-LAN gateway (like ICS's 4865)

## Status

The device is pretty feature complete, works well behind on multiple controllers, and has a rather complete test suite that works independently, or with the `tests/visatest` suite.


## Platforms available

### ATmega4809

Hardware: Kofotronic PoE Ethernet GPIB adapter

Timing is not compliant, but can be used when alone on the bus.

- The fastest I can get is about 3 µs for t2 or t5, while it should be 200ns. (but what do you expect on a 16/20 MHz device...)
- None of my gateways have problems with it, PROVIDED there are no other devices on the bus.
- When other devices are on the bus, things break: others will have finished the handshake before I can even start it. Hence: I'm missing commands.
- A faster CPU, or elaborated CCL, is required.
- Interrupt handling on DAV (fetching commands) might be a possible protection against missing commands, but it is unlikely to succeed, since I'd need below 1 µs handling.

### Teensy 4.1

Hardware: custom (in this repo, see `/hw/ieee488_device`)

Leave J2 open for the default GPIB address `5`. Fit a jumper across J2
before powering on or resetting the Teensy to ground pin 1
(`1_TX1_CTX2_MISO1`) and select primary address `6`, secondary address `1`
(`6,1` in the serial menu; `6.1` with `visatest -a`). The pin is read only
at startup; the serial menu can still override the selected address.

![image](/hw/ieee488_device/ieee488_device_teensy_3d.png)
(without the SD card, and without the clips on the connector, couldn't find the correct 3D shape)

Timing is under investigation, but early measurements show most t2 situations to be compliant. The device has passed all tests so far with other active devices on the bus. 

The Kicad schema and board are in this repo. It uses SN75160 and SN75162 drivers, plus level shifters, making it fully HW compatible and level shift safe. The delay introduced by the SN75162 + TXS0108E is only about 15 ns, inbound and outbound, aleviating worries about potential slow behaviour of the drivers.

## Compatibility of the device with gateways

### E5810A

The E5810A will not see the device during a web interface 'Find' if you use a secondary address other than 0. Using no secondary address or using 0 as secondary address is OK. The reason is that it will only initiate in scanning for secondary addresses other than 0 if it finds a reply on secondary address 0.

### AR488

At the time of writing, a couple of PRs are open at the AR488 repo regarding ppoll and serial poll behaviour.

### Side quests on "find"

- E5810A tests adress "N". If it does not reply, it tests adresses "N,0". If that replies, it will also test the other "N,(1-30)" address combinations one by one.
- AR488 tests address "N". If it does not reply, it sends the primary address and then all secondary addresses in sequence without looking at NDAC. If at the end it finds NDAC asserted, it will test address "N,0" properly, and then tests all secondary addresses one by one without interlacing the "Talk to" address between the tests. Unless AR488 PR #87 is solved, it will however fail to detect any address other than 0 because it is non compliant.

## Supported GPIB functions/capabilities

- `SH1` source handshake — IEEE 488.1-1987 §2.3
- `AH1` acceptor handshake — §2.4
- normal and extended `T/TE` talker, including serial poll — §2.5
- normal and extended `L/LE` listener — §2.6
- `SR1` service request — §2.7
- `RL1` remote/local with local lockout — §2.8
- `PP1`, with local configuration support for parallel poll participation (`PPE`/`PPD`) — §2.9
- `DC1` device clear — §2.10
- `DT1` device trigger — §2.11
- all non-controller command decoding from §2.13/ Annex D: addresses, `GTL`, `SDC`, `PPC`, `GET`, `LLO`, `DCL`, `PPU`, `SPE`, `SPD`, `UNL`, `UNT`, `PPE`, and `PPD`.

The library deliberately does not implement the `C` function (§2.12), does not drive `ATN`, `IFC`, or `REN`, and ignores `TCT` as required for a non-controller device.

## Supported GPIB command set

| Message |  Code/range | Implementation                                          |
| ------- | ----------: | ------------------------------------------------------- |
| GTL     |      `0x01` | Addressed return to local                               |
| SDC     |      `0x04` | Selected device clear                                   |
| PPC     |      `0x05` | Parallel-poll configuration                             |
| GET     |      `0x08` | Group execute trigger                                   |
| TCT     |      `0x09` | Recognized and ignored because Controller is excluded   |
| LLO     |      `0x11` | Universal local lockout                                 |
| DCL     |      `0x14` | Universal device clear                                  |
| PPU     |      `0x15` | Parallel-poll unconfigure                               |
| SPE     |      `0x18` | Serial-poll enable                                      |
| SPD     |      `0x19` | Serial-poll disable                                     |
| LAD     | `0x20–0x3E` | Listen addressing                                       |
| UNL     |      `0x3F` | Unlisten                                                |
| TAD     | `0x40–0x5E` | Talk addressing                                         |
| UNT     |      `0x5F` | Untalk                                                  |
| SAD/PPE | `0x60–0x6F` | Secondary addressing or poll enable according to state  |
| SAD/PPD | `0x70–0x7F` | Secondary addressing or poll disable according to state |

## Other GPIB conformance notes

- §5.7 requires an unsupported/inapplicable command byte to be handshaken and otherwise ignored. The AH machine does this.
- Device-dependent syntax and meaning are outside IEEE-488.1 (§1.4.1 and §2.1.1); callbacks provide that boundary.
- Software timeouts are a host-safety feature, not an IEEE-488.1 protocol action. Set `handshake_timeout_us=0` for indefinite standard-compliant waits.
- The implementation supports both normal and extended addressing, selected at runtime. A particular product should advertise only its actual subset.
- `TCT` is recognized but ignored because the Controller capability is excluded.

## Customisation/Integration

1. Implement the several functions and macros mentioned in`ieee488_hal.h`.
2. Set primary/secondary addresses and timing in `ieee488_config_t`.
3. Implement callbacks for device-dependent data and actions.

The polling implementation is non-blocking, and the code in the loop MUST be non-blocking. For high transfer rates, or stricter timing requirements, use one or more of the following:

- fast CPU
- threading
- GPIO edge interrupts
- translate the FSM into an FPGA/peripheral implementation

### Electrical/HAL assumptions

IEEE-488 uses negative-true signalling and wired-OR behavior. The HAL uses **logical assertion**, not voltage level: `true` means the message is asserted. The external line interface must meet §3 driver/receiver requirements. `NRFD`, `NDAC`, and `SRQ` must be open-collector/wired-OR. DIO and other output-capable lines require suitable tri-state/open-collector transceivers.

If needed, use SN7516x drivers and potentially also level shifters. The Teensy 4.1 implementation has all that.

## IEEE-488.1 SCPI test commands

The built-in SCPI interpreter is a basic interpreter, meant only for IEEE-488.1 compliance tests for both gateways and client software. It does not support command chaining, and does not support the full mandatory IEEE-488.2 command set.

The supported commands are:

**General**:

- `*IDN?` replies with `Bateau,ieee488_device,{GPIB address},{software version}`, where
  - `{GPIB address}` is the address on the bus, potentially with `.` separator for secondary address, like `5.1`
  - `{software version}` is the software version, like `0.9`
- `:SYSTEM:ERROR?` replies with the last error. As usual.
- `*CLS` will clear errors and buffers, clears SRQ, and resets the Read/Write/Reply delay settings
- `*RST` will reset to default configuration (except address)
- `ADDR {PRIMARY}[,{SECONDARY}]` set the address, where
  - `{PRIMARY}` is the primary address (0-30). Default: 5.
  - `{SECONDARY}` is the secondary address (0-30). If not given, only the primary address is taken into account. Default: none.
  - Note that the separator is ',', but '.' or ':' or ' ' is also allowed.
- `EOS [{TERMCHAR}]` sets the terminating character, where
  - `{TERMCHAR}` is the decimal value of the terminating character (0-255). If set, it is used for both in- and outgoing communication. If not given or -1, EOS is disabled, and EOI is used for both in- and outgoing communication.  Default: -1 (disabled).
- `EOS?` queries the actual terminating character and replies with `{TERMCHAR}`, or -1 when EOS is disabled. See above.

Note that `EOS` and use of `EOI` are made to be mutually exclusive in this device. So 'end of command' is either based on EOS, either on EOI. End of command is purposefully not automatically detected from CR/LF, CR, LF, or ';'. When `EOS` is deactivated (hence `EOI` activated), all outgoing communications will be terminated with CR/LF, and all trailing whitespace is stripped the input, as is the custom.

**Communications**:

- `LONGWR? "{ASCII data}"` writes an arbitrary quantity of ASCII data to the device. The reply will be in the format `{LEN},{START},"{ERROR}"`, where
  - `{ASCII data}` is ascii data (in quotes). It should be made of sequentially increasing characters in the range 0x30-0x7E (`0`-`~`) (looping).
  - `{LEN}` is the length of data received. It will be -1 in case of an error (non sequentiality or format error).
  - `{START}` is the decimal code of the starting character.
  - `{ERROR}` is the error reason (if there was an error).
- `LONGRD? [{LEN} [{START}]]` will result in a reply of an arbitrary length (not surrounded by quotes), made of sequentially increasing characters in the range 0x30-0x7E (`0`-`~`) (looping), where
  - `{LEN}` is the length of the data to send. You can go up to almost 4GB. Not that it would be advisable.... Default value is 1024.
  - `{START}` is the decimal code of the starting character. Capped between 48 and 126 (which is 0x30-0x7E). Default value value is 48 (0x30, '0').
- `RAW? {binary data}` receives arbitrary binary data, including zero bytes. Binary data starts immediately after the space following the command and continues to the end of the message. The reply is `{COUNT},{HASH}`, followed by the usual terminator, where
  - `{COUNT}` is the number of bytes received.
  - `{HASH}` is the 32-bit FNV-1a hash of the received bytes, printed as 8 uppercase hexadecimal digits.
  - To send every possible byte value, use EOI rather than an EOS character that could occur in the data.
- `RAWRD? {LEN}` replies with `{LEN}` binary bytes followed by the usual terminator. Byte at zero-based index `i` is `(i * 37 + 11) mod 256`; the 256-byte pattern repeats, including zero bytes.

**Communications timing**:

- `SLOWWR {MSECS}` Adds an arbitrary delay time between data byte acceptance by the device, where
  - `{MSECS}` is the delay time in milliseconds. 0 to disable. Capped between 0 and 10000 (10 secs). Default: 0 (disabled).
- `SLOWWR?` Returns the value (in decimal) of the time set by `SLOWWR`
- `SLOWRD {MSECS}` Adds an arbitrary delay time between transmitting of data bytes by the device, where
  - `{MSECS}` is the delay time in milliseconds. 0 to disable. Capped between 0 and 10000 (10 secs). Default: 0 (disabled).
- `SLOWRD?` Returns the value (in decimal) of the time set by `SLOWRD`
- `DELAYRD {MSECS}` Adds an arbitrary delay time between a received command and transmission of a reply, where
  - `{MSECS}` is the delay time in milliseconds. 0 to disable. Capped between 0 and 10800000 (3 hours). Default: 0 (disabled).
- `DELAYRD?` Returns the value (in decimal) of the time set by `DELAYRD`

**SRQ**:

- `SRQ [{MSECS}]` force assertion of SRQ, after an optional delay, where
  - `{MSECS}` is the delay time in milliseconds. The delay will not be reset by other commands (except `*CLS` and `*RST`, but they're supposed to do that), so you can time the SRQ to arrive during a communication. Capped between 0 and 10800000 (3 hours). If 0 or not provided: SRQ is immediate.

**Fault injection** (used by gateway tests 23 and 26; `*RST` disarms both, `*CLS` and device clear don't):

- `HOLDCMD {CODE} {MSECS}` arms a one-time hold of the handshake of the next interface message (ATN asserted) with byte value `{CODE}`. The device accepts the byte, so a clear or trigger takes effect at once, but holds NDAC asserted for `{MSECS}` before completing the handshake. This makes the moment a controller's command is completed known and controllable, where
  - `{CODE}` is the decimal value of the command byte (0-127), for example 4 for SDC, 20 for DCL, 8 for GET, 17 for LLO and 1 for GTL.
  - `{MSECS}` is the hold time in milliseconds. Capped between 0 and 10000 (10 secs). 0 disarms.
- `HOLDCMD?` returns the number of holds performed since the last `HOLDCMD`: 0 or 1.
- `OFFBUS {MSECS}` takes the device off the bus for `{MSECS}`, starting 50 ms after the command, so the controller can finish the write first. While off the bus the device doesn't drive or handshake any line, and it doesn't respond to its address, as if it were disconnected. It then returns in its power-on interface state (unaddressed, no SRQ), keeping its settings.
  - `{MSECS}` is the time off the bus in milliseconds. Capped between 1 and 10000 (10 secs).

**Bus timing**:

- `T1 {USECS}` sets the T1 time (settling time for multiline messages) where
  - `{USECS}` is the delay time in microseconds. Capped between 2 and 1000000 (2 µs to 1 sec). Default: 10µs.
- `T1?` Returns the value (in decimal) of the time set by `T1 {USECS}`
- `T3 {USECS}` sets the T3 time (interface message accept time, or handshake time) where
  - `{USECS}` is the delay time in microseconds. Capped between 0 and 10000000 (10 secs). 0 means: no timeout. If you set it to a small value, data will be lost. Default: 0 (disabled).
- `T3?` Returns the value (in decimal) of the time set by `T3 {USECS}`

**Serial console**:

- `DEBUG {LEVEL}` selects the output on the serial console, like the menu's `d` command, where
  - `{LEVEL}` is 0 (disabled), 1 (enabled: received and transmitted data bytes, and going off and on the bus) or 2 (verbose: also remote/local and addressing changes). Other values are a parameter error.
  - The level is not saved: it returns to its default after a reset or power cycle. `*RST` does not change it. Tests 20 and 23 use it, so no menu step is needed after a reset.
- `DEBUG?` returns the current level (0-2).

The serial interface menu also gives control over some of these parameters, but is more fine grained for some, and without limit checking. It also allows debug output over the serial port.

## Building and flashing

Via platformio.

Other plaforms/build methods are also possible, there are few source files.

# IEEE488 Logic Analyzer connector

![image](/hw/ieee488_LA_connector/ieee488_LA_connector_3d.png)

# VISA Test tools

In `/tests/visatest`, there is a test suite (that can be used from automated test tools) for testing a wide range of things regarding VXI-11.2, VXI-11, Hislip and raw socket VISA communication.

It allows testing of a wide range of functionality. See the test options below.

It can be used on any VXI-11.2 compatible gateway, and on HiSLIP, VXI-11 and Socket VISA devices, on a range of IVI backends. It supports a range of devices (which can be extended rather easily). The only device however that supports all test cases is the above mentioned ieee488 device, via a gateway. Especially the EOS to EOI switching is something that is not easily found elsewhere.

Run `python3 tests/visatest --help` from the repository root to see which test
numbers use each option. The numbers are generated from the registered tests.
Abbreviated usage:

```text
python3 visatest -h

usage: python3 visatest [-h] [-t {vxi11,hislip,socket,gateway}] [-p PORT] [-a ADDRESSES] [-V {py,ni,keysight,rs}]
                        [-T TEST [TEST ...]] [-cs] [--protocol-gpib GPIB0::INTFC] [--fixture-console ADDRESS=PORT]
                        [--fixture-console-log DIRECTORY] [--fixture-debug]
                        [--gateway-interface GATEWAY_INTERFACE] [--gateway-pass-control-address ADDRESS]
                        [--gateway-isolated-bus] [--gateway-peer-server HOST]
                        [--gateway-evidence JSON] [--gateway-run-id GATEWAY_RUN_ID] [-L {DEBUG,INFO,WARNING,ERROR,CRITICAL}]
                        [--tshark INTERFACE DIRECTORY] [--tshark-gateway-side] [--logic-analyzer {manual,auto} DIRECTORY]
                        [--logic-analyzer-map JSON] [-o FILE] [--discover [id]]
                        [--info] [--attributes]
                        [device_ip]

Test VXI-11.2 gateways and other VISA devices

positional arguments:
  device_ip             Device or gateway IP for LAN tests 1–19, 23–27 and --attributes. Default: 192.168.7.116.

options:
  -h, --help            show this help message and exit
  -t, --type {vxi11,hislip,socket,gateway}
                        Device type for all tests and --attributes. Default: 'gateway'.
                        Raw-RPC tests 23–27 run only with 'gateway'.
  -p, --port PORT       Override the port for socket or HiSLIP connections in tests 1–19 and --attributes.
                        Default: 0 uses the transport default (socket: 5025; HiSLIP: 4880).
  -a, --addresses ADDRESSES
                        Bus addresses for all tests and --attributes. If you specify multiple addresses, separate them by ';' and surround the entire set with quotes. Default: 0.
                        Use 'primary,secondary' for extended addressing (required by test 22).
                        Examples: '1' or '1;2,0;2,1'. Ignored for socket; normally 0 for HiSLIP and VXI-11.
  -V, --visa-provider {py,ni,keysight,rs}
                        Select the VISA provider for tests 1–22, --discover and --attributes.
                        Default: system provider.
                        Use 'py' for pyvisa-py, 'ni' for NI-VISA, 'keysight' for Keysight VISA, 'rs' for R&S VISA.
                        Use --info or pyvisa-info to list available providers.
  -T, --test TEST [TEST ...]
                        One or more test numbers to run (separated by spaces). Valid values are 0, or 1..27.
                         0 All
                         1 Basic
                         2 End conditions: EOS
                         3 End conditions: EOI
                         4 End conditions: Count
                         5 End conditions: Chunk size
                         6 SRQ: individual early enable
                         7 SRQ: individual late enable
                         8 SRQ: individual, repeated
                         9 SRQ: single emitter
                        10 SRQ: multiple emitters
                        11 Long read
                        12 Long write
                        13 Delay: write
                        14 Delay: read
                        15 Delay: reply
                        16 Lock: upon open
                        17 Lock: after open
                        18 Trigger
                        19 Remote/Local
                        20 Protocol: REN clears lockout
                        21 Protocol: repeated serial poll RQS
                        22 Protocol: extended talker OSA
                        23 Gateway: raw VXI-11.2 P1 check: clear, trigger and remote/local
                        24 Gateway: raw VXI-11.2 P1 check: interrupts, SRQ and serial poll
                        25 Gateway: raw VXI-11.2 P1 check: locks, timeouts and ordering
                        26 Gateway: raw VXI-11.2 P1 check: errors, abort and disconnect recovery
                        27 Gateway: raw VXI-11.2 P0 checks
  -cs, --auto-chunk-size
                        Optional for long-transfer tests 11–12: adjust the chunk size for gateways that need it.
  --protocol-gpib GPIB0::INTFC
                        Required for local GPIB tests 20–22: select a dedicated bus (uses IFC and changes REN).
  --fixture-console ADDRESS=PORT
                        For REN lockout test 20, the trigger and remote/local observations in test 23,
                        and --fixture-console-log: map each fixture's 115200-baud serial console to its address,
                        exactly as given with -a. Repeat per fixture.
                        PORT is a serial device (e.g. /dev/cu.usbmodem1234 or COM3) or a pyserial URL; it does not use VISA.
                        Each console is opened once at startup to check it; a failure lists the serial ports found.
                        The tests select verbose console output with the fixture's DEBUG command, and restore it afterwards.
                        They then require the console to log an *IDN? exchange in full, which proves that the port is that
                        fixture's console and that no other program (such as a serial monitor) is reading it.
  --fixture-console-log DIRECTORY
                        Save the output of each --fixture-console during each selected test, as one timestamped log
                        per test and fixture. Off by default. Unless a test sets its own level or --fixture-debug is used,
                        the log reflects the fixture's current DEBUG level.
  --fixture-debug       For debugging only: temporarily set DEBUG 2 on identified firmware fixtures in tests
                        that do not set their own level (tests 20 and 23 manage their own).
                        Does not work on other instruments. Verbose output may change timing and cause test errors.
  --gateway-interface GATEWAY_INTERFACE
                        Select the gateway SICL interface for all tests. Default: gpib0.
  --gateway-pass-control-address ADDRESS
                        Required for the final Pass Control check in test 27: supply the peer controller address (0–30).
                        Restore control outside the suite before reuse.
  --gateway-isolated-bus
                        Required for live raw-RPC tests 23–27: confirm an isolated, quiescent fixture bus.
  --gateway-peer-server HOST
                        Optional for test 25: supply a second LAN server for the cross-server lock check.
  --gateway-evidence JSON
                        Supply a reviewed evidence manifest for tests 23–26; missing evidence leaves a check INCOMPLETE.
                        Each entry needs a capture file, observation and verdict; partial transfers also need accepted_bytes.
                        Partial counts and same-target order decoded from --logic-analyzer traces need no entry.
                          23: GPIB control commands/handshakes correlated with RPC requests and replies.
                          24: physical SRQ edges and serial polls correlated with LAN callbacks.
                          25: GPIB serialization, partial-write count and timeout-disable behavior or non-applicability.
                          26: GPIB partial counts, abort exclusions, device I/O faults, channel teardown and abort reply order.
                        TShark can supply the last two network observations; see the capture options below.
  --gateway-run-id GATEWAY_RUN_ID
                        Required with --gateway-evidence for tests 23–26. The manifest must match this run ID,
                        gateway host, GPIB interface and ordered device addresses. Not required for --tshark alone.
  --tshark INTERFACE DIRECTORY
                        Save one LAN pcapng per selected LAN test (1–19, 23–27). Off by default.
                        Tests 23–26 also check RPC calls in it. A client capture can establish disconnect-channels
                        in test 26, not gateway transmit order.
                        No LAN capture replaces physical GPIB traces, fixture observations or controlled fault tests.
  --tshark-gateway-side
                        Let test 26 verify from the capture the exact packet order at the gateway.
                        Use only with a gateway-link tap or an order-preserving mirror of the gateway port,
                        specifying otherwise may lead to false test results.
  --logic-analyzer {manual,auto} DIRECTORY
                        Trace the GPIB bus with a DSView logic analyzer (dsview-ctl) in each selected test. Off by default.
                        Saves one VCD per case of 23–26, per bus phase of 27 and per test otherwise.
                        Choose manual to start and set up DSView yourself, or auto to let the suite do it.
                        In tests 23–27, a trace that does not cover its operations leaves the check INCOMPLETE.
                        With sigrok-cli installed, the traces are decoded to check partial byte counts,
                        serialization, serial polls and control sequences automatically.
                        auto: the suite starts a headless DSView if none is running, selects the first analyzer,
                        sets stream mode, 16 channels, up to 20 MHz, at least 60 s and a 1.4 V threshold,
                        and quits DSView at the end if it started it.
  --logic-analyzer-map JSON
                        Override the analyzer wiring with a JSON object mapping each of the 16 signals
                        (ATN, SRQ, IFC, NDAC, NRFD, DAV, EOI, REN, DIO8, DIO7, DIO6, DIO5, DIO4, DIO3, DIO2, DIO1) to an analyzer channel.
                        Default: channels 0–15 in that order.
  -L, --log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}
                        Set logging verbosity for the runner, test modules and VISA backends. Default: INFO.
  -o, --log-file FILE   Write log messages to FILE instead of logging to the console.
  --discover [id]       Discover VISA devices and exit without running numbered tests. Uses --log-level and --visa-provider.
                        Specify 'id' to also query *IDN?; this may disturb older devices.
  --info                Show available VISA providers and exit without running numbered tests (equivalent to pyvisa-info).
  --attributes          Show VISA instrument attributes and exit without running numbered tests. Uses the VISA connection options.
```

Console and file logs use `timestamp - level - test number and title - message`.
Messages outside a numbered test use `-` in the test field.
Using `-o` overwrites an existing log file rather than appending to it.

### Test outcomes

| Outcome | Meaning |
| --- | --- |
| **Skipped (`SKIPPED`)** | The check does not apply to the selected resource type, for example SRQ over a raw socket. It provides no pass evidence. |
| **Succeeded (`OK` / `PASS`)** | The exercised checks passed and any required evidence was available. |
| **Failed (`FAIL` / `FAILED`)** | A check found an unexpected result, or an execution/cleanup error prevented successful completion. Investigate the reported error. |
| **Incomplete (`INCOMPLETE`)** | A required check could not be decided because setup or evidence was missing, for example a second fixture or a reviewed bus trace. Supply what the message requests; this is not a pass. |

On a gateway, test 1 (Basic) sends `*RST` to an identified `ieee488_device`
fixture before checking its error queue. This restores the fixture defaults
without changing its address. 

Skipped checks do not make the run unsuccessful, but reduce its coverage.
Incomplete checks prevent a full pass; unlike failed checks, they do not
establish that the tested behavior was wrong. If a VISA test logs an overall
`INCOMPLETE` result, look above it for the specific reason.
Tests 2–8 and 11 report `INCOMPLETE` for instruments without the required
command profile. Use a supported instrument, such as an `ieee488_device` fixture.
Tests 12–15 require an `ieee488_device` firmware fixture; if the fixture cannot
be confirmed at the configured address, they report `INCOMPLETE`.
Tests 9 and 10 require two distinct SRQ-capable instruments; with only one,
they are `INCOMPLETE`, including under `-T 0`. Test 19 issues Remote/Local
commands but cannot independently observe the resulting state, so successful
commands are also reported as `INCOMPLETE`. If REN control is unsupported, use
a backend and instrument that support it.

### Evidence files

Three optional captures save evidence for each selected test, in the directory given
with the option. All are off by default and can be combined. The file names start
with the test number, and the log names each file as it is created.

| Capture | Option | Tests | Files |
| --- | --- | --- | --- |
| LAN (TShark) | `--tshark INTERFACE DIRECTORY` | 1–19 and 23–27, which send LAN traffic. Tests 20–22 use local GPIB. | One `test-NN-<random>.pcapng` per test, filtered on the device or gateway IP. |
| GPIB bus (logic analyzer) | `--logic-analyzer {manual,auto} DIRECTORY` | All | One `test-NN-MM-<case>-<random>.vcd` per case of 23–26 and per bus phase of 27; one per whole test otherwise. `-incomplete.vcd` if the capture ended before its operations. |
| Fixture serial console | `--fixture-console-log DIRECTORY`, with `--fixture-console` | All | One `test-NN-console-<address>-<random>.log` per test and fixture, with the time of each line, in the run log's format. |

The files are saved whether a test passes or not. When a test fails or is
incomplete, the log says where its evidence is:

- In tests 23–26, each `FAIL` or `INCOMPLETE` case line ends with
  `[evidence: …]`. It names the case's own GPIB trace, the test's network
  capture and the console logs.
- After any test that fails or is incomplete, one line lists all of its
  evidence files. If there are none, it names the options that would have
  saved them.

The suite itself checks only some of these files: the TShark captures of tests
23–26, and the decoded VCDs of the
[cases listed below](#decoding-traces-with-sigrok-cli). In tests 1–22 and
27, the traces and captures support investigating a result; they don't change
it, and a trace that ended early is only reported. To correlate the files, use
the order of events: the console log and the run log share wall-clock times, but
the GPIB traces have their own clock.

Only tests 20 and 23 switch the fixture console to verbose output (`DEBUG 2`).
The other tests record it at the fixture's current debug level: set it to
`DEBUG 2` through the fixture's menu if those console logs should show
addressing, remote/local state and each received and sent byte.

These results need evidence that a person reviews:

| Test | Evidence to review |
| --- | --- |
| **19 — Remote/Local** | Always `INCOMPLETE`: the suite cannot observe the remote/local state. Check the `Remote`/`Local` lines in the console log (fixture at `DEBUG 2`) or the REN, ATN and GTL/LLO activity in the GPIB trace. |
| **23–26** | The `--gateway-evidence` entries that the suite cannot measure on your bench. See [Clearing `INCOMPLETE` gateway checks](#clearing-incomplete-gateway-checks) and [Creating evidence the suite cannot measure](#creating-evidence-the-suite-cannot-measure). `timeout-disable` (25) always needs one; `abort-reply-order` (26) needs one unless a gateway-side tap is used. |
| **27 — P0** | The GPIB traces, for the physical bus behavior that RPC replies cannot show (END, ATN/REN, IFC and Pass Control). The suite doesn't decode them. |
| **Power-on states** | A triggered capture you arm yourself; see [Manual traces for other tests](#manual-traces-for-other-tests). |

### Tests 20–22: local GPIB protocol

**Note: this is untested for now**

Use a local GPIB controller with a VISA `GPIB::INTFC` resource
(`--protocol-gpib`) that supports raw command and data transfers. Use a
dedicated bus: these tests pulse IFC and change REN. None requires a LAN
gateway or a second test device.

| Test | Device and connections required |
| --- | --- |
| **20 — REN clears lockout** | One device running this repository's firmware, plus its 115200-baud serial console, mapped to the device's address with `--fixture-console ADDRESS=PORT`. The test selects **verbose** debug output with the firmware's `DEBUG 2` command, checks that the console logs an `*IDN?` exchange in full, reads the remote/local state messages from that console, then restores the previous level. |
| **21 — Repeated serial-poll RQS** | One device running this firmware. It must respond to `*CLS` and `SRQ` and report RQS on two reads in the same serial poll. No serial console. |
| **22 — Extended talker OSA** | One device running this firmware, configured with a secondary address and with EOI enabled on replies. Pass `-a primary,secondary`. The test checks the firmware's `*IDN?` response after matching addressing. No serial console. |

If one of these tests is selected without its required interface, console, or
secondary address, it reports `INCOMPLETE`. The fixture consoles are opened
directly with pyserial (in `requirements.txt`), independently of the VISA
provider. A `--fixture-console` port that cannot be opened stops the run at
startup, with a list of the serial ports found.

Before observing a fixture, tests 20 and 23 send it `*IDN?` over GPIB and
require its console to log every received (`RX`) and sent (`TX`) byte of that
exchange. The reply contains the fixture's address, so this proves that the
port is that fixture's console. It also detects another program reading the
same port, such as a serial monitor: on macOS and Linux, each byte goes to only
one of the readers. Either fault makes the test `INCOMPLETE`, with the bytes
that were logged.

```sh
python3 tests/visatest -a 5,1 -T 20 21 22 \
  --protocol-gpib GPIB0::INTFC --fixture-console '5,1=/dev/cu.usbmodem1234'
```

### Tests 23–27: LAN gateway raw-RPC checks

Use `-L DEBUG` to log every outbound raw-RPC request, including portmapper
lookups. Each entry shows the program and procedure names, the procedure
payload length, and only the XDR-encoded procedure arguments in hex.
Binary payloads can make logs large.

**Note: this is partially tested for now**

All five tests need a VXI-11.2 gateway under test with a dedicated, quiescent
GPIB bus. Pass `--gateway-isolated-bus` even with `-T 0`; otherwise the
selected raw-RPC tests are **incomplete** without opening a connection.
A local `GPIB::INTFC` does not substitute for the gateway.
Tests 23 and 25–27 verify each configured device address with the fixture's
identity before checking behavior; a missing or different fixture is reported
as `INCOMPLETE`.

Use fixtures running this repository's firmware at distinct addresses:
the suite checks the firmware identity and relies on its specific commands
and responses. They need not be identical boards, but arbitrary GPIB
instruments will not substitute for these fixtures. List every fixture on
the bus with `-a`, except the Pass Control peer controller. Test 24 can
use a supported HP instrument as its second SRQ requester.

| Test | Firmware fixtures on the gateway bus | Additional hardware or connections |
| --- | --- | --- |
| **23 — Clear, trigger, remote/local** | Three fixtures for complete coverage. Two distinguish selected clear from universal clear and provide a target and an excluded peer for remote/local; the full trigger routing check needs two addressed listeners and a third excluded peer. | No second gateway. Give each fixture its own 115200-baud serial console (`--fixture-console ADDRESS=PORT`) for trigger and remote/local observations. The test selects verbose output with `DEBUG 2`, checks that each console logs an `*IDN?` exchange in full, and restores each fixture's previous level. |
| **24 — Interrupts, SRQ, serial poll** | One firmware fixture for the single-requester checks. For overlapping requests, add a second firmware fixture or an HP 66332A, 6634B, or 859x spectrum analyzer. | No second gateway or serial console. The gateway must be able to connect back to the test host for interrupt callbacks. |
| **25 — Locks, timeouts, ordering** | One firmware fixture for contention and staged transfers. | A second VXI-11 LAN server is needed **only** for the optional cross-server lock check (`--gateway-peer-server HOST`). Both servers must reach the **same physical fixture** at the same interface name and address; a second copy of the fixture does not test cross-server locking. No serial console. |
| **26 — Errors, abort, disconnect recovery** | One firmware fixture for slow transfers, abort and reconnect. | No second gateway or serial console. If a transfer finishes before the abort can be observed, a fixture that can pause at a byte boundary is needed for that check. |
| **27 — P0 conformance** | One fixture minimum. Add secondary-addressed fixtures if you want to exercise extended addressing. | No second gateway required. For the final Pass Control check, add an independently controlled GPIB controller on the same bus. It may be another gateway or a local GPIB controller capable of accepting and restoring control; it is **not** another device running this firmware. |

#### Clearing `INCOMPLETE` gateway checks

An `INCOMPLETE` result means the check could not be decided from this run; it
is not a pass. Add the missing setup or evidence below, then rerun the affected
test. Reviewed observations can be supplied with `--gateway-evidence`; each
entry needs a nonempty `capture`, `observation` and `verdict: "pass"`. Partial
transfer entries also need `accepted_bytes` counted from GPIB handshakes.
With `--logic-analyzer` and [sigrok-cli](#decoding-traces-with-sigrok-cli), the
suite decodes the bus itself and the partial-transfer and `same-target-order`
entries are no longer needed.
If an analyzer window ends before its operations, increase its duration or use
stream mode, then rerun; a VCD alone is not a reviewed evidence entry.

| Test | What is needed to complete an `INCOMPLETE` check |
| --- | --- |
| **23 — Control** | List 2 distinct fixtures for clear and 3 for full trigger routing with `-a`. Map each required fixture to its own serial console using `--fixture-console`. For the `control.*` entries, run with `--logic-analyzer` and sigrok-cli; otherwise review each bus/RPC trace against its request/XID and reply. |
| **24 — Interrupts** | Add a second addressed requester for overlapping SRQ; use IPv4 and allow gateway-to-host callbacks. For `interrupt.serial_poll_trace`, run with `--logic-analyzer` and sigrok-cli, or review SRQ edges and serial-poll/RQS. TShark needs one unambiguous flow including its SYN. |
| **25 — Ordering/timeouts** | Run with `--logic-analyzer` and sigrok-cli, or count partial-write handshakes in `accepted_bytes` and review overlapping calls and noninterleaved bus transfers. Stage a bounded timeout-disable stall/release or review why that facility is not applicable. |
| **26 — Recovery** | Run with `--logic-analyzer` and sigrok-cli, or count partial-transfer handshakes. Gate the peer mid-transfer and abort before the RPC timeout. For abort-reply order, capture at a gateway-side tap with `--tshark-gateway-side` or [provide reviewed evidence](#creating-evidence-the-suite-cannot-measure). |
| **27 — P0** | Pass Control needs `--gateway-pass-control-address` for a separate, independently controlled peer. The over-limit probe needs `maxRecvSize` below the 1 MiB safety cap. |

For optional LAN evidence, install Wireshark and select a capture interface
(`tshark -D`; on macOS the runner also finds TShark inside Wireshark.app).
For example, from the repository root:

```sh
python3 tests/visatest 192.168.7.133 -t gateway -V py -a 5 \
  --gateway-isolated-bus -T 26 --tshark en8 logs
```

Replace `en8` with your actual interface and `logs` with the capture directory.
With `-T 0` on a gateway, tests 1–19 and 23–27 are captured (see [Evidence files](#evidence-files)). Each gets a new
gateway-filtered pcapng, including on a test failure or safety stop. If you do not use this option, no TShark
installation is needed.

For a diagnostic rerun of test 27, use `-T 27 --tshark en8 logs`. Add
`--fixture-debug` with `--fixture-console ADDRESS=PORT` and `--fixture-console-log logs`
to save the verbose console output as well. Run again without `--fixture-debug` if
verbose logging changes the result.

#### GPIB bus traces with a logic analyzer

TShark only sees the LAN. Evidence about the GPIB bus itself (handshakes,
ATN/EOI/SRQ/IFC/REN and data bytes) needs a logic analyzer on the bus. With
`--logic-analyzer {manual,auto} DIRECTORY`, the suite drives a DreamSourceLab logic analyzer
through `dsview-ctl`, the command-line client of the DSView control interface.
Captures are off by default and independent of `--tshark`; use both to get the
LAN and the bus side of the same run.

##### When the logic analyzer is needed

| Test | Situation | What the bus trace must show |
| --- | --- | --- |
| **23 — Control** | Always for a full pass: every `control.*` evidence entry. The command sequence of each RPC is checked automatically when decoded; that the last handshake precedes the reply is measured with the fixture's `HOLDCMD`, without the analyzer. | Device/interface clear, trigger, remote and local: the addressed command bytes (ATN asserted); no bus action for a rejected interface call. |
| **24 — Interrupts, SRQ** | Always for a full pass: `interrupt.serial_poll_trace`. The poll sequence and the SRQ line are checked automatically when decoded. | SRQ edges (also with two requesters), the addressed serial poll (SPE, talk address, status byte, SPD) and RQS acknowledgement; no poll for the rejected interface poll (error 8). |
| **25 — Locking, ordering** | `same-target-order` and `partial-timeout-write` (both automatic when decoded); `timeout-disable` only if the gateway has such a facility. | Noninterleaved bus transfers for overlapping same-target calls; the number of data bytes accepted (DAV/NRFD/NDAC handshakes) before the write timed out. |
| **26 — Recovery** | `partial-timeout-read`, `partial-abort-read`, `partial-abort-write` (automatic when decoded). | Accepted data bytes before the timeout or abort, counted from handshakes, not copied from the RPC reply. `abort-exclusions` and `device-io-errors` are measured without the analyzer; `abort-reply-order` and `disconnect-channels` are LAN checks (TShark). |
| **27 — P0** | When you want bus evidence for what RPC replies cannot show. | Addressing and END (EOI with the last byte), Send Command bytes, ATN/REN control, IFC pulse, and with `--gateway-pass-control-address` the TCT command and the handoff. |
| **1–22** | Not needed for a verdict. Each test gets one trace, for investigating a result, mainly for 19 (remote/local), 20 (REN/LLO), 21 (serial poll/RQS) and 22 (extended talker, OSA). The suite doesn't decode it. | As required by the check you make. |

You don't need it for ordinary runs of tests 1–22, for LAN-only checks, or if
the manifest already holds reviewed traces from other equipment. A logic
analyzer doesn't measure electrical compliance (levels, rise times, loading);
use a scope for that. Power-on states (for example REN/IFC before the first
command) need a separately armed, triggered capture.

##### Installation

Use the DSView fork at <https://github.com/mrehkopf/DSView>: it adds the
control interface and `dsview-ctl`. Upstream DSView doesn't have them.

Follow the installation procedure mentioned there.

The runner looks for `dsview-ctl` on the PATH, then in
`/Applications/DSView.app/Contents/MacOS` and `/opt/homebrew/opt/dsview/bin`.
In automatic mode it starts the `DSView` next to `dsview-ctl` (or the one on
the PATH).

##### Decoding traces with sigrok-cli

DSView only acquires. To turn a VCD into GPIB bytes, the suite runs the
`ieee488` protocol decoder of [sigrok-cli](https://sigrok.org/wiki/Sigrok-cli)
(version 0.7 or later, with libsigrokdecode 0.5) on it. Your analyzer doesn't
need sigrok support: only the exported VCD is decoded.

```sh
brew install sigrok-cli          # macOS
sudo apt install sigrok-cli      # Debian/Ubuntu
```

On Windows, use the installer from <https://sigrok.org/wiki/Downloads>. Check
with `sigrok-cli -L | grep ieee488`. The runner looks for `sigrok-cli` on the
PATH, then in `/opt/homebrew/bin` and `/usr/local/bin`, and logs in preflight
whether it found it. sigrok-cli is optional: without it, captures are still
saved, and the checks below stay `INCOMPLETE` until a reviewed
`--gateway-evidence` entry covers them.

To export the decoded annotations from a `visatest` capture, run this from the
repository root:

```sh
tests/decode_vcd.sh tests/logs/test-01-01-Basic-example.vcd
```

The script uses `sigrok-cli` on the PATH and writes
`tests/logs/test-01-01-Basic-example.csv`: the same directory and base name as
the input, with a `.csv` extension. An existing CSV is replaced only after a
successful decode.
The columns are `start_s,end_s,command,data,eoi`, with one row per completed
GPIB byte. Times are in seconds from the start of the capture. `command` holds
the decoded text for an ATN byte; `data` holds it for a data byte. The other
column is empty. If sigrok has no decoded text for a byte, the script shows it
in hex (`0xNN`). `eoi` is `1` if a decoded EOI span covers the start of the
byte and `0` otherwise. A capture with no completed bytes produces only the
CSV header.

The suite decodes only cases with automated bus checks, after the case's
capture is saved. These checks are:

| Test | Case | Decoded check |
| --- | --- | --- |
| **23** | Each `… RPC reply=…` case | Device clear: SDC with only the device listening. Interface clear: DCL. Device trigger: GET with only the device listening. Interface trigger: GET to the listeners set up beforehand, unchanged. Device remote: LLO after the device was addressed to listen. Device local: GTL with only the device listening. Rejected interface remote/local: no interface message other than the suite's own UNL/UNT. |
| **24** | Full serial-poll byte and acknowledgement | The polls are exactly the device's status bytes 00, 41, 01, 00: RQS was acknowledged once, and the rejected interface poll (error 8) didn't poll. SRQ was asserted once, before the 41 poll, and released by it. |
| **24** | SRQ enable/channel gates | Each of the four polls finds SRQ asserted and releases it; SRQ was asserted once per request (5). |
| **24** | Two requesters | Checks the talker, status (RQS only for an HP peer) and SRQ before/after each of seven polls. A wrong or extra poll fails. If only a correct prefix is visible, missing polls fail when the trace shows the first requester's final `*CLS`; otherwise the trace is `INCOMPLETE`. Capture continues briefly after cleanup to include that marker. |
| **25** | Concurrent same-target I/O → `same-target-order` | The device talks the 32 expected bytes, with interface messages only between the two 16-byte reads. |
| **25** | Progressing write timeout → `partial-timeout-write` | Data bytes accepted by the device equal the RPC's partial count. |
| **26** | Read timeout, abort partial read/write → `partial-timeout-read`, `partial-abort-read`, `partial-abort-write` | Data bytes accepted on the bus equal the RPC's partial count. |

A decoded mismatch fails the case, also if the manifest says pass. A decoded
match makes the evidence entry unnecessary; if there is one anyway, it must
agree. The decoder doesn't show SRQ or REN levels: the suite reads those from
the VCD itself. The bus and LAN captures have no common clock, so the suite
ties them together in other ways:

- `control.*`: a fixture holds the handshake of the mapped command byte
  (`HOLDCMD`) for 100, 400 and 800 ms, in random order. The RPC reply must not
  come before each hold ends; the suite times it. Together with the decoded
  sequence, this replaces the entry. Rejected interface remote/local need only
  the decoded sequence.
- `interrupt.serial_poll_trace`: each callback already follows a Bus Status
  SRQ high. The decoded poll sequence and the three SRQ checks above replace
  the entry. With one requester, the two-requester check is `INCOMPLETE`.

The decoder sees only completed handshakes and doesn't check their timing.
Listener and talker state at the start of a capture is unknown, so checks rely
on addressing seen inside the capture. DSView writes VCDs with a 1 ns
timescale; the suite downsamples them back to the capture rate, so decoding takes about 0.4 s per second of capture instead of about 18 s.

##### Starting and stopping DSView

`--logic-analyzer`'s first argument chooses who starts, sets up and stops DSView:

- **`manual`** (default): you do. The runner never starts, selects, sets up or
  quits DSView; it only checks the setup and names the channels. Before a run:

  ```sh
  DSView --headless &        # or: DSView --control, to keep the window
  dsview-ctl devices         # the analyzer must be listed, not only the demo device
  dsview-ctl select 0        # if it isn't the current device
  dsview-ctl config          # options and choices of this analyzer
  dsview-ctl set operation_mode="Stream Mode" samplerate=20M duration=60s vth=1.4
  dsview-ctl channels
  ```

  and afterwards `dsview-ctl quit`. Check the option names and choices with
  `dsview-ctl config`; they depend on the model. 20 MHz resolves GPIB
  handshakes. The duration must cover the longest test case: timeout cases run
  for several seconds, so prefer stream mode or a long buffer. The runner uses
  whatever DSView is set to and logs it.

- **`auto`**: the runner does all of the above before any test traffic:
  - If no DSView serves the control socket, it starts `DSView --headless`
    and waits up to 30 s for it. If one is already running (for example with
    its window open), it uses that one.
  - If the current device isn't an analyzer, it selects the first connected
    analyzer, waiting up to 30 s for DSView to find it.
  - It applies these settings, choosing among those the analyzer offers:
    stream mode (buffer mode with "Upload captured data" if there is no stream
    mode), a channel mode that enables 16 channels, the highest sample rate up
    to 20 MHz, the shortest duration of at least 60 s (else the longest one),
    and a 1.4 V threshold (`5.0V Level` on older models). DSView stores them in
    the analyzer's profile, as GUI changes are.
  - At the end of the run, also after a failure, `sys.exit` or Ctrl-C, it
    quits the DSView it started, which releases the analyzer. A DSView that was
    already running is left running; quit it before the run (`dsview-ctl quit`)
    if the suite should also shut it down afterwards. It can't change the device mode: an
    analyzer left in oscilloscope mode still stops the run.

  ```sh
  python3 tests/visatest 192.168.7.133 -t gateway -a 5 --gateway-isolated-bus -T 26 \
    --logic-analyzer auto logs
  ```

##### Connecting the analyzer

Default wiring: 16 analyzer channels, in this order. Connector pins are those
of the standard 24-pin IEEE-488 connector.

| Analyzer channel | Signal | Connector pin | | Analyzer channel | Signal | Connector pin |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | ATN | 11 | | 8 | DIO8 | 16 |
| 1 | SRQ | 10 | | 9 | DIO7 | 15 |
| 2 | IFC | 9 | | 10 | DIO6 | 14 |
| 3 | NDAC | 8 | | 11 | DIO5 | 13 |
| 4 | NRFD | 7 | | 12 | DIO4 | 4 |
| 5 | DAV | 6 | | 13 | DIO3 | 3 |
| 6 | EOI | 5 | | 14 | DIO2 | 2 |
| 7 | REN | 17 | | 15 | DIO1 | 1 |

- Connect analyzer ground to logic ground, pin 24 (pins 18–23 are the
  twisted-pair returns, pin 12 is the shield).
- Tap the bus side, for example with a stacked connector or a breakout
  between cable and fixture. Don't probe the MCU side of the SN75160/SN75161
  transceivers on this board: those signals have other levels and direction
  semantics.
- Connect only analyzer inputs and ground. Don't connect any analyzer output,
  clock output or supply to the bus.
- The bus uses 5 V TTL levels (low ≤ 0.8 V, high ≥ 2.0 V): set the threshold
  around 1.4 V and check that your analyzer's inputs tolerate 5 V.
- All signals are active low: a low level means asserted (true). Traces keep
  the raw levels. To read a data byte, invert DIO1 (bit 0) to DIO8 (bit 7).

For different wiring, pass `--logic-analyzer-map FILE` with a JSON object
that maps all 16 signal names to distinct channel numbers, for example:

```json
{"ATN": 0, "SRQ": 1, "IFC": 2, "NDAC": 3, "NRFD": 4, "DAV": 5, "EOI": 6, "REN": 7,
 "DIO8": 8, "DIO7": 9, "DIO6": 10, "DIO5": 11, "DIO4": 12, "DIO3": 13, "DIO2": 14, "DIO1": 15}
```

A missing, unknown or duplicate signal, a shared channel or a channel that the
analyzer doesn't have stops the run before any test traffic.

##### Running

```sh
python3 tests/visatest 192.168.7.133 -t gateway -a 5 --gateway-isolated-bus -T 26 \
  --tshark en8 logs --logic-analyzer manual logs
```

- **Preflight**, before any test traffic: in automatic mode DSView is first
  started, the analyzer selected and set up (see
  [Starting and stopping DSView](#starting-and-stopping-dsview)). Then DSView
  must be reachable, the current
  device must be an analyzer (not the demo device or a data file) in logic
  mode, idle, and able to enable 16 channels. The runner then enables exactly
  the mapped channels and names them after the signals. DSView keeps this in
  the analyzer's profile.
- **Captures:** tests 23–26 get one capture per case and test 27 one per bus
  phase (device-link I/O per address, interface-link I/O, Send Command, ATN/REN,
  IFC and Pass Control). Other tests get one capture for the whole test. Each
  capture starts at once (the trigger is ignored) about 0.2 s before the case
  and is stopped after it. It is saved as
  `DIRECTORY/test-NN-MM-<case>-<random>.vcd`, and the log names the file with
  its case.
- **Coverage:** if the capture ended by itself before the case finished
  (duration or buffer exhausted), the file is kept as `...-incomplete.vcd` and
  a passing case becomes `INCOMPLETE`. A failing case stays failed. In tests
  1–22, an early end is only reported: long tests, such as the long reads and
  writes, can need a longer duration or stream mode.
- **Errors:** if `dsview-ctl` fails, the runner stops with exit code 1 after the
  case's own cleanup. A tool failure while a case is already failing is logged
  without hiding that failure.

A saved trace is an acquisition, not a verdict. The checks
[decoded with sigrok-cli](#decoding-traces-with-sigrok-cli) are automatic;
for the others, open the VCD (for example in
PulseView or GTKWave), review it, and record the result in the
`--gateway-evidence` manifest: set `capture` to the VCD and, for partial
transfers without decoding, `accepted_bytes` to the number of DAV handshakes accepted. The
analyzer and the LAN capture don't share a clock: correlate them by sequence
(the bus activity between an RPC call and its reply), not by absolute time.

##### Manual traces for other tests

For a capture that starts at a bus event, such as a power-on check, arm a
triggered capture yourself (without `--logic-analyzer`), then start the test or
the power-up in another terminal:

```sh
dsview-ctl trigger 0=falling --position 10    # first ATN assertion
dsview-ctl capture -o logs/test-20.vcd        # waits for the trigger, then exports
dsview-ctl trigger --clear                    # afterwards: DSView keeps the trigger
```

Trigger on channel 2 (IFC) or 7 (REN) for power-on states.

#### Creating evidence the suite cannot measure

After the steps above, only these checks can still need a reviewed entry.
Each needs equipment or knowledge the suite can't have:

- **`abort-reply-order` (26)**: the order in which the gateway *sends* the
  abort reply and the original error-23 reply. A capture on the test host shows
  arrival order on two connections, which the network can reorder. Put a tap
  or an order-preserving mirror port on the gateway's own link and run with
  `--tshark IFACE --tshark-gateway-side`. Without that, capture there with any
  tool and find the two `device_abort` exchanges (an aborted read and an
  aborted write, from the log's XIDs). Record pass if, for both, the abort
  reply frame comes before the original call's reply.
- **`timeout-disable` (25)**: whether the gateway has a LAN-accessible way to
  disable its I/O timeout. No RPC reveals this. From the gateway's manual or
  configuration pages, record that there is no such facility. If there is,
  enable it, start a read from a fixture with `DELAYRD 30000`, show that the
  read waits beyond the normal timeout, then release it with `device_clear` or
  `*RST`, and show that a following `*IDN?` works. The capture can be a screen
  recording or a log.
- **`interrupt.serial_poll_trace` with one requester (24)**: add a second
  fixture or a supported HP instrument with `-a`, which lets the suite check
  overlapping requests itself. Otherwise review an SRQ trace of two
  instruments requesting service at the same time.
- **`disconnect-channels` (26)**: run with `--tshark`; reviewed evidence is
  only needed without TShark.

#### Evidence needed for a pass

| Test | What the reviewed evidence must show |
| --- | --- |
| **23 — Control** | Without a decoded trace or `HOLDCMD` firmware: for each `control.{clear,trigger,remote,local}.{device,interface}` entry, correlate the RPC with the addressed GPIB commands and show that the last handshake preceded the reply, or that a rejected call caused no bus action. Fixture-effect checks separately need the peers and consoles listed above. |
| **24 — SRQ** | Without a decoded trace or a second requester: for `interrupt.serial_poll_trace`, correlate LAN callbacks with physical SRQ edges (including overlapping requesters), the addressed serial poll and RQS acknowledgement. Show that the rejected interface poll (error 8) caused no GPIB poll. |
| **25 — Ordering and timeouts** | Without a decoded trace: for `same-target-order`, show overlapping LAN calls but noninterleaved GPIB transfers, and for `partial-timeout-write`, count accepted GPIB data bytes. For `timeout-disable`, document the LAN facility and a bounded stall, release and recovery, or why the facility is not applicable. |
| **26 — Recovery** | Without a decoded trace, count accepted GPIB bytes for `partial-timeout-read`, `partial-abort-read` and `partial-abort-write`. `abort-exclusions` is measured when an abort cancels a transfer: the suite queues `device_readstb`, `device_enable_srq`, `device_unlock` and another link's `destroy_link` behind it, and none may be cancelled. `device-io-errors` is measured with the fixture's `OFFBUS`: a write must return error 17 well within its timeout, and a read or serial poll must return 17 or a timeout (15), never success. Trigger and clear are only logged: a controller may complete a command byte without acceptors. The two network checks below also need evidence. |

**`--tshark-gateway-side` changes only test 26's `abort-reply-order` check.** Make sure to enable it only if the `--tshark` designated interface is directly connected to the gateway, in such a way that packet order is respected. Failure to do so can produce a misleading verdict.

- `disconnect-channels`: an ordinary `--tshark` capture can establish teardown of the abort and interrupt channels after both core close and reset, and absence of stale callbacks during a fresh SRQ. The gateway-side flag is **not** needed.
- `abort-reply-order`: for **both** an aborted read and an aborted write, the gateway must send the abort reply before the original operation's error-23 reply. With a gateway-link tap or an order-preserving mirror of its port, the flag lets the suite verify this automatically instead of requiring a separately reviewed trace. Full visibility at the client shows arrival order, not gateway send order.

Without TShark, provide both network observations in the manifest. With TShark, only conclusive measurements replace those entries; missing evidence leaves a check `INCOMPLETE`, and a reviewed pass cannot override a measured failure. Neither capture option waives any GPIB or fixture requirement.

Pass reviewed evidence with `--gateway-evidence FILE --gateway-run-id ID`. The JSON must match the run ID, host, GPIB interface and **ordered** addresses. Each observation needs a `capture` path to a nonempty file (relative paths resolve from the manifest), an `observation` describing what was seen, and a `verdict` of `pass` or `fail`. The four partial-transfer entries also need `accepted_bytes`: a nonnegative integer counted from GPIB handshakes, not copied from the RPC reply. With a decoded trace, these entries and `same-target-order` can be left out. See the [manifest example](docs/VXI-11_GATEWAY_RAWRPC_PLAN.md#optional-tshark-capture).

For a mixed bench, run test 24 separately (for example, `-a '5;7' -T 24`).
It identifies instruments only at the listed addresses; it does not scan
the bus. The HP peer's status and SRQ configuration are changed during the test.

Example P1 run:

```sh
python3 tests/visatest 192.0.2.10 --type gateway -a '5;6;7' -T 23 24 25 26 \
  --gateway-isolated-bus --fixture-console '5=COM3' \
  --fixture-console '6=COM4' --fixture-console '7=COM5'
```

Test 27 is P0 and is last in the numbered sequence because Pass Control can
leave the gateway without control of the bus. Example with a peer controller
at GPIB address 21:

```sh
python3 tests/visatest 192.0.2.10 --type gateway -a 5 -T 27 \
  --gateway-isolated-bus --gateway-pass-control-address 21
```

The checks issue interface-link commands including REN changes, address
changes, IFC and (when `--gateway-pass-control-address` is supplied) Pass
Control. They also send fixture-specific `RAW?`/`RAWRD?` binary test messages.
Test 27 compares each fixture's reported address and probes an unused secondary
at each extended primary. Keep other devices from asserting SRQ during this run.
For a multi-interface gateway, repeat the run on each fixture bus with
`--gateway-interface gpibN`; the test queries, but does not drive, preceding interfaces.
Replace `21` with the peer controller's actual primary address, distinct from
the gateway's and all fixture addresses. The external controller must restore
the bus before reuse. Without the Pass Control option,
the suite reports that complete P0 checks were not run. Do not use this mode
on a production bus. Bus-level signal effects still need a GPIB analyzer
(see [GPIB bus traces with a logic analyzer](#gpib-bus-traces-with-a-logic-analyzer));
LAN RPC replies alone do not prove the physical TCT/IFC/ATN/EOI behavior.

To run the gateway unit tests without hardware, use `python3 -m unittest discover -s tests/unit` from the repository root.

## Linting before each commit

[Ruff](https://docs.astral.sh/ruff/) checks and formats the Python test suite,
with its default rules and the settings in [pyproject.toml](pyproject.toml).
Passing both checks is mandatory before every commit: the versioned hook
[.githooks/pre-commit](.githooks/pre-commit) runs `ruff check` and
`ruff format --check` on the staged files and blocks the commit if either fails.
Git does not enable versioned hooks automatically, so enable it once per clone:

```sh
pip install -r requirements.txt   # installs ruff into .venv
git config core.hooksPath .githooks
```

The hook uses `.venv/bin/ruff` if present, otherwise `ruff` on the `PATH`.
It checks what will be committed (the index), not the working tree. To fix
reported issues, run `ruff check --fix .` and `ruff format .` from the
repository root, then stage the result. Ruff also formats the Python code
blocks in Markdown files. Use `# noqa: RULE` only where a rule conflicts with
deliberate behaviour, and say why. For example, the broad `except Exception`
handlers that report any VISA backend failure as a test failure carry
`# noqa: BLE001`.

# TODO

- Test cases to add/complete:
  - concurrent gateways
  - secondary addresses
  - ppoll
- In some cases, on very large reads, when using NI-VISA and my own custom gateway (not public yet), I need to set `inst.chunk_size = ...`, whereas on E5810A I do not need that. You can automatically adapt the chunk size to be bigger than the expected data, via the `--auto-chunk-size` command line parameter to the test script.
- Maybe: Allow it to support multiple addresses, and have independent SCPI handlers. That risks being messy though, since the state machine is geared towards a single address, especially around the SPAS state and the SRQ message handling.
- Add support for parallel polling control commands to the device
  - `*IST?` Individual Status Query?
  - `*PRE` Parallel Poll Register Enable Command
  - `*PRE?` Parallel Poll Register Enable Query
- complete [VXI-11.2 compliance](/docs/VXI-11_GATEWAY_TRACEABILITY.md)
- streamline documentation


# AI disclaimer

Copilot was used to help check validity against the IEEE 488.1 documents in the `docs` directory.
