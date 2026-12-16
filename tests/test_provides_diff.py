"""provides_diff: parsing showcs output, and capsule against source build."""
import os

import pytest

import provides_diff

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

SAMPLE = """\
foo=1-1-0.1
  Provides:
    trove: foo

  foo:lib=1-1-0.1
    Provides:
      trove: foo:lib
      soname: ELF64/libfoo.so.1(SysV A_1 aarch64)

    Requires:
      soname: ELF64/libc.so.6(GLIBC_2.17 SysV aarch64)

    lrwxrwxrwx    1 root     root           21 2026-12-16 21:41:05 UTC /usr/lib64/libfoo.so.1 -> libfoo.so.1.2
    -rwxr-xr-x    1 root     root       133976 2026-12-16 21:41:05 UTC /usr/lib64/libfoo.so.1.2
      Provides:
        soname: ELF64/libfoo.so.1.2(SysV A_1 aarch64)
"""


def load(name):
    with open(os.path.join(FIX, name)) as f:
        return provides_diff.parse(f.read())


def test_parse_takes_provided_sonames_and_file_paths():
    got = provides_diff.parse(SAMPLE)
    assert got["file"] == {"/usr/lib64/libfoo.so.1", "/usr/lib64/libfoo.so.1.2"}
    # the libc soname is a requirement; trove: lines are not sonames
    assert got["soname"] == {"soname: ELF64/libfoo.so.1(SysV A_1 aarch64)",
                             "soname: ELF64/libfoo.so.1.2(SysV A_1 aarch64)"}


@pytest.mark.parametrize("a, b, expect", [
    ({"soname": {"s1"}, "file": {"/a", "/b"}},
     {"soname": {"s1"}, "file": {"/a", "/b"}},
     {"soname": (set(), set(), {"s1"}), "file": (set(), set(), {"/a", "/b"})}),
    ({"soname": {"s1", "s2"}, "file": {"/a"}},
     {"soname": {"s1"}, "file": {"/a", "/c"}},
     {"soname": ({"s2"}, set(), {"s1"}), "file": (set(), {"/c"}, {"/a"})}),
    ({"soname": set(), "file": set()}, {"soname": {"x"}, "file": set()},
     {"soname": (set(), {"x"}, set()), "file": (set(), set(), set())}),
])
def test_diff(a, b, expect):
    assert provides_diff.diff(a, b) == expect


def test_report_lists_every_difference():
    d = provides_diff.diff({"soname": {"s2"}, "file": {"/a"}},
                           {"soname": set(), "file": {"/c"}})
    assert provides_diff.report(d) == [
        "file only in capsule: /a", "file only in source: /c",
        "soname only in capsule: s2"]


# Differences between the Fedora capsule and the source build that are
# understood and accepted, each with its reason.  Anything else fails.
ACCEPTED_ONLY_CAPSULE = {
    # the rpm's build-id link for the library
    "/usr/lib/.build-id",
    "/usr/lib/.build-id/e6",
    "/usr/lib/.build-id/e6/d43692863c20c7b8dbff58465ccb390b807e95",
}
ACCEPTED_ONLY_SOURCE_FILES = {
    # headers and pkg-config, :devel (Fedora has them in zlib-ng-compat-devel)
    "/usr/include/zconf.h", "/usr/include/zlib.h",
    "/usr/include/zlib_name_mangling.h", "/usr/lib64/pkgconfig/zlib.pc",
    # the development symlink, :devellib
    "/usr/lib64/libz.so",
    # cmake package files
    "/usr/lib64/cmake/ZLIB/ZLIB-targets-release.cmake",
    "/usr/lib64/cmake/ZLIB/ZLIB-targets.cmake",
    "/usr/lib64/cmake/ZLIB/zlib-config-version.cmake",
    "/usr/lib64/cmake/ZLIB/zlib-config.cmake",
    # :debuginfo
    "/usr/lib/debug/usr/lib64/libz.so.1.3.1.zlib-ng.debug",
}
LIBZ = "soname: ELF64/libz.so%s(SysV %s aarch64)"
SYMVERS = ("ZLIB_1.2.0 ZLIB_1.2.0.2 ZLIB_1.2.0.8 ZLIB_1.2.12 ZLIB_1.2.2 "
           "ZLIB_1.2.2.3 ZLIB_1.2.2.4 ZLIB_1.2.3.3 ZLIB_1.2.3.4 ZLIB_1.2.3.5 "
           "ZLIB_1.2.5.1 ZLIB_1.2.5.2 ZLIB_1.2.7.1 ZLIB_1.2.9")
# the development soname libz.so, from the :devellib symlink
ACCEPTED_ONLY_SOURCE_SONAMES = {LIBZ % ("", SYMVERS)}


def is_accepted_source_file(path):
    return (path in ACCEPTED_ONLY_SOURCE_FILES
            or path.startswith("/usr/src/debug/")     # :debuginfo, :supdoc
            or path.startswith("/usr/share/doc/zlib-ng-compat-"))


def test_capsule_and_source_build_provide_the_same_libz():
    cap = load("zlib-ng-compat-capsule.deps")
    src = load("zlib-ng-compat-source.deps")
    d = provides_diff.diff(cap, src)
    listing = "\n".join(provides_diff.report(d))

    # the soname provides of the libraries, every ZLIB_1.2.x version included
    assert LIBZ % (".1", SYMVERS) in cap["soname"] & src["soname"], listing
    assert LIBZ % (".1.3.1.zlib-ng", SYMVERS) in cap["soname"] & src["soname"], listing
    for path in ("/usr/lib64/libz.so.1", "/usr/lib64/libz.so.1.3.1.zlib-ng"):
        assert path in cap["file"] & src["file"], listing

    sonames_cap, sonames_src, _ = d["soname"]
    files_cap, files_src, _ = d["file"]
    assert not sonames_cap, listing
    assert sonames_src == ACCEPTED_ONLY_SOURCE_SONAMES, listing
    assert files_cap == ACCEPTED_ONLY_CAPSULE, listing
    unexpected = {p for p in files_src if not is_accepted_source_file(p)}
    assert not unexpected, listing
    # the accepted file list is not stale
    assert ACCEPTED_ONLY_SOURCE_FILES <= files_src, listing
