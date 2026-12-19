"""capsule_state sees an epoch-only change (rpm file names carry no epoch)."""
import pytest

import capsule_state
import manifest

LABEL = "localhost@bootstrap:fc45"
SHA = "0" * 64


def E(name, epoch="2", version="1.0"):
    return manifest.Entry(name, epoch, version, "1.fc45", "aarch64", SHA)


def rq(*lines):
    return "\n".join(lines) + "\n"


def label_has(name, version="1.0"):
    return rq("%s:source=%s/%s-1" % (name, LABEL, version),
              "%s=%s/%s-1-1" % (name, LABEL, version))


def files_of(e):
    return manifest.filename(e) + "\n"


# ---- parse_epochs ------------------------------------------------------

def test_parse_epochs_reads_name_version_epoch():
    text = "a\t1.0\t1\nb\t2.1~rc1\t0\n\n"
    assert capsule_state.parse_epochs(text) == {"a": ("1.0", "1"),
                                                "b": ("2.1~rc1", "0")}


def test_parse_epochs_rejects_a_bad_line():
    with pytest.raises(ValueError):
        capsule_state.parse_epochs("a\t1.0\n")


# ---- plan --------------------------------------------------------------

def test_parse_epochs_rejects_a_name_listed_twice():
    # two :rpm leaves for one name: keeping either could skip the check
    with pytest.raises(ValueError):
        capsule_state.parse_epochs("a\t1.0\t1\na\t2.0\t2\n")


def plan(e, epochs, rq_text=None):
    return capsule_state.plan([e], rq_text or label_has(e.name), LABEL,
                              files_of(e), epochs_text=epochs)


def test_epoch_only_change_is_resync():
    assert plan(E("a", "2"), "a\t1.0\t1\n") == [("a", "1.0", "resync")]


def test_matching_epoch_skips():
    assert plan(E("a", "2"), "a\t1.0\t2\n") == [("a", "1.0", "skip")]


def test_epoch_zero_manifest_matches_label_zero():
    assert plan(E("a", "0"), "a\t1.0\t0\n") == [("a", "1.0", "skip")]


def test_epoch_nonzero_manifest_against_label_zero_is_resync():
    assert plan(E("a", "1"), "a\t1.0\t0\n") == [("a", "1.0", "resync")]


def test_name_missing_from_epochs_is_not_compared():
    assert plan(E("a", "2"), "other\t1.0\t1\n") == [("a", "1.0", "skip")]


def test_no_epochs_input_keeps_the_old_behaviour():
    assert plan(E("a", "2"), None) == [("a", "1.0", "skip")]


def test_epoch_of_another_version_is_not_compared():
    # the label's :rpm is older: the version difference decides, not the epoch
    got = plan(E("a", "2", "1.1"), "a\t1.0\t1\n", label_has("a", "1.0"))
    assert got == [("a", "1.1", "resync")]


def test_stale_binary_stays_cook_on_an_epoch_mismatch():
    text = rq("a:source=%s/1.0-2" % LABEL, "a=%s/1.0-1-1" % LABEL)
    assert plan(E("a", "2"), "a\t1.0\t1\n", text) == [("a", "1.0", "cook")]


# ---- verify ------------------------------------------------------------

def test_verify_fails_on_an_epoch_mismatch():
    count, problems = capsule_state.verify(
        [E("a", "2")], label_has("a"), LABEL, epochs_text="a\t1.0\t1\n")
    assert count == 1
    assert problems == ["epoch: a has 1, manifest says 2"]


def test_verify_passes_on_a_match_and_on_a_missing_name():
    for epochs in ("a\t1.0\t2\n", "other\t1.0\t1\n", None):
        assert capsule_state.verify([E("a", "2")], label_has("a"), LABEL,
                                    epochs_text=epochs)[1] == []


def test_verify_adds_no_epoch_problem_for_another_version():
    _, problems = capsule_state.verify(
        [E("a", "2", "1.1")], label_has("a", "1.0"), LABEL,
        epochs_text="a\t1.0\t1\n")
    assert problems == ["version: a has ['1.0'], manifest says 1.1"]


# ---- main --------------------------------------------------------------

def run_main(tmp_path, monkeypatch, capsys, sub, epochs, *rest):
    e = E("a", "2")
    mf = tmp_path / "m.tsv"
    manifest.write_manifest([e], str(mf))
    ep = tmp_path / "epochs.txt"
    ep.write_text(epochs)
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(label_has("a")))
    args = [sub, str(mf), LABEL, *rest, "--epochs", str(ep)]
    if sub == "verify":
        args = [sub, str(mf), LABEL, "--epochs", str(ep), *rest]
    code = capsule_state.main(args)
    return code, capsys.readouterr()


def test_main_verify_exits_1_on_an_epoch_mismatch(tmp_path, monkeypatch,
                                                  capsys):
    code, out = run_main(tmp_path, monkeypatch, capsys, "verify",
                         "a\t1.0\t1\n")
    assert code == 1
    assert "epoch: a has 1, manifest says 2" in out.err


def test_main_verify_passes_on_a_match(tmp_path, monkeypatch, capsys):
    code, _ = run_main(tmp_path, monkeypatch, capsys, "verify", "a\t1.0\t2\n")
    assert code == 0


def test_main_plan_takes_epochs(tmp_path, monkeypatch, capsys):
    files = tmp_path / "files.txt"
    files.write_text(files_of(E("a", "2")))
    code, out = run_main(tmp_path, monkeypatch, capsys, "plan", "a\t1.0\t1\n",
                         "--files", str(files))
    assert code == 0
    assert out.out == "a\t1.0\tresync\n"


def test_main_verify_epochs_before_extra_names(tmp_path, monkeypatch, capsys):
    code, _ = run_main(tmp_path, monkeypatch, capsys, "verify", "a\t1.0\t2\n",
                       "some-extra")
    assert code == 0


def test_main_rejects_epochs_without_a_file(capsys):
    assert capsule_state.main(["verify", "m", LABEL, "--epochs"]) == 2
