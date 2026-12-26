#!/usr/bin/env bash
# One command for the whole RPM capsule boot proof.
# Runs on the macOS HOST (bash 3.2 compatible), from this repository.
#
#   run-proof.sh [--clean] [--repo local|hosted] [--from STAGE | --only STAGE]
#
# Stages, in order (the names are the --from / --only values):
#   1 fetch      fetch-rpms.sh              container
#   2 recipes    make-capsules.py           container
#   3 repo       commit-capsules.sh         container
#   4 conary     commit-conary.sh, check-conary.sh   container
#   5 source     commit-tools.sh (container), build-source.sh (rMake container, --root)
#   6 group      commit-group.sh            container
#   7 root       install-root.sh --force    container, --root
#   8 image      make-image.sh              container, --root
#   9 boot-qemu  boot-vm.sh qemu            host
#  10 boot-lima  boot-vm.sh lima            host
#
# Container stages run as `devenv/run [--root] CMD... </dev/null` from the
# conary checkout (CONARY_SRC, default ../conary).  Each stage logs to
# work/proof/logs/N-STAGE.log.  PASS or FAIL per stage; the first failure
# stops the run (exit status is the failed stage's, FAIL shows the last 40
# log lines).  ALL STAGES PASSED (exit 0) only when all 10 ran and passed;
# after --from / --only it is SELECTED STAGES PASSED.
#
# --clean first removes what the stages produce: a fixed list under work/ and
# /build/bootstrap, /build/image-work, /build/image.raw on the volume.  The dnf
# cache and everything else is kept.
#
# --repo hosted (or REPO_MODE=hosted; the flag wins, default local) starts no
# local repository server: the repo, conary, group and root stages talk to the
# repository VM (repo-vm.sh) at REPO_URL (default
# https://host.docker.internal:8443/conary/) over verified TLS, with the CA and
# the admin password from work/repo-vm/, read inside the container.  The
# password is never on a command line.
#
# The source stage first commits conary and conary-policy to the label
# repo.warrenlinux.org@warren:tools (commit-tools.sh; nothing when they are current), which
# the rMake chroot cooks against.  Then it builds zlib-ng-compat from source
# with rMake (build-source.sh)
# and commits it to the hosted repository, so that group-bootstrap carries the
# source build and not the Fedora capsule.  It runs in the rMake container
# (RMAKE_DEVENV, default $CONARY_SRC/devenv/run-rmake: --cap-add SYS_ADMIN for
# the chroot).  In --repo local mode it only logs that nothing is built and
# group-bootstrap keeps the capsule.
#
# Environment: REPO_MODE, REPO_URL, CONARY_SRC, DEVENV (default $CONARY_SRC/devenv/run),
# RMAKE_DEVENV (default $CONARY_SRC/devenv/run-rmake), BOOT_VM (default boot-vm.sh), WORK (must be this directory's work/).
# Exit: 0 passed, 2 usage, otherwise the failed stage's status.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
STAGES="fetch recipes repo conary source group root image boot-qemu boot-lima"
NSTAGES=10

usage() {
    echo "usage: $0 [--clean] [--repo local|hosted] [--from STAGE | --only STAGE]" >&2
    echo "stages: $STAGES" >&2
    exit 2
}

# index of a stage name (1-based), empty if unknown
stage_index() {
    local i=0 s
    for s in $STAGES; do
        i=$((i + 1))
        if [ "$s" = "$1" ]; then echo "$i"; return 0; fi
    done
    return 1
}
stage_name() {
    local i=0 s
    for s in $STAGES; do
        i=$((i + 1))
        if [ "$i" -eq "$1" ]; then echo "$s"; return 0; fi
    done
}

# --- arguments
clean=0 from='' only='' repo_mode=${REPO_MODE:-local}
while [ $# -gt 0 ]; do
    case $1 in
    --clean) clean=1 ;;
    --repo)
        [ $# -ge 2 ] || usage
        repo_mode=$2
        shift
        ;;
    --from | --only)
        [ $# -ge 2 ] || usage
        if [ "$1" = --from ]; then from=$2; else only=$2; fi
        shift
        ;;
    *) usage ;;
    esac
    shift
done
[ -z "$from" ] || [ -z "$only" ] || usage
first=1 last=$NSTAGES
if [ -n "$from" ]; then
    first=$(stage_index "$from") || usage
fi
if [ -n "$only" ]; then
    first=$(stage_index "$only") || usage
    last=$first
fi

case $repo_mode in
local | hosted) ;;
*) usage ;;
esac
REPO_URL=${REPO_URL:-https://host.docker.internal:8443/conary/}
if [ "$repo_mode" = hosted ]; then
    # written into an rc file in the container: no space or newline
    url_re='^https://[A-Za-z0-9.:-]+/[A-Za-z0-9._/-]*$'
    if [[ ! $REPO_URL =~ $url_re ]]; then
        echo "run-proof: REPO_URL must look like https://host:port/conary/ (got '$REPO_URL')" >&2
        exit 2
    fi
fi

# --- environment
CONARY_SRC=${CONARY_SRC:-$HERE/../conary}
[ -e "$CONARY_SRC/devenv/run" ] || {
    echo "run-proof: no devenv/run in CONARY_SRC=$CONARY_SRC" >&2
    exit 2
}
CONARY_SRC=$(cd "$CONARY_SRC" && pwd -P)
DEVENV=${DEVENV:-$CONARY_SRC/devenv/run}
RMAKE_DEVENV=${RMAKE_DEVENV:-$CONARY_SRC/devenv/run-rmake}
BOOT_VM=${BOOT_VM:-$HERE/boot-vm.sh}
# the container paths are /distro/work: the host work/ must be that directory
WORK=${WORK-$HERE/work}
# a fresh checkout (or a moved-aside work/) has none yet
[ -n "$WORK" ] && [ "$WORK" != / ] && [ "$WORK" = "$HERE/work" ] && mkdir -p "$WORK"
if [ -z "$WORK" ] || [ "$WORK" = / ] || [ ! -d "$WORK" ] ||
    [ "$(cd "$WORK" && pwd -P)" != "$HERE/work" ]; then
    echo "run-proof: WORK must be $HERE/work (got '$WORK')" >&2
    exit 2
fi
WORK=$HERE/work
LOGS=$WORK/proof/logs

# hosted mode needs the VM's files when a repository stage is in range; only
# their presence is tested here, the password is never read on the host
if [ "$repo_mode" = hosted ]; then
    for n in 3 4 5 6 7; do
        if [ "$n" -ge "$first" ] && [ "$n" -le "$last" ]; then
            for f in ca.crt admin-password; do
                [ -s "$WORK/repo-vm/$f" ] || {
                    echo "run-proof: hosted mode needs $WORK/repo-vm/$f (missing or empty); run repo-vm.sh up" >&2
                    exit 2
                }
            done
            break
        fi
    done
    echo "run-proof: repository hosted $REPO_URL"
fi

# --- clean
if [ "$clean" -eq 1 ]; then
    echo "run-proof: --clean: resetting generated artefacts (the dnf cache is kept)"
    # an explicit list; never a glob over work/
    for p in rpms rpms.new manifest.tsv manifest.tsv.pending manifest.tsv.tmp \
        recipes conary group-bootstrap image.raw image.raw.tmp image.env \
        image.env.tmp boot-qemu.log boot-lima.log boot-lima-shell.log \
        boot-lima-list-before.txt boot-lima-list-after.txt proof; do
        rm -rf -- "${WORK:?}/$p"
    done
    for p in "$WORK"/lima-*.yaml; do
        [ ! -e "$p" ] || rm -f -- "$p"
    done
    (cd "$CONARY_SRC" && "$DEVENV" --root rm -rf /build/bootstrap /build/image-work \
        /build/image.raw < /dev/null) || {
        echo "run-proof: resetting /build failed" >&2
        exit 1
    }
fi
mkdir -p "$LOGS"

# --- stages
# every command is chained with && and `|| return`: stage_cmd runs under `||`
# where set -e is off
container() { (cd "$CONARY_SRC" && "$DEVENV" "$@" < /dev/null); }
# the rMake container: the same, with the capability the chroot needs
rmake_container() { (cd "$CONARY_SRC" && "$RMAKE_DEVENV" "$@" < /dev/null); }
# rcontainer: a container call that uses the repository; hosted mode hands it
# the settings (devenv/run does not pass the environment).  Leading
# --root is kept in front of `env`.
# $RUNNER is the container function to use (default container).
rcontainer() {
    local run=${RUNNER:-container}
    if [ "$repo_mode" = hosted ]; then
        local root=()
        if [ "$1" = --root ]; then root=(--root); shift; fi
        "$run" ${root[@]+"${root[@]}"} env REPO_MODE=hosted "REPO_URL=$REPO_URL" "$@"
    else
        "$run" "$@"
    fi
}

stage_cmd() {
    case $1 in
    fetch) container bash /distro/fetch-rpms.sh /distro/roots.txt /distro/work ;;
    recipes) container python3 /distro/make-capsules.py /distro/work ;;
    repo) rcontainer bash /distro/commit-capsules.sh /distro/work ;;
    conary)
        rcontainer bash /distro/commit-conary.sh /distro/work || return 1
        rcontainer bash /distro/check-conary.sh
        ;;
    source)
        rcontainer bash /distro/commit-tools.sh /distro/work || return 1
        RUNNER=rmake_container rcontainer --root bash /distro/build-source.sh /distro/work
        ;;
    group) rcontainer bash /distro/commit-group.sh /distro/work ;;
    root) rcontainer --root bash /distro/install-root.sh /distro/work --force ;;
    image) container --root bash /distro/make-image.sh ;;
    boot-qemu) "$BOOT_VM" qemu "$WORK/image.raw" < /dev/null ;;
    boot-lima) "$BOOT_VM" lima "$WORK/image.raw" < /dev/null ;;
    esac
}

table=
total_start=$SECONDS
i=$first
while [ "$i" -le "$last" ]; do
    name=$(stage_name "$i")
    log=$LOGS/$i-$name.log
    if [ "$name" = conary ] &&
        [ -n "$(git -C "$CONARY_SRC" status --porcelain --untracked-files=no 2> /dev/null)" ]; then
        echo "run-proof: WARNING: $CONARY_SRC has uncommitted changes; the conary stage cooks HEAD and leaves them out"
    fi
    echo "run-proof: stage $i $name, log $log"
    start=$SECONDS
    rc=0
    stage_cmd "$name" > "$log" 2>&1 || rc=$?
    secs=$((SECONDS - start))
    if [ "$rc" -ne 0 ]; then
        echo "FAIL $name (rc=$rc) after ${secs}s"
        tail -n 40 "$log"
        echo "run-proof: full log $log"
        exit "$rc"
    fi
    echo "PASS $name (${secs}s)"
    table="$table$(printf '  %-10s %5ss' "$name" "$secs")
"
    i=$((i + 1))
done

echo "run-proof: stage times"
printf '%s' "$table"
echo "  total      $((SECONDS - total_start))s"
if [ -n "$from" ] || [ -n "$only" ]; then
    if [ "$first" -eq "$last" ]; then
        echo "SELECTED STAGES PASSED: $(stage_name "$first")"
    else
        echo "SELECTED STAGES PASSED: $(stage_name "$first")..$(stage_name "$last")"
    fi
else
    echo "ALL STAGES PASSED"
fi
