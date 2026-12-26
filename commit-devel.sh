#!/bin/bash
# Commit the build toolchain (gcc, make, binutils, glibc-devel, cmake and what
# they need) to the hosted repository on its own label,
# localhost@bootstrap:fc45-devel, so that rMake can build C and C++ packages
# against it (build-source.sh, rmake_test/e2e).  Idempotent: when the label
# already holds exactly the capsules of devel/manifest-devel.tsv nothing is
# fetched or committed.  Only hosted mode exists: the local repository has one
# label and no toolchain.
#
# Usage (in the container, as the owner of /build):
#   devenv/run env REPO_MODE=hosted bash /distro/commit-devel.sh /distro/work-devel
#
# devel/manifest-devel.tsv is the delta of the full local toolchain set against
# localhost@bootstrap:fc45, the runtime label, which is never written:
#   * the names that label does not carry as binaries, minus
#     systemd-standalone-sysusers (fc45's systemd provides sysusers, the
#     standalone package would conflict with it);
#   * glibc-devel is pinned to the same version-release as glibc on the runtime
#     label (re-pin whenever the runtime glibc moves).  The rpm is Fedora's
#     signed build from Koji; its sha256 is the pin;
#   * gcc-c++ and libstdc++-devel, the same Fedora build as gcc, build the
#     stage-1 gcc (gcc needs a C++14 compiler);
#   * cmake, cmake-data, cmake-filesystem and what dnf adds for them on top of
#     fc45 and the toolchain (emacs-filesystem, jsoncpp, libuv, rhash,
#     vim-filesystem), resolved with fc45 and the toolchain already installed;
#     libarchive, libcurl, expat and the rest are on fc45.
# A name on both labels would resolve to fc45 (it comes first in the install
# label path), so the script refuses to run if the runtime label carries any
# name of the delta: nothing is ever duplicated.
#
# The rpms are looked for by file name and sha256 in $DEVEL_RPM_POOL (a
# colon-separated list of directories), then fetched: `dnf download` of the
# exact NEVRA, glibc-devel from Koji.  Every rpm is checked against its pinned
# sha256 and against Fedora's signature (rpm -K) before the first commit: a
# capsule on a label cannot be removed again.  Then make-capsules.py and
# commit-capsules.sh run on exactly that manifest and verify that the label
# holds exactly it.
#
# WORKDIR gets rpms/, recipes/ and manifest.tsv: no secrets.  $BOOT (default
# /build/bootstrap) gets the repository configuration with the admin password
# (lib/repo.sh), so set BOOT to a scratch directory in the container's /tmp
# when the checkout of $BOOT must not hold it.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
die() { echo "commit-devel: $*" >&2; exit 1; }
log() { echo "commit-devel: $*" >&2; }
[ "${REPO_MODE:-}" = hosted ] || { echo "commit-devel: REPO_MODE must be hosted" >&2; exit 2; }
[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
mkdir -p "$1"
WORK=$(cd "$1" && pwd)
# shellcheck source=repository.conf
. "$HERE/repository.conf"
export REPO_LABEL=$CAPSULE_HOST@bootstrap:fc45-devel
RUNTIME_LABEL=$CAPSULE_HOST@bootstrap:fc45
MANIFEST=$HERE/devel/manifest-devel.tsv
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

# the signed Fedora build of glibc-devel (Koji signing key directory), same
# version-release as the runtime glibc: both come from the manifest row
KOJI_SIGNED=https://kojipkgs.fedoraproject.org/packages/glibc
KOJI_KEY=f577861e
sha_of() { awk -F'\t' -v n="$1" '$1 == n {print $6}' "$MANIFEST"; }
glibc_devel_nvra() { awk -F'\t' '$1 == "glibc-devel" {print $3 "\t" $4 "\t" $5}' "$MANIFEST"; }

repo_init
repo_probe
mkdir -p "$BOOT/logs"

rq_label() { repo_conary rq --labels --install-label "$1"; }

# refuse to duplicate: no name of the delta may be a binary on the runtime label
rq_label "$RUNTIME_LABEL" > "$BOOT/rq-runtime.txt"
[ -s "$BOOT/rq-runtime.txt" ] || die "$RUNTIME_LABEL lists no troves"
python3 - "$MANIFEST" "$BOOT/rq-runtime.txt" <<'PY' || die "a toolchain name is already on $RUNTIME_LABEL"
import sys
names = {l.split("\t")[0] for l in open(sys.argv[1])}
dup = sorted(n for n in (l.split("=")[0] for l in open(sys.argv[2])) if n in names)
if dup:
    sys.stderr.write("on the runtime label already: %s\n" % " ".join(dup))
    sys.exit(1)
PY

# glibc-devel must be the glibc of the runtime label (a release-only move of
# glibc, 2.44-2 to 2.44-3, is a re-pin of the manifest)
repo_conary rq --ls --install-label "$RUNTIME_LABEL" glibc:source > "$BOOT/rq-runtime-glibc-files.txt"
python3 "$HERE/capsule_state.py" glibc-pin "$MANIFEST" < "$BOOT/rq-runtime-glibc-files.txt" ||
    die "glibc-devel is not the glibc release on $RUNTIME_LABEL; re-pin devel/manifest-devel.tsv"

# idempotent skip: the devel label holds exactly the manifest
rq_label "$REPO_LABEL" > "$BOOT/rq-devel.txt"
# (the Conary version has no Fedora release, so the rpm file names of the
# sources are compared too: a release-only re-pin is a change)
repo_conary rq --ls --install-label "$REPO_LABEL" > "$BOOT/rq-devel-files.txt"
# (and rpm file names carry no epoch either: the :rpm troveinfo does)
HOME=$BOOT/home PYTHONPATH=$SRC python3 "$HERE/capsule_epochs.py" "$REPO_LABEL" --rq "$BOOT/rq-devel.txt" \
    > "$BOOT/rq-devel-epochs.txt" || die "cannot read the capsule epochs of $REPO_LABEL"
if python3 "$HERE/capsule_state.py" verify "$MANIFEST" "$REPO_LABEL" --epochs "$BOOT/rq-devel-epochs.txt" \
        < "$BOOT/rq-devel.txt" > /dev/null 2>&1 &&
    ! python3 "$HERE/capsule_state.py" plan "$MANIFEST" "$REPO_LABEL" --files "$BOOT/rq-devel-files.txt" \
        --epochs "$BOOT/rq-devel-epochs.txt" < "$BOOT/rq-devel.txt" | grep -qv 'skip$'; then
    log "$REPO_LABEL already holds the $(wc -l < "$MANIFEST") toolchain capsules"
    exit 0
fi

mkdir -p "$WORK/rpms"
# stage_pool: copy the rpms of the manifest out of the pool directories where
# the sha256 matches; prints the names still missing
stage_pool() {
    python3 - "$MANIFEST" "$WORK/rpms" "${DEVEL_RPM_POOL:-}" <<'PY'
import hashlib, os, shutil, sys
manifest, dst, pool = sys.argv[1:4]
dirs = [d for d in pool.split(":") if d]
for line in open(manifest):
    name, _, ver, rel, arch, sha = line.rstrip("\n").split("\t")
    fn = "%s-%s-%s.%s.rpm" % (name, ver, rel, arch)
    out = os.path.join(dst, fn)
    for path in [out] + [os.path.join(d, fn) for d in dirs]:
        if os.path.isfile(path) and hashlib.sha256(open(path, "rb").read()).hexdigest() == sha:
            if path != out:
                shutil.copyfile(path, out)
            break
    else:
        print(name)
PY
}
missing=$(stage_pool | grep -vx glibc-devel || true)
if [ -n "$missing" ]; then
    log "downloading ${missing//$'\n'/ }"
    mapfile -t missing_names <<< "$missing"
    mapfile -t specs < <(python3 - "$MANIFEST" "${missing_names[@]}" <<'PY'
import sys
want = set(sys.argv[2:])
for line in open(sys.argv[1]):
    name, epoch, ver, rel, arch, _ = line.rstrip("\n").split("\t")
    if name in want:
        print("%s-%s:%s-%s.%s" % (name, epoch, ver, rel, arch))
PY
)
    tmp=$(mktemp -d "$WORK/fetch.XXXXXX")
    # exact NEVRAs, no fallback to a newer build
    dnf --use-host-config --releasever=45 --setopt=cachedir="${DISTRO_BUILD_DIR:-/build}/dnf-cache" \
        download --destdir "$tmp" "${specs[@]}" < /dev/null ||
        { rm -rf "$tmp"; die "dnf download failed; a mirror may have dropped one of: ${specs[*]}"; }
    cp -f "$tmp"/*.rpm "$WORK/rpms/"
    rm -rf "$tmp"
    missing=$(stage_pool | grep -vx glibc-devel || true)
    [ -z "$missing" ] || die "downloaded, but the sha256 is not the pinned one: $missing"
fi

# glibc-devel: Koji, pinned by sha256
if [ -n "$(stage_pool | grep -x glibc-devel || true)" ]; then
    tmp=$(mktemp -d "$WORK/fetch.XXXXXX")
    IFS=$'\t' read -r gver grel garch <<< "$(glibc_devel_nvra)"
    gfile=glibc-devel-$gver-$grel.$garch.rpm
    url=$KOJI_SIGNED/$gver/$grel/data/signed/$KOJI_KEY/$garch/$gfile
    log "downloading $gfile from Koji"
    curl -fsS --proto '=https' --tlsv1.2 -o "$tmp/glibc-devel.rpm" "$url" ||
        { rm -rf "$tmp"; die "cannot download $url"; }
    got=$(sha256sum "$tmp/glibc-devel.rpm" | cut -d' ' -f1)
    [ "$got" = "$(sha_of glibc-devel)" ] || { rm -rf "$tmp"; die "glibc-devel sha256 $got is not the pinned one"; }
    mv "$tmp/glibc-devel.rpm" "$WORK/rpms/$gfile"
    rm -rf "$tmp"
fi

# everything checked before the first commit: a wrong capsule on the label
# cannot be deleted again
python3 "$HERE/manifest.py" verify "$MANIFEST" "$WORK/rpms" || die "the staged rpms are not the manifest"
# the Fedora 45 key is in the container's rpm database
sigs=$(rpm -K "$WORK"/rpms/*.rpm 2>&1 || true)
if [ "$(grep -c 'signatures OK' <<< "$sigs")" != "$(wc -l < "$MANIFEST")" ] || grep -qiE 'NOT OK|NOKEY|BAD' <<< "$sigs"; then
    die "an rpm is not signed by a key the container trusts: $sigs"
fi
cp -f "$MANIFEST" "$WORK/manifest.tsv"
python3 "$HERE/make-capsules.py" "$WORK" >&2
timeout 3000 bash "$HERE/commit-capsules.sh" "$WORK" >&2 || die "commit-capsules failed on $REPO_LABEL"
