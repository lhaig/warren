"""How Conary calls tag handlers and trove scripts: exact logs from the real
client installing real packages into scratch roots (see scratch_conary.py).

Warren's service handlers rest on this behaviour.  The handler logs each call
as "CALL <arguments>" and, per file, its tags and whether it is on disk.
Rollbacks are only faithful as root: run with DEVENV_ROOT=1 for those.
"""
import pytest

import scratch_conary


def up(*items):
    return ["update"] + list(items)


BACK = ["rollback"]
WITH_HANDLER = [up("h=1"), up("s=1")]

SCENARIOS = {
    "life": WITH_HANDLER + [up("s=2"), up("s=3"), up("s=4"), up("-s")],
    "untagged": [up("h=1"), up("u=1"), up("u=2")],
    "handler_in_job": [up("h=1", "s=1"), up("-h"), up("h=1"), up("-h", "-s")],
    "handler_later": [up("s=1"), up("h=1")],
    "renamed": WITH_HANDLER + [up("s=5")],
    "mode": WITH_HANDLER + [up("s=6")],
    "takeover": WITH_HANDLER + [up("-s", "z=1")],
    "handler_updated": WITH_HANDLER + [up("h=2")],
    "both_updated": WITH_HANDLER + [up("h=2", "s=4")],
    "split": [["threshold", 1], up("group-early=1"), up("group-early=2"),
              BACK, BACK],
    "split_late": [["threshold", 1], up("group-late=1")],
    "scripts": [up("h=1"), up("t=1"), up("t=2"), BACK, up("t=2"), up("-t")],
    "rollbacks": WITH_HANDLER + [up("s=2"), up("s=3"), up("s=4"), up("-s"),
                                 BACK, BACK, BACK, BACK, BACK],
    "rollback_handler_removal": WITH_HANDLER + [up("-h"), BACK],
    "rollback_edited": [up("h=1"), up("s=2"),
                        ["write", scratch_conary.UNITS + "a.service",
                         "# edited by the administrator\n"],
                        up("s=3"), BACK],
    "script_rollbacks": [up("h=1"), up("t=1"), up("t=2"), up("-t"),
                         BACK, BACK, BACK],
}


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    result = scratch_conary.run(tmp_path_factory.mktemp("tags"), SCENARIOS)
    if "skip" in result:
        pytest.skip(result["skip"])
    return result


def steps_of(results, name):
    steps = results["scenarios"][name]
    # a handler that fails is only reported; an empty log must not pass for it
    assert [s["errors"] for s in steps] == [[]] * len(steps)
    return steps


def logs(results, name):
    return [s["log"] for s in steps_of(results, name)]


@pytest.fixture
def rollback_logs(results):
    if not results["root"]:
        pytest.skip("rollbacks need DEVENV_ROOT=1: without root the files are "
                    "the caller's and Conary adds a local phase")
    return lambda name: logs(results, name)


# expected log lines

def call(what, *files):
    return ["CALL " + what] + [line for f in files for line in f]


def unit(name, there=True):
    return ["  tags unit", "  %s%s.service %s" % (
        scratch_conary.UNITS, name, "present" if there else "absent")]


def daemon(there=True, units="ab"):
    """The daemon's lines; ``units`` are the unit files that run it."""
    lines = ["  tags unit-program", "  %s %s" % (
        scratch_conary.PROGRAM, "present" if there else "absent")]
    if there:
        lines += ["    run by %s%s.service" % (scratch_conary.UNITS, u)
                  for u in units]
    return lines


EVERY = (unit("a"), unit("b"), daemon())
GONE = (unit("a", False), unit("b", False), daemon(False))
INSTALL = call("files preupdate", *GONE) + call("files update", *EVERY)
REMOVAL = call("files preremove", *EVERY) + call("files remove", *GONE)


def change(*files):
    return call("files preupdate", *files) + call("files update", *files)


UNIT_CHANGED = change(unit("a"))
DAEMON_CHANGED = change(daemon())
BOTH_CHANGED = change(unit("a"), daemon())
# "handler update" reaches one of the handler's two tags: whichever description
# the directory listing gives first
ONE_TAG = [call("handler update", unit("a"), unit("b")),
           call("handler update", daemon())]


def test_first_install_is_preupdate_with_the_files_absent(results):
    assert logs(results, "life")[:2] == [call("handler update"), INSTALL]


def test_update_lists_only_changed_files(results):
    assert logs(results, "life")[2:5] == [UNIT_CHANGED, DAEMON_CHANGED,
                                          BOTH_CHANGED]


def test_removal(results):
    assert logs(results, "life")[5] == REMOVAL


def test_changed_daemon_without_a_tag_calls_nothing(results):
    installed, updated = logs(results, "untagged")[1:]
    assert installed == (call("files preupdate", unit("a", False),
                              unit("b", False))
                         + call("files update", unit("a"), unit("b")))
    assert updated == []


def test_handler_in_the_same_job_gets_no_preupdate(results):
    assert logs(results, "handler_in_job")[0] == call("handler update", *EVERY)


def test_removing_the_handler_calls_only_handler_preremove(results):
    removed, again, with_service = logs(results, "handler_in_job")[1:]
    assert removed == call("handler preremove", *EVERY)
    # installing it again lists every unit, changed or not
    assert again == call("handler update", *EVERY)
    # the service goes in the same job: no "files preremove" or "files remove"
    assert with_service == call("handler preremove", *EVERY)


def test_handler_installed_after_the_service(results):
    assert logs(results, "handler_later") == [[], call("handler update",
                                                       *EVERY)]


def test_renamed_unit(results):
    moved = (unit("a"), unit("c"), daemon(units="ac"))
    assert logs(results, "renamed")[2] == (
        call("files preupdate", unit("a"), unit("c", False), daemon())
        + call("files preremove", unit("b"))
        + call("files update", *moved)
        + call("files remove", unit("b", False)))


def test_mode_change_alone_is_an_update(results):
    assert logs(results, "mode")[2] == BOTH_CHANGED


def test_another_package_taking_over_the_paths_removes_nothing(results):
    assert logs(results, "takeover")[2] == change(*EVERY)


def test_handler_update_reaches_only_one_tag(results):
    assert logs(results, "handler_updated")[2] in ONE_TAG


def test_handler_and_service_updated_in_one_job(results):
    log = logs(results, "both_updated")[2]
    # only preupdate, run by the old handler, names every changed file
    before = call("files preupdate", unit("a"), daemon())
    assert log[:len(before)] == before
    assert log[len(before):] in (
        ONE_TAG[0] + call("files update", daemon()),
        ONE_TAG[1] + call("files update", unit("a")))


def test_split_group_calls_handlers_in_each_job(results):
    first, second = steps_of(results, "split")[:2]
    jobs = [["h"], ["s"], ["group-early"]]
    assert (first["jobs"], second["jobs"]) == (jobs, jobs)
    assert first["log"] == call("handler update") + INSTALL
    handler = second["log"][:-len(UNIT_CHANGED)]
    assert handler in ONE_TAG
    assert second["log"] == handler + UNIT_CHANGED


def test_split_group_runs_this_handler_first_whatever_its_name(results):
    step, = steps_of(results, "split_late")
    assert step["jobs"] == [["zz"], ["s"], ["group-late"]]
    assert step["log"] == call("handler update") + INSTALL


def test_package_trove_scripts(results):
    installed, updated, _, _, erased = logs(results, "scripts")[1:]
    assert installed == (["SCRIPT preInstall"] + INSTALL
                         + ["SCRIPT postInstall"])
    assert updated == (["SCRIPT preUpdate"] + BOTH_CHANGED
                       + ["SCRIPT postUpdate"])
    assert erased == (["SCRIPT preErase"] + REMOVAL + ["SCRIPT postErase"])


def test_rollbacks_of_updates_and_removal(rollback_logs):
    # newest first: removal, both, daemon, unit, install
    assert rollback_logs("rollbacks")[6:] == [
        INSTALL, BOTH_CHANGED, DAEMON_CHANGED, UNIT_CHANGED, REMOVAL]


def test_rollback_of_handler_removal(rollback_logs):
    assert rollback_logs("rollback_handler_removal")[3] == call(
        "handler update", *EVERY)


def test_rollback_after_a_local_edit_calls_twice(rollback_logs):
    # two commits: the older packages, then the edit again (the edited unit
    # has no ExecStart, so only b runs the daemon)
    assert rollback_logs("rollback_edited")[3] == (
        change(daemon(units="b")) + UNIT_CHANGED)


def test_rollback_of_a_split_group(rollback_logs):
    update, install = rollback_logs("split")[2:]
    assert update[:len(UNIT_CHANGED)] == UNIT_CHANGED
    assert update[len(UNIT_CHANGED):] in ONE_TAG
    # the handler goes last, when no tagged file is left
    assert install == REMOVAL + call("handler preremove")


def test_trove_scripts_in_rollbacks(rollback_logs):
    reinstall, downgrade, uninstall = rollback_logs("script_rollbacks")[4:]
    assert reinstall == (["SCRIPT preInstall"] + INSTALL
                         + ["SCRIPT postInstall"])
    assert downgrade == (["SCRIPT preRollback", "SCRIPT preUpdate"]
                         + BOTH_CHANGED
                         + ["SCRIPT postUpdate", "SCRIPT postRollback"])
    assert uninstall == (["SCRIPT preErase"] + REMOVAL
                         + ["SCRIPT postErase"])
