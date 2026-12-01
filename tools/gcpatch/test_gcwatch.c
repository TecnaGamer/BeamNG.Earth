// The level-flag watcher of bngearth_gcpatch.c starts only for a patch that can act (the grass byte found, or the cloud
// settings ready): cc -O2 -Dpthread_create=test_pthread_create -o test_gcwatch test_gcwatch.c -pthread; ./test_gcwatch
// (build.sh). The cloud settings are stubbed here; the grass is switched off (BNGEARTH_GCPATCH_OFF), its byte set by
// hand where a case needs it.
#include "bngearth_gcpatch.c"
#include <sys/stat.h>

static int cloud_ready, watchers, others;
void bnge_cloudctl_init(void) {}
void bnge_cloudctl_poll(int on, int level_changed) { (void)on; (void)level_changed; }
void bnge_cloudctl_no_watcher(void) {}
int bnge_cloudctl_ready(void) { return cloud_ready; }

int test_pthread_create(pthread_t *t, const pthread_attr_t *attr, void *(*fn)(void *), void *arg) {
    (void)t; (void)attr; (void)arg;
    if (fn == watch_flag) watchers++;
    else others++;          // (bnge_report_sticky's level-start repeat of the grass's "off": not the watcher)
    return 1;               // (not started: the case is the call itself)
}

int main(void) {
    char dir[] = "/tmp/bnge-gcwatch-XXXXXX", temp[600];
    if (!mkdtemp(dir)) return 2;
    snprintf(temp, sizeof temp, "%s/temp", dir);
    mkdir(temp, 0700);
    setenv("BNGEARTH_USER_DIR", dir, 1);
    setenv("BNGEARTH_GCPATCH_OFF", "1", 1);
    static unsigned char byte = STOCK;
    struct { unsigned char *imm; int cloud, want; const char *what; } cases[] = {
        {NULL, 0, 0, "grass off, clouds off or failed: no watcher"},
        {NULL, 1, 1, "grass off, clouds ready: watcher"},
        {&byte, 0, 1, "grass ready, clouds off: watcher"},
        {&byte, 1, 1, "both ready: one watcher"},
    };
    int n = 0, ok = 0;
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        g_imm = cases[i].imm;
        cloud_ready = cases[i].cloud;
        watchers = 0;
        bngearth_start();
        n++;
        if (watchers == cases[i].want) ok++;
        else fprintf(stderr, "FAIL: %s (%d watchers)\n", cases[i].what, watchers);
    }
    char path[700];
    snprintf(path, sizeof path, "%s/beamngEarth_gcpatch.txt", temp);
    unlink(path);
    rmdir(temp);
    rmdir(dir);
    printf("gcpatch level-flag watcher start: %d/%d passed\n", ok, n);
    return ok != n;
}
