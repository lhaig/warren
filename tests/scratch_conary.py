"""Run real Conary against a scratch repository and scratch roots.

Everything is below one work directory: an in-process repository (no server, no
port), the packages cooked into it from the inline recipes below, and one root
per scenario.  The packages log to /tagcalls.log in their root: a tag handler
serving the tags "unit" and "unit-program", and for one package every trove
script.

``run(workdir, scenarios)`` runs this file in a subprocess, because cooking and
installing change process-wide Conary state.  A scenario is a list of steps:
["update", "name=version", "-name", ...] (one update job; "-name" erases),
["rollback"] (the newest one), ["write", path, text] (an edit in the root) and
["threshold", n] (cfg.updateThreshold).  Each update and rollback step returns
{"step", "log", "errors", "jobs"}.

Conary skips handlers for a root other than "/" unless the uid is 0.  Without
root, os.getuid and os.lchown are patched while installing; chroot() itself is
real (the dev container's python has cap_sys_chroot).  A rollback without root
is not faithful: the files belong to the caller, so Conary sees local changes
and calls handlers a second time.
"""
import json
import os
import shutil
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


def run(workdir, scenarios):
    """Run ``scenarios`` ({name: steps}); returns {"skip": reason} or
    {"root": bool, "scenarios": {name: [step results]}}."""
    workdir = os.path.realpath(str(workdir))
    with open(os.path.join(workdir, "scenarios.json"), "w") as f:
        json.dump(scenarios, f)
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


def make_root(root):
    """A root holding bash, as /bin/sh and /usr/bin/sh."""
    out = subprocess.run(["ldd", "/bin/bash"], capture_output=True, text=True,
                         check=True).stdout
    for path in ["/bin/bash"] + [w for w in out.split() if w.startswith("/")]:
        os.makedirs(os.path.dirname(root + path), exist_ok=True)
        shutil.copy(path, root + path)
    os.symlink("bash", root + "/bin/sh")
    os.makedirs(root + "/usr/bin")
    os.makedirs(root + "/usr/sbin")
    os.symlink("../../bin/bash", root + "/usr/bin/sh")
    os.symlink("usr/sbin", root + "/sbin")


class Scratch:
    def __init__(self, workdir, src):
        from conary import conarycfg, dbstore, versions
        from conary.build import loadrecipe, use
        from conary.repository import shimclient
        from conary.repository.netrepos import netserver
        from conary.server import schema

        self.workdir = workdir
        server = netserver.ServerConfig()
        server.repositoryDB = ("sqlite", workdir + "/repository.db")
        server.contentsDir = ("legacy", [workdir + "/contents"])
        server.tmpDir = workdir + "/tmp"
        server.serverName = ["scratch"]
        os.mkdir(workdir + "/contents")
        db = dbstore.connect(server.repositoryDB[1], "sqlite")
        schema.loadSchema(db)
        db.commit()
        netrepos = shimclient.NetworkRepositoryServer(server, "http://scratch/")
        netrepos.auth.addUser("t", "t")
        netrepos.auth.addRole("t")
        netrepos.auth.addRoleMember("t", "t")
        netrepos.auth.addAcl("t", None, None, write=True, remove=True)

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
        self.repos = shimclient.ShimNetClient(netrepos, "http", 80,
                                              ("t", "t", [], None), cfg)

    def cook(self, name, version, classname, body, attributes=""):
        from conary import versions
        from conary.build import cook, loadrecipe
        path = "%s/%s.recipe" % (self.workdir, name)
        with open(path, "w") as f:
            f.write("class Scratch(%s):\n    name = %r\n    version = %r\n"
                    "%s    clearBuildReqs()\n    def setup(r):\n%s"
                    % (classname, name, version, attributes,
                       "".join("        %s\n" % line for line in body)))
        loader = loadrecipe.RecipeLoader(path, self.cfg, self.repos)
        cook.cookObject(self.repos, self.cfg, [loader],
                        versions.VersionFromString(
                            "/%s/%s-1" % (LABEL, version)),
                        prep=False, allowMissingSource=True, ignoreDeps=True)

    def cook_all(self):
        for name, version, body in PACKAGES:
            self.cook(name, version, "PackageRecipe", body)
        for name, version, members in GROUPS:
            self.cook(name, version, "GroupRecipe",
                      ["r.add(%r, %r)" % tuple(m.split("=")) for m in members],
                      # the handler needs /usr/bin/sh, which nothing provides
                      "    autoResolve = False\n")


def callback_class():
    from conary import callbacks

    class Recorder(callbacks.UpdateCallback):
        def __init__(self):
            callbacks.UpdateCallback.__init__(self)
            self.errors = []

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

    def __init__(self, scratch, name):
        self.scratch = scratch
        self.path = os.path.join(scratch.workdir, "roots", name)
        # handlers chroot here and Conary writes here: never outside workdir
        assert os.path.realpath(self.path).startswith(scratch.workdir + os.sep)
        make_root(self.path)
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
        return {"log": lines, "errors": callback.errors, "jobs": jobs}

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

    def rollback(self):
        def operation(client, callback):
            name = client.db.getRollbackStack().getList()[-1]
            client.db.applyRollbackList(
                self.scratch.repos, [name],
                transactionCounter=client.db.getTransactionCounter(),
                callback=callback)

        return self._client(operation)

    def step(self, step):
        kind, args = step[0], step[1:]
        if kind == "update":
            return dict(self.update(*args), step=step)
        if kind == "rollback":
            return dict(self.rollback(), step=step)
        if kind == "write":
            path = os.path.join(self.path, args[0].lstrip("/"))
            with open(path, "w") as f:
                f.write(args[1])
        elif kind == "threshold":
            self.scratch.cfg.updateThreshold = args[0]
        else:
            raise ValueError("unknown step %r" % kind)
        return None


def main(workdir):
    src = os.environ.get("CONARY_SRC", "/src")
    sys.path.insert(0, src)
    if not os.environ.get("CONARY_POLICY_PATH"):
        result = {"skip": "CONARY_POLICY_PATH is not set (run in devenv)"}
    elif not can_chroot(workdir):
        result = {"skip": "cannot chroot(); run with DEVENV_ROOT=1"}
    else:
        import conary
        # a mutated copy named by CONARY_SRC must be the one under test
        assert conary.__file__.startswith(os.path.realpath(src) + os.sep), \
            conary.__file__
        scenarios = read_json(os.path.join(workdir, "scenarios.json"))
        scratch = Scratch(workdir, src)
        scratch.cook_all()
        result = {"root": os.getuid() == 0, "scenarios": {}}
        for name, steps in scenarios.items():
            root = Root(scratch, name)
            done = []
            for step in steps:
                # the last line of output names the step that raised
                print("STEP", name, step, flush=True, file=sys.stderr)
                done.append(root.step(step))
            result["scenarios"][name] = [d for d in done if d is not None]
    with open(os.path.join(workdir, "results.json"), "w") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main(sys.argv[1])
