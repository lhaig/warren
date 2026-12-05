#!/bin/bash
# Check the cooked conary trove on the bootstrap label.
#
# Usage (in the container):  check-conary.sh
#   devenv/run bash /distro/check-conary.sh
#
# 1. every requirement of conary and its components is provided by a trove on
#    the label (conary_state.py report; requirement -> provider, UNRESOLVED
#    ones fail the script); each dependency the recipe drops is listed with
#    its provider or "none"
# 2. conary's site-packages directory is one the python3-libs capsule owns
# 3. components and file counts
# 4. smoke: the trove's changeset is unpacked (ccs2tar) into a scratch tree
#    under $BOOT/smoke and `conary --version` runs from it, from a directory
#    that holds no conary package, with PYTHONPATH set to the scratch tree's
#    site-packages only; the modules' __file__ must be under the scratch tree
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

STATE=$HERE/conary_state.py
repo_init
trap 'repo_stop; rm -rf "$BOOT/smoke"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

T=$BOOT/check
rm -rf "$T"
mkdir -p "$T"

echo "== requirements"
repo_conary rq conary --components --deps > "$T/deps.txt"
python3 "$STATE" requires < "$T/deps.txt" > "$T/requires.txt"
python3 "$STATE" dropped > "$T/dropped.txt"
resolve() {
    HOME=$BOOT/home PYTHONPATH=$SRC python3 "$HERE/resolve_deps.py" \
        "$REPO_LABEL" < "$1" > "$2"
}
resolve "$T/requires.txt" "$T/requires.tsv"
resolve "$T/dropped.txt" "$T/dropped.tsv"
status=0
python3 "$STATE" report "$T/requires.tsv" "$T/dropped.tsv" || status=1

echo "== site-packages"
repo_conary rq conary:python --ls > "$T/python.ls"
sitedir=$(python3 "$STATE" sitedir < "$T/python.ls")
repo_conary rq python3-libs:rpm --ls > "$T/python3-libs.ls"
if python3 "$STATE" owns "$sitedir" < "$T/python3-libs.ls"; then
    echo "$sitedir is owned by python3-libs:rpm"
else
    echo "$sitedir is NOT owned by python3-libs:rpm" >&2
    status=1
fi

echo "== components"
repo_conary rq conary --components --labels | sed 's/=.*//'
for c in $(repo_conary rq conary --components --labels | sed -n 's/^ *\(conary:[a-z]*\)=.*/\1/p'); do
    printf '%s %s files\n' "$c" "$(repo_conary rq "$c" --ls | wc -l)"
done

# /usr/bin/rpm2cpio belongs to the rpm capsule; conary must not ship it
for c in $(repo_conary rq conary --components --labels | sed -n 's/^ *\(conary:[a-z]*\)=.*/\1/p'); do
    # Capture first: grep -q exits on the first match and the SIGPIPE to
    # conary would make the pipeline fail under pipefail, hiding the match.
    listing=$(repo_conary rq "$c" --ls)
    if grep '/rpm2cpio$' <<<"$listing" >/dev/null; then
        echo "$c still ships rpm2cpio (path conflict with rpm:rpm)" >&2
        status=1
    fi
done

echo "== smoke"
repo_conary changeset conary "$T/conary.ccs" > "$T/changeset.log" 2>&1
rm -rf "$BOOT/smoke"
mkdir -p "$BOOT/smoke/cwd"
python3 "$SRC/scripts/ccs2tar" "$T/conary.ccs" > "$T/conary.tar"
tar -xf "$T/conary.tar" -C "$BOOT/smoke"
site=$BOOT/smoke$sitedir
cd "$BOOT/smoke/cwd"
run() { env -i PATH=/usr/bin PYTHONPATH="$site" "$@"; }
echo "+ PYTHONPATH=$site python3 $BOOT/smoke/usr/bin/conary --version"
run python3 "$BOOT/smoke/usr/bin/conary" --version
run python3 -c '
import conary, conary.lib.ext.streams as s
print(conary.__file__)
print(s.__file__)
import sys
assert conary.__file__.startswith(sys.argv[1]), conary.__file__
assert s.__file__.startswith(sys.argv[1]), s.__file__
' "$BOOT/smoke"
run python3 "$BOOT/smoke/usr/bin/cvc" --version
exit "$status"
