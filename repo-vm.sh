#!/usr/bin/env bash
# Hosted Conary repository in a Lima VM (Phase 5, US-006, FR-10..FR-13).
# Runs on the macOS HOST; works with bash 3.2.
#
#   repo-vm.sh up           create (if missing) and start the Lima instance
#                           conary-repo, provision it, print the HTTPS URL
#   repo-vm.sh status       0 only when postgresql, conary-repos (gunicorn) and
#                           nginx are active, an authenticated checkVersion and
#                           trove listing as admin succeed, and the forwarded
#                           host port answers over verified TLS
#   repo-vm.sh down         stop the instance (state is kept)
#   repo-vm.sh destroy [--yes]
#                           delete the instance and the host-side files under
#                           work/repo-vm/ (their secrets are useless without
#                           the VM); asks "type conary-repo to confirm" on
#                           stdin unless --yes; EOF or a wrong answer aborts
#
# The VM is Fedora 45, aarch64, vz, 40 GiB disk, no host mounts.  Stack:
# PostgreSQL (unix socket, peer auth as user "conary", so no database
# password), gunicorn behind nginx with TLS from a private CA, Conary as a
# source tree in /opt/conary/src on PYTHONPATH (built in place).  The
# repository is named localhost (label localhost@bootstrap:fc45) with one
# user, admin; there is no anonymous access.  Only the HTTPS port is forwarded
# to the host (127.0.0.1:REPO_VM_PORT); gunicorn (7720) and PostgreSQL stay
# inside the VM.
#
# Every provisioning step checks before it acts and prints "<step>: already
# done" when nothing changes (FR-10).  The guest half is lib/repo-vm-guest.sh,
# copied into the VM on each run.
#
# Secrets (FR-11): the admin password and the CA key are generated inside the
# VM and stay there (/etc/conary-repos/secret/admin-password, /etc/pki/
# conary-repos/ca.key).  Only the public CA certificate comes to
# work/repo-vm/ca.crt.  Nothing secret is put in an argument or printed.
#
# Only the instance named conary-repo is ever named to limactl; other
# instances are never listed, stopped or touched.
#
# Exit: 0 ok, 1 failure, 2 usage, 3 status unhealthy, 4 destroy not confirmed.
#
# Environment (defaults in parentheses):
#   WORK (this directory's work/)   host files go in $WORK/repo-vm/ (mode 700)
#   REPO_VM_PORT (8443)             host port for the forwarded HTTPS port
#   REPO_VM_CPUS (2)  REPO_VM_MEMORY (4GiB)   sizing of a new instance
#   CONARY_SRC (../conary)          Conary checkout shipped to the VM
#   TIMEOUT (900)                   seconds for limactl start and for status
#                                   to turn healthy at the end of up
#   POLL (2)                        seconds between status tries
#   LIMACTL (limactl)  CURL (curl)  tools
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
readonly NAME=conary-repo
GUEST_SRC=$HERE/lib/repo-vm-guest.sh
GUEST=/usr/local/libexec/repo-vm-guest.sh
WORK=${WORK:-$HERE/work}
LIMACTL=${LIMACTL:-limactl}
CURL=${CURL:-curl}
PORT=${REPO_VM_PORT:-8443}
CPUS=${REPO_VM_CPUS:-2}
MEMORY=${REPO_VM_MEMORY:-4GiB}
CONARY_SRC=${CONARY_SRC:-$HERE/../conary}
TIMEOUT=${TIMEOUT:-900}
POLL=${POLL:-2}

usage() { echo "usage: $0 up | status | down | destroy [--yes]" >&2; exit 2; }
die() { echo "repo-vm: $*" >&2; exit "${2:-1}"; }
say() { echo "repo-vm: $*"; }

case $NAME in '' | *[!a-z0-9-]*) die "bad instance name" ;; esac
case $PORT in '' | *[!0-9]*) die "REPO_VM_PORT must be a port number" ;; esac
case $CPUS in '' | *[!0-9]*) die "REPO_VM_CPUS must be a number" ;; esac
case $MEMORY in [0-9]*GiB) ;; *) die "REPO_VM_MEMORY must look like 4GiB" ;; esac
case $TIMEOUT in '' | *[!0-9]*) die "TIMEOUT must be a number of seconds" ;; esac
case $POLL in '' | *[!0-9]* | 0) die "POLL must be a whole number of seconds, 1 or more" ;; esac

[ $# -ge 1 ] || usage
cmd=$1
shift
case $cmd in
up | status | down) [ $# -eq 0 ] || usage ;;
destroy)
    yes=0
    if [ $# -eq 1 ] && [ "$1" = --yes ]; then yes=1; elif [ $# -ne 0 ]; then usage; fi
    ;;
*) usage ;;
esac

umask 077
DIR=$WORK/repo-vm
mkdir -p "$DIR"
chmod 700 "$DIR"
DIR=$(cd "$DIR" && pwd)
LOG=$DIR/repo-vm.log
YAML=$DIR/$NAME.yaml
URL=https://127.0.0.1:$PORT/conary/

command -v "$LIMACTL" > /dev/null 2>&1 || die "$LIMACTL not found"

# Running, Stopped, ... or "missing".  Always asks for $NAME by name.
instance_state() {
    local out
    if out=$("$LIMACTL" list --format '{{.Status}}' "$NAME" 2> /dev/null) && [ -n "$out" ]; then
        printf '%s\n' "$out" | head -n 1
    else
        echo missing
    fi
}

# a command in the VM as root; stdin is the caller's
guest() { "$LIMACTL" shell --workdir / "$NAME" sudo bash "$GUEST" "$@"; }

# one provisioning step; its output is logged (it never holds a secret)
step() {
    local out rc=0
    out=$(guest "$@" < /dev/null 2>&1) || rc=$?
    [ -z "$out" ] || printf '%s\n' "$out" | tee -a "$LOG"
    [ "$rc" -eq 0 ] || die "step $1 failed (exit $rc)"
}

write_yaml() {
    cat > "$YAML" << EOF
# generated by repo-vm.sh; edit repo-vm.sh, not this file
base: template:_images/fedora-45
vmType: vz
arch: aarch64
cpus: $CPUS
memory: $MEMORY
disk: 40GiB
mounts: []
portForwards:
  - guestPort: 443
    hostIP: 127.0.0.1
    hostPort: $PORT
  - guestPortRange: [1, 65535]
    ignore: true
EOF
}

# sha256 of the files named on stdin or in the arguments (Linux and macOS)
if command -v sha256sum > /dev/null 2>&1; then SHA=(sha256sum); else SHA=(shasum -a 256); fi

source_hash_and_list() { # LISTFILE: NUL separated paths; prints the tree hash
    local list=$1 f
    [ -d "$CONARY_SRC" ] || die "no Conary checkout at $CONARY_SRC"
    git -C "$CONARY_SRC" ls-files -z -co --exclude-standard | while IFS= read -r -d '' f; do
        if [ -e "$CONARY_SRC/$f" ] || [ -L "$CONARY_SRC/$f" ]; then printf '%s\0' "$f"; fi
    done > "$list"
    [ -s "$list" ] || die "no files listed in $CONARY_SRC (is it a git checkout?)"
    (cd "$CONARY_SRC" && xargs -0 "${SHA[@]}" < "$list") | "${SHA[@]}" | cut -d' ' -f1
}

# Ship the Conary tree when its content hash differs from the VM's.  Only
# tracked and unignored files go: not tmp/, .git, or host-built .so files.
sync_source() {
    local list hash out rc=0
    list=$(mktemp "$DIR/files.XXXXXX")
    hash=$(source_hash_and_list "$list") || { rm -f "$list"; exit 1; }
    if out=$(guest source-have "$hash" < /dev/null 2>&1); then
        printf '%s\n' "$out" | tee -a "$LOG"
    else
        COPYFILE_DISABLE=1 tar -C "$CONARY_SRC" --null --no-xattrs -T "$list" -cf - |
            guest source-extract "$hash" 2>&1 | tee -a "$LOG" || rc=$?
        [ "$rc" -eq 0 ] || { rm -f "$list"; die "shipping the source tree failed"; }
    fi
    rm -f "$list"
}

sync_ca() {
    local ca new
    ca=$DIR/ca.crt
    new=$(guest ca-cert < /dev/null) || die "cannot read the CA certificate"
    case $new in *"BEGIN CERTIFICATE"*) ;; *) die "no CA certificate in the VM" ;; esac
    if [ -f "$ca" ] && [ "$(cat "$ca")" = "$new" ]; then
        say "hostca: already done"
    else
        printf '%s\n' "$new" > "$ca"
        say "hostca: done"
    fi
}

# 0 when healthy; prints why on stdout otherwise
do_status() {
    local state code out
    state=$(instance_state)
    if [ "$state" != Running ]; then
        say "status: instance $NAME is $state"
        return 3
    fi
    if ! out=$(guest status < /dev/null 2>&1); then
        printf '%s\n' "$out"
        return 3
    fi
    printf '%s\n' "$out"
    [ -f "$DIR/ca.crt" ] || { say "status: no $DIR/ca.crt"; return 3; }
    if ! code=$("$CURL" --cacert "$DIR/ca.crt" -sS -o /dev/null -w '%{http_code}' \
        --max-time 20 "$URL" 2> /dev/null); then
        say "status: $URL does not answer over verified TLS (port forward or certificate)"
        return 3
    fi
    say "status: ok $URL (HTTP $code without credentials)"
}

cmd_up() {
    local state start=$SECONDS i=0
    state=$(instance_state)
    case $state in
    missing)
        write_yaml
        say "creating $NAME (Fedora 45, aarch64, vz, 40GiB); the first run downloads the image"
        "$LIMACTL" create --name="$NAME" --tty=false "$YAML" > /dev/null 2>> "$LOG" ||
            die "limactl create failed (see $LOG)"
        "$LIMACTL" start --tty=false --timeout="${TIMEOUT}s" "$NAME" >> "$LOG" 2>&1 ||
            die "limactl start failed (see $LOG)"
        say "instance: done"
        ;;
    Stopped)
        "$LIMACTL" start --tty=false --timeout="${TIMEOUT}s" "$NAME" >> "$LOG" 2>&1 ||
            die "limactl start failed (see $LOG)"
        say "instance: started"
        ;;
    Running) say "instance: already done" ;;
    *) die "instance $NAME is in state $state; fix it with limactl by hand" ;;
    esac

    "$LIMACTL" shell --workdir / "$NAME" sudo install -D -m 0755 /dev/stdin "$GUEST" < "$GUEST_SRC" ||
        die "cannot copy the guest script into the VM"
    step packages
    step user
    step selinux
    sync_source
    step build
    step postgres
    step database
    step certs
    step vhost
    step admin
    step units
    step nginx
    step start
    sync_ca
    until do_status > "$DIR/status.out" 2>&1; do
        i=$((i + POLL))
        if [ "$i" -ge "$TIMEOUT" ]; then
            cat "$DIR/status.out" >&2
            die "not healthy after ${TIMEOUT}s" 1
        fi
        sleep "$POLL"
    done
    cat "$DIR/status.out"
    say "ready in $((SECONDS - start))s"
    say "repository $URL  (name localhost, user admin, trusts $DIR/ca.crt)"
    say "admin password: inside the VM only, /etc/conary-repos/secret/admin-password"
}

cmd_down() {
    local state
    state=$(instance_state)
    case $state in
    Running)
        "$LIMACTL" stop "$NAME" >> "$LOG" 2>&1 || die "limactl stop failed (see $LOG)"
        say "down: done"
        ;;
    missing) say "down: no instance $NAME" ;;
    *) say "down: already done ($state)" ;;
    esac
}

cmd_destroy() {
    local state answer=
    state=$(instance_state)
    if [ "$state" != missing ]; then
        if [ "$yes" -ne 1 ]; then
            printf 'destroy deletes the VM %s and its repository data.\ntype %s to confirm: ' "$NAME" "$NAME" >&2
            read -r answer || answer=
            [ "$answer" = "$NAME" ] || die "not confirmed; nothing deleted" 4
        fi
        "$LIMACTL" delete -f "$NAME" || die "limactl delete failed"
        say "instance: deleted"
    else
        say "instance: already done (no $NAME)"
    fi
    rm -f "$DIR/ca.crt" "$YAML" "$DIR/repo-vm.log" "$DIR/status.out"
    rmdir "$DIR" 2> /dev/null || true
}

case $cmd in
up) cmd_up ;;
status)
    rc=0
    do_status || rc=$?
    exit "$rc"
    ;;
down) cmd_down ;;
destroy) cmd_destroy ;;
esac
