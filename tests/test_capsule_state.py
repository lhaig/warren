"""capsule_state: the resume decision and the manifest-vs-query comparison."""
import pytest

import capsule_state
import manifest

LABEL = "localhost@bootstrap:fc45"
SHA = "0" * 64


def E(name, version="1.0"):
    return manifest.Entry(name, "0", version, "1.fc45", "aarch64", SHA)


def rq(*lines):
    return "\n".join(lines) + "\n"


# ---- parse_rq ----------------------------------------------------------

def test_parse_rq_separates_binaries_and_sources():
    text = rq("a:source=%s/1.0-1" % LABEL, "a=%s/1.0-1-1" % LABEL,
              "b=%s/2.1~rc1-1-2" % LABEL)
    binaries, sources = capsule_state.parse_rq(text, LABEL)
    assert binaries == {"a": ["1.0"], "b": ["2.1~rc1"]}
    assert sources == {"a": ["1.0"]}


def test_parse_rq_ignores_other_labels_components_and_blank_lines():
    text = rq("",
              "a=localhost@other:x/1.0-1-1",
              "a:runtime=%s/1.0-1-1" % LABEL,
              "c=%s/3-1-1" % LABEL)
    binaries, sources = capsule_state.parse_rq(text, LABEL)
    assert binaries == {"c": ["3"]}
    assert sources == {}


def test_parse_rq_keeps_duplicates():
    text = rq("a=%s/1.0-1-1" % LABEL, "a=%s/1.1-1-1" % LABEL)
    binaries, _ = capsule_state.parse_rq(text, LABEL)
    assert binaries == {"a": ["1.0", "1.1"]}


@pytest.mark.parametrize("line", ["garbage", "a=%s/1.0" % LABEL,
                                  "a=%s/1-2-3-4" % LABEL])
def test_parse_rq_rejects_unparsable_lines(line):
    with pytest.raises(ValueError):
        capsule_state.parse_rq(line + "\n", LABEL)


# ---- the resume decision ---------------------------------------------------

STATES = [
    # (binaries, sources, wanted action)
    ({}, {}, "full"),
    ({"a": ["1.0"]}, {"a": ["1.0"]}, "skip"),
    ({"a": ["1.0"]}, {}, "skip"),                      # source never needed
    ({}, {"a": ["1.0"]}, "cook"),                      # killed before the cook
    ({"a": ["0.9"]}, {"a": ["1.0"]}, "cook"),          # old binary, new source
    ({"a": ["0.9"]}, {"a": ["0.9"]}, "resync"),        # version bump
    ({}, {"a": ["0.9"]}, "resync"),
    ({"a": ["0.9", "1.0"]}, {"a": ["1.0"]}, "skip"),
    ({"b": ["1.0"]}, {"b": ["1.0"]}, "full"),          # other package only
]


@pytest.mark.parametrize("binaries,sources,action", STATES)
def test_decide(binaries, sources, action):
    assert capsule_state.decide("a", "1.0", binaries, sources) == action


def test_plan_uses_the_mapped_conary_version():
    entries = [E("a", "1.0^git1"), E("b")]
    text = rq("a=%s/1.0_git1-1-1" % LABEL)
    assert capsule_state.plan(entries, text, LABEL) == [
        ("a", "1.0_git1", "skip"), ("b", "1.0", "full")]


# ---- a release-only change of the same upstream version ---------------------

def E2(name, version="1.0", release="1.fc45"):
    return manifest.Entry(name, "0", version, release, "aarch64", SHA)


def files(*names):
    """rq --ls output of sources: top-level files, then package paths."""
    out = []
    for n in names:
        out += [n, n.rsplit("-", 2)[0] + ".recipe", "/usr/bin/x"]
    return "\n".join(out) + "\n"


def test_parse_rpm_files_maps_names_and_ignores_paths():
    text = files("glibc-2.44-2.fc45.aarch64.rpm",
                 "glibc-common-2.44-2.fc45.aarch64.rpm",
                 "ca-certificates-2026.2-1.fc45.noarch.rpm")
    assert capsule_state.parse_rpm_files(text) == {
        "glibc": {"glibc-2.44-2.fc45.aarch64.rpm"},
        "glibc-common": {"glibc-common-2.44-2.fc45.aarch64.rpm"},
        "ca-certificates": {"ca-certificates-2026.2-1.fc45.noarch.rpm"}}


PLAN_RQ = rq("a:source=%s/1.0-1" % LABEL, "a=%s/1.0-1-1" % LABEL)


def test_plan_release_bump_resyncs():
    old = files("a-1.0-1.fc45.aarch64.rpm")
    got = capsule_state.plan([E2("a", release="2.fc45")], PLAN_RQ, LABEL, old)
    assert got == [("a", "1.0", "resync")]


def test_plan_identical_nevra_skips():
    cur = files("a-1.0-1.fc45.aarch64.rpm")
    got = capsule_state.plan([E2("a")], PLAN_RQ, LABEL, cur)
    assert got == [("a", "1.0", "skip")]


def test_plan_without_file_listing_keeps_the_version_only_decision():
    got = capsule_state.plan([E2("a", release="2.fc45")], PLAN_RQ, LABEL)
    assert got == [("a", "1.0", "skip")]


def test_plan_resynced_source_without_new_binary_cooks():
    # killed between the commit of the new release and its cook
    text = rq("a:source=%s/1.0-2" % LABEL, "a=%s/1.0-1-1" % LABEL)
    cur = files("a-1.0-2.fc45.aarch64.rpm")
    got = capsule_state.plan([E2("a", release="2.fc45")], text, LABEL, cur)
    assert got == [("a", "1.0", "cook")]


def test_plan_resynced_and_cooked_skips():
    text = rq("a:source=%s/1.0-2" % LABEL, "a=%s/1.0-2-1" % LABEL)
    cur = files("a-1.0-2.fc45.aarch64.rpm")
    got = capsule_state.plan([E2("a", release="2.fc45")], text, LABEL, cur)
    assert got == [("a", "1.0", "skip")]


def test_plan_version_change_resyncs_and_epoch_alone_is_not_visible():
    old = files("a-1.0-1.fc45.aarch64.rpm")
    e = manifest.Entry("a", "1", "1.0", "1.fc45", "aarch64", SHA)
    # the rpm file name carries no epoch: an epoch-only change is not seen
    assert capsule_state.plan([e], PLAN_RQ, LABEL, old) == [("a", "1.0", "skip")]
    got = capsule_state.plan([E2("a", "1.1")], PLAN_RQ, LABEL, old)
    assert got == [("a", "1.1", "resync")]


def test_plan_source_built_name_is_never_resynced():
    # the latest binary is the source build 1.0-2-1 (no :rpm needed to tell:
    # it is in the source-built list), its source holds a recipe and a tarball
    text = rq("s:source=%s/1.0-2" % LABEL, "s=%s/1.0-2-1" % LABEL)
    got = capsule_state.plan([E2("s", release="9.fc45")], text, LABEL,
                             files("s-1.0-1.fc45.aarch64.rpm"),
                             source_built={"s"})
    assert got == [("s", "1.0", "skip")]
    # and without an rpm in the latest source there is nothing to compare
    got = capsule_state.plan([E2("s", release="9.fc45")], text, LABEL,
                             "1.0.tar.gz\ns.recipe\n/usr/lib/x\n")
    assert got == [("s", "1.0", "skip")]


def test_plan_source_built_upstream_bump_is_held_not_resynced():
    # the manifest moved to 1.1; the label holds the source build of 1.0
    text = rq("s:source=%s/1.0-2" % LABEL, "s=%s/1.0-2-1" % LABEL)
    no_rpm = "1.0.tar.gz\ns.recipe\n/usr/lib/x\n"
    for listing in (no_rpm, None):
        got = capsule_state.plan([E2("s", "1.1")], text, LABEL, listing,
                                 source_built={"s"})
        assert got == [("s", "1.1", "hold")]


def test_plan_source_built_name_with_only_a_capsule_still_resyncs():
    # local mode, or before the source stage: the capsule is all there is
    text = rq("s:source=%s/1.0-1" % LABEL, "s=%s/1.0-1-1" % LABEL)
    got = capsule_state.plan([E2("s", "1.1")], text, LABEL,
                             files("s-1.0-1.fc45.aarch64.rpm"),
                             source_built={"s"})
    assert got == [("s", "1.1", "resync")]
    got = capsule_state.plan([E2("s", "1.1")], "", LABEL, "",
                             source_built={"s"})
    assert got == [("s", "1.1", "full")]


def test_cli_plan_prints_hold(tmp_path, capsys, monkeypatch):
    import io
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest([E2("s", "1.1")], m)
    f = tmp_path / "files.txt"
    f.write_text("s.recipe\n")
    sb = tmp_path / "sb.txt"
    sb.write_text("s\n")
    monkeypatch.setattr("sys.stdin", io.StringIO(
        rq("s:source=%s/1.0-2" % LABEL, "s=%s/1.0-2-1" % LABEL)))
    assert capsule_state.main(["plan", str(m), LABEL, "--files", str(f),
                               "--source-built", str(sb)]) == 0
    assert capsys.readouterr().out == "s\t1.1\thold\n"


def test_cli_plan_with_files_and_source_built(tmp_path, capsys, monkeypatch):
    import io
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest([E2("a", release="2.fc45"),
                             E2("s", release="9.fc45")], m)
    f = tmp_path / "files.txt"
    f.write_text(files("a-1.0-1.fc45.aarch64.rpm", "s-1.0-1.fc45.aarch64.rpm"))
    sb = tmp_path / "source-built.txt"
    sb.write_text("s   # built from source\n")
    text = rq("a:source=%s/1.0-1" % LABEL, "a=%s/1.0-1-1" % LABEL,
              "s:source=%s/1.0-2" % LABEL, "s=%s/1.0-2-1" % LABEL)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert capsule_state.main(["plan", str(m), LABEL, "--files", str(f),
                               "--source-built", str(sb)]) == 0
    assert capsys.readouterr().out == "a\t1.0\tresync\ns\t1.0\tskip\n"


# ---- manifest vs query -----------------------------------------------------

def test_verify_ok_ignores_sources_and_components():
    entries = [E("a"), E("b")]
    text = rq("a:source=%s/1.0-1" % LABEL, "a=%s/1.0-1-1" % LABEL,
              "b=%s/1.0-1-1" % LABEL, "b:runtime=%s/1.0-1-1" % LABEL)
    assert capsule_state.verify(entries, text, LABEL) == (2, [])


def test_verify_reports_missing_extra_duplicate_and_version():
    entries = [E("a"), E("b"), E("c")]
    text = rq("a=%s/1.0-1-1" % LABEL,
              "a=%s/1.0-1-2" % LABEL,          # duplicate
              "c=%s/9.9-1-1" % LABEL,          # wrong version
              "z=%s/1.0-1-1" % LABEL)          # extra
    count, problems = capsule_state.verify(entries, text, LABEL)
    assert count == 3
    joined = "\n".join(problems)
    assert "missing: b" in joined
    assert "extra: z" in joined
    assert "duplicate: a" in joined
    assert "version: c" in joined


def test_verify_count_must_equal_manifest_lines():
    count, problems = capsule_state.verify([E("a")], "", LABEL)
    assert count == 0 and problems == ["missing: a"]


# ---- warnings --------------------------------------------------------------

def test_count_warnings_by_class(tmp_path):
    # cvc redraws "Running policy" progress with \r: a warning can follow it
    (tmp_path / "a.log").write_text(
        "warning: EnforceSonameBuildRequirements: x\n"
        "Running policy: Y   \rwarning: EnforceSonameBuildRequirements: y\n"
        "warning: dependency 'kernel(x)' is expected to have a hash\n"
        "warning: Other thing without a class\n"
        "noise warning: not at start\n")
    (tmp_path / "b.log").write_text("warning: NonLSBPaths: p\n")
    counts = capsule_state.count_warnings([str(tmp_path / "a.log"),
                                           str(tmp_path / "b.log")])
    assert counts == {"EnforceSonameBuildRequirements": 2, "NonLSBPaths": 1,
                      "kernel() dependency without hash version": 1,
                      "(unclassified)": 1}


# ---- the command line ----------------------------------------------------

def test_cli_plan_and_verify(tmp_path, capsys, monkeypatch):
    import io
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest([E("a"), E("b")], m)
    monkeypatch.setattr("sys.stdin", io.StringIO(rq("a=%s/1.0-1-1" % LABEL)))
    assert capsule_state.main(["plan", str(m), LABEL]) == 0
    assert capsys.readouterr().out == "a\t1.0\tskip\nb\t1.0\tfull\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(rq("a=%s/1.0-1-1" % LABEL)))
    assert capsule_state.main(["verify", str(m), LABEL]) == 1
    out = capsys.readouterr()
    assert "missing: b" in out.err


def test_cli_verify_accepts_conary_by_default_and_reports_other_extras(
        tmp_path, capsys, monkeypatch):
    import io
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest([E("a")], m)
    text = rq("a=%s/1.0-1-1" % LABEL, "conary=%s/2.5.9_gitabc-1-1" % LABEL)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert capsule_state.main(["verify", str(m), LABEL]) == 0
    assert "capsule troves on %s: 1, manifest lines: 1" % LABEL \
        in capsys.readouterr().out
    text += "intruder=%s/1-1-1\n" % LABEL
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert capsule_state.main(["verify", str(m), LABEL]) == 1
    assert "extra: intruder" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert capsule_state.main(["verify", str(m), LABEL, "intruder"]) == 0


def test_group_bootstrap_is_a_non_capsule_trove():
    assert "group-bootstrap" in capsule_state.NON_CAPSULE
    assert "conary" in capsule_state.NON_CAPSULE


def test_cli_verify_accepts_the_cooked_group_by_default(
        tmp_path, capsys, monkeypatch):
    import io
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest([E("a")], m)
    text = rq("a=%s/1.0-1-1" % LABEL, "group-bootstrap=%s/fc45_x-1-1" % LABEL)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert capsule_state.main(["verify", str(m), LABEL]) == 0
    assert "capsule troves on %s: 1, manifest lines: 1" % LABEL \
        in capsys.readouterr().out
