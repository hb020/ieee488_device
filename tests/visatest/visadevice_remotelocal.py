import logging
import time

import pyvisa
import pyvisa.constants
import visadevice_base
from visadevice_base import IncompleteTest

logger = logging.getLogger(__name__)


class visadevice_remotelocal(visadevice_base.visadevice_base):
    # region overrides
    ###############################################################################################
    @classmethod
    def testmethods(cls) -> list[str]:
        return ["Remote/Local"]

    def get_instrument_commands(self, inst_nr: int, idn: str, test: int) -> dict:
        # Do not send any commands, as that would make the instrument remote again
        return {"cmds_init": [" "], "cmd_errq": None}

    def test_instrument(self, inst_nr: int, context: dict, test: int) -> bool:
        inst = context["inst"]
        # Supported operations:
        # NI-VISA:
        # - address_gtl, deassert_gtl: both send DEVICE_LOCAL
        # - asrt_address, asrt_address_llo: both send DEVICE_REMOTE
        # - all others are not supported
        # pyvisa-py:
        # - nothing is supported in 0.8.1

        # Problem: I have no real way of testing this via a script, as I cannot read the remote status of the instruments
        # The moment I ask something, it is remote.

        rv = True
        try:
            inst.control_ren(
                pyvisa.constants.RENLineOperation.asrt_address_llo
            )  # remote
            self.logger.debug(
                f"instrument nr {inst_nr}: Controlled REN: asrt_address_llo"
            )
        except NotImplementedError as e:
            raise IncompleteTest(
                "VISA backend does not implement REN control; use a backend and instrument that support it"
            ) from e
        except pyvisa.VisaIOError as e:
            if e.error_code == pyvisa.constants.VI_ERROR_NSUP_OPER:
                raise IncompleteTest(
                    "VISA backend does not support REN control; use a backend and instrument that support it"
                ) from e
            self.logger.error(
                f"instrument nr {inst_nr}: Failed to control REN: asrt_address_llo: {e}"
            )
            return False
        except Exception as e:  # noqa: BLE001
            self.logger.error(
                f"instrument nr {inst_nr}: Failed to control REN: asrt_address_llo: {e}"
            )
            return False

        sleeptime = 2
        self.logger.info(
            f"instrument nr {inst_nr}: should be remote now for {sleeptime} seconds"
        )
        time.sleep(sleeptime)
        try:
            inst.control_ren(
                pyvisa.constants.RENLineOperation.address_gtl
            )  # local, for that instrument
            self.logger.debug(f"instrument nr {inst_nr}: Controlled REN: address_gtl")
        except Exception as e:  # noqa: BLE001
            self.logger.error(
                f"instrument nr {inst_nr}: Failed to control REN: address_gtl: {e}"
            )
            rv = False

        sleeptime = 1
        self.logger.info(f"instrument nr {inst_nr}: should be local now")
        time.sleep(sleeptime)
        # A query would change the state again, so the transitions are not independently verified.
        if rv:
            raise IncompleteTest(
                "remote/local commands were accepted, but manual observation is needed to confirm the reaction."
            )
        return False
