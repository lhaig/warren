#!/usr/bin/env python3
"""The pure parts of make-image.sh (task 4.9): layout, rendering, checks.

  image_plan.py kernel-version ROOT       -> the one kernel in ROOT/lib/modules
  image_plan.py vfat-id UUID              -> 8 hex digits for mkfs.vfat -i
  image_plan.py vfat-fstab-id VFATID      -> XXXX-XXXX for fstab
  image_plan.py sfdisk-script ESP_UUID ROOT_UUID
  image_plan.py fstab ROOT_UUID VFAT_FSTAB_ID
  image_plan.py loader-conf
  image_plan.py loader-entry ROOT_PARTUUID [--debug-shell]
  image_plan.py datasource
  image_plan.py selftest-unit | selftest-script | network-fallback | cloud-network
  image_plan.py check-table ESP_UUID ROOT_UUID < sfdisk-json
  image_plan.py partuuid N < sfdisk-json  -> PARTUUID of partition N (1 based)
  image_plan.py geometry < sfdisk-json    -> ESP_START ESP_SIZE ROOT_START ROOT_SIZE
  image_plan.py check-entry ROOT_PARTUUID < loader-entry
  image_plan.py manifest-diff BEFORE AFTER
  image_plan.py check-size SIZE ROOT_BYTES

Sizes in sectors of 512 bytes, like sfdisk.  Failures are PlanError: the CLI
prints the message on stderr and exits 1; a usage error exits 2.
"""
import collections
import json
import os
import re
import sys

ESP_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
ROOT_TYPE = "B921B045-1DF0-41C3-AF44-4C6F280D3FAE"
SECTOR = 512
MIB = 2048  # sectors
ESP_MIB = 512
ENTRY_NAME = "conary-bootstrap"
RESULT_PREFIX = "BOOTSTRAP-SELFTEST"
SELFTEST_SCRIPT = "/usr/libexec/bootstrap-selftest"
SELFTEST_UNIT = "/usr/lib/systemd/system/bootstrap-selftest.service"
SELFTEST_WANTS = "/etc/systemd/system/multi-user.target.wants/bootstrap-selftest.service"
NETWORK_FALLBACK = "/etc/systemd/network/99-dhcp.network"
CLOUD_NETWORK_CFG = "/etc/cloud/cloud.cfg.d/91-network.cfg"
POWEROFF_CREDENTIAL = "bootstrap.selftest.poweroff"
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                     r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class PlanError(Exception):
    pass


def _uuid(value):
    if not UUID_RE.match(value):
        raise PlanError("not a UUID: %r" % value)
    return value


def kernel_version(entries):
    """entries: (directory name, has vmlinuz) of /lib/modules; exactly one."""
    found = sorted(name for name, has in entries if has)
    if not found:
        raise PlanError("no kernel: no /lib/modules/<kver>/vmlinuz in the root")
    if len(found) > 1:
        raise PlanError("several kernels: %s" % ", ".join(found))
    return found[0]


def vfat_id(uuid):
    """The 8 hex digits mkfs.vfat -i takes, from the first group of a UUID."""
    return _uuid(uuid)[:8].lower()


def vfat_fstab_id(vid):
    """The volume id as fstab and blkid print it: XXXX-XXXX, upper case."""
    if not re.match(r"^[0-9a-fA-F]{8}$", vid):
        raise PlanError("not a vfat volume id: %r" % vid)
    vid = vid.upper()
    return vid[:4] + "-" + vid[4:]


def sfdisk_script(esp_uuid, root_uuid):
    """GPT: 512 MiB ESP at 1 MiB, then the root partition to the last LBA."""
    return "\n".join([
        "label: gpt",
        "unit: sectors",
        "",
        "start=1MiB, size=%dMiB, type=%s, uuid=%s, name=ESP"
        % (ESP_MIB, ESP_TYPE, _uuid(esp_uuid)),
        "start=%dMiB, type=%s, uuid=%s, name=root"
        % (1 + ESP_MIB, ROOT_TYPE, _uuid(root_uuid)),
        ""])


def fstab(root_uuid, esp_fstab_id):
    # passno 0 for /boot: fsck.vfat is not in the image; nofail so a damaged
    # ESP never keeps the machine from booting
    return ("# written by make-image.sh\n"
            "UUID=%s / ext4 defaults 0 1\n"
            "UUID=%s /boot vfat umask=0077,nofail 0 0\n"
            % (root_uuid, esp_fstab_id))


def loader_conf():
    return "default %s.conf\ntimeout 0\n" % ENTRY_NAME


def loader_entry(root_partuuid, debug_shell=False):
    opts = ["root=PARTUUID=" + _uuid(root_partuuid), "rootfstype=ext4", "rw",
            # the last console= that registers is /dev/console: ttyAMA0 under
            # QEMU virt, hvc0 under vz (no PL011; Lima's serial log is hvc0)
            "console=hvc0", "console=ttyAMA0", "selinux=0",
            # systemd-firstboot would prompt on the serial console
            "systemd.firstboot=off"]
    if debug_shell:
        opts.append("systemd.debug_shell=ttyAMA0")
    return ("title Conary bootstrap\nlinux /vmlinuz\ninitrd /initramfs.img\n"
            "options %s\n" % " ".join(opts))


def datasource_cfg():
    return "datasource_list: [ NoCloud, None ]\n"


def selftest_unit():
    """The boot check, run once per boot after multi-user.target.

    The Description must not contain the result prefix: systemd echoes it in
    its "Starting ..." and "Finished ..." console lines.  No Before= or
    Requires= and no wait for the system to settle: the unit is part of the
    boot transaction, a wait would deadlock.  ImportCredential makes the
    SMBIOS type 11 credential of the QEMU runner visible to the script.
    """
    return ("[Unit]\n"
            "Description=Boot check of the conary bootstrap image\n"
            "After=multi-user.target cloud-final.service\n"
            "\n"
            "[Service]\n"
            "Type=oneshot\n"
            "RemainAfterExit=yes\n"
            "ImportCredential=bootstrap.selftest.*\n"
            "ExecStart=%s\n"
            "StandardOutput=journal\n"
            "StandardError=journal\n"
            "\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n" % SELFTEST_SCRIPT)


def selftest_script():
    """Exactly one RESULT_PREFIX line on /dev/console and in the journal."""
    return """#!/bin/bash
# Written by make-image.sh.  Counts the troves of `conary query`, prints one
# result line to /dev/console (serial log of both runners) and to stdout (the
# journal), then powers off when the QEMU runner passed the credential.
# The credential only triggers poweroff: it is tested for presence, its value
# is never read or executed.
set -u
PREFIX=%(p)s

say() {
    printf '%%s\n' "$1" > /dev/console
    printf '%%s\n' "$1"
}

failed=$(systemctl --failed --no-legend --plain 2> /dev/null | awk '{print $1}' | paste -sd, -)
say "bootstrap-selftest: failed units: ${failed:-none}"

rc=0
# stdout only: warnings on stderr go to the journal, not into the count
out=$(conary query) || rc=$?
if [ "$rc" -ne 0 ]; then
    say "$PREFIX FAIL conary query exited $rc"
else
    count=$(grep -c . <<< "$out") || count=0
    if [ "$count" -eq 0 ]; then
        say "$PREFIX FAIL conary query listed no troves"
    else
        say "$PREFIX OK troves=$count"
    fi
fi

for dir in "${CREDENTIALS_DIRECTORY:-}" /run/credentials/@system; do
    if [ -n "$dir" ] && [ -e "$dir/%(c)s" ]; then
        systemctl poweroff --no-block
        break
    fi
done
exit 0
""" % {"p": RESULT_PREFIX, "c": POWEROFF_CREDENTIAL}


def network_fallback():
    """Lowest priority DHCP on any Ethernet link (QEMU; Lima renames to eth0)."""
    return ("# written by make-image.sh; a later, more specific file wins\n"
            "[Match]\n"
            "Type=ether\n"
            "\n"
            "[Network]\n"
            "DHCP=yes\n")


def cloud_network_cfg():
    """cloud-init must render network config for networkd, not sysconfig."""
    return ("system_info:\n"
            "  network:\n"
            "    renderers: [ 'networkd' ]\n")


Result = collections.namedtuple(
    "Result", "problems esp_start esp_size root_start root_size")


def check_table(text, esp_uuid, root_uuid):
    """Check `sfdisk --json` output against the layout; returns a Result."""
    try:
        t = json.loads(text)["partitiontable"]
        parts = t["partitions"]
        last = int(t["lastlba"])
    except (ValueError, KeyError, TypeError) as e:
        raise PlanError("unreadable sfdisk json: %s" % e)
    problems = []
    if t.get("label") != "gpt":
        problems.append("label is %r, not gpt" % t.get("label"))
    if len(parts) != 2:
        problems.append("%d partitions, want 2 partitions" % len(parts))
        return Result(problems, 0, 0, 0, 0)
    p1, p2 = parts
    for n, p, typ, uuid in ((1, p1, ESP_TYPE, esp_uuid),
                            (2, p2, ROOT_TYPE, root_uuid)):
        if p.get("type", "").upper() != typ:
            problems.append("partition %d type is %s, want %s"
                            % (n, p.get("type"), typ))
        if p.get("uuid", "").lower() != uuid.lower():
            problems.append("partition %d PARTUUID is %s, want %s"
                            % (n, p.get("uuid"), uuid))
        if p["start"] % MIB:
            problems.append("partition %d start %d is not on a MiB"
                            % (n, p["start"]))
    if p1["size"] != ESP_MIB * MIB:
        problems.append("partition 1 is %d sectors, want 512 MiB (%d)"
                        % (p1["size"], ESP_MIB * MIB))
    if p1["start"] + p1["size"] > p2["start"]:
        problems.append("partitions overlap")
    # sfdisk rounds the end of a partition without a size down to a MiB, so
    # up to 1 MiB - 1 sector is left before the backup GPT
    end = p2["start"] + p2["size"]
    if not 0 <= last + 1 - end < MIB:
        problems.append("partition 2 does not take the rest of the disk: "
                        "ends at %d, last LBA %d"
                        % (p2["start"] + p2["size"] - 1, last))
    return Result(problems, p1["start"], p1["size"], p2["start"], p2["size"])


def partuuid(text, n):
    try:
        return json.loads(text)["partitiontable"]["partitions"][n - 1]["uuid"].lower()
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise PlanError("no partition %d in the sfdisk json: %s" % (n, e))


def entry_partuuid(entry):
    m = re.search(r"(?:^|\s)root=PARTUUID=(\S+)", entry)
    if not m:
        raise PlanError("loader entry has no root=PARTUUID=")
    return m.group(1)


def check_entry(entry, root_partuuid):
    got = entry_partuuid(entry)
    problems = []
    if got.lower() != root_partuuid.lower():
        problems.append("loader entry root=PARTUUID=%s, partition 2 is %s"
                        % (got, root_partuuid))
    words = entry.split()
    for need in ("console=hvc0", "console=ttyAMA0", "selinux=0"):
        if need not in words:
            problems.append("loader entry lacks " + need)
    if ("console=hvc0" in words and "console=ttyAMA0" in words
            and words.index("console=hvc0") > words.index("console=ttyAMA0")):
        problems.append("loader entry: console=hvc0 must come before console=ttyAMA0")
    return problems


def _manifest(text):
    out = {}
    for line in text.splitlines():
        if line:
            path, rest = line.split("\t", 1)
            out[path] = rest
    return out


def manifest_diff(before, after):
    """Differences of two `find -printf '%p\\t%s\\t%m\\t%U:%G\\t%y\\t%l\\n'`."""
    a, b = _manifest(before), _manifest(after)
    out = ["removed: " + p for p in sorted(set(a) - set(b))]
    out += ["added: " + p for p in sorted(set(b) - set(a))]
    out += ["changed: %s: %r -> %r" % (p, a[p], b[p])
            for p in sorted(set(a) & set(b)) if a[p] != b[p]]
    return out


def size_bytes(size):
    m = re.match(r"^([0-9]+)([MG])$", size)
    if not m or int(m.group(1)) == 0:
        raise PlanError("bad SIZE %r: use <n>M or <n>G, e.g. 6G" % size)
    return int(m.group(1)) << (20 if m.group(2) == "M" else 30)


def check_size(total, root_bytes):
    """Room for 1 MiB + the ESP + the root fs with 25% and 256 MiB headroom."""
    need = ((1 + ESP_MIB) << 20) + root_bytes + root_bytes // 4 + (256 << 20)
    if total < need:
        raise PlanError("SIZE too small: %d MiB, need at least %d MiB"
                        % (total >> 20, -(-need >> 20)))


def _read(path):
    with open(path) as f:
        return f.read()


def main(argv):
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    cmd, a = argv[0], argv[1:]
    try:
        if cmd == "kernel-version" and len(a) == 1:
            d = os.path.join(a[0], "lib", "modules")
            entries = [(n, os.path.isfile(os.path.join(d, n, "vmlinuz")))
                       for n in sorted(os.listdir(d))] if os.path.isdir(d) else []
            print(kernel_version(entries))
        elif cmd == "vfat-id" and len(a) == 1:
            print(vfat_id(a[0]))
        elif cmd == "vfat-fstab-id" and len(a) == 1:
            print(vfat_fstab_id(a[0]))
        elif cmd == "sfdisk-script" and len(a) == 2:
            sys.stdout.write(sfdisk_script(*a))
        elif cmd == "fstab" and len(a) == 2:
            sys.stdout.write(fstab(*a))
        elif cmd == "loader-conf" and not a:
            sys.stdout.write(loader_conf())
        elif cmd == "loader-entry" and a[:1] and a[1:] in ([], ["--debug-shell"]):
            sys.stdout.write(loader_entry(a[0], bool(a[1:])))
        elif cmd == "datasource" and not a:
            sys.stdout.write(datasource_cfg())
        elif cmd in ("selftest-unit", "selftest-script", "network-fallback",
                     "cloud-network") and not a:
            sys.stdout.write({"selftest-unit": selftest_unit,
                              "selftest-script": selftest_script,
                              "network-fallback": network_fallback,
                              "cloud-network": cloud_network_cfg}[cmd]())
        elif cmd == "check-table" and len(a) == 2:
            r = check_table(sys.stdin.read(), *a)
            for p in r.problems:
                sys.stderr.write("check-table: %s\n" % p)
            if r.problems:
                return 1
            print("partition table ok: ESP %d sectors at %d, root %d sectors at %d"
                  % (r.esp_size, r.esp_start, r.root_size, r.root_start))
        elif cmd == "geometry" and not a:
            r = check_table(sys.stdin.read(), "", "")
            if not r.root_size:
                raise PlanError("no root partition: " + "; ".join(r.problems))
            print("%d %d %d %d" % (r.esp_start, r.esp_size, r.root_start,
                                   r.root_size))
        elif cmd == "partuuid" and len(a) == 1:
            print(partuuid(sys.stdin.read(), int(a[0])))
        elif cmd == "check-entry" and len(a) == 1:
            problems = check_entry(sys.stdin.read(), a[0])
            for p in problems:
                sys.stderr.write("check-entry: %s\n" % p)
            return 1 if problems else 0
        elif cmd == "manifest-diff" and len(a) == 2:
            diff = manifest_diff(_read(a[0]), _read(a[1]))
            for line in diff[:50]:
                print(line)
            if len(diff) > 50:
                print("... and %d more" % (len(diff) - 50))
            return 1 if diff else 0
        elif cmd == "check-size" and len(a) == 2:
            check_size(size_bytes(a[0]), int(a[1]))
        elif cmd == "size-bytes" and len(a) == 1:
            print(size_bytes(a[0]))
        else:
            sys.stderr.write(__doc__)
            return 2
    except PlanError as e:
        sys.stderr.write("image_plan: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
