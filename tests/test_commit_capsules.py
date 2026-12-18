"""commit-capsules.sh end to end against a scratch repository (needs the
container: conary at /src, policy at /policy).  Two tiny rpmbuild capsules,
one with a broken recipe, a free port, state under tmp_path."""
import os
import socket
import subprocess

import pytest

import capsules
from test_capsules import make_workdir

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "commit-capsules.sh")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(work, boot, port, timeout=300):
    env = dict(os.environ, BOOT=str(boot), REPO_PORT=str(port))
    return subprocess.run(["bash", SCRIPT, str(work)], env=env,
                          capture_output=True, text=True, timeout=timeout)


def no_listener(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) != 0


@pytest.mark.slow
def test_broken_recipe_stops_naming_package_and_rerun_resumes(
        tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["aaa-ok", "bbb-broken"])
    capsules.generate(str(work))
    broken = work / "recipes" / "bbb-broken" / "bbb-broken.recipe"
    good = broken.read_text()
    broken.write_text(good + "\nthis is not python (\n")
    boot = tmp_path / "boot"
    port = free_port()

    first = run(work, boot, port)
    assert first.returncode != 0
    assert "FAILED bbb-broken, log " in first.stderr
    assert str(boot / "logs" / "bbb-broken.log") in first.stderr
    assert "FAILED aaa-ok" not in first.stderr
    assert no_listener(port), "the server must be stopped on exit"
    assert (boot / "logs" / "bbb-broken.log").stat().st_size > 0

    broken.write_text(good)
    second = run(work, boot, port)
    assert second.returncode == 0, second.stderr
    # aaa-ok was cooked by the first run: one cooked, one skipped
    assert "1 cooked, 1 skipped" in second.stdout
    assert "capsule troves on localhost@bootstrap:fc45: 2, manifest lines: 2" \
        in second.stdout
    assert no_listener(port)

    third = run(work, boot, port)
    assert third.returncode == 0
    assert "0 cooked, 2 skipped" in third.stdout


@pytest.mark.slow
def test_port_in_use_is_refused(tmp_path, tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["aaa-ok"])
    capsules.generate(str(work))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        result = run(work, tmp_path / "boot", port)
    assert result.returncode != 0
    assert "already in use" in result.stderr


def test_config_rendering(tmp_path):
    boot = tmp_path / "boot"
    script = '. "$1/lib/repo.sh"; repo_init'
    env = dict(os.environ, BOOT=str(boot), REPO_PORT="4321",
               REPO_LABEL="localhost@x:y", REPO_ARCH="aarch64")
    subprocess.run(["bash", "-c", script, "bash", HERE], env=env, check=True,
                   capture_output=True)
    rc = (boot / "conaryrc").read_text()
    assert "buildLabel        localhost@x:y\n" in rc
    assert "installLabelPath  localhost@x:y\n" in rc
    assert "buildFlavor       is: aarch64\n" in rc
    assert "repositoryMap     localhost http://127.0.0.1:4321/conary/\n" in rc
    assert "defaultMacros     /src/config/macros\n" in rc
    assert "archDirs          %s/etc/arch\n" % boot in rc
    assert (boot / "home" / ".conaryrc").resolve() == (boot / "conaryrc")
    server = (boot / "serverrc").read_text()
    assert "port              4321\n" in server
    assert "repositoryDB      sqlite %s/repo/sqldb\n" % boot in server
    # the arch directory is the checkout's, minus its Makefile
    arch = os.listdir(str(boot / "etc" / "arch"))
    assert arch and "Makefile" not in arch
    assert "Makefile" in os.listdir("/src/config/arch")
    assert oct((boot / "conaryrc").stat().st_mode & 0o777) == "0o600"
    # rerun keeps the password and the user
    pw = (boot / "etc" / "password").read_text()
    subprocess.run(["bash", "-c", script, "bash", HERE], env=env, check=True,
                   capture_output=True)
    assert (boot / "etc" / "password").read_text() == pw


def start(work, boot, port):
    env = dict(os.environ, BOOT=str(boot), REPO_PORT=str(port))
    return subprocess.Popen(["bash", SCRIPT, str(work)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)


def wait_for_line(proc, text, timeout=120):
    import time
    deadline = time.time() + timeout
    seen = []
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        seen.append(line)
        if text in line:
            return seen
    raise AssertionError("no %r in %r" % (text, seen))


@pytest.mark.slow
@pytest.mark.parametrize("sig,code", [("SIGTERM", 143), ("SIGINT", 130),
                                      ("SIGKILL", -9)])
def test_killed_midway_then_rerun_resumes(tmp_path, tiny_rpms, sig, code):
    import signal
    import time
    names = ["p%d-ok" % i for i in range(1, 5)]
    work = make_workdir(tmp_path, tiny_rpms, names)
    capsules.generate(str(work))
    boot = tmp_path / "boot"
    port = free_port()

    proc = start(work, boot, port)
    wait_for_line(proc, "[2/4]")
    os.kill(proc.pid, getattr(signal, sig))      # the script only, not cvc
    proc.communicate(timeout=120)
    assert proc.returncode == code
    if sig == "SIGKILL":
        # no trap ran: the server is still there and is replaced, not reused
        assert not no_listener(port)
    else:
        deadline = time.time() + 30
        while not no_listener(port) and time.time() < deadline:
            time.sleep(0.2)
        assert no_listener(port), "the trap must stop the server"

    again = run(work, boot, port)
    assert again.returncode == 0, again.stderr
    assert ("capsule troves on localhost@bootstrap:fc45: 4, manifest lines: 4"
            in again.stdout)
    if sig == "SIGKILL":
        assert "stopping a stale server" in again.stderr
    assert no_listener(port)


@pytest.mark.slow
def test_version_bump_resyncs_the_source(tmp_path, tiny_rpms):
    import shutil
    import manifest
    work = make_workdir(tmp_path, tiny_rpms, ["bump-me"], version="1.0")
    capsules.generate(str(work))
    boot = tmp_path / "boot"
    port = free_port()
    assert run(work, boot, port).returncode == 0

    work2 = tmp_path / "work2"
    work2.mkdir()
    shutil.copytree(tiny_rpms(["bump-me"], version="2.0"), work2 / "rpms")
    manifest.write_manifest(manifest.entries_from_dir(str(work2 / "rpms")),
                            str(work2 / "manifest.tsv"))
    capsules.generate(str(work2))
    second = run(work2, boot, port)
    assert second.returncode == 0, second.stderr
    assert "bump-me=2.0 (resync)" in second.stdout
    assert "1 cooked, 0 skipped" in second.stdout
    assert run(work2, boot, port).stdout.count("1 skipped") == 1


@pytest.mark.slow
def test_release_only_bump_resyncs_and_identical_run_skips(tmp_path,
                                                           tiny_rpms):
    import shutil
    import manifest
    work = make_workdir(tmp_path, tiny_rpms, ["rel-bump", "same"],
                        release="1")
    capsules.generate(str(work))
    boot = tmp_path / "boot"
    port = free_port()
    assert run(work, boot, port).returncode == 0
    assert "0 cooked, 2 skipped" in run(work, boot, port).stdout

    work2 = tmp_path / "work2"
    work2.mkdir()
    shutil.copytree(tiny_rpms(["rel-bump"], release="2"), work2 / "rpms")
    shutil.copy(work / "rpms" / "same-1.0-1.noarch.rpm", work2 / "rpms")
    manifest.write_manifest(manifest.entries_from_dir(str(work2 / "rpms")),
                            str(work2 / "manifest.tsv"))
    capsules.generate(str(work2))
    second = run(work2, boot, port)
    assert second.returncode == 0, second.stderr
    assert "rel-bump=1.0 (resync)" in second.stdout
    assert "same=1.0" not in second.stdout
    assert "1 cooked, 1 skipped" in second.stdout
    assert "0 cooked, 2 skipped" in run(work2, boot, port).stdout


@pytest.mark.slow
def test_cook_failure_after_commit_resumes_with_cook_only(tmp_path,
                                                          tiny_rpms):
    work = make_workdir(tmp_path, tiny_rpms, ["cook-fails"])
    capsules.generate(str(work))
    recipe = work / "recipes" / "cook-fails" / "cook-fails.recipe"
    good = recipe.read_text()
    # loads and commits fine; the cook cannot find the build requirement
    recipe.write_text(good.replace(
        "clearBuildReqs()", "clearBuildReqs()\n"
        "    buildRequires = ['no-such-trove:runtime']"))
    boot = tmp_path / "boot"
    port = free_port()
    first = run(work, boot, port)
    assert first.returncode != 0
    assert "FAILED cook-fails, log " in first.stderr
    # the source is committed, so a rerun must not try newpkg again; the
    # committed source is the broken one, so the cook fails the same way,
    # but it is a cook-only attempt
    second = run(work, boot, port)
    assert "cook-fails=1.0 (cook)" in second.stdout
    assert "already exists" not in (boot / "logs" / "cook-fails.log").read_text()


@pytest.mark.slow
def test_commit_conary_cooks_once_then_skips(tmp_path):
    """commit-conary.sh on a scratch repository: the first run cooks conary
    from a git archive of /src, the second at the same commit skips."""
    script = os.path.join(HERE, "commit-conary.sh")
    work = tmp_path / "work"
    work.mkdir()
    boot = tmp_path / "boot"
    port = free_port()
    env = dict(os.environ, BOOT=str(boot), REPO_PORT=str(port))

    def stage():
        return subprocess.run(["bash", script, str(work)], env=env,
                              capture_output=True, text=True, timeout=500)

    first = stage()
    assert first.returncode == 0, first.stdout + first.stderr
    assert "cooked conary=2.5." in first.stdout
    tarballs = list((work / "conary").glob("conary-2.5.*_git*.tar.gz"))
    assert len(tarballs) == 1
    assert "@" not in (work / "conary" / "conary.recipe").read_text()
    assert not list((work / "conary").glob("*.part"))
    assert no_listener(port)

    second = stage()
    assert second.returncode == 0, second.stdout + second.stderr
    assert "skip, conary=" in second.stdout
    assert no_listener(port)


def test_commit_conary_writes_the_recipe_through_a_part_file():
    """The recipe is rendered to conary.recipe.part and renamed only when the
    render succeeded, so a failing render keeps the previous recipe."""
    src = open(os.path.join(HERE, "commit-conary.sh")).read()
    render = src.index('conary_state.py" render') if 'conary_state.py" render' in src \
        else src.index('"$STATE" render')
    line = src[render:src.index("\n", src.index("mv ", render))]
    assert '> "$OUT/conary.recipe.part"' in line
    assert 'mv "$OUT/conary.recipe.part" "$OUT/conary.recipe"' in line
    assert '&&' in line and '> "$OUT/conary.recipe" ' not in line
