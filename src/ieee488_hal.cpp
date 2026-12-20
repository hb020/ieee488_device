#include <Arduino.h>
#include "ieee488_hal.h"

#ifdef ATmega4809

// See "ieee488_hal_ATmega4809.h" for the HAL interface definition.

static const uint8_t bus_edge_mask = (1 << 6) | (1 << 0); // ATN (PC6), EOI (PC0)

ISR(PORTC_PORT_vect) {
  const uint8_t edges = VPORTC.INTFLAGS & bus_edge_mask;
  if (edges) {
    VPORTC.INTFLAGS = edges;
    ieee488_handle_atn_interrupt();
  }
#ifdef DAV_INTR_HANDLER
  VPORTC.INTFLAGS = (1 << 1);
#endif
}

#ifdef DAV_INTR_HANDLER
void hal_control_DAV_interrupt(bool enable) {
  if (enable) {
    PORTC.PIN1CTRL |= PORT_ISC_FALLING_gc; // Enable interrupt on LOW for DAV (PC1)
  } else {
    PORTC.PIN1CTRL &= ~PORT_ISC_gm; // Disable interrupt on DAV (PC1)
  }
}
#endif

/** @brief Initialize the HAL.
 * @return true if initialization was successful, false otherwise.
 */
bool hal_init(void) {
  
  // Set data pins to input_pullup, no interrupts
  PORTD.PIN0CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN1CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN2CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN3CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN4CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN5CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN6CTRL = PORT_PULLUPEN_bm;
  PORTD.PIN7CTRL = PORT_PULLUPEN_bm;
  PORTD.DIRCLR = 0b11111111;

  // Set control pins to input_pullup, no interrupts, so we don't have to worry about them being driven low by the device when we are not driving them.
  PORTC.PIN0CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN1CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN2CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN3CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN4CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN5CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN6CTRL = PORT_PULLUPEN_bm;
  PORTC.PIN7CTRL = PORT_PULLUPEN_bm;
  PORTC.DIRCLR = 0b11111111; // input_pullup, no interrupts. Could also have used PORTC.DIR = 0b00000000; but this is more explicit.
  
#ifdef USE_VPORTS
  // Enable VPORTs for faster access to control lines
  // Assert = DIR out, low; Release = DIR in (because pullup)
  // So I set all outputs to 0
  VPORTC.OUT = 0b00000000;
  VPORTC.DIR = 0b00000000; // Set all control lines to input
#endif

  return true;
}

void hal_enable_bus_interrupts(void) {
  VPORTC.INTFLAGS = bus_edge_mask;
  PORTC.PIN6CTRL |= PORT_ISC_BOTHEDGES_gc;
  PORTC.PIN0CTRL |= PORT_ISC_BOTHEDGES_gc;
#ifdef DAV_INTR_HANDLER
  hal_control_DAV_interrupt(true);
#endif
  CPUINT.LVL1VEC = PORTC_PORT_vect_num;
}

#endif  // ATmega4809

#ifdef teensy41
bool hal_init(void) {
  digitalWriteFast(DIO_NOE_PIN, HIGH);
  digitalWriteFast(CTRL_OE_PIN, LOW);
  pinMode(DIO_NOE_PIN, OUTPUT);
  pinMode(CTRL_OE_PIN, OUTPUT);

  // Startup state:
  // - all DIO lines released (input)
  // - all control lines released (input)
  const uint8_t bus_pins[] = {
      DIO8_PIN, DIO7_PIN, DIO6_PIN, DIO5_PIN, DIO4_PIN, DIO3_PIN, DIO2_PIN, DIO1_PIN,
      NDAC_PIN, IFC_PIN, REN_PIN, ATN_PIN, SRQ_PIN, EOI_PIN, DAV_PIN, NRFD_PIN};
  for (uint8_t pin : bus_pins)
    pinMode(pin, INPUT);
  // The TXS pull-ups release these channels when the MCU stops sinking them.
  GPIO6_DR_CLEAR = NDAC_BITMASK | SRQ_BITMASK | EOI_BITMASK | DAV_BITMASK | NRFD_BITMASK;

  // Set control pin initial states (do that before switching them to output to avoid glitched signals)
  SET_TE(false);
  SET_DC(true);
  SET_SC(false);
  pinMode(SN7516X_TE_PIN, OUTPUT);
  pinMode(SN7516X_DC_PIN, OUTPUT);
  pinMode(SN7516X_SC_PIN, OUTPUT);

  digitalWriteFast(DIO_NOE_PIN, LOW);
  digitalWriteFast(CTRL_OE_PIN, HIGH);
  return true;
}

FASTRUN static void bus_gpio_isr(void) {
  const uint32_t edges = GPIO6_ISR & (ATN_BITMASK | EOI_BITMASK);
  if (edges) {
    GPIO6_ISR = edges;
    if ((edges & ATN_BITMASK) && !ieee488_device.last_atn && !ieee488_device.offline &&
        (GPIO6_PSR & (ATN_BITMASK | EOI_BITMASK)) == EOI_BITMASK) {
      ATN_ACCEPTOR_PREPARE();
      ieee488_finish_atn_assertion();
    } else {
      // EOI low may be IDY or our own outgoing END; let the protocol distinguish them.
      ieee488_handle_atn_interrupt();
    }
  }
  asm volatile("dsb" ::: "memory");
}

void hal_enable_bus_interrupts(void) {
  attachInterrupt(ATN_PIN, ieee488_handle_atn_interrupt, CHANGE);
  attachInterrupt(EOI_PIN, ieee488_handle_atn_interrupt, CHANGE);
  // With interrupts still masked by the caller, replace Teensy's shared dispatcher.
  // ATN and EOI must remain the only GPIO6-9 interrupt users.
  attachInterruptVector(IRQ_GPIO6789, bus_gpio_isr);
  NVIC_SET_PRIORITY(IRQ_GPIO6789, 0);
}
#endif // teensy41