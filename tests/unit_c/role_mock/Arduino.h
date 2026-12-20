#pragma once

#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

constexpr int HEX = 16;
inline uint32_t millis() { return 0; }

static struct {
    template <typename... Args> void print(Args...) {}
    template <typename... Args> void println(Args...) {}
} Serial;
