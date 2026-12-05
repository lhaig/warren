"""image_plan.py: the pure parts of make-image.sh (task 4.9)."""
import json
import subprocess
import sys

import pytest

import image_plan as ip

ESP_U = "11111111-2222-4333-8444-555555555555"
ROOT_U = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
MIB = 2048  # sectors


def table(p1=None, p2=None, label="gpt", last=12582878, extra=()):
    """An `sfdisk --json` document for a 6 GiB disk."""
    parts = [
        dict(node="i1", start=2048, size=512 * MIB, type=ip.ESP_TYPE,
             uuid=ESP_U.upper()),
        dict(node="i2", start=2048 + 512 * MIB,
             size=last + 1 - (2048 + 512 * MIB), type=ip.ROOT_TYPE,
             uuid=ROOT_U.upper()),
    ]
    parts[0].update(p1 or {})
    parts[1].update(p2 or {})
    parts.extend(extra)
    return json.dumps({"partitiontable": {
        "label": label, "unit": "sectors", "firstlba": 2048, "lastlba": last,
        "sectorsize": 512, "partitions": parts}})


def check(text, esp=ESP_U, root=ROOT_U):
    return ip.check_table(text, esp, root)


def test_guid_constants():
    assert ip.ESP_TYPE == "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
    assert ip.ROOT_TYPE == "B921B045-1DF0-41C3-AF44-4C6F280D3FAE"


@pytest.mark.parametrize("entries,want", [
    ([("7.3.6-300.fc45.aarch64", True)], "7.3.6-300.fc45.aarch64"),
    ([("a", False), ("7.3.6", True)], "7.3.6"),
])
def test_kernel_version(entries, want):
    assert ip.kernel_version(entries) == want


@pytest.mark.parametrize("entries,text", [
    ([], "no kernel"),
    ([("a", False)], "no kernel"),
    ([("a", True), ("b", True)], "several kernels"),
])
def test_kernel_version_refuses(entries, text):
    with pytest.raises(ip.PlanError, match=text):
        ip.kernel_version(entries)


@pytest.mark.parametrize("uuid,vid,fstab", [
    ("12345678-0000-4000-8000-000000000000", "12345678", "1234-5678"),
    ("abcdef01-0000-4000-8000-000000000000", "abcdef01", "ABCD-EF01"),
])
def test_vfat_id(uuid, vid, fstab):
    assert ip.vfat_id(uuid) == vid
    assert ip.vfat_fstab_id(vid) == fstab


@pytest.mark.parametrize("bad", ["", "xyz", "1234567", "123456789", "1234-5678"])
def test_vfat_fstab_id_rejects(bad):
    with pytest.raises(ip.PlanError):
        ip.vfat_fstab_id(bad)


@pytest.mark.parametrize("bad", ["", "not-a-uuid", "1234", "zzzzzzzz-0000-4000-8000-000000000000"])
def test_uuid_rejected(bad):
    with pytest.raises(ip.PlanError):
        ip.vfat_id(bad)


def test_sfdisk_script():
    s = ip.sfdisk_script(ESP_U, ROOT_U)
    lines = s.splitlines()
    assert lines[0] == "label: gpt"
    assert "start=1MiB, size=512MiB, type=%s, uuid=%s" % (ip.ESP_TYPE, ESP_U) + ", name=ESP" in lines
    # the last partition takes the rest: no size
    assert "start=513MiB, type=%s, uuid=%s" % (ip.ROOT_TYPE, ROOT_U) + ", name=root" in lines


def test_fstab():
    f = ip.fstab("rrrr", "1234-5678")
    rows = [l.split() for l in f.splitlines() if l and not l.startswith("#")]
    assert rows[0] == ["UUID=rrrr", "/", "ext4", "defaults", "0", "1"]
    boot = rows[1]
    assert boot[:3] == ["UUID=1234-5678", "/boot", "vfat"]
    assert boot[-2:] == ["0", "0"]  # no fsck.vfat in the image
    assert "nofail" in boot[3]


def test_loader_conf():
    c = ip.loader_conf()
    assert "default conary-bootstrap.conf" in c.splitlines()
    assert "timeout 0" in c.splitlines()


def test_loader_entry():
    e = ip.loader_entry(ROOT_U)
    lines = e.splitlines()
    assert "linux /vmlinuz" in lines
    assert "initrd /initramfs.img" in lines
    opts = [l for l in lines if l.startswith("options ")][0].split()[1:]
    for want in ("root=PARTUUID=" + ROOT_U, "rootfstype=ext4", "rw",
                 "console=ttyAMA0", "selinux=0", "systemd.firstboot=off"):
        assert want in opts
    assert not any("debug_shell" in o for o in opts)


def test_loader_entry_debug_shell_is_opt_in():
    e = ip.loader_entry(ROOT_U, debug_shell=True)
    assert "systemd.debug_shell=ttyAMA0" in e.split()


def test_datasource():
    assert "datasource_list: [ NoCloud, None ]" in ip.datasource_cfg().splitlines()


def test_check_table_ok():
    r = check(table())
    assert r.problems == []
    assert (r.esp_start, r.esp_size) == (2048, 512 * MIB)
    assert r.root_start == 2048 + 512 * MIB


@pytest.mark.parametrize("name,text,problem", [
    ("esp 511 MiB", table(p1={"size": 511 * MIB}), "512 MiB"),
    ("esp wrong type", table(p1={"type": ip.ROOT_TYPE}), "partition 1 type"),
    ("root wrong type", table(p2={"type": ip.ESP_TYPE}), "partition 2 type"),
    ("root wrong uuid", table(p2={"uuid": ESP_U}), "partition 2 PARTUUID"),
    ("esp wrong uuid", table(p1={"uuid": ROOT_U}), "partition 1 PARTUUID"),
    ("mbr", table(label="dos"), "gpt"),
    ("third partition", table(extra=[dict(node="i3", start=1, size=1,
                                          type=ip.ESP_TYPE, uuid=ESP_U)]),
     "2 partitions"),
    ("root stops short", table(p2={"size": 1000 * MIB}), "rest of the disk"),
    ("root overruns", table(p2={"size": 7000 * MIB}), "rest of the disk"),
    ("unaligned root", table(p2={"start": 2048 + 512 * MIB + 1,
                                 "size": 8000000}), "MiB"),
])
def test_check_table_problems(name, text, problem):
    r = check(text)
    assert any(problem in p for p in r.problems), (name, r.problems)


def test_check_table_root_may_stop_a_sub_mib_before_the_end():
    # what sfdisk produces for a 6 GiB file: 2016 sectors are left over
    assert check(table(p2={"size": 12582879 - 2016 - 2048 - 512 * MIB})).problems == []
    assert check(table(p2={"size": 12582879 - 2048 - 2048 - 512 * MIB})).problems


def test_check_table_uuid_case_insensitive():
    assert check(table(), esp=ESP_U.upper(), root=ROOT_U.upper()).problems == []


def test_check_entry_matches_root():
    ok = ip.loader_entry(ROOT_U)
    assert ip.entry_partuuid(ok) == ROOT_U
    assert ip.check_entry(ok, ROOT_U.upper()) == []
    other = ip.loader_entry(ESP_U)
    assert ip.check_entry(other, ROOT_U)


def test_entry_partuuid_missing():
    with pytest.raises(ip.PlanError):
        ip.entry_partuuid("title x\nlinux /vmlinuz\n")


MAN_A = "/a\t10\t644\t0:0\tf\t\n/b\t4096\t755\t0:0\td\t\n/c\t7\t777\t0:0\tl\t/a\n"


def test_manifest_diff_identical():
    assert ip.manifest_diff(MAN_A, MAN_A) == []


@pytest.mark.parametrize("after,text", [
    (MAN_A.replace("\t10\t", "\t11\t"), "changed"),
    (MAN_A.replace("644", "600"), "changed"),
    (MAN_A.replace("0:0\tf", "1:0\tf"), "changed"),
    (MAN_A.replace("\t/a", "\t/b"), "changed"),
    (MAN_A + "/d\t1\t644\t0:0\tf\t\n", "added"),
    ("\n".join(MAN_A.splitlines()[:2]) + "\n", "removed"),
])
def test_manifest_diff_spots(after, text):
    d = ip.manifest_diff(MAN_A, after)
    assert len(d) == 1 and text in d[0], d


def test_manifest_order_does_not_matter():
    assert ip.manifest_diff(MAN_A, "".join(reversed(MAN_A.splitlines(True)))) == []


@pytest.mark.parametrize("size,want", [
    ("6G", 6 << 30), ("512M", 512 << 20), ("10G", 10 << 30)])
def test_size_bytes(size, want):
    assert ip.size_bytes(size) == want


@pytest.mark.parametrize("bad", ["", "6", "6g", "6GB", "-6G", "0G", "1.5G", "G"])
def test_size_bytes_rejects(bad):
    with pytest.raises(ip.PlanError):
        ip.size_bytes(bad)


def test_check_size_needs_room():
    root = 700 << 20
    ip.check_size(6 << 30, root)
    with pytest.raises(ip.PlanError, match="too small"):
        ip.check_size(1 << 30, root)
    with pytest.raises(ip.PlanError, match="too small"):
        ip.check_size(512 << 20, 0)


def run_cli(*args, stdin=""):
    return subprocess.run([sys.executable, ip.__file__, *args], input=stdin,
                          capture_output=True, text=True)


def test_cli_kernel_version(tmp_path):
    d = tmp_path / "lib" / "modules" / "1.2.3"
    d.mkdir(parents=True)
    (d / "vmlinuz").write_text("x")
    (tmp_path / "lib" / "modules" / "other").mkdir()
    r = run_cli("kernel-version", str(tmp_path))
    assert (r.returncode, r.stdout) == (0, "1.2.3\n")
    (tmp_path / "lib" / "modules" / "other" / "vmlinuz").write_text("x")
    r = run_cli("kernel-version", str(tmp_path))
    assert r.returncode == 1 and "several kernels" in r.stderr


def test_cli_vfat_ids():
    assert run_cli("vfat-id", "abcdef01-0000-4000-8000-000000000000").stdout == "abcdef01\n"
    assert run_cli("vfat-fstab-id", "abcdef01").stdout == "ABCD-EF01\n"


def test_cli_check_table_and_geometry():
    r = run_cli("check-table", ESP_U, ROOT_U, stdin=table())
    assert r.returncode == 0, r.stderr
    assert run_cli("geometry", stdin=table()).stdout == \
        "%d %d %d %d\n" % (2048, 512 * MIB, 2048 + 512 * MIB, 12582879 - 2048 - 512 * MIB)
    r = run_cli("check-table", ESP_U, ROOT_U, stdin=table(p2={"uuid": ESP_U}))
    assert r.returncode == 1 and "PARTUUID" in r.stderr


def test_partuuid():
    assert ip.partuuid(table(), 1) == ESP_U
    assert ip.partuuid(table(), 2) == ROOT_U
    with pytest.raises(ip.PlanError):
        ip.partuuid(table(), 3)
    assert run_cli("partuuid", "2", stdin=table()).stdout == ROOT_U + "\n"


def test_cli_manifest_diff(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(MAN_A)
    b.write_text(MAN_A)
    assert run_cli("manifest-diff", str(a), str(b)).returncode == 0
    b.write_text(MAN_A.replace("\t10\t", "\t11\t"))
    r = run_cli("manifest-diff", str(a), str(b))
    assert r.returncode == 1 and "changed" in r.stdout


def test_cli_render_commands():
    assert run_cli("fstab", "r", "1234-5678").stdout == ip.fstab("r", "1234-5678")
    assert run_cli("loader-entry", ROOT_U).stdout == ip.loader_entry(ROOT_U)
    assert "debug_shell" in run_cli("loader-entry", ROOT_U, "--debug-shell").stdout
    assert run_cli("sfdisk-script", ESP_U, ROOT_U).stdout == ip.sfdisk_script(ESP_U, ROOT_U)
    assert run_cli("loader-conf").stdout == ip.loader_conf()
    assert run_cli("datasource").stdout == ip.datasource_cfg()
    assert run_cli("nonsense").returncode == 2


def test_check_table_overlap():
    # p1 grows into p2; a 512 MiB size check alone would not see it
    r = check(table(p2={"start": 2048 + 256 * MIB}))
    assert any("overlap" in p for p in r.problems), r.problems


@pytest.mark.parametrize("drop", ["console=ttyAMA0", "selinux=0"])
def test_check_entry_requires_console_and_selinux(drop):
    entry = ip.loader_entry(ROOT_U)
    assert ip.check_entry(entry, ROOT_U) == []
    bad = " ".join(w for w in entry.split(" ") if w != drop)
    assert drop not in bad.split()
    assert ip.check_entry(bad, ROOT_U) == ["loader entry lacks " + drop]


def test_vfat_id_lowercases():
    assert ip.vfat_id("ABCDEF01-0000-4000-8000-000000000000") == "abcdef01"


def test_check_size_boundary_includes_headroom():
    root = 800 << 20
    need = ((1 + 512) << 20) + root + root // 4 + (256 << 20)
    ip.check_size(need, root)
    with pytest.raises(ip.PlanError, match="too small"):
        ip.check_size(need - 1, root)
