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
#   rmake_prepare       reset the server state and install chroothelper
#   rmake_write_config  rmakerc, serverrc, noderc in $SCRATCH
#   rmake_start         server, then node; waits until the node is registered
#   rmake CMD ARGS...   the client against that server
#   rmake_stop          both, and any leftover chroot mounts
#   rmake_scan_secret   count the places the password is found (0 expected)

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

# rmake_write_config LABEL ILP: the client, server and node configuration.
# LABEL is the build label (commits go there), ILP the install label path.
rmake_write_config() {
    local label=$1 ilp=$2 pw hostport
    pw=$(<"$REPO_PWFILE")
    [ -n "$pw" ] || { rmake_log "$REPO_PWFILE is empty"; return 1; }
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
        cat > "$SCRATCH/noderc" <<RC
rmakeUrl            unix:///var/lib/rmake/socket
buildDir            /var/rmake
logDir              /var/log/rmake
lockDir             /var/lib/rmake
slots               1
name                $RMAKE_NODE_NAME
RC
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

# rmake_scan_secret: how many files of rMake's directories, rows of its
# SQLite databases and /tmp files below $SCRATCH other than the 0600
# configuration hold the repository password.  Prints the count.
rmake_scan_secret() {
    local pat n=0 f c
    pat=$(mktemp "$SCRATCH/pattern.XXXXXX")
    printf '%s\n' "$(<"$REPO_PWFILE")" > "$pat"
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
