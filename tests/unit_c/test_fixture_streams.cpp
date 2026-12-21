#include "testdevice.h"
#include "ieee488.h"
#include <assert.h>

int debug_level = 0;
ieee488_config_t cfg = {};

void load_config(bool) { cfg.use_eoi = true; }
void ieee488_request_service(bool) {}
void ieee488_set_offline(bool) {}
void ieee488_reset(bool) {}

static void command(const char* text) {
    for (; *text; ++text) device_rx(*text, text[1] == '\0');
}

static void expect_byte(uint8_t expected, bool last = false) {
    uint8_t byte;
    bool end;
    assert(device_tx(&byte, &end));
    assert(byte == expected);
    assert(end == last);
}

int main() {
    cfg.use_eoi = true;
    const char* intervening[] = {"*CLS\n", "*RST\n", "*IDN?\n", ""};
    for (const char* clear : intervening) {
        command("RAWRD? 96\n");
        for (unsigned i = 0; i < 4; ++i) expect_byte(i * 37 + 11);

        command(clear);
        command("LONGRD? 3\n");
        expect_byte('0');
        expect_byte('1');
        expect_byte('2');
        expect_byte('\r');
        expect_byte('\n', true);
    }

    // DEBUG selects the console level, rejects levels above 2 and survives *RST.
    command("DEBUG 2\n");
    command("DEBUG 3\n");
    assert(debug_level == 2);
    command("SYST:ERR?\n");
    expect_byte('-');
    expect_byte('2');
    command("*RST\n");
    command("DEBUG?\n");
    expect_byte('2');
    expect_byte('\r');
    expect_byte('\n', true);
    command("DEBUG 0\n");
    assert(debug_level == 0);
}
