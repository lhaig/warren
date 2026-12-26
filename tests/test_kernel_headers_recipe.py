"""recipes/kernel-headers/kernel-headers.recipe: the pinned source and build."""
import os
import re

import pytest

from recipe_ast import (attr, check_stage2_requirements,
                        checksum_before_extraction, class_of,
                        logs_the_toolchain, recorded_setup, source_urls)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECIPE = os.path.join(HERE, "recipes", "kernel-headers", "kernel-headers.recipe")

# Pinned here as well, so that changing the recipe's hash needs a second,
# deliberate edit: the SHA-256 of linux-7.3.3.tar.xz from kernel.org's
# sha256sums.asc (v7.x), the same version as the fc45-devel capsule.
PINNED_SHA256 = "79c66dde66cd96877fcde8f7d36aec946b1f423d2b97b5a7b1751b75c764f3d1"
PINNED_VERSION = "7.3.3"


@pytest.fixture(scope="module")
def text():
    with open(RECIPE) as f:
        return f.read()


@pytest.fixture(scope="module")
def cls(text):
    return class_of(text)


def test_trove_name_and_version(cls):
    assert cls.bases[0].id == "CPackageRecipe"
    assert attr(cls, "name") == "kernel-headers"
    assert attr(cls, "version") == PINNED_VERSION


def test_sha256_is_pinned(cls):
    sha = attr(cls, "sha256")
    assert re.fullmatch(r"[0-9a-f]{64}", sha)
    assert sha == PINNED_SHA256


def test_source_is_the_kernel_org_release_tarball(text):
    assert source_urls(text) == [
        "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-%(version)s.tar.xz"]


def test_checksum_is_checked_before_extraction(text):
    checksum_before_extraction(text)
    assert "linux-%(version)s.tar.xz" in text


def test_headers_are_built_for_arm64_without_rsync(text):
    # headers_install needs rsync, which neither fc45 nor fc45-devel has:
    # `make headers` builds usr/include and the recipe copies it
    code = "\n".join(l for l in text.splitlines()
                     if not l.lstrip().startswith("#"))
    assert "ARCH=arm64" in code
    assert re.search(r"\bheaders\b", code)
    assert "headers_install" not in code
    assert "rsync" not in code
    assert "%(includedir)s" in code


def test_build_requirements_name_the_stage_one_toolchain(text):
    lines = [l.strip() for l in text.splitlines()]
    assert lines.count("clearBuildReqs()") == 1
    assert lines.index("clearBuildReqs()") < lines.index("buildRequires = [")
    check_stage2_requirements(attr(class_of(text), "buildRequires"), [])
    logs_the_toolchain(text)


def test_only_the_top_of_the_tree_is_documentation(text):
    # not the hundreds of README files of the kernel tree
    calls = recorded_setup(text)[2]
    assert [(a, k) for n, a, k in calls if n == "AutoDoc"] == [
        ((), {"exceptions": ["/[^/]+/.*"]})]


def test_not_a_capsule_recipe(text):
    import source_state
    assert not source_state.recipe_is_capsule(text)


def test_listed_first_in_the_stage_one_list():
    import source_state
    with open(os.path.join(HERE, "toolchain-stage1.txt")) as f:
        listed = source_state.read_stage_list(f.read(), "1")
    assert listed[0] == ("kernel-headers", "repo.warrenlinux.org@warren:1-stage1")
    assert os.path.isfile(RECIPE)
