import logging
import os
import sys
from time import sleep

import pyvisa
import pyvisa.constants
from visatest_outcomes import IncompleteTest

# region General setup
# resource_managers: the below plus default
# On MacOS, only pyvisa-py and NI-VISA are supported, but the latter only as "default"
# and so far, I haven't found a way to see what is the default.
RESOURCE_MANAGERS = ["py", "ni", "keysight", "rs"]

# Choose one of the 2
# EVENT_MECH = pyvisa.constants.EventMechanism.queue
EVENT_MECH = pyvisa.constants.EventMechanism.handler

SRQ_WAIT_TIME = 2.0  # seconds to wait for SRQ to be received, after emitting it

# endregion

logger = logging.getLogger(__name__)


# region test base class
class visadevice_base:
    """
    Base class for VXI-11 tests.
    """

    required_instrument_fixture: str | None = None
    skipped: int = 0  # number of tests skipped in this test class
    options: dict

    @property
    def logger(self):
        return logging.getLogger(f"{self.__class__.__name__}")

    def __init__(
        self,
        visa_provider: str | None,
        device_ip: str,
        inst_addresses: str,
        resource_type: str,
        port: int,
        options: dict | None = None,
    ):
        """Initialize the VXI-11.2 base test case.

        :param visa_provider: The VISA provider to use ('py', 'ni', 'keysight', 'rs', or None).
                          None, or any string other than the recognized providers,  ('py', 'ni', 'keysight', 'rs')
                          all designate the system default provider.
        :type visa_provider: str, optional
        :param device_ip: The IP address of the VXI-11.2 gateway
        :type device_ip: str, optional
        :param inst_addresses: A string specifying the instrument addresses, separated by ';'.
                               Addresses may contain secondary addresses, in which case the format is "{primary},{secondary}"}.
                               Examples: "1" or "1;2,0;2,1"
        :type inst_addresses: str
        :param resource_type: The type of VISA connection (default is "gateway").
        :type resource_type: str
        :param port: The VISA port number (default is 0).
        :type port: int
        :raises Exception: If the specified provider is not available on the current platform.
        :raises ValueError: If the instrument addresses are invalid.
        """
        if options is None:
            options = {}
        self.skipped = 0
        self.succeeded = 0
        self.failed = 0
        self.incomplete = 0
        self.device_ip = device_ip
        self.inst_addresses = self.validate_instrument_addresses(
            inst_addresses, resource_type
        )
        if self.inst_addresses is None:
            raise ValueError(f"Invalid instrument addresses: {inst_addresses}")
        self.options = options
        self._inst_contexts = {}
        self.resource_type = resource_type
        self.visa_port = port
        self.rm, self.visa_provider = self.get_resource_manager(visa_provider)
        self.logger.debug(f"Using VISA provider: {self.visa_provider}")
        self.prepare_instrument_context()

    @classmethod
    def testmethods(cls) -> list[str]:
        """Get a list of test methods available in the class.

        Every subclass should implement this method to return a list of test methods that it implements.

        The run() method will call each of these test methods in turn for each instrument context, or you can give it a specific test number.

        If you have more than 1 test method in the class use

        :return: A list of test method names.
        :rtype: list[str]
        """
        return ["Basic"]

    @classmethod
    def get_possible_visa_providers(cls) -> list[str]:
        """Get a list of possible VISA providers for the current platform.

        :return: A list of possible VISA providers.
        :rtype: list[str]
        """
        return RESOURCE_MANAGERS

    @classmethod
    def validate_instrument_addresses(
        cls, inst_addresses: str, resource_type: str = "gateway"
    ) -> list[str] | None:
        """Validate the format of the instrument addresses string.

        :param inst_addresses: A string specifying the instrument addresses, separated by ';'.
                               Addresses may contain secondary addresses, in which case the format is "{primary},{secondary}"}.
                               Examples: "1" or "1;2,0;2,1"
        :type inst_addresses: str
        :param resource_type: The type of VISA connection (default is "gateway").
        :type resource_type: str
        :return: The list of addresses if the format is valid, None otherwise.
        :rtype: list[str] | None
        """
        if not inst_addresses:
            return None
        addresses = inst_addresses.split(";")
        if len(addresses) == 0:
            logger.error("No instrument addresses specified")
            return None
        for addr in addresses:
            parts = addr.split(",")
            if len(parts) == 0 or len(parts) > 2:
                logger.error(f"Invalid instrument address format: {addr}")
                return None
            try:
                primary = int(parts[0])
                if primary < 0 or primary > 30:
                    logger.error(f"Invalid primary address: {primary}")
                    return None
                if len(parts) == 2:
                    if resource_type != "gateway":
                        logger.error(
                            f"Secondary addresses are only supported for gateway resource_type, not on {resource_type}. Offending address: {addr}"
                        )
                        return None
                    secondary = int(parts[1])
                    if secondary < 0 or secondary > 30:
                        logger.error(f"Invalid secondary address: {secondary}")
                        return None
            except ValueError:
                logger.error(f"Invalid instrument address format: {addr}")
                return None
        return addresses

    @classmethod
    def get_resourcename_for_instrument(
        cls,
        device_ip: str,
        visa_provider: str,
        addr: str,
        resource_type: str = "gateway",
        visa_port: int = 0,
        gateway_interface: str = "gpib0",
    ) -> str:
        """Get the VISA compatible resource name for the given instrument bus address.

        :param device_ip: The IP address of the device
        :type device_ip: str
        :param visa_provider: The VISA provider name ('py', 'ni', 'keysight', 'rs', or None).
        :type visa_provider: str
        :param addr: The instrument bus address (may have secondary address, in the format "{primary},{secondary}").
        :type addr: str
        :param resource_type: The type of VISA connection (default is "gateway").
        :type resource_type: str
        :param visa_port: The VISA port number (default is 0).
        :type visa_port: int
        :param gateway_interface: The SICL interface ID for the gateway (default is "gpib0").
        :type gateway_interface: str
        :return: The VISA compatible resource name
        :rtype: str
        """

        if resource_type == "socket":
            if visa_port == 0:
                visa_port = 5025  # default port for socket type
            return f"TCPIP::{device_ip}::{visa_port}::SOCKET"
        if resource_type == "hislip":
            if visa_port == 0:
                return f"TCPIP::{device_ip}::hislip{addr}::INSTR"
            else:
                return f"TCPIP::{device_ip}::hislip{addr},{visa_port}::INSTR"
        if resource_type == "vxi11":
            return f"TCPIP::{device_ip}::inst{addr}::INSTR"
        if resource_type == "gateway":
            if visa_provider == "rs":
                # RS requires it to start with "inst". You can set the SICL in the gateway generally
                # E5810 requires SICL in that case to be set to "inst0", making the GPIB device 5:1 to become inst0,5,1.
                return f"TCPIP::{device_ip}::inst0,{addr}::INSTR"
            else:
                return f"TCPIP::{device_ip}::{gateway_interface},{addr}::INSTR"
        raise ValueError(
            f"Unknown resource_type: {resource_type}. Must be one of 'socket', 'hislip', 'vxi11', or 'gateway'."
        )

    def discover_visa_devices(self, query_id: bool = False) -> list[str]:
        """Discover the VISA TCPIP devices auto discoverable by this system.

        :return: A list of discovered VISA TCPIP resource names.
        :rtype: list[str]
        """
        if not hasattr(self, "rm") or self.rm is None:
            self.logger.error("Resource manager is not initialized")
            return []
        try:
            resources = self.rm.list_resources(query="TCPIP?*")
            if query_id:
                # Query *IDN? for each resource to get the IDN string
                idn_resources = []
                for resource in resources:
                    try:
                        inst = self.rm.open_resource(resource)
                        if inst is None:
                            self.logger.error(f"Failed to open {resource}")
                            idn_resources.append(resource)
                            continue
                        if not (
                            isinstance(
                                inst,
                                (
                                    pyvisa.resources.TCPIPInstrument,
                                    pyvisa.resources.TCPIPSocket,
                                ),
                            )
                        ):
                            self.logger.error(
                                f"Unsupported instrument type for {resource}"
                            )
                            idn_resources.append(resource)
                            inst.close()
                            continue
                        if isinstance(inst, pyvisa.resources.TCPIPSocket):
                            inst.read_termination = "\n"
                            inst.write_termination = "\n"
                        idn = inst.query("*IDN?").strip()
                        idn_resources.append(f"{resource} - {idn}")
                        inst.close()
                    except Exception:  # noqa: BLE001
                        idn_resources.append(resource)
                return sorted(idn_resources)
            else:
                # Return only the resources that start with "TCPIP"
                return sorted(
                    [
                        resource
                        for resource in resources
                        if str(resource).startswith("TCPIP")
                    ]
                )

        except Exception as e:  # noqa: BLE001
            self.logger.error(f"Failed to discover VISA resources: {e}")
            return []

    def close(self):
        """Close all opened instruments and the resource manager."""
        for inst_nr in self._inst_contexts:
            self.close_instrument(inst_nr)
        if hasattr(self, "rm") and self.rm is not None:
            self.rm.close()
            self.rm = None

    def __del__(self):
        """Destructor to clean up resources."""
        self.close()

    @staticmethod
    def get_resource_manager(
        visa_provider: str | None,
    ) -> tuple[pyvisa.ResourceManager, str]:
        """
        Get a PyVISA ResourceManager for the specified VISA provider.

        :param visa_provider: The VISA provider name ('py', 'ni', 'keysight', 'rs', or None).
                            None, or any string other than the recognized providers,  ('py', 'ni', 'keysight', 'rs')
                            all designate the system default provider.

        :returns: A tuple of (ResourceManager, provider_name) where provider_name is the resolved provider.
        :raises Exception: If the specified provider is not available on the current platform.
        """
        if visa_provider is None:
            visa_provider = ""
        if not isinstance(visa_provider, str):
            visa_provider = str(visa_provider)
        visa_provider = visa_provider.strip().lower()

        if visa_provider == RESOURCE_MANAGERS[0]:
            return pyvisa.ResourceManager("@py"), visa_provider
        if visa_provider == RESOURCE_MANAGERS[1]:
            if sys.platform == "win32" or sys.platform == "win64":
                libpath = "C:/Windows/System32/nivisa64.dll"
                if os.path.exists(libpath):
                    return pyvisa.ResourceManager(libpath), visa_provider
                else:
                    raise ValueError(
                        f"NI VISA cannot be found: no '{libpath}' on this system"
                    )
            else:
                raise ValueError(f"NI VISA cannot be selected (yet) on {sys.platform}")
        if visa_provider == RESOURCE_MANAGERS[2]:
            if sys.platform == "win32" or sys.platform == "win64":
                libpath = "C:/Program Files (x86)/IVI Foundation/VISA/WinNT/ktvisa/ktbin/visa32.dll"
                if os.path.exists(libpath):
                    os.add_dll_directory(
                        "C:/Program Files/Keysight/IO Libraries Suite/bin"
                    )
                    os.add_dll_directory(
                        "C:/Program Files (x86)/Keysight/IO Libraries Suite/bin"
                    )
                    return pyvisa.ResourceManager(libpath), visa_provider
                else:
                    raise ValueError(
                        f"Keysight VISA cannot be found: no '{libpath}' on this system"
                    )
            else:
                raise ValueError(
                    f"Keysight VISA cannot be selected (yet) on {sys.platform}"
                )
        if visa_provider == RESOURCE_MANAGERS[3]:
            if sys.platform == "win32" or sys.platform == "win64":
                libpath = "C:/Program Files (x86)/IVI Foundation/VISA/WinNT/RsVisa/bin/visa32.dll"
                if os.path.exists(libpath):
                    return pyvisa.ResourceManager(libpath), visa_provider
                else:
                    raise ValueError(
                        f"R&S VISA cannot be found: no '{libpath}' on this system"
                    )
            else:
                raise ValueError(f"R&S VISA cannot be selected (yet) on {sys.platform}")
        else:
            return pyvisa.ResourceManager(
                ""
            ), "default"  # TODO: find out what visa this really is

    def prepare_instrument_context(self) -> None:
        """Initialize the instrument contexts for the specified range of instruments."""
        if not hasattr(self, "inst_addresses") or self.inst_addresses is None:
            self.logger.error("No instrument addresses specified")
            return
        for inst_nr, addr in enumerate(
            self.inst_addresses, start=1
        ):  # list is 1 based, not 0 based
            self._inst_contexts[inst_nr] = {}
            self._inst_contexts[inst_nr]["called"] = 0
            self._inst_contexts[inst_nr]["opened"] = False
            self._inst_contexts[inst_nr]["inst"] = None
            self._inst_contexts[inst_nr]["address"] = addr
            self._inst_contexts[inst_nr]["resource_name"] = (
                self.get_resourcename_for_instrument(
                    self.device_ip,
                    self.visa_provider,
                    addr,
                    self.resource_type,
                    self.visa_port,
                )
            )
            self._inst_contexts[inst_nr]["cmds_init"] = []

    def open_instrument(self, inst_nr: int, test: int) -> tuple[int, str]:
        """Open the instrument with the given instrument number.

        :param inst_nr: The instrument number
        :type inst_nr: int
        :param test: The test to run. The number is from the index from `testmethods()`.
        :type test: int
        :return: tuple[int, str] 0 = OK, 1 = Failed to open instrument, -1 = instrument is to be skipped, str = reason for error or skipping
        :rtype: tuple[int, str]
        """
        if not hasattr(self, "rm") or self.rm is None:
            errstr = "Resource manager is not initialized"
            self.logger.error(f"{errstr}")
            return 1, errstr

        resource_name = self._inst_contexts[inst_nr]["resource_name"]
        try:
            inst = self.rm.open_resource(resource_name)
        except Exception as e:
            if self.required_instrument_fixture:
                raise IncompleteTest(
                    f"{resource_name}: required {self.required_instrument_fixture} fixture is unavailable; "
                    "connect it at this address"
                ) from e
            self.logger.error(f"Failed to open {resource_name}: {e}")
            return 1, str(e)
        inst.timeout = 1000
        if inst is None or not (
            isinstance(
                inst,
                (
                    pyvisa.resources.TCPIPInstrument,
                    pyvisa.resources.GPIBInstrument,
                    pyvisa.resources.USBInstrument,
                    pyvisa.resources.TCPIPSocket,
                ),
            )
        ):
            self.logger.error(
                f"Failed to open {resource_name}, I do not support this type of instrument: {type(inst)}"
            )
            return 1, f"Unsupported instrument type: {type(inst)}"

        if isinstance(inst, pyvisa.resources.TCPIPSocket):
            # For socket type, we need to set the termination characters and the read_termination
            inst.read_termination = "\n"
            inst.write_termination = "\n"

        skip_idn = False
        if skip_idn:
            idn = "SKIPPED"
        else:
            try:
                idn = inst.query("*IDN?").strip()
                if idn == "":
                    idn = (
                        inst.query("*ID?").strip()
                    )  # this will have provoked an error to appear in the error queue
            except pyvisa.VisaIOError as e:
                if self.required_instrument_fixture:
                    self.close_instrument(inst_nr)
                    raise IncompleteTest(
                        f"{resource_name}: cannot confirm required {self.required_instrument_fixture} fixture; "
                        "check that it is connected and responding to *IDN?"
                    ) from e
                self.logger.error(f"Failed to query IDN for {resource_name}: {e}")
                try:
                    # This might crash as well...
                    inst.close()
                except Exception:
                    self.logger.debug(
                        f"Closing {resource_name} after the failed IDN query also failed",
                        exc_info=True,
                    )
                self._inst_contexts[inst_nr]["opened"] = False
                self._inst_contexts[inst_nr]["inst"] = None
                return 1, f"Failed to query IDN for {resource_name}"
        # self.logger.debug(f"IDN: {idn}")
        self._inst_contexts[inst_nr]["opened"] = True
        self._inst_contexts[inst_nr]["inst"] = inst

        try:
            context = self.get_instrument_commands(inst_nr, idn, test)
        except IncompleteTest:
            # Test-specific cleanup needs a command profile, which was not installed.
            visadevice_base.close_instrument(self, inst_nr)
            raise

        if (
            len(context) == 0
            or "cmds_init" not in context
            or len(context["cmds_init"]) == 0
        ):
            self.logger.debug(
                f'No suitable commands for {resource_name} with IDN "{idn}".'
            )
            try:
                inst.close()
            except Exception:
                self.logger.debug(f"Closing {resource_name} failed", exc_info=True)
            self._inst_contexts[inst_nr]["opened"] = False
            self._inst_contexts[inst_nr]["inst"] = None
            if "reason" in context:
                return -1, context["reason"]
            return -1, "No suitable commands for this instrument"

        for k, v in context.items():
            self._inst_contexts[inst_nr][k] = v
        if self.options.get("fixture_debug") and idn.startswith(
            "Bateau,ieee488_device,"
        ):
            try:
                reply = inst.query("DEBUG?").strip()
                if reply not in {"0", "1", "2"}:
                    raise IncompleteTest(
                        f"{resource_name}: unexpected DEBUG? reply {reply!r}; "
                        "check the fixture firmware or omit --fixture-debug"
                    )
                self._inst_contexts[inst_nr]["previous_debug_level"] = int(reply)
                inst.write("DEBUG 2")
            except pyvisa.VisaIOError as exc:
                visadevice_base.close_instrument(self, inst_nr)
                raise IncompleteTest(
                    f"{resource_name}: could not enable DEBUG 2 ({exc}); "
                    "check the fixture firmware or omit --fixture-debug"
                ) from exc
            except IncompleteTest:
                visadevice_base.close_instrument(self, inst_nr)
                raise
        return 0, ""

    def get_instrument_commands(self, inst_nr: int, idn: str, test: int) -> dict:
        """Get the instrument commands for the instrument and the test

        It must return at least a dict with the following keys:
        - "cmds_init": a list of commands to initialize the instrument for testing. If absent or empty, the test will be skipped for that instrument.
                       If you want to skip sending init commands, make cmds_init a list with a single empty string, like [" "].
        - "cmd_errq": the command to query the error queue of the instrument, after the init. If empty, no error checking will be performed.

        :param inst_nr: The instrument number
        :type inst_nr: int
        :param idn: The identification string of the instrument
        :type idn: str
        :param test: The test to run. The number is from the index from `testmethods()`.
        :type test: int
        :return: a dict with all test specific information for the instrument. Will be empty if the instrument doe snot support the test, test will be skipped.
        :rtype: dict
        """
        if (
            type(self) is visadevice_base
            and self.resource_type == "gateway"
            and idn.startswith("Bateau,ieee488_device,")
        ):
            # Only Basic resets a confirmed fixture; subclasses use their own test setup.
            return {"cmds_init": ["*RST"], "cmd_errq": ":SYST:ERR?"}
        if "HP859" in idn:
            # older generation HP8590 series spectrum analyzer
            return {
                "cmds_init": ["CLS", "CMDERRQ?"],
                "cmd_errq": "CMDERRQ?",
            }  # clear the error queue twice, as I have provoked an error with *IDN?
        else:
            return {"cmds_init": ["*CLS"], "cmd_errq": ":SYST:ERR?"}

    def initialize_instrument(self, inst_nr: int, context: dict) -> bool:
        """Initialize the instrument with the given context.

        :param inst_nr: The instrument number
        :type inst_nr: int
        :param context: The instrument context
        :type context: dict
        :return: True if the initialization was successful, False otherwise
        :rtype: bool
        """
        inst = context["inst"]
        cmds_init = context["cmds_init"]
        for cmd in cmds_init:
            if cmd is None or cmd.strip() == "":
                continue
            self.logger.debug(f"Initializing instrument {inst_nr} with command: {cmd}")
            try:
                if cmd.endswith("?"):
                    inst.query(cmd)
                else:
                    inst.write(cmd)
            except pyvisa.VisaIOError as e:
                self.logger.error(
                    f"Failed to write command '{cmd}' to instrument {inst_nr}: {e}"
                )
                return False
        return self.check_errors(inst_nr, context)

    def check_errors(self, inst_nr: int, context: dict) -> bool:
        """Check the error queue of the instrument.

        :param inst_nr: The instrument number
        :type inst_nr: int
        :param context: The instrument context
        :type context: dict
        :return: True if no errors were found, False otherwise
        :rtype: bool
        """
        if context.get("cmd_errq"):
            if context["cmd_errq"].strip() == "":
                return True
            try:
                err = context["inst"].query(context["cmd_errq"]).strip()
                self.logger.debug(f"Instrument {inst_nr} error queue: {err}")
                # Check if the error is not "0", "+0", "-0", "No error", or empty
                # The last one is a special case for the HP8590, which returns an empty string when there are no errors.
                if not (err.startswith(("0", "+0", "-0", "No error")) or len(err) == 0):
                    self.logger.error(f"Instrument {inst_nr} error: {err}")
                    return False
            except pyvisa.VisaIOError as e:
                self.logger.error(
                    f"Failed to query error queue for instrument {inst_nr}: {e}"
                )
                return False
        return True

    def _log_incomplete_result(self) -> None:
        self.logger.warning(
            "overall test result: INCOMPLETE, see above for more information"
        )

    def run(self, test: int) -> bool:
        """Run the tests for all instruments in the specified range.

        Must maintain the following counters:
        - self.skipped: number of tests skipped in this test class
        - self.succeeded: number of tests done in this test class
        - self.failed: number of tests failed in this test class
        - self.incomplete: number of tests whose result could not be established

        :param test: The test to run. The number is from the index from `testmethods()`.
        :type test: int
        :return: True if all tests passed, False otherwise
        :rtype: bool
        """
        self.logger.info("Start")
        all_passed = True
        # reset counters for this run
        self.skipped = 0
        self.succeeded = 0
        self.failed = 0
        self.incomplete = 0
        # run the test for all instruments
        for inst_nr, context in self._inst_contexts.items():
            resource_name = context["resource_name"]
            self.logger.info(f"Connecting to instrument {inst_nr} at {resource_name}")
            try:
                r, reason = self.open_instrument(inst_nr, test)
            except IncompleteTest as exc:
                self.logger.warning(
                    f"INCOMPLETE instrument {inst_nr} at {resource_name}: {exc}"
                )
                self.incomplete += 1
                all_passed = False
                continue
            if r > 0:
                self.logger.error(
                    f"Failed to setup instrument {inst_nr} at {resource_name}: {reason}"
                )
                self.failed += 1
                all_passed = False
                continue
            elif r < 0:
                self.logger.warning(
                    f"Skipping instrument {inst_nr} at {resource_name}: {reason}"
                )
                self.skipped += 1
                continue

            if not self.initialize_instrument(inst_nr, context):
                self.logger.error(
                    f"Failed to initialize instrument {inst_nr} at {resource_name}"
                )
                all_passed = False
                self.close_instrument(inst_nr)
                self.failed += 1
                continue

            try:
                passed = self.test_instrument(inst_nr, context, test)
            except IncompleteTest as exc:
                self.logger.warning(
                    f"INCOMPLETE instrument {inst_nr} at {resource_name}: {exc}"
                )
                self.incomplete += 1
                all_passed = False
            else:
                if not passed:
                    all_passed = False
                    self.failed += 1
                else:
                    self.succeeded += 1
            self.close_instrument(inst_nr)

        if self.failed == 0:
            if self.incomplete:
                self._log_incomplete_result()
            elif self.skipped == 0:
                self.logger.info("OK")
            else:
                if self.succeeded == self.skipped:
                    self.logger.info("SKIPPED")
                else:
                    self.logger.info(
                        f"OK, but {self.skipped} instrument(s) were skipped"
                    )
        else:
            self.logger.error("FAILED")

        return all_passed

    def test_instrument(self, inst_nr: int, context: dict, test: int) -> bool:
        """Run the actual tests for the given instrument number.

        This method should be overridden in a subclass to implement specific tests.

        The context parameter contains all test specific information for the instrument,
        as created by the get_instrument_commands method and populated in the setup_instrument method.

        :param inst_nr: The instrument number
        :type inst_nr: int
        :param context: The instrument context for the given instrument. This context is created by the get_instrument_commands method and contains all test specific information for the instrument.
        :type context: dict
        :param test: The test to run. The number is from the index from `testmethods()`.
        :type test: int
        :return: True if all tests passed, False otherwise
        :rtype: bool
        """
        self.logger.debug(f"instrument nr {inst_nr}")
        # Implement specific tests here
        return True

    def close_instrument(self, inst_nr: int) -> bool:
        if (
            self._inst_contexts[inst_nr]["inst"] is not None
            and self._inst_contexts[inst_nr]["opened"]
        ):
            self.logger.debug(
                f"Closing instrument {inst_nr} at {self._inst_contexts[inst_nr]['resource_name']}"
            )
            previous_level = self._inst_contexts[inst_nr].pop(
                "previous_debug_level", None
            )
            if previous_level is not None:
                try:
                    self._inst_contexts[inst_nr]["inst"].write(
                        f"DEBUG {previous_level}"
                    )
                except pyvisa.VisaIOError as exc:
                    self.logger.warning(
                        f"Could not restore DEBUG {previous_level} on instrument {inst_nr}: {exc}"
                    )
            try:
                self.logger.debug(
                    f"Setting instrument {inst_nr} at {self._inst_contexts[inst_nr]['resource_name']} to local mode"
                )
                self._inst_contexts[inst_nr]["inst"].control_ren(
                    pyvisa.constants.RENLineOperation.address_gtl
                )  # local, for that instrument
            except Exception:
                self.logger.debug(
                    f"Setting instrument {inst_nr} to local failed", exc_info=True
                )
            try:
                self._inst_contexts[inst_nr]["inst"].close()
            except Exception as e:  # noqa: BLE001
                self.logger.warning(f"Error during closing instrument {inst_nr}: {e}")
                sleep(0.1)  # give it a moment to close
            self._inst_contexts[inst_nr]["opened"] = False
            self._inst_contexts[inst_nr]["inst"] = None
        return True


# endregion
