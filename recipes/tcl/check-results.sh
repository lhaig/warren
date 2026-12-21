#!/bin/sh
# Warren: compare the result of tcl's `make test` with expected-fail.txt.
#
#   check-results.sh EXPECTED-FAIL TEST-LOG
#
# tcltest's exit status is not trusted: the "all.tcl: Total N Passed N Skipped
# N Failed N" line is.  The failing tests are the names of the "==== NAME
# DESCRIPTION FAILED" lines, and the test files that exited with errors (the
# lines under "Test files exiting with errors:") count as "exit: FILE".
# EXPECTED-FAIL has one "NAME<TAB>reason" per line ('#' starts a comment).
# Exit 1 when the summary line is missing, nothing passed, a failure is not in
# the list or the failures found differ in number from the summary's Failed.
set -u
expected=$1
log=$2
[ -s "$log" ] || { echo "check-results: no test log $log" >&2; exit 1; }
summary=$(grep -E '^all\.tcl:[[:space:]]+Total[[:space:]]+[0-9]+' "$log" | tail -n 1)
if [ -z "$summary" ]; then
    echo "check-results: no 'all.tcl: Total' line in $log: the test run did not finish" >&2
    exit 1
fi
echo "tcl test summary: $summary"
passed=$(echo "$summary" | sed -n 's/.*Passed[[:space:]]*\([0-9][0-9]*\).*/\1/p')
failed=$(echo "$summary" | sed -n 's/.*Failed[[:space:]]*\([0-9][0-9]*\).*/\1/p')
if [ -z "$passed" ] || [ -z "$failed" ]; then
    echo "check-results: cannot read Passed and Failed from: $summary" >&2
    exit 1
fi
if [ "$passed" -le 0 ]; then
    echo "check-results: no test passed" >&2
    exit 1
fi
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
sed -n 's/^==== \([^ ]*\) .* FAILED$/\1/p' "$log" | sort -u > "$tmp/tests"
sed -n '/^Test files exiting with errors:/,$p' "$log" |
    sed -n 's/^[[:space:]][[:space:]]*\([^[:space:]]*\.test\)$/exit: \1/p' | sort -u > "$tmp/files"
cat "$tmp/tests" "$tmp/files" | sort -u > "$tmp/found"
grep -v '^[[:space:]]*#' "$expected" | cut -f1 | grep -v '^[[:space:]]*$' | sort -u > "$tmp/expected"
n=$(wc -l < "$tmp/tests" | tr -d ' ')
if [ "$n" -ne "$failed" ]; then
    echo "check-results: the summary says Failed $failed but $n failing test names were found" >&2
    exit 1
fi
while read -r t; do
    echo "tcl test failure: $t"
done < "$tmp/found"
comm -13 "$tmp/expected" "$tmp/found" > "$tmp/unexpected"
if [ -s "$tmp/unexpected" ]; then
    sed 's/^/check-results: UNEXPECTED failure: /' "$tmp/unexpected" >&2
    exit 1
fi
comm -23 "$tmp/expected" "$tmp/found" | sed 's/^/check-results: note, expected failure did not occur: /'
echo "check-results: every failure is in the expected-fail list"
