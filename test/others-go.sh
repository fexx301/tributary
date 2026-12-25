#!/bin/sh
# others-go.sh NAME THREADS ENVIRONMENT...: in the machine, runs one of the twelve in a directory of its own, and says how long it took from its start to its end, and what came out.
O=/o; . /o/what.sh; n=$1 t=$2; shift 2
a=$(what "$n" | cut -d'|' -f1 | sed "s/THREADS/$t/g") dir=$(what "$n" | cut -d'|' -f2) f=$(what "$n" | cut -d'|' -f3-)
grep -q " /tmp tmpfs" /proc/mounts || mount -t tmpfs tmpfs /tmp; rm -rf /tmp/run; mkdir -p "/tmp/run/$dir" /tmp/run/data/srad; cp /o/picture.pgm /tmp/run/data/srad/image.pgm; cd "/tmp/run/$dir" || exit 1
# lavaMD makes its input from the clock: test/clock.c
[ "$n" != lavamd ] || before="/o/bin/clock.so "
s=$(cut -d' ' -f1 /proc/uptime)
# shellcheck disable=SC2086
env KMP_AFFINITY=disabled OMP_NUM_THREADS="$t" LD_PRELOAD="${before:-}${LIBRARY:-}" "$@" HOME=/tmp LD_LIBRARY_PATH=/l /l/loader "/o/bin/$n" $a > said 2> err; rc=$?
e=$(cut -d' ' -f1 /proc/uptime); { echo "exit $rc"; eval "$f"; } > /tmp/counts 2>&1
echo "took $s $e $rc $(sha256sum < /tmp/counts | cut -c1-16) $(wc -l < /tmp/counts)"; head -12 /tmp/counts | sed 's/^/counts /'
grep -E 'region|merged|stays|shared out|off:' err | sed 's/^/tributary /'; [ "$rc" = 0 ] || tail -5 err; grep -iE 'runtime|kernel|_ms|raw_iter|Triad' said | head -8 | cut -c1-200 | sed 's/^/own /'
