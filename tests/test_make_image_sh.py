"""make-image.sh: argument and guard checks (nothing is built)."""
import os
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "make-image.sh")


def run(*args):
    return subprocess.run(["bash", SCRIPT, *map(str, args)],
                          capture_output=True, text=True)


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "root"
    (r / "lib" / "modules" / "1.2.3").mkdir(parents=True)
    (r / "lib" / "modules" / "1.2.3" / "vmlinuz").write_text("k")
    return r


def test_usage_with_too_many_arguments(tmp_path):
    r = run("a", "b", "6G", "d")
    assert r.returncode == 2 and "usage" in r.stderr


@pytest.mark.parametrize("size", ["6", "6g", "0G", "1.5G", "-1G", "G", "6GB"])
def test_bad_size(root, tmp_path, size):
    r = run(root, tmp_path / "image.raw", size)
    assert r.returncode == 2 and "bad SIZE" in r.stderr
    assert not (tmp_path / "image-work").exists()


def test_root_must_exist(tmp_path):
    r = run(tmp_path / "nowhere", tmp_path / "image.raw")
    assert r.returncode == 2 and "no directory" in r.stderr


def test_root_without_modules(tmp_path):
    (tmp_path / "empty").mkdir()
    r = run(tmp_path / "empty", tmp_path / "image.raw")
    assert r.returncode == 2 and "lib/modules" in r.stderr


def test_image_inside_root(root):
    r = run(root, root / "usr" / "image.raw")
    assert r.returncode == 2
    r = run(root, root / "image.raw")
    assert r.returncode == 2 and "inside ROOT" in r.stderr
    assert not (root / "image-work").exists()


def test_root_inside_work_dir(tmp_path):
    work_root = tmp_path / "image-work" / "root"
    (work_root / "lib" / "modules").mkdir(parents=True)
    r = run(work_root, tmp_path / "image.raw")
    assert r.returncode == 2 and "inside the work directory" in r.stderr
    assert work_root.is_dir()


def test_image_directory_must_exist(root, tmp_path):
    r = run(root, tmp_path / "nodir" / "image.raw")
    assert r.returncode == 2 and "no directory" in r.stderr


def test_relative_paths_refused(root):
    assert run(root, "image.raw").returncode == 2


@pytest.mark.skipif(os.getuid() == 0, reason="the refusal is for non-root users")
def test_refuses_to_run_as_non_root(root, tmp_path):
    # valid arguments: the script gets to the root check, past the kernel
    # and size checks, and must not have created anything
    r = run(root, tmp_path / "image.raw", "6G")
    assert r.returncode == 2 and "run as root" in r.stderr
    assert not (tmp_path / "image-work").exists()
    assert not (tmp_path / "image.raw").exists()


def run_env(env, *args):
    return subprocess.run(["bash", SCRIPT, *map(str, args)],
                          capture_output=True, text=True,
                          env=dict(os.environ, **env))


def test_default_root_needs_the_completion_marker(root, tmp_path):
    r = run_env({"REQUIRE_ROOT_OK": "1"}, root, tmp_path / "image.raw")
    assert r.returncode == 2 and "root.ok" in r.stderr
    assert not (tmp_path / "image-work").exists()


def test_marker_present_passes_the_marker_check(root, tmp_path):
    (tmp_path / "root.ok").write_text("")
    r = run_env({"REQUIRE_ROOT_OK": "1"}, root, tmp_path / "image.raw")
    # past the marker, stopped later by the non-root check
    assert "root.ok" not in r.stderr and "run as root" in r.stderr


def test_explicit_root_needs_no_marker_by_default(root, tmp_path):
    r = run_env({}, root, tmp_path / "image.raw")
    assert "root.ok" not in r.stderr
