"""devel/manifest-devel.tsv: the capsules of localhost@bootstrap:fc45-devel
(the toolchain and cmake), pinned by sha256."""
import os
import re

import pytest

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


@pytest.fixture(scope="module")
def entries():
    return manifest.read_manifest(MANIFEST)


def test_exactly_the_old_toolchain_and_the_cmake_closure(entries):
    names = [e.name for e in entries]
    assert names == sorted(names)
    assert set(names) == TOOLCHAIN | CMAKE and len(names) == 25


def test_every_line_is_pinned(entries):
    for e in entries:
        assert SHA.fullmatch(e.sha256), e.name
        assert e.arch in ("aarch64", "noarch")


def test_glibc_devel_stays_the_runtime_glibc(entries):
    e = {x.name: x for x in entries}["glibc-devel"]
    assert (e.version, e.release) == ("2.44", "2.fc45")


def test_no_name_the_runtime_label_carries(entries):
    runtime = os.path.join(HERE, "work", "manifest.tsv")
    if not os.path.exists(runtime):
        pytest.skip("no work/manifest.tsv")
    have = {e.name for e in manifest.read_manifest(runtime)}
    assert not have & {e.name for e in entries}
