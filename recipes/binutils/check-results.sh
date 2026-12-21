#!/bin/sh
# Warren: compare the DejaGnu summaries of binutils' `make check` with
# expected-fail.txt.
#
#   check-results.sh EXPECTED-FAIL SUM...
#
# Each SUM (gas.sum, ld.sum, binutils.sum) must exist and report expected
# passes: a suite that never started (no runtest, no expect) leaves no file or
# 0 passes and fails here.  The "# of" lines and every FAIL, XPASS, UNRESOLVED
# and ERROR line are printed; each of those lines, whole ("FAIL: ld-aarch64/x"),
# must be in EXPECTED-FAIL, which has one "LINE<TAB>reason" per line ('#'
# starts a comment).  Exit 1 on the first problem found after all are printed.
set -u
expected=$1
shift
[ -s "$expected" ] || { echo "check-results: no $expected" >&2; exit 1; }
[ $# -gt 0 ] || { echo "check-results: no summary file given" >&2; exit 1; }
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
rc=0
: > "$tmp/found"
for sum in "$@"; do
    echo "==== $sum"
    if [ ! -s "$sum" ]; then
        echo "check-results: $sum is missing or empty: the suite did not run" >&2
        rc=1
        continue
    fi
    grep -E '^# of ' "$sum"
    passes=$(sed -n 's/^# of expected passes[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$sum" | tail -n 1)
    if [ -z "$passes" ] || [ "$passes" -le 0 ]; then
        echo "check-results: $sum reports no expected passes" >&2
        rc=1
    fi
    grep -E '^(FAIL|XPASS|UNRESOLVED|ERROR):' "$sum" | tee -a "$tmp/found"
done
sort -u "$tmp/found" > "$tmp/found.u"
grep -v '^[[:space:]]*#' "$expected" | cut -f1 | grep -v '^[[:space:]]*$' | sort -u > "$tmp/expected"
comm -13 "$tmp/expected" "$tmp/found.u" > "$tmp/unexpected"
if [ -s "$tmp/unexpected" ]; then
    sed 's/^/check-results: UNEXPECTED: /' "$tmp/unexpected" >&2
    rc=1
fi
comm -23 "$tmp/expected" "$tmp/found.u" | sed 's/^/check-results: note, expected failure did not occur: /'
[ $rc -ne 0 ] || echo "check-results: every failure is in the expected-fail list"
exit $rc
