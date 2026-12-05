"""lib/repo.sh: the rendered component filter directories."""
import os
import subprocess

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_render_config_copies_the_component_filter_subdirectories(tmp_path):
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    (src / "config" / "arch" / "aarch64").write_text("x\n")
    (src / "config" / "components" / "Makefile").write_text("all:\n")
    (src / "config" / "components" / "base" / "python.py").write_text("x\n")
    (src / "config" / "components" / "invariant" / "test.py").write_text("x\n")
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    comp = boot / "etc" / "components"
    # without base/ and invariant/ every file of a package lands in :runtime
    assert (comp / "base" / "python.py").is_file()
    assert (comp / "invariant" / "test.py").is_file()
    assert not (comp / "Makefile").exists()
    assert (boot / "etc" / "arch" / "aarch64").is_file()


def test_repo_cvc_puts_usr_bin_before_usr_sbin_in_path(tmp_path):
    # the python dependency policy takes the interpreter from PATH; with
    # /usr/sbin first it would require file: /usr/sbin/python3
    src = tmp_path / "src"
    (src / "commands").mkdir(parents=True)
    (src / "commands" / "cvc").write_text(
        "import os\nprint(os.environ['PATH'])\n")
    env = dict(os.environ, BOOT=str(tmp_path / "boot"), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="/usr/local/sbin:/usr/sbin:" + os.environ["PATH"])
    out = subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_cvc cook'],
                         env=env, check=True, capture_output=True, text=True)
    parts = out.stdout.strip().split(":")
    assert parts[0] == "/usr/bin"
    assert parts.index("/usr/bin") < parts.index("/usr/sbin")


def test_render_config_as_root_hands_rewritten_files_to_the_owner(tmp_path):
    # install-root.sh runs as root; the component dirs it re-creates must
    # go back to $BOOT's owner or the uid-501 stages cannot replace them.
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "chown.log"
    (fakebin / "id").write_text("#!/bin/sh\necho 0\n")
    (fakebin / "chown").write_text('#!/bin/sh\necho "$@" >> "%s"\n' % log)
    for f in ("id", "chown"):
        (fakebin / f).chmod(0o755)
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="%s:%s" % (fakebin, os.environ["PATH"]))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    st = os.stat(boot)
    args = log.read_text().split()
    assert "-R" in args and "%d:%d" % (st.st_uid, st.st_gid) in args
    assert str(boot / "etc") in args and str(boot / "home") in args


def test_render_config_as_non_root_does_not_chown(tmp_path):
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "chown.log"
    (fakebin / "id").write_text("#!/bin/sh\necho 501\n")
    (fakebin / "chown").write_text('#!/bin/sh\necho "$@" >> "%s"\n' % log)
    for f in ("id", "chown"):
        (fakebin / f).chmod(0o755)
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="%s:%s" % (fakebin, os.environ["PATH"]))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    assert not log.exists()
