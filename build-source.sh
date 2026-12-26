#!/bin/bash
# Build zlib-ng-compat from source with rMake and commit it to the hosted
# repository, so that group-bootstrap carries the source build and not the
# Fedora capsule (the "source" stage of run-proof.sh).
#
# Usage (as root with CAP_SYS_ADMIN: rMake builds in a chroot):
#   devenv/run-rmake --root env REPO_MODE=hosted bash /distro/build-source.sh /distro/work
#
# REPO_MODE=local (the default) builds nothing: single-host rMake is proven
# only against the hosted repository, and the local proof stays the capsule
# baseline.  The script says so and exits 0.
#
# Hosted mode, for each package of source-built.txt (zlib-ng-compat):
#   1. recipes/NAME/NAME.recipe against the NAME:source on localhost@bootstrap:fc45
#      (commit-source.sh, as the owner of /build: Conary does not cook as root)
#   2. if the recipe is unchanged and a binary that is not a capsule was built
#      from the latest source: log "skip", build nothing, exit 0
#   3. otherwise start rMake (lib/rmake.sh).  Whenever the recipe state is `commit`
#      (any change to the tracked recipe, not only a recipe new to the label)
#      it is first built from the recipe file in a dry run (rMake's internal
#      repository only, nothing is committed): a source count on the label
#      cannot be taken back.
#      Then the recipe is committed as the next source count (the tarball is
#      fetched and its SHA-256 checked by the recipe, outside the chroot), and
#      `rmake build NAME=LABEL` and `rmake commit` put the binary on the label.
#   4. the label must now hold a binary built from that source with no :rpm
#      component; the repository password and the bus private keys must be in
#      none of rMake's files and in no rMake process's argv (an argv sampler
#      runs while rMake does), and the message bus must listen on 127.0.0.1
#      only.
#
# Build requirements: capsules on localhost@bootstrap:fc45 and
# localhost@bootstrap:fc45-devel (commit-devel.sh), and conary and conary-policy
# on repo.warrenlinux.org@warren:tools (commit-tools.sh, which run-proof.sh runs before
# this script).  Without them the script stops and says so.
# rMake's start-up and checks are $RMAKE_SRC/extra/rmake-host.sh, shared with
# rMake's end-to-end driver.
# The repository is reached over verified TLS (CA work/repo-vm/ca.crt); there is
# no switch to turn verification off.  The admin password is read from
# work/repo-vm/admin-password into 0600 files in a scratch directory of the
# container, never into argv or a log.
#
# Toolchain stages (STAGE=1 or STAGE=2, default unset: the fc45 path above):
# the same flow builds the recipes of toolchain-stage1.txt or
# toolchain-stage2.txt (NAME [runtime|devel] per line, build order, '#'
# comments; a list that is absent or has no name builds nothing) and commits
# each to a Warren label instead of localhost@bootstrap:fc45:
#   STAGE=1  repo.warrenlinux.org@warren:1-stage1  ILP: tools 1-stage1 fc45 fc45-devel
#   STAGE=2  repo.warrenlinux.org@warren:1 (runtime) or repo.warrenlinux.org@warren:1-devel (a name
#            declared devel); ILP: tools 1-stage1 fc45 fc45-devel
# A listed name without recipes/NAME/NAME.recipe, or with a capsule recipe,
# stops the script before anything starts.  Before `rmake commit` the job's
# changeset is checked, and after it the label: an :rpm component or a capsule
# file on either is fatal (source_state.py refuse-capsules).
#
# Every run, with and without STAGE, checks the changeset of the dry run, before
# the source commit, and of the job, before `rmake commit`: no component may
# require userinfo: or groupinfo:, which Conary records for a packaged file
# that is not owned by root (source_state.py refuse-owner-deps).
#
# STAGE=2 (and STAGE1_REBUILD) checks the build root: the installing blocks of
# the dry run, before the source commit, and of the job, before `rmake commit`,
# are printed and must hold no toolchain capsule (source_state.py
# refuse-toolchain-capsules; the libxcrypt runtime capsule, which Fedora's
# python3 and coreutils need, is the one exception), else the script stops
# before that commit.
#
# Service stages (STAGE=test or STAGE=release): the same flow builds the
# packages of services.txt (NAME [release|test] per line, build order):
#   STAGE=test     every one, to repo.warrenlinux.org@warren:1-test
#                  ILP: tools 1-test 1 1-devel fc45 fc45-devel
#   STAGE=release  those not marked test, to repo.warrenlinux.org@warren:1
#                  ILP: tools 1 1-devel fc45 fc45-devel
# A package is changed when any file of recipes/NAME differs from its :source
# (commit-source.sh dir-state), not the recipe alone.  The build root is checked
# as that of STAGE=2 is, but its toolchain must come from :1 or :1-devel.
# Before anything starts, STAGE=release refuses when a package it builds is not
# tested: recipes/NAME must be NAME:source on 1-test, with a binary built from
# it there.  DRY_RUN_ONLY is not affected; it must name a package the stage
# builds.  A package marked test is refused for any other label, in every stage.
#
# STAGE=1 is frozen: a package that has a binary on 1-stage1 and whose recipe
# differs from the label's stops the run before anything is built.  Stage 1 was
# built from the recipes of Warren commit 308a258 (and the :source troves of
# the label).  DRY_RUN_ONLY is not affected.
#
# STAGE1_REBUILD=NAME rebuilds that one package of toolchain-stage1.txt: every
# other listed package is left alone (no dry run, commit or build), even when
# its recipe differs, and NAME may get a new source count.  It is built by the
# stage-1 toolchain, so its build root is checked as that of STAGE=2 is.  It is
# refused with another STAGE, with a DRY_RUN_ONLY of another package, and for a
# name that is not listed.
#
# DRY_RUN_ONLY=NAME builds the recipe of that one package in the dry run only
# (nothing is committed, no other package is looked at) and logs the chroot.
# With KEEP_DRY_CHANGESET=FILE the dry run's changeset is also copied to FILE,
# for check-stage1-chroot.sh to install before anything is committed.
#
# Environment: STAGE (1, 2, test or release), STAGE1_REBUILD, REPO_MODE, REPO_URL, DISTRO (/distro), RMAKE_SRC (/rmake),
# SRC (/src), POLICY (/policy), RMAKE_BUILD_TIMEOUT (seconds, default 1800),
# RMAKE_NODE_LOG (default /var/log/rmake/rmake-node.log).
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_MODE=${REPO_MODE:-local}
case $REPO_MODE in
local | hosted) ;;
*) echo "build-source: REPO_MODE must be local or hosted, not '$REPO_MODE'" >&2; exit 2 ;;
esac
[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
[ -d "$1" ] || { echo "no directory $1" >&2; exit 2; }

STAGE=${STAGE:-}
case $STAGE in
"" | 1 | 2 | test | release) ;;
*) echo "build-source: STAGE must be 1, 2, test or release, not '$STAGE'" >&2; exit 2 ;;
esac

if [ "$(python3 "$HERE/source_state.py" mode "$REPO_MODE")" = skip ]; then
    case $STAGE in
    "") echo "source: --repo local builds no source packages; group-bootstrap keeps the zlib-ng-compat capsule" ;;
    1 | 2) echo "source: --repo local builds no stage $STAGE packages; the toolchain labels exist on the hosted repository only" ;;
    *) echo "source: --repo local builds no stage $STAGE packages; the Warren labels exist on the hosted repository only" ;;
    esac
    exit 0
fi

die() { echo "build-source: $*" >&2; exit 1; }
log() { echo "source: $*"; }

export DISTRO=${DISTRO:-/distro}
RMAKE_SRC=${RMAKE_SRC:-/rmake}
SRC=${SRC:-/src}
POLICY=${POLICY:-${CONARY_POLICY_PATH:-/policy}}
REPO_URL=${REPO_URL:-https://host.docker.internal:8443/conary/}
REPO_CA=${REPO_CA:-$DISTRO/work/repo-vm/ca.crt}
REPO_PWFILE=${REPO_PWFILE:-$DISTRO/work/repo-vm/admin-password}
REPO_ARCH=aarch64
# shellcheck source=repository.conf
. "$HERE/repository.conf"
LABEL=$CAPSULE_HOST@bootstrap:fc45
DEVEL_LABEL=$CAPSULE_HOST@bootstrap:fc45-devel
TOOLS_LABEL=$WARREN_HOST@warren:tools
TEST_LABEL=$WARREN_HOST@warren:1-test
BUILD_TIMEOUT=${RMAKE_BUILD_TIMEOUT:-1800}
RMAKE_NODE_LOG=${RMAKE_NODE_LOG:-/var/log/rmake/rmake-node.log}
ILP="$TOOLS_LABEL $LABEL $DEVEL_LABEL"

# the stages of services.txt
service_stage=
case $STAGE in test | release) service_stage=1 ;; esac

# a stage: its list, its build label and install label path, and the label of
# each package; nothing is checked against the repository or started here
declare -A name_label
names=()
if [ -n "$STAGE" ]; then
    cfg=$(python3 "$HERE/source_state.py" stage-config "$STAGE") || die "no configuration for stage $STAGE"
    IFS=$'\t' read -r STAGE_LIST LABEL ILP <<< "$cfg"
    listing=$(python3 "$HERE/source_state.py" stage-list "$STAGE" "$HERE/$STAGE_LIST") || die "cannot read $STAGE_LIST"
    while IFS=$'\t' read -r n l; do
        [ -z "$n" ] || { names+=("$n"); name_label[$n]=$l; }
    done <<< "$listing"
    if [ -n "$service_stage" ] && [ -n "${DRY_RUN_ONLY:-}" ]; then
        [[ " ${names[*]-} " == *" $DRY_RUN_ONLY "* ]] && [[ $DRY_RUN_ONLY != *" "* ]] ||
            die "DRY_RUN_ONLY: '$DRY_RUN_ONLY' is not a package that STAGE=$STAGE builds from $STAGE_LIST"
    fi
    if [ "${#names[@]}" -eq 0 ]; then
        log "stage $STAGE: $STAGE_LIST lists no package; nothing to build"
        exit 0
    fi
    for n in "${names[@]}"; do
        [ -f "$HERE/recipes/$n/$n.recipe" ] || die "stage $STAGE: $n is listed in $STAGE_LIST but has no recipe $HERE/recipes/$n/$n.recipe"
        python3 "$HERE/source_state.py" refuse-capsule-recipe "$HERE/recipes/$n/$n.recipe" || die "stage $STAGE: $n is a capsule recipe"
        python3 "$HERE/source_state.py" refuse-test-label "$HERE/services.txt" "$n" "${name_label[$n]}" ||
            die "stage $STAGE: $n must not go to ${name_label[$n]}"
    done
fi
CONFIG_LABEL=$LABEL

# STAGE1_REBUILD=NAME, checked before anything starts: from here on NAME is
# the only package of the list
STAGE1_REBUILD=${STAGE1_REBUILD:-}
if [ -n "$STAGE1_REBUILD" ]; then
    [ "$STAGE" = 1 ] || die "STAGE1_REBUILD is used only with STAGE=1"
    [ "$STAGE1_REBUILD" != 1 ] || die "STAGE1_REBUILD takes a package name of toolchain-stage1.txt, not 1"
    [[ " ${names[*]} " == *" $STAGE1_REBUILD "* ]] && [[ $STAGE1_REBUILD != *" "* ]] ||
        die "STAGE1_REBUILD: '$STAGE1_REBUILD' is not listed in toolchain-stage1.txt"
    [ "${DRY_RUN_ONLY:-$STAGE1_REBUILD}" = "$STAGE1_REBUILD" ] ||
        die "STAGE1_REBUILD=$STAGE1_REBUILD with DRY_RUN_ONLY of another package ($DRY_RUN_ONLY)"
    names=("$STAGE1_REBUILD")
fi
# the builds of the stage-1 and stage-2 toolchains: their chroot must hold no
# toolchain capsule
root_checked=
[ "$STAGE" != 2 ] && [ -z "$STAGE1_REBUILD" ] && [ -z "$service_stage" ] || root_checked=1
root_args=(--allow libxcrypt)
[ -z "$service_stage" ] ||
    root_args+=(--require-label "$WARREN_HOST@warren:1" --require-label "$WARREN_HOST@warren:1-devel")
# how a package is compared with its label's :source
state_of=recipe-state
[ -z "$service_stage" ] || state_of=dir-state

[ "$(id -u)" = 0 ] || die "run as root (devenv/run-rmake --root)"
capeff=$(awk '/^CapEff:/ {print $2}' /proc/self/status)
[ $(( (0x$capeff >> 21) & 1 )) = 1 ] || die "CAP_SYS_ADMIN is missing (use devenv/run-rmake)"
[ -d "$RMAKE_SRC/rmake" ] || die "$RMAKE_SRC (the rMake checkout) is not mounted"
for f in "$REPO_CA" "$REPO_PWFILE"; do
    [ -s "$f" ] || die "$f is missing or empty; on the host run repo-vm.sh up"
done
getent passwd rmake rmake-chroot > /dev/null || die "users rmake and rmake-chroot are missing from the image"

# Conary refuses to cook as root: the repository side runs as the owner of /build
owner=$(stat -c %u:%g /build)
[ "${owner%%:*}" != 0 ] || die "/build is owned by root; chown it to the invoking user"

SCRATCH=$(mktemp -d /tmp/build-source.XXXXXX)
chmod 0755 "$SCRATCH"
BOOT=$SCRATCH/boot
mkdir -p "$BOOT"
chown "$owner" "$BOOT"
chmod 0700 "$BOOT"
mkdir "$SCRATCH/rmake" && chmod 0700 "$SCRATCH/rmake"
# the directories the secret scan reads are rMake's own: not the caller's to narrow
unset RMAKE_SCAN_DIRS
# shellcheck source=lib/rmake.sh
. "$HERE/lib/rmake.sh"
cleanup() {
    local rc=$?
    set +e
    rmake_sampler_stop
    rmake_stop
    rm -rf "$SCRATCH"
    exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export PYTHONPATH=$SRC:$RMAKE_SRC PYTHONDONTWRITEBYTECODE=1
# as_owner CMD...: as the owner, with the hosted repository's settings
as_owner() {
    setpriv --reuid "${owner%%:*}" --regid "${owner##*:}" --clear-groups \
        env HOME=/tmp BOOT="$BOOT" REPO_MODE=hosted REPO_URL="$REPO_URL" \
        REPO_CA="$REPO_CA" REPO_PWFILE="$REPO_PWFILE" REPO_LABEL="$LABEL" \
        SRC="$SRC" POLICY="$POLICY" PYTHONPATH="$SRC" "$@"
}
csrc() { as_owner bash "$HERE/commit-source.sh" "$@"; }

if [ -z "$STAGE" ]; then
    mapfile -t names < <(python3 "$HERE/source_state.py" names "$HERE/source-built.txt")
    [ "${#names[@]}" -gt 0 ] || die "source-built.txt lists no package"
fi

# the build requirements that are not on the two bootstrap labels
csrc rq conary conary-policy --install-label "$TOOLS_LABEL" > "$SCRATCH/tools.txt" 2> "$SCRATCH/tools.err" || true
for p in conary conary-policy; do
    grep -q "^$p=" "$SCRATCH/tools.txt" ||
        die "$p is not on $TOOLS_LABEL, which the chroot needs to cook; commit them with commit-tools.sh (run-proof.sh --repo hosted --only source runs it)"
done
log "conary and conary-policy found on $TOOLS_LABEL"

# the STAGE=1 freeze, for every listed name before any is built: a recipe that
# differs from the label's, of a package that has a binary there, is refused.
# A label that cannot be read is an error, never "no binary"
if [ "$STAGE" = 1 ] && [ -z "${DRY_RUN_ONLY:-}" ] && [ -z "$STAGE1_REBUILD" ]; then
    for name in "${names[@]}"; do
        LABEL=${name_label[$name]}
        state=$(csrc recipe-state "$name") || die "cannot compare the recipe of $name with the label"
        [ "$state" = commit ] || continue
        rc=0
        csrc rq "$name" --troves --all-versions --install-label "$LABEL" \
            > "$SCRATCH/frozen.troves" 2> "$SCRATCH/frozen.err" || rc=$?
        case $(python3 "$HERE/source_state.py" query-status "$rc" "$SCRATCH/frozen.err") in
        notfound) continue ;;
        ok) ;;
        *) cat "$SCRATCH/frozen.err" >&2; die "cannot read $name from $LABEL" ;;
        esac
        has=$(python3 "$HERE/source_state.py" has-binary "$name" "$SCRATCH/frozen.troves") ||
            die "cannot read $name from $LABEL"
        [ "$has" = no ] ||
            die "stage 1 is frozen: $name has a binary on $LABEL and recipes/$name/$name.recipe differs from the label's $name:source; stage 1 was built from the recipes of Warren commit 308a258 (and the :source troves of the label).  Set STAGE1_REBUILD=NAME to commit a new source count of that one package there"
    done
fi

# STAGE=release, for every package before any is built: only what was tested
# goes to :1.  Its recipe directory is NAME:source on 1-test and a binary of
# the tree's version was built from it there (checkout gives the source
# committed last, decision looks at the highest version: after going back to a
# lower version the two differ).  A label that cannot be read refuses
if [ "$STAGE" = release ] && [ -z "${DRY_RUN_ONLY:-}" ]; then
    for name in "${names[@]}"; do
        LABEL=$TEST_LABEL
        state=$(csrc dir-state "$name") || die "cannot compare recipes/$name with $name:source on $LABEL"
        [ "$state" = unchanged ] ||
            die "$name: recipes/$name differs from $name:source on $LABEL (or there is none); build and test it with STAGE=test first"
        decision=$(csrc decision "$name") || die "cannot read $name from $LABEL"
        version=$(python3 "$HERE/source_state.py" recipe-version "$HERE/recipes/$name/$name.recipe") ||
            die "cannot read the version of recipes/$name/$name.recipe"
        [[ $decision == "skip"$'\t'"$name=$version already built from "* ]] ||
            die "$name: $LABEL holds no binary of the tested source, $name $version: ${decision#*$'\t'}"
    done
fi

total_start=$SECONDS
started=
start_rmake() {
    [ -z "$started" ] || return 0
    rmake_prepare
    rmake_write_config "$CONFIG_LABEL" "$ILP"
    [ -z "$STAGE" ] || log "ILP $ILP"
    # the argv sampler: a pattern file of the password and the bus key lines
    # (0600, in the container's /tmp), its positive control, then the sampler
    # runs until the scan at the end
    rmake_secret_pattern "$SCRATCH/pattern" "$REPO_PWFILE" "$RMAKE_BUS_DIR" || die "no password or bus key pattern"
    printf 'canary-%s-%s\n' "$RANDOM" "$RANDOM" > "$SCRATCH/canary"
    rmake_argv_control "$SCRATCH/canary" || die "the argv scanner missed a canary"
    rmake_sampler_start "$SCRATCH/pattern" "$SCRATCH/argv.hits"
    rmake_start || { rmake_dump_logs; die "rMake did not start"; }
    bound=$(rmake_check_bus_bind 127.0.0.1) || die "the message bus is not bound to 127.0.0.1 only ($bound)"
    log "message bus bound to $bound:${RMAKE_BUS_PORT:-50900} only"
    started=1
}

# lines of the job log shown when a job fails (all of them in a DRY_RUN_ONLY run)
QUERY_TAIL=80
[ -z "${DRY_RUN_ONLY:-}" ] || QUERY_TAIL=1000000

# wait_job JOB: poll until the job is Built, fail with the log otherwise
wait_job() {
    RMAKE_TIMEOUT=$BUILD_TIMEOUT rmake poll "$1" > "$SCRATCH/poll.out" 2>&1 || {
        tail -n 60 "$SCRATCH/poll.out" >&2
        rmake query "$1" --troves --info --logs --tracebacks 2>&1 | tail -n "$QUERY_TAIL" >&2 || true
        rmake_dump_logs
        die "job $1 did not build"
    }
    local state
    state=$(rmake query "$1" --info | tr -s ' ' | head -n 1)
    [[ $state =~ State:\ +Built ]] || die "job $1 is not Built ($state)"
}
# check_build_root JOB WHICH OUTCOME: when root_checked is set only.  Print
# the troves of JOB's chroot and die, saying OUTCOME, unless they hold no
# toolchain capsule
check_build_root() {
    [ -n "$root_checked" ] || return 0
    rmake query "$1" --info --troves --logs > "$SCRATCH/root.info" 2>&1 || die "rmake query of job $1 failed"
    python3 "$HERE/source_state.py" installing-blocks "$SCRATCH/root.info" > "$SCRATCH/root.troves" ||
        die "cannot read the chroot troves of job $1"
    sed "s/^/source: $2 installing: /" "$SCRATCH/root.troves"
    python3 "$HERE/source_state.py" refuse-toolchain-capsules "$SCRATCH/root.troves" "${root_args[@]}" ||
        die "$name: the build root of the $2 is not free of the Fedora toolchain; $3"
}
# check_owners JOB CCS WHICH OUTCOME: write JOB's changeset to CCS and die,
# saying OUTCOME, unless its components can be listed and none requires
# userinfo: or groupinfo:.  --all-troves: without it the NotByDefault
# components (:debuginfo) are not listed
check_owners() {
    rm -f "$2"
    rmake changeset "$1" "$2" > /dev/null || die "rmake changeset of job $1 failed"
    chmod 0644 "$2"
    csrc showcs "$2" --deps --all-troves > "$SCRATCH/owner.deps" ||
        die "$name: showcs --deps of the changeset of the $3 failed; $4"
    python3 "$HERE/source_state.py" refuse-owner-deps "$name" "$SCRATCH/owner.deps" ||
        die "$name: the $3 did not pass the check for userinfo:/groupinfo: requirements; $4"
}
job_of() { grep -oE 'Job [0-9]+|job [0-9]+|^[0-9]+$' "$1" | grep -oE '[0-9]+' | tail -n 1; }

built_any=
for name in "${names[@]}"; do
    recipe=$HERE/recipes/$name/$name.recipe
    # as_owner passes $LABEL at call time: recipe-state, commit, decision and
    # rq follow the package's label (:1-devel for a devel package)
    [ -z "$STAGE" ] || LABEL=${name_label[$name]}
    [ -f "$recipe" ] || die "no recipe $recipe"
    # DRY_RUN_ONLY=NAME: dry-run that one recipe and commit nothing
    [ -z "${DRY_RUN_ONLY:-}" ] || [ "$DRY_RUN_ONLY" = "$name" ] || continue
    state=$(csrc "$state_of" "$name") || die "cannot compare the recipe of $name with the label"
    if [ "$state" = unchanged ]; then
        log "$name: recipe unchanged on $LABEL"
        decision=$(csrc decision "$name") || die "cannot read $name from $LABEL"
        if [ "${decision%%$'\t'*}" = skip ]; then
            log "skip: ${decision#*$'\t'}"
            continue
        fi
        log "$name: ${decision#*$'\t'}"
    else
        log "$name: the recipe differs from the label's, to be committed"
    fi
    if [ "${DRY_RUN_ONLY:-}" = "$name" ] && [ "$state" != commit ]; then
        log "$name: DRY_RUN_ONLY, the recipe is already on the label: no dry run"
        continue
    fi
    start_rmake
    if [ "$state" = commit ]; then
        # the dry run: the recipe file is built in rMake's internal repository
        # only (the tarball is fetched here, outside the chroot); nothing is
        # committed, so a recipe that does not build costs no source count
        log "$name: dry run, rmake build of the recipe file (nothing is committed)"
        # the recipe and the other files of its directory (patches, check
        # scripts: sources the recipe adds), and nothing of an earlier package
        rm -f "$SCRATCH/rmake"/*
        for f in "$HERE/recipes/$name"/*; do
            [ -f "$f" ] && cp "$f" "$SCRATCH/rmake/"
        done
        dstart=$SECONDS
        RMAKE_CWD=$SCRATCH/rmake rmake build --no-watch "$name.recipe" > "$SCRATCH/dry.out" 2>&1 ||
            { cat "$SCRATCH/dry.out" >&2; rmake_dump_logs; die "rmake build of $name.recipe failed"; }
        djob=$(job_of "$SCRATCH/dry.out")
        [ -n "$djob" ] || die "no job id in the build output of the dry run"
        wait_job "$djob"
        check_build_root "$djob" "dry run" "nothing is committed"
        check_owners "$djob" "$SCRATCH/dry.ccs" "dry run" "nothing is committed"
        if [ "${DRY_RUN_ONLY:-}" = "$name" ]; then
            log "$name: dry run built (job $djob, $((SECONDS - dstart))s); DRY_RUN_ONLY, nothing is committed"
            rmake query "$djob" --info --troves --logs > "$SCRATCH/dry.info" 2>&1 || die "rmake query of job $djob failed"
            if [ -n "${KEEP_DRY_CHANGESET:-}" ]; then
                cp "$SCRATCH/dry.ccs" "$KEEP_DRY_CHANGESET"
                log "$name: dry run changeset kept in $KEEP_DRY_CHANGESET"
            fi
            csrc showcs "$SCRATCH/dry.ccs" --troves | sed 's/^/source: dry run job troves: /'
            sed 's/^/source: dry run log: /' "$SCRATCH/dry.info"
            python3 "$HERE/source_state.py" buildreq-labels "$SCRATCH/dry.info" | while IFS=$'\t' read -r n l; do
                log "dry run buildreqs from $n $l"
            done
            [ -n "$root_checked" ] ||
                python3 "$HERE/source_state.py" installing-blocks "$SCRATCH/dry.info" | sed 's/^/source: dry run installing: /'
            continue
        fi
        rm -f "$SCRATCH/dry.ccs"
        log "$name: dry run built (job $djob, $((SECONDS - dstart))s); committing the source"
        csrc commit "$name" || die "committing the source of $name failed"
    fi
    decision=$(csrc decision "$name") || die "cannot read $name from $LABEL"
    [ "${decision%%$'\t'*}" = build ] || die "$name: expected a source without a binary, got: $decision"
    csrc rq "$name:source" --all-versions --install-label "$LABEL" | sed "s/^/source: label: /"

    log "$name: rmake build $name=$LABEL"
    bstart=$SECONDS
    rmake build --no-watch "$name=$LABEL" > "$SCRATCH/build.out" 2>&1 ||
        { cat "$SCRATCH/build.out" >&2; rmake_dump_logs; die "rmake build $name failed"; }
    job=$(job_of "$SCRATCH/build.out")
    [ -n "$job" ] || die "no job id in the build output"
    wait_job "$job"
    build_secs=$((SECONDS - bstart))
    log "$name: built (job $job) in ${build_secs}s"
    check_build_root "$job" job "the binary is not committed (its source is already on the label)"
    check_owners "$job" "$SCRATCH/job.ccs" job "the binary is not committed (its source is already on the label)"
    if [ -n "$STAGE" ]; then
        # no capsule goes onto a Warren label.  `rmake query --troves` hides
        # the components, so the check reads the job's changeset
        csrc showcs "$SCRATCH/job.ccs" --troves > "$SCRATCH/job.troves" || die "showcs of the job's changeset failed"
        csrc showcs "$SCRATCH/job.ccs" --capsules --ls > "$SCRATCH/job.caps" || die "showcs --capsules of the job's changeset failed"
        python3 "$HERE/source_state.py" refuse-capsules "$name" "$SCRATCH/job.troves" "$SCRATCH/job.caps" ||
            die "$name: the job holds a capsule; nothing is committed"
        # the troves of the chroot, by label: where the build requirements came from
        rmake query "$job" --info --troves --logs > "$SCRATCH/job.info" 2>&1 || die "rmake query of job $job failed"
        python3 "$HERE/source_state.py" buildreq-labels "$SCRATCH/job.info" | while IFS=$'\t' read -r n l; do
            log "buildreqs from $n $l"
        done
        # the job's troves and the chroot's installing blocks, verbatim: the
        # real output the parsers' fixtures are made from.  Only the blocks:
        # the rest of the log is printed before the secret scan
        sed 's/^/source: job troves: /' "$SCRATCH/job.troves"
        [ -n "$root_checked" ] ||
            python3 "$HERE/source_state.py" installing-blocks "$SCRATCH/job.info" | sed 's/^/source: job installing: /'
    else
        # the troves of the chroot, by label: where the build requirements came from
        sed -n 's|^ *[A-Za-z0-9_.+-]*\(:[a-z]*\)\{0,1\}=\([A-Za-z0-9.-]*@[A-Za-z0-9._-]*:[A-Za-z0-9._-]*\)/.*|\2|p' "$SCRATCH/poll.out" |
            sort | uniq -c | sed 's/^ */source: buildreqs from /; s/ \([^ ]*@\)/ \1/'
    fi
    rm -f "$SCRATCH/job.ccs"
    grep -q 'Creating chroot' "$RMAKE_NODE_LOG" || die "the job was Built but no chroot was created"
    rmake commit "$job" -m "$name: build from source" > "$SCRATCH/commit.out" 2>&1 ||
        { cat "$SCRATCH/commit.out" >&2; die "rmake commit of job $job failed"; }
    sed 's/^/source: commit: /' "$SCRATCH/commit.out"
    log "$name: committed; rmake build time ${build_secs}s"
    built_any=1
    if [ -n "$STAGE" ]; then
        # the label must hold no capsule of this name: the troves and the capsule files
        csrc rq "$name" --troves --install-label "$LABEL" > "$SCRATCH/label.troves" || die "cannot read $name from $LABEL"
        csrc capsule-files "$name" > "$SCRATCH/label.caps" || die "cannot read the capsule files of $name on $LABEL"
        python3 "$HERE/source_state.py" refuse-capsules "$name" "$SCRATCH/label.troves" "$SCRATCH/label.caps" ||
            die "$name: $LABEL holds a capsule after the commit"
    fi

    # the label now holds a binary built from this source, and not a capsule
    decision=$(csrc decision "$name") || die "cannot read $name from $LABEL"
    [ "${decision%%$'\t'*}" = skip ] || die "$name: the label holds no binary built from the latest source: $decision"
    log "$name: ${decision#*$'\t'}"
    if [ -n "$STAGE" ]; then
        sed "s/^/source: label: /" "$SCRATCH/label.troves"
    else
        csrc rq "$name" --troves --install-label "$LABEL" | sed "s/^/source: label: /"
    fi
done

if [ -n "$built_any" ]; then
    rmake_sampler_stop
    n=$(sort -u "$SCRATCH/argv.hits" | wc -l | tr -d ' ')
    log "rMake processes with the repository password or a bus private key in argv: $n"
    [ "$n" = 0 ] || { sort -u "$SCRATCH/argv.hits" | sed 's/^/build-source: argv leak: /' >&2; die "the repository password or a bus private key is in a process's argv"; }
    n=$(rmake_scan_secret)
    log "repository password or bus private key found in rMake's logs, files and job database: $n"
    [ "$n" = 0 ] || die "the repository password or a bus private key is in rMake's files"
fi
log "done in $((SECONDS - total_start))s"
