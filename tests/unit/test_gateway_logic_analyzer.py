import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from gateway_logic_analyzer import DEFAULT_CHANNELS, SIGNALS, LogicAnalyzer, LogicAnalyzerError, load_channel_map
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
            return subprocess.CompletedProcess(args, 3, "", json.dumps({"message": "DSView isn't running"}))
        if method in self.fail:
            return subprocess.CompletedProcess(args, self.fail[method], "", json.dumps({"message": f"{method} failed"}))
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
            return {"channels": [{"index": i, "name": str(i), "enabled": True} for i in self.channels],
                    "max_enabled": limit}
        if method == "device.list":
            return {"devices": [{"index": i, "name": d["name"], "unique_id": str(i), "active": d is self.device}
                                for i, d in enumerate(self.devices)]}
        if method == "device.select":
            self.device = self.devices[params["index"]]
            return {"device": self.device}
        if method == "config.list":
            return {"options": [
                {"key": "samplerate", "choices": [1e6, 5e6, 20e6]},
                {"key": "duration", "choices": [1.0, 10.0, 100.0, 1000.0], "rle_choices": [1000.0]},
                {"key": "operation_mode", "choices": ["Buffer Mode", "Stream Mode"]},
                {"key": "channel_mode", "choices": list(self.modes)},
                {"key": "stop_option", "choices": ["Stop immediately", "Upload captured data"]},
                {"key": "vth", "type": "number"},
            ]}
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
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(Path(handle.name).unlink)
        with handle:
            handle.write(text)
        return handle.name

    def test_default_is_the_reference_wiring(self):
        self.assertEqual(load_channel_map(None), {"ATN": 0, "SRQ": 1, "IFC": 2, "NDAC": 3, "NRFD": 4, "DAV": 5,
                                                  "EOI": 6, "REN": 7, "DIO8": 8, "DIO7": 9, "DIO6": 10, "DIO5": 11,
                                                  "DIO4": 12, "DIO3": 13, "DIO2": 14, "DIO1": 15})

    def test_override_must_map_each_signal_to_its_own_channel(self):
        shifted = {name: channel + 16 for name, channel in DEFAULT_CHANNELS.items()}
        self.assertEqual(load_channel_map(self.write(json.dumps(shifted))), shifted)
        bad = {
            "duplicate signal": '{"ATN": 0, ' + json.dumps(DEFAULT_CHANNELS)[1:],
            "missing DIO1": json.dumps({k: v for k, v in DEFAULT_CHANNELS.items() if k != "DIO1"}),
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
        self.analyzer = LogicAnalyzer(self.directory, dict(DEFAULT_CHANNELS), runner=self.dsview,
                                      executable="dsview-ctl", arm_delay=0)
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
            analyzer = LogicAnalyzer(self.directory, dict(DEFAULT_CHANNELS), runner=dsview, executable="x")
            with self.subTest(message), self.assertRaisesRegex(LogicAnalyzerError, message):
                analyzer.preflight()
            self.assertNotIn("channel.set", dsview.methods())

    def test_window_stops_its_running_capture_and_exports_a_complete_trace(self):
        with self.analyzer.window("B.6.27 read timeout") as window:
            self.assertEqual(self.dsview.methods()[-1], "capture.start")
        self.assertEqual(self.dsview.methods()[-3:], ["capture.status", "capture.stop", "export"])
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
        with self.assertRaisesRegex(AssertionError, "bus check"):
            with self.analyzer.window("failing"):
                raise AssertionError("bus check")
        with self.assertRaisesRegex(LogicAnalyzerError, "export failed"):
            with self.analyzer.window("passing"):
                pass
        self.assertEqual(list(self.directory.iterdir()), [])
        self.dsview.fail = {"capture.start": 3}
        ran = []
        with self.assertRaisesRegex(LogicAnalyzerError, "--control or --headless"):
            with self.analyzer.window("not started"):
                ran.append(True)
        self.assertEqual(ran, [])

    def auto(self, process_exits=None):
        launched = []

        def launch(args, **kwargs):
            launched.append(args)
            return FakeProcess(self.dsview, process_exits)
        analyzer = LogicAnalyzer(self.directory, dict(DEFAULT_CHANNELS), runner=self.dsview, executable="dsview-ctl",
                                 control="auto", launcher=launch, dsview="DSView", poll_interval=0)
        return analyzer, launched

    def test_auto_starts_selects_configures_and_quits_dsview(self):
        demo = {"name": "Demo Device", "type": "demo", "mode": "logic"}
        self.dsview.devices = [demo, self.dsview.device]
        self.dsview.device = demo
        self.dsview.reachable = False
        self.dsview.modes = {"Use 32 Channels (Max 10MHz)": 8, "Use 16 Channels (Max 20MHz)": 16}
        self.dsview.values["channel_mode"] = "Use 32 Channels (Max 10MHz)"
        analyzer, launched = self.auto()
        analyzer.preflight()
        self.assertEqual(launched, [["DSView", "--headless"]])
        self.assertEqual(self.dsview.device["type"], "hardware")
        self.assertEqual(self.dsview.values, {"operation_mode": "Stream Mode",
                                              "channel_mode": "Use 16 Channels (Max 20MHz)",
                                              "stop_option": "Upload captured data", "vth": 1.4,
                                              "samplerate": 20e6, "duration": 100.0})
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
        with self.assertRaisesRegex(LogicAnalyzerError, "another DSView serves the control socket"):
            analyzer.preflight()
        self.assertIsNone(analyzer.process)

    def test_bench_case_requires_a_covering_trace_but_keeps_failures(self):
        bench = P1Bench(None, "gw", "gpib0", ["1"], None, {})
        bench.logic = self.analyzer
        bench.case("pass", lambda: None)
        self.dsview.ends_early = True
        bench.case("uncovered pass", lambda: None)

        def fail():
            raise AssertionError("wrong")
        bench.case("uncovered failure", fail)
        self.assertEqual((bench.report.passed, bench.report.incomplete, bench.report.failed), (1, 1, 1))
        self.assertEqual(len(self.analyzer.windows), 3)


if __name__ == "__main__":
    unittest.main()
