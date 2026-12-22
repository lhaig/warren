#!/bin/sh
# Warren: fail unless what a cook installs is marked for AArch64 BTI, PAC and
# GCS.  One file, copied into each recipe directory that runs it
# (build-source.sh takes recipes/NAME only).
#
#   check-branch-protection.sh ROOT [EXCEPTIONS]
# Every ELF program and shared library under ROOT, found by its magic, must
# have all three features in its property note (readelf -nW).  EXCEPTIONS has
# one "PATH<TAB>MISSING<TAB>reason" per line ('#' starts a comment): PATH as
# below ROOT ("/usr/lib64/x.so.1"), MISSING the features it lacks, out of
# "BTI PAC GCS".  A file that lacks other features than its line says, a listed
# file that is marked and a listed file that is not there all fail.
#
#   check-branch-protection.sh --objects FILE...
# Relocatable objects and archives: every member that has code must be marked
# with all three, by the property note (gas marks assembly there) or by the
# build attributes (gcc marks C and C++ there, readelf -AW); a member with
# neither must have no code.
set -u
export LC_ALL=C
fail() { echo "check-branch-protection: $*" >&2; exit 1; }
[ $# -gt 0 ] || fail "usage: $0 ROOT [EXCEPTIONS] | --objects FILE..."
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT

if [ "$1" = --objects ]; then
    shift
    [ $# -gt 0 ] || fail "no file given"
    rc=0
    for f in "$@"; do
        readelf -SW -nW -AW "$f" > "$tmp/out" || fail "readelf failed on $f"
        awk -v file="$f" '
            function reset() { seen = code = 0; note = attrs = "" }
            function all(s) { return s ~ /BTI/ && s ~ /PAC/ && s ~ /GCS/ }
            function report() {
                if (!seen) return
                total++
                if (all(note)) bynote++
                else if (all(attrs)) byattr++
                else if (!code) nocode++
                else {
                    unmarked++
                    print "check-branch-protection: UNMARKED with code: " member \
                        " (note:" note ", attributes:" attrs ")" | "cat >&2"
                }
                reset()
            }
            BEGIN { member = file; reset() }
            /^File: / { report(); member = substr($0, 7) }
            /^Section Headers:/ { seen = 1 }
            /^ *\[ *[0-9]+\] / {
                s = $0
                sub(/^ *\[ *[0-9]+\] /, "", s)
                # name type address offset size es flags link info alignment
                if (split(s, a, " ") == 10 && a[7] ~ /X/ && a[5] !~ /^0+$/) code = 1
            }
            /AArch64 feature:/ { note = $0; sub(/.*AArch64 feature:/, "", note) }
            /Tag_Feature_(BTI|PAC|GCS):[ \t]+1 / {
                t = $1
                sub(/^Tag_Feature_/, "", t)
                sub(/:$/, "", t)
                attrs = attrs " " t
            }
            END {
                report()
                if (!total) {
                    print "check-branch-protection: no object in " file | "cat >&2"
                    exit 1
                }
                printf "%s: %d objects: %d marked by note, %d by attributes, " \
                    "%d unmarked without code, %d unmarked with code\n", \
                    file, total, bynote, byattr, nocode, unmarked
                exit unmarked > 0
            }' "$tmp/out" || rc=1
    done
    exit $rc
fi

root=${1%/}
[ -d "$root" ] || fail "no directory $1"
: > "$tmp/exceptions"
if [ $# -gt 1 ]; then
    [ -f "$2" ] || fail "no exceptions file $2"
    # PATH<TAB>the missing features in the order below<TAB>reason
    awk -F '\t' '
        /^[ \t]*(#|$)/ { next }
        {
            n = split($2, m, " ")
            want = ""
            found = 0
            split("BTI PAC GCS", all, " ")
            for (i = 1; i <= 3; i++)
                for (j = 1; j <= n; j++)
                    if (m[j] == all[i]) { want = want (want ? " " : "") all[i]; found++ }
            if (NF != 3 || $1 !~ /^\// || $3 == "" || !n || found != n) {
                print "check-branch-protection: bad exception line: " $0 | "cat >&2"
                exit 1
            }
            print $1 "\t" want "\t" $3
        }' "$2" > "$tmp/exceptions" || exit 1
fi
find "$root" -type f > "$tmp/files" || fail "cannot list $root"
: > "$tmp/seen"
total=0
marked=0
named=0
rc=0
# read from a file, not from a pipe: rc is the shell's own
while IFS= read -r f; do
    magic=$(od -An -N4 -tx1 "$f") || fail "cannot read $f"
    [ "$(echo $magic)" = "7f 45 4c 46" ] || continue
    readelf -h -nW "$f" > "$tmp/out" || fail "readelf failed on $f"
    grep -Eq '^ *Type: *(EXEC|DYN) ' "$tmp/out" || continue
    total=$((total + 1))
    have=$(sed -n 's/.*AArch64 feature://p' "$tmp/out")
    missing=
    for x in BTI PAC GCS; do
        case $have in
        *$x*) ;;
        *) missing="${missing:+$missing }$x" ;;
        esac
    done
    path=${f#"$root"}
    echo "$path" >> "$tmp/seen"
    want=$(awk -F '\t' -v p="$path" '$1 == p { print $2 }' "$tmp/exceptions")
    if [ -n "$want" ] && [ "$missing" != "$want" ]; then
        echo "check-branch-protection: $path is listed as missing $want but is missing ${missing:-nothing}" >&2
        rc=1
    elif [ -n "$want" ]; then
        named=$((named + 1))
        reason=$(awk -F '\t' -v p="$path" '$1 == p { print $3 }' "$tmp/exceptions")
        echo "exception: $path: missing $missing: $reason"
    elif [ -n "$missing" ]; then
        echo "check-branch-protection: UNMARKED: $path: missing $missing" >&2
        rc=1
    else
        marked=$((marked + 1))
        echo "marked BTI PAC GCS: $path"
    fi
done < "$tmp/files"
[ $total -gt 0 ] || fail "no ELF program or shared library under $1"
cut -f 1 "$tmp/exceptions" > "$tmp/listed"
while IFS= read -r path; do
    grep -qxF "$path" "$tmp/seen" || {
        echo "check-branch-protection: listed as an exception, but no such file: $path" >&2
        rc=1
    }
done < "$tmp/listed"
echo "check-branch-protection: $total programs and shared libraries, $marked marked, $named named exceptions"
exit $rc
