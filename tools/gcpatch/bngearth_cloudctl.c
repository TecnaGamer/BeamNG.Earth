// Data-only volumetric cloud settings while BeamNG.Earth's flag and control record are present.
// The grass watcher's 250 ms poll runs this too. No calls into the engine or writes to its code.
#define _GNU_SOURCE
#include "bngearth_sigs.h"
#include "bngearth_cloudctl.h"
#include <fcntl.h>
#include <sys/stat.h>

#define TAG "bngearth-cloudctl"
#define STATUS_FILE "beamngEarth_cloudctl.txt"
#define CTL_FILE "beamngearth_clouds_ctl"

// The singleton installation in CloudLayer::onAdd: reads +0xa0 (object id) and stores both globals.
static const unsigned char cc_id_code[] = {
    0x8b, 0x83, 0xa0, 0, 0, 0, 0xbf, 0x68, 0x01, 0, 0, 0x48, 0x89, 0x1d, 0, 0, 0, 0, 0x89, 0x05, 0, 0, 0, 0,
};
static const unsigned char cc_id_mask[] = {0xff, 0x3f, 0x0c};
static const struct bnge_sig cc_id = {"cc_layer_id", sizeof cc_id_code, cc_id_code, cc_id_mask, 0, 14, 0x13c176f};
struct cc_targets { uintptr_t layer, id, vtable; };
static struct cc_targets g_targets;
static char g_ctl_path[512], g_found[160];
static const char *g_status;
static int g_mem = -1;

static int cc_locate(const struct bnge_main *m, struct cc_targets *t, char *why, size_t size) {
    const struct bnge_sig *sigs[] = {&cc_regen, &cc_offset, &cc_ctor, &cc_panel, &cc_id};
    uintptr_t at[sizeof sigs / sizeof *sigs];
    for (size_t i = 0; i < sizeof sigs / sizeof *sigs; i++) {
        int n = bnge_sig_find(m, sigs[i], &at[i]);
        if (n != 1) {
            snprintf(why, size, "%s: %d matches", sigs[i]->name, n);
            return 0;
        }
    }
    uintptr_t layer = bnge_rel_target(at[0], 7, 11);
    uintptr_t id = bnge_rel_target(at[4], 20, 24);
    uintptr_t vt = bnge_rel_target(at[2], 0x35, 0x39);
    if (layer != bnge_rel_target(at[1], 7, 11) || layer != bnge_rel_target(at[4], 14, 18)
        || layer % 8 || id % 4 || !bnge_mapped(m, layer - m->base, 8, PF_R | PF_W)
        || !bnge_mapped(m, id - m->base, 4, PF_R | PF_W)
        || vt % 8 || vt < m->relro_start || vt + 8 > m->relro_end || !m->relro_end) {
        snprintf(why, size, "unexpected CloudLayer globals or vtable");
        return 0;
    }
    *t = (struct cc_targets){layer, id, vt};
    return 1;
}

static int read_ctl(struct cc_control *ctl) {
    unsigned char raw[CC_RECORD_SIZE + 1];
    struct stat st;
    int fd = open(g_ctl_path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 0;
    ssize_t n = -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size == CC_RECORD_SIZE)
        n = read(fd, raw, sizeof raw);
    close(fd);
    return n == CC_RECORD_SIZE && cc_parse(raw, (size_t)n, ctl);
}

struct cc_layer { uintptr_t addr; uint32_t id; };
static struct cc_layer g_owner;
static unsigned g_saved_mask;
static uint32_t g_saved[CC_NVALUES];

static int read_layer(struct cc_layer *layer) {
    uintptr_t addr = __atomic_load_n((uintptr_t *)g_targets.layer, __ATOMIC_RELAXED);
    uint32_t id = __atomic_load_n((uint32_t *)g_targets.id, __ATOMIC_RELAXED);
    if (!addr || addr % 8 || addr > INTPTR_MAX - 0x500 || id == UINT32_MAX) return 0;
    unsigned char head[0x428];
    uintptr_t vt, renderer;
    uint32_t actual_id;
    // Reads through /proc/self/mem can fail cleanly if the engine unmaps the object underneath us.
    if (pread(g_mem, head, sizeof head, (off_t)addr) != sizeof head) return 0;
    memcpy(&vt, head, 8);
    memcpy(&actual_id, head + 0xa0, 4);
    memcpy(&renderer, head + 0x420, 8);
    if (vt != g_targets.vtable || actual_id != id || !renderer
        || addr != __atomic_load_n((uintptr_t *)g_targets.layer, __ATOMIC_RELAXED)
        || id != __atomic_load_n((uint32_t *)g_targets.id, __ATOMIC_RELAXED)) return 0;
    *layer = (struct cc_layer){addr, id};
    return 1;
}

static int same_layer(struct cc_layer a, struct cc_layer b) {
    return a.addr == b.addr && a.id == b.id;
}

static int read_values(uintptr_t addr, uint32_t values[CC_NVALUES]) {
    unsigned char data[0x48c + 4 - 0x458];
    if (pread(g_mem, data, sizeof data, (off_t)(addr + cc_offsets[0])) != sizeof data) return 0;
    for (int i = 0; i < CC_NVALUES; i++) memcpy(&values[i], data + cc_offsets[i] - cc_offsets[0], 4);
    return 1;
}

static const char *update(const struct cc_control *ctl, int on) {
    if (!ctl->mask && !g_saved_mask)
        return on ? "ready (stock; no valid control record)" : "ready (stock outside the BeamNG.Earth level)";
    struct cc_layer layer, check;
    if (!read_layer(&layer)) return "ready (waiting for a valid CloudLayer)";
    if (!same_layer(layer, g_owner)) {
        g_saved_mask = 0;
        g_owner = layer;
    }
    uint32_t have[CC_NVALUES];
    if (!read_values(layer.addr, have)) return "ready (CloudLayer settings unavailable)";
    for (int i = 0; i < CC_NVALUES; i++) {
        unsigned bit = 1u << i;
        if ((ctl->mask & cc_bits[i]) && !(g_saved_mask & bit)) {
            float stock;
            memcpy(&stock, &have[i], 4);
            if (!isfinite(stock)) return "not applied: invalid stock CloudLayer settings";
        }
    }
    for (int i = 0; i < CC_NVALUES; i++) {
        unsigned bit = 1u << i;
        int use = ctl->mask & cc_bits[i];
        if (!use && !(g_saved_mask & bit)) continue;
        uint32_t take;
        if (use) memcpy(&take, &ctl->values[i], 4);
        else take = g_saved[i];
        if (take != have[i]) {
            if (!read_layer(&check) || !same_layer(layer, check)) return "ready (CloudLayer changed during update)";
            if (use && !(g_saved_mask & bit)) {
                g_saved[i] = have[i];
                g_saved_mask |= bit;
            }
            // x86-64 aligned 4-byte store. The object can still be destroyed after the identity check.
            __atomic_store_n((uint32_t *)(layer.addr + cc_offsets[i]), take, __ATOMIC_RELAXED);
        }
        if (!use) g_saved_mask &= ~bit;
    }
    return ctl->mask ? "applied (BeamNG.Earth level; settings)" : "stock (settings restored)";
}

void bnge_cloudctl_poll(int on, int level_changed) {
    if (!g_status) return;
    const char *state = g_status;
    if (g_targets.layer) {
        struct cc_control ctl = {0};
        if (on) read_ctl(&ctl);
        state = update(&ctl, on);
    }
    if (level_changed || strcmp(state, g_status)) {
        char msg[400];
        snprintf(msg, sizeof msg, "%s%s", state, g_found);
        bnge_report(TAG, STATUS_FILE, msg);
        g_status = state;
    }
}

// The off switches, the same on both platforms (enginepatch.py cloudctl_env_off): BNGEARTH_CLOUDCTL_OFF set to
// anything but 0, or BNGEARTH_CLOUDCTL_WIN=0 (named for Windows, honoured here too). NULL when on.
static const char *cc_env_off(void) {
    const char *off = getenv("BNGEARTH_CLOUDCTL_OFF");
    const char *win = getenv("BNGEARTH_CLOUDCTL_WIN");
    if (off && *off && strcmp(off, "0")) return "off (BNGEARTH_CLOUDCTL_OFF=1)";
    if (win && !strcmp(win, "0")) return "off (BNGEARTH_CLOUDCTL_WIN=0)";
    return NULL;
}

// Ready to act: found in this build and its memory readable (the level-flag watcher is needed for it).
int bnge_cloudctl_ready(void) {
    return g_targets.layer != 0 && g_mem >= 0;
}

void bnge_cloudctl_init(void) {
    const char *off = cc_env_off();
    static char failure[320];
    memset(&g_targets, 0, sizeof g_targets);
    g_found[0] = 0;
    if (off) {
        g_status = off;
    } else {
        struct bnge_main m;
        char why[160], id[80];
        bnge_find_main(&m);
        bnge_build_id(id, sizeof id);
        if (!cc_locate(&m, &g_targets, why, sizeof why)) {
            snprintf(failure, sizeof failure, "not applied: another game build (%s; build id %s); stock", why, id);
            g_status = failure;
        } else if ((g_mem = open("/proc/self/mem", O_RDONLY | O_CLOEXEC)) < 0) {
            g_targets.layer = 0;
            g_status = "not applied: cannot read CloudLayer through /proc/self/mem";
        } else {
            snprintf(g_found, sizeof g_found, "; found by signature: singleton %#lx; build id %s",
                     g_targets.layer - m.base, id);
            bnge_temp_path(g_ctl_path, sizeof g_ctl_path, CTL_FILE);
            g_status = "ready (stock outside the BeamNG.Earth level)";
        }
    }
    char msg[480];
    snprintf(msg, sizeof msg, "%s%s", g_status, g_found);
    bnge_report(TAG, STATUS_FILE, msg);
}

void bnge_cloudctl_no_watcher(void) {
    if (g_mem >= 0) {
        close(g_mem);
        bnge_report(TAG, STATUS_FILE, "not applied: no thread for the level flag");
    }
}
