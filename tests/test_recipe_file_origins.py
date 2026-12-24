"""Every file a recipe installs as it got it (a unit, a configuration file) has
a recorded origin in the recipe's class attribute file_origins:

    file_origins = {
        'a.conf': 'Warren',
        'a.service': 'Fedora rpms/NAME <40 hex commit>, LICENCE',
        'b.service': 'Upstream NAME VERSION, LICENCE',
    }

A source is installed when r.addSource or r.addArchive gives it a dest or dir,
or when r.Install, r.Copy, r.Move or a copying command of an r.Run that writes
below the destdir names it.  A source given neither (a patch, a check script)
only reaches the build directory and needs no entry.  Each recipe's setup() runs
against a recorder, for every version of a recipe with a "revisions" table.
"""
import fnmatch
import glob
import os
import posixpath
import re

import pytest

from recipe_ast import recorded_setup

RECIPES = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "recipes")
COPIERS = {"install", "cp", "mv", "cat", "sed", "tee"}
LICENCE = r"[A-Za-z0-9][A-Za-z0-9.+() -]*"
ORIGIN = re.compile(
    r"Warren"
    r"|Fedora rpms/[A-Za-z0-9][A-Za-z0-9._+-]* [0-9a-f]{40}, " + LICENCE +
    r"|Upstream [A-Za-z0-9][A-Za-z0-9._+-]* [0-9][A-Za-z0-9._+~-]*, "
    + LICENCE)


def named(sources, words):
    """The part of ``sources`` that the words of a command name, as paths or
    patterns; relative names are of the build directory."""
    patterns = [posixpath.normpath(w.replace("%(builddir)s/", ""))
                for w in words]
    return {name: source for name, source in sources.items()
            if any(fnmatch.fnmatch(name, p) for p in patterns)}


def installed_sources(calls, macros):
    """{file name: source name} of the sources that the calls install."""
    sources, installed = {}, {}
    for action, args, kwargs in calls:
        if action in ("addSource", "addArchive"):
            source = macros.format(args[0])
            name = posixpath.basename(source)
            sources[name] = source
            if "dest" in kwargs or "dir" in kwargs:
                installed[name] = source
        elif action in ("Install", "Copy", "Move"):
            installed.update(named(sources, args[:-1]))
        elif action == "Run":
            # a command of it that copies below the destdir; a check script
            # that is only given the destdir is not installed by that
            for command in re.split(r"[;|&\n]+",
                                    args[0].replace("\\\n", " ")):
                words = re.split(r"[\s<>'\"]+", command)
                if "%(destdir)s" in command and COPIERS & set(words):
                    installed.update(named(sources, filter(None, words)))
    return installed


def problems(directory):
    """What is wrong with the file origins of the recipe in ``directory``."""
    name = os.path.basename(directory)
    with open(os.path.join(directory, name + ".recipe")) as f:
        text = f.read()
    # raises when the recipe cannot be evaluated: never a recipe passed over
    cls, macros, calls = recorded_setup(text)
    installed = installed_sources(calls, macros)
    for version in getattr(cls, "revisions", ()):
        _, macros, calls = recorded_setup(text, version=version)
        installed.update(installed_sources(calls, macros))
    origins = getattr(cls, "file_origins", {})

    found = []
    for file, source in sorted(installed.items()):
        if "://" not in source and not os.path.isfile(
                os.path.join(directory, source)):
            found.append("%s: not in the recipe directory" % file)
        if file not in origins:
            found.append("%s: installed without an origin" % file)
    for file, origin in sorted(origins.items()):
        if file not in installed:
            found.append("%s: has an origin and is not installed" % file)
        if not ORIGIN.fullmatch(origin):
            found.append("%s: unknown form of origin %r" % (file, origin))
    return found


@pytest.mark.parametrize("directory", sorted(glob.glob(RECIPES + "/*")),
                         ids=os.path.basename)
def test_every_installed_file_has_its_origin(directory):
    assert problems(directory) == []


def test_the_recipes_with_installed_files_are_seen():
    for name in ("warren-tag-handlers", "warren-test-service"):
        with open(os.path.join(RECIPES, name, name + ".recipe")) as f:
            _, macros, calls = recorded_setup(f.read())
        assert installed_sources(calls, macros), name


COMMIT = "0123456789abcdef" * 2 + "01234567"
FEDORA = "Fedora rpms/chrony %s, GPL-2.0-only" % COMMIT
ADD = "r.addSource('a.service', dest='%(sysconfdir)s/')"


def sample(tmp_path, setup, origins=None, files=("a.service", "b.conf")):
    directory = tmp_path / "sample"
    directory.mkdir()
    for name in files:
        (directory / name).write_text("x\n")
    attribute = "" if origins is None else "    file_origins = %r\n" % origins
    (directory / "sample.recipe").write_text(
        "class Sample(PackageRecipe):\n    name = 'sample'\n"
        "    version = '1'\n%s    def setup(r):\n%s"
        % (attribute, "".join("        %s\n" % line for line in setup)))
    return str(directory)


@pytest.mark.parametrize("origin", [
    "Warren", FEDORA, "Upstream chrony 4.8, GPL-2.0-only",
    "Fedora rpms/a %s, GPL-2.0-or-later AND MIT" % COMMIT])
def test_a_complete_sample_passes(tmp_path, origin):
    assert problems(sample(tmp_path, [ADD], {"a.service": origin})) == []


def test_a_source_that_is_not_installed_needs_no_origin(tmp_path):
    assert problems(sample(tmp_path, [
        "r.addSource('a.service')", "r.Run('cat a.service')",
        "r.Run('sh a.service %(destdir)s && cp x %(destdir)s/')",
        "r.addSource('https://example.org/t.tar.xz')"])) == []


@pytest.mark.parametrize("setup", [
    [ADD],
    ["r.addSource('a.service', dir='%(sysconfdir)s')"],
    ["for f in ('a.service',):",
     "    r.addSource(f, dest='%(sysconfdir)s/')"],
    ["r.addSource('a.service')",
     "r.Install('a.service', '%(sysconfdir)s/')"],
    ["r.addSource('a.service')",
     "r.Copy('%(builddir)s/a.service', '%(sysconfdir)s/x')"],
    ["r.addSource('a.service')", "r.Move('*.service', '%(sysconfdir)s/')"],
    ["r.addSource('a.service')",
     "r.Run('install -m 644 a.service %(destdir)s/etc/x')"],
    ["r.addSource('a.service')",
     r"r.Run('install -m 644 a.service \\\n %(destdir)s/etc/x')"],
    ["r.addSource('a.service')", "r.Run('cp ./a.service %(destdir)s/etc/')"],
    ["r.addSource('a.service')", "r.Run('cp *.service %(destdir)s/etc/')"],
    ["r.addSource('a.service')",
     "r.Run('cp %(builddir)s/a.service %(destdir)s/etc/')"],
    ["r.addSource('a.service')",
     "r.Install('./a.service', '%(sysconfdir)s/')"],
    ["r.addArchive('a.service', dir='%(datadir)s')"],
    ["r.addSource('https://src.fedoraproject.org/x/a.service',"
     " dest='%(sysconfdir)s/')"],
], ids=["dest", "dir", "loop", "install", "copy", "move", "run",
        "run-continued", "run-dot", "run-glob", "run-builddir", "install-dot",
        "archive", "url"])
def test_an_installed_file_without_an_origin_fails(tmp_path, setup):
    assert problems(sample(tmp_path, setup)) == [
        "a.service: installed without an origin"]


def test_one_missing_entry_fails(tmp_path):
    directory = sample(tmp_path,
                       [ADD, "r.addSource('b.conf', dest='/etc/')"],
                       {"a.service": "Warren"})
    assert problems(directory) == ["b.conf: installed without an origin"]


def test_an_entry_for_no_installed_file_fails(tmp_path):
    directory = sample(tmp_path, [ADD, "r.addSource('b.conf')"], {
        "a.service": "Warren", "b.conf": "Warren", "gone.conf": "Warren"})
    assert problems(directory) == [
        "b.conf: has an origin and is not installed",
        "gone.conf: has an origin and is not installed"]


def test_an_installed_file_that_is_not_there_fails(tmp_path):
    directory = sample(tmp_path, [ADD], {"a.service": "Warren"}, files=())
    assert problems(directory) == ["a.service: not in the recipe directory"]


@pytest.mark.parametrize("origin", [
    "fedora rpms/chrony %s, MIT" % COMMIT,
    "Fedora rpms/chrony %s, MIT" % COMMIT[:12],
    "Fedora rpms/chrony %s, MIT" % COMMIT.replace("a", "g"),
    "Fedora rpms/chrony, MIT",
    "Fedora rpms/chrony %s" % COMMIT,
    "Fedora rpms/chrony %s, " % COMMIT,
    "Upstream chrony, GPL-2.0-only",
    "Upstream chrony 4.8",
    "Warren, probably",
    "",
])
def test_an_origin_in_another_form_fails(tmp_path, origin):
    assert problems(sample(tmp_path, [ADD], {"a.service": origin})) == [
        "a.service: unknown form of origin %r" % origin]


def test_every_version_of_a_table_is_looked_at(tmp_path):
    directory = sample(tmp_path, [
        "if r.version == '2':",
        "    r.addSource('a.service', dest='/etc/')"])
    path = os.path.join(directory, "sample.recipe")
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(text.replace("    def setup",
                             "    revisions = {'1': 1, '2': 2}\n    def setup"))
    assert problems(directory) == ["a.service: installed without an origin"]


def test_a_recipe_that_cannot_be_evaluated_fails(tmp_path):
    with pytest.raises(Exception):
        problems(sample(tmp_path, ["unknown_name()"]))
