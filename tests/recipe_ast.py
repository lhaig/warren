"""Helpers of the recipe tests: read a recipe's class, attributes and sources
with ast (a recipe is Python that conary executes, so it is never imported)."""
import ast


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


def code_of(text):
    """The recipe's text without its comment lines."""
    return "\n".join(l for l in text.splitlines()
                     if not l.lstrip().startswith("#"))


class _Macros:
    """Stands for r.macros: attributes are what the recipe set, format()
    expands %(name)s the way Conary does (unknown names stay)."""

    def format(self, text):
        class _Keep(dict):
            def __missing__(self, key):
                return "%(" + key + ")s"
        return text % _Keep(vars(self))


def recorded_setup(text):
    """Run the recipe's setup() against a recorder instead of Conary and
    return (class, macros, [(action, args, kwargs)]).  Actions are the calls
    of r.addSource, r.Run, r.Configure ... in order; the recipe's loops and
    string arithmetic are evaluated, nothing is built."""
    calls = []

    class Recorder:
        def __init__(self):
            self.macros = _Macros()

        def __getattr__(self, name):
            if name.startswith("_"):
                raise AttributeError(name)
            return lambda *a, **k: calls.append((name, a, k))

    scope = {"CPackageRecipe": Recorder, "clearBuildReqs": lambda: None}
    exec(compile(text, "<recipe>", "exec"), scope)
    cls = [v for v in scope.values()
           if isinstance(v, type) and v is not Recorder
           and issubclass(v, Recorder)][0]
    recipe = cls()
    cls.setup(recipe)
    return cls, recipe.macros, calls
