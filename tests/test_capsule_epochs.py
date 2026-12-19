"""capsule_epochs: the :rpm leaves of a label with their rpm epoch (a fake
repository client; the real query is read-only against the hosted repo)."""
import pytest

pytest.importorskip("conary")
import capsule_epochs  # noqa: E402


class Rev:
    def __init__(self, text):
        self.text = text

    def asString(self):
        return self.text


class Ver:
    def __init__(self, text):
        self.text = text

    def trailingRevision(self):
        return Rev(self.text)


class Rpm:
    def __init__(self, epoch):
        self._epoch = epoch

    def epoch(self):
        return self._epoch


class Info:
    def __init__(self, epoch, kind="rpm"):
        self.rpm = Rpm(epoch)
        self._kind = kind

    def type(self):
        return self._kind


class FakeRepos:
    def __init__(self, leaves, infos):
        self.leaves, self.infos, self.calls = leaves, infos, []

    def getTroveLeavesByLabel(self, query):
        self.calls.append(("leaves", query))
        return self.leaves

    def getTroveInfo(self, tag, tups):
        self.calls.append(("info", tag, list(tups)))
        return [self.infos[t[0]] for t in tups]


LABEL = "localhost@bootstrap:fc45-devel"


def test_lists_rpm_leaves_with_epoch_and_none_is_zero():
    leaves = {"make:rpm": {Ver("4.4.1-1-1"): [None]},
              "binutils:rpm": {Ver("2.47-1-1"): [None]},
              "make": {Ver("4.4.1-1-1"): [None]},
              "make:source": {Ver("4.4.1-1"): [None]}}
    repos = FakeRepos(leaves, {"make:rpm": Info(1), "binutils:rpm": Info(None)})
    assert capsule_epochs.capsule_epochs(repos, LABEL) == [
        ("binutils", "2.47", 0), ("make", "4.4.1", 1)]
    assert [c[0] for c in repos.calls] == ["leaves", "info"]
    assert sorted(t[0] for t in repos.calls[1][2]) == [
        "binutils:rpm", "make:rpm"]


def test_skips_troves_without_a_rpm_capsule():
    leaves = {"a:rpm": {Ver("1.0-1-1"): [None]}, "b:rpm": {Ver("1-1-1"): [None]}}
    repos = FakeRepos(leaves, {"a:rpm": None, "b:rpm": Info(3, kind="msi")})
    assert capsule_epochs.capsule_epochs(repos, LABEL) == []


def test_empty_label_makes_no_troveinfo_call():
    repos = FakeRepos({}, {})
    assert capsule_epochs.capsule_epochs(repos, LABEL) == []
    assert [c[0] for c in repos.calls] == ["leaves"]


def test_main_needs_exactly_one_argument(capsys):
    assert capsule_epochs.main([]) == 2


def test_lists_capsules_ignores_non_capsule_troves_and_other_labels():
    text = "conary=%s/2.5-1-1\ngroup-bootstrap=%s/1-1-1\nx=localhost@o:p/1-1-1\n"
    text = text % (LABEL, LABEL)
    assert not capsule_epochs.lists_capsules(text, LABEL)
    assert capsule_epochs.lists_capsules(text + "a=%s/1.0-1-1\n" % LABEL, LABEL)
    assert not capsule_epochs.lists_capsules("", LABEL)


def patch_client(monkeypatch, repos):
    class Client:
        def __init__(self, cfg):
            pass

        def getRepos(self):
            return repos

    monkeypatch.setattr(capsule_epochs.conarycfg, "ConaryConfiguration",
                        lambda *a: None)
    monkeypatch.setattr(capsule_epochs.conaryclient, "ConaryClient", Client)


def test_main_empty_answer_with_capsule_binaries_fails(tmp_path, monkeypatch,
                                                      capsys):
    patch_client(monkeypatch, FakeRepos({}, {}))
    rq = tmp_path / "rq.txt"
    rq.write_text("a=%s/1.0-1-1\n" % LABEL)
    assert capsule_epochs.main([LABEL, "--rq", str(rq)]) == 1
    assert "no :rpm leaves" in capsys.readouterr().err


def test_main_empty_answer_on_an_empty_label_is_fine(tmp_path, monkeypatch,
                                                    capsys):
    patch_client(monkeypatch, FakeRepos({}, {}))
    rq = tmp_path / "rq.txt"
    rq.write_text("")
    assert capsule_epochs.main([LABEL, "--rq", str(rq)]) == 0
    assert capsys.readouterr().out == ""


def test_main_prints_the_rows(monkeypatch, capsys):
    leaves = {"make:rpm": {Ver("4.4.1-1-1"): [None]}}
    patch_client(monkeypatch, FakeRepos(leaves, {"make:rpm": Info(1)}))
    assert capsule_epochs.main([LABEL]) == 0
    assert capsys.readouterr().out == "make\t4.4.1\t1\n"
