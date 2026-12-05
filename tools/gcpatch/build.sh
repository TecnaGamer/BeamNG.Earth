#!/bin/sh
# Build the preload library (README.md): tools/gcpatch/build/libbngearth_gcpatch.so
# (the grass patch bngearth_gcpatch.c, texkeep bngearth_texkeep.c, terfast bngearth_terfast.c, dtsmooth bngearth_dtsmooth.c with its filter
# bngearth_dtfilter.h, and cloud settings bngearth_cloudctl.c: one library, a switch and a status file each).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${BNGE_GCPATCH_OUT:-$HERE/build}
mkdir -p "$OUT"
${CC:-gcc} -O2 -Wall -Wextra -o "$OUT/test_dtfilter" "$HERE/test_dtfilter.c" -lm
"$OUT/test_dtfilter"
${CC:-gcc} -O2 -Wall -Wextra -DPATCH_CLOUDCTL -o "$OUT/test_cloudctl" "$HERE/test_sigs.c" -lm -pthread
"$OUT/test_cloudctl" --control
${CC:-gcc} -O2 -Wall -Wextra -Dpthread_create=test_pthread_create -o "$OUT/test_gcwatch" "$HERE/test_gcwatch.c" -pthread
"$OUT/test_gcwatch"
${CC:-gcc} -shared -fPIC -O2 -ffp-contract=off -Wall -Wextra -fcf-protection=full -pthread -o "$OUT/libbngearth_gcpatch.so" \
    "$HERE/bngearth_gcpatch.c" "$HERE/bngearth_texkeep.c" "$HERE/bngearth_dtsmooth.c" "$HERE/bngearth_terfast.c" "$HERE/bngearth_cloudctl.c" -lm
echo "built $OUT/libbngearth_gcpatch.so"
echo "Steam > BeamNG.drive > Properties > Launch options:"
echo "  LD_PRELOAD=\"$OUT/libbngearth_gcpatch.so:\$LD_PRELOAD\" %command%"
