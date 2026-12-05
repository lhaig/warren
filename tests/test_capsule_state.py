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
