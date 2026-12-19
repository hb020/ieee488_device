
#ifndef IEEE488_HAL_TEENSY41_H
#define IEEE488_HAL_TEENSY41_H

#include <Arduino.h>
#include "ieee488_hal.h"

#ifdef teensy41
#ifdef __cplusplus
extern "C" {
#endif

/*
Hardware information:
Teensyduino version: 162
Configured CPU clock: 600 MHz
Digital pins: 55
Analog inputs: 18
ARM CPUID: 0x411FC271
Configured program flash: 8192 KiB
Detected external PSRAM: 0 MiB

PIN   GPIOn-BITm  |  GPIOn-BITm    PIN
------------------|-------------------
00  -> GPIO6-03   |   GPIO6-02  ->  01
01  -> GPIO6-02   |   GPIO6-03  ->  00
02  -> GPIO9-04   |   GPIO6-12  ->  24
03  -> GPIO9-05   |   GPIO6-13  ->  25
04  -> GPIO9-06   |   GPIO6-16  ->  19
05  -> GPIO9-08   |   GPIO6-17  ->  18
06  -> GPIO7-10   |   GPIO6-18  ->  14
07  -> GPIO7-17   |   GPIO6-19  ->  15
08  -> GPIO7-16   |   GPIO6-20  ->  40
09  -> GPIO7-11   |   GPIO6-21  ->  41
10  -> GPIO7-00   |   GPIO6-22  ->  17
11  -> GPIO7-02   |   GPIO6-23  ->  16
12  -> GPIO7-01   |   GPIO6-24  ->  22
13  -> GPIO7-03   |   GPIO6-25  ->  23
14  -> GPIO6-18   |   GPIO6-26  ->  20
15  -> GPIO6-19   |   GPIO6-27  ->  21
16  -> GPIO6-23   |   GPIO6-28  ->  38
17  -> GPIO6-22   |   GPIO6-29  ->  39
18  -> GPIO6-17   |   GPIO6-30  ->  26
19  -> GPIO6-16   |   GPIO6-31  ->  27
20  -> GPIO6-26   |   GPIO7-00  ->  10
21  -> GPIO6-27   |   GPIO7-01  ->  12
22  -> GPIO6-24   |   GPIO7-02  ->  11
23  -> GPIO6-25   |   GPIO7-03  ->  13
24  -> GPIO6-12   |   GPIO7-10  ->  06
25  -> GPIO6-13   |   GPIO7-11  ->  09
26  -> GPIO6-30   |   GPIO7-12  ->  32
27  -> GPIO6-31   |   GPIO7-16  ->  08
28  -> GPIO8-18   |   GPIO7-17  ->  07
29  -> GPIO9-31   |   GPIO7-18  ->  36
30  -> GPIO8-23   |   GPIO7-19  ->  37
31  -> GPIO8-22   |   GPIO7-28  ->  35
32  -> GPIO7-12   |   GPIO7-29  ->  34
33  -> GPIO9-07   |   GPIO8-12  ->  45
34  -> GPIO7-29   |   GPIO8-13  ->  44
35  -> GPIO7-28   |   GPIO8-14  ->  43
36  -> GPIO7-18   |   GPIO8-15  ->  42
37  -> GPIO7-19   |   GPIO8-16  ->  47
38  -> GPIO6-28   |   GPIO8-17  ->  46
39  -> GPIO6-29   |   GPIO8-18  ->  28
40  -> GPIO6-20   |   GPIO8-22  ->  31
41  -> GPIO6-21   |   GPIO8-23  ->  30
42  -> GPIO8-15   |   GPIO9-04  ->  02
43  -> GPIO8-14   |   GPIO9-05  ->  03
44  -> GPIO8-13   |   GPIO9-06  ->  04
45  -> GPIO8-12   |   GPIO9-07  ->  33
46  -> GPIO8-17   |   GPIO9-08  ->  05
47  -> GPIO8-16   |   GPIO9-22  ->  51
48  -> GPIO9-24   |   GPIO9-24  ->  48
49  -> GPIO9-27   |   GPIO9-25  ->  53
50  -> GPIO9-28   |   GPIO9-26  ->  52
51  -> GPIO9-22   |   GPIO9-27  ->  49
52  -> GPIO9-26   |   GPIO9-28  ->  50
53  -> GPIO9-25   |   GPIO9-29  ->  54
54  -> GPIO9-29   |   GPIO9-31  ->  29
 */


//   The teensy 4.1 must be used with SN75160 + SN75161/SN75162 driver chips, plus level translation.
//     * Data: SN75160 plus SN74LVC8T245 for level translation. The direction of the level translator is linked to the TE pin of the SN75160
//     * Control: SN75161/SN75162 plus TXS0108E for level translation. That chip has 10k pull-up resistors on its inputs.
//     * extra: the level shifters OE of the TXS0108E and NOE of the SN74LVC8T245 are supposed to be pulled to no OE state externally

// The NOE pin of the SN74LVC8T245 should be pulled high externally, but currently it is pulled low, which is an error.
// TODO correct the NOE pullup for the SN74LVC8T245

// The code here uses the SN75162 driver chip, but will work with the SN75161 as well, as this is device, not a controller that could live in a multi-controller environment.

// all pins are on GPIO6

// // Data pin map

#define DIO1_PIN  23
#define DIO2_PIN  22
#define DIO3_PIN  21
#define DIO4_PIN  20
#define DIO5_PIN  19
#define DIO6_PIN  18
#define DIO7_PIN  17
#define DIO8_PIN  16

// // Control pin map
#define IFC_PIN   15
#define NDAC_PIN  14
#define NRFD_PIN  41
#define DAV_PIN   40
#define EOI_PIN   39
#define REN_PIN   26
#define SRQ_PIN   38
#define ATN_PIN   27

#define SN7516X_TE_PIN 25
#define SN7516X_DC_PIN 24
#define SN7516X_SC_PIN 0

// Not Output Enable for SN74LVC8T245, supposed to be pulled high externally (error in V1 HW, V2 has this corrected, no code change needed)
#define DIO_NOE_PIN 36
// Output Enable for TXS0108E, pulled low externally
#define CTRL_OE_PIN 37

#define DIO1_BITMASK CORE_PIN23_BITMASK
#define DIO2_BITMASK CORE_PIN22_BITMASK
#define DIO3_BITMASK CORE_PIN21_BITMASK
#define DIO4_BITMASK CORE_PIN20_BITMASK
#define DIO5_BITMASK CORE_PIN19_BITMASK
#define DIO6_BITMASK CORE_PIN18_BITMASK
#define DIO7_BITMASK CORE_PIN17_BITMASK
#define DIO8_BITMASK CORE_PIN16_BITMASK
#define DAV_BITMASK CORE_PIN40_BITMASK
#define NRFD_BITMASK CORE_PIN41_BITMASK
#define NDAC_BITMASK CORE_PIN14_BITMASK
#define ATN_BITMASK CORE_PIN27_BITMASK
#define IFC_BITMASK CORE_PIN15_BITMASK
#define SRQ_BITMASK CORE_PIN38_BITMASK
#define REN_BITMASK CORE_PIN26_BITMASK
#define EOI_BITMASK CORE_PIN39_BITMASK
#define SN7516X_DC_BITMASK CORE_PIN24_BITMASK
#define SN7516X_TE_BITMASK CORE_PIN25_BITMASK
#define SN7516X_SC_BITMASK CORE_PIN0_BITMASK
#define DIO_NOE_BITMASK CORE_PIN36_BITMASK
#define CTRL_OE_BITMASK CORE_PIN37_BITMASK

#define DAV_IS_ASSERTED() ((GPIO6_PSR & DAV_BITMASK) == 0)
#define NRFD_IS_ASSERTED() ((GPIO6_PSR & NRFD_BITMASK) == 0)
#define NDAC_IS_ASSERTED() ((GPIO6_PSR & NDAC_BITMASK) == 0)
#define ATN_IS_ASSERTED() ((GPIO6_PSR & ATN_BITMASK) == 0)
#define IFC_IS_ASSERTED() ((GPIO6_PSR & IFC_BITMASK) == 0)
#define SRQ_IS_ASSERTED() ((GPIO6_PSR & SRQ_BITMASK) == 0)
#define REN_IS_ASSERTED() ((GPIO6_PSR & REN_BITMASK) == 0)
#define EOI_IS_ASSERTED() ((GPIO6_PSR & EOI_BITMASK) == 0)
// IDY = ATN & EOI
#define IDY_IS_ASSERTED() ((GPIO6_PSR & (ATN_BITMASK | EOI_BITMASK)) == 0)

// Assert: Set the pin to output and drive low. This uses a pre-cleared output register.
#define DAV_ASSERT() { GPIO6_GDIR |= DAV_BITMASK; }
#define NRFD_ASSERT() { GPIO6_GDIR |= NRFD_BITMASK; }
#define NDAC_ASSERT() { GPIO6_GDIR |= NDAC_BITMASK; }
#define ATN_ASSERT() { GPIO6_GDIR |= ATN_BITMASK; }
#define IFC_ASSERT() { GPIO6_GDIR |= IFC_BITMASK; }
#define SRQ_ASSERT() { GPIO6_GDIR |= SRQ_BITMASK; }
#define REN_ASSERT() { GPIO6_GDIR |= REN_BITMASK; }
#define EOI_ASSERT() { GPIO6_GDIR |= EOI_BITMASK; }

// Release: Set the pin to input and let the TXS pull the line up
#define DAV_RELEASE() { GPIO6_GDIR &= ~DAV_BITMASK; }
#define NRFD_RELEASE() { GPIO6_GDIR &= ~NRFD_BITMASK; }
#define NDAC_RELEASE() { GPIO6_GDIR &= ~NDAC_BITMASK; }
#define ATN_RELEASE() { GPIO6_GDIR &= ~ATN_BITMASK; }
#define IFC_RELEASE() { GPIO6_GDIR &= ~IFC_BITMASK; }
#define SRQ_RELEASE() { GPIO6_GDIR &= ~SRQ_BITMASK; }
#define REN_RELEASE() { GPIO6_GDIR &= ~REN_BITMASK; }
#define EOI_RELEASE() { GPIO6_GDIR &= ~EOI_BITMASK; }

#define ATN_ACCEPTOR_PREPARE() { \
  GPIO6_GDIR = (GPIO6_GDIR | NRFD_BITMASK | NDAC_BITMASK) & ~(DAV_BITMASK | EOI_BITMASK); \
}

#define DIO_MASK (DIO1_BITMASK | DIO2_BITMASK | DIO3_BITMASK | DIO4_BITMASK | \
                  DIO5_BITMASK | DIO6_BITMASK | DIO7_BITMASK | DIO8_BITMASK)


// Read active-low DIO lines, mapping pins 16..23 to bits 7..0.
static inline uint8_t READ_DIO(void) {
  const uint32_t pins = ~GPIO6_PSR;
  return ((pins & DIO8_BITMASK) ? 0x80 : 0) |
         ((pins & DIO7_BITMASK) ? 0x40 : 0) |
         ((pins & DIO6_BITMASK) ? 0x20 : 0) |
         ((pins & DIO5_BITMASK) ? 0x10 : 0) |
         ((pins & DIO4_BITMASK) ? 0x08 : 0) |
         ((pins & DIO3_BITMASK) ? 0x04 : 0) |
         ((pins & DIO2_BITMASK) ? 0x02 : 0) |
         ((pins & DIO1_BITMASK) ? 0x01 : 0);
}

static inline void preload_dio(uint8_t value) {
  const uint32_t high = ((value & 0x80) ? 0 : DIO8_BITMASK) |
                        ((value & 0x40) ? 0 : DIO7_BITMASK) |
                        ((value & 0x20) ? 0 : DIO6_BITMASK) |
                        ((value & 0x10) ? 0 : DIO5_BITMASK) |
                        ((value & 0x08) ? 0 : DIO4_BITMASK) |
                        ((value & 0x04) ? 0 : DIO3_BITMASK) |
                        ((value & 0x02) ? 0 : DIO2_BITMASK) |
                        ((value & 0x01) ? 0 : DIO1_BITMASK);
  GPIO6_DR_SET = high;
  GPIO6_DR_CLEAR = DIO_MASK & ~high;
}

static inline void DRIVE_DIO(uint8_t value, bool enable) {
  if (enable) {
    preload_dio(value);
    GPIO6_GDIR |= DIO_MASK;
  } else {
    GPIO6_GDIR &= ~DIO_MASK;
  }
}

static inline void SET_TE(bool enable) {
  digitalWriteFast(SN7516X_TE_PIN, enable);
}

static inline void SET_DC(bool enable) {
  digitalWriteFast(SN7516X_DC_PIN, enable);
}

static inline void SET_SC(bool enable) {
  digitalWriteFast(SN7516X_SC_PIN, enable);
}

static inline void hal_receive_dio(void) {
  if (GPIO6_DR & SN7516X_TE_BITMASK) {
    GPIO6_DR_SET = DIO_MASK;
    digitalWriteFast(DIO_NOE_PIN, HIGH);
    DRIVE_DIO(0, false);
    SET_TE(false);
    digitalWriteFast(DIO_NOE_PIN, LOW);
  }
}

static inline void hal_begin_dio_transmit(uint8_t value) {
  if (!(GPIO6_DR & SN7516X_TE_BITMASK)) {
    // TE also changes the level shifter's DIR. Isolate it before turning the GPIOs around.
    digitalWriteFast(DIO_NOE_PIN, HIGH);
    DRIVE_DIO(value, true);
    SET_TE(true);
    digitalWriteFast(DIO_NOE_PIN, LOW);
  } else {
    preload_dio(value);
  }
}

static inline void hal_talk_dio(void) { hal_begin_dio_transmit(0); }

static inline void hal_parallel_poll_dio(uint8_t mask) {
  // JP1 must select PE low so high inputs leave their bus lines passive.
  hal_begin_dio_transmit(mask);
}

#define TIME_US() (micros())
#define TIME_MS() (millis())

#ifdef __cplusplus
}
#endif
#endif  // teensy41
#endif  // IEEE488_HAL_TEENSY41_H