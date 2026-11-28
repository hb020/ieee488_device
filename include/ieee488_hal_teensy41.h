

#include <Arduino.h>
#include "ieee488_hal.h"

#ifdef teensy41
#ifdef __cplusplus
extern "C" {
#endif

/* The teensy 4.1 must be used with SN75160 + SN75161/SN75162  driver chips for proper IEEE 488 communication */
// The code here uses the SN75162 driver chip

// In AR488 style, use of the SN7516X driver chips is defined as follows
#define SN7516X
#define SN7516X_TE 25
#define SN7516X_DC 24
#define SN7516X_SC 0


// Data pin map

#define DIO1_PIN  23
#define DIO2_PIN  22
#define DIO3_PIN  21
#define DIO4_PIN  20
#define DIO5_PIN  19
#define DIO6_PIN  18
#define DIO7_PIN  17
#define DIO8_PIN  16

// Control pin map
#define IFC_PIN   15
#define NDAC_PIN  14
#define NRFD_PIN  41
#define DAV_PIN   40
#define EOI_PIN   39
#define REN_PIN   26
#define SRQ_PIN   38
#define ATN_PIN   27

#define TIME_US() (micros())
#define TIME_MS() (millis())

#ifdef __cplusplus
}
#endif
#endif  // teensy41