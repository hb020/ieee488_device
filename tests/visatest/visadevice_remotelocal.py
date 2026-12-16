import logging

import pyvisa
import pyvisa.constants
import time
import visadevice_base

logger = logging.getLogger(__name__)


class visadevice_remotelocal(visadevice_base.visadevice_base):
#region overrides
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
            inst.control_ren(pyvisa.constants.RENLineOperation.asrt_address_llo) # remote
            self.logger.debug(f"instrument nr {inst_nr}: Controlled REN: asrt_address_llo")
        except Exception as e:
            self.logger.warning(f"instrument nr {inst_nr}: Failed to control REN: asrt_address_llo: {e}")
            self.skipped += 1
            return True
        
        sleeptime = 2
        self.logger.info(f"instrument nr {inst_nr}: should be remote now for {sleeptime} seconds")
        time.sleep(sleeptime)    
        try:
            inst.control_ren(pyvisa.constants.RENLineOperation.address_gtl) # local, for that instrument
            self.logger.debug(f"instrument nr {inst_nr}: Controlled REN: address_gtl")
        except Exception as e:
            self.logger.error(f"instrument nr {inst_nr}: Failed to control REN: address_gtl: {e}")
            rv = False

        sleeptime = 1
        self.logger.info(f"instrument nr {inst_nr}: should be local now")
        time.sleep(sleeptime)
        # NO check for errors, as that makes it remote again
        return rv
