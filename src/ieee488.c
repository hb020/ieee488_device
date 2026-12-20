#include "ieee488.h"
#include "ieee488_hal.h"
#include <string.h>
#include <util/atomic.h>

ieee488_device_t ieee488_device;  // The global IEEE 488.1-1987 device instance.

/* Role changes run with bus-edge interrupts excluded. DC/SC stay fixed in device mode. */
static inline void acceptor_idle(void) {
    ieee488_device.accept_held = false;
    NRFD_RELEASE();
    NDAC_RELEASE();
    ieee488_device.ah = IEEE488_AH_AIDS;
}

static inline void enter_receive_role(bool accepting) {
    DAV_RELEASE();
    EOI_RELEASE();
    hal_receive_dio();  // TE low: DAV and DIO inputs.
    ieee488_device.sh = IEEE488_SH_SIDS;
    if (accepting) {
        ieee488_device.accept_held = false;
        NRFD_ASSERT();
        NDAC_ASSERT();
        ieee488_device.ah = IEEE488_AH_ANRS;
    } else {
        acceptor_idle();
    }
}

static inline void enter_talk_role(void) {
    acceptor_idle();
    DAV_RELEASE();
    EOI_RELEASE();
    hal_talk_dio();  // TE high even while waiting for a byte.
    ieee488_device.sh = IEEE488_SH_SIDS;
}

static inline void enter_parallel_poll_role(void) {
    acceptor_idle();
    DAV_RELEASE();
    EOI_RELEASE();  // SN75162B receives EOI while DC is high and ATN is asserted.
    uint8_t response = ieee488_device.individual_status == ieee488_device.pp_sense
                           ? (uint8_t)(1u << (ieee488_device.pp_line - 1u))
                           : 0;
    hal_parallel_poll_dio(response);
    ieee488_device.sh = IEEE488_SH_SIDS;
}

/* During SPAS only SQRS can change state, so repeated status bytes keep the same RQS. */
static inline void update_service_request(void) {
    if (ieee488_device.talker == IEEE488_T_SPAS) {
        if (ieee488_device.sr == IEEE488_SR_SQRS)
            ieee488_device.sr = IEEE488_SR_APRS;
    } else if (!ieee488_device.service_pending) {
        ieee488_device.sr = IEEE488_SR_NPRS;
    } else if (ieee488_device.sr == IEEE488_SR_NPRS) {
        ieee488_device.sr = IEEE488_SR_SQRS;
    }
}

static inline void apply_bus_role(bool atn, bool atn_changed, bool idy,
                                  bool refresh_poll, bool acceptor_prepared) {
    if (ieee488_device.offline) {
        ieee488_device.last_atn = atn;
        ieee488_device.last_idy = idy;
        return;
    }
    const bool poll_active = idy && ieee488_device.pp_configured;
    const bool role_changed = atn_changed || idy != ieee488_device.last_idy ||
                              poll_active != (ieee488_device.pp == IEEE488_PP_PPAS);

    if (!acceptor_prepared && atn && !idy && role_changed) ATN_ACCEPTOR_PREPARE();
    ieee488_device.pp = poll_active ? IEEE488_PP_PPAS :
                        (ieee488_device.pp_configured ? IEEE488_PP_PPSS : IEEE488_PP_PPIS);
    if (!role_changed && !(refresh_poll && poll_active)) return;

    if (atn_changed) {
        if (atn) {
            if (ieee488_is_talker()) ieee488_device.talker = IEEE488_T_TADS;
            if (ieee488_is_listener()) ieee488_device.listener = IEEE488_L_LADS;
        } else if (!IFC_IS_ASSERTED()) {
            if (ieee488_device.talker == IEEE488_T_TADS)
                ieee488_device.talker = ieee488_device.serial_poll_mode ? IEEE488_T_SPAS : IEEE488_T_TACS;
            if (ieee488_device.listener == IEEE488_L_LADS) ieee488_device.listener = IEEE488_L_LACS;
        }
    }
    if (poll_active)
        enter_parallel_poll_role();
    else if (!atn && ieee488_is_talker())
        enter_talk_role();
    else
        enter_receive_role(!idy && (atn || ieee488_is_listener()));

    if (atn_changed) update_service_request();
    ieee488_device.last_atn = atn;
    ieee488_device.last_idy = idy;
    ieee488_device.restart_loop = true;
}

/* ATN changes affect T/L and SH/AH (t2); IDY can end on either bus edge (t5). */
static inline void update_bus_role(bool refresh_poll) {
    const bool atn = ATN_IS_ASSERTED();
    const bool atn_changed = atn != ieee488_device.last_atn;
    // Do not sample our outgoing END assertion as an incoming identify.
    if (atn_changed && atn && ieee488_is_talker()) EOI_RELEASE();
    const bool idy = atn && EOI_IS_ASSERTED();
    apply_bus_role(atn, atn_changed, idy, refresh_poll, false);
}

static inline void configure_parallel_poll(bool enable, uint8_t line, bool sense) {
    // Caller excludes interrupts so the response cannot see a half-updated configuration.
    ieee488_device.pp_line = line;
    ieee488_device.pp_sense = sense;
    ieee488_device.pp_configured = enable;
    update_bus_role(true);
}

/** @brief Get the current time in microseconds.
 *
 * @return The current time in microseconds since startup.
 */
static inline uint32_t now_us(void) { return TIME_US(); }

// handshake timer: uses handshake_timeout_us.
// When 0: infinite timeout, no software timeout.
// When non-zero: the time by which the current handshake operation must complete, in microseconds.
// If the handshake operation does not complete by this time, the device will consider the
// handshake to have failed and will take appropriate action (e.g., aborting the operation, signaling an error, etc.).

/** @brief Check if the T3 handshake timer has expired.
 *
 * @return true if the T3 handshake timer has expired, false otherwise.
 */
static inline bool expired_handshake(void) { return ieee488_device.cfg->handshake_timeout_us && (int32_t)(now_us() - ieee488_device.handshake_deadline) >= 0; }

/** @brief Arm the T3 handshake timer with the configured timeout.
 *
 * To be used with the expired_handshake() function to check for handshake timeouts.
 */
static inline void arm_handshake(void) { ieee488_device.handshake_deadline = now_us() + ieee488_device.cfg->handshake_timeout_us; }

/** @brief Check if the T1 settling time for multiline messages timer has expired.
 *
 * @return true if the T1 settling time for multiline messages timer has expired, false otherwise.
 */
static inline bool expired_T1(void) { return ((uint32_t)(now_us() - ieee488_device.state_since) >= ieee488_device.cfg->t1_delay_us); }

/** @brief Arm the T1 settling time for multiline messages timer with the configured timeout.
 *
 * To be used with the expired_T1() function to check for T1 timeouts.
 */
static inline void arm_T1(void) { ieee488_device.state_since = now_us(); }

/** @brief Check if the given byte matches the device's primary address for listen.
 *
 * @param b The byte to check.
 * @return true if the byte matches the device's primary address for listen, false otherwise.
 */
static inline bool mla(uint8_t b) { return b == IEEE488_LAD(ieee488_device.cfg->primary_address); }

/** @brief Check if the given byte matches the device's primary address for talk.`
 *
 * @param b The byte to check.
 * @return true if the byte matches the device's primary address for talk, false otherwise.
 */
static inline bool mta(uint8_t b) { return b == IEEE488_TAD(ieee488_device.cfg->primary_address); }

/** @brief Check if the given byte matches the device's secondary address.
 *
 * @param b The byte to check.
 * @return true if the byte matches the device's secondary address, false otherwise.
 */
static inline bool msa(uint8_t b) { return (b & 0x60u) == 0x60u && (b & 0x1fu) == ieee488_device.cfg->secondary_address; }

/** @brief Check if the given byte is a primary command group byte.
 * @param b The byte to check.
 * @return true if the byte is a primary command group byte, false otherwise.
 */
static inline bool pcg(uint8_t b) { return (b & 0x60u) != 0x60u; }

/** @brief Set the Remote/Local state of the device and invoke the callback if it changes.
 *
 * @param s The new Remote/Local state to set.
 */
static inline void set_rl(ieee488_rl_state_t s) {
    if (ieee488_device.rl == s) return;
    ieee488_device.rl = s;
    bool remote = (s == IEEE488_RL_REMS || s == IEEE488_RL_RWLS);
    bool lockout = (s == IEEE488_RL_LWLS || s == IEEE488_RL_RWLS);
    if (ieee488_device.cb->remote_changed) ieee488_device.cb->remote_changed(remote, lockout);
}

/** @brief Decode an IEEE 488 command byte and update the device state accordingly.
 *
 * @param b The command byte to decode.
 */
static void decode_command(uint8_t b) {
    if (ieee488_device.restart_loop) return;
    if (ieee488_device.cb->command_seen) ieee488_device.cb->command_seen(b, true);
    bool addressed = (ieee488_device.listener == IEEE488_L_LADS);
    bool listen_address = false;

    /* If PPC was seen for this addressed device, next SCG byte is PPE/PPD context,
       not extended secondary addressing. */
    bool pp_followup = ieee488_device.pp_config_addressed;

    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        /* T/TE, clauses 2.5.3.1-.8: TADS does not drive DIO until ATN is released. */
        if (b == IEEE488_CMD_UNT || ((b & 0x60u) == 0x40u && !mta(b)) || mla(b)) ieee488_device.talker = IEEE488_T_TIDS;
        if (!ieee488_device.cfg->extended_address && mta(b)) ieee488_device.talker = IEEE488_T_TADS;
        if (ieee488_device.cfg->extended_address) {
            if (mta(b))
                ieee488_device.talk_primary_addressed = true;
            else if (pcg(b))
                ieee488_device.talk_primary_addressed = false;
            if (!pp_followup && ieee488_device.talk_primary_addressed && !pcg(b))
                ieee488_device.talker = msa(b) ? IEEE488_T_TADS : IEEE488_T_TIDS;
        }
        if (b == IEEE488_CMD_SPE) ieee488_device.serial_poll_mode = true;
        if (b == IEEE488_CMD_SPD) ieee488_device.serial_poll_mode = false;
        if (ieee488_device.serial_poll_mode && ((b & 0x60u) == 0x40u) && !mta(b)) {
            ieee488_device.listener = IEEE488_L_LIDS;
            ieee488_device.listen_primary_addressed = false;
        }

        /* L/LE, clauses 2.6.3.1-.5. */
        if (b == IEEE488_CMD_UNL || mta(b)) {
            ieee488_device.listener = IEEE488_L_LIDS;
            ieee488_device.listen_primary_addressed = false;
        }
        if (ieee488_device.cfg->extended_address) {
            if (mla(b))
                ieee488_device.listen_primary_addressed = true;
            else if (pcg(b))
                ieee488_device.listen_primary_addressed = false;
            listen_address = !pp_followup && ieee488_device.listen_primary_addressed && msa(b);
        } else {
            listen_address = mla(b);
        }
        if (listen_address) ieee488_device.listener = IEEE488_L_LADS;
    }

    /* RL1, 2.8: enter remote on listen-addressing event while REN is asserted. */
    if (listen_address && REN_IS_ASSERTED()) {
        if (ieee488_device.rl == IEEE488_RL_LOCS)
            set_rl(IEEE488_RL_REMS);
        else if (ieee488_device.rl == IEEE488_RL_LWLS)
            set_rl(IEEE488_RL_RWLS);
    }

    /* Universal and addressed commands, 2.7-2.11 and 2.13. */
    ieee488_rl_state_t rl = ieee488_device.rl;
    switch (b) {
        case IEEE488_CMD_DCL:
            if (ieee488_device.cb->device_clear) ieee488_device.cb->device_clear(false);
            break;
        case IEEE488_CMD_SDC:
            if (addressed && ieee488_device.cb->device_clear) ieee488_device.cb->device_clear(true);
            break;
        case IEEE488_CMD_GET:
            if (addressed && ieee488_device.cb->device_trigger) ieee488_device.cb->device_trigger();
            break;
        case IEEE488_CMD_LLO:
            if (rl == IEEE488_RL_LOCS && REN_IS_ASSERTED())
                set_rl(IEEE488_RL_LWLS);
            else if (rl == IEEE488_RL_REMS)
                set_rl(IEEE488_RL_RWLS);
            break;
        case IEEE488_CMD_GTL:
            if (addressed) {
                if (rl == IEEE488_RL_REMS)
                    set_rl(IEEE488_RL_LOCS);
                else if (rl == IEEE488_RL_RWLS)
                    set_rl(IEEE488_RL_LWLS);
            }
            break;
        case IEEE488_CMD_PPU:
            ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                if (!ieee488_device.restart_loop) configure_parallel_poll(false, 0, false);
            }
            ieee488_device.pp_config_addressed = false;
            break;
        case IEEE488_CMD_PPC:
            if (addressed) ieee488_device.pp_config_addressed = true;
            break;
        default:
            if (ieee488_device.pp_config_addressed && (b & 0x70u) == 0x60u) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (!ieee488_device.restart_loop)
                        configure_parallel_poll(true, (uint8_t)((b & 7u) + 1u), (b & 8u) != 0);
                }
                ieee488_device.pp_config_addressed = false;
            } else if (ieee488_device.pp_config_addressed && (b & 0x70u) == 0x70u) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (!ieee488_device.restart_loop) configure_parallel_poll(false, 0, false);
                }
                ieee488_device.pp_config_addressed = false;
            } else if (pcg(b) && b != IEEE488_CMD_PPC)
                ieee488_device.pp_config_addressed = false;
            break;
    }
    if (ieee488_device.cb->command_seen) ieee488_device.cb->command_seen(b, false);
}

/** @brief Reset the IEEE 488 device to its initial state.
 */
void ieee488_reset(bool from_power_on) {
    bool notify_remote_local = false;
    bool notify_addressed_changed = false;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        ieee488_device.talker = IEEE488_T_TIDS;
        notify_addressed_changed = (ieee488_device.listener != IEEE488_L_LIDS);
        ieee488_device.listener = IEEE488_L_LIDS;
        ieee488_device.sr = IEEE488_SR_NPRS;
        notify_remote_local = (ieee488_device.rl != IEEE488_RL_LOCS);
        ieee488_device.rl = IEEE488_RL_LOCS;
        ieee488_device.pp = IEEE488_PP_PPIS;
        ieee488_device.serial_poll_mode = false;
        ieee488_device.talk_primary_addressed = false;
        ieee488_device.listen_primary_addressed = false;
        ieee488_device.pp_config_addressed = false;
        ieee488_device.pp_configured = false;
        ieee488_device.service_pending = false;
        ieee488_device.tx_loaded = false;
        ieee488_device.restart_loop = true;
        enter_receive_role(false);
        SRQ_RELEASE();
        ieee488_device.last_atn = false;
        ieee488_device.last_idy = false;
        update_bus_role(false);
    }

    if (from_power_on) {
        notify_remote_local = true;
        notify_addressed_changed = true;
    }
    if (notify_remote_local && ieee488_device.cb->remote_changed)
        ieee488_device.cb->remote_changed(false, false);
    if (notify_addressed_changed && ieee488_device.cb->addressed_changed)
        ieee488_device.cb->addressed_changed(false);
}

/** @brief Initialize the IEEE 488 device.
 */
void ieee488_init(void) {
    memset(&ieee488_device, 0, sizeof(ieee488_device));
    ieee488_device.cfg = &cfg;
    ieee488_device.cb = &cb;
    hal_init();
    ieee488_reset(true);
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        hal_enable_bus_interrupts();
        update_bus_role(false);
    }
}

/** @brief Request or clear a service request.
 *
 * @param request true to request service, false to clear it.
 */
void ieee488_request_service(bool request) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        ieee488_device.service_pending = request;
        update_service_request();
    }
}

/** @brief Return the device to local control.
 *
 */
void ieee488_return_to_local(void) {
    /* SC LOW remains: local rtl changes device state, not the received
       REN signal. Only the system controller sends REN (2.8, 2.12.1). */
    if (ieee488_device.rl == IEEE488_RL_REMS)
        set_rl(IEEE488_RL_LOCS);
}

/** @brief Set the individual status flag, for PPOLL.
 *
 * @param v The value to set.
 */
void ieee488_set_individual_status(bool v) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.individual_status == v) return;
        ieee488_device.individual_status = v;
        if (ieee488_device.pp == IEEE488_PP_PPAS) update_bus_role(true);
    }
}

/** @brief Configure the parallel poll local settings.
 *
 * @param en Enable or disable parallel poll local.
 * @param line The DIO line to use (1-8).
 * @param sense The sense value for the parallel poll.
 */
void ieee488_set_parallel_poll_local(bool en, uint8_t line, bool sense) {
    if (en && (line < 1 || line > 8)) return;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        configure_parallel_poll(en, line, sense);
    }
}
/** @brief Check if the device is a talker.
 *
 * @return true if the device is a talker, false otherwise.
 */
bool ieee488_is_talker(void) { return ieee488_device.talker == IEEE488_T_TACS || ieee488_device.talker == IEEE488_T_SPAS; }

/** @brief Check if the device is a listener.
 *
 * @return true if the device is a listener, false otherwise.
 */
bool ieee488_is_listener(void) { return ieee488_device.listener == IEEE488_L_LACS; }

/** @brief Check if the device is in remote mode.
 *
 * @return true if the device is in remote mode, false otherwise.
 */
bool ieee488_is_remote(void) { return ieee488_device.rl == IEEE488_RL_REMS || ieee488_device.rl == IEEE488_RL_RWLS; }

/** @brief Force the acceptor to the idle state and release AH lines.
 *
 * To be called only by the main loop
 */
static inline void acceptor_force_idle(void) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        acceptor_idle();
    }
}

/** @brief Handle the acceptor state machine.
 *
 * @param atn The state of the ATN line.
 */
static void acceptor(bool atn) {
    /* AH1, 2.4: handshake every command byte and data only while LACS. */
    bool dav;
    bool rdy;
    ieee488_ah_state_t ah;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        dav = DAV_IS_ASSERTED();
        ah = ieee488_device.ah;
    }

    switch (ah) {
        case IEEE488_AH_AIDS:
        case IEEE488_AH_ANRS:
            /* IEEE 488.1: ANRS to ACRS transition requires external ready state */
            rdy = (!dav && (atn ||
                   (ieee488_device.cb->rx_ready && ieee488_device.cb->rx_ready()) ||
                   !ieee488_device.cb->rx_ready));
            ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                if (ieee488_device.restart_loop) return;
                NDAC_ASSERT();
                if (rdy) {
                    NRFD_RELEASE();
                    ieee488_device.ah = IEEE488_AH_ACRS;
                } else {
                    NRFD_ASSERT();
                    ieee488_device.ah = IEEE488_AH_ANRS;
                }
            }
            break;

        case IEEE488_AH_ACRS:
            /* No timeout here: waiting for DAV start is an idle condition, not an in-progress byte.
               Neither while accept_hold() stretches the handshake: that is the point of a hold. */
            if (ieee488_device.accept_held) {
                if (ieee488_device.cb->accept_hold &&
                    ieee488_device.cb->accept_hold(ieee488_device.held_byte, ieee488_device.held_atn, false))
                    break;
            } else if (dav) {
                uint8_t b;
                bool eoi;
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    NRFD_ASSERT();
                    eoi = EOI_IS_ASSERTED();
                    b = READ_DIO();
                }
                if (ieee488_device.restart_loop) return;
                if (atn)
                    decode_command(b);
                else if (ieee488_device.cb->rx_byte) {
                    bool is_end = eoi || (ieee488_device.cfg->eos_enabled && b == ieee488_device.cfg->eos_byte);
                    ieee488_device.cb->rx_byte(b, is_end);
                }
                if (ieee488_device.cb->accept_hold && ieee488_device.cb->accept_hold(b, atn, true)) {
                    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                        if (ieee488_device.restart_loop) return;
                        ieee488_device.held_byte = b;
                        ieee488_device.held_atn = atn;
                        ieee488_device.accept_held = true;
                    }
                    break;
                }
            } else {
                break;
            }
            ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                if (ieee488_device.restart_loop) return;
                ieee488_device.accept_held = false;
                NDAC_RELEASE();
                ieee488_device.ah = IEEE488_AH_ACDS;
                arm_handshake();
            }
            break;

        case IEEE488_AH_ACDS:
            if (!dav) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    NDAC_ASSERT();
                    ieee488_device.ah = IEEE488_AH_ANRS;
                }
            } else if (expired_handshake()) {
                acceptor_force_idle();
            }
            break;

        default:
            acceptor_force_idle();
            break;
    }
}

void ieee488_set_offline(bool offline) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.offline == offline) return;
        if (offline) {
            ieee488_device.talker = IEEE488_T_TIDS;
            ieee488_device.listener = IEEE488_L_LIDS;
            ieee488_device.serial_poll_mode = false;
            ieee488_device.talk_primary_addressed = false;
            ieee488_device.listen_primary_addressed = false;
            ieee488_device.pp_config_addressed = false;
            ieee488_device.tx_loaded = false;
            enter_receive_role(false);  // Releases DAV, EOI, NRFD, NDAC and any parallel poll response.
            SRQ_RELEASE();
            ieee488_device.offline = true;
        } else {
            ieee488_device.offline = false;
            // Resample ATN/IDY as a fresh transition, so an ongoing ATN gets the acceptor at once.
            ieee488_device.last_atn = false;
            ieee488_device.last_idy = false;
            update_bus_role(true);
        }
        ieee488_device.restart_loop = true;
    }
}

static inline void source_abort_byte(void) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        enter_talk_role();
        if (ieee488_device.talker != IEEE488_T_SPAS) ieee488_device.tx_loaded = false;
    }
}

/** @brief Handle the source state machine.
 */
static void source(void) {
    ieee488_sh_state_t sh;
    bool ndac;
    bool nrfd;
    bool serial_poll;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        sh = ieee488_device.sh;
        ndac = NDAC_IS_ASSERTED();
        nrfd = NRFD_IS_ASSERTED();
        serial_poll = ieee488_device.talker == IEEE488_T_SPAS;
    }
    switch (sh) {
        case IEEE488_SH_SIDS: {
            if (ieee488_device.restart_loop) return;
            uint8_t status = 0;
            if (serial_poll) {
                if (ieee488_device.cb->status_byte) status = ieee488_device.cb->status_byte();
            } else if (!ieee488_device.tx_loaded && ieee488_device.cb->tx_next) {
                ieee488_device.tx_loaded = ieee488_device.cb->tx_next(&ieee488_device.tx_byte, &ieee488_device.tx_end);
            }
            if (serial_poll || ieee488_device.tx_loaded) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    if (serial_poll)
                        status = (uint8_t)((status & 0xBFu) | ((ieee488_device.sr == IEEE488_SR_APRS) ? 0x40u : 0));
                    DRIVE_DIO(serial_poll ? status : ieee488_device.tx_byte, true);
                    if (ieee488_device.cfg->use_eoi && (serial_poll || ieee488_device.tx_end)) {
                        EOI_ASSERT();
                    } else {
                        EOI_RELEASE();
                    }
                    arm_T1();
                    ieee488_device.sh = IEEE488_SH_SDYS;
                    arm_handshake();
                }
            }
            break;
        }

        case IEEE488_SH_SDYS:
            if (ieee488_device.restart_loop) return;
            if (!nrfd && expired_T1()) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    DAV_ASSERT();
                    ieee488_device.sh = IEEE488_SH_STRS;
                    arm_handshake();
                }
            } else if (expired_handshake()) {
                source_abort_byte();
            }
            break;

        case IEEE488_SH_STRS:
            if (ieee488_device.restart_loop) return;
            if (!ndac) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    if (!serial_poll) {
                        ieee488_device.tx_loaded = false;
                    } else if (ieee488_device.sr == IEEE488_SR_APRS) {
                        /* Consume the request now, but keep APRS until SPAS ends. */
                        ieee488_device.service_pending = false;
                    }
                    DAV_RELEASE();
                    ieee488_device.sh = IEEE488_SH_SWNS;
                    arm_handshake();
                }
            } else if (expired_handshake()) {
                source_abort_byte();
            }
            break;

        case IEEE488_SH_SWNS:
            if (ieee488_device.restart_loop) return;
            if (ndac) {
                ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
                    if (ieee488_device.restart_loop) return;
                    enter_talk_role();
                }
            } else if (expired_handshake()) {
                source_abort_byte();
            }
            break;

        default:
            source_abort_byte();
            break;
    }
}

void ieee488_handle_atn_interrupt(void) {
    update_bus_role(false);
}

void ieee488_finish_atn_assertion(void) {
    apply_bus_role(true, true, false, false, true);
}

/** @brief Poll the IEEE 488 device states, and act upon them
 *
 * The most time sensitive tasks are done in the interrupt handler.
 * This function is called in the main loop, and handles the rest of the state machine.
 * Do NOT use blocking calls in this function, as it is expected to be called frequently and must complete quickly.
 *
 */
void ieee488_poll(void) {
    bool atn;
    bool idy;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        ieee488_device.restart_loop = false;
        if (ieee488_device.offline) return;
        atn = ieee488_device.last_atn;
        idy = ieee488_device.last_idy;
        const bool was_talker = ieee488_is_talker();
        const bool was_listener = ieee488_is_listener();

        if (IFC_IS_ASSERTED()) { /* T and L return idle within t4; PP is independent. */
            ieee488_device.talker = IEEE488_T_TIDS;
            ieee488_device.listener = IEEE488_L_LIDS;
            ieee488_device.serial_poll_mode = false;
            ieee488_device.talk_primary_addressed = false;
            ieee488_device.listen_primary_addressed = false;
        } else {
            if (ieee488_device.cfg->talk_only)
                ieee488_device.talker = atn ? IEEE488_T_TADS :
                    (ieee488_device.serial_poll_mode ? IEEE488_T_SPAS : IEEE488_T_TACS);
            if (ieee488_device.cfg->listen_only)
                ieee488_device.listener = atn ? IEEE488_L_LADS : IEEE488_L_LACS;
        }

        if (!atn) {
            const bool talking = ieee488_is_talker();
            const bool listening = ieee488_is_listener();
            if (talking && !was_talker)
                enter_talk_role();
            else if (!talking && (was_talker || listening != was_listener))
                enter_receive_role(listening);
        }
    }

    if (ieee488_device.restart_loop) return;

    /* SC LOW remains in every RL state so REN is received even in local
       mode. DC HIGH likewise remains independent of remote/local state. */
    if (!REN_IS_ASSERTED()) set_rl(IEEE488_RL_LOCS);

    bool talking;
    bool listening;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        if (ieee488_device.restart_loop) return;
        talking = !atn && ieee488_is_talker();
        listening = ieee488_is_listener();
        /* SRQ is independent of TE. Protect the shared GPIO direction register. */
        update_service_request();
        if (ieee488_device.sr == IEEE488_SR_SQRS) {
            SRQ_ASSERT();
        } else {
            SRQ_RELEASE();
        }
    }
    if (talking)
        source();
    else if (!idy && (atn || listening))
        acceptor(atn);

    // TODO: if you support multiple addresses, then this will need to move elsewhere
    if (ieee488_device.cb->addressed_changed) {
        bool addressed = false;
        ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
            addressed = (ieee488_device.listener == IEEE488_L_LADS || ieee488_device.listener == IEEE488_L_LACS);
        }
        if (addressed != ieee488_device.last_addressed) {
            ieee488_device.last_addressed = addressed;
            ieee488_device.cb->addressed_changed(addressed);
        }
    }
}
