# shellcheck shell=bash
# Single-host rMake for build-source.sh: server and one build node as root in
# the rMake container (devenv/run-rmake --root), building against the hosted
# repository over verified TLS.  Source this file; it defines functions.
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

RMAKE_NODE_NAME=${RMAKE_NODE_NAME:-source-node}
RMAKE_SERVER_PID=
RMAKE_NODE_PID=

rmake_log() { echo "rmake: $*" >&2; }

# rmake_prepare: start from empty server state (container-local directories;
# an internal repository left behind by another run points at another
# upstream), chroothelper setuid root in the container's own filesystem
rmake_prepare() {
    umount -R /var/rmake/chroots 2>/dev/null || true
    rm -rf /var/rmake /var/log/rmake /var/lib/rmake /srv/rmake
    local d
    for d in /var/rmake /var/log/rmake /var/lib/rmake /srv/rmake /usr/libexec/rmake; do
        mkdir -p "$d"
    done
    chown rmake:rmake /var/rmake /var/log/rmake /var/lib/rmake /srv/rmake
    chmod 0700 /var/rmake
    for d in /var/rmake/chroots /var/rmake/archive /var/rmake/tmp; do
        install -d -o rmake -g rmake -m 0700 "$d"
    done
    install -o root -g rmake -m 4750 "$RMAKE_SRC/commands/chroothelper" /usr/libexec/rmake/chroothelper
    install -o root -g root -m 0755 "$RMAKE_SRC/commands/gen-cert.sh" /usr/libexec/rmake/gen-cert.sh
    # the client and server read archDirs, useDirs and the rest from here
    mkdir -p /etc/conary
    cp -R "$SRC/config/arch" "$SRC/config/use" "$SRC/config/components" \
        "$SRC/config/site" /etc/conary/
    cp "$SRC/config/macros" /etc/conary/macros
    find /etc/conary -name Makefile -delete
}

# rmake_bus_cmd ARGS...: rMake's certificate script; it prints only paths
rmake_bus_cmd() {
    python3 "$RMAKE_SRC/commands/rmake-bus-certs" "$@" >/dev/null
}

# rmake_bus_certs: the bus CA (an existing one in $RMAKE_BUS_DIR is reused,
# never replaced), and the server, node and client certificates from it.  The
# directory, server and node files go to rmake: both daemons read their keys
# after they dropped from root to that user.  The CA key and the client key
# stay root's.
rmake_bus_certs() {
    RMAKE_BUS_DIR=${RMAKE_BUS_DIR:-$SCRATCH/buscerts}
    local d=$RMAKE_BUS_DIR
    if [ ! -f "$d/ca.crt" ] || [ ! -f "$d/ca.key" ]; then
        rmake_bus_cmd ca "$d" || { rmake_log "cannot make the bus CA in $d"; return 1; }
    fi
    rmake_bus_cmd server "$d" && rmake_bus_cmd node "$d" "$RMAKE_NODE_NAME" &&
        rmake_bus_cmd client "$d" cli || { rmake_log "cannot make the bus certificates in $d"; return 1; }
    chown rmake:rmake "$d" "$d/ca.crt" "$d/server.crt" "$d/server.key" "$d/$RMAKE_NODE_NAME.crt" "$d/$RMAKE_NODE_NAME.key" ||
        return 1
}

# rmake_bus_settings FILE NAME: the bus settings, certificate NAME (server,
# the node's name or cli) of $RMAKE_BUS_DIR; paths only
rmake_bus_settings() {
    printf 'messageBusCert      %s\nmessageBusKey       %s\nmessageBusCA        %s\n' \
        "$RMAKE_BUS_DIR/$2.crt" "$RMAKE_BUS_DIR/$2.key" "$RMAKE_BUS_DIR/ca.crt" >> "$1"
}

# rmake_write_config LABEL ILP: the bus certificates, and the client, server
# and node configuration.  LABEL is the build label (commits go there), ILP
# the install label path.
rmake_write_config() {
    local label=$1 ilp=$2 pw hostport
    pw=$(<"$REPO_PWFILE")
    [ -n "$pw" ] || { rmake_log "$REPO_PWFILE is empty"; return 1; }
    rmake_bus_certs || return 1
    hostport=${REPO_URL#https://}
    hostport=${hostport%%/*}
    (
        umask 077
        cat > "$SCRATCH/rmakerc" <<RC
rmakeUrl            unix:///var/lib/rmake/socket
buildLabel          $label
installLabelPath    $ilp
resolveTroves       []
repositoryMap       localhost $REPO_URL
trustedCerts        $REPO_CA
# the client loads the recipe on this host, which has no installed policy
policyDirs          $POLICY
enforceManagedPolicy False
buildFlavor         is: $REPO_ARCH
flavor              is: $REPO_ARCH
name                Warren rMake
contact             warren@example.invalid
RC
        printf 'user                localhost admin %s\n' "$pw" >> "$SCRATCH/rmakerc"
        rmake_bus_settings "$SCRATCH/rmakerc" cli
        # the internal repository and proxy are rMake's own (LOCAL); the proxy
        # is the TLS client of the hosted repository and may contact only it
        cat > "$SCRATCH/serverrc" <<RC
rmakeUrl            unix:///var/lib/rmake/socket
# 127.0.0.1: the chroot reaches the repository and the proxy through loopback
hostName            127.0.0.1
reposUrl            http://LOCAL:7777
proxyUrl            http://LOCAL:7778
reposName           warren-rmake
buildDir            /var/rmake
logDir              /var/log/rmake
lockDir             /var/lib/rmake
serverDir           /srv/rmake
slots               1
proxyAllowedUpstreams $hostport
trustedCerts        $REPO_CA
RC
        printf 'reposUser           localhost admin %s\n' "$pw" >> "$SCRATCH/serverrc"
        rmake_bus_settings "$SCRATCH/serverrc" server
        cat > "$SCRATCH/noderc" <<RC
rmakeUrl            unix:///var/lib/rmake/socket
buildDir            /var/rmake
logDir              /var/log/rmake
lockDir             /var/lib/rmake
slots               1
name                $RMAKE_NODE_NAME
RC
        rmake_bus_settings "$SCRATCH/noderc" "$RMAKE_NODE_NAME"
    )
}

# rmake CMD ARGS...: the client, in $RMAKE_CWD (default $SCRATCH; a recipe file
# argument is looked for there); options belong after the command name
rmake() {
    local cmd=$1
    shift
    (cd "${RMAKE_CWD:-$SCRATCH}" && HOME=$SCRATCH timeout "${RMAKE_TIMEOUT:-300}" \
        python3 "$RMAKE_SRC/commands/rmake" "$cmd" --skip-default-config \
        --build-config-file "$SCRATCH/rmakerc" "$@" </dev/null)
}

rmake_start() {
    rmake_log "starting rmake-server"
    setsid python3 "$RMAKE_SRC/commands/rmake-server" start -n --skip-default-config \
        --config-file "$SCRATCH/serverrc" >> /var/log/rmake/server.out 2>&1 </dev/null &
    RMAKE_SERVER_PID=$!
    local pinged=
    for _ in $(seq 60); do
        if rmake ping > "$SCRATCH/ping.out" 2>&1; then pinged=1; break; fi
        kill -0 "$RMAKE_SERVER_PID" 2>/dev/null || break
        sleep 2
    done
    if [ -z "$pinged" ]; then
        cat "$SCRATCH/ping.out" /var/log/rmake/server.out >&2
        return 1
    fi
    # the node has its own credentials: job configurations cross the message
    # bus without them.  One for the internal repository (the server made its
    # password when it started), one for the hosted repository.
    [ -s /srv/rmake/repos/password ] || { rmake_log "the internal repository has no password file"; return 1; }
    (
        umask 077
        printf 'reposUser           warren-rmake rmake %s\n' "$(</srv/rmake/repos/password)" >> "$SCRATCH/noderc"
        printf 'reposUser           localhost admin %s\n' "$(<"$REPO_PWFILE")" >> "$SCRATCH/noderc"
    )
    rmake_log "starting rmake-node"
    setsid python3 "$RMAKE_SRC/commands/rmake-node" start -n --skip-default-config \
        --config-file "$SCRATCH/noderc" >> /var/log/rmake/node.out 2>&1 </dev/null &
    RMAKE_NODE_PID=$!
    for _ in $(seq 60); do
        rmake list nodes > "$SCRATCH/nodes.out" 2>&1 && grep -q slot "$SCRATCH/nodes.out" && break
        kill -0 "$RMAKE_NODE_PID" 2>/dev/null || break
        sleep 2
    done
    grep -q "$RMAKE_NODE_NAME" "$SCRATCH/nodes.out" || {
        cat "$SCRATCH/nodes.out" /var/log/rmake/node.out >&2
        rmake_log "the build node did not register"
        return 1
    }
}

# rmake_dump_logs: the tails of rMake's logs, never the repository logs that
# carry request lines
rmake_dump_logs() {
    local f
    for f in /var/log/rmake/*.log /var/log/rmake/*.out; do
        [ -s "$f" ] || continue
        case $f in */repos.log | */messagebus.log | */xmlrpc.log) continue ;; esac
        echo "---- $f (tail)" >&2
        tail -n 40 "$f" >&2
    done
}

rmake_stop() {
    local pid
    for pid in $RMAKE_NODE_PID $RMAKE_SERVER_PID; do
        kill -TERM -- "-$pid" 2>/dev/null || true
        for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
        kill -KILL -- "-$pid" 2>/dev/null || true
    done
    RMAKE_NODE_PID=
    RMAKE_SERVER_PID=
    umount -R /var/rmake/chroots 2>/dev/null || true
}

# rmake_scan_secret: how many files of rMake's directories and rows of its
# SQLite databases hold the repository password or the base64 lines of a bus
# private key (rmake-bus-certs key-pattern).  Prints the count.  Fails, with
# nothing on stdout, when there is no key material to look for: a zero from
# an empty pattern would prove nothing.
rmake_scan_secret() {
    local pat kp n=0 f c
    pat=$(mktemp "$SCRATCH/pattern.XXXXXX")
    kp=$(mktemp "$SCRATCH/keypattern.XXXXXX")
    printf '%s\n' "$(<"$REPO_PWFILE")" > "$pat"
    if ! python3 "$RMAKE_SRC/commands/rmake-bus-certs" key-pattern \
            "${RMAKE_BUS_DIR:-$SCRATCH/buscerts}" "$kp" >/dev/null; then
        rm -f "$pat" "$kp"
        rmake_log "no bus key material to scan for"
        return 1
    fi
    cat "$kp" >> "$pat"
    rm -f "$kp"
    c=$(grep -rlaF -f "$pat" -- /var/log/rmake /srv/rmake /var/lib/rmake 2>/dev/null | grep -c . || true)
    n=$((n + c))
    while IFS= read -r f; do
        [ "$(head -c 15 "$f" 2>/dev/null)" = "SQLite format 3" ] || continue
        c=$(python3 -c '
import sqlite3, sys
con = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
for line in con.iterdump():
    print(line)
' "$f" 2>/dev/null | grep -cF -f "$pat" || true)
        n=$((n + c))
    done < <(find /srv/rmake /var/lib/rmake -type f 2>/dev/null)
    rm -f "$pat"
    echo "$n"
}
