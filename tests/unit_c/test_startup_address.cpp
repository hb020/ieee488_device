#include <Arduino.h>
#include <assert.h>

#include "ieee488.h"
#include "testdevice.h"

void setup();

static bool strap_grounded;
static bool strap_pullup;
static unsigned strap_reads;

void pinMode(uint8_t pin, uint8_t mode) {
    if (pin == 1) strap_pullup = mode == INPUT_PULLUP;
}

int digitalRead(uint8_t pin) {
    assert(pin == 1 && strap_pullup);
    ++strap_reads;
    return strap_grounded ? LOW : HIGH;
}

void ieee488_init() {}
void ieee488_poll() {}
void ieee488_reset(bool) {}
void ieee488_request_service(bool) {}
void ieee488_set_offline(bool) {}
void ieee488_set_parallel_poll_local(bool, uint8_t, bool) {}
void ieee488_set_individual_status(bool) {}

static void expect_address(uint8_t primary, bool extended, uint8_t secondary = 0) {
    assert(cfg.primary_address == primary && cfg.extended_address == extended);
    if (extended) assert(cfg.secondary_address == secondary);
}

int main() {
    setup();
    expect_address(5, false);

    strap_grounded = true;
    setup();
#ifdef teensy41
    expect_address(6, true, 1);
    assert(strap_reads == 2);

    strap_grounded = false;
    for (const char* byte = "*RST\n"; *byte; ++byte) {
        device_rx(*byte, byte[1] == '\0');
    }
    expect_address(6, true, 1);
    assert(strap_reads == 2);
#else
    expect_address(5, false);
    assert(strap_reads == 0);
#endif
}
