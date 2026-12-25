"""Warren's units handler (recipes/warren-tag-handlers/30-units), cooked from
the real recipe and installed by the real client into scratch roots
(scratch_conary.py).  Needs DEVENV_ROOT=1.

Enablement is done by the dev container's real systemctl in roots without
/proc, /dev and /run.  A running system is played by a logging systemctl
(fixtures/units-systemctl.sh) and a /run/systemd/system directory: nothing here
talks to a systemd manager.
"""
import os

import pytest

import scratch_conary
from scratch_conary import create, fixture
from test_tag_handlers import (HANDLERS, RECIPE, TAGS, failures, handler,
                               output, up)

UNITS = "/usr/lib/systemd/system/"
ETC = "/etc/systemd/system/"
PRESETS = "/usr/lib/systemd/system-preset/"
PROG = "/usr/sbin/appd"
KNOWN = "/var/lib/warren/units"
PENDING = "/run/warren/units-pending"
LOG = "/systemctl.log"
BINARIES = ["/usr/bin/" + p for p in
            ("systemctl", "mkdir", "mv", "rm", "sleep")]
# the verbs that reach a running systemd
MANAGER = {"daemon-reload", "start", "stop", "restart", "try-restart",
           "list-units", "show", "is-active"}


def unit(rev=1, unit_lines="", service_lines="", install="",
         wanted="multi-user.target"):
    return ("[Unit]\n# revision %d\n%s[Service]\nExecStart=/sbin/appd\n%s"
            "[Install]\nWantedBy=%s\n%s"
            % (rev, unit_lines, service_lines, wanted, install))


def daemon_package(units, program=1, links={}, extra={}):
    body = [create(UNITS + name, text) for name, text in sorted(units.items())]
    body += [create(path, text) for path, text in sorted(extra.items())]
    body += ["r.Symlink(%r, %r)" % (target, UNITS + name)
             for name, target in sorted(links.items())]
    body.append(create(PROG, "#!/bin/sh\n# revision %d\n" % program, 0o755))
    body.append("r.TagSpec('unit-program', %r)" % PROG)
    return body


def app(rev=1, program=1, more=(), without=()):
    units = {name: unit(rev) for name in
             ("en.service", "off.service", "plain.service", "t@.service")}
    units["en.socket"] = ("[Socket]\n# revision %d\nListenStream=/run/en\n"
                          "[Install]\nWantedBy=sockets.target\n" % rev)
    units.update({name: unit(rev) for name in more})
    for name in without:
        del units[name]
    return daemon_package(
        units, program, links={"alias.service": "en.service"},
        extra={UNITS + "en.service.d/10-pkg.conf": "[Service]\n"})


NO = "X-RestartIfChanged=no\n"


def opt(rev):
    return daemon_package({
        "opt.service": unit(rev, unit_lines=NO),
        "back.service": unit(rev, unit_lines=NO),
        "admin.service": unit(rev),
        "section.service": unit(rev, service_lines=NO),
    })


ALSO1 = {"a.service": unit(), "d.service": unit()}
ALSO2 = dict(ALSO1, **{
    "b.service": unit(install="Also=a.service\n"),
    "e.service": unit(install="Also=d.service\n")})


def spy(comment=""):
    """The logging handler of the tag call tests under the real descriptions."""
    return ([create(TAGS + "30-units",
                    fixture("tag-calls-handler.sh") + comment, 0o755)]
            + [create("/etc/conary/tags/" + name,
                      fixture(os.path.join(RECIPE, name)))
               for name in ("units", "unit-program")])


TAGGED = [
    ("app", "1", app()),
    ("app", "2", app(rev=2)),                       # the units changed
    ("app", "3", app(rev=2, program=2)),            # only the program
    ("app", "4", app(rev=2, program=2, more=["new.service"])),
    ("app", "5", app(more=["moved.service"], without=["off.service"])),
    ("opt", "1", opt(1)),
    ("opt", "2", opt(2)),
    ("also", "1", daemon_package(ALSO1)),
    ("also", "2", daemon_package(ALSO2)),
    ("also", "3", daemon_package(ALSO1)),           # b and e are gone again
]
ENABLED = ["en.service", "en.socket", "new.service", "moved.service",
           "old.service", "a.service", "b.service"]


def cmd(*argv):
    return ["command"] + list(argv)


def systemctl(*args):
    """The host's systemctl on the root: what an administrator would do."""
    return cmd("systemctl", "--root", "{root}", *args)


def state(*units):
    return [systemctl("is-enabled", name) for name in units]


LINKS = cmd("find", "{root}/etc/systemd/system", "-type", "l", "-printf",
            "%P\\n")
CLEAR = ["write", LOG, ""]


def read(*paths):
    return ["stat"] + list(paths)


def write(path, text, *mode):
    return ["write", path, text] + list(mode)


def service(name, fragment=None, program="/sbin/appd", **settings):
    settings = dict(settings, fragment=fragment or UNITS + name,
                    program=program)
    settings.setdefault("state", "active")
    return write("/stub/services/" + name, "".join(
        "%s='%s'\n" % item for item in sorted(settings.items())))


PRESET = [
    write(PRESETS + "50-test.preset",
          "".join("enable %s\n" % n for n in ENABLED)
          + "disable off.service\n"),
    # the line Fedora's 99-default-disable.preset holds
    write(PRESETS + "99-default-disable.preset", "disable *\n"),
]
BASE = PRESET + [up(HANDLERS + "=1.0")]
# no waiting in the tests: the time in which a "late" service fails passes here
SLEEP = """#!/usr/bin/bash
echo "sleep $*" >> /systemctl.log
[ ! -f /stub/late ] || while read -r unit; do
    echo state=failed >> "/stub/services/$unit"
done < /stub/late
"""
STUB = [
    cmd("mkdir", "-p", "{root}/usr/local/real"),
    cmd("mv", "{root}/usr/bin/systemctl", "{root}/usr/local/real/systemctl"),
    write("/usr/bin/systemctl", fixture("units-systemctl.sh"), 0o755),
    write("/usr/bin/sleep", SLEEP, 0o755),
    write("/stub/real.txt", fixture("units-systemctl-real.txt")),
]
RUNNING = write("/run/systemd/system/.keep", "")
# a running system with app=1 installed, its services running or not
LIVE = BASE + [up("app=1")] + STUB + [
    RUNNING,
    service("en.service"),
    service("plain.service", state="inactive"),
    service("t@x.service", fragment=UNITS + "t@.service"),
    service("prog.service", fragment=ETC + "prog.service"),
    service("other.service", program="/usr/bin/true"),
    write(ETC + "prog.service", unit()),
    write(UNITS + "other.service", "[Service]\n"),
    CLEAR,
]


def fails(verb):
    """From here on the stand-in fails for this verb."""
    return write("/stub/fail", verb)


def changes(*items):
    """One update job and what it asked of systemctl."""
    return [CLEAR, up(*items), read(LOG, PENDING)]


LIFE = (changes("app=2") + changes("app=3") + changes("app=4")
        + changes("-app"))
NEVER = BASE + STUB
OPT = BASE + [up("opt=1")] + STUB + [
    RUNNING,
    service("opt.service"),
    service("back.service",
            dropins=ETC + "back.service.d/yes.conf"),
    service("admin.service",
            dropins=ETC + "admin.service.d/no.conf"),
    service("section.service"),
    write(ETC + "back.service.d/yes.conf",
          "[Unit]\nX-RestartIfChanged=yes\n"),
    write(ETC + "admin.service.d/no.conf",
          "[Unit]\n  X-RestartIfChanged = no\n"),
] + changes("opt=2")


def pairs(*items):
    """Handler input: the lines of ("tags", path) items."""
    return [line for item in items for line in item]


def run(action, *lines):
    return handler("30-units", *lines) + [action]


BAD = [
    ("units", UNITS + "../x.service"), ("units", UNITS + "sub/x.service"),
    ("units", UNITS + "-x.service"), ("units", UNITS + ".service"),
    ("units", UNITS + "a b.service"), ("units", UNITS + "a*.service"),
    ("units", UNITS + "a\t.service"), ("units", UNITS + "x.conf"),
    ("units", UNITS + "x.scope"), ("units", ETC + "admin.service"),
    ("unit-program", "/etc/x"), ("unit-program", "/usr/../etc/x"),
    ("unit-program", "/usr/bin/a\tb"), ("strange", UNITS + "x.service"),
]
# lines without their partner, before a pair that must still be read
MALFORMED = [UNITS + "lonely.service", "units", "units",
             UNITS + "good.service", "units"]
ACTIONS = ["preupdate", "update", "preremove", "remove"]
ADMIN_LINK = [
    write(ETC + "admin.service", unit()),
    cmd("ln", "-s", "../admin.service",
        "{root}" + ETC + "multi-user.target.wants.admin"),
]

SCENARIOS = {
    "enable": BASE + [up("app=1")] + state(
        "en.service", "off.service", "plain.service", "en.socket") + [
        read(KNOWN), LINKS,
        systemctl("disable", "en.service"),
        systemctl("enable", "off.service"),
        up("app=2")] + state("en.service", "off.service") + [
        up("app=3")] + state("en.service", "off.service") + [
        LINKS, up("app=4")] + state(
            "en.service", "off.service", "new.service") + [
        LINKS,
        cmd("stat", "-c", "%i", "{root}" + KNOWN),
        run("update", *pairs(*[("units", UNITS + n) for n in (
            "en.service", "off.service", "new.service")])),
        cmd("stat", "-c", "%i", "{root}" + KNOWN),
        LINKS,
        # what an administrator may have there at the removal
        systemctl("enable", "t@x.service"),
        # masked while enabled: its link must go all the same
        systemctl("mask", "off.service"),
        cmd("ln", "-s", "/usr/lib/systemd/system/en.service",
            "{root}" + ETC + "mine.service"),
        write(ETC + "keep.service", unit()),
        systemctl("enable", "keep.service"),
        LINKS, up("-app"), LINKS, read(KNOWN, ETC + "keep.service"),
    ],
    "admin_preset": BASE + [
        write("/etc/systemd/system-preset/10-admin.preset",
              "disable en.service\nenable plain.service\n"),
        up("app=1")] + state("en.service", "plain.service"),
    # a full copy of the unit in /etc, there before the package
    "admin_copy": BASE + [write(ETC + "en.service", unit(rev=9)), up("app=1")]
    + state("en.service") + [LINKS],
    "rename": BASE + [up("app=1"), systemctl("enable", "off.service"),
                      up("app=5"), LINKS, read(KNOWN)]
    + state("moved.service"),
    "deleted": BASE + [
        up("app=1"), systemctl("enable", "t@x.service"),
        cmd("rm", "{root}" + UNITS + "en.service",
            "{root}" + UNITS + "t@.service"),
        up("-app"), LINKS],
    "masked": BASE + [
        ["symlink", "/dev/null", ETC + "en.service"],
        up("app=1")] + state("en.service", "en.socket") + [
        read(KNOWN), cmd("rm", "{root}" + ETC + "en.service"),
        up(HANDLERS + "=1.1")] + state("en.service"),
    "also": BASE + [
        up("also=1"), systemctl("disable", "a.service"),
        systemctl("enable", "d.service"), up("also=2")]
    + state("a.service", "b.service", "d.service", "e.service")
    + [up("also=3")] + state("d.service"),
    "existing": BASE + [
        write(UNITS + "old.service", unit()),
        run("preupdate", "units", UNITS + "old.service"),
        run("update", "units", UNITS + "old.service"),
        read(KNOWN)] + state("old.service") + [
        write(KNOWN, "gone.service\nold.service\n"),
        cmd("ln", "{root}" + KNOWN, "{root}" + KNOWN + ".before"),
        run("preupdate", "units", UNITS + "gone.service"),
        read(KNOWN, KNOWN + ".before"),
    ],
    "handler_removed": LIVE + [LINKS, up("-" + HANDLERS), read(LOG), LINKS],
    # no /run/systemd/system: an image being installed
    "offline": NEVER + changes("app=1") + LIFE,
    "host_run": NEVER + [RUNNING, write("/stub/offline", "")]
    + changes("app=1") + LIFE,
    "live": LIVE + LIFE,
    "opt": OPT,
    "fail": BASE + [up("app=1")] + STUB + [
        RUNNING,
        service("en.service", on_restart="fail"),
        service("plain.service", on_restart="die"),
        service("t@x.service", fragment=UNITS + "t@.service"),
    ] + changes("app=2"),
    "fail_warn": LIVE + [service("en.service", on_restart="warn")]
    + changes("app=2"),
    "fail_late": LIVE + [service("en.service", on_restart="late")]
    + changes("app=2"),
    "oneshot": LIVE + [
        service("en.service", type="oneshot", state="activating",
                on_restart="ran"),
        service("t@x.service", fragment=UNITS + "t@.service",
                on_restart="ran")] + changes("app=2"),
    "fail_oneshot": LIVE + [
        service("en.service", type="oneshot", state="activating",
                on_restart="die")] + changes("app=2"),
    "fail_stop": LIVE + [fails("stop"), up("-app"), read(LOG), LINKS],
    "fail_preset": BASE + STUB + [fails("preset")] + changes("app=1"),
    "fail_reload": LIVE + [fails("daemon-reload")] + changes("app=2"),
    "fail_list": LIVE + [fails("list-units")] + changes("app=2"),
    "fail_show": LIVE + [fails("show")] + changes("app=2"),
    "stale": LIVE + [write(PENDING, "1\n/usr/bin/true\n")]
    + changes("app=2"),
    "states": LIVE + [service("en.service", state="activating"),
                      service("t@x.service", state="reloading",
                              fragment=UNITS + "t@.service")]
    + changes("app=2"),
    "handler_only": LIVE + changes(HANDLERS + "=1.1"),
    "handler_and_service": LIVE + changes(HANDLERS + "=1.1", "app=2"),
    "new_in_job": PRESET + STUB + [
        RUNNING, service("en.service"),
    ] + changes(HANDLERS + "=1.0", "app=1") + state("en.service"),
    "interrupted": LIVE + [
        write(PENDING, "1\n%sen.service\n" % UNITS),
        run("update", "units", UNITS + "en.service"),
        read(LOG, PENDING)],
    "rejected": LIVE + ADMIN_LINK + [LINKS]
    + [run(a, *pairs(*BAD)) for a in ACTIONS]
    + [LINKS, read(LOG, KNOWN), CLEAR,
       write(UNITS + "good.service", unit()),
       run("update", *MALFORMED), read(LOG, KNOWN)],
}
SPY = {
    "new": [up("spy=1", "app=1"), up("spy=2"), up("spy=3", "app=2")],
    "installed": [up("spy=1"), up("app=1"), up("app=3")],
}


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    missing = [b for b in BINARIES if not os.path.exists(b)]
    if missing:
        pytest.skip("not here: %s" % ", ".join(missing))
    result = scratch_conary.run(
        tmp_path_factory.mktemp("units"), SCENARIOS,
        recipes=[{"dir": RECIPE},
                 {"dir": RECIPE, "version": "1.1",
                  "append": {"30-units": "# second build\n"}}],
        packages=[], groups=[], binaries=BINARIES,
        tags_from=[HANDLERS + "=1.0"], tagged=TAGGED)
    if "skip" in result:
        pytest.skip(result["skip"])
    return result


@pytest.fixture(scope="module")
def calls(tmp_path_factory):
    result = scratch_conary.run(
        tmp_path_factory.mktemp("spy"), SPY, groups=[],
        packages=[("spy", str(n), spy("# build %d\n" % n)) for n in (1, 2, 3)],
        tags_from=["spy=1"], tagged=TAGGED[:3])
    if "skip" in result:
        pytest.skip(result["skip"])
    return result["scenarios"]


class Steps:
    """The results of one scenario, found by the kind of their step."""

    def __init__(self, results, name):
        steps = results["scenarios"][name]
        self.jobs = [s for s in steps if "jobs" in s]
        self.commands = [s for s in steps if s["step"][0] == "command"]
        self.runs = [s for s in steps if s["step"][0] == "run"]
        self.stats = [s["stat"] for s in steps if "stat" in s]

    def enabled(self, unit):
        """The answers of "systemctl is-enabled", in the order asked."""
        return [s["output"].strip() for s in self.commands
                if s["step"][-2:] == ["is-enabled", unit]]

    def links(self):
        return [set(s["output"].split()) for s in self.commands
                if s["step"][1] == "find"]


def log(entry):
    return entry[LOG][3].splitlines()


def manager(lines):
    """The calls that reach a running systemd."""
    return [line for line in lines if line.split()[0] in MANAGER]


def verbs(lines, verb):
    return [line for line in lines if line.split()[0] == verb]


def restarted(lines):
    """The units of each try-restart call."""
    return [line.split()[2:] for line in verbs(lines, "try-restart")]


def known(entry):
    return sorted(entry[KNOWN][3].split()) if entry[KNOWN] else []


def ok(steps):
    assert [failures(s) for s in steps.jobs] == [[]] * len(steps.jobs)
    return steps


def wants(*units, target="multi-user"):
    return {"%s.target.wants/%s" % (target, u) for u in units}


APP = ["en.service", "en.socket", "off.service", "plain.service", "t@.service"]


def test_first_install_applies_the_preset(results):
    steps = ok(Steps(results, "enable"))
    assert steps.enabled("en.service")[0] == "enabled"
    assert steps.enabled("off.service")[0] == "disabled"
    # nothing but Fedora's final "disable *" matches it
    assert steps.enabled("plain.service")[0] == "disabled"
    assert steps.enabled("en.socket") == ["enabled"]
    assert steps.links()[0] == (wants("en.service")
                                | wants("en.socket", target="sockets"))
    # the alias the package ships is not a unit of its own
    assert known(steps.stats[0]) == APP


def test_the_administrators_preset_file_wins(results):
    steps = ok(Steps(results, "admin_preset"))
    assert steps.enabled("en.service") == ["disabled"]
    assert steps.enabled("plain.service") == ["enabled"]


def test_a_new_unit_the_administrator_has_a_copy_of_is_enabled(results):
    steps = ok(Steps(results, "admin_copy"))
    assert steps.enabled("en.service") == ["enabled"]
    # the link leads to the copy, not to the package's file
    assert wants("en.service") <= steps.links()[0]


def test_updates_leave_the_administrators_choice(results):
    steps = Steps(results, "enable")
    assert steps.enabled("en.service")[1:] == ["disabled"] * 3
    assert steps.enabled("off.service")[1:] == ["enabled"] * 3


def test_a_new_unit_alone_gets_the_preset(results):
    steps = Steps(results, "enable")
    assert steps.enabled("new.service") == ["enabled"]
    before, after = steps.links()[1:3]
    assert after - before == wants("new.service") and not before - after
    assert "applying the preset to new.service\n" in output(steps.jobs[-2])


def test_a_second_run_changes_nothing_on_disk(results):
    steps = Steps(results, "enable")
    inodes = [s["output"] for s in steps.commands if s["step"][1] == "stat"]
    assert inodes[0] == inodes[1]
    assert steps.runs[0]["status"] == 0 and steps.runs[0]["output"] == ""
    assert steps.links()[2] == steps.links()[3]


def test_removal_leaves_no_link_to_the_units(results):
    steps = Steps(results, "enable")
    before, after = steps.links()[-2:]
    assert {"mine.service", "off.service"} <= before
    assert wants("t@x.service", "off.service", "new.service") <= before
    # the administrator's mask and own unit stay
    assert after == {"off.service"} | wants("keep.service")
    assert known(steps.stats[-1]) == []
    assert steps.stats[-1][ETC + "keep.service"]


def test_a_renamed_unit_is_disabled_and_the_new_one_preset(results):
    steps = ok(Steps(results, "rename"))
    assert steps.links()[0] == (wants("en.service", "moved.service")
                                | wants("en.socket", target="sockets"))
    assert "off.service" not in known(steps.stats[0])
    assert "moved.service" in known(steps.stats[0])
    assert steps.enabled("moved.service") == ["enabled"]


def test_links_of_deleted_unit_files_go_at_removal(results):
    assert ok(Steps(results, "deleted")).links() == [set()]


def test_a_masked_unit_is_listed_and_never_preset(results):
    steps = ok(Steps(results, "masked"))
    assert steps.enabled("en.service") == ["masked", "disabled"]
    assert steps.enabled("en.socket") == ["enabled"]
    assert "en.service is masked: no preset" in output(steps.jobs[1])
    assert "en.service" in known(steps.stats[0])


def test_also_changes_no_unit_but_the_new_ones(results):
    steps = ok(Steps(results, "also"))
    # a was disabled by the administrator, d enabled against its preset.  b's
    # preset would enable a with it.  e's, a "disable", leaves d alone in
    # systemd 262: that line guards against a change there.
    assert steps.enabled("a.service") == ["disabled"]
    assert steps.enabled("b.service") == ["enabled"]
    assert steps.enabled("e.service") == ["disabled"]
    # nor does removing b and e disable what they name
    assert steps.enabled("d.service") == ["enabled", "enabled"]


def test_a_unit_on_disk_before_the_job_gets_no_preset(results):
    steps = ok(Steps(results, "existing"))
    assert [r["status"] for r in steps.runs] == [0, 0, 0]
    assert known(steps.stats[0]) == ["old.service"]
    assert steps.enabled("old.service") == ["disabled"]
    # listed, not on disk: removed while no handler was there
    assert known(steps.stats[1]) == ["old.service"]
    # the list is replaced, never written in place: the old file is untouched
    before = steps.stats[1][KNOWN + ".before"][3]
    assert before == "gone.service\nold.service\n"


def test_removing_the_handler_package_touches_no_service(results):
    steps = ok(Steps(results, "handler_removed"))
    before, after = steps.links()
    assert before == after and before
    assert log(steps.stats[-1]) == []


@pytest.mark.parametrize("scenario", ["offline", "host_run"])
def test_an_offline_root_never_reaches_a_running_systemd(results, scenario):
    steps = ok(Steps(results, scenario))
    lines = [line for entry in steps.stats for line in log(entry)]
    assert manager(lines) == []
    presets = verbs(lines, "preset")
    assert len(presets) == 2 and all("[offline]" in p for p in presets)
    # without /run/systemd/system not even the question is asked
    assert bool(verbs(lines, "is-system-running")) == (scenario == "host_run")
    assert all(entry[PENDING] is None for entry in steps.stats)


def test_a_changed_unit_file_reloads_and_restarts_once(results):
    steps = ok(Steps(results, "live"))
    lines = log(steps.stats[0])
    assert verbs(lines, "daemon-reload") == ["daemon-reload"]
    # not the stopped one, not the one whose unit in /etc did not change
    assert restarted(lines) == [["en.service", "t@x.service"]]
    assert lines.index("daemon-reload") < lines.index(
        verbs(lines, "try-restart")[0])
    # no preset for units that are known
    assert verbs(lines, "preset") == []
    assert steps.stats[0][PENDING] is None


def test_a_changed_program_alone_restarts_its_services(results):
    lines = log(Steps(results, "live").stats[1])
    assert verbs(lines, "daemon-reload") == ["daemon-reload"]
    assert restarted(lines) == [
        ["en.service", "prog.service", "t@x.service"]]


def test_a_service_installed_by_the_job_is_not_started(results):
    lines = log(Steps(results, "live").stats[2])
    assert any(p.startswith("preset -- new.service")
               for p in verbs(lines, "preset"))
    assert restarted(lines) == []
    assert verbs(lines, "start") == verbs(lines, "restart") == []


def test_removal_stops_the_units_while_their_files_are_there(results):
    steps = Steps(results, "live")
    lines = log(steps.stats[3])
    stop, = verbs(lines, "stop")
    assert set(stop.split()[2:]) == {
        "en.service", "en.socket", "new.service", "off.service",
        "plain.service", "t@*.service"}
    assert "stopped while on disk: en.service" in lines
    assert restarted(lines) == []
    assert lines[-1] == "daemon-reload"


def test_an_opted_out_service_is_not_restarted(results):
    steps = ok(Steps(results, "opt"))
    lines = log(steps.stats[0])
    assert verbs(lines, "daemon-reload") == ["daemon-reload"]
    # back: the administrator's drop-in; section: not a [Unit] line
    assert restarted(lines) == [["back.service", "section.service"]]
    for name in ("opt.service", "admin.service"):
        assert ("not restarting %s: X-RestartIfChanged=no" % name
                in output(steps.jobs[-1]))


def test_a_failed_restart_names_the_unit_and_tries_the_others(results):
    steps = Steps(results, "fail")
    updated = steps.jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert restarted(log(steps.stats[0])) == [
        ["en.service", "plain.service", "t@x.service"]]
    for name in ("en.service", "plain.service"):
        assert "%s is not active after the restart" % name in output(updated)
    assert "t@x.service is not active" not in output(updated)
    assert steps.stats[0][PENDING] is None


def test_a_restart_that_reports_an_error_fails_the_handler(results):
    updated = Steps(results, "fail_warn").jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert "the restart of en.service t@x.service failed" in output(updated)
    assert "is not active" not in output(updated)


def test_a_program_that_fails_as_it_starts_is_reported(results):
    steps = Steps(results, "fail_late")
    updated = steps.jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert "en.service is not active after the restart (failed)" in output(
        updated)
    # one wait for the job, not one for each service
    assert len(verbs(log(steps.stats[0]), "sleep")) == 1


def test_a_job_without_a_restart_does_not_wait(results):
    assert verbs(log(Steps(results, "handler_only").stats[-1]), "sleep") == []


def test_a_oneshot_that_has_run_is_no_failure(results):
    updated = Steps(results, "oneshot").jobs[-1]
    assert "en.service is not active" not in output(updated)
    # another service that is inactive after its restart is one
    assert "t@x.service is not active after the restart (inactive)" in output(
        updated)


def test_a_oneshot_that_failed_is_reported(results):
    updated = Steps(results, "fail_oneshot").jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert "en.service is not active after the restart (failed)" in output(
        updated)


def test_units_that_cannot_be_stopped_are_still_disabled(results):
    steps = Steps(results, "fail_stop")
    removed = steps.jobs[-1]
    assert TAGS + "30-units failed" in failures(removed)
    assert "30-units: stopping " in output(removed)
    assert len(verbs(log(steps.stats[0]), "stop")) == 1
    assert steps.links() == [set()]


def test_a_failed_preset_fails_the_handler(results):
    installed = Steps(results, "fail_preset").jobs[-1]
    assert failures(installed) == [TAGS + "30-units failed"]
    assert "30-units: the preset of " in output(installed)


def test_a_failed_reload_fails_the_handler_and_services_restart(results):
    steps = Steps(results, "fail_reload")
    updated = steps.jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert "30-units: daemon-reload failed" in output(updated)
    assert restarted(log(steps.stats[0])) == [["en.service", "t@x.service"]]


@pytest.mark.parametrize("scenario,message", [
    ("fail_list", "cannot list the running services: nothing is restarted"),
    ("fail_show", "cannot examine en.service: not restarted"),
], ids=["list-units", "show"])
def test_a_service_that_cannot_be_looked_at_fails_the_handler(
        results, scenario, message):
    steps = Steps(results, scenario)
    updated = steps.jobs[-1]
    assert failures(updated) == [TAGS + "30-units failed"]
    assert "30-units: " + message in output(updated)
    assert restarted(log(steps.stats[0])) == []
    assert steps.stats[0][PENDING] is None


def test_a_stale_list_does_not_stop_the_next_restart(results):
    steps = ok(Steps(results, "stale"))
    assert restarted(log(steps.stats[0])) == [["en.service", "t@x.service"]]


def test_starting_and_reloading_services_are_restarted(results):
    steps = ok(Steps(results, "states"))
    assert restarted(log(steps.stats[0])) == [["en.service", "t@x.service"]]


def test_a_handler_update_alone_restarts_nothing(results):
    lines = log(ok(Steps(results, "handler_only")).stats[-1])
    assert restarted(lines) == [] and verbs(lines, "preset") == []


def test_a_handler_and_service_update_restarts(results):
    lines = log(ok(Steps(results, "handler_and_service")).stats[-1])
    assert restarted(lines) == [["en.service", "t@x.service"]]


def test_a_handler_new_in_the_job_presets_and_restarts_nothing(results):
    steps = ok(Steps(results, "new_in_job"))
    lines = log(steps.stats[0])
    assert steps.enabled("en.service") == ["enabled"]
    assert verbs(lines, "daemon-reload") == ["daemon-reload"]
    assert restarted(lines) == []


def test_the_list_of_an_interrupted_job_is_discarded(results):
    steps = Steps(results, "interrupted")
    done, = steps.runs
    assert done["status"] == 0
    assert "discarding the list of an interrupted job" in done["output"]
    assert restarted(log(steps.stats[0])) == []
    assert steps.stats[0][PENDING] is None


def test_input_outside_the_expected_set_is_rejected(results):
    steps = Steps(results, "rejected")
    for done in steps.runs[:len(ACTIONS)]:
        assert done["status"] == 1
        lines = [line for line in done["output"].splitlines()
                 if "rejected" in line]
        assert len(lines) == len(BAD)
        assert all(line.startswith("30-units: rejected, ") and "\t" not in line
                   for line in lines)
    before, after = steps.links()
    assert before == after
    lines = log(steps.stats[0])
    assert verbs(lines, "stop") == verbs(lines, "preset") == []
    assert known(steps.stats[0]) == APP


def test_a_line_without_its_partner_does_not_shift_the_pairs(results):
    steps = Steps(results, "rejected")
    done = steps.runs[-1]
    assert done["status"] == 1
    assert done["output"].count("a path without its tags") == 1
    assert done["output"].count("tags without a path") == 2
    assert "good.service" in known(steps.stats[-1])
    assert "lonely.service" not in done["output"].split("applying")[-1]


# How Conary calls the handler under the real tag descriptions

def files_updates(step):
    """For each "files update" call of the job, the set of its tags."""
    found = []
    inside = False
    for line in step["log"]:
        if line.startswith("CALL "):
            inside = line == "CALL files update"
            if inside:
                found.append(set())
        elif inside and line.startswith("  tags "):
            found[-1].update(line.split()[1:])
    return found


BOTH = [{"units", "unit-program"}]


def test_one_files_update_call_covers_both_tags(calls):
    new, handler_only, both_updated = calls["new"]
    assert files_updates(new) == BOTH
    assert files_updates(both_updated) == BOTH
    assert [files_updates(s) for s in calls["installed"][1:]] == [BOTH, BOTH]
    # a new handler file alone: still one call, with the files of one tag
    assert files_updates(handler_only) in ([{"units"}], [{"unit-program"}])
    assert not any("handler " in line for s in calls["new"]
                   for line in s["log"])
