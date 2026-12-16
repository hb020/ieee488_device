#ifndef TEST_IEEE488_HAL_H
#define TEST_IEEE488_HAL_H

#include "ieee488.h"

extern uint8_t input_lines, output_lines, input_data, output_data;
extern bool te;
extern unsigned int atn_acceptor_preparations;

#define LINE(line) (1u << IEEE488_##line)
#define ASSERTED(line) ((input_lines | output_lines) & LINE(line))
#define DAV_IS_ASSERTED() ASSERTED(DAV)
#define NRFD_IS_ASSERTED() ASSERTED(NRFD)
#define NDAC_IS_ASSERTED() ASSERTED(NDAC)
#define EOI_IS_ASSERTED() ASSERTED(EOI)
#define ATN_IS_ASSERTED() ASSERTED(ATN)
#define IFC_IS_ASSERTED() ASSERTED(IFC)
#define REN_IS_ASSERTED() ASSERTED(REN)

#define DAV_ASSERT() (output_lines |= LINE(DAV))
#define EOI_ASSERT() (output_lines |= LINE(EOI))
#define NRFD_ASSERT() (output_lines |= LINE(NRFD))
#define NDAC_ASSERT() (output_lines |= LINE(NDAC))
#define SRQ_ASSERT() (output_lines |= LINE(SRQ))
#define DAV_RELEASE() (output_lines &= ~LINE(DAV))
#define EOI_RELEASE() (output_lines &= ~LINE(EOI))
#define NRFD_RELEASE() (output_lines &= ~LINE(NRFD))
#define NDAC_RELEASE() (output_lines &= ~LINE(NDAC))
#define SRQ_RELEASE() (output_lines &= ~LINE(SRQ))
#define ATN_ACCEPTOR_PREPARE() { \
    ++atn_acceptor_preparations; \
    output_lines &= ~(LINE(DAV) | LINE(EOI)); \
    output_lines |= LINE(NRFD) | LINE(NDAC); \
}
#define TIME_US() 0u

uint8_t READ_DIO(void);
void DRIVE_DIO(uint8_t value, bool enable);
void hal_receive_dio(void);
void hal_talk_dio(void);
void hal_parallel_poll_dio(uint8_t mask);
bool hal_init(void);
void hal_enable_bus_interrupts(void);

#endif
