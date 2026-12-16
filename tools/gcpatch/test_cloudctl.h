// Linux cloudctl tests for the real parser and watcher state on stand-in CloudLayer data.
static int cc_checks, cc_failed;
#define CC_CHECK(expr) do { \
    cc_checks++; \
    if (!(expr)) { fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #expr); cc_failed++; } \
} while (0)

static void set_float(void *addr, float f) { memcpy(addr, &f, 4); }
static float get_float(const void *addr) { float f; memcpy(&f, addr, 4); return f; }

// The off switches (both names on Linux too) and readiness: off or not found is never ready (no watcher thread).
static int test_cloudctl_env(void) {
    int before = cc_checks, failed = cc_failed;
    char dir[] = "/tmp/bnge-cloudctl-env-XXXXXX", temp[600];
    CC_CHECK(mkdtemp(dir) != NULL);
    snprintf(temp, sizeof temp, "%s/temp", dir);
    mkdir(temp, 0700);
    setenv("BNGEARTH_USER_DIR", dir, 1);
    static const struct { const char *off, *win, *status; } cases[] = {
        {"1", NULL, "off (BNGEARTH_CLOUDCTL_OFF=1)"},
        {"yes", NULL, "off (BNGEARTH_CLOUDCTL_OFF=1)"},
        {NULL, "0", "off (BNGEARTH_CLOUDCTL_WIN=0)"},
        {"0", "0", "off (BNGEARTH_CLOUDCTL_WIN=0)"},
        {"0", "1", "not applied: another game build"},   // (this test program is no game: its signatures are absent)
        {NULL, NULL, "not applied: another game build"},
    };
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        if (cases[i].off) setenv("BNGEARTH_CLOUDCTL_OFF", cases[i].off, 1); else unsetenv("BNGEARTH_CLOUDCTL_OFF");
        if (cases[i].win) setenv("BNGEARTH_CLOUDCTL_WIN", cases[i].win, 1); else unsetenv("BNGEARTH_CLOUDCTL_WIN");
        g_targets.layer = 1;            // (left from an earlier state: init must clear it)
        bnge_cloudctl_init();
        CC_CHECK(!strncmp(g_status, cases[i].status, strlen(cases[i].status)));
        CC_CHECK(!bnge_cloudctl_ready());
    }
    unsetenv("BNGEARTH_CLOUDCTL_OFF");
    unsetenv("BNGEARTH_CLOUDCTL_WIN");
    char status[700];
    snprintf(status, sizeof status, "%s/beamngEarth_cloudctl.txt", temp);
    unlink(status);
    rmdir(temp);
    rmdir(dir);
    int n = cc_checks - before;
    printf("cloudctl Linux off switches: %d/%d passed\n", n - (cc_failed - failed), n);
    return cc_failed != failed;
}

static int test_cloudctl(void) {
    unsigned char raw[CC_RECORD_SIZE + 1] = "BNC1\x1f";
    struct cc_control ctl;
    for (size_t n = 0; n < CC_RECORD_SIZE; n++) CC_CHECK(!cc_parse(raw, n, &ctl));
    CC_CHECK(!cc_parse(raw, sizeof raw, &ctl));
    CC_CHECK(cc_parse(raw, CC_RECORD_SIZE, &ctl) && ctl.mask == CC_ALL_FIELDS);
    raw[3] = '2';
    CC_CHECK(!cc_parse(raw, CC_RECORD_SIZE, &ctl));
    raw[3] = '1';
    raw[4] = 0;
    CC_CHECK(!cc_parse(raw, CC_RECORD_SIZE, &ctl));
    raw[4] = 32;
    CC_CHECK(!cc_parse(raw, CC_RECORD_SIZE, &ctl));
    raw[4] = 3;  // hostile floats rejected in masked-out fields too
    const float bad[] = {NAN, INFINITY, -INFINITY};
    for (int i = 0; i < CC_NVALUES; i++) {
        for (size_t j = 0; j < sizeof bad / sizeof *bad; j++) {
            set_float(raw + 8 + 4*i, bad[j]);
            CC_CHECK(!cc_parse(raw, CC_RECORD_SIZE, &ctl));
        }
        set_float(raw + 8 + 4*i, 0);
    }
    raw[4] = 31;
    for (int i = 0; i < CC_NVALUES; i++) set_float(raw + 8 + 4*i, -3e38f);
    CC_CHECK(cc_parse(raw, CC_RECORD_SIZE, &ctl));
    const float lo[] = {0.5f, 10, 0, 10, -8, -8};
    for (int i = 0; i < CC_NVALUES; i++) CC_CHECK(ctl.values[i] == lo[i]);
    for (int i = 0; i < CC_NVALUES; i++) set_float(raw + 8 + 4*i, 3e38f);
    CC_CHECK(cc_parse(raw, CC_RECORD_SIZE, &ctl));
    const float hi[] = {12, 120, 2, 400, 8, 8};
    for (int i = 0; i < CC_NVALUES; i++) CC_CHECK(ctl.values[i] == hi[i]);
    printf("cloudctl Linux parser/clamps: %d/%d passed\n", cc_checks - cc_failed, cc_checks);
    int parser_checks = cc_checks, parser_failed = cc_failed;

    _Alignas(8) unsigned char fake[0x500] = {0};
    uintptr_t layer = (uintptr_t)fake, table = 8, renderer = 16;
    uint32_t id = 42;
    g_mem = open("/proc/self/mem", O_RDONLY | O_CLOEXEC);
    CC_CHECK(g_mem >= 0);
    g_targets = (struct cc_targets){(uintptr_t)&layer, (uintptr_t)&id, table};
    memcpy(fake, &table, 8);
    memcpy(fake + 0xa0, &id, 4);
    memcpy(fake + 0x420, &renderer, 8);
    for (int i = 0; i < CC_NVALUES; i++) set_float(fake + cc_offsets[i], (float)i + 1);

    ctl.mask = 3;
    CC_CHECK(!strncmp(update(&ctl, 1), "applied", 7));
    CC_CHECK(get_float(fake + 0x458) == 12 && get_float(fake + 0x464) == 120);
    CC_CHECK(get_float(fake + 0x468) == 3);
    ctl.mask = 1;
    CC_CHECK(!strncmp(update(&ctl, 1), "applied", 7));
    CC_CHECK(get_float(fake + 0x464) == 2);
    ctl.mask = 0;
    CC_CHECK(!strncmp(update(&ctl, 0), "stock", 5));
    CC_CHECK(get_float(fake + 0x458) == 1 && g_saved_mask == 0);

    ctl.mask = 3;
    update(&ctl, 1);
    id++;
    ctl.mask = 0;
    CC_CHECK(!strncmp(update(&ctl, 0), "ready", 5) && get_float(fake + 0x458) == 12);
    // Same address reused by a different id: discard the earlier baseline.
    memcpy(fake + 0xa0, &id, 4);
    set_float(fake + 0x458, 7);
    CC_CHECK(get_float(fake + 0x458) == 7 && !strncmp(update(&ctl, 0), "stock", 5));
    CC_CHECK(get_float(fake + 0x458) == 7 && g_saved_mask == 0);
    if (g_mem >= 0) close(g_mem);
    g_mem = -1;
    int state_checks = cc_checks - parser_checks;
    printf("cloudctl Linux watcher state: %d/%d passed\n", state_checks - (cc_failed - parser_failed), state_checks);
    return test_cloudctl_env() || cc_failed != 0;
}
