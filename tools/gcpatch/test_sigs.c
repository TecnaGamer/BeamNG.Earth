// Offline check of the Linux patches' target search (bngearth_sigscan.h) against a BeamNG.drive.x64 file:
//   cc -O2 -o test_sigs test_sigs.c -DPATCH_TERFAST (or -DPATCH_TEXKEEP or -DPATCH_CLOUDCTL) -lm -pthread;   ./test_sigs BeamNG.drive.x64 [mode]
//   (./test_sigs --synthetic: no game file, the refusal contract alone)
// The file is laid out as the loader does (each PT_LOAD at base + vaddr, R_X86_64_RELATIVE relocations applied, so
// the vtables hold real addresses), then the patch's own locate function runs on it exactly as in the game.
// mode: "ok" (default) prints the targets; "flip" changes one matched byte of the first function and expects a
// refusal; "dup" copies the first function's code into free code space and expects "2 matches".
#define BNGE_SIGTEST 1
#if defined(PATCH_TERFAST)
#include "bngearth_terfast.c"
#define IS_TERFAST 1
#elif defined(PATCH_TEXKEEP)
#include "bngearth_texkeep.c"
#define IS_TERFAST 0
#elif defined(PATCH_CLOUDCTL)
#include "bngearth_cloudctl.c"
#include "test_cloudctl.h"
#else
#error define PATCH_TERFAST, PATCH_TEXKEEP or PATCH_CLOUDCTL
#endif
#include <fcntl.h>
#include <sys/stat.h>

static int load(const char *path, struct bnge_main *m) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror(path); return 0; }
    struct stat st;
    fstat(fd, &st);
    unsigned char *f = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    if (f == MAP_FAILED) return 0;
    const Elf64_Ehdr *eh = (const Elf64_Ehdr *)f;
    const Elf64_Phdr *ph = (const Elf64_Phdr *)(f + eh->e_phoff);
    uint64_t top = 0;
    for (int i = 0; i < eh->e_phnum; i++)
        if (ph[i].p_type == PT_LOAD && ph[i].p_vaddr + ph[i].p_memsz > top) top = ph[i].p_vaddr + ph[i].p_memsz;
    unsigned char *img = mmap(NULL, top + 0x10000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (img == MAP_FAILED) return 0;
    memset(m, 0, sizeof *m);
    m->seen = 1;
    m->base = (uintptr_t)img;
    uint64_t rela = 0, relasz = 0;
    for (int i = 0; i < eh->e_phnum; i++) {
        if (ph[i].p_type == PT_GNU_RELRO) { m->relro_start = m->base + ph[i].p_vaddr; m->relro_end = m->relro_start + ph[i].p_memsz; }
        if (ph[i].p_type == PT_DYNAMIC) {
            const Elf64_Dyn *d = (const Elf64_Dyn *)(f + ph[i].p_offset);
            for (; d->d_tag != DT_NULL; d++) {
                if (d->d_tag == DT_RELA) rela = d->d_un.d_ptr;
                if (d->d_tag == DT_RELASZ) relasz = d->d_un.d_val;
            }
        }
        if (ph[i].p_type != PT_LOAD) continue;
        memcpy(img + ph[i].p_vaddr, f + ph[i].p_offset, ph[i].p_filesz);
        m->seg[m->nseg].start = m->base + ph[i].p_vaddr;
        m->seg[m->nseg].end = m->base + ph[i].p_vaddr + ph[i].p_memsz;
        m->seg[m->nseg].end_file = m->base + ph[i].p_vaddr + ph[i].p_filesz;
        m->seg[m->nseg].flags = (int)ph[i].p_flags;
        m->nseg++;
    }
    // (DT_RELA is a vaddr: the loaded image has it)
    for (uint64_t off = 0; rela && off + sizeof(Elf64_Rela) <= relasz; off += sizeof(Elf64_Rela)) {
        const Elf64_Rela *r = (const Elf64_Rela *)(img + rela + off);
        if (ELF64_R_TYPE(r->r_info) == R_X86_64_RELATIVE) {
            uint64_t v = m->base + (uint64_t)r->r_addend;
            memcpy(img + r->r_offset, &v, 8);
        }
    }
    return 1;
}

#if IS_TERFAST
#define LOCATE tf_locate
#define TARGETS tf_targets
#define PRIMARY &tf_bounds, &tf_mats, &tf_vb
#elif defined(PATCH_CLOUDCTL)
#define LOCATE cc_locate
#define TARGETS cc_targets
#define PRIMARY &cc_regen, &cc_offset, &cc_ctor, &cc_panel, &cc_id
#else
#define LOCATE tk_locate
#define TARGETS tk_targets
#define PRIMARY &tk_create, &tk_loader, &tk_destroy_self
#endif

// --synthetic (no game file): the locate function's refusal contract (bnge_refuse). Each signature the function
// searches first is laid alone in a fake code segment, so each is found once and a later check (a callee's code, a
// constant, the globals) refuses: what it returns must be its why buffer, written (r290: tf_locate / tk_locate returned
// a string literal there and the constructors printed the unwritten buffer).
static int test_synthetic(void) {
    size_t size = (size_t)1 << 20;
    unsigned char *img = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (img == MAP_FAILED) return 2;
    struct bnge_main m;
    memset(&m, 0, sizeof m);
    m.seen = 1;
    m.base = (uintptr_t)img;
    m.nseg = 1;
    m.seg[0].start = m.base;
    m.seg[0].end = m.seg[0].end_file = m.base + size;
    m.seg[0].flags = PF_R | PF_X;
    const struct bnge_sig *prim[] = {PRIMARY};
    for (size_t i = 0; i < sizeof prim / sizeof *prim; i++) {
        if (0x1000 + (i + 1) * 0x4000 > size || prim[i]->len > 0x4000) { printf("FAIL: layout\n"); return 1; }
        memcpy(img + 0x1000 + i * 0x4000, prim[i]->code, prim[i]->len);
        uintptr_t at;
        if (bnge_sig_find(&m, prim[i], &at) != 1) { printf("FAIL: %s not laid out once\n", prim[i]->name); return 1; }
    }
    struct TARGETS t;
    char why[160];
    memset(why, 0xaa, sizeof why);           // (unwritten: no NUL in it)
    const char *r = LOCATE(&m, &t, why, sizeof why);
    if (!r) { printf("FAIL: not refused\n"); return 1; }
    if (r != why) { printf("FAIL: the refusal is not the why buffer (%s)\n", r); return 1; }
    if (!memchr(why, 0, sizeof why) || !why[0]) { printf("FAIL: why not written\n"); return 1; }
    if (strstr(why, "matches")) { printf("FAIL: refused by a first search, not a later check: %s\n", why); return 1; }
    printf("refused: %s\nPASS\n", why);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--synthetic")) return test_synthetic();
#if IS_TERFAST
    if (argc == 2 && !strcmp(argv[1], "--status")) {     // terfast's install lines for every hook outcome (tf_status_lines)
        for (int k = 0; k < 4; k++) {
            char first[400], found[256];
            tf_status_lines(first, sizeof first, found, sizeof found, k & 1, (k >> 1) & 1, 0x10, 0x20, 0x30, "ab");
            printf("mats %d holes %d\tfirst\t%s\tfound\t%s\n", k & 1, (k >> 1) & 1, first, found);
        }
        return 0;
    }
#endif
#if defined(PATCH_CLOUDCTL)
    if (argc == 2 && !strcmp(argv[1], "--control")) return test_cloudctl();
#endif
    if (argc < 2) { fprintf(stderr, "usage: %s BeamNG.drive.x64 [ok|flip|dup]\n", argv[0]); return 2; }
    const char *mode = argc > 2 ? argv[2] : "ok";
    struct bnge_main m;
    if (!load(argv[1], &m)) return 2;
    char why[160];
    const char *r;
#if IS_TERFAST
    struct tf_targets t;
    const struct bnge_sig *sig0 = &tf_bounds;
#elif defined(PATCH_CLOUDCTL)
    struct cc_targets t;
    const struct bnge_sig *sig0 = &cc_regen;
#else
    struct tk_targets t;
    const struct bnge_sig *sig0 = &tk_create;
#endif
    if (strcmp(mode, "ok") != 0) {
        uintptr_t at;
        if (bnge_sig_find(&m, sig0, &at) != 1) { printf("FAIL: %s not found before the change\n", sig0->name); return 1; }
        if (!strcmp(mode, "flip")) {
            uint32_t i = sig0->len / 2;
            while (!((sig0->mask[i >> 3] >> (i & 7)) & 1)) i++;
            ((unsigned char *)at)[i] ^= 0x01;
        } else {                   // dup: into the last bytes of the executable segment's file part
            for (int k = 0; k < m.nseg; k++)
                if (m.seg[k].flags & PF_X) {
                    unsigned char *dst = (unsigned char *)((m.seg[k].end_file - sig0->len - 64) & ~(uintptr_t)63);
                    memcpy(dst, (void *)at, sig0->len);
                }
        }
    }
#if IS_TERFAST
    r = tf_locate(&m, &t, why, sizeof why);
    if (!r) printf("terfast: bounds %#lx mats %#lx vb %#lx xform %#lx mats_tail %#lx get_transform %#lx vb_scan %#lx "
                   "vb_body %#lx vb_after %#lx\n", t.bounds - m.base, t.mats - m.base, t.vb - m.base, t.xform - m.base,
                   t.mats_tail - m.base, t.get_transform - m.base, t.vb_scan - m.base, t.vb_body - m.base,
                   t.vb_after - m.base);
#elif defined(PATCH_CLOUDCTL)
    r = cc_locate(&m, &t, why, sizeof why);
    if (!r) {
        const struct bnge_sig *sigs[] = {&cc_regen, &cc_offset, &cc_ctor, &cc_panel, &cc_id};
        for (size_t i = 0; i < sizeof sigs / sizeof *sigs; i++) {
            uintptr_t at;
            int n = bnge_sig_find(&m, sigs[i], &at);
            printf("%s: %d match at %#lx\n", sigs[i]->name, n, at - m.base);
        }
        printf("cloudctl: singleton %#lx id %#lx vtable %#lx\n", t.layer - m.base, t.id - m.base, t.vtable - m.base);
    }
#else
    r = tk_locate(&m, &t, why, sizeof why);
    if (!r) {
        printf("texkeep: create %#lx loader %#lx request_delete %#lx destroy_self %#lx ret_cached %#lx ret_packed %#lx slots",
               t.create - m.base, t.loader - m.base, t.request_delete - m.base, t.destroy_self - m.base,
               t.ret_cached - m.base, t.ret_packed - m.base);
        for (int i = 0; i < t.nslots; i++) printf(" %#lx", (uintptr_t)t.slots[i] - m.base);
        printf("\n");
    }
#endif
    if (r) printf("refused: %s\n", r);
    if (!strcmp(mode, "ok")) return r ? 1 : 0;
    return r ? 0 : 1;              // flip / dup: a refusal is the pass
}
