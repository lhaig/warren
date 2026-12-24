"""devel/manifest-devel.tsv: the capsules of localhost@bootstrap:fc45-devel
(the toolchain and cmake), pinned by sha256."""
import os
import re
import subprocess
import sys

import pytest

import capsule_state
import manifest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(HERE, "devel", "manifest-devel.tsv")
SHA = re.compile(r"[0-9a-f]{64}")

TOOLCHAIN = {"binutils", "bzip2", "cpp", "ed", "elfutils-debuginfod-client",
             "gcc", "glibc-devel", "jansson", "kernel-headers", "libasan",
             "libatomic", "libmpc", "libubsan", "libxcrypt-devel", "make",
             "patch", "tar"}
CMAKE = {"cmake", "cmake-data", "cmake-filesystem", "emacs-filesystem",
         "jsoncpp", "libuv", "rhash", "vim-filesystem"}
# the C++ compiler that builds the stage-1 gcc
GXX = {"gcc-c++", "libstdc++-devel"}
# the libraries chronyd is linked to, whose runtime capsules are on fc45
CHRONY = {"libcap-devel": "libcap", "libseccomp-devel": "libseccomp"}


@pytest.fixture(scope="module")
def entries():
    return manifest.read_manifest(MANIFEST)


def test_exactly_the_toolchain_and_the_build_requirements_of_packages(entries):
    names = [e.name for e in entries]
    assert names == sorted(names)
    assert set(names) == TOOLCHAIN | CMAKE | GXX | set(CHRONY)
    assert len(names) == 29


def test_every_line_is_pinned(entries):
    for e in entries:
        assert SHA.fullmatch(e.sha256), e.name
        assert e.arch in ("aarch64", "noarch")


def test_gxx_is_the_build_of_the_gcc_capsule(entries):
    """gcc-c++ and libstdc++-devel require the exact version-release of gcc
    and libstdc++."""
    by_name = {e.name: e for e in entries}
    gcc = by_name["gcc"]
    for name in sorted(GXX):
        e = by_name[name]
        assert (e.epoch, e.version, e.release, e.arch) == (
            gcc.epoch, gcc.version, gcc.release, gcc.arch), name


@pytest.mark.parametrize("devel_name,runtime_name", sorted(
    dict(CHRONY, **{"glibc-devel": "glibc"}).items()))
def test_a_devel_capsule_is_the_build_of_its_runtime_capsule(
        entries, devel_name, runtime_name):
    """work/manifest.tsv is the fetch result the runtime label is committed
    from: glibc-devel, for one, must carry its glibc's version-release."""
    runtime = os.path.join(HERE, "work", "manifest.tsv")
    if not os.path.exists(runtime):
        pytest.skip("no work/manifest.tsv")
    library = {e.name: e for e in manifest.read_manifest(runtime)}[runtime_name]
    devel = {e.name: e for e in entries}[devel_name]
    assert (devel.epoch, devel.version, devel.release, devel.arch) == (
        library.epoch, library.version, library.release, library.arch)


def _glibc_devel(release):
    return manifest.Entry("glibc-devel", "0", "2.44", release, "aarch64", "0" * 64)


def _files(*rpms):
    return "\n".join(["/etc/gai.conf", "glibc.recipe"] + list(rpms)) + "\n"


@pytest.mark.parametrize("rpms,ok", [
    (["glibc-2.44-2.fc45.aarch64.rpm", "glibc-2.44-3.fc45.aarch64.rpm"], True),
    (["glibc-2.44-3.fc45.aarch64.rpm"], True),
    (["glibc-2.44-2.fc45.aarch64.rpm", "glibc-2.44-10.fc45.aarch64.rpm"], False),
    (["glibc-2.44-4.fc45.aarch64.rpm", "glibc-2.44-3.fc45.aarch64.rpm"], False),
    (["glibc-2.45-1.fc45.aarch64.rpm", "glibc-2.44-3.fc45.aarch64.rpm"], False),
    # 3 sorts above 10 as text: only numeric order sees 2.44-10 as newest
    (["glibc-2.44-3.fc45.aarch64.rpm", "glibc-2.44-10.fc45.aarch64.rpm"], False),
    ([], False),
])
def test_glibc_pin_problem_follows_the_newest_runtime_glibc(rpms, ok):
    stub = [_glibc_devel("3.fc45")]
    problem = capsule_state.glibc_pin_problem(stub, _files(*rpms))
    assert (problem is None) == ok, problem


def test_glibc_pin_at_release_10_matches_numerically_newest():
    stub = [_glibc_devel("10.fc45")]
    rpms = ["glibc-2.44-3.fc45.aarch64.rpm", "glibc-2.44-10.fc45.aarch64.rpm"]
    assert capsule_state.glibc_pin_problem(stub, _files(*rpms)) is None


@pytest.mark.parametrize("rpms,rc,message", [
    (["glibc-2.44-3.fc45.aarch64.rpm", "glibc-2.44-10.fc45.aarch64.rpm"], 1,
     "glibc-devel is 2.44-3.fc45, the runtime glibc is 2.44-10.fc45"),
    (["glibc-2.44-3.fc45.aarch64.rpm"], 0, ""),
])
def test_cli_glibc_pin_exit_code(tmp_path, rpms, rc, message):
    m = tmp_path / "m.tsv"
    manifest.write_manifest([_glibc_devel("3.fc45")], str(m))
    ls = tmp_path / "ls"
    ls.write_text(_files(*rpms))
    with open(ls) as stdin:
        r = subprocess.run(
            [sys.executable, os.path.join(HERE, "capsule_state.py"),
             "glibc-pin", str(m)],
            stdin=stdin, capture_output=True, text=True)
    assert r.returncode == rc, r.stderr
    if message:
        assert message in r.stderr
    else:
        assert r.stderr == ""


def test_no_name_the_runtime_label_carries(entries):
    runtime = os.path.join(HERE, "work", "manifest.tsv")
    if not os.path.exists(runtime):
        pytest.skip("no work/manifest.tsv")
    have = {e.name for e in manifest.read_manifest(runtime)}
    assert not have & {e.name for e in entries}
