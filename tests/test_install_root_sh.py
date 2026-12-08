"""lib/root_guard.sh: root_prepare only ever touches the checked ROOT."""
import os
import re
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(HERE, "lib", "root_guard.sh")


def prepare(root, force=0):
    return subprocess.run(
        ["bash", "-c", '. "$1" && root_prepare "$2" "$3"', "x", LIB,
         str(root), str(force)], capture_output=True, text=True)


def test_creates_a_missing_root(tmp_path):
    r = prepare(tmp_path / "root")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "root").is_dir()


def test_accepts_an_empty_root(tmp_path):
    (tmp_path / "root").mkdir()
    assert prepare(tmp_path / "root").returncode == 0


def test_refuses_a_non_empty_root_without_force(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "f").write_text("x")
    r = prepare(root)
    assert r.returncode == 1
    assert "not empty" in r.stderr
    assert (root / "f").exists()


def test_force_recreates_root_and_leaves_siblings(tmp_path):
    root = tmp_path / "root"
    (root / "usr").mkdir(parents=True)
    (root / "usr" / "f").write_text("x")
    (tmp_path / "sibling").write_text("keep")
    (tmp_path / "root2").mkdir()
    (tmp_path / "root2" / "g").write_text("keep")
    r = prepare(root, 1)
    assert r.returncode == 0, r.stderr
    assert root.is_dir() and not any(root.iterdir())
    assert (tmp_path / "sibling").read_text() == "keep"
    assert (tmp_path / "root2" / "g").read_text() == "keep"


def test_refuses_a_symlink_even_with_force(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "f").write_text("keep")
    link = tmp_path / "root"
    link.symlink_to(target)
    r = prepare(link, 1)
    assert r.returncode == 1
    assert "symlink" in r.stderr
    assert (target / "f").read_text() == "keep"


def test_refuses_a_path_through_a_symlinked_parent(tmp_path):
    real = tmp_path / "real"
    (real / "root").mkdir(parents=True)
    (real / "root" / "f").write_text("keep")
    (tmp_path / "alias").symlink_to(real)
    r = prepare(tmp_path / "alias" / "root", 1)
    assert r.returncode == 1
    assert (real / "root" / "f").read_text() == "keep"


def test_refuses_dangerous_paths(tmp_path):
    for bad in ("/", "/build", "relative/root", str(tmp_path) + "/a/../b",
                str(tmp_path) + "/a/", str(tmp_path) + "//a", ""):
        r = prepare(bad, 1)
        assert r.returncode == 1, bad


def test_refuses_a_file(tmp_path):
    (tmp_path / "root").write_text("x")
    r = prepare(tmp_path / "root", 1)
    assert r.returncode == 1
    assert (tmp_path / "root").read_text() == "x"


def test_refuses_a_dangling_symlink(tmp_path):
    link = tmp_path / "root"
    link.symlink_to(tmp_path / "nowhere")
    r = prepare(link, 1)
    assert r.returncode == 1
    assert "symlink" in r.stderr
    assert not (tmp_path / "nowhere").exists()


# --- completion marker: a half-installed root is never imaged ----------------

def ok_call(fn, root):
    return subprocess.run(
        ["bash", "-c", '. "$1" && "$2" "$3"', "x", LIB, fn, str(root)],
        capture_output=True, text=True)


def test_marker_is_a_sibling_of_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert ok_call("root_ok_set", root).returncode == 0
    assert (tmp_path / "root.ok").exists() and not any(root.iterdir())
    assert ok_call("root_ok_require", root).returncode == 0
    assert ok_call("root_ok_clear", root).returncode == 0
    assert not (tmp_path / "root.ok").exists()
    r = ok_call("root_ok_require", root)
    assert r.returncode == 1 and "root.ok" in r.stderr
    # clearing an absent marker is fine
    assert ok_call("root_ok_clear", root).returncode == 0


def test_install_root_clears_before_prepare_and_sets_after_checks():
    """install-root.sh wires the marker: cleared first, set only when no check failed."""
    src = open(os.path.join(HERE, "install-root.sh")).read()
    # a real call on a line of its own: `true || root_ok_clear "$ROOT"` must not match
    clear_re = r'^root_ok_clear "\$ROOT"[ \t]*$'
    m = re.search(clear_re, src, re.M)
    assert m, "root_ok_clear is not a statement of its own"
    assert len(re.findall(clear_re, src, re.M)) == 1
    clear = m.start()
    prep = src.index('root_prepare "$ROOT" "$force"')
    fail_exit = src.index('if [ "$failed" -ne 0 ]')
    set_ = src.index('root_ok_set "$ROOT"')
    assert clear < prep < fail_exit < set_
    assert src.count("root_ok_set") == 1
    # nothing exits successfully between the failure branch and the marker
    assert src[fail_exit:set_].count("exit 0") == 0


SCRIPT = os.path.join(HERE, "install-root.sh")


def _symlink_root(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "f").write_text("keep")
    (tmp_path / "root").symlink_to(target)
    return ["--force"], "symlink", target / "f"


def _full_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "f").write_text("keep")
    return [], "not empty", root / "f"


@pytest.mark.skipif(os.getuid() != 0,
                    reason="install-root.sh runs only as root (devenv/run --root)")
@pytest.mark.parametrize("setup", [_symlink_root, _full_root],
                         ids=["force-symlink", "non-empty"])
def test_failed_rerun_removes_a_stale_marker(tmp_path, setup):
    """The marker is gone before ROOT is touched: a failed rerun leaves none."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "manifest.tsv").write_text("")
    flags, refusal, kept = setup(tmp_path)
    marker = tmp_path / "root.ok"
    marker.write_text("")
    env = dict(os.environ, ROOT=str(tmp_path / "root"),
               BOOT=str(tmp_path / "boot"), SRC=str(tmp_path / "nosrc"),
               REPO_PORT="17999")
    r = subprocess.run(["bash", SCRIPT, str(work), *flags], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stderr          # 2 would be the arg/root check
    assert "root:" in r.stderr and refusal in r.stderr, r.stderr
    assert not marker.exists()
    assert kept.read_text() == "keep"
    assert not (tmp_path / "boot").exists()


@pytest.mark.parametrize("root,require,needed", [
    ("/build/root", None, True),    # the default root: run-proof's image stage
    ("/build/root", "0", False),
    ("/other/root", None, False),
    ("/other/root", "1", True),
])
def test_root_ok_needed_defaults_to_the_default_root(root, require, needed):
    env = dict(os.environ)
    env.pop("REQUIRE_ROOT_OK", None)
    if require is not None:
        env["REQUIRE_ROOT_OK"] = require
    r = subprocess.run(["bash", "-c", '. "$1" && root_ok_needed "$2"', "x", LIB, root],
                       env=env, capture_output=True, text=True)
    assert (r.returncode == 0) == needed, r.stderr
