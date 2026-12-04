"""Tests for capsules.py: name/version mapping, recipe rendering, generate()."""
import ast
import hashlib
import os
import shutil
import subprocess
import sys

import pytest

import capsules
import manifest
from conary import versions

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = os.path.join(HERE, "work", "manifest.tsv")
have_real = pytest.mark.skipif(not os.path.exists(REAL),
                               reason="work/manifest.tsv not present")


def entry(name="foo", version="1.0", release="1.fc45", epoch="0",
          arch="noarch", sha="0" * 64):
    return manifest.Entry(name, epoch, version, release, arch, sha)


VERSIONS = [
    ("2.25", "2.25"),
    ("1.3.1~rc1", "1.3.1~rc1"),
    ("1.0^git123", "1.0_git123"),
    ("2026.2.92_v9.0.319", "2026.2.92_v9.0.319"),
    ("1.0+git", "1.0+git"),
    ("1.0.a.B9", "1.0.a.B9"),
]
BAD_VERSIONS = ["", "1-2", "1'2", '1"2', "1\\2", "1\n2", "1/2", "1 2", "1:2",
                "1@2", "1(2)", "1,2", "1;2", "1$2", "1\x002"]


@pytest.mark.parametrize("rpm,expected", VERSIONS)
def test_version_mapping_accepted_by_conary(rpm, expected):
    out = capsules.conary_version(rpm)
    assert out == expected
    v = versions.VersionFromString("/localhost@bootstrap:fc45/%s-1-1" % out)
    assert v.trailingRevision().getVersion() == out


@pytest.mark.parametrize("bad", BAD_VERSIONS)
def test_version_rejected(bad):
    with pytest.raises(ValueError) as exc:
        capsules.conary_version(bad)
    assert repr(bad) in str(exc.value)


@pytest.mark.parametrize("name", ["libstdc++", "python3-rpm", "libcom_err",
                                  "foo.bar", "389-ds-base", "a+b"])
def test_name_accepted(name):
    assert capsules.conary_name(name) == name


@pytest.mark.parametrize("name", ["_foo", "group-x", "info-x", "fileset-x",
                                  "a:b", "a/b", "a=b", "a[b]", "a@b", "a b",
                                  "a'b", "a\\b", "a\nb", "", "-a", ".a"])
def test_name_rejected(name):
    with pytest.raises(ValueError):
        capsules.conary_name(name)


def test_class_names():
    assert capsules.class_name("libstdc++") == "Rpm_libstdc_2b_2b"
    assert capsules.class_name("libcom_err") == "Rpm_libcom_5ferr"
    names = ["a_b", "a+b", "a.b", "a-b", "ab", "a_2b", "a+b+"]
    classes = [capsules.class_name(n) for n in names]
    assert all(c.isidentifier() for c in classes)
    assert len(set(classes)) == len(classes)


@have_real
def test_real_manifest_names_and_collisions():
    entries = manifest.read_manifest(REAL)
    assert len(entries) >= 200
    classes = [capsules.class_name(capsules.conary_name(e.name))
               for e in entries]
    assert all(c.isidentifier() for c in classes)
    assert len(set(classes)) == len(classes)
    capsules.check_collisions(entries)
    assert len({(e.name, capsules.conary_version(e.version))
                for e in entries}) == len(entries)
    # the real versions map to themselves today (no '^' in the set)
    assert all(capsules.conary_version(e.version) == e.version
               for e in entries)


def test_collision_rejected():
    a = entry("pkg", "1.0^a")
    b = entry("pkg", "1.0_a", release="2")
    with pytest.raises(ValueError) as exc:
        capsules.check_collisions([a, b])
    assert "1.0^a" in str(exc.value) and "1.0_a" in str(exc.value)


def test_no_collision_for_distinct_names():
    capsules.check_collisions([entry("a", "1.0^a"), entry("b", "1.0_a")])


def test_render_ast_shape():
    e = entry("libstdc++", "16.2.1", sha="ab" * 32)
    text = capsules.render_recipe(e)
    assert "ab" * 32 in text and "0" in text
    tree = ast.parse(text)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    assert len(classes) == 1
    cls = classes[0]
    assert [b.id for b in cls.bases] == ["CapsuleRecipe"]
    assert cls.name == "Rpm_libstdc_2b_2b"
    attrs = {n.targets[0].id: n.value.value for n in cls.body
             if isinstance(n, ast.Assign)}
    assert attrs == {"name": "libstdc++", "version": "16.2.1"}
    calls = [n for n in ast.walk(cls) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)
             and n.func.attr == "addCapsule"]
    assert len(calls) == 1
    assert [a.value for a in calls[0].args] == [
        "libstdc++-16.2.1-1.fc45.noarch.rpm"]
    # a capsule builds nothing: without clearBuildReqs() a cook demands
    # bash:runtime, gcc and the rest of the default build requirements
    stmts = [n.value.func.id for n in cls.body
             if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
             and isinstance(n.value.func, ast.Name)]
    assert stmts == ["clearBuildReqs"]


def make_workdir(tmp_path, tiny_rpms, names, **kw):
    rpmdir = tiny_rpms(names, **kw)
    work = tmp_path / "work"
    work.mkdir()
    shutil.copytree(rpmdir, work / "rpms")
    manifest.write_manifest(manifest.entries_from_dir(str(work / "rpms")),
                            str(work / "manifest.tsv"))
    return work


def tree(root):
    out = {}
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


def test_generate_rerun_and_stale_removal(tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["alpha", "beta"])
    capsules.generate(str(work))
    rec = work / "recipes"
    assert sorted(os.listdir(rec)) == ["alpha", "beta"]
    for n in ("alpha", "beta"):
        d = rec / n
        assert sorted(os.listdir(d)) == sorted([n + ".recipe", n + "-1.0-1.noarch.rpm"])
        rpm = d / (n + "-1.0-1.noarch.rpm")
        assert rpm.is_file() and not rpm.is_symlink()
        assert manifest.sha256_file(str(rpm)) == hashlib.sha256(
            (work / "rpms" / rpm.name).read_bytes()).hexdigest()
    first = tree(rec)
    capsules.generate(str(work))
    assert tree(rec) == first
    # foreign state file in a surviving dir is kept
    (rec / "alpha" / "CONARY").write_text("state")
    # stale dir for a removed manifest line is removed with its contents
    (rec / "gone").mkdir()
    (rec / "gone" / "x").write_text("x")
    lines = (work / "manifest.tsv").read_text().splitlines(True)
    (work / "manifest.tsv").write_text(lines[0])
    capsules.generate(str(work))
    assert os.listdir(rec) == ["alpha"]
    assert (rec / "alpha" / "CONARY").read_text() == "state"


def test_generate_replaces_wrong_rpm(tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["alpha"])
    capsules.generate(str(work))
    dest = work / "recipes" / "alpha" / "alpha-1.0-1.noarch.rpm"
    src = work / "rpms" / dest.name
    dest.unlink()
    dest.write_bytes(b"junk")
    capsules.generate(str(work))
    assert dest.read_bytes() == src.read_bytes()
    # editing the shared inode must not have touched the source
    dest.unlink()
    dest.symlink_to(src)
    capsules.generate(str(work))
    assert dest.is_file() and not dest.is_symlink()


def test_generate_bad_rpm_sha(tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["alpha"])
    (work / "rpms" / "alpha-1.0-1.noarch.rpm").write_bytes(b"corrupt")
    with pytest.raises(ValueError) as exc:
        capsules.generate(str(work))
    assert "sha256" in str(exc.value)
    assert not (work / "recipes").exists()


BAD_ENTRIES = [
    entry("foo'bar"), entry("foo\\bar"), entry("foo\nbar"), entry("a/b"),
    entry("../x"), entry("foo", "1'0"), entry("foo", "1\\0"),
    entry("foo", "1\n0"), entry("foo", "1/0"), entry("foo", "1-0"),
    entry("foo", release="1'"), entry("foo", release="1\n2"),
    entry("foo", epoch="1\n"), entry("foo", sha="x'" + "0" * 62),
    entry("foo", arch="aarch64'"),
]


@pytest.mark.parametrize("bad", BAD_ENTRIES)
def test_untrusted_entries_rejected_and_nothing_written(tmp_path, bad):
    work = tmp_path / "work"
    (work / "recipes").mkdir(parents=True)
    with pytest.raises(ValueError) as exc:
        capsules.generate_entries([entry("ok"), bad], str(work))
    assert "foo" in str(exc.value) or "a/b" in str(exc.value) or ".." in str(exc.value)
    assert os.listdir(work / "recipes") == []
    assert os.listdir(work) == ["recipes"]


def run_cli(*args):
    return subprocess.run([sys.executable, os.path.join(HERE, "make-capsules.py"),
                           *args], capture_output=True, text=True)


def test_cli_fails_loudly_on_bad_manifest(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "manifest.tsv").write_text(
        "foo\t0\t1.0\t1\tnoarch\t" + "0" * 64 + "\n"
        "bar'x\t0\t1.0\t1\tnoarch\t" + "0" * 64 + "\n")
    r = run_cli(str(work))
    assert r.returncode != 0
    assert r.stderr.startswith("make-capsules: ")
    assert "bar" in r.stderr
    assert not (work / "recipes").exists()


def test_collision_message_names_package(tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["alpha"])
    e = manifest.read_manifest(str(work / "manifest.tsv"))[0]
    with pytest.raises(ValueError) as exc:
        capsules.check_collisions([e, e._replace(release="2")])
    assert "alpha" in str(exc.value)


def test_cli_usage():
    assert run_cli().returncode == 2


@have_real
def test_real_manifest_recipes_compile():
    entries = manifest.read_manifest(REAL)
    for e in entries:
        compile(capsules.render_recipe(e), e.name, "exec")


# Each field check on its own: the entry is otherwise valid and never touches
# the filesystem, so only that field's validation can raise.
@pytest.mark.parametrize("field, value", [
    ("release", "1\n2"), ("release", "1'"), ("release", "1\\x"),
    ("release", "a/b"), ("release", ""),
    ("arch", "noarch\n"), ("arch", "x'86"), ("arch", "../x"),
    ("epoch", "1a"), ("epoch", "1\n"), ("epoch", ""),
    ("sha256", "0" * 63), ("sha256", "g" * 64), ("sha256", "0" * 64 + "\n"),
])
def test_check_entry_rejects_each_field(field, value):
    e = entry()._replace(**{field: value})
    with pytest.raises(ValueError, match="invalid %s " % field):
        capsules.check_entry(e)
    with pytest.raises(ValueError, match="invalid %s " % field):
        capsules.render_recipe(e)


def test_valid_entry_renders_single_line_header():
    text = capsules.render_recipe(entry())
    header = [ln for ln in text.splitlines() if ln.startswith("# rpm: ")]
    assert header == ["# rpm: foo-0:1.0-1.fc45.noarch sha256 " + "0" * 64]


def test_glibc_gets_the_script_library_exception_and_others_do_not():
    import re
    text = capsules.render_recipe(entry("glibc", "2.44", "2.fc45",
                                        arch="aarch64"))
    calls = [n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)
             and n.func.attr == "WarnScriptSharedLibrary"]
    assert len(calls) == 1
    pattern = calls[0].keywords[0].value.value
    assert calls[0].keywords[0].arg == "exceptions"
    assert re.match(pattern, "glibc-2.44-2.fc45.aarch64.rpm/postin")
    assert not re.match(pattern, "glibc-2.44-2.fc45.aarch64.rpm/preun")
    assert not re.match(pattern, "glibcx2y44-2.fc45.aarch64.rpm/postin")
    assert "WarnScriptSharedLibrary" not in capsules.render_recipe(entry("foo"))
