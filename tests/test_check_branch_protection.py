"""recipes/{m4,gmp,mpfr,libmpc,binutils,glibc,gcc,chrony}/check-branch-protection.sh:
the BTI, PAC and GCS marking of the files a cook installs, run on small fixtures
of readelf's formats with a fake readelf, and once with the real tools."""
import os
import shutil
import subprocess

import pytest

from recipe_ast import REBUILT

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# build-source.sh takes recipes/NAME only, so each package has a copy
SCRIPT = os.path.join(HERE, "recipes", "gcc", "check-branch-protection.sh")

# the file holds the ELF magic, then what readelf says of it
FAKE_READELF = '''#!/bin/sh
for a; do f=$a; done
grep -q READELF-FAILS "$f" && exit 1
tail -n +2 "$f"
'''


def test_every_copy_is_the_same_file():
    texts = set()
    for n in REBUILT + ["chrony"]:
        with open(os.path.join(HERE, "recipes", n,
                               "check-branch-protection.sh")) as f:
            texts.add(f.read())
    assert len(texts) == 1


def run(tmp_path, *args):
    bin = tmp_path / "bin"
    bin.mkdir(exist_ok=True)
    (bin / "readelf").write_text(FAKE_READELF)
    (bin / "readelf").chmod(0o755)
    return subprocess.run(
        ["sh", SCRIPT, *map(str, args)], capture_output=True, text=True,
        stdin=subprocess.DEVNULL, timeout=60,
        env={"PATH": "%s:%s" % (bin, os.environ["PATH"])})


def elf(path, kind="DYN", features="BTI, PAC, GCS", extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "  Type:                              %s (x)\n" % kind
    if features:
        text += ("  GNU    0x00000010  NT_GNU_PROPERTY_TYPE_0\t      "
                 "Properties: AArch64 feature: %s\n" % features)
    path.write_bytes(b"\x7fELF\n" + (text + extra).encode())


def root_check(tmp_path, exceptions=None):
    args = [tmp_path / "root"]
    if exceptions is not None:
        (tmp_path / "exceptions").write_text(exceptions)
        args.append(tmp_path / "exceptions")
    return run(tmp_path, *args)


def test_marked_programs_and_libraries_pass(tmp_path):
    root = tmp_path / "root"
    # found by magic: neither the name nor the mode matters
    elf(root / "usr/bin/tool", "EXEC")
    elf(root / "usr/lib64/libx.so.1")
    elf(root / "usr/lib64/crt1.o", "REL", features="")
    (root / "usr/lib64/libc.so").write_text("/* a linker script */\n")
    os.symlink("tool", root / "usr/bin/link")
    r = root_check(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "marked BTI PAC GCS: /usr/bin/tool\n" in r.stdout
    assert "marked BTI PAC GCS: /usr/lib64/libx.so.1\n" in r.stdout
    assert "crt1.o" not in r.stdout and "link" not in r.stdout
    assert "2 programs and shared libraries, 2 marked, 0 named exceptions" in r.stdout


@pytest.mark.parametrize("kind", ["EXEC", "DYN"])
@pytest.mark.parametrize("features, missing", [
    ("", "BTI PAC GCS"), ("BTI, PAC", "GCS"), ("PAC, GCS", "BTI"),
    ("BTI, GCS", "PAC")])
def test_a_file_without_a_feature_fails_and_is_named(tmp_path, kind, features,
                                                     missing):
    elf(tmp_path / "root/usr/bin/good", "EXEC")
    elf(tmp_path / "root/usr/bin/bad", kind, features)
    r = root_check(tmp_path)
    assert r.returncode == 1
    assert "UNMARKED: /usr/bin/bad: missing %s\n" % missing in r.stderr
    assert "good" not in r.stderr


def test_a_root_without_an_elf_file_fails(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root/README").write_text("x\n")
    r = root_check(tmp_path)
    assert r.returncode == 1 and "no ELF program or shared library" in r.stderr
    r = run(tmp_path, tmp_path / "absent")
    assert r.returncode == 1 and "no directory" in r.stderr


def test_a_readelf_failure_fails(tmp_path):
    elf(tmp_path / "root/usr/bin/tool", extra="READELF-FAILS\n")
    r = root_check(tmp_path)
    assert r.returncode == 1 and "readelf failed" in r.stderr


def test_a_named_exception_passes_and_is_printed_with_its_reason(tmp_path):
    elf(tmp_path / "root/usr/lib64/libx.so.1", features="BTI, PAC")
    r = root_check(tmp_path, "# c\n\n/usr/lib64/libx.so.1\tGCS\tits reason\n")
    assert r.returncode == 0, r.stderr
    assert "exception: /usr/lib64/libx.so.1: missing GCS: its reason" in r.stdout
    assert "1 programs and shared libraries, 0 marked, 1 named exceptions" in r.stdout


@pytest.mark.parametrize("features, line, word", [
    # listed, but in fact marked
    ("BTI, PAC, GCS", "/usr/lib64/libx.so.1\tGCS\tr\n", "listed as missing GCS"),
    # listed, but it misses more than the line says
    ("PAC", "/usr/lib64/libx.so.1\tGCS\tr\n", "missing BTI GCS"),
    # listed, but not there
    ("BTI, PAC, GCS", "/usr/lib64/gone.so\tGCS\tr\n", "no such file: /usr/lib64/gone.so"),
    # no reason
    ("BTI, PAC", "/usr/lib64/libx.so.1\tGCS\n", "bad exception line"),
    ("BTI, PAC", "/usr/lib64/libx.so.1\tSVE\tr\n", "bad exception line")],
    ids=["marked", "more", "absent", "no-reason", "unknown-feature"])
def test_a_wrong_exception_fails(tmp_path, features, line, word):
    elf(tmp_path / "root/usr/lib64/libx.so.1", features=features)
    r = root_check(tmp_path, line)
    assert r.returncode == 1, r.stdout
    assert word in r.stderr


def test_a_missing_exceptions_file_fails(tmp_path):
    elf(tmp_path / "root/usr/bin/tool")
    r = run(tmp_path, tmp_path / "root", tmp_path / "nolist")
    assert r.returncode == 1 and "nolist" in r.stderr


# ---- --objects: relocatables and archives ----

def member(name, note="", attrs=None, code=True, header=True):
    """What readelf -SW -nW -AW says of one archive member."""
    out = "\nFile: lib.a(%s)\n" % name if header else ""
    out += "Section Headers:\n"
    out += ("  [ 0]                   NULL            0000000000000000 000000 "
            "000000 00      0   0  0\n")
    out += ("  [ 1] .text             PROGBITS        0000000000000000 000040 "
            "%06x 00  AX  0   0  4\n" % (28 if code else 0))
    out += ("  [ 2] .data             PROGBITS        0000000000000000 00005c "
            "000008 00  WA  0   0  1\n")
    if attrs is not None:
        out += "Subsections:\n - Name:\t  aeabi_feature_and_bits\n"
        for k, v in zip(("BTI", "PAC", "GCS"), attrs):
            out += "    Tag_Feature_%s:\t%d (0x%x)\n" % (k, v, v)
    if note:
        out += ("  GNU    0x00000010  NT_GNU_PROPERTY_TYPE_0\t      "
                "Properties: AArch64 feature: %s\n" % note)
    return out


def objects_check(tmp_path, *members):
    (tmp_path / "lib.a").write_text("!<arch>\n" + "".join(members))
    return run(tmp_path, "--objects", tmp_path / "lib.a")


def test_objects_marked_by_note_or_by_attributes_pass_and_are_counted(tmp_path):
    r = objects_check(tmp_path,
                      member("a.o", note="BTI, PAC, GCS"),
                      member("c.o", attrs=(1, 1, 1)),
                      member("d.o", attrs=(1, 1, 1), code=False),
                      member("data.o", code=False))
    assert r.returncode == 0, r.stderr
    assert ("lib.a: 4 objects: 1 marked by note, 2 by attributes, 1 unmarked "
            "without code, 0 unmarked with code") in r.stdout


@pytest.mark.parametrize("kw", [
    {}, {"attrs": (0, 0, 0)}, {"attrs": (1, 1, 0)}, {"note": "BTI, PAC"}],
    ids=["nothing", "zero", "no-gcs", "note-without-gcs"])
def test_an_unmarked_object_with_code_fails_and_is_named(tmp_path, kw):
    r = objects_check(tmp_path, member("good.o", attrs=(1, 1, 1)),
                      member("bad.o", **kw))
    assert r.returncode == 1
    assert "UNMARKED with code: lib.a(bad.o)" in r.stderr
    assert "good.o" not in r.stderr
    assert "1 unmarked with code" in r.stdout


def test_a_single_object_has_no_member_line(tmp_path):
    r = objects_check(tmp_path, member("x", header=False))
    assert r.returncode == 1 and "UNMARKED with code: " in r.stderr


def test_objects_without_an_object_or_a_readelf_failure_fail(tmp_path):
    r = objects_check(tmp_path, "")
    assert r.returncode == 1 and "no object" in r.stderr
    r = objects_check(tmp_path, member("a.o", attrs=(1, 1, 1)), "READELF-FAILS\n")
    assert r.returncode == 1 and "readelf failed" in r.stderr
    r = run(tmp_path, "--objects")
    assert r.returncode == 1 and "no file" in r.stderr


# ---- with the real gcc, as and readelf ----

@pytest.mark.skipif(not all(map(shutil.which, ("gcc", "ar", "readelf")))
                    or os.uname().machine not in ("aarch64", "arm64")
                    or os.uname().sysname != "Linux",
                    reason="needs an aarch64 Linux with gcc and binutils")
def test_real_objects_and_libraries(tmp_path):
    def sh(*args):
        subprocess.run(args, cwd=tmp_path, check=True, capture_output=True)

    def check(*args):
        return subprocess.run(["sh", SCRIPT, *args], cwd=tmp_path,
                              capture_output=True, text=True, timeout=60)

    (tmp_path / "a.c").write_text("int f(int x) { return x + 1; }\n")
    (tmp_path / "u.s").write_text(".text\n.globl g\ng: ret\n")
    std = "-mbranch-protection=standard"
    sh("gcc", std, "-c", "a.c", "-o", "marked.o")
    sh("gcc", "-mbranch-protection=none", "-c", "a.c", "-o", "plain.o")
    sh("gcc", "-c", "u.s", "-o", "asm.o")
    sh("ar", "rc", "good.a", "marked.o")
    sh("ar", "rc", "bad.a", "marked.o", "plain.o", "asm.o")
    r = check("--objects", "good.a", "marked.o")
    assert r.returncode == 0, r.stderr
    assert "1 by attributes" in r.stdout
    r = check("--objects", "bad.a")
    assert r.returncode == 1
    assert "bad.a(plain.o)" in r.stderr and "bad.a(asm.o)" in r.stderr
    assert "bad.a(marked.o)" not in r.stderr
    (tmp_path / "root").mkdir()
    sh("gcc", std, "-shared", "-nostdlib", "marked.o", "-o", "root/good.so")
    r = check("root")
    assert r.returncode == 0, r.stdout + r.stderr
    sh("gcc", std, "-shared", "-nostdlib", "marked.o", "asm.o", "-o", "root/bad.so")
    r = check("root")
    assert r.returncode == 1
    assert "UNMARKED: /bad.so: missing BTI PAC GCS" in r.stderr
