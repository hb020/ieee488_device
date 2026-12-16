#include "ieee488_hal.h"
#include <assert.h>

uint8_t input_lines, output_lines, input_data, output_data;
bool te;
unsigned int atn_acceptor_preparations;
ieee488_config_t cfg = {.primary_address = 5, .use_eoi = true};
ieee488_callbacks_t cb;

bool hal_init(void) { return true; }
void hal_enable_bus_interrupts(void) {}

uint8_t READ_DIO(void) {
    assert(!te);
    return input_data;
}

void DRIVE_DIO(uint8_t value, bool enable) {
    assert(te);
    output_data = enable ? value : 0;
}

void hal_receive_dio(void) {
    assert(!(output_lines & (LINE(DAV) | LINE(EOI))));
    output_data = 0;
    te = false;
}

void hal_parallel_poll_dio(uint8_t mask) {
    assert(!(output_lines & (LINE(DAV) | LINE(EOI) | LINE(NRFD) | LINE(NDAC))));
    te = true;
    output_data = mask;
}

void hal_talk_dio(void) { hal_parallel_poll_dio(0); }

static void edge(uint8_t lines) {
    input_lines = lines;
    ieee488_handle_atn_interrupt();
}

static void send_command(uint8_t command) {
    ieee488_poll();
    assert(!te && !(output_lines & LINE(NRFD)));
    input_data = command;
    input_lines |= LINE(DAV);
    ieee488_poll();
    assert(!(output_lines & LINE(NDAC)));
    input_lines &= ~LINE(DAV);
    ieee488_poll();
}

static bool send_byte_with_atn_edge(uint8_t *byte, bool *end) {
    *byte = 0xA5;
    *end = true;
    edge(LINE(ATN));
    return true;
}

static void test_talk_turnaround(void) {
    edge(LINE(ATN));
    send_command(IEEE488_TAD(5));
    assert(!te);
    edge(0);
    assert(te && ieee488_is_talker());

    cb.tx_next = send_byte_with_atn_edge;
    ieee488_poll();
    cb.tx_next = NULL;
    assert(!te && !output_data && (output_lines & LINE(NDAC)));

    edge(0);
    ieee488_poll();
    assert(te && output_data == 0xA5 && (output_lines & LINE(EOI)));
    ieee488_set_parallel_poll_local(true, 3, false);
    // The device's own outgoing EOI must not be used as a poll request.
    edge(LINE(ATN));
    assert(!te && ieee488_device.pp == IEEE488_PP_PPSS);
    edge(0);
    assert(te);

    input_lines = LINE(IFC);
    ieee488_poll();
    assert(!te && !ieee488_is_talker() && !output_lines);
}

static void test_atn_acceptor_fast_prepare(void) {
    const unsigned int preparations = atn_acceptor_preparations;
    edge(LINE(ATN));
    assert(atn_acceptor_preparations == preparations + 1);
    assert((output_lines & (LINE(NRFD) | LINE(NDAC))) == (LINE(NRFD) | LINE(NDAC)));

    edge(0);
    edge(LINE(ATN) | LINE(EOI));
    assert(atn_acceptor_preparations == preparations + 1);
}

static void test_fast_atn_then_identify(void) {
    ieee488_set_parallel_poll_local(true, 3, false);
    input_lines = LINE(ATN);
    ATN_ACCEPTOR_PREPARE();

    // EOI arrives after the ISR's sample, while the ATN transition is being completed.
    input_lines |= LINE(EOI);
    ieee488_finish_atn_assertion();
    assert(ieee488_device.last_atn && !ieee488_device.last_idy);
    assert(!te && output_lines == (LINE(NRFD) | LINE(NDAC)));

    edge(LINE(ATN) | LINE(EOI));
    assert(ieee488_device.last_idy && te && output_data == 0x04 && !output_lines);
}

static void test_parallel_poll_edges(void) {
    edge(LINE(ATN));
    send_command(IEEE488_LAD(5));
    send_command(IEEE488_CMD_PPC);
    send_command(IEEE488_PPE(8, true));

    edge(LINE(ATN) | LINE(EOI));
    assert(te && !output_data && !output_lines);
    ieee488_set_individual_status(true);
    assert(te && output_data == 0x80);
    ieee488_poll();
    assert(te && output_data == 0x80 && !output_lines);

    edge(LINE(ATN));
    assert(!te && !output_data && (output_lines & LINE(NDAC)));
    send_command(IEEE488_CMD_SPE);
    send_command(IEEE488_TAD(5));
    edge(LINE(ATN) | LINE(EOI));
    assert(te && output_data == 0x80);

    edge(LINE(EOI));
    assert(te && !output_data && !output_lines && ieee488_device.talker == IEEE488_T_SPAS);
}

static bool not_ready(void) { return false; }

static void test_listener_role(void) {
    edge(LINE(ATN));
    send_command(IEEE488_LAD(5));
    edge(0);
    cb.rx_ready = not_ready;
    ieee488_poll();
    assert(!te && ieee488_is_listener() && (output_lines & LINE(NRFD)));
    cb.rx_ready = NULL;
    ieee488_poll();
    assert(!(output_lines & LINE(NRFD)) && (output_lines & LINE(NDAC)));
}

static void test_remote_local_lockout(void) {
    edge(LINE(ATN) | LINE(REN));
    send_command(IEEE488_LAD(5));
    send_command(IEEE488_CMD_LLO);
    assert(ieee488_device.rl == IEEE488_RL_RWLS);

    input_lines &= ~LINE(REN);
    ieee488_poll();
    assert(ieee488_device.rl == IEEE488_RL_LOCS);

    input_lines |= LINE(REN);
    ieee488_poll();
    assert(ieee488_device.rl == IEEE488_RL_LOCS);
    send_command(IEEE488_CMD_LLO);
    assert(ieee488_device.rl == IEEE488_RL_LWLS);
    input_lines &= ~LINE(REN);
    ieee488_poll();
    assert(ieee488_device.rl == IEEE488_RL_LOCS);

    input_lines |= LINE(REN);
    send_command(IEEE488_LAD(5));
    assert(ieee488_device.rl == IEEE488_RL_REMS);
}

static bool read_serial_poll_rqs(void) {
    ieee488_poll();
    ieee488_poll();
    assert(output_lines & LINE(DAV));
    bool rqs = (output_data & 0x40u) != 0;
    input_lines = 0;
    ieee488_poll();
    assert(!(output_lines & LINE(DAV)));
    input_lines = LINE(NDAC);
    ieee488_poll();
    return rqs;
}

static void test_serial_poll_service_request(void) {
    edge(LINE(ATN));
    send_command(IEEE488_TAD(5));
    edge(0);
    cb.tx_next = send_byte_with_atn_edge;
    ieee488_poll();
    cb.tx_next = NULL;

    ieee488_request_service(true);
    ieee488_poll();
    assert(output_lines & LINE(SRQ));
    edge(LINE(ATN));
    send_command(IEEE488_CMD_SPE);
    send_command(IEEE488_TAD(5));
    edge(LINE(NDAC));
    assert(read_serial_poll_rqs());
    assert(!(output_lines & LINE(SRQ)));
    ieee488_request_service(false);
    assert(read_serial_poll_rqs());

    edge(LINE(ATN));
    edge(LINE(NDAC));
    assert(!read_serial_poll_rqs());
    ieee488_request_service(true);
    assert(!read_serial_poll_rqs());
    assert(!(output_lines & LINE(SRQ)));

    edge(LINE(ATN));
    send_command(IEEE488_CMD_SPD);
    assert(output_lines & LINE(SRQ));
    edge(LINE(NDAC));
    ieee488_poll();
    assert(te && output_data == 0xA5);
}

static void test_extended_talker_other_secondary_address(void) {
    cfg.extended_address = true;
    cfg.secondary_address = 1;
    edge(LINE(ATN));
    send_command(IEEE488_TAD(5));
    send_command(IEEE488_SAD(1));
    edge(0);
    assert(te && ieee488_is_talker());

    edge(LINE(ATN));
    send_command(IEEE488_TAD(5));
    send_command(IEEE488_SAD(2));
    edge(0);
    assert(!te && !ieee488_is_talker());
}

int main(void) {
    ieee488_init();
    test_atn_acceptor_fast_prepare();
    input_lines = 0;
    ieee488_reset(false);
    test_fast_atn_then_identify();
    input_lines = 0;
    ieee488_reset(false);
    test_talk_turnaround();
    input_lines = 0;
    ieee488_reset(false);
    test_parallel_poll_edges();
    input_lines = 0;
    ieee488_reset(false);
    test_listener_role();
    input_lines = 0;
    ieee488_reset(false);
    test_remote_local_lockout();
    input_lines = 0;
    ieee488_reset(false);
    test_serial_poll_service_request();
    input_lines = 0;
    ieee488_reset(false);
    test_extended_talker_other_secondary_address();
    return 0;
}
