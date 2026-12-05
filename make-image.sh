#!/bin/bash
# Build a GPT disk image with systemd-boot from the installed root (US-007, FR-8).
#
# Usage (as root; no loop devices, no mounts):
#   devenv/run --root bash /distro/make-image.sh [ROOT [IMAGE [SIZE]]]
#
# Defaults: ROOT=/build/root  IMAGE=/build/image.raw  SIZE=6G (<n>M or <n>G).
# ROOT is only read: it is copied to a staging tree and every image-specific
# change is made there.  Work files are in $(dirname IMAGE)/image-work
# (staging/, esp.img, root.img, manifests, image.env); that directory is reset
# at the start (lib/root_guard.sh), nothing else is ever removed.
#
# Steps:
#   1. manifest of ROOT (before), copy ROOT to staging (cp -a)
#   2. staging: real /dev nodes (dracut needs /dev/null), empty machine-id,
#      /etc/fstab, /etc/cloud/cloud.cfg.d/90-datasource.cfg
#   3. initramfs: the root's own dracut, run in a chroot of staging
#   4. image: sfdisk GPT (ESP 512 MiB + root), mkfs.ext4 -d, mkfs.vfat + mcopy
#      into separate files, dd into the image at the partition offsets
#   5. checks (all printed): partition table, fsck, ESP contents, the files
#      read back from the built filesystem, no credentials, ROOT unchanged
#   6. copy to $OUT_DIR/image.raw (default $HERE/work) for the host
# Environment: KEEP_STAGING=1 keeps staging on exit; DEBUG_SHELL=1 adds
# systemd.debug_shell=ttyAMA0 to the loader entry (debugging only);
# OUT_DIR, OWNER (uid:gid for the copy) override the defaults.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/root_guard.sh
. "$HERE/lib/root_guard.sh"
PLAN=$HERE/image_plan.py

usage() { echo "usage: $0 [ROOT [IMAGE [SIZE]]]   (as root)" >&2; exit 2; }
die() { echo "make-image: $*" >&2; exit 2; }

[ $# -le 3 ] || usage
ROOT=${1:-/build/root}
IMAGE=${2:-/build/image.raw}
SIZE=${3:-6G}

# --- arguments (nothing is written before they pass)
python3 "$PLAN" size-bytes "$SIZE" > /dev/null || exit 2
[ -d "$ROOT" ] || die "no directory $ROOT"
[ -d "$ROOT/lib/modules" ] || die "$ROOT has no lib/modules: not an installed root"
case $ROOT in /*) ;; *) die "ROOT must be an absolute path" ;; esac
case $IMAGE in /*) ;; *) die "IMAGE must be an absolute path" ;; esac
ROOT=$(realpath -- "$ROOT")
# the default root must be one install-root.sh finished (ROOT.ok); an explicit
# ROOT is the caller's business unless REQUIRE_ROOT_OK=1
if root_ok_needed "$ROOT"; then
    root_ok_require "$ROOT" || exit 2
fi
IMGDIR=$(dirname -- "$IMAGE")
[ -d "$IMGDIR" ] || die "no directory $IMGDIR"
IMGDIR=$(realpath -- "$IMGDIR")
IMAGE=$IMGDIR/$(basename -- "$IMAGE")
WORK=$IMGDIR/image-work
case $IMAGE/ in "$ROOT"/*) die "IMAGE $IMAGE is inside ROOT $ROOT" ;; esac
case $WORK/ in "$ROOT"/*) die "work directory $WORK is inside ROOT $ROOT" ;; esac
case $ROOT/ in "$WORK"/*) die "ROOT $ROOT is inside the work directory $WORK" ;; esac
[ "$(id -u)" -eq 0 ] || die "run as root (devenv/run --root)"

OUT_DIR=${OUT_DIR:-$HERE/work}
OWNER=${OWNER:-$(stat -c %u:%g "$IMGDIR")}
STAGING=$WORK/staging
ESP_IMG=$WORK/esp.img
ROOT_IMG=$WORK/root.img
DEBUG_SHELL=${DEBUG_SHELL:-0}
# mtools refuses an image whose size is not a multiple of the track size
export MTOOLS_SKIP_CHECK=1

start=$SECONDS
root_bytes=$(du -sxb "$ROOT" | cut -f1)
python3 "$PLAN" check-size "$SIZE" "$root_bytes" || exit 2
kver=$(python3 "$PLAN" kernel-version "$ROOT") || exit 2

root_prepare "$WORK" 1
cleanup() {
    local rc=$?
    if [ "${KEEP_STAGING:-0}" != 1 ] && [ -d "$STAGING" ]; then
        root_prepare "$STAGING" 1 && rmdir "$STAGING"
    fi
    # a root run must not leave files that the uid 501 stages cannot replace
    # (staging itself keeps its own owners)
    if [ -d "$WORK" ]; then
        find "$WORK" -maxdepth 1 ! -name staging -exec chown -h "$OWNER" {} + || true
        [ ! -e "$IMAGE" ] || chown "$OWNER" "$IMAGE" || true
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# mtime (%T@) as well: a file rewritten in place at the same size changes it;
# reading a tree (cp -a) only changes atimes, which are left out.
manifest() { find "$1" -printf '%p\t%s\t%m\t%U:%G\t%y\t%l\t%T@\n' | LC_ALL=C sort; }
caps() { getcap -r "$1" 2>/dev/null | sed "s|^$1||" | LC_ALL=C sort; }

echo "make-image: $ROOT -> $IMAGE ($SIZE), kernel $kver, root $((root_bytes >> 20)) MiB"
manifest "$ROOT" > "$WORK/manifest.before"
caps "$ROOT" > "$WORK/caps.before"

# --- identifiers, generated up front and passed to the tools
ESP_PARTUUID=$(uuidgen)
ROOT_PARTUUID=$(uuidgen)
ROOT_UUID=$(uuidgen)
VFAT_ID=$(python3 "$PLAN" vfat-id "$(uuidgen)")
VFAT_FSTAB_ID=$(python3 "$PLAN" vfat-fstab-id "$VFAT_ID")
cat > "$WORK/image.env" <<ENV
KERNEL_VERSION=$kver
ESP_PARTUUID=$ESP_PARTUUID
ROOT_PARTUUID=$ROOT_PARTUUID
ROOT_UUID=$ROOT_UUID
VFAT_ID=$VFAT_ID
VFAT_FSTAB_ID=$VFAT_FSTAB_ID
DEBUG_SHELL=$DEBUG_SHELL
ENV

# --- 1/2 staging
echo "make-image: copying the root to staging"
mkdir -p "$STAGING"
cp -a "$ROOT"/. "$STAGING"/
# /build/root/dev/null is a regular file (conary lays down the rpm's empty
# payload); dracut redirects to and from /dev/null, so the staging tree gets
# real nodes.  The running system's devtmpfs covers them.
rm -f "$STAGING"/dev/null
mknod -m 666 "$STAGING"/dev/null c 1 3
mknod -m 666 "$STAGING"/dev/zero c 1 5
mknod -m 666 "$STAGING"/dev/urandom c 1 9
# the id baked at install time must not be shared by every VM
: > "$STAGING"/etc/machine-id
python3 "$PLAN" fstab "$ROOT_UUID" "$VFAT_FSTAB_ID" > "$STAGING"/etc/fstab
mkdir -p "$STAGING"/etc/cloud/cloud.cfg.d
python3 "$PLAN" datasource > "$STAGING"/etc/cloud/cloud.cfg.d/90-datasource.cfg
# cloud-init renders network config for networkd; the fallback .network file
# gives any Ethernet link DHCP when no cloud-init network config exists (QEMU)
python3 "$PLAN" cloud-network > "$STAGING"/etc/cloud/cloud.cfg.d/91-network.cfg
mkdir -p "$STAGING"/etc/systemd/network
python3 "$PLAN" network-fallback > "$STAGING"/etc/systemd/network/99-dhcp.network
# the package presets disable networkd (90-default.preset beats 90-systemd.preset)
chroot "$STAGING" systemctl enable systemd-networkd.service > "$WORK/enable-networkd.log" 2>&1 ||
    { cat "$WORK/enable-networkd.log" >&2; die "systemctl enable systemd-networkd failed"; }
# the boot check (US-008): a unit and its script, added here and not by an
# RPM, enabled by the wants link `systemctl enable` would make
mkdir -p "$STAGING"/usr/libexec "$STAGING"/etc/systemd/system/multi-user.target.wants
python3 "$PLAN" selftest-script > "$STAGING"/usr/libexec/bootstrap-selftest
chmod 755 "$STAGING"/usr/libexec/bootstrap-selftest
python3 "$PLAN" selftest-unit > "$STAGING"/usr/lib/systemd/system/bootstrap-selftest.service
ln -s /usr/lib/systemd/system/bootstrap-selftest.service \
    "$STAGING"/etc/systemd/system/multi-user.target.wants/bootstrap-selftest.service

# --- 3 initramfs
# The root's own dracut, in a chroot of staging: the same tools and version as
# the system that will boot.  /proc and /sys cannot be mounted here, so dracut
# warns and only the systemd-modules-load module cannot read modules-load.d
# (process substitution needs /proc/self/fd); nothing is needed from it to
# boot.  The container's dracut with --sysroot was tried and does not work
# (its zstd binary does not match its library).
echo "make-image: dracut $kver"
dracut_args=(--no-hostonly --kver "$kver" --add-drivers "virtio_net vfat" -f)
if ! chroot "$STAGING" dracut "${dracut_args[@]}" /tmp/initramfs.img > "$WORK/dracut.log" 2>&1; then
    tail -30 "$WORK/dracut.log" >&2
    echo "make-image: dracut failed, log $WORK/dracut.log" >&2
    exit 1
fi
mv "$STAGING"/tmp/initramfs.img "$WORK/initramfs.img"
# nothing of the build may stay in the image
find "$STAGING"/tmp "$STAGING"/var/tmp -mindepth 1 -maxdepth 1 -name 'dracut*' \
    -exec rm -rf -- {} +
left=$(find "$STAGING"/tmp "$STAGING"/var/tmp -mindepth 1)
[ -z "$left" ] || { echo "make-image: left over in staging:" >&2; echo "$left" >&2; exit 1; }
cp "$STAGING/lib/modules/$kver/vmlinuz" "$WORK/vmlinuz"
cp "$STAGING/usr/lib/systemd/boot/efi/systemd-bootaa64.efi" "$WORK/BOOTAA64.EFI"
entry_args=("$ROOT_PARTUUID")
[ "$DEBUG_SHELL" != 1 ] || entry_args+=(--debug-shell)
python3 "$PLAN" loader-entry "${entry_args[@]}" > "$WORK/conary-bootstrap.conf"
python3 "$PLAN" loader-conf > "$WORK/loader.conf"

# --- 4 partitions
rm -f "$IMAGE"
truncate -s "$SIZE" "$IMAGE"
python3 "$PLAN" sfdisk-script "$ESP_PARTUUID" "$ROOT_PARTUUID" > "$WORK/layout.sfdisk"
sfdisk --no-reread --no-tell-kernel -q "$IMAGE" < "$WORK/layout.sfdisk"
sfdisk --json "$IMAGE" > "$WORK/layout.json"
python3 "$PLAN" check-table "$ESP_PARTUUID" "$ROOT_PARTUUID" < "$WORK/layout.json"
read -r esp_start esp_size root_start root_size < <(python3 "$PLAN" geometry < "$WORK/layout.json")
[ $((esp_start % 2048)) -eq 0 ] && [ $((root_start % 2048)) -eq 0 ] || die "partitions are not MiB aligned"

echo "make-image: root filesystem ($((root_size / 2048)) MiB)"
truncate -s $((root_size * 512)) "$ROOT_IMG"
mkfs.ext4 -q -F -U "$ROOT_UUID" -L root -d "$STAGING" "$ROOT_IMG"

echo "make-image: ESP ($((esp_size / 2048)) MiB)"
rm -f "$ESP_IMG"
mkfs.vfat -F 32 -i "$VFAT_ID" -n ESP -C "$ESP_IMG" $((esp_size / 2)) > /dev/null
mmd -i "$ESP_IMG" ::/EFI ::/EFI/BOOT ::/loader ::/loader/entries
mcopy -i "$ESP_IMG" "$WORK/BOOTAA64.EFI" ::/EFI/BOOT/BOOTAA64.EFI
mcopy -i "$ESP_IMG" "$WORK/vmlinuz" ::/vmlinuz
mcopy -i "$ESP_IMG" "$WORK/initramfs.img" ::/initramfs.img
mcopy -i "$ESP_IMG" "$WORK/loader.conf" ::/loader/loader.conf
mcopy -i "$ESP_IMG" "$WORK/conary-bootstrap.conf" ::/loader/entries/conary-bootstrap.conf

dd if="$ESP_IMG" of="$IMAGE" bs=1M seek=$((esp_start / 2048)) conv=notrunc,sparse status=none
dd if="$ROOT_IMG" of="$IMAGE" bs=1M seek=$((root_start / 2048)) conv=notrunc,sparse status=none

# --- 5 checks: every one runs and prints; the exit status is 1 if any failed
CLOG=$WORK/checks.log
: > "$CLOG"
failed=0
check() {
    local label=$1 crc=0
    shift
    echo "--- $label" | tee -a "$CLOG"
    "$@" > "$WORK/check.step" 2>&1 || crc=$?
    tee -a "$CLOG" < "$WORK/check.step"
    if [ "$crc" -ne 0 ]; then
        echo "CHECK FAILED: $label (exit $crc)" | tee -a "$CLOG"
        failed=$((failed + 1))
    else
        echo "check ok: $label" | tee -a "$CLOG"
    fi
}
# a file of the built root.img (not of staging)
rootfile() { debugfs -R "cat $1" "$ROOT_IMG" 2> /dev/null; }

c1() {
    sfdisk --dump "$IMAGE" && sfdisk --json "$IMAGE" |
        python3 "$PLAN" check-table "$ESP_PARTUUID" "$ROOT_PARTUUID"
}
c2() { fsck.ext4 -fn "$ROOT_IMG"; }
c3() {
    local got ms
    got=$(dumpe2fs -h "$ROOT_IMG" 2> /dev/null | awk '/^Filesystem UUID:/ {print $3}')
    echo "root.img UUID $got"
    [ "$got" = "$ROOT_UUID" ] || { echo "UUID differs from $ROOT_UUID"; return 1; }
    mdir -/ -i "$ESP_IMG" ::
    ms=$(minfo -i "$ESP_IMG" ::)
    grep -i 'serial number' <<< "$ms"
    # minfo prints the id without the dash
    grep -qi "serial number: *$VFAT_ID" <<< "$ms" ||
        { echo "ESP volume id differs from $VFAT_ID ($VFAT_FSTAB_ID)"; return 1; }
    ms=$(mdir -/ -b -i "$ESP_IMG" ::)
    local f
    for f in ::/EFI/BOOT/BOOTAA64.EFI ::/vmlinuz ::/initramfs.img \
        ::/loader/loader.conf ::/loader/entries/conary-bootstrap.conf; do
        grep -qxF -- "$f" <<< "$ms" || { echo "ESP lacks $f"; return 1; }
    done
    echo "ESP holds BOOTAA64.EFI, vmlinuz, initramfs.img, loader.conf and the entry"
}
c4() {
    local p2
    mtype -i "$ESP_IMG" ::/loader/loader.conf
    mtype -i "$ESP_IMG" ::/loader/entries/conary-bootstrap.conf > "$WORK/entry.read"
    cat "$WORK/entry.read"
    p2=$(sfdisk --json "$IMAGE" | python3 "$PLAN" partuuid 2)
    echo "partition 2 PARTUUID in the image: $p2"
    python3 "$PLAN" check-entry "$p2" < "$WORK/entry.read"
}
c5() {
    rootfile /etc/fstab | tee "$WORK/fstab.read" &&
        cmp "$WORK/fstab.read" <(python3 "$PLAN" fstab "$ROOT_UUID" "$VFAT_FSTAB_ID") &&
        rootfile /etc/cloud/cloud.cfg.d/90-datasource.cfg | tee "$WORK/ds.read" &&
        grep -qx 'datasource_list: \[ NoCloud, None \]' "$WORK/ds.read" &&
        [ "$(rootfile /etc/machine-id | wc -c)" -eq 0 ] && echo "machine-id is empty" &&
        [ "$(debugfs -R 'stat /dev/null' "$ROOT_IMG" 2> /dev/null | grep -c 'Type: character special')" -eq 1 ] &&
        echo "/dev/null is a character device"
}
c6() {
    local ls=$WORK/lsinitrd.txt b
    # the container's lsinitrd cannot read it (zstd), the root's can
    cp "$WORK/initramfs.img" "$STAGING/tmp/i.img"
    chroot "$STAGING" lsinitrd /tmp/i.img > "$ls" 2>&1 || { rm -f "$STAGING/tmp/i.img"; cat "$ls"; return 1; }
    rm -f "$STAGING/tmp/i.img"
    ls -l "$WORK/initramfs.img"
    grep -E '^(Image|Arguments):' "$ls"
    echo "$(grep -c . "$ls") lines; modules in the initramfs:"
    grep -E '/(virtio_net|vfat|fat)\.ko' "$ls" || { echo "virtio_net or vfat missing"; return 1; }
    for b in virtio_blk virtio_pci ext4; do
        grep -qE "(^|/)$b\.ko\$" "$STAGING/lib/modules/$kver/modules.builtin" ||
            { echo "$b is not built into the kernel"; return 1; }
        echo "$b: built into the kernel (modules.builtin)"
    done
}
c7() {
    local keys
    echo "ssh in the built filesystem:"
    debugfs -R 'ls -l /etc/ssh' "$ROOT_IMG" 2> /dev/null | awk '{print $NF}' | tr '\n' ' '
    echo
    if grep -q ssh_host_ <<< "$(debugfs -R 'ls /etc/ssh' "$ROOT_IMG" 2> /dev/null)"; then
        echo "ssh host keys are in the image"; return 1
    fi
    keys=$(find "$STAGING" \( -name authorized_keys -o -name 'ssh_host_*' -o -name 'id_rsa*' \
        -o -name 'id_ed25519*' -o -name 'id_ecdsa*' -o -path "$STAGING/root/.ssh" \
        -o -path "$STAGING/var/lib/cloud/instance*" \) 2> /dev/null)
    if [ -n "$keys" ]; then echo "credentials found:"; echo "$keys"; return 1; fi
    if grep -rIl -e 'PRIVATE KEY' "$STAGING/etc" "$STAGING/root" "$STAGING/home" 2> /dev/null; then
        echo "private keys found"; return 1
    fi
    rootfile /etc/shadow | grep '^root:' | sed 's/^\(root:[^:]\{0,14\}\).*/\1.../'
    grep -q '^root:[!*]' <<< "$(rootfile /etc/shadow)" || { echo "root has a password hash"; return 1; }
    echo "no ssh host keys, no authorized_keys, no private keys, root locked"
}
c8() {
    cmp -i "0:$((esp_start * 512))" -n $((esp_size * 512)) "$ESP_IMG" "$IMAGE" &&
        cmp -i "0:$((root_start * 512))" -n $((root_size * 512)) "$ROOT_IMG" "$IMAGE" &&
        echo "both partitions in the image are identical to the built filesystems" &&
        fsck.ext4 -fn "$IMAGE?offset=$((root_start * 512))" 2>&1 | tail -3
}
c9() {
    manifest "$ROOT" > "$WORK/manifest.after"
    caps "$ROOT" > "$WORK/caps.after"
    cmp -s "$WORK/caps.before" "$WORK/caps.after" ||
        { echo "file capabilities in ROOT changed during the build"; return 1; }
    [ "$(caps "$STAGING" | sha256sum)" = "$(sha256sum < "$WORK/caps.before")" ] ||
        { echo "file capabilities differ between ROOT and staging"; return 1; }
    echo "file capabilities: $(wc -l < "$WORK/caps.before") in ROOT, same in staging"
    sha256sum "$WORK/manifest.before" "$WORK/manifest.after"
    python3 "$PLAN" manifest-diff "$WORK/manifest.before" "$WORK/manifest.after" &&
        echo "$ROOT unchanged: $(wc -l < "$WORK/manifest.before") paths, same size, mode, owner, type, link, mtime"
}
c10() {
    local p mode bad=0
    # same LABEL PATH PLAN-COMMAND: the file read back from root.img is what the plan renders
    same() {
        if cmp <(rootfile "$2") <(python3 "$PLAN" "$3"); then
            echo "$2 is the $3 text"
        else
            echo "$2 read back from root.img differs from '$3'"
            bad=1
        fi
    }
    same unit /usr/lib/systemd/system/bootstrap-selftest.service selftest-unit
    same script /usr/libexec/bootstrap-selftest selftest-script
    same net /etc/systemd/network/99-dhcp.network network-fallback
    same cloud /etc/cloud/cloud.cfg.d/91-network.cfg cloud-network
    rootfile /usr/libexec/bootstrap-selftest > "$WORK/script.read"
    rootfile /usr/lib/systemd/system/bootstrap-selftest.service > "$WORK/unit.read"
    cat "$WORK/unit.read"
    mode=$(debugfs -R 'stat /usr/libexec/bootstrap-selftest' "$ROOT_IMG" 2> /dev/null |
        sed -n 's/.*Mode: *\([0-7]*\).*/\1/p')
    [ "$mode" = 0755 ] || { echo "bootstrap-selftest mode is '$mode'"; bad=1; }
    p=$(debugfs -R 'stat /etc/systemd/system/multi-user.target.wants/bootstrap-selftest.service' \
        "$ROOT_IMG" 2> /dev/null | sed -n 's/^Fast link dest: "\(.*\)"$/\1/p')
    [ "$p" = /usr/lib/systemd/system/bootstrap-selftest.service ] ||
        { echo "wants link points to '$p'"; bad=1; }
    # systemd echoes the Description on the console: it must not look like the result
    if grep -qi '^Description=.*selftest' "$WORK/unit.read"; then
        echo "the unit Description contains the result prefix"
        bad=1
    fi
    # one result prefix in the script: the variable every line uses
    [ "$(grep -c 'BOOTSTRAP-SELFTEST' "$WORK/script.read")" -eq 1 ] ||
        { echo "the script holds the result prefix more than once"; bad=1; }
    # networkd must start at boot: its wants link (any of the usual places)
    p=$(debugfs -R 'ls -p /etc/systemd/system/multi-user.target.wants' "$ROOT_IMG" 2> /dev/null)
    if ! grep -q 'systemd-networkd.service' <<< "$p"; then
        echo "systemd-networkd.service is not enabled in /etc/systemd/system/multi-user.target.wants"
        bad=1
    fi
    [ "$bad" -eq 0 ] && echo "boot check and networking files are in root.img"
    return "$bad"
}

check "1 partition table: GUIDs, 512 MiB ESP, root to the end" c1
check "2 fsck.ext4 -fn on the root filesystem" c2
check "3 UUID, ESP contents and volume id" c3
check "4 loader entry matches the root PARTUUID" c4
check "5 fstab, datasource, machine-id, /dev/null read from root.img" c5
check "6 initramfs: modules and built-ins" c6
check "7 no credentials in the image" c7
check "8 the image holds the built partitions; fsck of the image" c8
check "9 ROOT unchanged" c9
check "10 boot check unit, script, networking read from root.img" c10
rm -f "$WORK/check.step"

if [ "$failed" -ne 0 ]; then
    echo "make-image: $failed check(s) FAILED, log $CLOG" >&2
    exit 1
fi

# --- 6 hand the image to the host
mkdir -p "$OUT_DIR"
cp --sparse=always "$IMAGE" "$OUT_DIR/image.raw.tmp"
cp "$WORK/image.env" "$OUT_DIR/image.env.tmp"
chown "$OWNER" "$OUT_DIR/image.raw.tmp" "$OUT_DIR/image.env.tmp"
mv -f "$OUT_DIR/image.raw.tmp" "$OUT_DIR/image.raw"
mv -f "$OUT_DIR/image.env.tmp" "$OUT_DIR/image.env"

echo "make-image: done in $((SECONDS - start))s"
for f in "$IMAGE" "$OUT_DIR/image.raw"; do
    echo "make-image: $f apparent $(du -h --apparent-size "$f" | cut -f1), allocated $(du -h "$f" | cut -f1)"
done
echo "make-image: initramfs $(du -h "$WORK/initramfs.img" | cut -f1), ids in $OUT_DIR/image.env"
