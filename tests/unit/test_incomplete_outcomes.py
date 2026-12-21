import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

import pyvisa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "visatest"))

from visadevice_base import IncompleteTest, visadevice_base
from visadevice_delay import visadevice_delay
from visadevice_end import visadevice_end
from visadevice_longrd import visadevice_longrd
from visadevice_longwr import visadevice_longwr
from visadevice_protocol import expect_rl_state, require_fixture, visadevice_protocol
from visadevice_remotelocal import visadevice_remotelocal
from visadevice_testsrq import visadevice_testsrq


class IncompleteOutcomeTests(unittest.TestCase):
    def test_gateway_basic_resets_only_the_identified_fixture(self):
        for identity, setup in (
            ("Bateau,ieee488_device,5,1.0", "*RST"),
            ("Other,Instrument", "*CLS"),
        ):
            with self.subTest(identity=identity):
                tester = visadevice_base.__new__(visadevice_base)
                tester.resource_type = "gateway"
                tester.options = {}
                tester._inst_contexts = {
                    1: {"resource_name": "TCPIP::host::gpib0,5::INSTR"}
                }
                instrument = Mock(spec=pyvisa.resources.TCPIPInstrument)
                instrument.query.side_effect = [identity, '+0,"No error"']
                tester.rm = Mock()
                tester.rm.open_resource.return_value = instrument

                self.assertTrue(tester.run(0))
                self.assertEqual(
                    instrument.method_calls[:3],
                    [
                        call.query("*IDN?"),
                        call.write(setup),
                        call.query(":SYST:ERR?"),
                    ],
                )

    def test_forced_visa_debug_is_fixture_only_and_restored_after_failure(self):
        for identity in ("Bateau,ieee488_device,5,1.0", "Other,Instrument"):
            with self.subTest(identity=identity):
                fixture = identity.startswith("Bateau,")
                tester = visadevice_base.__new__(visadevice_base)
                tester.resource_type = "gateway"
                tester.options = {"fixture_debug": True}
                tester._inst_contexts = {1: {"resource_name": "TCPIP::host::gpib0,5"}}
                instrument = Mock(spec=pyvisa.resources.TCPIPInstrument)
                instrument.query.side_effect = [
                    identity,
                    *(["0"] if fixture else []),
                    '+0,"No error"',
                ]
                tester.rm = Mock()
                tester.rm.open_resource.return_value = instrument
                tester.test_instrument = Mock(return_value=False)

                with self.assertLogs(level="ERROR"):
                    self.assertFalse(tester.run(0))
                debug_calls = [
                    action
                    for action in instrument.method_calls
                    if action.args and str(action.args[0]).startswith("DEBUG")
                ]
                self.assertEqual(
                    debug_calls,
                    [call.query("DEBUG?"), call.write("DEBUG 2"), call.write("DEBUG 0")]
                    if fixture
                    else [],
                )

    def test_end_condition_and_long_read_profiles_require_a_supported_instrument(self):
        cases = (
            (visadevice_end, 0, "HEWLETT-PACKARD,66332A", "EOS profile"),
            *(
                (visadevice_end, index, "Other,Instrument", "end-condition profile")
                for index in range(1, 4)
            ),
            (visadevice_longrd, 0, "Other,Instrument", "for long reads"),
        )
        for tester_type, index, identity, reason in cases:
            with self.subTest(tester=tester_type.__name__, index=index):
                tester = tester_type.__new__(tester_type)
                tester._inst_contexts = {}
                with self.assertRaisesRegex(IncompleteTest, reason):
                    tester.get_instrument_commands(1, identity, index)

    def test_individual_srq_marks_unsupported_instrument_incomplete_and_continues(self):
        tester = visadevice_testsrq.__new__(visadevice_testsrq)
        tester.resource_type = "gateway"
        tester.options = {}
        tester._inst_contexts = {
            1: {"resource_name": "GPIB::5::INSTR", "inst": None, "opened": False},
            2: {"resource_name": "GPIB::6::INSTR", "inst": None, "opened": False},
        }
        unsupported, supported = [
            Mock(spec=pyvisa.resources.GPIBInstrument) for _ in range(2)
        ]
        unsupported.query.return_value = "Other,Instrument"
        supported.query.return_value = "Bateau,ieee488_device,6,1.0"
        tester.rm = Mock()
        tester.rm.open_resource.side_effect = [unsupported, supported]

        with (
            patch("visadevice_testsrq.sleep"),
            patch.object(visadevice_base, "prepare_instrument_context"),
            patch.object(tester, "_prepare_to_listen_for_srq", return_value=True),
            patch.object(tester, "_enable_listen_for_srq", return_value=True),
            patch.object(tester, "_emit_srq", return_value=True),
            patch.object(tester, "_wait_srq_for_instr", return_value=True),
            patch.object(tester, "_check_if_had_srq", return_value=(True, True, 1)),
            self.assertLogs("visadevice_testsrq", level="WARNING") as logs,
        ):
            result = tester.run(0)

        self.assertFalse(result)
        self.assertEqual(
            (tester.succeeded, tester.failed, tester.skipped, tester.incomplete),
            (1, 0, 0, 1),
        )
        self.assertIn("supported SRQ profile", logs.output[0])
        unsupported.close.assert_called_once()

    def test_base_runner_counts_incomplete_without_counting_a_failure(self):
        tester = visadevice_base.__new__(visadevice_base)
        tester._inst_contexts = {1: {"address": "5", "resource_name": "GPIB::5::INSTR"}}
        tester.open_instrument = Mock(return_value=(0, ""))
        tester.initialize_instrument = Mock(return_value=True)
        tester.test_instrument = Mock(
            side_effect=IncompleteTest("state was not observed")
        )
        tester.close_instrument = Mock()

        with self.assertLogs("visadevice_base", level="WARNING") as logs:
            result = tester.run(0)

        self.assertFalse(result)
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                "INCOMPLETE instrument 1 at GPIB::5::INSTR: state was not observed",
                "overall test result: INCOMPLETE, see above for more information",
            ],
        )
        self.assertEqual(
            (tester.succeeded, tester.failed, tester.skipped, tester.incomplete),
            (0, 0, 0, 1),
        )
        tester.close_instrument.assert_called_once_with(1)

    def test_base_runner_counts_fixture_missing_during_setup_as_incomplete(self):
        tester = visadevice_base.__new__(visadevice_base)
        tester._inst_contexts = {1: {"resource_name": "GPIB::5::INSTR"}}
        tester.open_instrument = Mock(
            side_effect=IncompleteTest("requires firmware fixture")
        )
        tester.close_instrument = Mock()

        with self.assertLogs(level="WARNING"):
            result = tester.run(0)

        self.assertFalse(result)
        self.assertEqual(
            (tester.succeeded, tester.failed, tester.skipped, tester.incomplete),
            (0, 0, 0, 1),
        )

    def test_fixture_only_visa_tests_report_wrong_identity_as_incomplete(self):
        for tester_type, test_index in (
            (visadevice_longwr, 0),
            (visadevice_delay, 0),
            (visadevice_delay, 1),
            (visadevice_delay, 2),
        ):
            with self.subTest(tester=tester_type.__name__, test=test_index):
                tester = tester_type.__new__(tester_type)
                tester._inst_contexts = {1: {"address": "5"}}
                tester.close = Mock()
                with self.assertRaisesRegex(
                    IncompleteTest, "ieee488_device firmware fixture"
                ):
                    tester.get_instrument_commands(
                        1, "Other,Instrument,Model,1", test_index
                    )

    def test_fixture_only_visa_tests_report_unavailable_address_as_incomplete(self):
        class ResourceManager:
            def open_resource(self, _resource_name):
                raise pyvisa.VisaIOError(pyvisa.constants.StatusCode.error_timeout)

        tester = visadevice_longwr.__new__(visadevice_longwr)
        tester.rm = ResourceManager()
        tester._inst_contexts = {1: {"resource_name": "GPIB::5::INSTR"}}
        tester.close = Mock()

        with self.assertRaisesRegex(IncompleteTest, "firmware fixture is unavailable"):
            tester.open_instrument(1, 0)

    def test_remote_local_commands_are_incomplete_when_state_cannot_be_observed(self):
        class Instrument:
            def __init__(self):
                self.operations = []

            def control_ren(self, operation):
                self.operations.append(operation)

        tester = visadevice_remotelocal.__new__(visadevice_remotelocal)
        tester.skipped = 0
        tester._inst_contexts = {}
        instrument = Instrument()
        with (
            patch("visadevice_remotelocal.time.sleep"),
            self.assertRaisesRegex(IncompleteTest, "manual observation is needed"),
        ):
            tester.test_instrument(1, {"inst": instrument}, 0)

        self.assertEqual(len(instrument.operations), 2)

    def test_remote_local_unsupported_ren_is_incomplete_not_skipped(self):
        class Instrument:
            def control_ren(self, operation):
                raise NotImplementedError

        tester = visadevice_remotelocal.__new__(visadevice_remotelocal)
        tester.skipped = 0
        tester._inst_contexts = {}
        with (
            patch("visadevice_remotelocal.time.sleep"),
            self.assertRaisesRegex(IncompleteTest, "backend"),
        ):
            tester.test_instrument(1, {"inst": Instrument()}, 0)
        self.assertEqual(tester.skipped, 0)

    def test_remote_local_visa_unsupported_operation_is_incomplete(self):
        class Instrument:
            def control_ren(self, operation):
                raise pyvisa.VisaIOError(pyvisa.constants.VI_ERROR_NSUP_OPER)

        tester = visadevice_remotelocal.__new__(visadevice_remotelocal)
        tester.skipped = 0
        tester._inst_contexts = {}
        with (
            patch("visadevice_remotelocal.time.sleep"),
            self.assertRaisesRegex(IncompleteTest, "does not support REN"),
        ):
            tester.test_instrument(1, {"inst": Instrument()}, 0)

    def test_remote_local_unexpected_ren_error_is_failure_not_skip_or_success(self):
        class Instrument:
            def control_ren(self, operation):
                raise RuntimeError("transport failed")

        tester = visadevice_remotelocal.__new__(visadevice_remotelocal)
        tester.skipped = 0
        tester._inst_contexts = {}
        with (
            patch("visadevice_remotelocal.time.sleep"),
            self.assertLogs("visadevice_remotelocal", level="ERROR"),
        ):
            result = tester.test_instrument(1, {"inst": Instrument()}, 0)
        self.assertFalse(result)
        self.assertEqual(tester.skipped, 0)

    def test_srq_single_and_multiple_emitter_checks_are_incomplete_with_one_device(
        self,
    ):
        tester = visadevice_testsrq.__new__(visadevice_testsrq)
        tester.resource_type = "gpib"
        tester._inst_contexts = {1: {"address": "5", "resource_name": "GPIB::5::INSTR"}}
        tester.close_instrument = Mock()

        for test_index, label in ((3, "multiple listeners"), (4, "multiple emitters")):
            with (
                self.subTest(label=label),
                self.assertLogs("visadevice_testsrq", level="WARNING") as logs,
            ):
                result = tester.run(test_index)
            self.assertFalse(result)
            self.assertEqual(
                (tester.incomplete, tester.skipped, tester.failed), (1, 0, 0)
            )
            self.assertEqual(
                [record.getMessage() for record in logs.records],
                [
                    f"INCOMPLETE: add a second distinct SRQ-capable instrument with -a to test {label}",
                    "overall test result: INCOMPLETE, see above for more information",
                ],
            )

    def test_srq_multiple_checks_require_distinct_configured_addresses(self):
        tester = visadevice_testsrq.__new__(visadevice_testsrq)
        tester.resource_type = "gpib"
        tester._inst_contexts = {
            1: {"address": "5,0", "resource_name": "GPIB::5::INSTR"},
            2: {"address": "5,1", "resource_name": "GPIB::5::INSTR"},
        }
        tester.close_instrument = Mock()

        with self.assertLogs("visadevice_testsrq", level="WARNING"):
            result = tester.run(3)

        self.assertFalse(result)
        self.assertEqual((tester.incomplete, tester.skipped, tester.failed), (1, 0, 0))

    def test_srq_multiple_checks_are_incomplete_when_a_configured_peer_lacks_srq_support(
        self,
    ):
        for test_index in (3, 4):
            with self.subTest(test_index=test_index):
                tester = visadevice_testsrq.__new__(visadevice_testsrq)
                tester.resource_type = "gpib"
                tester._inst_contexts = {
                    1: {"address": "5", "resource_name": "GPIB::5::INSTR"},
                    2: {"address": "6", "resource_name": "GPIB::6::INSTR"},
                }
                tester.prepare_instrument_context = Mock()
                tester.open_instrument = Mock(
                    side_effect=[(0, ""), (-1, "not SRQ-capable")]
                )
                tester.close_instrument = Mock()
                tester._prepare_to_listen_for_srq = Mock(return_value=True)
                tester._enable_listen_for_srq = Mock(return_value=True)

                with self.assertLogs("visadevice_testsrq", level="WARNING") as logs:
                    result = tester.run(test_index)

                self.assertFalse(result)
                self.assertEqual(
                    (tester.incomplete, tester.skipped, tester.failed), (1, 0, 0)
                )
                self.assertTrue(any("SRQ-capable" in line for line in logs.output))
                self.assertEqual(tester.close_instrument.call_count, 2)

    def test_srq_multiple_checks_remain_skipped_for_socket_resources(self):
        tester = visadevice_testsrq.__new__(visadevice_testsrq)
        tester.resource_type = "socket"
        tester._inst_contexts = {1: {"resource_name": "TCPIP::host::5025::SOCKET"}}
        tester.close_instrument = Mock()

        with self.assertLogs("visadevice_testsrq", level="INFO"):
            result = tester.run(3)

        self.assertTrue(result)
        self.assertEqual((tester.incomplete, tester.skipped, tester.failed), (0, 1, 0))

    def test_local_protocol_missing_fixture_is_counted_as_incomplete(self):
        class FakeBus:
            primary_address = 21

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def send_ifc(self):
                pass

            def control_ren(self, _operation):
                pass

            def send_command(self, command):
                return len(command), 0

            def control_atn(self, _operation):
                pass

            def write_raw(self, data):
                return len(data)

            def read_raw(self):
                raise pyvisa.VisaIOError(pyvisa.constants.StatusCode.error_timeout)

        class FakeResourceManager:
            def open_resource(self, _resource):
                return FakeBus()

        tester = visadevice_protocol.__new__(visadevice_protocol)
        tester.options = {"protocol_gpib": "GPIB0::INTFC", "fixture_console": {}}
        tester.inst_addresses = ["5"]
        tester._inst_contexts = {}
        tester.rm = FakeResourceManager()
        tester.close = Mock()

        with (
            patch("visadevice_protocol.GPIBInterface", FakeBus),
            self.assertLogs("visadevice_protocol", level="WARNING"),
        ):
            result = tester.run(1)

        self.assertFalse(result)
        self.assertEqual(
            (tester.succeeded, tester.failed, tester.incomplete), (0, 0, 1)
        )

    def test_local_protocol_wrong_fixture_identity_is_incomplete(self):
        class FakeBus:
            primary_address = 21

            def __init__(self, identity):
                self.identity = identity
                self.commands = []

            def send_command(self, command):
                self.commands.append(command)
                return len(command), 0

            def control_atn(self, _operation):
                pass

            def write_raw(self, data):
                return len(data)

            def read_raw(self):
                return self.identity

        bus = FakeBus(b"Other,Instrument,Model,1.0\r\n")
        with self.assertRaisesRegex(
            IncompleteTest, "expected ieee488_device firmware fixture identity"
        ):
            require_fixture(bus, bytes([0x25]), bytes([0x45]), "5")
        # The reply is only read after addressing the fixture (5) as talker and the controller (21) as listener.
        self.assertEqual(bus.commands[-1], bytes([0x3F, 0x20 + 21, 0x45]))

    def test_ren_lockout_selects_verbose_console_and_restores_debug_level(self):
        class FakeBus:
            primary_address = 21

            def __init__(self, replies):
                self.replies = iter(replies)
                self.written = []

            def send_command(self, command):
                return len(command), 0

            def control_atn(self, _operation):
                pass

            def control_ren(self, _operation):
                pass

            def send_ifc(self):
                pass

            def write_raw(self, data):
                self.written.append(data)
                return len(data)

            def read_raw(self):
                reply = next(self.replies)
                if reply is None:
                    raise pyvisa.VisaIOError(pyvisa.constants.StatusCode.error_timeout)
                return reply

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        identity = b"Bateau,ieee488_device,5,1.0\r\n"
        for replies, writes, outcome in (
            (
                (identity, b"1\r\n", identity),
                [b"*IDN?\n", b"DEBUG?\n", b"DEBUG 2\n", b"*IDN?\n", b"DEBUG 1\n"],
                (1, 0, 0),
            ),
            ((identity, None), [b"*IDN?\n", b"DEBUG?\n", b"*CLS\n"], (0, 0, 1)),
        ):
            with self.subTest(replies=replies):
                bus = FakeBus(replies)
                console = MagicMock()
                console.__enter__.return_value = console
                tester = visadevice_protocol.__new__(visadevice_protocol)
                tester.options = {
                    "protocol_gpib": "GPIB0::INTFC",
                    "fixture_console": {"5": "/dev/cu.fixture5"},
                    "fixture_debug": True,
                }
                tester.inst_addresses = ["5"]
                tester._inst_contexts = {}
                tester.close = Mock()
                tester.rm = Mock()
                tester.rm.open_resource.return_value = bus
                with (
                    patch("visadevice_protocol.GPIBInterface", FakeBus),
                    patch(
                        "visadevice_protocol.open_console", return_value=console
                    ) as opener,
                    patch("visadevice_protocol.verify_echo") as echo,
                    patch("visadevice_protocol.check_ren_lockout") as check,
                    self.assertNoLogs(level="ERROR"),
                ):
                    tester.run(0)
                opener.assert_called_once_with("/dev/cu.fixture5")
                console.__exit__.assert_called_once()
                self.assertEqual(bus.written, writes)
                self.assertEqual(
                    (tester.succeeded, tester.failed, tester.incomplete), outcome
                )
                self.assertEqual(check.call_count, outcome[0])
                # The console is proved by its logged *IDN? exchange before the REN lockout check.
                self.assertEqual(
                    echo.call_args_list,
                    [call(console, "5", "/dev/cu.fixture5", b"*IDN?\n", identity)]
                    * outcome[0],
                )

    def test_rl_state_is_read_as_console_lines_until_the_deadline(self):
        def console(*lines):
            stream = Mock()
            # A pyserial timeout returns an empty (or partial) line.
            stream.readline.side_effect = [*lines, *[b""] * 1000]
            return stream

        expect_rl_state(console(b"RX 'A'\r\n", b"Remote\r\n"), "Remote")
        with self.assertRaisesRegex(ValueError, "got 'Local'"):
            expect_rl_state(console(b"Local\r\n"), "Remote")
        with (
            patch("visadevice_protocol.time.monotonic", side_effect=[0.0, 0.5, 2.0]),
            self.assertRaisesRegex(ValueError, "did not report 'Remote'"),
        ):
            expect_rl_state(console(b"Rem"), "Remote")

    def test_selected_local_protocol_tests_mark_missing_setup_incomplete(self):
        cases = (
            (
                0,
                {"protocol_gpib": None, "fixture_console": {"5": "/dev/cu.fixture5"}},
                ["5"],
                "protocol-gpib",
            ),
            (1, {"protocol_gpib": None, "fixture_console": {}}, ["5"], "protocol-gpib"),
            (2, {"protocol_gpib": None, "fixture_console": {}}, ["5"], "protocol-gpib"),
            (
                0,
                {"protocol_gpib": "GPIB0::INTFC", "fixture_console": {}},
                ["5"],
                "fixture-console",
            ),
            # A console is only used for the fixture at its exact mapped address.
            (
                0,
                {
                    "protocol_gpib": "GPIB0::INTFC",
                    "fixture_console": {"6": "/dev/cu.fixture6"},
                },
                ["5"],
                "fixture-console",
            ),
            (
                2,
                {"protocol_gpib": "GPIB0::INTFC", "fixture_console": {}},
                ["5"],
                "secondary address",
            ),
        )
        for test, options, addresses, expected in cases:
            with self.subTest(test=test, expected=expected):
                tester = visadevice_protocol.__new__(visadevice_protocol)
                tester.options = options
                tester.inst_addresses = addresses
                tester._inst_contexts = {}
                tester.close = Mock()
                tester.rm = Mock()

                with self.assertLogs("visadevice_protocol", level="WARNING") as logs:
                    result = tester.run(test)

                self.assertFalse(result)
                self.assertEqual(
                    (tester.incomplete, tester.skipped, tester.failed), (1, 0, 0)
                )
                self.assertIn(expected, logs.output[0])
                tester.rm.open_resource.assert_not_called()
