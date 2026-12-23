import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_gpib_decode import (
    GpibTrace,
    Poll,
    accepted_read,
    accepted_write,
    decode,
    parse,
    read_levels,
    serialized_reads,
    sigrok_cli,
)
from gateway_logic_analyzer import (
    DEFAULT_CHANNELS,
    SIGNALS,
    LogicAnalyzer,
    LogicAnalyzerError,
    load_channel_map,
)
from gateway_p1_common import P1Bench
from gateway_rawrpc import IncompleteTest


class FakeDSView:
    """Models the dsview-ctl replies used by the runner (doc/control-interface.md of mrehkopf/DSView)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.device = {"name": "DSLogic U3Pro16", "type": "hardware", "mode": "logic"}
        self.state = "idle"
        self.channels = list(range(16))
        self.ends_early = False
        self.has_data = True
        self.fail: dict[str, int] = {}
        self.reachable = True
        self.devices = [self.device]
        self.modes: dict[str, int] = {}
        self.values: dict[str, object] = {}

    def __call__(self, args, **_kwargs):
        method, params = args[-2], json.loads(args[-1])
        self.calls.append((method, params))
        if not self.reachable:
            return subprocess.CompletedProcess(
                args, 3, "", json.dumps({"message": "DSView isn't running"})
            )
        if method in self.fail:
            return subprocess.CompletedProcess(
                args, self.fail[method], "", json.dumps({"message": f"{method} failed"})
            )
        result = self.reply(method, params)
        return subprocess.CompletedProcess(args, 0, json.dumps(result), "")

    def status(self, stopped=False):
        st = {"state": self.state, "has_data": self.state == "idle" and self.has_data}
        if st["has_data"]:
            st.update(samples=4096.0, samplerate=10e6, duration=4096 / 10e6)
        if stopped:
            st["stopped"] = True
        return st

    def reply(self, method, params):
        if method == "server.info":
            return {"device": self.device, "state": self.state}
        if method == "channel.list":
            limit = self.modes.get(self.values.get("channel_mode"), len(self.channels))
            return {
                "channels": [
                    {"index": i, "name": str(i), "enabled": True} for i in self.channels
                ],
                "max_enabled": limit,
            }
        if method == "device.list":
            return {
                "devices": [
                    {
                        "index": i,
                        "name": d["name"],
                        "unique_id": str(i),
                        "active": d is self.device,
                    }
                    for i, d in enumerate(self.devices)
                ]
            }
        if method == "device.select":
            self.device = self.devices[params["index"]]
            return {"device": self.device}
        if method == "config.list":
            return {
                "options": [
                    {"key": "samplerate", "choices": [1e6, 5e6, 20e6]},
                    {
                        "key": "duration",
                        "choices": [1.0, 10.0, 100.0, 1000.0],
                        "rle_choices": [1000.0],
                    },
                    {
                        "key": "operation_mode",
                        "choices": ["Buffer Mode", "Stream Mode"],
                    },
                    {"key": "channel_mode", "choices": list(self.modes)},
                    {
                        "key": "stop_option",
                        "choices": ["Stop immediately", "Upload captured data"],
                    },
                    {"key": "vth", "type": "number"},
                ]
            }
        if method == "config.set":
            self.values.update(params)
            return {"applied": params, "values": self.values}
        if method == "server.quit":
            self.reachable = False
            return {"quitting": True}
        if method in ("channel.set", "config.get"):
            return {"values": {"samplerate": 10e6, "operation_mode": "Stream Mode"}}
        if method == "capture.start":
            self.state = "running"
            st = self.status()
            if self.ends_early:
                self.state = "idle"
            return st
        if method == "capture.status":
            return self.status()
        if method == "capture.stop":
            self.state = "idle"
            return self.status(stopped=True)
        if method == "export":
            Path(params["path"]).write_text("$timescale 100 ns $end\n")
            return {"path": params["path"], "samples": 4096}
        raise AssertionError(method)

    def methods(self):
        return [method for method, _ in self.calls]


class FakeProcess:
    def __init__(self, dsview, exits=None):
        self.dsview, self.exits, self.pid, self.waited = dsview, exits, 4242, False

    def poll(self):
        if self.exits is None:
            self.dsview.reachable = True
        return self.exits

    def wait(self, timeout=None):
        self.waited = True
        return 0


class ChannelMapTests(unittest.TestCase):
    def write(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            self.addCleanup(Path(handle.name).unlink)
            handle.write(text)
        return handle.name

    def test_default_is_the_reference_wiring(self):
        self.assertEqual(
            load_channel_map(None),
            {
                "ATN": 0,
                "SRQ": 1,
                "IFC": 2,
                "NDAC": 3,
                "NRFD": 4,
                "DAV": 5,
                "EOI": 6,
                "REN": 7,
                "DIO8": 8,
                "DIO7": 9,
                "DIO6": 10,
                "DIO5": 11,
                "DIO4": 12,
                "DIO3": 13,
                "DIO2": 14,
                "DIO1": 15,
            },
        )

    def test_override_must_map_each_signal_to_its_own_channel(self):
        shifted = {name: channel + 16 for name, channel in DEFAULT_CHANNELS.items()}
        self.assertEqual(load_channel_map(self.write(json.dumps(shifted))), shifted)
        bad = {
            "duplicate signal": '{"ATN": 0, ' + json.dumps(DEFAULT_CHANNELS)[1:],
            "missing DIO1": json.dumps(
                {k: v for k, v in DEFAULT_CHANNELS.items() if k != "DIO1"}
            ),
            "unknown CLK": json.dumps({**DEFAULT_CHANNELS, "CLK": 16}),
            "more than one signal": json.dumps({**DEFAULT_CHANNELS, "DIO1": 0}),
            "nonnegative integer": json.dumps({**DEFAULT_CHANNELS, "REN": True}),
            "JSON object": json.dumps(list(SIGNALS)),
        }
        for message, text in bad.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                load_channel_map(self.write(text))


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory)
        self.dsview = FakeDSView()
        self.analyzer = LogicAnalyzer(
            self.directory,
            dict(DEFAULT_CHANNELS),
            runner=self.dsview,
            executable="dsview-ctl",
            arm_delay=0,
        )
        self.analyzer.group = 23

    def test_preflight_labels_mapped_channels_and_refuses_unusable_setups(self):
        self.analyzer.preflight()
        self.assertIn(("channel.set", {"enabled": list(range(16))}), self.dsview.calls)
        self.assertIn(("channel.set", {"index": 15, "name": "DIO1"}), self.dsview.calls)
        self.assertNotIn("capture.start", self.dsview.methods())
        for change, message in (
            (lambda d: d.device.update(type="demo"), "select the connected analyzer"),
            (lambda d: setattr(d, "state", "running"), "let the current capture"),
            (lambda d: setattr(d, "channels", list(range(8))), "no channel"),
        ):
            dsview = FakeDSView()
            change(dsview)
            analyzer = LogicAnalyzer(
                self.directory, dict(DEFAULT_CHANNELS), runner=dsview, executable="x"
            )
            with (
                self.subTest(message),
                self.assertRaisesRegex(LogicAnalyzerError, message),
            ):
                analyzer.preflight()
            self.assertNotIn("channel.set", dsview.methods())

    def test_window_stops_its_running_capture_and_exports_a_complete_trace(self):
        with self.analyzer.window("B.6.27 read timeout") as window:
            self.assertEqual(self.dsview.methods()[-1], "capture.start")
        self.assertEqual(
            self.dsview.methods()[-3:], ["capture.status", "capture.stop", "export"]
        )
        self.assertTrue(window.complete)
        self.assertRegex(window.path.name, r"^test-23-01-B-6-27-read-timeout-.*\.vcd$")
        self.analyzer.require(window)

    def test_capture_that_ended_before_the_operations_is_kept_but_incomplete(self):
        self.dsview.ends_early = True
        with self.analyzer.window("overlap") as window:
            pass
        self.assertNotIn("capture.stop", self.dsview.methods())
        self.assertTrue(window.path.name.endswith("-incomplete.vcd"))
        with self.assertRaisesRegex(IncompleteTest, "before the operations finished"):
            self.analyzer.require(window)
        self.dsview.ends_early, self.dsview.has_data = False, False
        with self.analyzer.window("no data") as window:
            pass
        self.assertIsNone(window.path)
        self.assertIn("no captured data", window.reason)

    def test_tool_failure_never_masks_the_tests_own_failure(self):
        self.dsview.fail["export"] = 1
        with (
            self.assertRaisesRegex(AssertionError, "bus check"),
            self.analyzer.window("failing"),
        ):
            raise AssertionError("bus check")
        with (
            self.assertRaisesRegex(LogicAnalyzerError, "export failed"),
            self.analyzer.window("passing"),
        ):
            pass
        self.assertEqual(list(self.directory.iterdir()), [])
        self.dsview.fail = {"capture.start": 3}
        ran = []
        with (
            self.assertRaisesRegex(LogicAnalyzerError, "--control or --headless"),
            self.analyzer.window("not started"),
        ):
            ran.append(True)
        self.assertEqual(ran, [])

    def auto(self, process_exits=None):
        launched = []

        def launch(args, **kwargs):
            launched.append(args)
            return FakeProcess(self.dsview, process_exits)

        analyzer = LogicAnalyzer(
            self.directory,
            dict(DEFAULT_CHANNELS),
            runner=self.dsview,
            executable="dsview-ctl",
            control="auto",
            launcher=launch,
            dsview="DSView",
            poll_interval=0,
        )
        return analyzer, launched

    def test_auto_starts_selects_configures_and_quits_dsview(self):
        demo = {"name": "Demo Device", "type": "demo", "mode": "logic"}
        self.dsview.devices = [demo, self.dsview.device]
        self.dsview.device = demo
        self.dsview.reachable = False
        self.dsview.modes = {
            "Use 32 Channels (Max 10MHz)": 8,
            "Use 16 Channels (Max 20MHz)": 16,
        }
        self.dsview.values["channel_mode"] = "Use 32 Channels (Max 10MHz)"
        analyzer, launched = self.auto()
        analyzer.preflight()
        self.assertEqual(launched, [["DSView", "--headless"]])
        self.assertEqual(self.dsview.device["type"], "hardware")
        self.assertEqual(
            self.dsview.values,
            {
                "operation_mode": "Stream Mode",
                "channel_mode": "Use 16 Channels (Max 20MHz)",
                "stop_option": "Upload captured data",
                "vth": 1.4,
                "samplerate": 20e6,
                "duration": 100.0,
            },
        )
        self.assertIn(("channel.set", {"index": 15, "name": "DIO1"}), self.dsview.calls)
        process = analyzer.process
        analyzer.close()
        self.assertEqual(self.dsview.methods()[-1], "server.quit")
        self.assertTrue(process.waited)
        analyzer.close()
        self.assertEqual(self.dsview.methods().count("server.quit"), 1)

    def test_auto_leaves_a_running_dsview_running_and_reports_a_failed_start(self):
        analyzer, launched = self.auto()
        analyzer.preflight()
        analyzer.close()
        self.assertEqual(launched, [])
        self.assertNotIn("server.quit", self.dsview.methods())
        self.dsview.reachable = False
        analyzer, launched = self.auto(process_exits=2)
        with self.assertRaisesRegex(
            LogicAnalyzerError, "another DSView serves the control socket"
        ):
            analyzer.preflight()
        self.assertIsNone(analyzer.process)

    def test_bench_case_requires_a_covering_trace_but_keeps_failures(self):
        bench = P1Bench(None, "gw", "gpib0", ["1"], {})
        bench.logic = self.analyzer
        bench.case("pass", lambda: None)
        self.dsview.ends_early = True
        bench.case("uncovered pass", lambda: None)

        def fail():
            raise AssertionError("wrong")

        bench.tshark = unittest.mock.Mock(path=Path("net.pcapng"))
        bench.console_streams = {"1": unittest.mock.Mock(path=Path("console-1.log"))}
        with self.assertLogs("gateway_rawrpc", level="ERROR") as logs:
            bench.case("uncovered failure", fail)
        self.assertEqual(
            (bench.report.passed, bench.report.incomplete, bench.report.failed),
            (1, 1, 1),
        )
        self.assertEqual(len(self.analyzer.windows), 3)
        # A failure names the case's own trace and the test's network capture and console logs.
        self.assertIn(
            f"FAIL uncovered failure: wrong [evidence: GPIB trace {self.analyzer.windows[2].path}; "
            "network capture net.pcapng; console 1 log console-1.log]",
            logs.output[0],
        )


def sigrok_output(*items):
    """sigrok-cli ieee488 annotations: "/xx" is an ATN byte, a trailing "!" adds an EOI span."""
    lines = []
    for n, item in enumerate(items):
        start = 100 * n
        lines.append(f"{start}-{start + 50} ieee488-1: {item.rstrip('!')}")
        if item.endswith("!"):
            lines.append(f"{start - 5}-{start + 50} ieee488-1: EOI")
    return "\n".join(lines) + "\n"


def trace(*items, srq=None):
    """A decoded trace; `srq` lists (sample, level) SRQ changes, item n spanning samples 100n to 100n + 50."""
    return GpibTrace(
        Path("t.vcd"),
        parse(sigrok_output(*items)),
        levels=None if srq is None else {"SRQ": srq},
    )


def handshake_vcd(path, frames):
    """A 1 ns VCD of (atn, eoi, byte[, srq]) frames on the reference wiring, sampled at 20 MHz like DSView exports.

    An optional SRQ level is set as each frame's data is put on the bus, before DAV.
    """
    ids = {name: chr(33 + i) for i, name in enumerate(SIGNALS)}
    lines = ["$timescale 1 ns $end", "$scope module top $end"]
    lines += [f"$var wire 1 {ids[name]} {name} $end" for name in SIGNALS]
    lines += ["$upscope $end", "$enddefinitions $end"]
    t = 0

    def change(**levels):
        nonlocal t
        lines.append(f"#{t}")
        lines.extend(f"{level}{ids[name]}" for name, level in levels.items())
        t += 1000

    change(**{name: 1 for name in SIGNALS})
    for atn, eoi, value, *srq in frames:
        dio = {f"DIO{bit + 1}": 0 if value >> bit & 1 else 1 for bit in range(8)}
        dio.update({"SRQ": 0 if srq[0] else 1} if srq else {})
        change(ATN=0 if atn else 1, EOI=0 if eoi else 1, NDAC=0, **dio)
        change(DAV=0)
        change(NDAC=1, NRFD=0)
        change(DAV=1)
        change(NRFD=1, EOI=1)
    change(ATN=1)
    path.write_text("\n".join(lines) + "\n")


class GpibDecodeTests(unittest.TestCase):
    def test_decode_downsamples_to_the_capture_rate_and_tracks_addressing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "t.vcd"
            path.write_text("$timescale 1 ns $end\n$enddefinitions $end\n")
            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(
                    args,
                    0,
                    sigrok_output(
                        "/3f",
                        "/40",
                        "/25",
                        "52",
                        "41",
                        "57",
                        "3f",
                        "20!",
                        "/3f",
                        "/5f",  # write "RAW? " to 5
                        "/18",
                        "/45",
                        "41!",
                        "/19",
                        "/5f",  # serial poll of 5: RQS and MAV
                        "/3f",
                        "/40",
                        "/25",
                        "/68",
                        "04",
                        "/3f",
                    ),
                )  # data to 5,8 only

            result = decode(path, 20e6, executable="sigrok-cli", runner=runner)
        self.assertIn("vcd:downsample=50:skip=0", calls[0])
        self.assertIn("ieee488:dio1=DIO1", calls[0][calls[0].index("-P") + 1])
        self.assertEqual(bytes(b.value for b in result.sent_to("5")), b"RAW? ")
        self.assertTrue(result.sent_to("5")[-1].eoi)
        self.assertEqual(result.polls(), [((5, None), 0x41)])
        self.assertEqual(bytes(b.value for b in result.sent_to("5,8")), b"\x04")
        self.assertEqual(result.commands()[-1], (0x3F, frozenset()))

    def test_missing_tool_or_failed_decode_leaves_checks_incomplete(self):
        failed = lambda args, **kw: subprocess.CompletedProcess(
            args, 1, "", "vcd: parse error"
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "t.vcd"
            path.write_text("")
            with self.assertRaisesRegex(IncompleteTest, "parse error"):
                decode(path, 20e6, executable="sigrok-cli", runner=failed)
            with (
                unittest.mock.patch(
                    "gateway_gpib_decode.sigrok_cli", return_value=None
                ),
                self.assertRaisesRegex(IncompleteTest, "sigrok-cli not found"),
            ):
                decode(path, 20e6)

    def test_line_levels_are_read_from_dsview_vcd_value_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "t.vcd"
            path.write_text(
                '$timescale 1 ns $end\n$var wire 1 ! ATN $end\n$var wire 1 " SRQ $end\n'
                '$enddefinitions $end\n#0 1! 1"\n#150 0" 0!\n#200 0"\n#400 x"\n'
            )
            self.assertEqual(
                read_levels(path, {"SRQ", "REN"}), {"SRQ": [(0, 1), (150, 0), (400, 1)]}
            )
            self.assertEqual(
                GpibTrace(path, [], ticks_per_sample=50).assertions("SRQ"), 1
            )
            self.assertTrue(GpibTrace(path, [], ticks_per_sample=50).asserted("SRQ", 3))
            self.assertFalse(
                GpibTrace(path, [], ticks_per_sample=50).asserted("SRQ", 8)
            )
            with self.assertRaisesRegex(IncompleteTest, "no REN signal"):
                GpibTrace(path, []).levels("REN")

    def test_srq_is_sampled_at_each_poll_address_and_status_byte(self):
        poll = ("/3f", "/18", "/45", "41", "/19", "/5f")
        # SRQ asserted at sample 50 and released during the status byte's handshake (300-350).
        polled = trace(*poll, srq=[(0, 1), (50, 0), (320, 1)])
        self.assertEqual(polled.srq_polls(), [Poll((5, None), 0x41, True, False)])
        held = trace(*poll, srq=[(0, 1), (50, 0)])
        self.assertEqual(held.srq_polls(), [Poll((5, None), 0x41, True, True)])

    def test_partial_counts_come_from_accepted_bus_bytes(self):
        write = trace(
            "/3f", "/40", "/25", "52", "41", "57", "3f", "20", "00", "01", "02"
        )
        self.assertEqual(accepted_write(write, "5", b"RAW? " + bytes(range(96))), 8)
        self.assertEqual(accepted_write(write, "5", bytes(range(96)), lead=b"RAW? "), 3)
        with self.assertRaisesRegex(AssertionError, "EOI"):
            accepted_write(
                trace("/3f", "/25", "52", "41", "57", "3f", "20", "00!"),
                "5",
                b"RAW? " + bytes(range(96)),
            )
        with self.assertRaisesRegex(AssertionError, "no b'RAW"):
            accepted_write(trace("/25", "00"), "5", bytes(range(9)), lead=b"RAW? ")
        read = trace("/3f", "/20", "/45", "0b", "30")
        self.assertEqual(accepted_read(read, "5", bytes([0x0B, 0x30, 0x55])), 2)
        with self.assertRaisesRegex(AssertionError, "not a prefix"):
            accepted_read(read, "5", b"\x0b\x31")

    def test_overlapping_reads_may_only_be_split_between_reads(self):
        reads = ("/20", "/45", "00", "01", "/5f", "/20", "/45", "02", "03!")
        serialized_reads(trace(*reads), "5", bytes(range(4)), [2, 2])
        with self.assertRaisesRegex(AssertionError, "before byte 2"):
            serialized_reads(trace(*reads), "5", bytes(range(4)), [1, 3])
        with self.assertRaisesRegex(AssertionError, "expected"):
            serialized_reads(trace(*reads), "5", bytes(range(5)), [2, 3])

    @unittest.skipUnless(sigrok_cli(), "sigrok-cli is not installed")
    def test_real_sigrok_cli_decodes_a_dsview_style_vcd(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "t.vcd"
            handshake_vcd(
                path,
                [
                    (True, False, 0x3F),
                    (True, False, 0x25),
                    (False, False, 0x41),
                    (False, True, 0x0A),
                    (True, False, 0x18, True),
                    (True, False, 0x45),
                    (False, True, 0x50, False),
                    (True, False, 0x19),
                ],
            )
            result = decode(path, 20e6)
            self.assertEqual(result.srq_polls(), [Poll((5, None), 0x50, True, False)])
            self.assertEqual(result.assertions("SRQ"), 1)
        self.assertEqual(
            [(b.value, b.atn, b.eoi) for b in result.raw][:4],
            [
                (0x3F, True, False),
                (0x25, True, False),
                (0x41, False, False),
                (0x0A, False, True),
            ],
        )
        self.assertEqual(bytes(b.value for b in result.sent_to("5")), b"A\n")
        self.assertEqual(result.polls(), [((5, None), 0x50)])
        # Frames take 5 µs after 1 µs idle: DAV of byte 6 (the status byte) runs from 32 to 34 µs, samples 640-680.
        self.assertEqual((result.raw[6].start, result.raw[6].end), (640, 680))

    @unittest.skipUnless(
        shutil.which("sigrok-cli") and shutil.which("bash"),
        "requires Bash and sigrok-cli on PATH",
    )
    def test_csv_export_separates_commands_data_and_eoi(self):
        exporter = Path(__file__).resolve().parents[1] / "decode_vcd.sh"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bus.vcd"
            handshake_vcd(
                path,
                [
                    (True, False, 0x25),
                    (False, False, ord(",")),
                    (False, True, ord('"')),
                    (True, False, 0x3F),
                ],
            )
            output = path.with_suffix(".csv")
            output.write_text("stale CSV\n")
            subprocess.run(
                ["bash", exporter, path],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=30,
            )
            with output.open(newline="") as stream:
                rows = list(csv.reader(stream, strict=True))

        self.assertEqual(rows[0], ["start_s", "end_s", "command", "data", "eoi"])
        self.assertEqual(
            [
                (float(start), float(end), command, data, eoi)
                for start, end, command, data, eoi in rows[1:]
            ],
            [
                (2e-6, 4e-6, "Listen 5", "", "0"),
                (7e-6, 9e-6, "", ",", "0"),
                (12e-6, 14e-6, "", '"', "1"),
                (17e-6, 19e-6, "Unlisten", "", "0"),
            ],
        )

    @unittest.skipUnless(shutil.which("bash"), "requires Bash")
    def test_failed_csv_export_preserves_existing_output(self):
        exporter = Path(__file__).resolve().parents[1] / "decode_vcd.sh"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bus.vcd"
            handshake_vcd(path, [(True, False, 0x25)])
            output = path.with_suffix(".csv")
            output.write_text("previous CSV\n")

            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    'sigrok-cli() { return 1; }; source "$0"',
                    exporter,
                    path,
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("could not export decoded annotations", result.stderr)
            self.assertEqual(output.read_text(), "previous CSV\n")
            self.assertCountEqual(path.parent.iterdir(), [path, output])


class DecodedBenchTests(unittest.TestCase):
    """Bus checks registered in a case run on its decoded trace after the capture is saved."""

    def setUp(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        analyzer = LogicAnalyzer(
            directory,
            dict(DEFAULT_CHANNELS),
            runner=FakeDSView(),
            executable="x",
            arm_delay=0,
        )
        analyzer.group = 25
        self.bench = P1Bench(None, "gw", "gpib0", ["5"], {})
        self.bench.logic = analyzer
        self.decoded = trace("/3f", "/40", "/25", "52", "41", "57")
        self.bench.decoder = lambda path, rate: self.decoded

    def outcomes(self):
        r = self.bench.report
        return r.passed, r.failed, r.incomplete

    def run_partial(self, actual):
        count = lambda t: accepted_write(t, "5", b"RAW? ")
        with self.assertLogs("gateway_rawrpc", level="INFO") as logs:
            self.bench.case(
                "partial",
                lambda: self.bench.partial(
                    "partial-timeout-write", actual, count=count
                ),
            )
        return "\n".join(logs.output)

    def test_decoded_count_completes_a_partial_without_a_manifest_entry(self):
        self.assertIn("decoded trace shows 3 accepted bytes", self.run_partial(3))
        self.assertEqual(self.outcomes(), (1, 0, 0))
        self.assertIn(
            "trace records 3 accepted bytes, RPC returned 4", self.run_partial(4)
        )
        self.assertEqual(self.outcomes(), (1, 1, 0))

    def test_without_a_decoded_trace_the_partial_and_later_evidence_stay_incomplete(
        self,
    ):
        def missing(path, rate):
            raise IncompleteTest("sigrok-cli not found")

        self.bench.decoder = missing
        self.assertIn("sigrok-cli not found", self.run_partial(3))
        self.bench.logic = None
        self.assertIn("needs a decoded GPIB trace", self.run_partial(3))
        self.assertEqual(self.outcomes(), (0, 0, 2))

    def test_a_later_evidence_case_uses_the_decoded_result(self):
        self.decoded = trace("/3f", "/20", "/45", "52", "41", "57!")
        order = lambda: self.bench.evidence(
            "same-target-order",
            "review",
            measured=self.bench.bus_result("same-target-order", "review"),
        )
        with self.assertLogs("gateway_rawrpc", level="INFO"):
            self.bench.case(
                "reads",
                lambda: self.bench.bus_check(
                    "same-target-order", lambda t: serialized_reads(t, "5", b"RAW", [3])
                ),
            )
            self.bench.case("order", order, bus=False)
            self.bench.case(
                "bad reads",
                lambda: self.bench.bus_check(
                    "same-target-order", lambda t: serialized_reads(t, "5", b"RAX", [3])
                ),
            )
            self.bench.case("order", order, bus=False)
        self.assertEqual(self.outcomes(), (2, 2, 0))
        self.assertEqual(len(self.bench.logic.windows), 2)

    def test_a_missing_decoded_result_names_its_cause(self):
        def reason(key):
            try:
                self.bench.bus_result(key, "review")()
            except IncompleteTest as exc:
                return str(exc)
            self.fail(f"{key} unexpectedly has a result")

        def stopped():
            raise IncompleteTest("requires 2 distinct addressed IEEE-488.1 requesters")

        with self.assertLogs("gateway_rawrpc", level="INFO"):
            self.bench.case("overlap", stopped, checks=("overlap",))
        self.assertIn(
            "case 'overlap' was INCOMPLETE before its trace could be checked: requires 2 distinct",
            reason("overlap"),
        )
        self.assertIn("no case produced a decoded result", reason("never-run"))
        self.bench.logic = None
        self.assertIn("run with --logic-analyzer", reason("never-run"))

    def test_truncated_overlap_is_incomplete_in_both_case_and_correlation(self):
        from gateway_interrupt import _overlap_polls

        self.decoded = trace("/18", "/46", "00!", "/19", srq=[(0, 0)])
        key = "interrupt.overlap_srq"
        with self.assertLogs("gateway_rawrpc", level="WARNING") as logs:
            self.bench.case(
                "overlap",
                lambda: self.bench.bus_check(
                    key, lambda t: _overlap_polls(t, "5", "6", hp=False)
                ),
            )
            self.bench.case(
                "correlation", self.bench.bus_result(key, "review"), bus=False
            )
        self.assertEqual(self.outcomes(), (0, 0, 2))
        self.assertTrue(all("1 of 7" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
