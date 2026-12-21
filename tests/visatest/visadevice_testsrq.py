import logging
from collections.abc import Callable
from contextvars import copy_context
from time import sleep
from typing import Any

import pyvisa
import pyvisa.constants
import visadevice_base
from visatest_outcomes import IncompleteTest

# Choose one of the 2
# EVENT_MECH = pyvisa.constants.EventMechanism.queue
EVENT_MECH = pyvisa.constants.EventMechanism.handler

SRQ_WAIT_TIME = 2.0  # seconds to wait for SRQ to be received, after emitting it

logger = logging.getLogger(__name__)

srq_called = {}


def _contextualize_handler(callback: Callable[..., Any]) -> Callable[..., Any]:
    context = copy_context()

    def contextual_handler(*args: Any, **kwargs: Any) -> Any:
        return context.copy().run(callback, *args, **kwargs)

    return contextual_handler


def handle_event(resource, event, srq_user_handle):
    if isinstance(srq_user_handle, int):
        instr_nr = srq_user_handle
    else:
        instr_nr = srq_user_handle.value
    logger.info(f"SRQ Event received for instrument {instr_nr}")
    if event.event_type == pyvisa.constants.EventType.service_request:
        if instr_nr not in srq_called:
            logger.error(f"SRQ Event handler: Unexpected srq_user_handle={instr_nr}")
        else:
            srq_called[instr_nr] = srq_called.get(instr_nr, 0) + 1
    else:
        logger.error(
            f"SRQ Event handler: Unexpected event {event.event_type} (should be {pyvisa.constants.EventType.service_request}), srq_user_handle={instr_nr}"
        )


class visadevice_testsrq(visadevice_base.visadevice_base):
    # region overrides
    ###############################################################################################
    @classmethod
    def testmethods(cls) -> list[str]:
        return [
            "SRQ: individual early enable",
            "SRQ: individual late enable",
            "SRQ: individual, repeated",
            "SRQ: single emitter",
            "SRQ: multiple emitters",
        ]

    def run(self, test: int) -> bool:
        # reset the counters for this test run. They are maintained inside the _test_.... methods
        self.succeeded = 0
        self.failed = 0
        self.skipped = 0
        self.incomplete = 0
        ok = True
        # self.logger.info(f"Start")  # no need to log, the individual tests will log their own start and end
        try:
            if (test == 0) and not self._test_individual_srqs(
                early_enable=True, nr_runs=1, test=test
            ):
                ok = False
            if (test == 1) and not self._test_individual_srqs(
                early_enable=False, nr_runs=1, test=test
            ):
                ok = False
            if (test == 2) and not self._test_individual_srqs(
                early_enable=True, nr_runs=10, test=test
            ):
                ok = False
            if (test == 3) and not self._test_one_emitting_srq(test=test):
                ok = False
            if (test == 4) and not self._test_multiple_emitting_srq(test=test):
                ok = False
        except IncompleteTest as exc:
            self.logger.warning(f"INCOMPLETE: {exc}")
            self.skipped = 0
            self.incomplete = 1
            ok = False

        if self.failed == 0:
            if self.incomplete:
                self._log_incomplete_result()
            elif self.skipped == 0:
                self.logger.info("OK")
            else:
                if self.succeeded == 0:
                    self.logger.info("SKIPPED")
                else:
                    self.logger.info(f"OK, but {self.skipped} instruments were skipped")
        else:
            self.logger.error("FAILED")
        return ok and self.incomplete == 0

    def test_instrument(self, inst_nr: int, context: dict, test: int) -> bool:
        return False  # Not used, we override run() instead

    def prepare_instrument_context(self) -> None:
        super().prepare_instrument_context()
        self.srq_event_handler = {}
        self.user_handle = {}
        self.srq_enabled = {}
        for inst_nr in self._inst_contexts:
            srq_called[inst_nr] = 0

    def get_instrument_commands(self, inst_nr: int, idn: str, test: int) -> dict:
        cmds_init = []  # mandatory
        cmds_srq_enable = []
        cmds_srq_provoke = ""
        cmds_srq_disable = []
        cmds_clear = ["*CLS"]
        if self.resource_type in ["socket"]:
            # cannot do SRQ stuff over socket
            return {
                "reason": f"SRQ is not supported on {self.resource_type} instruments"
            }
        # late enable is not supported on VXI11 or Hislip, so skip this test for those instruments
        if test == 1 and self.resource_type != "gateway":
            return {"reason": "SRQ late enable is only supported on VXI-11.2 gateways"}

        if "STMEthernet2GPIB" in idn:
            cmds_init = ["*CLS", "*SRE 0", "*CLS", "*RST"]
            cmds_srq_enable = ["*ESE 254", "*SRE 4"]
            cmds_srq_provoke = "bla"
            cmds_srq_disable = ["*SRE 0"]
        if "66332A" in idn:
            cmds_init = ["*CLS", "*SRE 0", "*CLS", "*RST"]
            cmds_srq_enable = ["*ESE 254", "*SRE 32"]
            cmds_srq_provoke = "bla"
            cmds_srq_disable = ["*SRE 0"]
        if "6634B" in idn:
            cmds_init = ["*CLS", "*SRE 0", "*CLS", "*RST"]
            cmds_srq_enable = ["*ESE 254", "*SRE 32"]
            cmds_srq_provoke = "bla"
            cmds_srq_disable = ["*SRE 0"]
        if "34465A" in idn:
            cmds_init = ["*CLS", "*SRE 0", "*RST"]
            cmds_srq_enable = ["*SRE 36"]
            cmds_srq_provoke = "bla"
            cmds_srq_disable = ["*SRE 0"]
        if "DMM6500" in idn:
            cmds_init = ["*CLS", "*SRE 0", "*RST", "SYST:CLE", "STAT:CLE"]
            cmds_srq_enable = ["*SRE 36"]
            cmds_srq_provoke = "MAKEERROR"
            cmds_srq_disable = ["*SRE 0"]
        if "HP859" in idn:
            cmds_init = ["CLS", "CMDERRQ?", "RQS 0"]
            cmds_srq_enable = ["RQS 40"]
            cmds_srq_provoke = "SRQ 8"
            cmds_srq_disable = ["RQS 0"]
        if "ieee488_device" in idn:
            cmds_init = ["*CLS"]
            cmds_srq_enable = []
            cmds_srq_provoke = "SRQ"
            cmds_srq_disable = []
        if len(cmds_init) == 0 or len(cmds_srq_provoke) == 0:
            if test < 3:
                raise IncompleteTest(
                    "use an instrument with a supported SRQ profile, such as an ieee488_device fixture"
                )
            return {}

        return {
            "cmds_init": cmds_init,
            "cmds_srq_enable": cmds_srq_enable,
            "cmds_srq_provoke": cmds_srq_provoke,
            "cmds_srq_disable": cmds_srq_disable,
            "cmds_clear": cmds_clear,
        }

    def close_instrument(self, inst_nr) -> bool:
        context = self._inst_contexts[inst_nr]
        resource_name = context["resource_name"]
        inst = context["inst"]
        if not context["opened"]:
            return super().close_instrument(inst_nr)

        for cmd in context["cmds_srq_disable"]:
            # self.logger.debug(f"Sending {cmd} to {resource_name}, 0x{inst.read_stb():02X}")
            if cmd.endswith("?"):
                inst.query(cmd)
                # self.logger.debug(f"Query {cmd} returned {resp.strip()} from {resource_name}, STB=0x{inst.read_stb():02X}")
            else:
                inst.write(cmd)
            sleep(0.1)

        event_type = pyvisa.constants.EventType.service_request
        if self.srq_enabled.get(inst_nr, False):
            self.srq_enabled[inst_nr] = False
            event_mech = EVENT_MECH
            inst.disable_event(event_type, event_mech)
        srq_event_handler = self.srq_event_handler.get(inst_nr, None)
        srq_user_handle = self.user_handle.get(inst_nr, None)
        if srq_event_handler is not None and srq_user_handle is not None:
            inst.uninstall_handler(event_type, srq_event_handler, srq_user_handle)
            self.srq_event_handler[inst_nr] = None
            self.user_handle[inst_nr] = None

        cmds = context["cmds_init"]
        try:
            for cmd in cmds:
                # self.logger.debug(f"Sending {cmd} to {resource_name}, 0x{inst.read_stb():02X}")
                if cmd.endswith("?"):
                    inst.query(cmd)
                    # self.logger.debug(f"Query {cmd} returned {resp.strip()} from {resource_name}, STB=0x{inst.read_stb():02X}")
                else:
                    inst.write(cmd)
                sleep(0.1)
        except Exception as e:
            self.logger.debug(
                f"Failed to send init commands to {resource_name}: {e}", exc_info=True
            )
        return super().close_instrument(inst_nr)

    def _prepare_to_listen_for_srq(self, inst_nr: int, context: dict) -> bool:
        cmds = context["cmds_init"] + context["cmds_srq_enable"]
        inst = context["inst"]
        resource_name = context["resource_name"]

        for cmd in cmds:
            # self.logger.debug(f"Sending {cmd} to {resource_name}, 0x{inst.read_stb():02X}")
            if cmd.endswith("?"):
                inst.query(cmd)
                # self.logger.debug(f"Query {cmd} returned {resp.strip()} from {resource_name}, STB=0x{inst.read_stb():02X}")
            else:
                inst.write(cmd)
            sleep(0.1)

        try:
            stb = inst.read_stb()
        except Exception as e:  # noqa: BLE001
            self.logger.error(f"Failed to read STB from {resource_name}: {e}")
            return False
        if stb != 0:
            self.logger.error(
                f"Programming error: STB not 0 after init for {resource_name}, STB=0x{stb:02X}"
            )
            return False

        if srq_called.get(inst_nr, 0) != 0:
            self.logger.error(
                f"Programming error: SRQ handler got called {srq_called.get(inst_nr, 0)} times BEFORE init for {resource_name}"
            )
            return False
        srq_called[inst_nr] = 0
        return True

    # endregion
    # region private helpers
    ###############################################################################################

    def _enable_listen_for_srq(self, inst_nr: int, context: dict) -> bool:
        self.logger.debug(f"Enabling SRQ listening for instrument {inst_nr}")
        inst = context["inst"]

        event_type = pyvisa.constants.EventType.service_request
        event_mech = EVENT_MECH
        srq_event_handler = inst.wrap_handler(_contextualize_handler(handle_event))
        srq_user_handle = inst.install_handler(event_type, srq_event_handler, inst_nr)
        self.srq_event_handler[inst_nr] = srq_event_handler
        self.user_handle[inst_nr] = srq_user_handle

        try:
            inst.enable_event(event_type, event_mech, None)
        except Exception:
            # This happens on pyvisa-py for the moment
            self.logger.debug(
                f"Failed to enable SRQ event for instrument {inst_nr}", exc_info=True
            )
            return False
        self.srq_enabled[inst_nr] = True
        return True

    def _emit_srq(self, inst_nr: int, context: dict) -> bool:
        self.logger.debug(f"Emitting SRQ for instrument {inst_nr}")
        inst = context["inst"]
        cmds_srq_provoke = context["cmds_srq_provoke"]
        inst.write(cmds_srq_provoke)
        sleep(0.1)
        return True

    def _wait_srq_for_instr(self, inst_nr: int, context: dict) -> bool:
        if EVENT_MECH == pyvisa.constants.EventMechanism.handler:
            self.logger.debug(
                f"Waiting for SRQ for instrument {inst_nr} (handler mechanism)"
            )
            for i in range(int(SRQ_WAIT_TIME * 10)):
                if srq_called.get(inst_nr, 0) != 0:
                    break
                sleep(0.1)
            self.logger.debug(
                f"Finished waiting for SRQ for instrument {inst_nr} (handler mechanism)"
            )
            return True
        else:
            self.logger.debug(
                f"Waiting for SRQ for instrument {inst_nr} (queue mechanism)"
            )
            inst = context["inst"]
            event_type = pyvisa.constants.EventType.service_request
            try:
                event = inst.wait_on_event(
                    event_type, timeout=int(SRQ_WAIT_TIME * 1000)
                )
                self.logger.debug(
                    f"Finished waiting for SRQ for instrument {inst_nr} (queue mechanism), event={event}"
                )
                srq_called[inst_nr] = srq_called.get(inst_nr, 0) + 1
            except pyvisa.VisaIOError as e:
                self.logger.debug(
                    f"Failed to wait for SRQ for instrument {inst_nr}: {e}"
                )
                return True
        return True

    def _check_if_had_srq(
        self, inst_nr: int, expected_SRQ: bool, expected_calls: int, context: dict
    ) -> tuple[bool, bool, int]:
        # Return values: test failed, had SRQ in STB, number of times handler called
        inst = context["inst"]
        resource_name = context["resource_name"]
        # expected SRQ: must have been called once, and STB must have SRQ bit set
        # not expected SRQ: MAY have been called, and STB must not have SRQ bit set
        called_nr = srq_called.get(inst_nr, 0)

        stb1 = inst.read_stb()
        stb2 = inst.read_stb()
        stb1_has_srq = stb1 & 0x40
        stb2_has_srq = stb2 & 0x40
        if expected_SRQ and stb1_has_srq == 0:
            self.logger.error(
                f"STB did not have SRQ bit set on {resource_name}, returned STB=0x{stb1:02X}"
            )
            return False, stb1_has_srq != 0, called_nr
        if expected_calls >= 0 and called_nr != expected_calls:
            self.logger.error(
                f"SRQ received {called_nr} times for {resource_name}, expected {expected_calls} times"
            )
            return False, stb1_has_srq != 0, called_nr
        if not expected_SRQ and stb1_has_srq != 0:
            self.logger.error(
                f"STB had SRQ bit set on {resource_name}, returned STB=0x{stb1:02X}"
            )
            return False, stb1_has_srq != 0, called_nr
        if stb2_has_srq != 0:
            self.logger.error(
                f"STB still has SRQ bit set after reading STB from {resource_name}, returned STB=0x{stb2:02X}"
            )
            return False, stb1_has_srq != 0, called_nr
        return True, stb1_has_srq != 0, called_nr

    # endregion
    # region the tests
    ###############################################################################################

    # Test SRQ handling for a range of instruments on the bus, one after the other
    def _test_individual_srqs(
        self, early_enable: bool, nr_runs: int, test: int
    ) -> bool:

        global_testname = f"for {len(self._inst_contexts)} instrument{'s' if len(self._inst_contexts) != 1 else ''}"
        self.logger.info(f"{global_testname}: Starting")

        self.prepare_instrument_context()

        for inst_nr, context in self._inst_contexts.items():
            this_instrument_ok = True
            resource_name = context["resource_name"]
            try:
                r, reason = self.open_instrument(inst_nr, test)
            except IncompleteTest as exc:
                self.logger.warning(
                    f"INCOMPLETE instrument {inst_nr} at {resource_name}: {exc}"
                )
                self.incomplete += 1
                continue
            if r > 0:
                self.logger.error(f"Failed to open {resource_name}: {reason}")
                self.failed += 1
                continue
            elif r < 0:
                self.logger.warning(f"Skipping {resource_name}: {reason}")
                self.skipped += 1
                continue

            if this_instrument_ok and not self._prepare_to_listen_for_srq(
                inst_nr, context
            ):
                self.logger.error(
                    f"Failed to prepare for SRQ listening for {resource_name}"
                )
                this_instrument_ok = False

            for run in range(nr_runs):
                if (
                    this_instrument_ok
                    and early_enable
                    and run == 0
                    and not self._enable_listen_for_srq(inst_nr, context)
                ):
                    self.logger.error(
                        f"Failed to enable SRQ listening for {resource_name}"
                    )
                    this_instrument_ok = False
                if this_instrument_ok and not self._emit_srq(inst_nr, context):
                    self.logger.error(f"Failed to emit SRQ for {resource_name}")
                    this_instrument_ok = False
                if (
                    this_instrument_ok
                    and not early_enable
                    and run == 0
                    and not self._enable_listen_for_srq(inst_nr, context)
                ):
                    self.logger.error(
                        f"Failed to enable SRQ listening for {resource_name}"
                    )
                    this_instrument_ok = False
                if this_instrument_ok and not self._wait_srq_for_instr(
                    inst_nr, context
                ):
                    self.logger.error(f"Failed to wait for SRQ for {resource_name}")
                    this_instrument_ok = False

                if this_instrument_ok:
                    this_instrument_ok, _, _ = self._check_if_had_srq(
                        inst_nr, True, run + 1, context
                    )

                if this_instrument_ok:
                    # flush error queue, so that the next run will not see the previous SRQ
                    inst = context["inst"]
                    for cmd in context["cmds_clear"]:
                        # self.logger.debug(f"Sending {cmd} to {resource_name}, 0x{inst.read_stb():02X}")
                        if cmd.endswith("?"):
                            inst.query(cmd)
                            # self.logger.debug(f"Query {cmd} returned {resp.strip()} from {resource_name}, STB=0x{inst.read_stb():02X}")
                        else:
                            inst.write(cmd)
                        sleep(0.1)

            self.close_instrument(inst_nr)
            if this_instrument_ok:
                self.logger.info(f"{resource_name} is OK")
                self.succeeded += 1
            else:
                self.failed += 1

        return self.failed == 0

    # Test SRQ handling for a single emitting instrument on the bus, while other instruments are present on the bus,
    # listening for events, but not emitting SRQ
    def _test_one_emitting_srq(self, test: int) -> bool:
        test_instrument = 1  # first one, the list is 1 based, not 0 based
        # This counts as 1 test, so the skipped/failed/succeeded counters are set to 1, not incremented for each instrument

        if self.resource_type == "socket":
            self.logger.info("Skipping: SRQ is not supported on socket instruments")
            self.skipped = 1
            return True

        if (
            len(
                {
                    int(context["address"].split(",")[0])
                    for context in self._inst_contexts.values()
                }
            )
            < 2
        ):
            raise IncompleteTest(
                "add a second distinct SRQ-capable instrument with -a to test multiple listeners"
            )

        global_testname = f"for {len(self._inst_contexts)} instruments"
        self.logger.info(f"{global_testname}: Starting")

        self.prepare_instrument_context()
        testcontext = self._inst_contexts[test_instrument]

        # set up all instruments, all listening
        for inst_nr, context in self._inst_contexts.items():
            this_instrument_ok = True
            resource_name = context["resource_name"]
            r, reason = self.open_instrument(inst_nr, test)
            if r > 0:
                self.logger.error(f"Failed to open {resource_name}: {reason}")
                self.failed = 1
                continue
            elif r < 0:
                self.logger.warning(f"Skipping {resource_name}: {reason}")
                self.skipped = 1
                continue

            if this_instrument_ok and not self._prepare_to_listen_for_srq(
                inst_nr, context
            ):
                self.logger.error(
                    f"Failed to prepare for SRQ listening for {resource_name}"
                )
                this_instrument_ok = False
            if this_instrument_ok and not self._enable_listen_for_srq(inst_nr, context):
                self.logger.error(f"Failed to enable SRQ listening for {resource_name}")
                this_instrument_ok = False
            if not this_instrument_ok:
                self.failed = 1

        # any skipped: the test cannot continue
        if self.skipped:
            self.logger.warning(
                "The test cannot continue because one or more instruments are not SRQ-capable"
            )

        # only 1 emitting instrument, the others are just listening
        if self.failed == 0 and self.skipped == 0:
            resource_name = testcontext["resource_name"]
            if not self._emit_srq(test_instrument, testcontext):
                self.logger.error(f"Failed to emit SRQ for {resource_name}")
                self.failed = 1

        # Check results: only the emitting instrument should have had SRQ, the others should not have had SRQ
        if self.failed == 0 and self.skipped == 0:
            # wait for SRQ for all instruments, so that the listening instrument can receive it
            for inst_nr, context in self._inst_contexts.items():
                self._wait_srq_for_instr(inst_nr, context)

            # Then check counters
            for inst_nr, context in self._inst_contexts.items():
                # Check the false cases: MAY have had called, but STB must not have SRQ bit set
                resource_name = context["resource_name"]
                if inst_nr == test_instrument:
                    ok, _, nr_intr = self._check_if_had_srq(inst_nr, True, 1, context)
                    if not ok:
                        self.failed = 1
                else:
                    # The VISA provider may filter callbacks. Raw test 24 checks
                    # the gateway's exact count; RQS must still identify only the requester.
                    ok, _, nr_intr = self._check_if_had_srq(inst_nr, False, -1, context)
                    if self.resource_type == "gateway" and not ok:
                        self.failed = 1
                    if nr_intr > 0 and self.resource_type != "gateway":
                        self.logger.warning(
                            f"{nr_intr} SRQ event(s) for {resource_name}, this gateway likely does not filter SRQ events"
                        )

        for inst_nr, context in self._inst_contexts.items():
            self.close_instrument(inst_nr)

        if self.skipped and self.resource_type != "socket" and self.failed == 0:
            raise IncompleteTest(
                "ensure at least two configured instruments are SRQ-capable; add or replace peers with -a"
            )

        if self.failed == 0 and self.skipped == 0:
            self.succeeded = 1

        return self.failed == 0

    # Test SRQ handling for multiple instruments emitting SRQ on the bus, but only one listening for events
    def _test_multiple_emitting_srq(self, test: int) -> bool:
        test_instrument = 1  # first one, the list is 1 based, not 0 based
        # This counts as 1 test, so the skipped/failed/succeeded counters are set to 1, not incremented for each instrument

        if self.resource_type == "socket":
            self.logger.info("Skipping: SRQ is not supported on socket instruments")
            self.skipped = 1
            return True

        if (
            len(
                {
                    int(context["address"].split(",")[0])
                    for context in self._inst_contexts.values()
                }
            )
            < 2
        ):
            raise IncompleteTest(
                "add a second distinct SRQ-capable instrument with -a to test multiple emitters"
            )

        global_testname = f"for {len(self._inst_contexts)} instruments"
        self.logger.info(f"{global_testname}: Starting")

        self.prepare_instrument_context()

        # set up all instruments, only one listening
        for inst_nr, context in self._inst_contexts.items():
            this_instrument_ok = True
            resource_name = context["resource_name"]

            r, reason = self.open_instrument(inst_nr, test)
            if r > 0:
                self.logger.error(f"Failed to open {resource_name}: {reason}")
                self.failed = 1
                continue
            elif r < 0:
                self.logger.warning(f"Skipping {resource_name}: {reason}")
                self.skipped = 1
                continue

            if this_instrument_ok and not self._prepare_to_listen_for_srq(
                inst_nr, context
            ):
                self.logger.error(
                    f"Failed to prepare for SRQ listening for {resource_name}"
                )
                this_instrument_ok = False
            if (
                this_instrument_ok
                and inst_nr == test_instrument
                and not self._enable_listen_for_srq(inst_nr, context)
            ):
                self.logger.error(f"Failed to enable SRQ listening for {resource_name}")
                this_instrument_ok = False
            if not this_instrument_ok:
                self.failed = 1

        # any skipped: the test cannot continue
        if self.skipped:
            self.logger.warning(
                "The test cannot continue because one or more instruments are not SRQ-capable"
            )

        # All emit
        if self.failed == 0 and self.skipped == 0:
            for inst_nr, context in self._inst_contexts.items():
                resource_name = context["resource_name"]
                if not self._emit_srq(inst_nr, context):
                    self.logger.error(f"Failed to emit SRQ for {resource_name}")
                    self.failed = 1

        # All should have SRQ bit set, but only the listening instrument should have had SRQ call
        if self.failed == 0 and self.skipped == 0:
            # wait for SRQ for all instruments, so that the listening instrument can receive it
            for inst_nr, context in self._inst_contexts.items():
                self._wait_srq_for_instr(inst_nr, context)
            # Then check counters
            for inst_nr, context in self._inst_contexts.items():
                # Check the false cases: MAY have had called, but STB must not have SRQ bit set
                resource_name = context["resource_name"]
                if inst_nr == test_instrument:
                    expected_calls = 1
                else:
                    expected_calls = 0
                ok, _, _ = self._check_if_had_srq(
                    inst_nr, True, expected_calls, context
                )
                if not ok:
                    self.failed = 1

        for inst_nr, context in self._inst_contexts.items():
            self.close_instrument(inst_nr)

        if self.skipped and self.resource_type != "socket" and self.failed == 0:
            raise IncompleteTest(
                "ensure at least two configured instruments are SRQ-capable; add or replace peers with -a"
            )

        if self.failed == 0 and self.skipped == 0:
            self.succeeded = 1

        return self.failed == 0


# endregion
