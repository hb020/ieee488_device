import logging

from time import sleep
import visadevice_base
import attributes
import pyvisa.constants


logger = logging.getLogger(__name__)


class visadevice_attributes(visadevice_base.visadevice_base):
#region overrides
    ###############################################################################################
    @classmethod
    def testmethods(cls) -> list[str]:
        return ["Attributes"]
    
    def test_instrument(self, inst_nr: int, context: dict, test: int) -> bool:
        if self.resource_type == "socket":
            resource_type = "SOCKET:TCPIP"
        elif self.resource_type == "hislip":
            resource_type = "INSTR:TCPIP:HiSLIP"
        elif self.resource_type == "vxi11" or self.resource_type == "gateway":
            resource_type = "INSTR:TCPIP:VXI-11"
        else:
            resource_type = "RESOURCE_MANAGER"
            
        inst = context["inst"]
        self.logger.info(f"Testing attributes for instrument {context['resource_name']}.")
        for attr,items in attributes.VISA_RESOURCE_TYPES_BY_ATTRIBUTE.items():
            if resource_type not in items:
                continue
            try:
                attribute = getattr(pyvisa.constants, attr)
                t = inst.get_visa_attribute(attribute)
                self.logger.info(f"{attr}: {t}")
            except Exception as e:
                self.logger.error(f"{attr}: ERR: {type(e).__name__}")
        return True
    
