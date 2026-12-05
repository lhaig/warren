"""commit-group.sh end to end against a scratch repository (needs the
container: conary at /src, policy at /policy).  Tiny rpmbuild capsules, one of
them named conary, a free port, state under tmp_path."""
import os
import subprocess

import pytest

import capsules
import manifest
from test_capsules import make_workdir
from test_commit_capsules import free_port, no_listener
from test_commit_capsules import run as run_capsules

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "commit-group.sh")


def run_group(work, boot, port, timeout=300):
    env = dict(os.environ, BOOT=str(boot), REPO_PORT=str(port))
    return subprocess.run(["bash", SCRIPT, str(work)], env=env,
                          capture_output=True, text=True, timeout=timeout)


def group_workdir(tmp_path, work, drop="conary"):
    """A work directory whose manifest is the capsule one without ``drop``."""
    gw = tmp_path / "gwork"
    gw.mkdir()
    entries = [e for e in manifest.read_manifest(str(work / "manifest.tsv"))
               if e.name != drop]
    manifest.write_manifest(entries, str(gw / "manifest.tsv"))
    return gw


def cooked(tmp_path, tiny_rpms, names, **kw):
    work = make_workdir(tmp_path, tiny_rpms, names, **kw)
    capsules.generate(str(work))
    boot = tmp_path / "boot"
    port = free_port()
    first = run_capsules(work, boot, port)
    assert first.returncode == 0, first.stderr
    return work, boot, port


@pytest.mark.slow
def test_group_cooks_verifies_and_the_rerun_skips(tmp_path, tiny_rpms):
    work, boot, port = cooked(tmp_path, tiny_rpms,
                              ["aaa-one", "bbb-two", "conary"])
    gw = group_workdir(tmp_path, work)

    first = run_group(gw, boot, port)
    assert first.returncode == 0, first.stderr
    assert "group-bootstrap members: 3 (2 capsules + conary)" in first.stdout
    assert "commit-group: cooked group-bootstrap=" in first.stdout
    recipe = (gw / "group-bootstrap" / "group-bootstrap.recipe").read_text()
    assert "r.add('aaa-one', 'localhost@bootstrap:fc45/1.0')" in recipe
    assert "r.add('conary', 'localhost@bootstrap:fc45/1.0')" in recipe
    # the closure was checked, not resolved quietly
    log = (boot / "logs" / "group.log").read_text()
    assert "Checking for dependency closure" in log
    assert "Resolving dependencies" not in log
    assert no_listener(port)

    second = run_group(gw, boot, port)
    assert second.returncode == 0, second.stderr
    assert "commit-group: skip, group-bootstrap=" in second.stdout
    assert "group-bootstrap members: 3 (2 capsules + conary)" in second.stdout
    assert no_listener(port)

    # the capsule stage still accepts the group on the label
    again = run_capsules(work, boot, port)
    assert again.returncode == 0, again.stderr
    assert "0 cooked, 3 skipped" in again.stdout


@pytest.mark.slow
def test_manifest_change_resyncs_the_group(tmp_path, tiny_rpms):
    work, boot, port = cooked(tmp_path, tiny_rpms,
                              ["aaa-one", "bbb-two", "conary"])
    assert run_group(group_workdir(tmp_path, work), boot, port).returncode == 0
    # a group over fewer capsules is another content: resync and recook
    work2 = tmp_path / "work2"
    work2.mkdir()
    entries = [e for e in manifest.read_manifest(str(work / "manifest.tsv"))
               if e.name not in ("conary", "bbb-two")]
    manifest.write_manifest(entries, str(work2 / "manifest.tsv"))
    second = run_group(work2, boot, port)
    # the cooked bbb-two is now an extra member of the label, not of the group
    assert second.returncode == 0, second.stderr
    assert "commit-group: resync" in second.stdout
    assert "group-bootstrap members: 2 (1 capsules + conary)" in second.stdout


@pytest.mark.slow
def test_unresolved_dependency_fails_the_cook_and_is_not_resolved(
        tmp_path, tiny_rpms):
    work, boot, port = cooked(
        tmp_path, tiny_rpms, ["aaa-one", "conary"],
        requires={"aaa-one": ["no-such-capability"]})
    gw = group_workdir(tmp_path, work)
    result = run_group(gw, boot, port)
    assert result.returncode != 0
    assert "FAILED group-bootstrap, log " in result.stderr
    log = (boot / "logs" / "group.log").read_text()
    assert "Dependency failure" in log
    assert "no-such-capability" in log
    assert no_listener(port)


@pytest.mark.slow
def test_no_conary_on_the_label_says_to_run_commit_conary(tmp_path,
                                                         tiny_rpms):
    work, boot, port = cooked(tmp_path, tiny_rpms, ["aaa-one"])
    result = run_group(work, boot, port)
    assert result.returncode != 0
    assert "commit-conary.sh" in result.stderr
    assert no_listener(port)


def test_usage_and_missing_manifest(tmp_path):
    env = dict(os.environ, BOOT=str(tmp_path / "boot"))
    r = subprocess.run(["bash", SCRIPT], env=env, capture_output=True,
                       text=True)
    assert r.returncode == 2 and "usage" in r.stderr
    r = subprocess.run(["bash", SCRIPT, str(tmp_path)], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2 and "no manifest" in r.stderr
