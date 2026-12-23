"""compare_stages.py: two installed roots of one package, on made-up files built
with the container's gcc and ar.  Every accepted difference is named in the
output; everything else is reported."""
import builtins
import os
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

import compare_stages

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROG = r'''
#include <stdio.h>
const char marker[] = "RODATA-MARKER";
const unsigned char executable_checksum[16] = {%s};
const unsigned char neighbour[16] = {%s};
static int __attribute__((noinline)) %s(int x) { return x * 3; }
int main(int argc, char **argv)
{
    printf("%%s %%d %%d %%d\n", marker, %s(argc), executable_checksum[argc],
           neighbour[argc]);
    return 0;
}
'''


def cc(tmp, out, source, *flags, name="t.c"):
    """Compile SOURCE in its own directory (the directory lands in the debug
    information) to OUT."""
    d = pathlib.Path(tempfile.mkdtemp(prefix="src-", dir=tmp))
    (d / name).write_text(source)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gcc", "-O2", *flags, "-o", str(out), name], cwd=d,
                   check=True, stdin=subprocess.DEVNULL)


def prog(tmp, out, checksum="1", neighbour="2", helper="triple", flags=()):
    cc(tmp, out, PROG % (checksum, neighbour, helper, helper), *flags)


def ar(tmp, out, members, dated=False):
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ar", "rcU" if dated else "rcD", str(out),
                    *map(str, members)], check=True)


OBJ = "int %s(void) { return %d; }\n"


def member(tmp, side, source=OBJ % ("answer", 42), flags=("-g",)):
    o = tmp / "obj" / side / "m.o"
    cc(tmp, o, source, "-c", *flags)
    return o


def build_root(tmp, side):
    root = tmp / side
    prog(tmp, root / "usr/bin/prog", flags=("-g",))
    cc(tmp, root / "usr/lib64/libx.so", OBJ % ("x", 7),
       "-shared", "-fPIC", "-g")
    ar(tmp, root / "usr/lib64/libm.a", [member(tmp, side)])
    (root / "usr/bin/script").write_text("#!/bin/sh\necho hello\n")
    os.chmod(root / "usr/bin/script", 0o755)
    os.symlink("prog", root / "usr/bin/link")
    return root


@pytest.fixture
def roots(tmp_path):
    a = build_root(tmp_path, "a")
    b = tmp_path / "b"
    shutil.copytree(a, b, symlinks=True)
    return tmp_path, a, b


def run(capsys, *args):
    rc = compare_stages.main([str(x) for x in args])
    out = capsys.readouterr()
    return rc, out.out + out.err


def diffs(out):
    return [l for l in out.splitlines() if l.startswith("DIFF ")]


def reported(capsys, a, b, *said):
    """The run finds differences, and one DIFF line holds every SAID."""
    rc, out = run(capsys, a, b)
    assert rc == 1, out
    assert any(all(x in line for x in said) for line in diffs(out)), out


def flip(path, offset):
    data = bytearray(path.read_bytes())
    data[offset] ^= 1
    path.write_bytes(bytes(data))


def section_offset(path, section):
    out = subprocess.run(["readelf", "-SW", str(path)], check=True,
                         capture_output=True, text=True).stdout
    m = re.search(r"\] %s +\S+ +[0-9a-f]+ ([0-9a-f]+)" % re.escape(section),
                  out)
    return int(m.group(1), 16)


def symbol_offset(path, name):
    """File offset of the object NAME in .rodata."""
    out = subprocess.run(["readelf", "-SsW", str(path)], check=True,
                         capture_output=True, text=True).stdout
    value = int(re.search(r"(?m)^ *\d+: ([0-9a-f]+) .* %s$" % name,
                          out).group(1), 16)
    m = re.search(r"\] \.rodata +\S+ +([0-9a-f]+) ([0-9a-f]+)", out)
    return value - int(m.group(1), 16) + int(m.group(2), 16)


def test_identical_roots_match(roots, capsys):
    tmp, a, b = roots
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    assert not diffs(out)
    assert "8 paths, 8 identical, 0 equal after normalisation, 0 different" in out


@pytest.mark.parametrize("path, section", [
    ("usr/bin/prog", ".text"), ("usr/bin/prog", ".rodata"),
    ("usr/lib64/libx.so", ".text")])
def test_a_flipped_byte_in_a_section_is_reported(roots, capsys, path, section):
    tmp, a, b = roots
    flip(b / path, section_offset(b / path, section) + 4)
    reported(capsys, a, b, path, section)


def test_a_flipped_byte_between_two_sections_is_reported(roots, capsys):
    tmp, a, b = roots
    # the padding in front of a section that starts on a page of its own
    at = section_offset(b / "usr/bin/prog", ".init_array") - 1
    assert (b / "usr/bin/prog").read_bytes()[at] == 0
    flip(b / "usr/bin/prog", at)
    reported(capsys, a, b, "usr/bin/prog", "outside every section")


def test_an_archive_difference_nothing_accounts_for_is_reported(tmp_path,
                                                                capsys):
    # the byte that pads a member of odd size
    for side in "ab":
        odd = tmp_path / side / "odd"
        odd.parent.mkdir()
        odd.write_bytes(b"odd")
        ar(tmp_path, tmp_path / side / "lib/libo.a", [odd])
    a, b = tmp_path / "a", tmp_path / "b"
    flip(b / "lib/libo.a", (b / "lib/libo.a").stat().st_size - 1)
    reported(capsys, a, b, "lib/libo.a", "no normalisation accounts")


def test_a_flipped_byte_in_a_script_is_reported(roots, capsys):
    tmp, a, b = roots
    flip(b / "usr/bin/script", 15)
    rc, out = run(capsys, a, b)
    assert rc == 1
    assert diffs(out) == ["DIFF usr/bin/script: contents differ"]


def test_a_flipped_byte_in_an_archive_member_is_reported(roots, capsys):
    tmp, a, b = roots
    lib = b / "usr/lib64/libm.a"
    obj = member(tmp, "a")
    data = lib.read_bytes()
    start = data.index(b"\x7fELF")
    flip(lib, start + section_offset(obj, ".text"))
    reported(capsys, a, b, "libm.a(m.o)", ".text")


@pytest.mark.parametrize("change, said", [
    (lambda b: os.unlink(b / "usr/bin/script"), "usr/bin/script: only in A"),
    (lambda b: (b / "usr/bin/new").write_text("x"), "usr/bin/new: only in B"),
    (lambda b: os.chmod(b / "usr/bin/script", 0o700), "mode 0755 != 0700"),
    (lambda b: (os.unlink(b / "usr/bin/link"),
                os.symlink("script", b / "usr/bin/link")), "link target"),
    (lambda b: (os.unlink(b / "usr/bin/link"),
                (b / "usr/bin/link").write_text("x")), "type symlink != file"),
])
def test_list_type_mode_and_target_differences_are_reported(
        roots, capsys, change, said):
    tmp, a, b = roots
    change(b)
    reported(capsys, a, b, said)


def test_build_id_debug_and_symbol_tables_are_normalised(tmp_path, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    for root, helper, bid, extra in (
            (a, "triple", "0x11", "-g"), (b, "thrice", "0x22", "-g3")):
        prog(tmp_path, root / "usr/bin/prog", helper=helper,
             flags=(extra, "-Wl,--build-id=" + bid))
    assert (a / "usr/bin/prog").read_bytes() != (b / "usr/bin/prog").read_bytes()
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    for name in ("build-id", "debug-sections", "symbol-table"):
        assert re.search(r"normalisation %s: 1 file.*\n +usr/bin/prog\n"
                         % name, out), out
    assert "1 equal after normalisation" in out


def test_a_symbol_name_in_an_object_is_not_normalised(tmp_path, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    for root, name in ((a, "answer"), (b, "answex")):
        cc(tmp_path, root / "usr/lib64/o.o",
           OBJ % (name, 42), "-c")
    reported(capsys, a, b, ".strtab")


def test_archive_headers_are_normalised(tmp_path, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    obj = member(tmp_path, "a")
    for root, when in ((a, 1000), (b, 2000)):
        os.utime(obj, (when, when))
        ar(tmp_path, root / "usr/lib64/libm.a", [obj], dated=True)
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    assert re.search(r"normalisation ar-header: 1 file.*\n +usr/lib64/libm.a",
                     out), out


@pytest.mark.parametrize("names, said", [
    (["m.o"], "members"), (["n.o", "m.o"], "members"),
    (["m.o", "m.o"], "members")])
def test_archive_member_list_and_order_are_compared(tmp_path, capsys, names,
                                                    said):
    obj = member(tmp_path, "a")
    shutil.copy(obj, obj.with_name("n.o"))
    for side, chosen in (("a", ["m.o", "n.o"]), ("b", names)):
        lib = tmp_path / side / "libm.a"
        lib.parent.mkdir(exist_ok=True)
        # q appends without replacing a member of the same name
        subprocess.run(["ar", "qcD", str(lib),
                        *(str(obj.with_name(n)) for n in chosen)], check=True)
    reported(capsys, tmp_path / "a", tmp_path / "b", said)


def test_long_member_names_are_read_and_a_mode_change_reported(tmp_path,
                                                              capsys):
    obj = member(tmp_path, "a")
    long = obj.with_name("a-rather-long-member-name.o")
    for side, mode in (("a", 0o644), ("b", 0o755)):
        shutil.copy(obj, long)
        os.chmod(long, mode)
        ar(tmp_path, tmp_path / side / "libm.a", [long], dated=True)
    reported(capsys, tmp_path / "a", tmp_path / "b",
             "libm.a(a-rather-long-member-name.o): mode")


def with_comment(tmp_path, *texts):
    """Two roots of one program whose .comment holds the given strings."""
    prog(tmp_path, tmp_path / "base/prog")
    for side, text in zip("ab", texts):
        (tmp_path / side).mkdir()
        (tmp_path / "comment").write_bytes(b"".join(s.encode() + b"\0"
                                                    for s in text))
        subprocess.run(
            ["objcopy", "--update-section",
             ".comment=%s" % (tmp_path / "comment"),
             str(tmp_path / "base/prog"), str(tmp_path / side / "prog")],
            check=True)
    return tmp_path / "a", tmp_path / "b"


def test_compiler_ident_strings_are_normalised_and_printed(tmp_path, capsys):
    new = "GCC: (GNU) 16.2.0"
    old = "GCC: (GNU) 16.2.1 20260801 (Red Hat 16.2.1-1)"
    a, b = with_comment(tmp_path, [new], [old, new])
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    assert "normalisation comment-ident: 1 file" in out
    assert 'prog .comment: A ["%s"] B ["%s", "%s"]' % (new, old, new) in out


def test_sections_moved_by_a_longer_ident_are_named_as_layout(tmp_path,
                                                                capsys):
    a, b = with_comment(tmp_path, ["GCC: (GNU) 16.2.0"],
                        ["GCC: (GNU) 16.2.1 20261029 (Red Hat 16.2.1-1)"])
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    assert "normalisation layout: 1 file" in out


@pytest.mark.parametrize("other", ["Linker: LLD 1.0", "GCC: nonsense"])
def test_a_comment_change_that_is_no_compiler_ident_is_reported(
        tmp_path, capsys, other):
    new = "GCC: (GNU) 16.2.0"
    a, b = with_comment(tmp_path, [new], [new, other])
    reported(capsys, a, b, ".comment")


def checksum_roots(tmp_path, name, **second):
    for side, kw in (("a", {}), ("b", second)):
        prog(tmp_path, tmp_path / side / "usr/libexec" / name,
             **kw)
    return tmp_path / "a", tmp_path / "b"


@pytest.mark.parametrize("name", ["cc1", "cc1plus"])
def test_the_checksum_of_cc1_is_masked(tmp_path, capsys, name):
    a, b = checksum_roots(tmp_path, name, checksum="9")
    rc, out = run(capsys, a, b)
    assert rc == 0, out
    assert re.search(r"normalisation executable-checksum: 1 file.*\n +"
                     r"usr/libexec/%s\n" % name, out), out


def test_the_checksum_is_masked_in_cc1_only(tmp_path, capsys):
    a, b = checksum_roots(tmp_path, "other", checksum="9")
    reported(capsys, a, b, ".rodata")


@pytest.mark.parametrize("where", [-1, 16])
def test_a_byte_beside_the_masked_checksum_is_reported(tmp_path, capsys, where):
    a, b = checksum_roots(tmp_path, "cc1", checksum="9")
    path = b / "usr/libexec/cc1"
    flip(path, symbol_offset(path, "executable_checksum") + where)
    reported(capsys, a, b, ".rodata")


def test_program_headers_are_compared(tmp_path, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    for root, flag in ((a, "noexecstack"), (b, "execstack")):
        prog(tmp_path, root / "prog",
             flags=("-Wl,-z," + flag,))
    reported(capsys, a, b, "program headers")


def test_excluded_paths_are_left_out_and_said(roots, capsys):
    tmp, a, b = roots
    (b / "var/lib/conarydb").mkdir(parents=True)
    (b / "var/lib/conarydb/conarydb").write_text("x")
    (a / "var/lib").mkdir(parents=True)
    rc, out = run(capsys, a, b, "--exclude", "var/lib/conarydb")
    assert rc == 0, out
    assert "excluded: var/lib/conarydb" in out


@pytest.mark.parametrize("content", [None, "empty", "only-directories",
                                     "only-excluded"])
def test_an_empty_or_absent_root_is_an_error(roots, capsys, content):
    tmp, a, b = roots
    shutil.rmtree(b)
    args = []
    if content is not None:
        b.mkdir()
    if content == "only-directories":
        (b / "usr/bin").mkdir(parents=True)
    if content == "only-excluded":
        (b / "db").write_text("x")
        args = ["--exclude", "db"]
    rc, out = run(capsys, a, b, *args)
    assert rc == 2, out
    assert "compare-stages:" in out


@pytest.mark.parametrize("module, function, path", [
    (builtins, "open", "usr/bin/script"), (os, "scandir", "usr/lib64")])
def test_an_unreadable_file_or_directory_is_an_error(
        roots, capsys, monkeypatch, module, function, path):
    tmp, a, b = roots
    real = getattr(module, function)

    def refuse(asked=".", *args, **kw):
        if str(asked) == str(b / path):
            raise PermissionError(13, "Permission denied", str(asked))
        return real(asked, *args, **kw)

    monkeypatch.setattr(module, function, refuse)
    rc, out = run(capsys, a, b)
    assert rc == 2, out
    assert "Permission denied" in out


def test_a_missing_strip_is_an_error_even_for_identical_roots(roots, capsys,
                                                             monkeypatch):
    tmp, a, b = roots
    monkeypatch.setenv("PATH", str(tmp))
    rc, out = run(capsys, a, b)
    assert rc == 2, out
    assert "strip" in out


def test_a_failing_strip_is_an_error(roots, capsys, monkeypatch):
    tmp, a, b = roots
    flip(b / "usr/bin/prog", section_offset(b / "usr/bin/prog", ".text"))
    (tmp / "fake").mkdir()
    (tmp / "fake/strip").write_text("#!/bin/sh\nexit 1\n")
    os.chmod(tmp / "fake/strip", 0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (tmp / "fake", os.environ["PATH"]))
    rc, out = run(capsys, a, b)
    assert rc == 2, out
    assert "strip" in out


def test_the_script_runs_as_a_command(roots):
    tmp, a, b = roots
    cmd = ["python3", os.path.join(HERE, "compare_stages.py"), str(a), str(b)]
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    os.unlink(b / "usr/bin/script")
    assert subprocess.run(cmd, capture_output=True).returncode == 1
