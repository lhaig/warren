"""repository.conf is the only place that names the repository hosts."""
import os
import re
import subprocess

import pytest

import repository

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
def tree():
    """The files of the checkout but docs/ and what is generated."""
    for top, dirs, names in os.walk(TOP):
        rel = os.path.relpath(top, TOP)
        dirs[:] = [d for d in dirs if os.path.normpath(os.path.join(rel, d))
                   not in ("work", ".git", "docs", ".deslop")
                   and d not in ("__pycache__", ".pytest_cache")]
        for name in names:
            yield os.path.normpath(os.path.join(rel, name))


def text(path):
    with open(os.path.join(TOP, path), errors="replace") as f:
        return f.read()


def test_no_warren_label_on_the_capsule_host():
    found = {path: text(path) for path in tree()}
    assert any(repository.ONE in content for content in found.values())
    # built here, so that this file is not a hit
    old = repository.CAPSULE_HOST + "@" + "warren"
    assert [path for path, content in found.items() if old in content] == []


def test_recipes_name_no_other_warren_host():
    """A recipe stands alone in the repository, so it spells the host out."""
    hosts = set()
    for path in tree():
        if path.startswith("recipes"):
            hosts.update(re.findall(r"([A-Za-z0-9.-]+)@warren:", text(path)))
    assert hosts == {repository.WARREN_HOST}


def test_shell_and_python_read_the_same_hosts():
    out = subprocess.run(
        ["bash", "-c", '. "$1"; echo "$WARREN_HOST $CAPSULE_HOST"', "bash",
         repository.CONF], capture_output=True, text=True, check=True).stdout
    assert out.split() == [repository.WARREN_HOST, repository.CAPSULE_HOST]
    assert repository.WARREN_HOST != repository.CAPSULE_HOST


def test_scripts_take_the_host_from_the_file():
    """Outside comments, shell and Python code never spells the host."""
    spelled = []
    for path in tree():
        if path.startswith("tests") or path.startswith("recipes") or \
                not path.endswith((".sh", ".py")):
            continue
        for number, line in enumerate(text(path).splitlines(), 1):
            if repository.WARREN_HOST + "@" in line.split("#")[0]:
                spelled.append("%s:%d" % (path, number))
    assert spelled == []


@pytest.mark.parametrize("line", [
    "NAME", "=x", "A B=x", "A=", "A=x y", "A=$(id)", 'A="x"', "A=x;id"])
def test_read_conf_refuses_anything_but_plain_values(tmp_path, line):
    conf = tmp_path / "c"
    conf.write_text("# comment\n\nGOOD=a.b-c\n" + line + "\n")
    with pytest.raises(ValueError):
        repository.read_conf(str(conf))
