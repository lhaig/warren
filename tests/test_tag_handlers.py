"""Warren's tag handlers (recipes/warren-tag-handlers), cooked from the real
recipe and installed by the real client into scratch roots (scratch_conary.py)
that hold the dev container's systemd-sysusers and systemd-tmpfiles.

Needs DEVENV_ROOT=1.  systemd-tmpfiles needs /proc in the root: the tests of the
directories skip unless /proc can be mounted, with devenv/run-rmake --root.
The requirements are checked against the real capsules of work/ and skip
without it.

The units handler is tested in test_units_handler.py.  Here a stand-in for
systemctl (fixtures/tag-units-systemctl.sh) shows when 30-units runs.
"""
import hashlib
import os
import stat

import pytest

import scratch_conary
from scratch_conary import create, fixture

TREE = os.path.dirname(scratch_conary.TESTS)
RECIPE = os.path.join(TREE, "recipes", "warren-tag-handlers")
HANDLERS = "warren-tag-handlers"
CAPSULES = ["bash", "coreutils", "systemd", "systemd-sysusers"]
TAGS = "/usr/libexec/conary/tags/"
SYSUSERS = "/usr/lib/sysusers.d/"
TMPFILES = "/usr/lib/tmpfiles.d/"
SERVICE = "/usr/lib/systemd/system/svc.service"
HOME = "/var/lib/warrentest"
ACCOUNTS = ["/etc/passwd", "/etc/group", "/etc/shadow", "/etc/gshadow"]
BINARIES = ["/usr/bin/" + p for p in (
    "systemd-sysusers", "systemd-tmpfiles", "mkdir", "mv", "rm")]


def package(files):
    return [create(path, text) for path, text in sorted(files.items())]


SVC = {
    SYSUSERS + "warrentest.conf": 'u warrentest - "Warren test"\n',
    TMPFILES + "warrentest.conf":
        "d %s 0750 warrentest warrentest -\n"
        "d! %s-boot 0755 root root -\n" % (HOME, HOME),
    SERVICE: "[Service]\nExecStart=/usr/bin/true\n",
}
BASE = {
    SYSUSERS + "base.conf": "u warrenbase -\n",
    TMPFILES + "base.conf": "d /var/lib/warrenbase 0700 warrenbase - -\n",
}
BAD = {
    SYSUSERS + "bad.conf": "this is not a line\n",
    SYSUSERS + "good.conf": "u warrengood -\n",
}
BAD_TMPFILES = {
    TMPFILES + "bad.conf": "this is not a line\n",
    TMPFILES + "good.conf": "d /var/lib/warrengood 0700 root root -\n",
}
# file: the tags it must have
EXACT = {
    SYSUSERS + "exact.conf": ["sysusers"],
    TMPFILES + "exact.conf": ["tmpfiles"],
    "/usr/lib/systemd/system/exact.service": ["units"],
    "/usr/lib/systemd/system/exact@.socket": ["units"],
    "/usr/lib/systemd/system/exact.timer": ["units"],
    "/usr/lib/systemd/system/exact.txt": [],
    # a changed drop-in alone calls nothing
    "/usr/lib/systemd/system/exact.service.d/exact.conf": [],
    SYSUSERS + "sub/nested.conf": [],
    TMPFILES + "sub/nested.conf": [],
    SYSUSERS + "README": [],
    TMPFILES + "exact.conf.bak": [],
}
TAGGED = [("svc", "1", package(SVC)), ("base", "1", package(BASE)),
          ("bad", "1", package(BAD)),
          ("badtmp", "1", package(BAD_TMPFILES)),
          ("exact", "1", package({p: "# nothing\n" for p in EXACT}))]


def up(*items):
    return ["update"] + list(items)


def look(*paths):
    return ["stat"] + list(paths)


def handler(name, *lines):
    return ["run", TAGS + name, "".join(line + "\n" for line in lines)]


# a root with the accounts every system has, and the handlers
SEED = [
    ["write", "/etc/passwd", "root:x:0:0:root:/root:/usr/bin/bash\n", 0o644],
    ["write", "/etc/group", "root:x:0:\n", 0o644],
    ["write", "/etc/shadow", "root:*:20000:0:99999:7:::\n", 0],
    ["write", "/etc/gshadow", "root:::\n", 0],
]
START = SEED + [
    ["write", "/usr/bin/systemctl", fixture("tag-units-systemctl.sh"), 0o755],
    up(HANDLERS + "=1.0")]
PROC = [["proc"]] + START
STATE = look(*ACCOUNTS + [HOME])
MASKS = [["symlink", "/dev/null", "/etc/sysusers.d/warrentest.conf"],
         ["symlink", "/dev/null", "/etc/tmpfiles.d/warrentest.conf"]]
OVERRIDES = [
    ["write", "/etc/sysusers.d/warrentest.conf", "u warrentest 4242\n"],
    ["write", "/etc/tmpfiles.d/warrentest.conf",
     "d %s 0700 root root -\n" % HOME]]
# files on disk that no job gives to the handlers
OTHERS = [["write", SYSUSERS + "other.conf", "u otheruser -\n"],
          ["write", TMPFILES + "other.conf",
           "d /var/lib/other 0755 root root -\n"]]
NEW_HANDLER = up(HANDLERS + "=1.1", "svc=1")
SERVICE_INPUT = [SYSUSERS + "warrentest.conf", TMPFILES + "warrentest.conf"]
REJECTED = [
    SYSUSERS + "../x.conf", SYSUSERS + "sub/x.conf", SYSUSERS + "-x.conf",
    SYSUSERS + "a\tb.conf", SYSUSERS + "x.conf.bak", SYSUSERS + ".conf",
    "/etc/sysusers.d/x.conf", "other.conf", "",
]

SCENARIOS = {
    # no /proc: an image being installed
    "noproc": START + [up("svc=1"), look(*ACCOUNTS + [HOME])],
    "noproc_new_handler": START + [up("base=1"), NEW_HANDLER],
    "exact": START + [up("exact=1"), ["tags", "exact"]],
    "bad": START + [up("bad=1"), look("/etc/passwd")],
    "mask": START + MASKS + [up("svc=1"), look("/etc/passwd")],
    "mask_devnull": START + [["devnull"]] + MASKS
    + [up("svc=1"), look("/etc/passwd")],
    "rejected": START + OTHERS + [
        handler("10-sysusers", *REJECTED),
        handler("10-sysusers", SYSUSERS + "deleted.conf"),
        handler("10-sysusers"),
        look("/etc/passwd"),
        ["write", SYSUSERS + "good.conf", "u warrengood -\n"],
        handler("10-sysusers", SYSUSERS + "-x.conf",
                SYSUSERS + "deleted.conf", SYSUSERS + "good.conf"),
        look("/etc/passwd"),
        handler("20-tmpfiles", TMPFILES + "sub/x.conf"),
    ],
    # with /proc: a system, or an installer that provides it
    "install": PROC + OTHERS + [
        up("svc=1"), STATE,
        handler("10-sysusers", SERVICE_INPUT[0]),
        handler("20-tmpfiles", SERVICE_INPUT[1]),
        STATE,
        handler("10-sysusers"), handler("20-tmpfiles"),
        handler("20-tmpfiles", TMPFILES + "deleted.conf"),
        look("/etc/passwd", "/var/lib/other", HOME + "-boot"),
        up("-svc"), look("/etc/passwd", HOME)],
    "bad_tmpfiles": PROC + [up("badtmp=1"), look("/var/lib/warrengood")],
    "new_handler": PROC + [up("base=1"), NEW_HANDLER, look(HOME)],
    "existing": [["proc"]] + SEED + [
        ["write", "/etc/passwd", "root:x:0:0::/root:/usr/bin/bash\n"
         "warrentest:x:777:777::/:/usr/sbin/nologin\n"],
        ["write", "/etc/group", "root:x:0:\nwarrentest:x:777:\n"],
    ] + START[len(SEED):] + [up("svc=1"), look("/etc/passwd", HOME)],
    "override": PROC + OVERRIDES + [up("svc=1"), look("/etc/passwd", HOME)],
    "mask_proc": PROC + MASKS + [up("svc=1"), look(HOME)],
}


def host_accounts():
    digests = []
    for path in ACCOUNTS:
        try:
            with open(path, "rb") as f:
                digests.append(hashlib.sha256(f.read()).hexdigest())
        except (FileNotFoundError, PermissionError) as e:
            digests.append(type(e).__name__)
    return digests


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    missing = [b for b in BINARIES if not os.path.exists(b)]
    if missing:
        pytest.skip("not here: %s" % ", ".join(missing))
    before = host_accounts()
    result = scratch_conary.run(
        tmp_path_factory.mktemp("handlers"), SCENARIOS,
        recipes=[{"dir": RECIPE},
                 # an update that changes the tmpfiles handler and nothing else
                 {"dir": RECIPE, "version": "1.1",
                  "append": {"20-tmpfiles": "# second build\n"}}],
        packages=[], groups=[],
        binaries=BINARIES, tags_from=[HANDLERS + "=1.0"],
        tagged=TAGGED)
    if "skip" in result:
        pytest.skip(result["skip"])
    result["host"] = (before, host_accounts())
    return result


def steps_of(results, name):
    """The results of the steps of a scenario after the handlers are there."""
    if name in results["skipped"]:
        pytest.skip(results["skipped"][name])
    steps = results["scenarios"][name]
    assert failures(steps[0]) == []
    return steps[1:]


def failures(step):
    """What Conary reported as an error, without the handlers' output."""
    return [e for e in step["errors"] if not e.startswith("handler ")]


def output(step):
    return "".join(e for e in step["errors"] if e.startswith("handler "))


def order(step):
    """The tags of the handlers, in the order their output came."""
    # a call with two tags is labelled "unit-program units:"
    tags = [e.split(":")[0].split()[-1] for e in step["errors"]
            if e.startswith("handler ")]
    return [t for i, t in enumerate(tags) if not i or tags[i - 1] != t]


def names(entry):
    """The account names of a stat result of passwd or group."""
    return [line.split(":")[0] for line in entry[3].splitlines()]


def ids(entry, name):
    for line in entry[3].splitlines():
        fields = line.split(":")
        if fields[0] == name:
            return int(fields[2]), int(fields[3])
    raise AssertionError("no account %s in %r" % (name, entry[3]))


def mode_and_owner(entry):
    assert entry and stat.S_ISDIR(entry[0]), entry
    return stat.S_IMODE(entry[0]), entry[1], entry[2]


def test_each_file_has_exactly_its_tag(results):
    _, tags = steps_of(results, "exact")
    found = tags["tags"]
    assert {path: found[path] for path in EXACT} == EXACT


def test_handlers_run_in_the_order_sysusers_tmpfiles_units(results):
    installed, _ = steps_of(results, "noproc")
    assert failures(installed) == []
    assert order(installed) == ["sysusers", "tmpfiles", "units"]


def test_users_are_created_in_the_root_and_not_on_the_host(results):
    installed, state = steps_of(results, "noproc")
    assert "warrentest" in names(state["stat"]["/etc/passwd"])
    assert "warrentest" in names(state["stat"]["/etc/group"])
    before, after = results["host"]
    assert before == after


def test_without_proc_the_directories_are_left_to_the_boot(results):
    installed, state = steps_of(results, "noproc")
    assert failures(installed) == []
    assert state["stat"][HOME] is None
    assert ("20-tmpfiles: /proc is not mounted: the directories of "
            "warrentest.conf will be created at boot by "
            "systemd-tmpfiles-setup.service\n") in output(installed)


def test_updating_only_the_tmpfiles_handler_keeps_the_order(results):
    base, updated = steps_of(results, "noproc_new_handler")
    assert failures(base) == failures(updated) == []
    assert order(updated) == ["sysusers", "tmpfiles", "units"]
    # every tagged file in the database is given again
    assert "base.conf warrentest.conf will be created" in output(updated)


def test_directory_of_a_new_service_beside_a_new_handler(results):
    base, updated, home = steps_of(results, "new_handler")
    assert failures(base) == failures(updated) == []
    assert "user=yes directory=yes" in output(updated)
    assert stat.S_ISDIR(home["stat"][HOME][0])


def test_malformed_sysusers_file_is_named(results):
    installed, state = steps_of(results, "bad")
    assert "bad.conf:1" in output(installed)
    assert failures(installed) == [TAGS + "10-sysusers failed"]
    # the other file of the same call still counts
    assert "warrengood" in names(state["stat"]["/etc/passwd"])


def test_malformed_tmpfiles_file_is_named(results):
    installed, state = steps_of(results, "bad_tmpfiles")
    assert "bad.conf:1" in output(installed)
    assert failures(installed) == [TAGS + "20-tmpfiles failed"]
    # the other file of the same call still counts
    assert mode_and_owner(state["stat"]["/var/lib/warrengood"]) == (0o700, 0, 0)


@pytest.mark.parametrize("scenario", ["mask", "mask_devnull"])
def test_masked_sysusers_file_creates_nothing(results, scenario):
    installed, state = steps_of(results, scenario)
    assert failures(installed) == []
    assert "warrentest" not in names(state["stat"]["/etc/passwd"])
    assert "will be created" not in output(installed)


def test_paths_outside_the_directory_are_rejected(results):
    rejected, deleted, empty, passwd = steps_of(results, "rejected")[:4]
    assert rejected["status"] == 1
    lines = rejected["output"].splitlines()
    assert len(lines) == len(REJECTED)
    for path, line in zip(REJECTED, lines):
        assert line.startswith("10-sysusers: rejected, not a .conf file")
        assert (path.replace("\t", "\\t") or "''") in line
        assert "\t" not in line
    assert (deleted["status"], empty["status"], empty["output"]) == (0, 0, "")
    assert "skipping deleted.conf" in deleted["output"]
    # no name left is not "every file on the system"
    assert names(passwd["stat"]["/etc/passwd"]) == ["root"]


def test_rejected_and_missing_names_do_not_stop_the_others(results):
    mixed, passwd, tmpfiles = steps_of(results, "rejected")[4:]
    assert mixed["status"] == 1 and "-x.conf" in mixed["output"]
    assert "warrengood" in names(passwd["stat"]["/etc/passwd"])
    assert "otheruser" not in names(passwd["stat"]["/etc/passwd"])
    # a rejected path fails also where the directories are left to the boot
    assert tmpfiles["status"] == 1 and "sub/x.conf" in tmpfiles["output"]


def test_directory_has_its_mode_and_owner(results):
    installed, state = steps_of(results, "install")[:2]
    assert failures(installed) == []
    uid, gid = ids(state["stat"]["/etc/passwd"], "warrentest")
    assert uid and mode_and_owner(state["stat"][HOME]) == (0o750, uid, gid)
    assert "user=yes directory=yes" in output(installed)


def test_a_second_run_changes_nothing(results):
    _, first, sysusers, tmpfiles, second = steps_of(results, "install")[:5]
    assert (sysusers["status"], tmpfiles["status"]) == (0, 0)
    assert second["stat"] == first["stat"]


def test_only_the_given_files_are_applied(results):
    steps = steps_of(results, "install")
    empty_sysusers, empty_tmpfiles, deleted, state = steps[5:9]
    assert [s["status"] for s in steps[5:8]] == [0, 0, 0]
    assert empty_sysusers["output"] == empty_tmpfiles["output"] == ""
    assert "skipping deleted.conf" in deleted["output"]
    assert "otheruser" not in names(state["stat"]["/etc/passwd"])
    assert state["stat"]["/var/lib/other"] is None
    # "!" lines are for the boot
    assert state["stat"][HOME + "-boot"] is None


def test_removal_keeps_users_and_directories(results):
    removed, state = steps_of(results, "install")[9:]
    assert failures(removed) == []
    assert "warrentest" in names(state["stat"]["/etc/passwd"])
    assert stat.S_ISDIR(state["stat"][HOME][0])


def test_existing_user_keeps_its_uid(results):
    installed, state = steps_of(results, "existing")
    assert failures(installed) == []
    assert ids(state["stat"]["/etc/passwd"], "warrentest") == (777, 777)
    assert mode_and_owner(state["stat"][HOME]) == (0o750, 777, 777)


def test_the_administrators_files_win(results):
    installed, state = steps_of(results, "override")
    assert failures(installed) == []
    assert ids(state["stat"]["/etc/passwd"], "warrentest")[0] == 4242
    assert mode_and_owner(state["stat"][HOME]) == (0o700, 0, 0)


def test_masked_tmpfiles_file_creates_nothing(results):
    installed, home = steps_of(results, "mask_proc")
    assert failures(installed) == []
    assert home["stat"][HOME] is None


@pytest.fixture(scope="module")
def requirements(tmp_path_factory):
    capsules = [os.path.join(TREE, "work", "recipes", n) for n in CAPSULES]
    if not all(os.path.isdir(d) for d in capsules):
        pytest.skip("no capsule recipes and rpms in work/")
    result = scratch_conary.run(
        tmp_path_factory.mktemp("requirements"),
        {"real": [["unmet", HANDLERS, CAPSULES],
                  ["unmet", HANDLERS, ["bash"]]]},
        packages=[], groups=[],
        recipes=[{"dir": d} for d in [RECIPE] + capsules])
    if "skip" in result:
        pytest.skip(result["skip"])
    return result["scenarios"]["real"]


def test_requires_the_systemd_programs_as_the_capsules_provide_them(
        requirements):
    everything, without_systemd = requirements
    assert everything["unmet"] == []
    programs = ["file: /usr/bin/" + p for p in
                ("systemctl", "systemd-sysusers", "systemd-tmpfiles")]
    tools = ["file: /usr/bin/" + p for p in
             ("mkdir", "mv", "rm")]
    assert set(tools) <= set(everything["requires"])
    assert set(programs) <= set(everything["requires"])
    assert set(programs) <= set(without_systemd["unmet"])
