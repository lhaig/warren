"""Helpers of the recipe tests: read a recipe's class, attributes and sources
with ast (a recipe is Python that conary executes, so it is never imported)."""
import ast
import os
import subprocess
import tempfile


# the packages stage 2 rebuilds and compiles (kernel-headers has its own test
# file and no code)
REBUILT = ["m4", "gmp", "mpfr", "libmpc", "binutils", "glibc", "gcc"]


def class_of(text):
    """The one class of a recipe."""
    classes = [n for n in ast.parse(text).body if isinstance(n, ast.ClassDef)]
    assert len(classes) == 1
    return classes[0]


def attr(cls, name):
    """The literal value of the class attribute NAME."""
    for n in cls.body:
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == name):
            return ast.literal_eval(n.value)
    raise AssertionError("no class attribute " + name)


def source_urls(text):
    """The first argument of every r.addSource call."""
    return [ast.literal_eval(n.args[0]) for n in ast.walk(ast.parse(text))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "addSource"]


def checksum_before_extraction(text):
    """Assert that one r.Run checks the pinned %(sha256)s and runs before the
    one r.Run that extracts the tarball."""
    lines = [l.strip() for l in text.splitlines()]
    check = [i for i, l in enumerate(lines)
             if l.startswith("r.Run(") and "sha256sum -c" in l]
    extract = [i for i, l in enumerate(lines)
               if l.startswith("r.Run(") and "tar -x" in l]
    assert len(check) == 1 and len(extract) == 1
    assert check[0] < extract[0]
    assert "%(sha256)s" in lines[check[0]]
    assert "r.macros.sha256 = r.sha256" in lines
    checksum_decides(ast.literal_eval(lines[check[0]][len("r.Run("):-1]))


def checksum_decides(step):
    """Run STEP, the checksum command, with a sha256sum that accepts and one
    that refuses: the step must succeed and fail with it."""
    with tempfile.TemporaryDirectory() as d:
        fake = os.path.join(d, "sha256sum")
        for rc in (0, 1):
            with open(fake, "w") as f:
                f.write("#!/bin/sh\ncat > /dev/null\nexit %d\n" % rc)
            os.chmod(fake, 0o755)
            got = subprocess.run(
                ["sh", "-ec", step.replace("%(", "(")], cwd=d,
                env=dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"]),
                capture_output=True)
            assert (got.returncode == 0) == (rc == 0), step


def code_of(text):
    """The recipe's text without its comment lines."""
    return "\n".join(l for l in text.splitlines()
                     if not l.lstrip().startswith("#"))


# the stage-1 toolchain a stage-2 recipe names, by component: the bare names
# binutils and glibc-devel are Fedora capsules
TOOLCHAIN = [
    "gcc:runtime", "gcc:devel", "gcc:devellib", "gcc:lib",
    "glibc:runtime", "glibc:lib", "glibc:devel", "glibc:devellib",
    "binutils:runtime", "binutils:lib", "kernel-headers:devel"]
# names a stage-2 recipe must not ask for: capsules, and tcl:devellib, which
# requires the capsule glibc-devel
NOT_IN_STAGE2 = {"gcc", "gcc-c++", "libstdc++-devel", "glibc-devel",
                 "binutils", "tcl:devel", "tcl:devellib"}


def check_stage2_requirements(reqs, others):
    """REQS are the toolchain components, the components OTHERS, and plain
    names, none of them a toolchain capsule."""
    assert len(reqs) == len(set(reqs))
    assert not NOT_IN_STAGE2 & set(reqs), sorted(NOT_IN_STAGE2 & set(reqs))
    assert {r for r in reqs if ":" in r} == set(TOOLCHAIN) | set(others)
    need = {"make", "conary", "conary-policy", "bash", "coreutils",
            "filesystem", "findutils", "gawk", "grep", "sed", "tar", "xz",
            "diffutils"}
    assert need <= set(reqs), sorted(need - set(reqs))


def logs_the_toolchain(text):
    """Assert that one step of setup() logs the compiler, assembler, linker and
    libc that build the package, before anything is configured or made."""
    _, _, calls = recorded_setup(text)
    parts = ("gcc --version | head -n 1", "as --version | head -n 1",
             "ld --version | head -n 1",
             "conary query --full-versions gcc:runtime binutils:runtime "
             "glibc:lib", "sha256sum", "/usr/lib64/libc.so.6")
    log = [i for i, (n, a, _) in enumerate(calls)
           if n == "Run" and all(p in a[0] for p in parts)]
    build = [i for i, (n, a, _) in enumerate(calls)
             if n in ("Configure", "Make")
             or n == "Run" and "../configure" in a[0]]
    assert len(log) == 1 and build and log[0] < build[0]


class _Macros:
    """Stands for r.macros: attributes are what the recipe set, format()
    expands %(name)s the way Conary does (unknown names stay)."""

    def format(self, text):
        class _Keep(dict):
            def __missing__(self, key):
                return "%(" + key + ")s"
        return text % _Keep(vars(self))


def recorded_setup(text, version=None):
    """Run the recipe's setup() against a recorder instead of Conary and
    return (class, macros, [(action, args, kwargs)]).  Actions are the calls
    of r.addSource, r.Run, r.Configure ... in order; the recipe's loops and
    string arithmetic are evaluated, nothing is built.  ``version`` replaces
    the recipe's own."""
    calls = []

    class Recorder:
        def __init__(self):
            self.macros = _Macros()

        def __getattr__(self, name):
            if name.startswith("_"):
                raise AttributeError(name)
            return lambda *a, **k: calls.append((name, a, k))

    scope = {"CPackageRecipe": Recorder, "PackageRecipe": Recorder,
             "clearBuildReqs": lambda: None}
    exec(compile(text, "<recipe>", "exec"), scope)
    cls, = [v for v in scope.values()
            if isinstance(v, type) and v is not Recorder
            and issubclass(v, Recorder)]
    recipe = cls()
    if version is not None:
        recipe.version = version
    cls.setup(recipe)
    return cls, recipe.macros, calls
