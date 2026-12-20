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
