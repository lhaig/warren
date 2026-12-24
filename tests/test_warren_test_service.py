"""recipes/warren-test-service, the service the tag handlers are tried with:
every version of its table is cooked from the real recipe with the real handler
package and installed by the real client into scratch roots (scratch_conary.py).

Needs DEVENV_ROOT=1; the state directory needs /proc in the root
(devenv/run-rmake --root).  Fedora's presets and the path check come from the
rpms of work/rpms and skip without them.  A running system is played by the
stand-in systemctl of the units handler tests.
"""
import glob
import os
import signal
import stat
import subprocess
import tempfile
import time

import pytest

import scratch_conary
import source_state
from recipe_ast import attr, class_of, recorded_setup
from test_tag_handlers import (BINARIES as HANDLER_BINARIES, HANDLERS, RECIPE,
                               SEED, TREE, failures, ids, look,
                               mode_and_owner, names, steps_of, up)
from test_units_handler import (RUNNING, STUB, changes, cmd, log, restarted,
                                service, systemctl, verbs, write)

SERVICE = os.path.join(TREE, "recipes", "warren-test-service")
NAME = "warren-test-service"
VERSIONS = ["1", "2", "3", "4", "5", "6"]
BINARIES = sorted(set(HANDLER_BINARIES + ["/usr/bin/systemctl"]))
UNIT = "warrentestd.service"
PRESET = "50-warren-test-service.preset"
STATE_DIR = "/var/lib/warrentest"
CONF = "/etc/warrentestd.conf"
INITIAL = "/etc/warrentestd.initial"
FILES = {
    "program": "/usr/bin/warrentestd",
    "unit": "/usr/lib/systemd/system/" + UNIT,
    "config": CONF,
    "initial": INITIAL,
    "preset": "/usr/lib/systemd/system-preset/" + PRESET,
    "sysusers": "/usr/lib/sysusers.d/warrentest.conf",
    "tmpfiles": "/usr/lib/tmpfiles.d/warrentest.conf",
}
ACCOUNTS = ["/etc/passwd", "/etc/group", "/etc/shadow"]
LOOK = look(*list(FILES.values()) + ACCOUNTS + [STATE_DIR])
IS_ENABLED = systemctl("is-enabled", UNIT)
# the files that differ from the version before
CHANGES = {
    "2": {"unit", "config"},
    "3": {"program"},
    "4": {"program"},
    "5": {"program", "unit"},
    "6": {"program", "unit"},
}
FEDORA_PRESETS = {
    "redhat-systemd-presets-common": (
        "85-display-manager", "90-default", "99-default-disable"),
    "systemd": ("90-systemd",),
}


def ts(version):
    return "%s=%s" % (NAME, version)


def recipe_text():
    with open(os.path.join(SERVICE, NAME + ".recipe")) as f:
        return f.read()


def rpms(name):
    return glob.glob(os.path.join(TREE, "work", "rpms",
                                  name + "-[0-9]*.rpm"))


def fedora_presets():
    """Steps that write the preset files Fedora's capsules ship, or None."""
    steps = []
    for package, files in FEDORA_PRESETS.items():
        found = rpms(package)
        if len(found) != 1:
            return None
        archive = subprocess.run(["rpm2cpio", found[0]], check=True,
                                 capture_output=True).stdout
        # all of them: of hard linked files cpio writes the last one only
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["cpio", "-idm", "--quiet", "*.preset"],
                           cwd=directory, input=archive, check=True,
                           capture_output=True)
            for name in files:
                path = "/usr/lib/systemd/system-preset/%s.preset" % name
                with open(directory + path) as f:
                    content = f.read()
                assert content, path
                steps.append(write(path, content))
    return steps


def local_edit(path, old, new):
    return ["command", "sed", "-i", "s/^%s$/%s/" % (old, new), "{root}" + path]


def scenarios(presets):
    start = SEED + presets + [up(HANDLERS + "=1.0")]
    edited = [local_edit(CONF, "greeting=hello", "greeting=local words"),
              write(INITIAL, "kept by this host\n")]
    live = start + [up(ts(1))] + STUB + [
        RUNNING, service(UNIT, program=FILES["program"])]
    for version in VERSIONS[1:]:
        live += changes(ts(version))
    life = [["proc"]] + start + [up(ts(1)), LOOK, IS_ENABLED,
                                 ["tags", NAME]]
    life += [["run", "/usr/libexec/conary/tags/10-sysusers",
              "/usr/lib/sysusers.d/warrentest.conf\n"],
             ["run", "/usr/libexec/conary/tags/20-tmpfiles",
              "/usr/lib/tmpfiles.d/warrentest.conf\n"],
             ["run", "/usr/libexec/conary/tags/30-units",
              "units\n%s\n" % FILES["unit"]],
             LOOK, IS_ENABLED,
             # no update below changes the tmpfiles.d file, which would set
             # the mode again
             cmd("chmod", "0700", "{root}" + STATE_DIR)]
    for version in VERSIONS[1:]:
        life += [up(ts(version)), LOOK, IS_ENABLED]
    life += [up("-" + NAME), LOOK,
             cmd("find", "{root}/etc/systemd/system", "-type", "l")]
    return {
        "life": life,
        "no_preset": start + [
            # an empty file of the same name in /etc hides the package's
            write("/etc/systemd/system-preset/" + PRESET, ""),
            up(ts(1)), IS_ENABLED],
        "edited": start + [up(ts(1))] + edited + [up(ts(2)), LOOK],
        "live": live,
        # as a host might have it before the package comes: a Config file
        # would refuse the install
        "initial_there": start + [write(INITIAL, "was here first\n"),
                                  up(ts(1)), LOOK],
    }


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    missing = [b for b in BINARIES if not os.path.exists(b)]
    if missing:
        pytest.skip("not here: %s" % ", ".join(missing))
    presets = fedora_presets()
    if presets is None:
        pytest.skip("no preset rpms in work/rpms")
    result = scratch_conary.run(
        tmp_path_factory.mktemp("service"), scenarios(presets),
        recipes=[{"dir": RECIPE}], packages=[], groups=[], binaries=BINARIES,
        tags_from=[HANDLERS + "=1.0"],
        tagged=[{"dir": SERVICE, "version": v} for v in VERSIONS])
    if "skip" in result:
        pytest.skip(result["skip"])
    return result


class Steps:
    def __init__(self, results, name):
        # without the first step, which installs the handler package
        steps = steps_of(results, name)
        self.jobs = [s for s in steps if "jobs" in s]
        assert [failures(s) for s in self.jobs] == [[]] * len(self.jobs)
        self.stats = [s["stat"] for s in steps if "stat" in s]
        self.enabled = [s["output"].strip() for s in steps
                        if s["step"][-2:] == ["is-enabled", UNIT]]
        self.runs = [s for s in steps if s["step"][0] == "run"]
        self.tags = [s["tags"] for s in steps if "tags" in s]
        self.commands = [s for s in steps if s["step"][0] == "command"]

    def texts(self, index):
        entry = self.stats[index]
        return {name: entry[path][3] for name, path in FILES.items()}


@pytest.fixture
def life(results):
    return Steps(results, "life")


def test_install_creates_user_directory_unit_and_files(life):
    installed = life.stats[0]
    uid, gid = ids(installed["/etc/passwd"], "warrentest")
    assert uid and "warrentest" in names(installed["/etc/group"])
    assert mode_and_owner(installed[STATE_DIR]) == (0o750, uid, gid)
    for name, path in FILES.items():
        mode, owner, group, _ = installed[path]
        assert (owner, group) == (0, 0), name
        assert stat.S_IMODE(mode) == (0o755 if name == "program"
                                      else 0o644), name
    assert life.enabled[0] == "enabled"
    assert life.tags[0][FILES["program"]] == ["unit-program"]
    assert life.tags[0][FILES["unit"]] == ["units"]


def test_without_its_preset_the_unit_stays_disabled(results):
    assert Steps(results, "no_preset").enabled == ["disabled"]


def test_running_the_handlers_again_changes_nothing(life):
    assert [r["status"] for r in life.runs] == [0, 0, 0]
    assert life.stats[1] == life.stats[0]
    assert life.enabled[1] == "enabled"


def test_each_version_changes_exactly_the_files_of_its_row(life):
    # after the install and the second run, one stat per version
    texts = [life.texts(i) for i in [0] + list(range(2, 7))]
    for index, version in enumerate(VERSIONS[1:], 1):
        before, after = texts[index - 1], texts[index]
        assert {n for n in FILES if before[n] != after[n]} \
            == CHANGES[version], version
    for index, version in enumerate(VERSIONS):
        assert "fails=%s\n" % ("yes" if version == "4" else "no") \
            in texts[index]["program"]
        assert ("\nX-RestartIfChanged=no\n" in texts[index]["unit"]) \
            == (version in ("5", "6"))


def test_updates_keep_the_unit_enabled_and_the_directory(life):
    assert life.enabled == ["enabled"] * 7
    first = life.stats[0]
    for entry in life.stats[2:7]:
        # the administrator's mode: the tmpfiles handler did not run again
        assert mode_and_owner(entry[STATE_DIR]) \
            == (0o700,) + mode_and_owner(first[STATE_DIR])[1:]
        assert entry["/etc/passwd"] == first["/etc/passwd"]


def test_removal_disables_the_unit_and_keeps_user_and_directory(life):
    removed = life.stats[-1]
    assert [removed[p] for p in FILES.values()] == [None] * len(FILES)
    assert "warrentest" in names(removed["/etc/passwd"])
    assert removed[STATE_DIR] == life.stats[-2][STATE_DIR]
    assert life.commands[-1]["output"] == ""


def test_an_update_keeps_the_local_configuration(results):
    steps = Steps(results, "edited")
    files = steps.texts(0)
    assert "\nrevision=2\n" in files["config"]
    assert "\ngreeting=local words\n" in files["config"]
    assert files["initial"] == "kept by this host\n"
    assert steps.jobs[-1]["warnings"] == []


def test_initial_contents_on_disk_before_the_install_is_kept(results):
    steps = Steps(results, "initial_there")
    assert steps.texts(0)["initial"] == "was here first\n"


def test_updates_restart_the_service_until_it_opts_out(results):
    steps = Steps(results, "live")
    calls = [log(entry) for entry in steps.stats]
    assert [restarted(lines) for lines in calls] \
        == [[[UNIT]]] * 3 + [[]] * 2
    for lines in calls:
        assert verbs(lines, "daemon-reload") == ["daemon-reload"]


@pytest.fixture(scope="module")
def checked(tmp_path_factory):
    """What the check of build-source.sh reads: showcs of every version, and of
    one whose configuration file is not root's."""
    owned = ("        r.Ownership('warrentest', 'warrentest', "
             "'%(sysconfdir)s/warrentestd.conf')\n")
    out = {}
    for name, recipes, versions in [
            ("packaged", [{"dir": SERVICE, "version": v} for v in VERSIONS],
             VERSIONS),
            ("owned", [{"dir": SERVICE, "version": "1",
                        "append": {NAME + ".recipe": owned}}],
             ["1"])]:
        result = scratch_conary.run(
            tmp_path_factory.mktemp(name),
            {name: [["showcs", ts(v)] for v in versions]},
            packages=[], groups=[], recipes=recipes)
        if "skip" in result:
            pytest.skip(result["skip"])
        out[name] = [s["output"] for s in result["scenarios"][name]]
    return out


def test_no_version_requires_a_user_or_group(checked):
    for text in checked["packaged"]:
        assert source_state.owner_deps(text) == []
        assert "file: /usr/bin/sleep" in text
    owned, = checked["owned"]
    found = source_state.owner_deps(owned)
    assert any("userinfo: warrentest" in deps for _, deps in found), found


def test_a_version_without_a_row_is_refused():
    with pytest.raises(KeyError):
        recorded_setup(recipe_text(), version="7")


def test_the_version_line_alone_chooses_the_row():
    cls = class_of(recipe_text())
    # the last one: the label holds them all, and a version cannot go back
    assert attr(cls, "version") == VERSIONS[-1]
    assert sorted(attr(cls, "revisions")) == VERSIONS


def test_no_fedora_package_has_the_preset_file():
    paths = glob.glob(os.path.join(TREE, "work", "rpms", "*.rpm"))
    if not paths:
        pytest.skip("no rpms in work/rpms")
    listed = subprocess.run(["rpm", "-qpl", "--nosignature"] + paths,
                            check=True, capture_output=True, text=True).stdout
    presets = {os.path.basename(line) for line in listed.splitlines()
               if "/system-preset/" in line}
    assert "99-default-disable.preset" in presets
    assert PRESET not in presets
    assert PRESET < "85-display-manager.preset" == min(presets)


def program(tmp_path, version):
    """The program of VERSION as the recipe's Replace calls make it."""
    _, _, calls = recorded_setup(recipe_text(), version=version)
    with open(os.path.join(SERVICE, "warrentestd")) as f:
        text = f.read()
    for name, args, _ in calls:
        if name == "Replace" and args[2] == "%(bindir)s/warrentestd":
            text = text.replace(args[0], args[1])
    path = tmp_path / "warrentestd"
    path.write_text(text)
    path.chmod(0o755)
    return path


def test_the_program_writes_what_it_runs_with_and_stays(tmp_path):
    config = tmp_path / "conf"
    config.write_text("# x=y\nrevision=9\n\ngreeting=hi there\n")
    process = subprocess.Popen(
        [str(program(tmp_path, "3")), str(config), str(tmp_path)],
        start_new_session=True)
    try:
        status = tmp_path / "status"
        for _ in range(500):
            if status.exists() and status.read_text().count("\n") == 3:
                break
            time.sleep(0.01)
        assert status.read_text() == "program=3\nconfig=9\ngreeting=hi there\n"
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(timeout=0.2)
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def test_the_program_of_version_4_fails_at_start(tmp_path):
    # a configuration that reads fine: nothing else may stop the program
    config = tmp_path / "conf"
    config.write_text("revision=2\n")
    ran = subprocess.run(
        [str(program(tmp_path, "4")), str(config), str(tmp_path)],
        capture_output=True, text=True, timeout=5)
    assert ran.returncode == 1
    assert "program revision 4 fails at start" in ran.stderr
    assert not (tmp_path / "status").exists()
