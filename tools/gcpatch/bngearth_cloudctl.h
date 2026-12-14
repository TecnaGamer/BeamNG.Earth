// The cloud settings control record, shared by cloudctl.lua and enginepatch_cloudctl.py.
// x86-64 little endian: "BNC1", uint32 field mask, six binary32 values (U/V share one bit).
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

#define CC_RECORD_SIZE 32
#define CC_ALL_FIELDS 31u
#define CC_NVALUES 6

static const unsigned cc_offsets[CC_NVALUES] = {0x458, 0x464, 0x468, 0x484, 0x488, 0x48c};
static const unsigned cc_bits[CC_NVALUES] = {1, 2, 4, 8, 16, 16};

struct cc_control { uint32_t mask; float values[CC_NVALUES]; };

static inline int cc_parse(const void *data, size_t len, struct cc_control *ctl) {
    static const float lo[] = {0.5f, 10.f, 0.f, 10.f, -8.f, -8.f};
    static const float hi[] = {12.f, 120.f, 2.f, 400.f, 8.f, 8.f};
    struct cc_control parsed;
    if (len != CC_RECORD_SIZE || memcmp(data, "BNC1", 4) != 0) return 0;
    memcpy(&parsed.mask, (const char *)data + 4, 4);
    if (!parsed.mask || parsed.mask & ~CC_ALL_FIELDS) return 0;
    memcpy(parsed.values, (const char *)data + 8, sizeof parsed.values);
    for (int i = 0; i < CC_NVALUES; i++) {
        float v = parsed.values[i];
        if (!isfinite(v)) return 0;
        parsed.values[i] = fmaxf(lo[i], fminf(v, hi[i]));
    }
    *ctl = parsed;
    return 1;
}
