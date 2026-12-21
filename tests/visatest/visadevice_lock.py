import datetime
import logging

import pyvisa
import pyvisa.constants
import visadevice_base

logger = logging.getLogger(__name__)


# findings:
#
# in general: timing is not always respected. Lock timing is seen as minimal time.
# It can take significantly longer than the requested timeout, but should not be shorter than the requested timeout.
# KS 34465A respect timing rather well, DMM6500 take easily 300%.
#
# socket: no locking support, and will not return an error when trying to open a locked resource.
# vxi-11:
#  - pyvisa-py 0.8.1:
#       - does not support proper locking timing, it is always 10secs
#       - does not respect lock in create_link
#       - does not set lockDevice=True on device_lock
#  - NI-Visa: OK. But
#       - `viOpen(AccessModes.exclusive_lock: 1)` is done with a separate calls to `viOpen()` and `viLock()` by NI-Visa
#       - Once the instrument is locked, further lock handling is done inside NI-Visa
# hislip:
#  - pyvisa-py 0.8.1: locking not supported
#  - NI-Visa: timing issue, and sometimes we have TMO instead of RSRC_LOCKED, but that is probably a timing issue.


class visadevice_lock(visadevice_base.visadevice_base):
    # region overrides
    ###############################################################################################
    @classmethod
    def testmethods(cls) -> list[str]:
        return ["Lock: upon open", "Lock: after open"]

    def test_instrument(self, inst_nr: int, context: dict, test: int) -> bool:
        resource_name = context["resource_name"]
        self.close_instrument(inst_nr)
        if test == 0:
            return self.test_locking(resource_name, lock_on_open=True)
        elif test == 1:
            return self.test_locking(resource_name, lock_on_open=False)
        else:
            self.logger.error(f"Unknown test {test}")
            return False

    def get_instrument_commands(self, inst_nr: int, idn: str, test: int) -> dict:
        if self.resource_type in ["socket"]:
            # cannot do lock stuff over socket
            return {
                "reason": f"Locking is not supported on {self.resource_type} instruments"
            }

        return super().get_instrument_commands(inst_nr, idn, test)

    def try_open_with_lock(
        self,
        resource_name: str,
        lock_on_open: bool,
        lock_after_open: bool,
        expect_to_fail: bool,
        timeout: int,
    ) -> tuple[bool, pyvisa.resources.Resource | None]:
        inst = None
        if self.rm is None:
            self.logger.error(
                f"Resource manager is not initialized, cannot open resource {resource_name}"
            )
            return False, None
        am_locked = False
        am_opened = False
        try:
            if lock_on_open:
                # lock on open
                self.logger.debug(
                    f"Trying to open+lock resource {resource_name} with timeout {timeout} ms"
                )
                inst = self.rm.open_resource(
                    resource_name,
                    open_timeout=timeout,
                    access_mode=pyvisa.constants.AccessModes.exclusive_lock,
                )
                am_opened = True
                am_locked = True
            elif lock_after_open:
                self.logger.debug(
                    f"Trying to open and then lock resource {resource_name} with timeout {timeout} ms"
                )
                inst = self.rm.open_resource(resource_name)
                am_opened = True
                inst.timeout = max(timeout * 1.5, 1000)
                inst.lock_excl(timeout=timeout)
                am_locked = True
            else:
                self.logger.debug(
                    f"Trying to open resource {resource_name} with timeout {timeout} ms"
                )
                inst = self.rm.open_resource(resource_name)
                am_opened = True
                am_locked = False
                inst.timeout = timeout
                if self.visa_provider == "py" and (
                    self.resource_type == "vxi11" or self.resource_type == "gateway"
                ):
                    VI_KTATTR_LOCKWAIT = 0x0FFF002B
                    if timeout == 0:
                        inst.set_visa_attribute(VI_KTATTR_LOCKWAIT, 0)
                    else:
                        inst.set_visa_attribute(VI_KTATTR_LOCKWAIT, 1)
                    # self.rm.visalib.sessions[inst.session].lock_timeout = timeout  # legacy
                if self.resource_type == "hislip":
                    inst.query("*IDN?")
                else:
                    inst.write("*CLS")
            if expect_to_fail:
                # self.logger.error(f"Opened an already locked resource, but should have failed.")
                try:
                    if am_locked and inst is not None:
                        inst.unlock()
                    if inst is not None:
                        inst.close()
                except Exception:
                    self.logger.debug(
                        "Releasing the unexpectedly opened resource failed",
                        exc_info=True,
                    )
                return False, None
            else:
                return True, inst
        except Exception as e:  # noqa: BLE001
            if (
                expect_to_fail
                and hasattr(e, "error_code")
                and (
                    e.error_code == pyvisa.constants.VI_ERROR_RSRC_LOCKED
                    or e.error_code == pyvisa.constants.VI_ERROR_RSRC_BUSY
                    or e.error_code == pyvisa.constants.VI_ERROR_TMO
                    or e.error_code == pyvisa.constants.VI_ERROR_IO
                )
            ):
                # print("SUCCESS: Failed to open locked resource, as expected.")
                if lock_on_open or lock_after_open:
                    expected_err = [pyvisa.constants.VI_ERROR_RSRC_LOCKED]
                else:
                    expected_err = [
                        pyvisa.constants.VI_ERROR_RSRC_LOCKED,
                        pyvisa.constants.VI_ERROR_TMO,
                    ]
                if e.error_code not in expected_err:
                    e_wanted = "VI_ERROR_RSRC_LOCKED"
                    e_got = e.error_code
                    if e.error_code == pyvisa.constants.VI_ERROR_RSRC_BUSY:
                        e_got = "VI_ERROR_RSRC_BUSY"
                    elif e.error_code == pyvisa.constants.VI_ERROR_TMO:
                        e_got = "VI_ERROR_TMO"
                    elif e.error_code == pyvisa.constants.VI_ERROR_IO:
                        e_got = "VI_ERROR_IO"
                    self.logger.warning(
                        f"Opening an already locked resource did not return the expected error code. Got: {e_got}, expected: {e_wanted}"
                    )
                return True, None
            else:
                # exception: close it
                if am_locked and inst is not None:
                    inst.unlock()
                if inst is not None:
                    try:
                        inst.control_ren(
                            pyvisa.constants.RENLineOperation.address_gtl
                        )  # local, for that instrument
                    except Exception:
                        self.logger.debug("Going to local failed", exc_info=True)
                    inst.close()
                    inst = None
                if expect_to_fail:
                    if am_opened:
                        self.logger.error(f"{e}")
                        return False, None
                    else:
                        self.logger.warning(
                            f"Opening an already locked resource did not return the correct error. Got: {e}"
                        )
                        return True, None
                else:
                    if am_opened:
                        self.logger.error(f"Failed to lock resource (unexpected): {e}")
                    else:
                        self.logger.error(f"Failed to open resource (unexpected): {e}")
                    return False, None

    def test_lock_nr_2(
        self,
        resource_name: str,
        subtest: str,
        lock_on_open: bool,
        lock_after_open: bool,
        timeout: int,
        extra_time: float = 0,
    ) -> bool:

        new_testname = f"{subtest}"
        self.logger.info(f"{new_testname}: testing lock behavior")
        start_time = datetime.datetime.now()
        success, inst2 = self.try_open_with_lock(
            resource_name,
            lock_on_open=lock_on_open,
            lock_after_open=lock_after_open,
            expect_to_fail=True,
            timeout=timeout * 1000,
        )
        end_time = datetime.datetime.now()
        if inst2 is not None:
            try:
                inst2.control_ren(
                    pyvisa.constants.RENLineOperation.address_gtl
                )  # local, for that instrument
            except Exception:
                self.logger.debug("Going to local failed", exc_info=True)
            inst2.close()

        duration_secs = (end_time - start_time).total_seconds()
        if success:
            # compare times based on ints. floats are messy
            desired_min_duration = max(
                timeout * 0.8, 0
            )  # Allowing a 20% margin for timing variations
            desired_max_duration = (
                max(timeout * 1.5, 0.2) + extra_time
            )  # Allowing a 50% margin for timing variations, plus extra time if specified
            desired_min_duration_ms = int(desired_min_duration * 1000)
            desired_max_duration_ms = int(desired_max_duration * 1000)
            duration_secs_ms = int(duration_secs * 1000)
            if duration_secs_ms < desired_min_duration_ms:
                self.logger.warning(
                    f"{new_testname}: rejection was respected, but faster than expected: {duration_secs:.1f} seconds (< {desired_min_duration:.1f} seconds). This might indicate a problem with the locking mechanism."
                )
            elif duration_secs_ms > desired_max_duration_ms:
                self.logger.warning(
                    f"{new_testname}: rejection was respected, but slower than expected: {duration_secs:.1f} seconds (> {desired_max_duration:.1f} seconds). This might indicate a problem with the locking mechanism."
                )
            else:
                self.logger.debug(
                    f"{new_testname}: rejection wait duration: {duration_secs:.1f} seconds"
                )
        else:
            self.logger.error(
                f"{new_testname}: Failed. Rejection was not respected, and took duration {duration_secs:.1f} seconds while a lock timeout of {timeout:.1f} seconds was requested."
            )
        return success

    def test_locking(self, resource_name: str, lock_on_open: bool) -> bool:
        success, inst1 = self.try_open_with_lock(
            resource_name,
            lock_on_open=lock_on_open,
            lock_after_open=True,
            expect_to_fail=False,
            timeout=1000,
        )
        if not success:
            self.logger.debug(
                "Error on first open and lock, cannot continue with test."
            )

        if success:
            success = self.test_lock_nr_2(
                resource_name,
                "Double lock",
                lock_on_open=False,
                lock_after_open=True,
                timeout=1,
            )

        if success:
            success = self.test_lock_nr_2(
                resource_name,
                "No lock, delay",
                lock_on_open=False,
                lock_after_open=False,
                timeout=1,
                extra_time=0.2,
            )

        if success:
            success = self.test_lock_nr_2(
                resource_name,
                "No lock, immediate",
                lock_on_open=False,
                lock_after_open=False,
                timeout=0,
                extra_time=0.2,
            )

        # close down
        if inst1 is not None:
            try:
                inst1.control_ren(
                    pyvisa.constants.RENLineOperation.address_gtl
                )  # local, for that instrument
            except Exception:
                self.logger.debug("Going to local failed", exc_info=True)
            inst1.close()
        return success
