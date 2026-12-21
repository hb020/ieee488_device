# IEEE-488.1 traceability

| Standard item | Implementation |
| --- | --- |
| §1.4.3, sixteen signal lines | data + `ieee488_ctrl_line_t`, HAL logical-line API |
| §2.1 functional partition | callbacks separate device functions from interface functions |
| §2.3 SH | `source()`, states `SIDS/SDYS/STRS/SWNS`; DAV/DIO/EOI generation |
| §2.4 AH | `acceptor()`, states `AIDS/ACRS/ACDS`; NRFD/NDAC interlock |
| §2.5 T/TE | primary/secondary addressing (including untalk on a nonmatching secondary address after MTA), TIDS/TADS/TACS/SPAS, SPE/SPD, serial-poll status byte |
| §2.6 L/LE | primary/secondary addressing, LIDS/LADS/LACS, receive callback |
| §2.7 SR | NPRS/SQRS/APRS, SRQ, and constant RQS throughout SPAS |
| §2.8 RL | LOCS/LWLS/REMS/RWLS, GTL, LLO, local `rtl` API; listen addressing with REN asserted enters remote, and REN false clears remote and lockout |
| §2.9 PP | PPC/PPE/PPD/PPU configuration and ATN+EOI (`IDY`) response on assigned DIO line |
| §2.10 DC | DCL and addressed SDC callbacks |
| §2.11 DT | addressed GET callback |
| §2.12 C | intentionally absent; ATN/IFC/REN are inputs only |
| §2.13, Annex D/E | command constants and decoder |
| §3 | delegated to HAL/transceiver hardware |
| §5.7 | all command bytes are accepted by AH; irrelevant commands are ignored |

## Device bus roles

The inline role transitions in [`src/ieee488.c`](../src/ieee488.c) select
receive (TE low), talk or serial-poll source (TE high), or parallel-poll
response (TE high without a DAV handshake). ATN and EOI edge interrupts
handle poll entry and exit, including when ATN stays asserted (§2.9).
TE here means hardware talk-enable, not the extended-talker interface function.

On the Teensy, the HAL sets DC high and SC low before enabling the level
shifters, keeping ATN, REN and IFC as bus inputs and SRQ as a bus output
(SN75162B function table). The Teensy target does not configure status LEDs.
For parallel poll, set JP1 to PE low so unasserted
DIO lines are passive (§3.3.1). Verify the DIO level shifter's active-low OE
is held high at hardware reset. Neither the edge interrupts nor a successful
build establish timing compliance: measure t2 and t5 at the bus connector
(§3.8, Table 39).

Run the host role-transition and protocol regression tests with:

```sh
cc -std=c11 -Itests/unit_c/role_mock -Iinclude src/ieee488.c tests/unit_c/test_roles.c -o /tmp/ieee488-test-roles
/tmp/ieee488-test-roles
```

Run the host regression for interrupted fixture replies with:

```sh
c++ -std=c++11 -Itests/unit_c/role_mock -Iinclude src/testdevice.cpp tests/unit_c/test_fixture_streams.cpp -o /tmp/ieee488-test-streams
/tmp/ieee488-test-streams
```

Run the host startup-address regression for both firmware targets with:

```sh
(
    set -e
    for target in teensy41 ATmega4809; do
        c++ -std=c++11 -D"$target" -Itests/unit_c/role_mock -Iinclude \
            src/main.cpp src/testdevice.cpp tests/unit_c/test_startup_address.cpp \
            -o /tmp/ieee488-test-address
        /tmp/ieee488-test-address
    done
)
```

## Command table

| Code | Message | Scope/action |
| ---: | --- | --- |
| `0x01` | GTL | addressed listener; RL transition |
| `0x04` | SDC | addressed listener; selected device clear |
| `0x05` | PPC | addressed listener; enter parallel-poll configuration |
| `0x08` | GET | addressed listener; device trigger |
| `0x09` | TCT | ignored (no C function) |
| `0x11` | LLO | universal local lockout |
| `0x14` | DCL | universal device clear |
| `0x15` | PPU | universal parallel-poll unconfigure |
| `0x18` | SPE | universal serial-poll enable |
| `0x19` | SPD | universal serial-poll disable |
| `0x20..0x3e` | LAD | listener primary address |
| `0x3f` | UNL | unlisten |
| `0x40..0x5e` | TAD | talker primary address |
| `0x5f` | UNT | untalk |
| `0x60..0x6f` | PPE/SAD | parallel-poll enable or secondary address, state-dependent |
| `0x70..0x7f` | PPD/SAD | parallel-poll disable or secondary address, state-dependent |
