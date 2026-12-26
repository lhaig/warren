"""What Conary does with configuration files across updates, rollback and
removal: Config, InitialContents, a capsule's %config(noreplace) file, and a
tmpfiles.d "z" line on a packaged file.  Real packages, the real client and
scratch roots (scratch_conary.py).  These are Conary's own rules, pinned here
because the service recipes depend on them.

Needs DEVENV_ROOT=1.  The capsule case also needs rpmbuild.
"""
import shutil
import stat
import subprocess

import pytest

import scratch_conary
from scratch_conary import create
from test_tag_handlers import look, up
from test_units_handler import write

CONF = "/etc/app.conf"
INIT = "/etc/app.state"
NOTE = "/usr/share/app/revision"
OTHER = "/etc/app.other"
KEYS = "/etc/app.keys"
ZLINES = "/usr/lib/tmpfiles.d/keys.conf"


def lines(**changed):
    """A configuration file of 14 lines, so that two changes can be far enough
    apart for separate hunks."""
    return "".join(changed.get("k%d" % n, "k%d=shipped" % n) + "\n"
                   for n in range(1, 15))


# the shipped text of each version; a local edit is of line 2
V1 = lines()
DISTANT = lines(k12="k12=shipped-2")
# line 2 (as the local edit), its neighbour (the same hunk) and line 12
SAME = lines(k2="k2=shipped-3", k3="k3=shipped-3", k12="k12=shipped-3")
AGAIN = lines(k2="k2=shipped-4", k3="k3=shipped-3", k12="k12=shipped-3")
LOCAL = lines(k2="k2=local-secret-token")
STATE1, STATE2 = "state shipped one\n", "state shipped two, longer\n"
EDITED = "state written by the daemon on this host\n"
CAP = "/etc/cap.conf"
CACHE = "/etc/app.cache"
GHOST = "/etc/app.ghost"
CAP_RPM = "setting=from-the-rpm\n"
CAP_SOURCE = "setting=from-the-source-package\n"
CAP_LOCAL = "setting=edited-on-this-host\n"
# a group id that this system gives a name the roots do not have
MAPPED_GID = 999


def app(number, conf, state, files=True):
    # OTHER keeps app:config in every version: a file that an update drops is
    # then not the same as a component that goes away
    body = [create(NOTE, "version %s\n" % number),
            create(OTHER, "other\n")]
    if files:
        body += [create(CONF, conf), create(INIT, state),
                 "r.InitialContents(%r)" % INIT.replace(".", r"\.")]
    return ("app", number, body)


def keys(number, text, mode, z_mode):
    return ("keys", number, [
        create(KEYS, text, mode),
        create(ZLINES, "z %s %s root appkeys -\n" % (KEYS, z_mode))])


def cache(number, text, excepted=True):
    body = [create(CACHE, text), "r.Transient(%r)" % CACHE.replace(".", r"\.")]
    if excepted:
        # below /etc a file is Config unless it is excepted
        body.append("r.Config(exceptions=%r)" % CACHE.replace(".", r"\."))
    return ("cache", number, body)


PACKAGES = [
    app("1", V1, STATE1),
    app("2", DISTANT, STATE2),
    app("3", SAME, STATE2),
    app("4", AGAIN, STATE2),
    app("5", V1, STATE1),                      # only the other file changed
    app("6", V1, STATE1, files=False),         # both files dropped
    keys("1", "key one\n", 0o640, "0640"),
    keys("2", "key one\nkey two\n", 0o640, "0640"),
    keys("3", "key one\n", 0o600, "0640"),      # only the mode changed
    keys("4", "key one\n", 0o640, "0660"),      # "z" changes the mode too
    keys("5", "key one\n", 0o600, "0660"),
    cache("1", "cache one\n"),
    cache("2", "cache two, longer\n"),
    # what RPM would list as %ghost: not packaged, made by a tmpfiles.d line
    ("ghost", "1", [create("/usr/lib/tmpfiles.d/ghost.conf",
                           "f %s 0600 root root - first\n" % GHOST)]),
]


def capsule(workdir):
    """A recipe directory for a capsule of a small rpm without scriptlets that
    owns CAP as %config(noreplace).  rpmbuild writes below ``workdir`` only."""
    spec = workdir / "cap.spec"
    spec.write_text(
        "Name: cap\nVersion: 1\nRelease: 1\nSummary: a config file\n"
        "License: Apache-2.0\nBuildArch: noarch\n"
        "%%description\nA config file.\n"
        "%%install\nmkdir -p %%{buildroot}/etc\n"
        "printf '%s' > %%{buildroot}%s\n"
        "%%files\n%%config(noreplace) %s\n"
        % (CAP_RPM.replace("\n", "\\n"), CAP, CAP))
    subprocess.run(
        ["rpmbuild", "-bb", "--define", "_topdir %s" % (workdir / "rpm"),
         "--define", "_tmppath %s" % workdir,
         "--define", "_build_id_links none", str(spec)],
        check=True, capture_output=True, stdin=subprocess.DEVNULL)
    directory = workdir / "cap"
    directory.mkdir()
    rpm, = (workdir / "rpm" / "RPMS" / "noarch").iterdir()
    shutil.copy(rpm, directory)
    (directory / "cap.recipe").write_text(
        "class Cap(CapsuleRecipe):\n    name = 'cap'\n    version = '1'\n"
        "    clearBuildReqs()\n    def setup(r):\n"
        "        r.addCapsule(%r)\n" % rpm.name)
    return str(directory)


FILES = look(CONF, INIT, CONF + ".conflicts", CONF + ".rpmsave",
             CONF + ".rpmnew", INIT + ".rpmsave")
SAVED = {CONF + ".rpmsave", INIT + ".rpmsave"}
EDIT = [write(CONF, LOCAL), write(INIT, EDITED)]
INSTALLED = [up("app=1")]
CHANGED = INSTALLED + EDIT

SCENARIOS = {
    "distant": CHANGED + [up("app=2"), FILES, ["verify", "app"]],
    "same": CHANGED + [up("app=3"), FILES, ["verify", "app"], up("app=4"),
                       FILES],
    "same_rollback": CHANGED + [up("app=3"), ["rollback"], FILES],
    "local_only": CHANGED + [up("app=5"), FILES],
    "unedited": INSTALLED + [up("app=2"), FILES, ["verify", "app"]],
    "deleted": INSTALLED + [["delete", CONF], ["delete", INIT],
                            up("app=5"), FILES],
    "preexisting": [write(INIT, EDITED), up("app=2"), FILES],
    "preexisting_config": [write(CONF, LOCAL), ["refused", "app=2"], FILES],
    "deleted_then_changed": INSTALLED + [["delete", CONF], ["delete", INIT],
                                         up("app=2"), FILES],
    "rollback": CHANGED + [up("app=2"), FILES, ["rollback"], FILES],
    "erase_edited": CHANGED + [up("-app"), FILES, ["rollback"], FILES],
    "erase_unedited": INSTALLED + [up("-app"), FILES],
    "dropped_edited": CHANGED + [up("app=6"), FILES, ["rollback"], FILES],
    "dropped_unedited": INSTALLED + [up("app=6"), FILES],
}

# a root whose appkeys group has an id that names no group of this system
def accounts(gid):
    return [write("/etc/passwd", "root:x:0:0::/root:/bin/sh\n"),
            write("/etc/group", "root:x:0:\nappkeys:x:%d:\n" % gid)]


TMPFILES = ["command", "systemd-tmpfiles", "--root={root}", "--create",
            "keys.conf"]
KEY_FILES = look(KEYS, KEYS + ".conflicts")
KEYED = [up("keys=1"), KEY_FILES, TMPFILES, KEY_FILES]
SCENARIOS.update({
    "z_content": accounts(4242) + KEYED + [
        ["verify", "keys"], up("keys=2"), KEY_FILES, ["verify", "keys"]],
    "z_mode": accounts(4242) + KEYED + [up("keys=3"), KEY_FILES],
    # keys=4 and keys=5 differ in the mode of the packaged file alone
    "z_mode_kept": accounts(4242) + [
        up("keys=4"), TMPFILES, KEY_FILES, up("keys=5"), KEY_FILES,
        ["verify", "keys"]],
    "z_conflicts": accounts(4242) + KEYED + [
        write(KEYS, "key local\n"), up("keys=2"), KEY_FILES],
    "z_mapped": accounts(MAPPED_GID) + KEYED + [
        ["verify", "keys"], up("keys=2"), KEY_FILES],
})

GHOST_TMPFILES = TMPFILES[:-1] + ["ghost.conf"]
SCENARIOS.update({
    "transient": [up("cache=1"), write(CACHE, "local\n"), up("cache=2"),
                  look(CACHE)],
    "ghost": accounts(4242) + [
        up("ghost=1"), look(GHOST), GHOST_TMPFILES, look(GHOST),
        write(GHOST, "written since\n"), GHOST_TMPFILES, look(GHOST),
        up("-ghost"), look(GHOST)],
})

CAPSULE_FILES = look(CAP, CAP + ".rpmsave", CAP + ".rpmnew",
                     CAP + ".rpmorig", CAP + ".conflicts")
CAPSULE_SCENARIOS = {
    "capsule_edited": [up("cap=1"), CAPSULE_FILES, write(CAP, CAP_LOCAL),
                       up("cap=2"), CAPSULE_FILES],
    "capsule_unedited": [up("cap=1"), up("cap=2"), CAPSULE_FILES],
}


def as_root(result):
    """The scenarios; owners and modes mean nothing without root."""
    if "skip" in result:
        pytest.skip(result["skip"])
    if not result["root"]:
        pytest.skip("needs DEVENV_ROOT=1")
    return result["scenarios"]


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    result = scratch_conary.run(tmp_path_factory.mktemp("config"), SCENARIOS,
                                packages=PACKAGES, groups=[])
    return as_root(result)


@pytest.fixture(scope="module")
def capsules(tmp_path_factory):
    if not shutil.which("rpmbuild"):
        pytest.skip("no rpmbuild")
    directory = capsule(tmp_path_factory.mktemp("rpm"))
    result = scratch_conary.run(
        tmp_path_factory.mktemp("capsule"), CAPSULE_SCENARIOS,
        packages=[("cap", "2", [create(CAP, CAP_SOURCE)])], groups=[],
        recipes=[{"dir": directory}], unsigned_rpms=True)
    return as_root(result)


def steps_of(results, name):
    """The steps of a scenario: (the jobs, the stats, the outputs)."""
    steps = results[name]
    jobs = [s for s in steps if "jobs" in s]
    assert [s["errors"] for s in jobs] == [[]] * len(jobs)
    return (jobs, [s["stat"] for s in steps if "stat" in s],
            [s for s in steps if "output" in s or "refused" in s])


def text(entry, path):
    return entry[path][3] if entry[path] else None


def mode_and_owner(entry, path):
    mode, uid, gid, _ = entry[path]
    return stat.S_IMODE(mode), uid, gid


def warned(job):
    """Conary's warnings, without the root they name."""
    return [w[w.index("/etc/"):] if w.startswith("/") else w
            for w in job["warnings"]]


def conflict(job, path=CONF):
    """Assert the one warning of a merge conflict, which names both files."""
    warning, = job["warnings"]
    target = warning.split(" saved as ")[1]
    assert target.endswith(path + ".conflicts")
    assert warning == ("conflicts from merging changes from head into %s "
                       "saved as %s.conflicts" % ((target[:-10],) * 2))


def test_changes_on_distant_lines_are_merged(results):
    jobs, (files,), _ = steps_of(results, "distant")
    assert text(files, CONF) == lines(k2="k2=local-secret-token",
                                      k12="k12=shipped-2")
    assert text(files, CONF + ".conflicts") is None
    assert warned(jobs[-1]) == []


def test_the_same_line_keeps_the_local_text_and_saves_the_shipped_hunk(
        results):
    jobs, (first, _), _ = steps_of(results, "same")
    conflict(jobs[1])
    # the local line stays; k3 is in the same hunk and is rejected with it,
    # k12 is a hunk of its own and applies
    assert text(first, CONF) == lines(k2="k2=local-secret-token",
                                      k12="k12=shipped-3")
    assert text(first, CONF + ".conflicts") == (
        "@@ -0,6 +0,6 @@\n k1=shipped\n-k2=shipped\n-k3=shipped\n"
        "+k2=shipped-3\n+k3=shipped-3\n k4=shipped\n k5=shipped\n"
        " k6=shipped\n")
    # shipped lines only, so the umask's mode gives nothing local away
    assert mode_and_owner(first, CONF + ".conflicts") == (0o644, 0, 0)
    assert "secret" not in text(first, CONF + ".conflicts")
    assert text(first, CONF + ".rpmsave") is None
    assert text(first, CONF + ".rpmnew") is None


def test_a_second_conflict_replaces_the_first_conflicts_file(results):
    jobs, (first, second), _ = steps_of(results, "same")
    conflict(jobs[2])
    assert text(second, CONF) == text(first, CONF)
    assert text(second, CONF + ".conflicts") == (
        "@@ -0,5 +0,5 @@\n k1=shipped\n-k2=shipped-3\n+k2=shipped-4\n"
        " k3=shipped-3\n k4=shipped\n k5=shipped\n")


def test_rollback_keeps_the_local_text_and_the_conflicts_file(results):
    _, (files,), _ = steps_of(results, "same_rollback")
    assert text(files, CONF) == LOCAL
    assert text(files, CONF + ".conflicts").startswith("@@ ")


def test_a_local_edit_stays_when_the_shipped_text_does_not_change(results):
    jobs, (files,), _ = steps_of(results, "local_only")
    assert (text(files, CONF), text(files, INIT)) == (LOCAL, EDITED)
    assert warned(jobs[-1]) == []


def test_an_unedited_config_file_gets_the_new_shipped_text(results):
    jobs, (files,), (verified,) = steps_of(results, "unedited")
    assert text(files, CONF) == DISTANT
    # InitialContents, never edited, keeps the first text all the same
    assert text(files, INIT) == STATE1
    assert warned(jobs[-1]) == []
    assert INIT in verified["output"] and CONF not in verified["output"]


@pytest.mark.parametrize("scenario", ["deleted", "deleted_then_changed"])
def test_a_deleted_file_stays_deleted(results, scenario):
    jobs, (files,), _ = steps_of(results, scenario)
    assert (text(files, CONF), text(files, INIT)) == (None, None)
    assert warned(jobs[-1]) == [
        "%s is missing (use remove if this is intentional)" % path
        for path in (CONF, INIT)]


def test_initial_contents_is_created_then_never_changed(results):
    _, (files,), _ = steps_of(results, "distant")
    assert text(files, INIT) == EDITED           # the shipped text changed
    _, (existing,), _ = steps_of(results, "preexisting")
    # on disk before the first install: accepted as it is
    assert text(existing, INIT) == EDITED
    assert text(existing, CONF) == DISTANT


def test_a_config_file_on_disk_before_the_install_is_refused(results):
    _, (files,), (refused,) = steps_of(results, "preexisting_config")
    assert (CONF + " is in the way of a newly created file in app:config"
            in refused["refused"])
    assert (text(files, CONF), text(files, INIT)) == (LOCAL, None)


def test_rollback_of_an_update_keeps_the_edits(results):
    _, (updated, back), _ = steps_of(results, "rollback")
    assert text(updated, CONF) == lines(k2="k2=local-secret-token",
                                        k12="k12=shipped-2")
    assert (text(back, CONF), text(back, INIT)) == (LOCAL, EDITED)


def saved(entry):
    """Assert that both edited files were moved aside, and nothing else."""
    assert {path for path in entry if entry[path]} == SAVED
    assert text(entry, CONF + ".rpmsave") == LOCAL
    assert text(entry, INIT + ".rpmsave") == EDITED


def restored(entry):
    """Assert that a rollback put the edits back; the copies stay."""
    assert (text(entry, CONF), text(entry, INIT)) == (LOCAL, EDITED)
    assert text(entry, CONF + ".rpmsave") == LOCAL


SAVED_WARNINGS = ["%s saved as %s.rpmsave" % (path, path)
                  for path in (CONF, INIT)]


def test_erase_saves_edited_files(results):
    jobs, (erased, back), _ = steps_of(results, "erase_edited")
    saved(erased)
    assert sorted(warned(jobs[1])) == SAVED_WARNINGS
    restored(back)


def test_an_update_that_drops_edited_files_saves_them(results):
    jobs, (dropped, back), _ = steps_of(results, "dropped_edited")
    saved(dropped)
    assert sorted(warned(jobs[1])) == sorted(SAVED_WARNINGS + [
        "%s has changed but has been removed on head" % path
        for path in (CONF, INIT)])
    restored(back)


@pytest.mark.parametrize("scenario", ["erase_unedited", "dropped_unedited"])
def test_unedited_files_go_with_their_package(results, scenario):
    jobs, (files,), _ = steps_of(results, scenario)
    assert all(entry is None for entry in files.values())
    assert jobs[-1]["warnings"] == []


def test_a_z_line_survives_an_update_of_the_contents(results):
    jobs, (packaged, applied, updated), outputs = steps_of(results,
                                                           "z_content")
    assert mode_and_owner(packaged, KEYS) == (0o640, 0, 0)
    assert mode_and_owner(applied, KEYS) == (0o640, 0, 4242)
    assert mode_and_owner(updated, KEYS) == (0o640, 0, 4242)
    assert text(updated, KEYS) == "key one\nkey two\n"
    for verified in outputs[1], outputs[2]:
        assert "Mod -rw-r-----" in verified["output"]
        assert "--->                          +4242" in verified["output"]


def test_a_z_line_leaves_the_package_free_to_change_the_mode(results):
    _, (_, applied, updated), _ = steps_of(results, "z_mode")
    assert mode_and_owner(applied, KEYS) == (0o640, 0, 4242)
    assert mode_and_owner(updated, KEYS) == (0o600, 0, 4242)


def test_a_mode_changed_on_both_sides_stays_local_without_a_message(results):
    """Conary reports no conflict of file attributes: the package's new mode
    is not applied."""
    jobs, (applied, updated), outputs = steps_of(results, "z_mode_kept")
    assert mode_and_owner(applied, KEYS) == (0o660, 0, 4242)
    assert mode_and_owner(updated, KEYS) == (0o660, 0, 4242)
    assert jobs[-1]["warnings"] == []
    assert "Mod -rw-------" in outputs[-1]["output"]
    assert "---> -rw-rw----" in outputs[-1]["output"]


def test_a_conflict_in_a_protected_file_is_saved_world_readable(results):
    jobs, (_, _, files), _ = steps_of(results, "z_conflicts")
    conflict(jobs[-1], KEYS)
    assert text(files, KEYS) == "key local\n"
    assert mode_and_owner(files, KEYS) == (0o640, 0, 4242)
    assert mode_and_owner(files, KEYS + ".conflicts") == (0o644, 0, 0)
    assert text(files, KEYS + ".conflicts") == (
        "@@ -0,1 +0,2 @@\n key one\n+key two\n")


def test_a_group_id_that_this_system_names_is_kept_under_its_name(results):
    """Conary reads owners with the names of the system it runs on, not of the
    root: verify shows that name, the update writes the number back."""
    import grp
    _, (_, applied, updated), outputs = steps_of(results, "z_mapped")
    assert mode_and_owner(applied, KEYS) == (0o640, 0, MAPPED_GID)
    assert mode_and_owner(updated, KEYS) == (0o640, 0, MAPPED_GID)
    assert grp.getgrgid(MAPPED_GID).gr_name in outputs[1]["output"]


def test_an_update_overwrites_an_edited_transient_file(results):
    jobs, (files,), _ = steps_of(results, "transient")
    assert text(files, CACHE) == "cache two, longer\n"
    assert warned(jobs[-1]) == []


def test_a_transient_file_below_etc_needs_the_config_exception(
        tmp_path_factory):
    with pytest.raises(RuntimeError, match="marked as both a transient file"):
        scratch_conary.run(tmp_path_factory.mktemp("transient"), {},
                           packages=[cache("1", "x\n", excepted=False)],
                           groups=[])


def test_a_tmpfiles_f_line_makes_a_file_that_conary_does_not_own(results):
    _, (none, made, again, removed), _ = steps_of(results, "ghost")
    assert none[GHOST] is None
    assert mode_and_owner(made, GHOST) == (0o600, 0, 0)
    assert text(made, GHOST) == "first"
    assert text(again, GHOST) == text(removed, GHOST) == "written since\n"


def test_an_edited_capsule_config_file_is_saved_as_rpmsave(capsules):
    jobs, (installed, updated), _ = steps_of(capsules, "capsule_edited")
    assert text(installed, CAP) == CAP_RPM
    assert text(updated, CAP) == CAP_SOURCE
    assert text(updated, CAP + ".rpmsave") == CAP_LOCAL
    assert warned(jobs[-1]) == ["%s saved as %s.rpmsave" % (CAP, CAP)]
    for suffix in (".rpmnew", ".rpmorig", ".conflicts"):
        assert text(updated, CAP + suffix) is None


def test_an_unedited_capsule_config_file_is_just_replaced(capsules):
    jobs, (updated,), _ = steps_of(capsules, "capsule_unedited")
    assert text(updated, CAP) == CAP_SOURCE
    assert text(updated, CAP + ".rpmsave") is None
    assert jobs[-1]["warnings"] == []
