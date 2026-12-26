"""service_group.py and commit-test-group.sh: the pins, the recipe, the member
check, and that a dry run commits nothing.

The shell script runs against a stub lib/repo.sh with rq output captured from
the hosted repository.  The group recipe itself is cooked from two tiny
packages in an in-process scratch repository (scratch_conary.py), so that the
dependency and path conflict checks are seen to refuse.
"""
import os

import pytest

import scratch_conary
import service_group as sg
import source_state
from script_stub import HERE, run_copy, script_copy

SERVICES = ("# comment\nwarren-tag-handlers\nwarren-test-service test\n"
            "chrony\n")
TEST = "repo.warrenlinux.org@warren:1-test"
BASE = "group-bootstrap"
# `conary rq NAME=LABEL --full-versions` of the hosted repository
RQ = {
    BASE: "group-bootstrap=/localhost@bootstrap:fc45/fc45_1af4f4bbd959-1-1\n",
    "warren-tag-handlers": "warren-tag-handlers=/%s/1.0-2-1\n" % TEST,
    "warren-test-service": "warren-test-service=/%s/6-1-1\n" % TEST,
    "chrony": "chrony=/%s/4.9-1-1\n" % TEST,
}
PINS = [
    (BASE, "localhost@bootstrap:fc45", "fc45_1af4f4bbd959-1-1"),
    ("warren-tag-handlers", TEST, "1.0-2-1"),
    ("warren-test-service", TEST, "6-1-1"),
    ("chrony", TEST, "4.9-1-1"),
]


def write_rq(directory, rq=RQ):
    for name, text in rq.items():
        (directory / ("rq-%s.txt" % name)).write_text(text)


def test_members_are_group_bootstrap_and_every_package_of_services_txt():
    with open(os.path.join(HERE, "services.txt")) as f:
        text = f.read()
    names = [n for n, _ in source_state.read_stage_list(text, "test")]
    assert sg.members(text) == ([(BASE, "localhost@bootstrap:fc45")]
                                + [(n, TEST) for n in names])


def test_pins_recipe_and_version(tmp_path):
    write_rq(tmp_path)
    assert sg.pins(SERVICES, str(tmp_path)) == PINS
    recipe = sg.render_recipe(PINS)
    for name, label, full in PINS:
        assert "r.add(%r, %r)" % (name, "%s/%s" % (label, full)) in recipe
    for setting in ("autoResolve = False", "depCheck = True",
                    "checkPathConflicts = True"):
        assert "    %s\n" % setting in recipe
    version = sg.group_version(PINS)
    assert version.startswith("test_") and len(version) == 17
    assert "-" not in version and "version = %r" % version in recipe
    newer = PINS[:-1] + [("chrony", TEST, "4.9-1-2")]
    assert sg.group_version(newer) != version


@pytest.mark.parametrize("text", [
    "",
    "chrony was not found on path %s\n" % TEST,
    "chrony=/%s/4.9-1-1\nchrony=/%s/4.9-2-1\n" % (TEST, TEST),
    "chrony=/repo.warrenlinux.org@warren:1/4.9-1-1\n",
    "chrony=/%s/4.9-1\n" % TEST,
    "chrony=4.9-1-1\n",
], ids=["nothing", "message", "two", "label", "source-version", "short"])
def test_pin_refuses_anything_but_one_binary(text):
    with pytest.raises(ValueError):
        sg.pin(text, "chrony", TEST)


def test_extras_leaves_out_group_bootstrap():
    assert sg.extras(PINS).splitlines() == [sg.GROUP_NAME] + [
        "%s=%s/%s" % p for p in PINS[1:]]


# the shape of `conary rq GROUP=LABEL --troves --full-versions`
def troves(pins):
    return "group-warren-test=/%s/test_1-1-1\n" % TEST + "".join(
        "  %s=/%s/%s\n" % p for p in pins)


@pytest.mark.parametrize("members,problem", [
    (PINS, None),
    (PINS[1:], "missing: group-bootstrap"),
    (PINS + [("x", TEST, "1-1-1")], "extra: x"),
    (PINS[:-1] + [("chrony", TEST, "4.9-2-1")], "extra: chrony"),
    (PINS + PINS[-1:], "duplicate"),
])
def test_verify(members, problem):
    problems = sg.verify(PINS, troves(members))
    if problem is None:
        assert problems == []
    else:
        assert any(p.startswith(problem) for p in problems), problems


def test_verify_wants_the_group_line():
    with pytest.raises(ValueError):
        sg.verify(PINS, "")


# --- commit-test-group.sh -----------------------------------------------------

STUB_REPO = r'''
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "rq --labels") cat "$BOOT/stub-labels.txt" ;;
    "rq group-warren-test=repo.warrenlinux.org@warren:1-test --troves --full-versions")
        cat "$BOOT/stub-group-troves.txt" ;;
    "rq "*" --full-versions") cat "$BOOT/stub-rq/${2%%=*}" ;;
    *) return 99 ;;
    esac
}
repo_cvc() {
    _log repo_cvc "$@" "label=$REPO_LABEL mode=$REPO_MODE"
    [ "$1" != "${FAIL_CVC:-}" ] || return 1
    case "$*" in
    "cook ./group-warren-test.recipe")
        v=$(sed -n "s/^    version = '\(.*\)'$/\1/p" group-warren-test.recipe)
        echo ccs > "group-warren-test-$v.ccs" ;;
    esac
}
'''


def run_script(tmp_path, labels="", rq=RQ, members=None, **env):
    w = script_copy(tmp_path, "commit-test-group.sh", STUB_REPO,
                    links=("service_group.py", "group_state.py",
                           "source_state.py", "capsules.py", "manifest.py"))
    (w / "services.txt").write_text(SERVICES)
    work = tmp_path / "work"
    work.mkdir()
    boot = tmp_path / "boot"
    (boot / "stub-rq").mkdir(parents=True)
    for name, text in rq.items():
        (boot / "stub-rq" / name).write_text(text)
    (boot / "stub-labels.txt").write_text(labels)
    (boot / "stub-group-troves.txt").write_text(
        troves(PINS) if members is None else members)
    env.setdefault("DRY_DIR", str(tmp_path / "dry"))
    env.setdefault("REPO_LABEL", "localhost@bootstrap:fc45")    # ignored
    p, calls = run_copy(w, "commit-test-group.sh", boot, [work], **env)
    cvc = [c.split(" label=")[0] for c in calls.splitlines()
           if c.startswith("repo_cvc ")]
    return p, calls, cvc


def test_dry_run_cooks_the_file_and_commits_nothing(tmp_path):
    p, calls, cvc = run_script(tmp_path, DRY_RUN="1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert cvc == ["repo_cvc cook ./group-warren-test.recipe"]
    assert "label=%s mode=hosted" % TEST in calls
    assert (tmp_path / "dry" / "group-warren-test.ccs").read_text() == "ccs\n"
    out = tmp_path / "work" / "group-warren-test"
    assert (out / "extras.txt").read_text() == sg.extras(PINS)
    assert (out / "group-warren-test.recipe").read_text() == \
        sg.render_recipe(PINS)


def test_failed_dry_run_leaves_no_old_changeset(tmp_path):
    (tmp_path / "dry").mkdir()
    (tmp_path / "dry" / "group-warren-test.ccs").write_text("old")
    p, _, cvc = run_script(tmp_path, DRY_RUN="1", FAIL_CVC="cook")
    assert p.returncode == 1 and "FAILED group-warren-test" in p.stderr
    assert not (tmp_path / "dry" / "group-warren-test.ccs").exists()


@pytest.mark.parametrize("value", ["yes", "true", "2", " 1"])
def test_any_other_dry_run_value_is_refused(tmp_path, value):
    p, calls, _ = run_script(tmp_path, DRY_RUN=value)
    assert p.returncode == 2 and calls == ""


def test_commit_of_a_new_group(tmp_path):
    p, calls, cvc = run_script(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert [c.split()[1] for c in cvc] == ["newpkg", "commit", "cook"]
    assert cvc[-1] == "repo_cvc cook group-warren-test"
    assert "group-warren-test members: 4" in p.stdout


def test_the_same_content_is_skipped(tmp_path):
    version = sg.group_version(PINS)
    labels = ("group-warren-test:source=%s/%s-1\n"
              "group-warren-test=%s/%s-1-1\n" % (TEST, version, TEST, version))
    p, _, cvc = run_script(tmp_path, labels=labels)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "commit-test-group: skip" in p.stdout and cvc == []


def test_a_skipped_group_with_other_members_fails(tmp_path):
    version = sg.group_version(PINS)
    labels = ("group-warren-test:source=%s/%s-1\n"
              "group-warren-test=%s/%s-1-1\n" % (TEST, version, TEST, version))
    p, _, _ = run_script(tmp_path, labels=labels, members=troves(PINS[1:]))
    assert p.returncode == 1
    assert "members do not match the pins" in p.stderr


def test_wrong_members_after_the_cook_fail(tmp_path):
    p, _, _ = run_script(tmp_path, members=troves(PINS[:-1]))
    assert p.returncode == 1
    assert "members do not match the pins" in p.stderr


def test_a_name_without_a_binary_stops_before_cvc(tmp_path):
    rq = dict(RQ, chrony="")
    p, _, cvc = run_script(tmp_path, rq=rq)
    assert p.returncode == 1 and cvc == []


# --- the cooked recipe --------------------------------------------------------

def package(name, path, contents, requires=None):
    body = [scratch_conary.create(path, contents)]
    if requires:
        body.append("r.Requires(%r, %r)" % (requires, path))
    return (name, "1", body)


@pytest.mark.parametrize("second,refused", [
    (package("two", "/etc/two", "2\n"), None),
    (package("two", "/etc/one", "2\n"), "conflict"),
    (package("two", "/etc/two", "2\n", requires="file: /usr/bin/absent"),
     "unresolved dependencies"),
], ids=["ok", "path-conflict", "dependency"])
def test_the_recipe_refuses_conflicts_and_unmet_dependencies(tmp_path, second,
                                                             refused):
    label = scratch_conary.LABEL
    recipe = sg.render_recipe([("one", label, "1-1-1"), ("two", label, "1-1-1")],
                              label)
    result = scratch_conary.run(
        tmp_path, {}, packages=[package("one", "/etc/one", "1\n"), second],
        groups=[], rendered=[("group-warren-test.recipe", sg.group_version([], label),
                              recipe)])
    if "skip" in result:
        pytest.skip(result["skip"])
    error = result["rendered"]["group-warren-test.recipe"]
    if refused is None:
        assert error is None
    else:
        assert error and refused in error
