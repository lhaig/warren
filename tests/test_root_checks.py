"""root_checks.py: NEVRA comparison, verify classification, passwd check."""
import io
import os
import sys

import pytest

import manifest
import root_checks as rc
from verify_output import LD_SO_CONF_MOD, SHIPPED_LD

E = manifest.Entry
SHA = "0" * 64
ENTRIES = [E("bash", "0", "5.3", "1.fc45", "aarch64", SHA),
           E("tzdata", "2", "2026a", "1.fc45", "noarch", SHA)]
GOOD = "bash\t0\t5.3\t1.fc45\taarch64\ntzdata\t2\t2026a\t1.fc45\tnoarch\n"


@pytest.mark.parametrize("qa, missing, extra", [
    (GOOD, [], []),
    ("bash\t0\t5.3\t1.fc45\taarch64\n", ["tzdata-2:2026a-1.fc45.noarch"], []),
    (GOOD + "gpg-pubkey\t0\tabc\t123\tnoarch\n", [],
     ["gpg-pubkey-0:abc-123.noarch"]),
    # epoch mismatch is a missing plus an extra, not a match
    ("bash\t0\t5.3\t1.fc45\taarch64\ntzdata\t0\t2026a\t1.fc45\tnoarch\n",
     ["tzdata-2:2026a-1.fc45.noarch"], ["tzdata-0:2026a-1.fc45.noarch"]),
    # version differs
    (GOOD.replace("5.3", "5.4"), ["bash-0:5.3-1.fc45.aarch64"],
     ["bash-0:5.4-1.fc45.aarch64"]),
])
def test_nevra_diff(qa, missing, extra):
    assert rc.nevra_diff(ENTRIES, qa) == (missing, extra)


def test_nevra_diff_rejects_a_malformed_line():
    with pytest.raises(ValueError):
        rc.nevra_diff(ENTRIES, "bash\t0\t5.3\n")


@pytest.mark.parametrize("text, n", [("", 0), ("a\nb\n\n", 2), ("a\n", 1)])
def test_count_troves(text, n):
    assert rc.count_troves(text) == n


def L(kind, path, mode="-rw-r--r--", tail=""):
    return ("   %s %s    1 root     root        26121 2026-03-31 15:27:12 UTC"
            " %s%s\n" % (kind, mode, path, tail))


TABLE = [("/etc/passwd", ("Mod",), "scriptlets add users"),
         ("/etc/ld.so.*", None, "ldconfig")]


@pytest.mark.parametrize("text, n_ok, n_bad", [
    ("", 0, 0),
    ("Update  setup (/a/1 -> /a//local@local:LOCAL/1)\n" + L("Mod", "/etc/passwd"), 1, 0),
    (L("Mod", "/etc/passwd") + L("Mod", "/etc/hosts"), 1, 1),
    (L("Mod", "/etc/ld.so.cache"), 1, 0),
    # accepted path, kind not in the entry's kinds
    (L("Del", "/etc/passwd"), 0, 1),
    # glob must not match a sibling
    (L("Mod", "/etc/passwd-"), 0, 1),
    # a symlink line: the target is not part of the path
    (L("Mod", "/etc/passwd", "lrwxrwxrwx", " -> /x"), 1, 0),
    # a second glob match
    (L("Mod", "/etc/ld.so.cache"), 1, 0),
    # the warning repeating a Del line is not a second difference
    (L("Mod", "/etc/passwd")
     + "warning: /etc/passwd is missing (use remove if this is intentional)\n",
     1, 0),
    # a line that is neither header, difference nor warning fails
    ("  garbage\n", 0, 1),
    ("Traceback (most recent call last):\n", 0, 1),
])
def test_classify_verify(text, n_ok, n_bad):
    ok, bad = rc.classify_verify(rc.parse_verify(text), accepted=TABLE)
    assert (len(ok), len(bad)) == (n_ok, n_bad)


NEW = "  --->                                        105 2026-12-05 15:19:05 UTC \n"


def test_parse_verify_skips_the_new_attributes_line_of_a_mod_only():
    assert rc.parse_verify(L("Mod", "/a") + NEW) == [("Mod", "/a")]
    # after a Del, or alone, the line is not part of a difference
    assert rc.parse_verify(L("Del", "/a") + NEW) == [("Del", "/a"), ("?", NEW.strip())]
    assert rc.parse_verify(NEW) == [("?", NEW.strip())]


GHOSTS = "g\t/etc/machine-id\ncg\t/etc/hosts\nd\t/usr/bin\n\n"


def test_parse_ghosts_keeps_only_ghost_flagged_paths():
    assert rc.parse_ghosts(GHOSTS) == {"/etc/machine-id", "/etc/hosts"}
    with pytest.raises(ValueError):
        rc.parse_ghosts("no tab here\n")


@pytest.mark.parametrize("kind, path, n_ok", [
    ("Del", "/etc/machine-id", 1), ("Mod", "/etc/machine-id", 1),
    ("Mod", "/usr/bin", 0),  # listed by rpm but not a ghost
    ("Mod", "/etc/other", 0),
])
def test_ghost_differences_are_accepted_with_the_ghost_reason(kind, path, n_ok):
    ok, bad = rc.classify_verify([(kind, path)], {"/etc/machine-id"},
                                 accepted=[])
    assert len(ok) == n_ok and len(bad) == 1 - n_ok
    if ok:
        assert ok[0][2] == rc.GHOST_REASON


def test_an_unparsed_line_is_never_accepted_as_a_ghost():
    ok, bad = rc.classify_verify([("?", "/etc/machine-id")], {"/etc/machine-id"},
                                 accepted=[])
    assert not ok and bad


def test_accepted_entries_have_reasons():
    for glob, kinds, reason in rc.ACCEPTED:
        assert glob.startswith("/") and reason.strip()


def _root(tmp_path, passwd, group):
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "passwd").write_text(passwd)
    (tmp_path / "etc" / "group").write_text(group)
    return str(tmp_path)


PW = "root:x:0:0::/root:/bin/bash\nsshd:x:74:74::/:/sbin/nologin\n" \
     "systemd-resolve:x:193:193::/:/sbin/nologin\n"
GR = "root:x:0:\nsshd:x:74:\nsystemd-resolve:x:193:\n"


@pytest.mark.parametrize("passwd, group, nproblems", [
    (PW, GR, 0),
    (PW.replace("sshd", "xsshd"), GR, 1),
    (PW, GR.replace("sshd", "xsshd"), 1),
    ("root:x:0:0::/root:/bin/bash\nsshd:x:74:74::/:/x\n", GR, 1),
    (PW, GR.replace("systemd-resolve", "other"), 1),
    # a comment mentioning sshd is not a user
    ("root:x:0:0::/:/x\n# sshd:x:1:1\nsystemd-a:x:1:1::/:/x\n",
     "root:x:0:\nsystemd-a:x:1:\nsshd:x:2:\n", 1),
])
def test_passwd_problems(tmp_path, passwd, group, nproblems):
    r = _root(tmp_path, passwd, group)
    etc = os.path.join(r, "etc")
    problems = rc.passwd_problems(
        rc.read_colon_file(os.path.join(etc, "passwd")),
        rc.read_colon_file(os.path.join(etc, "group")))
    assert len(problems) == nproblems, problems


def test_read_colon_file_rejects_a_malformed_line(tmp_path):
    p = tmp_path / "passwd"
    p.write_text("root:x:0:0\nbroken\n")
    with pytest.raises(ValueError):
        rc.read_colon_file(str(p))


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    mf = tmp_path / "m.tsv"
    manifest.write_manifest(ENTRIES, str(mf))
    monkeypatch.setattr(sys, "stdin", io.StringIO(GOOD))
    assert rc.main(["nevra-diff", str(mf)]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(GOOD + "x\t0\t1\t1\tnoarch\n"))
    assert rc.main(["nevra-diff", str(mf)]) == 1
    assert "extra   x-0:1-1.noarch" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("a\nb\nc\nd\n"))
    assert rc.main(["count", str(mf), "2"]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO("a\nb\nc\n"))
    assert rc.main(["count", str(mf), "2"]) == 1
    gh = tmp_path / "ghosts"
    gh.write_text(GHOSTS)
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        L("Mod", "/etc/machine-id") + NEW + L("Mod", "/etc/passwd") + NEW))
    assert rc.main(["verify-classify", str(gh)]) == 0
    out = capsys.readouterr().out
    assert "accepted 1 (Mod 1): rpm %ghost" in out
    monkeypatch.setattr(sys, "stdin", io.StringIO(L("Mod", "/etc/hostname")))
    assert rc.main(["verify-classify", str(gh)]) == 1
    assert "UNEXPLAINED Mod  /etc/hostname" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("2.5.9_git1\n"))
    assert rc.main(["version", "2.5.9"]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO("2.5.8\n"))
    assert rc.main(["version", "2.5.9"]) == 1
    r = _root(tmp_path, PW, GR)
    assert rc.main(["passwd-check", r]) == 0
    assert rc.main(["bogus"]) == 2


# ---- source-built names (6.9) -------------------------------------------------

def test_nevra_diff_excludes_a_source_built_name_the_rpmdb_does_not_hold():
    qa = "bash\t0\t5.3\t1.fc45\taarch64\n"
    assert rc.nevra_diff(ENTRIES, qa) == (["tzdata-2:2026a-1.fc45.noarch"], [])
    assert rc.nevra_diff(ENTRIES, qa, exclude={"tzdata"}) == ([], [])


def test_an_excluded_name_that_is_in_the_rpmdb_is_still_compared():
    # an exclusion only forgives a missing rpm, not a wrong one
    qa = GOOD.replace("2026a", "2026b")
    missing, extra = rc.nevra_diff(ENTRIES, qa, exclude={"tzdata"})
    assert extra == ["tzdata-2:2026b-1.fc45.noarch"]
    assert missing == ["tzdata-2:2026a-1.fc45.noarch"]


def test_cli_exclude(tmp_path, monkeypatch, capsys):
    mf = tmp_path / "m.tsv"
    manifest.write_manifest(ENTRIES, str(mf))
    qa = "bash\t0\t5.3\t1.fc45\taarch64\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(qa))
    assert rc.main(["nevra-diff", str(mf)]) == 1
    monkeypatch.setattr(sys, "stdin", io.StringIO(qa))
    assert rc.main(["nevra-diff", str(mf), "--exclude", "tzdata"]) == 0
    assert "excluded 1 source-built" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO(qa))
    assert rc.main(["nevra-diff", str(mf), "--exclude", "nope"]) == 1


def test_source_built_in_root_picks_names_conary_holds_without_an_rpm():
    # conary query --troves lists :rpm for a capsule, other components otherwise
    capsule = "zlib-ng-compat=2.3.3-1-1\n  zlib-ng-compat:rpm=2.3.3-1-1\n"
    built = "zlib-ng-compat=2.3.3-2-1\n  zlib-ng-compat:lib=2.3.3-2-1\n"
    assert rc.source_built_installed(capsule, "zlib-ng-compat") is False
    assert rc.source_built_installed(built, "zlib-ng-compat") is True
    assert rc.source_built_installed("", "zlib-ng-compat") is False


def test_ld_so_conf_content_check():
    assert rc.ld_so_conf_ok(SHIPPED_LD, SHIPPED_LD + "/usr/lib64\n")
    assert rc.ld_so_conf_ok(SHIPPED_LD.rstrip("\n"), SHIPPED_LD + "/usr/lib64\n")
    for bad in (SHIPPED_LD, "", SHIPPED_LD + "/usr/lib64\n/opt/x\n",
                SHIPPED_LD + "/opt/x\n", "/usr/lib64\n" + SHIPPED_LD,
                SHIPPED_LD + "/usr/lib64\n/usr/lib64\n"):
        assert not rc.ld_so_conf_ok(SHIPPED_LD, bad)


def test_ld_so_conf_is_accepted_only_when_the_root_checks_out():
    ok, bad = rc.classify_verify([("Mod", "/etc/ld.so.conf")], set(),
                                 allow_ld_so_conf=True)
    assert ok and not bad
    assert "ldconfig" in ok[0][2]
    # capsule-only root, or other content: not explained
    ok, bad = rc.classify_verify([("Mod", "/etc/ld.so.conf")], set())
    assert bad == [("Mod", "/etc/ld.so.conf")] and not ok
    ok, bad = rc.classify_verify([("Del", "/etc/ld.so.conf")], set(),
                                 allow_ld_so_conf=True)
    assert bad and not ok


def _classify(tmp_path, monkeypatch, capsys, actual, *extra):
    ghosts = tmp_path / "ghosts"
    ghosts.write_text("")
    shipped = tmp_path / "shipped"
    shipped.write_text(SHIPPED_LD)
    act = tmp_path / "actual"
    act.write_text(actual)
    args = ["verify-classify", str(ghosts)]
    if extra:
        args += ["--ld-so-conf", str(shipped), str(act)]
    monkeypatch.setattr(sys, "stdin", io.StringIO(LD_SO_CONF_MOD))
    code = rc.main(args)
    capsys.readouterr()
    return code


def test_cli_ld_so_conf_accepted_and_rejected(tmp_path, monkeypatch, capsys):
    good = SHIPPED_LD + "/usr/lib64\n"
    assert _classify(tmp_path, monkeypatch, capsys, good, "x") == 0
    assert _classify(tmp_path, monkeypatch, capsys, good + "/evil\n", "x") == 1
    # no source-built trove in the root: the option is not given
    assert _classify(tmp_path, monkeypatch, capsys, good) == 1


def test_require_source_built_reports_names_missing_from_the_root(
        monkeypatch, capsys):
    assert rc.missing_source_built("zlib-ng-compat\n", ["zlib-ng-compat"]) == []
    assert rc.missing_source_built("", ["zlib-ng-compat", "x"]) == [
        "zlib-ng-compat", "x"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("zlib-ng-compat\n"))
    assert rc.main(["require-source-built", "zlib-ng-compat"]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert rc.main(["require-source-built", "zlib-ng-compat"]) == 1
    assert "zlib-ng-compat is not installed" in capsys.readouterr().err


# captured from `conary query NAME --full-versions --root` of an installed root
CHRONY = "chrony=/repo.warrenlinux.org@warren:1-test/4.9-1-1\n"


@pytest.mark.parametrize("spec,query,ok", [
    ("chrony=repo.warrenlinux.org@warren:1-test/4.9-1-1", CHRONY, True),
    ("chrony", CHRONY, True),
    ("chrony=repo.warrenlinux.org@warren:1-test/4.9-2-1", CHRONY, False),
    ("chrony=repo.warrenlinux.org@warren:1/4.9-1-1", CHRONY, False),
    ("chrony", "", False),
    ("chrony", CHRONY + CHRONY, False),
    ("chrony", "chrony-devel=/a@b:c/1-1-1\n", False),
])
def test_pinned(spec, query, ok):
    assert (rc.pinned_problem(spec, query) is None) is ok
