#ifndef TEST_ATOMIC_H
#define TEST_ATOMIC_H

// Host tests invoke bus interrupts explicitly, between atomic sections.
#define ATOMIC_BLOCK(type) for (bool once = true; once; once = false)

#endif
