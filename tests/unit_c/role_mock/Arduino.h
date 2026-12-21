#pragma once

#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

constexpr int HEX = 16;
constexpr int DEC = 10;
constexpr int LOW = 0;
constexpr int HIGH = 1;
constexpr int INPUT_PULLUP = 2;
constexpr int OUTPUT = 1;
constexpr int LED_BUILTIN = 13;

void pinMode(uint8_t pin, uint8_t mode);
int digitalRead(uint8_t pin);
inline void digitalWrite(uint8_t, uint8_t) {}
inline void delay(unsigned long) {}
inline uint32_t millis() { return 0; }

static struct {
    void begin(unsigned long) {}
    void setTimeout(unsigned long) {}
    int available() { return 0; }
    int read() { return -1; }
    template <typename... Args> void print(Args...) {}
    template <typename... Args> void println(Args...) {}
} Serial;
