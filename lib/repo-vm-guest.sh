#!/bin/bash
# Guest-side provisioner for the hosted Conary repository VM (conary-repo).
# repo-vm.sh copies this file into the VM and runs it as root:
#
#   repo-vm-guest.sh STEP [ARG]
#
# Every step checks first, acts only when needed, and prints exactly one of
#   STEP: already done      nothing changed
#   STEP: done              something was installed, written or started
# Steps, in order: packages user selinux source build postgres database
# certs vhost admin units nginx start.  Other commands: source-have HASH,
# source-extract HASH (tar on stdin), ca-cert, admin-password, status.
#
# The admin password is generated here into a root-only file and reaches
# `server.py --add-user` on stdin.  Only the admin-password command prints it
# (the host writes that stdout straight into work/repo-vm/admin-password).
# The CA key stays in ${ROOT}/etc/pki/conary-repos/ca.key (0600) and is never
# printed.
#
# Test hooks: ROOT prefixes every path this script touches directly, PYTHON
# names the interpreter, and the other commands come from PATH.
set -euo pipefail
umask 022

R=${ROOT:-}
PYTHON=${PYTHON:-/usr/bin/python3}

SVC=conary                      # service user, PostgreSQL role (peer auth)
DBNAME=conary
REPO_NAME=localhost             # serverName: D-1 label localhost@bootstrap:fc45
UPSTREAM=7720                   # gunicorn, from extra/repos/gunicorn.conf
CONARY=$R/opt/conary
SRC=$CONARY/src
ETC=$R/etc/conary-repos
SECRET=$ETC/secret/admin-password
CADIR=$R/etc/pki/conary-repos
CERT=$R/etc/pki/tls/certs/conary-repos.crt
KEY=$R/etc/pki/tls/private/conary-repos.key
DATA=$R/srv/conary-repos
PGDATA=$R/var/lib/pgsql/data
UNITS="postgresql conary-repos nginx"
PACKAGES="python3 python3-psycopg2 python3-gunicorn python3-webob
    python3-pycryptodomex postgresql-server nginx openssl tar
    gcc make python3-devel openssl-devel zlib-devel elfutils-libelf-devel
    popt-devel policycoreutils-python-utils"

changed=0
say() { echo "$*"; }
die() { echo "repo-vm-guest: $*" >&2; exit 1; }
finish() {
    if [ "$changed" = 1 ]; then say "$1: done"; else say "$1: already done"; fi
}
sha() {
    if command -v sha256sum > /dev/null 2>&1; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}

# put SRC DEST MODE: install SRC at DEST when the content differs.
# Returns 0 when it wrote the file, 1 when DEST was already identical.
put() {
    local tmp
    if [ -f "$2" ] && cmp -s "$1" "$2"; then
        chmod "$3" "$2"
        return 1
    fi
    mkdir -p "$(dirname "$2")"
    tmp=$(mktemp "$2.XXXXXX")
    cat "$1" > "$tmp"
    chmod "$3" "$tmp"
    mv -f "$tmp" "$2"
    changed=1
    return 0
}

# quiet CMD...: output goes to a log; the tail is shown only on failure
quiet() {
    local log=$R/var/log/repo-vm-guest.log rc=0
    mkdir -p "$(dirname "$log")"
    "$@" >> "$log" 2>&1 || rc=$?
    if [ "$rc" -ne 0 ]; then tail -n 25 "$log" >&2; fi
    return "$rc"
}

active() { systemctl is-active --quiet "$1"; }
restart_if_active() { if active "$1"; then systemctl restart "$1"; fi; }
reload_if_active() { if active "$1"; then systemctl reload "$1"; fi; }
relabel() { if command -v restorecon > /dev/null 2>&1; then restorecon -R "$@" > /dev/null 2>&1 || true; fi; }
pg() { runuser -u postgres -- psql -X -tAq -v ON_ERROR_STOP=1 -d postgres "$@"; }
pgsvc() { runuser -u "$SVC" -- psql -X -tAq -v ON_ERROR_STOP=1 -d "$DBNAME" "$@"; }

step_packages() {
    # shellcheck disable=SC2086
    if ! rpm -q --quiet --whatprovides $PACKAGES; then
        # shellcheck disable=SC2086
        quiet dnf install -y --setopt=install_weak_deps=False $PACKAGES
        changed=1
    fi
}

step_user() {
    if ! id -u "$SVC" > /dev/null 2>&1; then
        useradd --system --user-group --home-dir /var/lib/conary --create-home \
            --shell /sbin/nologin "$SVC"
        changed=1
    fi
}

# nginx (httpd_t) may not connect to gunicorn on 7720.  Fedora's policy allows
# httpd_t name_connect to http_port_t only under httpd_can_network_relay (the
# boolean for a reverse proxy), so: label the port http_port_t and turn that
# boolean on.  Both are far narrower than httpd_can_network_connect (any port);
# SELinux stays enforcing.
step_selinux() {
    if command -v selinuxenabled > /dev/null 2>&1 && selinuxenabled; then
        local ports
        ports=$(semanage port -l | grep '^http_port_t' || true)
        if ! grep -qw "$UPSTREAM" <<< "$ports"; then
            semanage port -a -t http_port_t -p tcp "$UPSTREAM"
            changed=1
        fi
        if [ "$(getsebool httpd_can_network_relay)" != "httpd_can_network_relay --> on" ]; then
            setsebool -P httpd_can_network_relay on
            changed=1
        fi
    fi
}

# the tree is kept as is; the host compares a content hash before sending it
step_source_have() {
    [ -f "$CONARY/.src-sha256" ] && [ "$(cat "$CONARY/.src-sha256")" = "$1" ] || return 1
    say "source: already done"
}

step_source_extract() {
    local hash=$1
    rm -rf "${CONARY:?}/src.new"
    mkdir -p "$CONARY/src.new"
    tar -x --no-same-owner -f - -C "$CONARY/src.new"
    rm -rf "${CONARY:?}/src"
    mv "$CONARY/src.new" "$CONARY/src"
    rm -f "$CONARY/.build-sha256"
    echo "$hash" > "$CONARY/.src-sha256"
    say "source: done"
}

# Extensions are built in place (the host's .so files are macOS or x86 builds
# and are never shipped).  The cython .c files are checked in; touch them so
# a later .pyx mtime cannot make make call cython, which is not installed.
step_build() {
    local want
    [ -f "$CONARY/.src-sha256" ] || die "no source tree; run the source step first"
    want=$(cat "$CONARY/.src-sha256")
    if [ -f "$CONARY/.build-sha256" ] && [ "$(cat "$CONARY/.build-sha256")" = "$want" ]; then
        return 0
    fi
    touch "$SRC"/conary/lib/ext/*.c
    quiet make -C "$SRC/conary/lib/ext"
    quiet make -C "$SRC/conary/lib" elf.so filename_wrapper.so
    quiet make -C "$SRC/conary" constants.py CHANGESET="repo-vm-$(echo "$want" | cut -c1-12)"
    quiet "$PYTHON" -m compileall -q "$SRC/conary" || true
    runuser -u "$SVC" -- env PYTHONPATH="$SRC" "$PYTHON" -c \
        'import conary.server.wsgi_dispatcher' || die "conary does not import in the VM"
    echo "$want" > "$CONARY/.build-sha256"
    changed=1
    # a running server must not mix old and new code as workers respawn
    restart_if_active conary-repos
}

step_postgres() {
    if [ ! -f "$PGDATA/PG_VERSION" ]; then
        quiet postgresql-setup --initdb
        changed=1
    fi
    if ! active postgresql; then
        quiet systemctl enable --now postgresql
        changed=1
    fi
    local i=0
    until pg -c 'select 1' > /dev/null 2>&1; do
        i=$((i + 1))
        [ "$i" -lt 30 ] || die "postgresql does not answer"
        sleep 1
    done
}

step_database() {
    if [ "$(pg -c "select 1 from pg_roles where rolname='$SVC'")" != 1 ]; then
        pg -c "create role $SVC login"
        changed=1
    fi
    if [ "$(pg -c "select 1 from pg_database where datname='$DBNAME'")" != 1 ]; then
        pg -c "create database $DBNAME owner $SVC"
        changed=1
    fi
}

cert_ok() {
    [ -f "$CERT" ] && [ -f "$KEY" ] || return 1
    openssl verify -CAfile "$CADIR/ca.crt" "$CERT" > /dev/null 2>&1 || return 1
    openssl x509 -in "$CERT" -noout -checkend 2592000 > /dev/null 2>&1 || return 1
    local san
    san=$(openssl x509 -in "$CERT" -noout -ext subjectAltName | tr -d ' ')
    for want in 'IPAddress:127.0.0.1' 'DNS:host.docker.internal' 'DNS:localhost'; do
        case $san in *"$want"*) ;; *) return 1 ;; esac
    done
}

step_certs() {
    local tmp
    if [ ! -f "$CADIR/ca.crt" ] || [ ! -f "$CADIR/ca.key" ]; then
        (
            umask 077
            mkdir -p "$CADIR"
            openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 3650 \
                -keyout "$CADIR/ca.key" -out "$CADIR/ca.crt" \
                -subj "/O=conary-repo VM/CN=conary-repo private CA" \
                -addext basicConstraints=critical,CA:TRUE \
                -addext keyUsage=critical,keyCertSign,cRLSign \
                -addext subjectKeyIdentifier=hash > /dev/null 2>&1
        )
        chmod 0644 "$CADIR/ca.crt"
        rm -f "$CERT" "$KEY"
        changed=1
    fi
    if ! cert_ok; then
        tmp=$(mktemp -d "$CADIR/issue.XXXXXX")
        mkdir -p "$(dirname "$CERT")" "$(dirname "$KEY")"
        (
            umask 077
            openssl req -newkey rsa:2048 -nodes -keyout "$tmp/key" \
                -out "$tmp/csr" -subj "/O=conary-repo VM/CN=127.0.0.1" > /dev/null 2>&1
            printf '%s\n' 'basicConstraints=CA:FALSE' \
                'subjectAltName=IP:127.0.0.1,DNS:localhost,DNS:host.docker.internal' \
                'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' > "$tmp/ext"
            openssl x509 -req -in "$tmp/csr" -CA "$CADIR/ca.crt" -CAkey "$CADIR/ca.key" \
                -CAcreateserial -sha256 -days 825 -extfile "$tmp/ext" \
                -out "$tmp/crt" > /dev/null 2>&1
        )
        cat "$tmp/key" > "$KEY"
        chmod 0600 "$KEY"
        cat "$tmp/crt" > "$CERT"
        chmod 0644 "$CERT"
        rm -rf "$tmp"
        relabel "$(dirname "$CERT")" "$(dirname "$KEY")"
        changed=1
        reload_if_active nginx
    fi
}

step_vhost() {
    local tmp d restart
    for d in "$DATA" "$DATA/contents" "$DATA/tmp"; do
        if [ ! -d "$d" ]; then
            mkdir -p "$d"
            chown "$SVC:$SVC" "$d"
            chmod 0750 "$d"
            changed=1
        fi
    done
    tmp=$(mktemp)
    # no anonymous user (D-3); not a proxy, so no proxyAllowedUpstreams
    printf '%s\n' "serverName $REPO_NAME" "repositoryDB postgresql $DBNAME" \
        "contentsDir /srv/conary-repos/contents" "tmpDir /srv/conary-repos/tmp" > "$tmp"
    restart=0
    if put "$tmp" "$ETC/vhosts/$REPO_NAME" 0644; then restart=1; fi
    rm -f "$tmp"
    if put "$SRC/extra/repos/gunicorn.conf" "$ETC/gunicorn.conf" 0644; then
        restart=1
    fi
    if [ "$restart" = 1 ]; then restart_if_active conary-repos; fi
    if put "$SRC/extra/repos/nginx-includes" "$ETC/nginx-includes" 0644; then
        reload_if_active nginx
    fi
}

# Is there an admin?  Two queries: PostgreSQL resolves "users" when it parses
# a statement, so one query naming it fails on a fresh database.  A psql error
# is an error, never "no admin".
admin_exists() {
    local t has
    t=$(pgsvc -c "select to_regclass('users') is not null") || die "cannot query the database"
    case $t in
    f) return 1 ;;
    t) ;;
    *) die "unexpected answer from the database: $t" ;;
    esac
    has=$(pgsvc -c "select exists (select 1 from users where username = 'admin')") ||
        die "cannot query the database"
    case $has in
    t) return 0 ;;
    f) return 1 ;;
    *) die "unexpected answer from the database: $has" ;;
    esac
}

step_admin() {
    if admin_exists; then
        return 0
    fi
    if [ ! -f "$SECRET" ]; then
        mkdir -p "$(dirname "$SECRET")"
        chmod 0700 "$(dirname "$SECRET")"
        (umask 077; openssl rand -base64 24 > "$SECRET")
    fi
    # the password goes to --add-user on stdin, never into an argument
    (
        cd "$DATA"
        runuser -u "$SVC" -- env PYTHONPATH="$SRC" "$PYTHON" -m conary.server.server \
            --config-file "$ETC/vhosts/$REPO_NAME" --add-user admin --admin < "$SECRET"
    ) > /dev/null
    changed=1
}

step_units() {
    local dropin=$R/etc/systemd/system/conary-repos.service.d/pythonpath.conf tmp
    if put "$SRC/extra/repos/conary-repos.service" "$R/etc/systemd/system/conary-repos.service" 0644; then :; fi
    if put "$SRC/extra/repos/conary-repos.sysconfig" "$R/etc/sysconfig/conary-repos" 0644; then :; fi
    tmp=$(mktemp)
    printf '%s\n' '[Service]' 'Environment=PYTHONPATH=/opt/conary/src' > "$tmp"
    if put "$tmp" "$dropin" 0644; then :; fi
    rm -f "$tmp"
    if [ "$changed" = 1 ]; then
        systemctl daemon-reload
        restart_if_active conary-repos
    fi
    if ! systemctl is-enabled --quiet conary-repos; then
        systemctl enable conary-repos > /dev/null 2>&1
        changed=1
    fi
}

step_nginx() {
    local site=$R/etc/nginx/conf.d/conary-repos.conf tmp ch=0
    tmp=$(mktemp)
    sed -e 's|@LISTEN@|127.0.0.1:443|g' \
        -e 's|@HTTP_LISTEN@|127.0.0.1:80|g' \
        -e 's|@SERVER_NAME@|127.0.0.1|g' \
        -e 's|@CERT@|/etc/pki/tls/certs/conary-repos.crt|g' \
        -e 's|@KEY@|/etc/pki/tls/private/conary-repos.key|g' \
        -e 's|@INCLUDES@|/etc/conary-repos|g' \
        -e "s|@UPSTREAM@|$UPSTREAM|g" \
        -e 's|@ACCESS_LOG@|/var/log/nginx/conary-repos-access.log|g' \
        "$SRC/extra/repos/nginx-site.conf" > "$tmp"
    if grep -q '@[A-Z_]*@' "$tmp"; then die "unrendered token in nginx-site.conf"; fi
    if put "$tmp" "$site" 0644; then ch=1; fi
    rm -f "$tmp"
    if put "$SRC/extra/repos/nginx-globals" "$R/etc/nginx/conf.d/conary-common.conf" 0644; then ch=1; fi
    relabel "$R/etc/nginx"
    nginx -t > /dev/null 2>&1 || { nginx -t >&2 || true; die "nginx -t failed"; }
    if [ "$ch" = 1 ]; then reload_if_active nginx; fi
}

step_start() {
    local u
    for u in $UNITS; do
        if ! active "$u"; then
            systemctl enable --now "$u" > /dev/null 2>&1
            changed=1
        elif ! systemctl is-enabled --quiet "$u"; then
            systemctl enable "$u" > /dev/null 2>&1
            changed=1
        fi
    done
}

# Authenticated check from inside the VM: the host cannot import conary (its
# C extensions are Linux ELF).  The password is read from the root-only file
# and never appears in an argument.
ping_repo() {
    PYTHONPATH=$SRC PWFILE=$SECRET CAFILE=$CADIR/ca.crt "$PYTHON" - << 'EOF'
import os
import sys
try:
    from conary import conarycfg, conaryclient, versions
    pw = open(os.environ['PWFILE']).read().strip()
    cfg = conarycfg.ConaryConfiguration(False)
    cfg.repositoryMap = conarycfg.RepoMap()
    cfg.repositoryMap['localhost'] = 'https://127.0.0.1/conary/'
    cfg.user = conarycfg.UserInformation()
    cfg.user.addServerGlob('localhost', 'admin', pw)
    cfg.trustedCerts = [os.environ['CAFILE']]
    cfg.connectAttempts = 1
    client = conaryclient.ConaryClient(cfg).getRepos()
    client.c.pwPrompt = None
    ver = client.c['localhost'].checkVersion()
    names = client.troveNamesOnServer('localhost')
    label = versions.Label('localhost@bootstrap:fc45')
    client.getTroveLeavesByLabel({'group-bootstrap': {label: None}})
    print('ping: authenticated as admin; protocol versions %s; %d trove names'
          % (list(ver), len(names)))
except Exception as e:
    print('ping: failed: %s: %s' % (type(e).__name__, e))
    sys.exit(1)
EOF
}

cmd_status() {
    local u bad=0
    for u in $UNITS; do
        if ! active "$u"; then
            say "status: unit $u is not active"
            bad=1
        fi
    done
    [ "$bad" = 0 ] || exit 1
    ping_repo || { say "status: authenticated ping failed"; exit 2; }
    say "status: units postgresql conary-repos nginx active"
}

[ $# -ge 1 ] || die "usage: $0 STEP [ARG]"
cmd=$1
shift
case $cmd in
packages | user | selinux | build | postgres | database | certs | vhost | admin | units | nginx | start)
    "step_$cmd"
    finish "$cmd"
    ;;
source-have) step_source_have "${1:?hash}" ;;
source-extract) step_source_extract "${1:?hash}" ;;
ca-cert) cat "$CADIR/ca.crt" ;;
admin-password) cat "$SECRET" ;;
status) cmd_status ;;
*) die "unknown step $cmd" ;;
esac
