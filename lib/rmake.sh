# shellcheck shell=bash
# Single-host rMake for build-source.sh: server and one build node as root in
# the rMake container (devenv/run-rmake --root), building against the hosted
# repository over verified TLS.  Source this file; it defines functions.
#
# The start-up, the configuration writers, the client wrapper, the node wait
# and the secret scans are rMake's own, in $RMAKE_SRC/extra/rmake-host.sh (the
# same file rMake's end-to-end driver uses); this file only holds what is
# Warren's: the node and repository names, the labels, the paths.
#
# Needs from the caller: SCRATCH (a 0700 directory in the container's /tmp,
# never the /build volume: it holds the configuration with the repository
# password), RMAKE_SRC (the rMake checkout, /rmake), REPO_URL, REPO_CA,
# REPO_PWFILE, REPO_ARCH, POLICY (conary-policy checkout), SRC (conary).
# The password goes into 0600 files only, written with builtins: never into
# argv, a log or the job database.
#
# The message bus needs mutual TLS.  rmake_write_config makes (or reuses) the
# bus CA and certificates with rMake's commands/rmake-bus-certs in
# $RMAKE_BUS_DIR (default $SCRATCH/buscerts: not below an rMake directory the
# scan reads, not $SCRATCH/rmake) and writes messageBusCert, messageBusKey
# and messageBusCA into all three configurations.  The server and node keys
# belong to the rmake user, which both processes become before they read them.
#
#   rmake_prepare       reset the server state and install chroothelper
#   rmake_write_config  bus certificates; rmakerc, serverrc, noderc in $SCRATCH
#   rmake_start         server, then node; waits until the node is registered
#   rmake CMD ARGS...   the client against that server
#   rmake_stop          both, and any leftover chroot mounts
#   rmake_scan_secret   count the places the password or a bus private key
#                       is found (0 expected)
# and, from rmake-host.sh, rmake_check_bus_bind, rmake_secret_pattern,
# rmake_argv_control, rmake_sampler_start and rmake_sampler_stop.

[ -f "$RMAKE_SRC/extra/rmake-host.sh" ] || {
    echo "rmake: $RMAKE_SRC/extra/rmake-host.sh is missing: the rMake checkout is too old" >&2
    return 1
}
# shellcheck source=/dev/null
. "$RMAKE_SRC/extra/rmake-host.sh"

# shellcheck source=repository.conf
. "$(dirname "${BASH_SOURCE[0]}")/../repository.conf"
RMAKE_NODE_NAME=${RMAKE_NODE_NAME:-source-node}
RMAKE_REPOS_NAME=warren-rmake

# rmake_repo_accounts FILE KEY: the admin account on both hosts of the VM
rmake_repo_accounts() {
    rmake_account "$1" "$2" "$CAPSULE_HOST" admin "$REPO_PWFILE" &&
        rmake_account "$1" "$2" "$WARREN_HOST" admin "$REPO_PWFILE"
}

# rmake_write_config LABEL ILP: the bus certificates, and the client, server
# and node configuration.  LABEL is the build label (commits go there), ILP
# the install label path.
rmake_write_config() {
    local hostport
    hostport=${REPO_URL#https://}
    hostport=${hostport%%/*}
    rmake_bus_certs || return 1
    rmake_write_rmakerc "$SCRATCH/rmakerc" "$1" "$2" "$REPO_URL" "$REPO_CA" "$POLICY" \
        "Warren rMake" warren@example.invalid || return 1
    # rmake_write_rmakerc maps localhost only
    printf 'repositoryMap       %s %s\n' "$WARREN_HOST" "$REPO_URL" >> "$SCRATCH/rmakerc"
    rmake_repo_accounts "$SCRATCH/rmakerc" user || return 1
    rmake_bus_settings "$SCRATCH/rmakerc" cli
    # the proxy is the TLS client of the hosted repository and may contact only it
    rmake_write_serverrc "$SCRATCH/serverrc" "$RMAKE_REPOS_NAME" "$hostport"
    printf 'trustedCerts        %s\n' "$REPO_CA" >> "$SCRATCH/serverrc"
    rmake_repo_accounts "$SCRATCH/serverrc" reposUser || return 1
    rmake_bus_settings "$SCRATCH/serverrc" server
    rmake_write_noderc "$SCRATCH/noderc" "$RMAKE_NODE_NAME"
    rmake_bus_settings "$SCRATCH/noderc" "$RMAKE_NODE_NAME"
}

# rmake_start: the server, then the node with its own credentials, and wait
# until the node is registered
rmake_start() {
    rmake_start_server "$SCRATCH/serverrc" || return 1
    rmake_node_accounts "$SCRATCH/noderc" "$CAPSULE_HOST" admin "$REPO_PWFILE" || return 1
    rmake_account "$SCRATCH/noderc" reposUser "$WARREN_HOST" admin "$REPO_PWFILE" || return 1
    rmake_start_node "$SCRATCH/noderc"
    rmake_await_node
}

# rmake_stop: both daemons, and any leftover chroot mounts
rmake_stop() {
    rmake_stop_daemons
    umount -R /var/rmake/chroots 2>/dev/null || true
}
