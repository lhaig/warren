#!/bin/sh
# Warren: compare the results of glibc's `make -k check` with
# expected-fail.txt.
#
#   check-results.sh EXPECTED-FAIL BUILDDIR CHECKLOG MIN-PASSES DIRECTORY...
#
# BUILDDIR/tests.sum holds one "STATUS: directory/test" line per test.  The
# counts per status, and per directory of UNSUPPORTED and PASS, are printed,
# and every FAIL, XPASS, UNRESOLVED and ERROR line; each of those, whole,
# must be in EXPECTED-FAIL, which has one "LINE<TAB>reason" per line ('#'
# starts a comment).  For an unlisted one the test's .out and .test-result
# files are printed.  It also fails when the run did not finish (no "Summary
# of results" in CHECKLOG), when fewer than MIN-PASSES tests passed, or when
# one of the DIRECTORY arguments has no passing test: with make -k a
# directory whose tests did not build must not go unnoticed.
set -u
expected=$1 build=$2 log=$3 minpass=$4
shift 4
[ -s "$expected" ] || { echo "check-results: no $expected" >&2; exit 1; }
[ $# -gt 0 ] || { echo "check-results: no test directory given" >&2; exit 1; }
sum=$build/tests.sum
[ -s "$sum" ] || { echo "check-results: $sum is missing or empty: the suite did not run" >&2; exit 1; }
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
rc=0
if ! grep -q '=== Summary of results ===' "$log"; then
    echo "check-results: no summary in $log: the run did not finish" >&2
    rc=1
fi
echo "==== tests.sum"
sed -n 's/^\([A-Z][A-Z]*\):.*/\1/p' "$sum" | sort | uniq -c
for status in UNSUPPORTED PASS; do
    echo "==== $status by directory"
    sed -n "s|^$status: \([^/]*\)/.*|$status \1|p" "$sum" | sort | uniq -c
done
passes=$(grep -c '^PASS: ' "$sum")
if [ "$passes" -lt "$minpass" ]; then
    echo "check-results: only $passes passes, at least $minpass expected" >&2
    rc=1
fi
for dir in "$@"; do
    if ! grep -q "^PASS: $dir/" "$sum"; then
        echo "check-results: no test of $dir passed" >&2
        rc=1
    fi
done
echo "==== failures"
grep -E '^(FAIL|XPASS|UNRESOLVED|ERROR):' "$sum" | sort -u | tee "$tmp/found"
grep -v '^[[:space:]]*#' "$expected" | cut -f1 | grep -v '^[[:space:]]*$' | sort -u > "$tmp/expected"
comm -13 "$tmp/expected" "$tmp/found" > "$tmp/unexpected"
while IFS= read -r line; do
    echo "check-results: UNEXPECTED: $line" >&2
    rc=1
    name=${line#*: }
    for suffix in out test-result; do
        if [ -f "$build/$name.$suffix" ]; then
            echo "===== $name.$suffix"
            tail -n 100 "$build/$name.$suffix"
        fi
    done
done < "$tmp/unexpected"
comm -23 "$tmp/expected" "$tmp/found" | sed 's/^/check-results: note, expected failure did not occur: /'
[ $rc -ne 0 ] || echo "check-results: every failure is in the expected-fail list"
exit $rc
