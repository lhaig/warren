#!/bin/bash
# Resolve and download the pinned Fedora 45 aarch64 RPM closure of roots.txt.
#
#   fetch-rpms.sh ROOTS WORKDIR
#       resolve the closure of ROOTS (no weak deps), download it to
#       WORKDIR/rpms/, write WORKDIR/manifest.tsv, run the offline closure check
#   fetch-rpms.sh --manifest MANIFEST ROOTS WORKDIR
#       re-download exactly the NEVRAs listed in MANIFEST into WORKDIR/rpms/
#       and fail if any sha256 differs, a NEVRA is gone, or the file set differs
#
# Run inside the conary devenv container:
#   devenv/run bash /distro/fetch-rpms.sh /distro/roots.txt /distro/work
#
# Resolution method (checked empirically, see docs/build-notes.md): `dnf install
# --downloadonly` against an EMPTY installroot. The installroot holds no
# installed packages, so every alternative provider is chosen for an empty
# system and not biased by the container's installed set. It needs no root.
# `dnf download --resolve --alldeps` was rejected: it downloads every provider
# of a capability (coreutils AND coreutils-single, systemd-sysusers AND
# systemd-standalone-sysusers), and those conflict at install time.
# Nothing is moved into WORKDIR/rpms until every check has passed.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BUILD=${DISTRO_BUILD_DIR:-/build}   # dnf cache and the empty installroot live here
RELEASEVER=45

usage() {
    echo "usage: $0 ROOTS WORKDIR" >&2
    echo "       $0 --manifest MANIFEST ROOTS WORKDIR" >&2
    exit 2
}
die() { echo "fetch-rpms: $*" >&2; exit 1; }

manifest=
if [ "${1:-}" = --manifest ]; then
    [ $# -eq 4 ] || usage
    manifest=$2
    shift 2
fi
[ $# -eq 2 ] || usage
roots=$1
work=$2

[ -n "$work" ] || die "WORKDIR is empty"
case "$work" in
    /) die "WORKDIR must not be /";;
    /*) ;;
    *) die "WORKDIR must be an absolute path: $work";;
esac
work=${work%/}
[ -n "$work" ] || die "WORKDIR must not be /"
case "$BUILD" in /|"") die "bad DISTRO_BUILD_DIR";; /*) ;; *) die "DISTRO_BUILD_DIR must be absolute";; esac
[ -f "$roots" ] || die "roots file not found: $roots"
[ -d "$BUILD" ] && [ -w "$BUILD" ] || die "$BUILD is not a writable directory (run through devenv/run)"
[ "$(uname -m)" = aarch64 ] || die "this proof is native aarch64, got $(uname -m)"
[ -z "$manifest" ] || [ -f "$manifest" ] || die "manifest not found: $manifest"

# Root names are validated by closure.py (name charset, no dnf) and then only
# ever passed to dnf as argv entries.
mapfile -t root_names < <(python3 "$HERE/closure.py" roots "$roots")
[ "${#root_names[@]}" -gt 0 ] || die "no roots in $roots"

mkdir -p "$work"
installroot=$BUILD/fetch-root
cache=$BUILD/dnf-cache
staging=$work/rpms.new
rm -rf "$installroot" "$staging"
mkdir -p "$installroot" "$cache" "$staging"
cleanup() { rm -rf "$installroot" "$staging" "$work/manifest.tsv.new" "$work/manifest.tsv.pending"; }
trap cleanup EXIT

# The empty installroot must really be empty: no files, so no installed packages.
[ -z "$(find "$installroot" -mindepth 1 -print -quit)" ] || die "installroot not empty"

dnf_common=(--installroot="$installroot" --use-host-config
    --releasever="$RELEASEVER" --setopt=install_weak_deps=False
    --setopt=cachedir="$cache")
[ -z "${FETCH_REFRESH:-}" ] || dnf_common+=(--refresh)

if [ -z "$manifest" ]; then
    echo "fetch-rpms: resolving closure of ${#root_names[@]} roots (empty installroot, no weak deps)"
    dnf "${dnf_common[@]}" --setopt=destdir="$staging" install --downloadonly -y \
        "${root_names[@]}" </dev/null
    # dnf creates an empty rpmdb in the installroot; it must list no package.
    installed=$(rpm --root "$installroot" -qa | wc -l)
    [ "$installed" -eq 0 ] || die "installroot had $installed installed packages: resolution was not against an empty system"
    echo "fetch-rpms: installroot rpmdb lists 0 packages: provider choices are for an empty system"
    # Writing to a scratch path first lets a failed check leave work/ untouched.
    python3 "$HERE/manifest.py" write "$staging" "$work/manifest.tsv.new"
    mv "$work/manifest.tsv.new" "$work/manifest.tsv.pending"
    check_manifest=$work/manifest.tsv.pending
else
    echo "fetch-rpms: re-fetching the exact NEVRAs of $manifest"
    mapfile -t specs < <(python3 "$HERE/manifest.py" specs "$manifest")
    [ "${#specs[@]}" -gt 0 ] || die "manifest is empty"
    # No --resolve and no fallback to a newer build: a superseded NEVRA is an error.
    # --skip-unavailable keeps the NEVRAs that exist downloading, so the
    # verification below names exactly the ones that are gone.
    dnf "${dnf_common[@]}" download --skip-unavailable --destdir "$staging" \
        "${specs[@]}" </dev/null || die "dnf download failed"
    check_manifest=$manifest
    echo "fetch-rpms: verifying sha256 of every rpm"
    if ! python3 "$HERE/manifest.py" verify "$manifest" "$staging"; then
        die "re-fetch failed: the set differs from $manifest (nothing in $work/rpms was replaced)"
    fi
fi

echo "fetch-rpms: offline closure check"
if ! python3 "$HERE/closure.py" check "$staging" --roots "$roots" --oracle; then
    rm -f "$work/manifest.tsv.pending"
    die "closure check failed (nothing in $work/rpms was replaced)"
fi

count=$(find "$staging" -maxdepth 1 -name '*.rpm' | wc -l)
lines=$(wc -l < "$check_manifest")
[ "$count" -eq "$lines" ] || die "manifest has $lines lines but $count rpm files"

# Weak-dependency proof: Recommends/Suggests of some roots and whether the set holds them.
echo "fetch-rpms: weak dependencies of cloud-init, systemd, openssh-server in the set:"
python3 "$HERE/closure.py" weakdeps "$staging" cloud-init systemd openssh-server

# Success: replace the previous set only now, so stale rpms never mix in.
rm -rf "$work/rpms"
mv "$staging" "$work/rpms"
if [ -z "$manifest" ]; then
    mv "$work/manifest.tsv.pending" "$work/manifest.tsv"
fi
echo "fetch-rpms: done"
python3 "$HERE/manifest.py" summary "$work/rpms"
