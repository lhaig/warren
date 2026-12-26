"""Run real Conary against a scratch repository and scratch roots.

Everything is below one work directory: an in-process repository (no server, no
port), the packages cooked into it from the inline recipes below, and one root
per scenario.  The packages log to /tagcalls.log in their root: a tag handler
serving the tags "unit" and "unit-program", and for one package every trove
script.

``run(workdir, scenarios)`` runs this file in a subprocess, because cooking and
installing change process-wide Conary state.  A scenario is a list of steps:
["update", "name=version", "-name", ...] (one update job; "-name" erases),
["rollback"] (the newest one), ["refused", "name=version", ...] (an update
that Conary must refuse; returns {"refused": message}), ["write", path, text,
mode] (an edit in the root; mode optional), ["delete", path] and
["threshold", n] (cfg.updateThreshold).  Each update and rollback step returns
{"step", "log", "errors", "warnings", "jobs"}; "errors" also holds handler and
script output, as "handler TAG: line".
["verify", package...] returns {"output"}, what "conary verify" prints for the
root; ["showcs", "name=version"] returns {"output"}, "conary showcs --deps
--all-troves" of the changeset of that version.

For looking into a root and preparing it: ["symlink", target, path],
["devnull"] (a /dev/null node, root only), ["proc"] (mount /proc there until the
scenario ends; where that is refused, the scenario is in "skipped" instead),
["stat", path...] returning {"stat": {path: None or [mode, uid, gid,
text or None]}}, ["run", handler, stdin, action] (chrooted "handler files
action", "update" by default) and ["command", argv...] (a program of this system,
"{root}" in an argument standing for the root) returning {"status", "output"},
["tags", package] returning {"tags": {path:
[tag...]}} of the installed package, and ["unmet", package, [provider...]]
returning {"requires", "unmet"} from the repository.

What is cooked is data too: see ``run``.

For a script that runs cvc and conary itself,
"scratch_conary.py --command REPODIR cvc|conary ARGS..." is that program
against an in-process repository with Warren's host name kept in REPODIR (created by the
first call, reopened by the next ones); it reads the caller's configuration.

Conary skips handlers for a root other than "/" unless the uid is 0.  Without
root, os.getuid and os.lchown are patched while installing; chroot() itself is
real (the dev container's python has cap_sys_chroot).  A rollback without root
is not faithful: the files belong to the caller, so Conary sees local changes
and calls handlers a second time.
"""
import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(TESTS, "fixtures")
LABEL = "scratch@warren:tags"
HANDLER = "/usr/libexec/conary/tags/tag-calls"
LOG = "tagcalls.log"
UNITS = "/usr/lib/systemd/system/"
PROGRAM = "/usr/sbin/d"
SCRIPTS = ("PreInstall", "PostInstall", "PreUpdate", "PostUpdate", "PreErase",
           "PostErase", "PreRollback", "PostRollback")


def fixture(name):
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


def create(path, contents, mode=0o644):
    # without macros=False a "%%" in a script reaches the file as "%"
    return ("r.Create(%r, contents=%r, mode=%s, macros=False)"
            % (path, contents, oct(mode)))


def handler_recipe(comment=""):
    body = [create(HANDLER, fixture("tag-calls-handler.sh") + comment, 0o755)]
    for tag in ("unit", "unit-program"):
        body.append(create("/etc/conary/tags/" + tag,
                           fixture("tag-calls-%s.tagdescription" % tag)))
    return body


def service_recipe(units, program, program_mode=0o755, program_tag=True,
                   scripts=False):
    """``units`` is {name: revision}; ``program`` the daemon's revision."""
    body = [create(UNITS + name + ".service",
                   "# revision %d\n[Service]\nExecStart=-/sbin/d --flag\n" % rev)
            for name, rev in sorted(units.items())]
    body.append(create(PROGRAM, "#!/bin/sh\n# revision %d\n" % program,
                       program_mode))
    body.append("r.TagSpec('unit', %r)" % (UNITS + ".*"))
    if program_tag:
        body.append("r.TagSpec('unit-program', %r)" % PROGRAM)
    if scripts:
        for kind in SCRIPTS:
            body.append("r.Script%s(contents=%r)" % (
                kind, "#!/bin/sh\necho SCRIPT %s >> /%s\n"
                % (kind[0].lower() + kind[1:], LOG)))
    return body


A1 = {"a": 1, "b": 1}
A2 = {"a": 2, "b": 1}
A3 = {"a": 3, "b": 1}

# (name, version, recipe body), in cooking order
PACKAGES = [
    ("h", "1", handler_recipe()),
    ("h", "2", handler_recipe("# second build\n")),
    # the same handler under a name that sorts after the service
    ("zz", "1", handler_recipe()),
    ("s", "1", service_recipe(A1, 1)),
    ("s", "2", service_recipe(A2, 1)),                  # a unit changed
    ("s", "3", service_recipe(A2, 2)),                  # only the daemon
    ("s", "4", service_recipe(A3, 3)),                  # both
    ("s", "5", service_recipe({"a": 1, "c": 1}, 1)),    # b renamed to c
    ("s", "6", service_recipe(A1, 1, program_mode=0o700)),  # only a mode
    ("u", "1", service_recipe(A1, 1, program_tag=False)),
    ("u", "2", service_recipe(A1, 2, program_tag=False)),
    ("z", "1", service_recipe(A1, 1)),                  # same files as s=1
    ("t", "1", service_recipe(A1, 1, scripts=True)),
    ("t", "2", service_recipe(A2, 2, scripts=True)),
]
GROUPS = [
    ("group-early", "1", ("h=1", "s=1")),
    ("group-early", "2", ("h=2", "s=2")),
    ("group-late", "1", ("zz=1", "s=1")),
]


def read_json(path):
    with open(path) as f:
        return json.load(f)


def run(workdir, scenarios, packages=PACKAGES, groups=GROUPS, recipes=(),
        binaries=(), tags_from=(), tagged=(), unsigned_rpms=False,
        rendered=()):
    """Run ``scenarios`` ({name: steps}); returns {"skip": reason} or
    {"root": bool, "scenarios": {name: [step results]},
    "skipped": {name: reason}}.

    Cooked, in this order: ``recipes``, real recipe directories as {"dir"} with
    an optional new "version" and text to "append" to files ({name: text});
    ``packages`` and ``groups``; then ``tagged``, packages cooked while the tag
    descriptions of the installed ``tags_from`` ("name=version") are in this
    system's /etc/conary/tags (root only, and only where that does not exist);
    a ``tagged`` entry is a package like those of ``packages`` or a recipe
    directory like those of ``recipes``.
    ``binaries`` are more programs every root holds.  ``unsigned_rpms`` lets
    a capsule of an rpm that the test built itself be installed: rpm then asks
    for its digests only, not for a signature.  ``rendered`` are whole recipe
    texts as (file name, version, text), cooked after the packages: the result's
    "rendered" maps each file name to None or to why the cook failed."""
    workdir = os.path.realpath(str(workdir))
    with open(os.path.join(workdir, "scenarios.json"), "w") as f:
        json.dump(dict(scenarios=scenarios, packages=packages, groups=groups,
                       recipes=recipes, binaries=binaries,
                       tags_from=tags_from, tagged=tagged,
                       unsigned_rpms=unsigned_rpms, rendered=rendered), f)
    os.mkdir(os.path.join(workdir, "tmp"))
    env = dict(os.environ, HOME=workdir, TMPDIR=os.path.join(workdir, "tmp"))
    p = subprocess.run([sys.executable, os.path.abspath(__file__), workdir],
                       env=env, cwd=workdir, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=600)
    if p.returncode:
        raise RuntimeError("scratch conary run failed (%d)\n%s\n%s"
                           % (p.returncode, p.stdout[-4000:], p.stderr[-8000:]))
    return read_json(os.path.join(workdir, "results.json"))


def can_chroot(path):
    pid = os.fork()
    if not pid:
        try:
            os.chroot(path)
        except OSError:
            os._exit(1)
        os._exit(0)
    return os.waitpid(pid, 0)[1] == 0


def make_root(root, binaries=()):
    """A root holding bash, as /bin/sh, /usr/bin/sh and /usr/bin/bash, and the
    programs ``binaries``, each with the libraries it loads."""
    for program in ["/bin/bash"] + list(binaries):
        out = subprocess.run(["ldd", program], capture_output=True, text=True,
                             check=True).stdout
        for path in [program] + [w for w in out.split() if w.startswith("/")]:
            os.makedirs(os.path.dirname(root + path), exist_ok=True)
            shutil.copy(path, root + path)
    os.symlink("bash", root + "/bin/sh")
    os.makedirs(root + "/usr/bin", exist_ok=True)
    os.makedirs(root + "/usr/sbin")
    os.symlink("../../bin/bash", root + "/usr/bin/sh")
    os.symlink("../../bin/bash", root + "/usr/bin/bash")
    os.symlink("usr/sbin", root + "/sbin")


def open_repository(workdir, name="scratch"):
    """The in-process repository ``name`` kept in ``workdir``, created when it
    is not there yet."""
    from conary import dbstore
    from conary.repository import shimclient
    from conary.repository.netrepos import netserver
    from conary.server import schema

    server = netserver.ServerConfig()
    server.repositoryDB = ("sqlite", workdir + "/repository.db")
    server.contentsDir = ("legacy", [workdir + "/contents"])
    server.tmpDir = workdir + "/tmp"
    server.serverName = [name]
    new = not os.path.exists(server.repositoryDB[1])
    if new:
        os.makedirs(server.tmpDir, exist_ok=True)
        os.mkdir(workdir + "/contents")
        db = dbstore.connect(server.repositoryDB[1], "sqlite")
        schema.loadSchema(db)
        db.commit()
    netrepos = shimclient.NetworkRepositoryServer(server, "http://scratch/")
    if new:
        netrepos.auth.addUser("t", "t")
        netrepos.auth.addRole("t")
        netrepos.auth.addRoleMember("t", "t")
        netrepos.auth.addAcl("t", None, None, write=True, remove=True)
    return netrepos


def shim_client(netrepos, cfg):
    from conary.repository import shimclient
    return shimclient.ShimNetClient(netrepos, "http", 80,
                                    ("t", "t", [], None), cfg)


class Scratch:
    def __init__(self, workdir, src):
        from conary import conarycfg, versions
        from conary.build import loadrecipe, use

        self.workdir = workdir
        netrepos = open_repository(workdir)

        cfg = self.cfg = conarycfg.ConaryConfiguration(False)
        # cooking opens the database below cfg.root
        cfg.root = workdir + "/cookroot"
        cfg.dbPath = "/var/lib/conarydb"
        cfg.buildPath = workdir + "/build"
        cfg.lookaside = workdir + "/lookaside"
        cfg.tmpDir = workdir + "/tmp"
        cfg.buildLabel = versions.Label(LABEL)
        cfg.installLabelPath = conarycfg.CfgLabelList([cfg.buildLabel])
        cfg.name = cfg.contact = "t"
        cfg.autoResolve = False
        archive = src + "/conary_test/archive/"
        shutil.copytree(src + "/config/arch", workdir + "/arch",
                        ignore=shutil.ignore_patterns("Makefile*"))
        cfg.archDirs = [workdir + "/arch"]
        cfg.useDirs = [archive + "use"]
        cfg.defaultMacros = [archive + "macros", archive + "site"]
        cfg.siteConfigPath = [archive + "site"]
        cfg.componentDirs = [src + "/config/components"]
        cfg.policyDirs = os.environ["CONARY_POLICY_PATH"].split(":")
        cfg.enforceManagedPolicy = False
        loadrecipe._defaultsLoaded = True
        cfg.initializeFlavors()
        use.setBuildFlagsFromFlavor(None, cfg.buildFlavor, error=False)
        self.repos = shim_client(netrepos, cfg)

    def cook(self, name, version, classname, body, attributes=""):
        path = "%s/%s.recipe" % (self.workdir, name)
        with open(path, "w") as f:
            f.write("class Scratch(%s):\n    name = %r\n    version = %r\n"
                    "%s    clearBuildReqs()\n    def setup(r):\n%s"
                    % (classname, name, version, attributes,
                       "".join("        %s\n" % line for line in body)))
        self.cook_file(path, version)

    def cook_file(self, path, version):
        from conary import versions
        from conary.build import cook, loadrecipe
        loader = loadrecipe.RecipeLoader(path, self.cfg, self.repos)
        cook.cookObject(self.repos, self.cfg, [loader],
                        versions.VersionFromString(
                            "/%s/%s-1" % (LABEL, version)),
                        prep=False, allowMissingSource=True, ignoreDeps=True)

    def cook_recipe(self, directory, version=None, append={}):
        """Cook a copy of the recipe directory ``directory`` (NAME/NAME.recipe
        and its sources)."""
        name = os.path.basename(directory)
        copy = os.path.join(self.workdir, "recipes",
                            "%s-%s" % (name, version), name)
        shutil.copytree(directory, copy)
        path = "%s/%s.recipe" % (copy, name)
        with open(path) as f:
            text = f.read()
        own = re.search(r"^    version = '(.*)'$", text, re.M)
        if version:
            with open(path, "w") as f:
                f.write(text[:own.start(1)] + version + text[own.end(1):])
        for filename, added in append.items():
            with open(os.path.join(copy, filename), "a") as f:
                f.write(added)
        self.cook_file(path, version or own.group(1))

    def cook_rendered(self, rendered):
        errors = {}
        for filename, version, text in rendered:
            path = os.path.join(self.workdir, filename)
            with open(path, "w") as f:
                f.write(text)
            try:
                self.cook_file(path, version)
            except Exception as e:
                errors[filename] = "%s: %s" % (type(e).__name__, e)
            else:
                errors[filename] = None
        return errors

    def cook_entry(self, recipe):
        self.cook_recipe(recipe["dir"], recipe.get("version"),
                         recipe.get("append", {}))

    def cook_all(self, packages, groups):
        for name, version, body in packages:
            self.cook(name, version, "PackageRecipe", body)
        for name, version, members in groups:
            self.cook(name, version, "GroupRecipe",
                      ["r.add(%r, %r)" % tuple(m.split("=")) for m in members],
                      # the handler needs /usr/bin/sh, which nothing provides
                      "    autoResolve = False\n")

    def unmet(self, package, providers):
        """The requirements of ``package`` that neither it nor the packages
        ``providers`` provide."""
        from conary.deps import deps

        def parts(name):
            found = self.repos.findTrove(self.cfg.buildLabel,
                                         (name, None, None))
            for trove in self.repos.getTroves(found, withFiles=False):
                yield from self.repos.getTroves(
                    list(trove.iterTroveList(strongRefs=True)),
                    withFiles=False)

        requires, provides = deps.DependencySet(), deps.DependencySet()
        for part in parts(package):
            requires.union(part.getRequires())
            provides.union(part.getProvides())
        for name in providers:
            for part in parts(name):
                provides.union(part.getProvides())
        unmet = []
        for depClass, dep in requires.iterDeps():
            one = deps.DependencySet()
            one.addDep(depClass, dep)
            if not provides.satisfies(one):
                unmet.append(str(one))
        return {"requires": str(requires).split("\n"), "unmet": unmet}


class Skip(Exception):
    """A scenario that cannot run here."""


def callback_class():
    from conary import callbacks

    class Recorder(callbacks.UpdateCallback):
        def __init__(self):
            callbacks.UpdateCallback.__init__(self)
            self.errors = []
            self.warnings = []

        def warning(self, msg, *args, **kwargs):
            self.warnings.append(str(msg) % args if args else str(msg))

        def error(self, msg, *args, **kwargs):
            self.errors.append(str(msg) % args if args else str(msg))

        def tagHandlerOutput(self, tag, msg, stderr=False):
            self.errors.append("handler %s: %s" % (tag, msg))

        def troveScriptOutput(self, typ, msg):
            self.errors.append("script %s: %s" % (typ, msg))

        def troveScriptFailure(self, typ, errcode):
            self.errors.append("script %s failed: %s" % (typ, errcode))

    return Recorder


class Root:
    """One scenario's root and the Conary client operations on it."""

    def __init__(self, scratch, name, binaries=()):
        self.scratch = scratch
        self.path = os.path.join(scratch.workdir, "roots", name)
        # handlers chroot here and Conary writes here: never outside workdir
        assert os.path.realpath(self.path).startswith(scratch.workdir + os.sep)
        make_root(self.path, binaries)
        self.proc = None
        # trove scripts are written below the configured tmpDir in the root
        os.makedirs(self.path + scratch.cfg.tmpDir)
        scratch.cfg.root = self.path
        scratch.cfg.updateThreshold = 0

    def _client(self, operation):
        """operation(client, callback) with handlers enabled."""
        from conary import conaryclient
        callback = callback_class()()
        real = os.getuid, os.lchown
        # Conary starts trove scripts in the current directory, which must
        # still exist after their chroot
        os.chdir(self.path)
        if real[0]():
            os.getuid = lambda: 0
            os.lchown = lambda *args: None
        try:
            client = conaryclient.ConaryClient(self.scratch.cfg,
                                               repos=self.scratch.repos)
            client.setUpdateCallback(callback)
            try:
                jobs = operation(client, callback)
            finally:
                client.close()
        finally:
            os.getuid, os.lchown = real
            os.chdir(self.scratch.workdir)
        log = os.path.join(self.path, LOG)
        lines = []
        if os.path.exists(log):
            with open(log) as f:
                lines = f.read().splitlines()
            os.unlink(log)
        return {"log": lines, "errors": callback.errors,
                "warnings": callback.warnings, "jobs": jobs}

    def update(self, *items):
        def operation(client, callback):
            changes = []
            for item in items:
                # "-name" is how updateChangeSet takes an erase
                name, _, version = item.partition("=")
                changes.append((name, (None, None), (version or None, None),
                                not item.startswith("-")))
            job, _ = client.updateChangeSet(changes, resolveDeps=False)
            names = [sorted(set(change[0].split(":")[0] for change in part))
                     for part in job.getJobs()]
            client.applyUpdateJob(job)
            job.close()
            return names

        return self._client(operation)

    def refused(self, *items):
        from conary.conaryclient import update
        from conary.local import database
        try:
            self.update(*items)
        except (update.UpdateError, database.CommitError) as e:
            return {"refused": str(e)}
        raise AssertionError("Conary did not refuse %r" % (items,))

    def verify(self, *packages):
        from conary import conaryclient
        from conary.cmds import verify
        client = conaryclient.ConaryClient(self.scratch.cfg,
                                           repos=self.scratch.repos)
        try:
            return {"output": printed(verify.verify, list(packages), client.db,
                                      self.scratch.cfg)}
        finally:
            client.close()

    def showcs(self, item):
        from conary.cmds import showchangeset
        name, _, version = item.partition("=")
        repos, cfg = self.scratch.repos, self.scratch.cfg
        found, = repos.findTrove(cfg.buildLabel, (name, version, None))
        cs = repos.createChangeSet(
            [(found[0], (None, None), (found[1], found[2]), True)],
            withFiles=True, withFileContents=False,
            primaryTroveList=[found])
        # listed like the changeset that a cook writes, not as an update job
        cs.absolute = True
        return {"output": printed(showchangeset.displayChangeSet, repos, cs,
                                  [], cfg, deps=True, showAllTroves=True)}

    def rollback(self):
        def operation(client, callback):
            name = client.db.getRollbackStack().getList()[-1]
            client.db.applyRollbackList(
                self.scratch.repos, [name],
                transactionCounter=client.db.getTransactionCounter(),
                callback=callback)

        return self._client(operation)

    def inside(self, path):
        return os.path.join(self.path, path.lstrip("/"))

    def mount_proc(self):
        target = self.inside("proc")
        os.makedirs(target, exist_ok=True)
        # never mount anywhere but below the work directory
        assert os.path.realpath(target).startswith(
            self.scratch.workdir + os.sep)
        p = subprocess.run(["mount", "-t", "proc", "proc", target],
                           capture_output=True, text=True)
        if p.returncode:
            raise Skip("cannot mount /proc (use devenv/run-rmake --root): "
                       + p.stderr.strip())
        self.proc = target

    def unmount(self):
        if self.proc:
            subprocess.run(["umount", self.proc], check=True)
            self.proc = None

    def stat(self, path):
        try:
            st = os.lstat(self.inside(path))
        except FileNotFoundError:
            return None
        text = None
        if stat.S_ISREG(st.st_mode):
            with open(self.inside(path), encoding="latin-1") as f:
                text = f.read()
        return [st.st_mode, st.st_uid, st.st_gid, text]

    def run_handler(self, handler, stdin, action="update"):
        def enter():
            os.chroot(self.path)
            os.chdir("/")

        # as Conary starts it
        p = subprocess.run([handler, "files", action], input=stdin,
                           preexec_fn=enter, text=True, timeout=60,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           env={"PATH": "/sbin:/bin:/usr/sbin:/usr/bin"})
        return {"status": p.returncode, "output": p.stdout}

    def command(self, *argv):
        p = subprocess.run([a.replace("{root}", self.path) for a in argv],
                           text=True, timeout=60, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return {"status": p.returncode, "output": p.stdout}

    def tags(self, package):
        from conary import conaryclient
        client = conaryclient.ConaryClient(self.scratch.cfg,
                                           repos=self.scratch.repos)
        try:
            found = {}
            for nvf in client.db.findTrove(None, (package, None, None)):
                for part in client.db.getTrove(*nvf).iterTroveList(
                        strongRefs=True):
                    for item in client.db.iterFilesInTrove(
                            *part, withFiles=True, capsules=False):
                        found[item[1]] = sorted(item[4].tags())
            return {"tags": found}
        finally:
            client.close()

    def step(self, step):
        kind, args = step[0], step[1:]
        if kind == "update":
            return dict(self.update(*args), step=step)
        if kind == "rollback":
            return dict(self.rollback(), step=step)
        if kind == "refused":
            return dict(self.refused(*args), step=step)
        if kind == "verify":
            return dict(self.verify(*args), step=step)
        if kind == "showcs":
            return dict(self.showcs(*args), step=step)
        if kind == "write":
            path = self.inside(args[0])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(args[1])
            if args[2:]:
                os.chmod(path, args[2])
        elif kind == "delete":
            os.unlink(self.inside(args[0]))
        elif kind == "symlink":
            path = self.inside(args[1])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.symlink(args[0], path)
        elif kind == "devnull":
            os.makedirs(self.inside("dev"), exist_ok=True)
            os.mknod(self.inside("dev/null"), stat.S_IFCHR | 0o666,
                     os.makedev(1, 3))
        elif kind == "proc":
            self.mount_proc()
        elif kind == "threshold":
            self.scratch.cfg.updateThreshold = args[0]
        elif kind == "stat":
            return {"step": step, "stat": {p: self.stat(p) for p in args}}
        elif kind == "run":
            return dict(self.run_handler(*args), step=step)
        elif kind == "command":
            return dict(self.command(*args), step=step)
        elif kind == "tags":
            return dict(self.tags(*args), step=step)
        elif kind == "unmet":
            return dict(self.scratch.unmet(*args), step=step)
        else:
            raise ValueError("unknown step %r" % kind)
        return None


def printed(function, *args, **kwargs):
    """What a Conary command prints."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        function(*args, **kwargs)
    return out.getvalue()


def cook_tagged(scratch, config):
    """Cook config["tagged"] with the tag descriptions of config["tags_from"]
    where TagSpec looks for them on the cooking system."""
    if not config["tagged"]:
        return
    seed = Root(scratch, "tag-seed", config["binaries"])
    seed.update(*config["tags_from"])
    source = seed.inside("etc/conary/tags")
    target = "/etc/conary/tags"
    # only in a throwaway container that has no tag descriptions of its own
    assert not os.path.exists("/etc/conary"), "/etc/conary exists"
    try:
        shutil.copytree(source, target)
        for entry in config["tagged"]:
            if isinstance(entry, dict):
                scratch.cook_entry(entry)
            else:
                scratch.cook(entry[0], entry[1], "PackageRecipe", entry[2])
    finally:
        shutil.rmtree("/etc/conary", ignore_errors=True)


def main(workdir):
    src = os.environ.get("CONARY_SRC", "/src")
    sys.path.insert(0, src)
    config = read_json(os.path.join(workdir, "scenarios.json"))
    if not os.environ.get("CONARY_POLICY_PATH"):
        result = {"skip": "CONARY_POLICY_PATH is not set (run in devenv)"}
    elif not can_chroot(workdir):
        result = {"skip": "cannot chroot(); run with DEVENV_ROOT=1"}
    elif config["tagged"] and os.getuid():
        result = {"skip": "cooking with tag descriptions needs DEVENV_ROOT=1"}
    else:
        import conary
        # a mutated copy named by CONARY_SRC must be the one under test
        assert conary.__file__.startswith(os.path.realpath(src) + os.sep), \
            conary.__file__
        if config["unsigned_rpms"]:
            import rpm
            # this process only, which ends with the run
            rpm.addMacro("_pkgverify_level", "digest")
        scratch = Scratch(workdir, src)
        for recipe in config["recipes"]:
            scratch.cook_entry(recipe)
        scratch.cook_all(config["packages"], config["groups"])
        cook_tagged(scratch, config)
        result = {"root": os.getuid() == 0, "scenarios": {}, "skipped": {},
                  "rendered": scratch.cook_rendered(config["rendered"])}
        for name, steps in config["scenarios"].items():
            root = Root(scratch, name, config["binaries"])
            done = []
            try:
                for step in steps:
                    # the last line of output names the step that raised
                    print("STEP", name, step, flush=True, file=sys.stderr)
                    done.append(root.step(step))
            except Skip as e:
                result["skipped"][name] = str(e)
            else:
                result["scenarios"][name] = [d for d in done if d is not None]
            finally:
                # before anything can remove the tree
                root.unmount()
    with open(os.path.join(workdir, "results.json"), "w") as f:
        json.dump(result, f)


def command(repodir, program, *args):
    """``cvc`` or ``conary`` with ARGS against the repository in REPODIR."""
    sys.path.insert(0, os.environ.get("CONARY_SRC", "/src"))
    from conary import conaryclient
    from conary.cmds import conarycmd, cvccmd

    # beside the tests in the checkout; a test runs this file from there
    sys.path.insert(0, os.path.dirname(os.path.dirname(
        os.path.realpath(__file__))))
    import repository
    netrepos = open_repository(os.path.realpath(repodir),
                               repository.WARREN_HOST)
    conaryclient.ConaryClient.createRepos = (
        lambda self, db, cfg, *args, **kwargs: shim_client(netrepos, cfg))
    run_main = {"cvc": cvccmd.main, "conary": conarycmd.main}[program]
    return run_main([program] + list(args))


if __name__ == "__main__":
    if sys.argv[1] == "--command":
        sys.exit(command(*sys.argv[2:]))
    main(sys.argv[1])
