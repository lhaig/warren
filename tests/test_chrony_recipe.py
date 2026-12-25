"""recipes/chrony: the pinned sources, the build and test checks, the packaged
files compared with Fedora's rpm, and the service files installed by the real
client into scratch roots.

The packaged files are read from two listings in tests/fixtures/chrony: what
"conary showcs --lsl" and "--deps" print for the changeset of a dry run, and
what rpm prints for Fedora's chrony-4.9-1.fc45.aarch64.rpm.

The scratch roots hold a package made of the recipe's own service files and a
stand-in program.  The upstream files among them come out of the tarball, so
tests/fixtures/chrony/examples holds copies, pinned to the hashes the cook
checks.  That part needs DEVENV_ROOT=1 and /proc in the root (devenv/run-rmake
--root), and skips without Fedora's presets (work/rpms).
"""
import grp
import hashlib
import os
import shutil
import stat
import subprocess

import pytest

import scratch_conary
import source_state
from recipe_ast import (attr, check_stage2_requirements,
                        checksum_before_extraction, class_of, code_of,
                        logs_the_toolchain, recorded_setup)
from scratch_conary import create
from test_tag_handlers import (BINARIES as HANDLER_BINARIES, HANDLERS,
                               RECIPE as HANDLER_RECIPE, SEED, failures, ids,
                               look, mode_and_owner, names, steps_of, up)
from test_units_handler import cmd, systemctl
from test_warren_test_service import fedora_presets, local_edit

TREE = os.path.dirname(scratch_conary.TESTS)
RECIPE_DIR = os.path.join(TREE, "recipes", "chrony")
FIXTURES = os.path.join(scratch_conary.FIXTURES, "chrony")
EXAMPLES = os.path.join(FIXTURES, "examples")

# pinned here as well, so that changing a hash of the recipe needs a second,
# deliberate edit
PINNED_SHA256 = "4924c6f530105bcd5b9e9e33c48a2ae1bfd889222c8480bc41601110efc864d0"
PINNED_CLKNETSIM = \
    "cc49ecc7f5d9a8165de072f07d28dfcd9383e753bf79881a1925ba6dcc98f49c"
FEDORA = ("Fedora rpms/chrony 80c06117ad428ef728136913fb169fb270c5e586, "
          "GPL-2.0-only")
CONFIGURE = [
    "--prefix=/usr", "--sysconfdir=/etc", "--localstatedir=/var",
    "--bindir=%(bindir)s", "--sbindir=%(bindir)s", "--mandir=%(mandir)s",
    "--docdir=%(datadir)s/doc/chrony", "--chronyrundir=/run/chrony",
    "--enable-debug", "--enable-ntp-signd", "--enable-scfilter",
    "--disable-nts", "--without-editline", "--without-nettle",
    "--without-gnutls", "--without-nss", "--without-tomcrypt",
    "--with-user=chrony", "--with-chronyc-user=chrony",
    "--with-hwclockfile=/etc/adjtime",
    "--with-pidfile=/run/chrony/chronyd.pid",
    "--with-sendmail=/usr/bin/sendmail", "--with-ntp-era=0",
]
FEATURES = ("chronyd (chrony) version 4.9 (+CMDMON +REFCLOCK +RTC +PRIVDROP "
            "+SCFILTER +SIGND -NTS -SECHASH +IPV6 +DEBUG)")
NEEDS = {
    "make", "conary", "conary-policy", "python3", "bash", "coreutils",
    "filesystem", "findutils", "gawk", "grep", "sed", "tar", "xz", "gzip",
    "diffutils", "libcap-devel", "libseccomp-devel", "warren-tag-handlers",
}

UNIT_DIR = "/usr/lib/systemd/system/"
UNITS = ["chronyd.service", "chronyd-restricted.service",
         "chrony-wait.service"]
TIMESYNCD = "systemd-timesyncd.service"
CONF = "/etc/chrony.conf"
KEYS = "/etc/chrony.keys"
DIRS = ["/var/lib/chrony", "/var/log/chrony"]
ACCOUNTS = ["/etc/passwd", "/etc/group"]
LOOK = look(*ACCOUNTS + DIRS + [KEYS, CONF])
ENABLED = [systemctl("is-enabled", u) for u in UNITS + [TIMESYNCD]]
BINARIES = sorted(set(HANDLER_BINARIES + ["/usr/bin/systemctl"]))


def recipe_text():
    with open(os.path.join(RECIPE_DIR, "chrony.recipe")) as f:
        return f.read()


@pytest.fixture(scope="module")
def text():
    return recipe_text()


@pytest.fixture(scope="module")
def cls(text):
    return class_of(text)


@pytest.fixture(scope="module")
def calls(text):
    return recorded_setup(text)[2]


def runs(calls):
    return [args[0] for name, args, _ in calls if name == "Run"]


def one_run(calls, part):
    found, = [r for r in runs(calls) if part in r]
    return found


def test_the_version_and_both_sources_are_pinned(cls, calls):
    assert cls.bases[0].id == "CPackageRecipe"
    assert attr(cls, "name") == "chrony"
    assert attr(cls, "version") == "4.9"
    assert attr(cls, "sha256") == PINNED_SHA256
    assert attr(cls, "clknetsim_sha256") == PINNED_CLKNETSIM
    remote = [a[0] for n, a, _ in calls
              if n == "addSource" and "://" in a[0]]
    assert remote[0] == \
        "https://chrony-project.org/releases/chrony-%(version)s.tar.gz"
    assert len(remote) == 2
    assert remote[1].startswith(
        "https://src.fedoraproject.org/repo/pkgs/rpms/chrony/"
        "clknetsim-93750cc17ebe.tar.gz/sha512/74afca527d3de253")


def test_every_file_is_checked_before_anything_is_extracted(text, calls):
    checksum_before_extraction(text)
    sums = recorded_setup(text)[1].sums
    assert PINNED_CLKNETSIM + "  clknetsim-93750cc17ebe.tar.gz" in sums
    for name, pinned in attr(class_of(text), "local_sha256").items():
        assert "%s  %s" % (pinned, name) in sums
        with open(os.path.join(RECIPE_DIR, name), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == pinned, name
    assert set(os.listdir(RECIPE_DIR)) == \
        set(attr(class_of(text), "local_sha256")) | {"chrony.recipe"}


def test_the_upstream_fixtures_are_the_files_the_cook_checks(cls, calls):
    pinned = attr(cls, "examples_sha256")
    assert set(os.listdir(EXAMPLES)) == set(pinned)
    for name, digest in pinned.items():
        with open(os.path.join(EXAMPLES, name), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == digest, name
    assert "sha256sum --check" in one_run(calls, "%(examples)s")


def test_the_build_requirements_are_the_toolchain_and_the_two_headers(
        cls, text):
    reqs = attr(cls, "buildRequires")
    check_stage2_requirements(reqs, set())
    assert {r for r in reqs if ":" not in r} == NEEDS
    logs_the_toolchain(text)
    code = code_of(text)
    assert "Capsule" not in code and "r.User(" not in code


def test_configure_is_given_exactly_these_options(calls):
    step = one_run(calls, "./configure")
    before, options = step.split("./configure")
    assert options.split() == CONFIGURE
    for flag in ("-D_FORTIFY_SOURCE=3", "-fPIE", "-fstack-protector-strong",
                 "-fstack-clash-protection", "-pie -Wl,-z,relro,-z,now"):
        assert flag in before


def test_the_features_and_the_hardening_are_checked(calls):
    assert FEATURES in one_run(calls, "./chronyd -v")
    check = one_run(calls, "GNU_RELRO")
    for part in ("chronyd", "chronyc", "DYN", "NOW", "PIE", "exit 1"):
        assert part in check
    assert one_run(calls, "check-branch-protection.sh %(destdir)s")


@pytest.mark.parametrize("features,passes", [
    (FEATURES, True),
    (FEATURES.replace("+SCFILTER", "-SCFILTER"), False),
    (FEATURES.replace("+PRIVDROP", "-PRIVDROP"), False),
], ids=["all", "no-system-call-filter", "no-privilege-drop"])
def test_a_build_without_a_feature_stops_the_cook(
        calls, tmp_path, features, passes):
    """The recipe's own command, on programs that print this version line."""
    for name in ("chronyd", "chronyc"):
        (tmp_path / name).write_text("#!/bin/sh\necho '%s'\n" % features)
        (tmp_path / name).chmod(0o755)
    done = subprocess.run(["sh", "-c", one_run(calls, "./chronyd -v")],
                          cwd=tmp_path, capture_output=True, text=True)
    assert (done.returncode == 0) == passes, done.stdout + done.stderr


def test_the_tests_run_with_the_seed_and_their_counts_are_checked(calls):
    assert "CLKNETSIM_RANDOM_SEED=24508 make quickcheck" \
        in one_run(calls, "make quickcheck")
    assert "-x test/simulation/clknetsim/clknetsim" \
        in one_run(calls, "-f test/simulation/clknetsim/clknetsim.so")
    check = one_run(calls, "PASSED 69")
    for part in ("TOTAL 70", "FAILED 0", "SKIPPED 1 (139-nts)", "TOTAL 17",
                 "PASSED 0", "SKIPPED 17"):
        assert part in check
    assert ('"cmac nts_ke_client nts_ke_server nts_ke_session nts_ntp_auth '
            'nts_ntp_client nts_ntp_server siv"') in one_run(calls, "^Testing")


def test_the_simulator_does_without_which(cls, calls):
    # the chroot has none, and every simulation test would fail
    step = one_run(calls, "if ! which ")
    assert "s/if ! which /if ! command -v /" in step
    assert "grep -q 'if ! command -v '" in step
    assert "which" not in attr(cls, "buildRequires")


def test_the_key_file_is_never_readable_by_others(calls):
    assert [(a, k) for n, a, k in calls
            if n == "Create" and a[0].endswith("chrony.keys")] \
        == [(("%(sysconfdir)s/chrony.keys",), {"mode": 0o640})]


def test_the_created_files_have_exactly_this_content(calls):
    """-F 2 turns the system call filter on; the list names the unit that
    timedatectl starts."""
    created = {a[0]: k.get("contents", "") for n, a, k in calls
               if n == "Create"}
    assert created == {
        "%(sysconfdir)s/chrony.keys": "",
        "%(sysconfdir)s/sysconfig/chronyd":
            '# Command-line options for chronyd\nOPTIONS="-F 2"\n',
        "%(prefix)s/lib/systemd/ntp-units.d/50-chronyd.list":
            "chronyd.service\n"}


def test_only_the_named_documentation_is_packaged(calls):
    assert ("AutoDoc", (), {"exceptions": "/"}) in calls


def test_the_installed_files_have_their_origins(cls):
    assert attr(cls, "file_origins") == {
        "chrony.sysusers": FEDORA, "chrony.tmpfiles": FEDORA,
        "chrony-keys.conf": "Warren"}


def test_the_program_is_tagged_and_tzdata_is_required(calls):
    assert ("TagSpec", ("unit-program", "%(bindir)s/chronyd"), {}) in calls
    assert ("Requires", ("tzdata:rpm", r"%(sysconfdir)s/chrony\.conf"), {}) \
        in calls


# the changeset of the dry run against Fedora's rpm

# what Fedora's rpm has and Warren's package does not, each with its reason
ONLY_FEDORA = {
    "/etc/dhcp/dhclient.d/chrony.sh": "Warren has no dhclient",
    "/usr/lib/NetworkManager": "Warren has no NetworkManager",
    "/usr/lib/NetworkManager/dispatcher.d": "Warren has no NetworkManager",
    "/usr/lib/NetworkManager/dispatcher.d/20-chrony-dhcp":
        "Warren has no NetworkManager",
    "/usr/lib/NetworkManager/dispatcher.d/20-chrony-onoffline":
        "Warren has no NetworkManager",
    "/usr/lib/.build-id": "rpm's build-id links",
    "/usr/lib/.build-id/3b": "rpm's build-id links",
    "/usr/lib/.build-id/3b/7dec19cf22f851ef1485244093fe815ef351aa":
        "rpm's build-id links",
    "/usr/lib/.build-id/e4": "rpm's build-id links",
    "/usr/lib/.build-id/e4/66bb4c96d1ea811343a29278660fae44d3e907":
        "rpm's build-id links",
    "/usr/share/doc/chrony": "a directory: Conary makes it for its files",
    "/usr/share/licenses/chrony":
        "a directory: Conary makes it for its files",
    "/var/lib/chrony": "a ghost in the rpm: tmpfiles.d makes it",
    "/var/log/chrony": "a ghost in the rpm: tmpfiles.d makes it",
    "/var/lib/chrony/drift": "a ghost in the rpm: chronyd writes it",
    "/var/lib/chrony/rtc": "a ghost in the rpm: chronyd writes it",
}
ONLY_WARREN = {
    "/usr/lib/tmpfiles.d/chrony-keys.conf":
        "sets the group of the key file, which the package may not",
}
# (Fedora's, Warren's) mode and owner
DIFFERENT = {
    "/etc/chrony.keys": (("-rw-r-----", "root", "chrony"),
                         ("-rw-r-----", "root", "root")),
}


def listing(name):
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


def fedora_files():
    files = {}
    for line in listing("fedora-rpm.txt").splitlines():
        mode, owner, path = line.split()
        files[path] = (mode,) + tuple(owner.split(":"))
    return files


def warren_files():
    """From the lines of "showcs --lsl --tags"."""
    files, tags = {}, {}
    for line in listing("showcs-lsl.txt").splitlines():
        line, _, tagged = line.partition(" {")
        words = line.split()
        files[words[-1]] = (words[0], words[2], words[3])
        tags[words[-1]] = tagged.rstrip("}").split()
    return files, tags


def test_the_files_are_fedoras_but_for_the_listed_differences():
    fedora, (warren, _) = fedora_files(), warren_files()
    assert set(fedora) - set(warren) == set(ONLY_FEDORA)
    assert set(warren) - set(fedora) == set(ONLY_WARREN)
    assert {p: (fedora[p], warren[p]) for p in set(fedora) & set(warren)
            if fedora[p] != warren[p]} == DIFFERENT


def test_no_packaged_file_has_another_owner_than_root():
    files, _ = warren_files()
    assert {f[1:] for f in files.values()} == {("root", "root")}
    assert files["/etc/chrony.keys"][0] == "-rw-r-----"
    assert source_state.owner_deps(listing("showcs-deps.txt")) == []


def test_the_listed_files_have_their_tags():
    _, tags = warren_files()
    assert tags["/usr/bin/chronyd"] == ["unit-program"]
    for unit in UNITS:
        assert tags[UNIT_DIR + unit] == ["units"]
    assert tags["/usr/lib/sysusers.d/chrony.conf"] == ["sysusers"]
    for name in ("chrony.conf", "chrony-keys.conf"):
        assert tags["/usr/lib/tmpfiles.d/" + name] == ["tmpfiles"]


def requirements():
    """The requirement lines of all components."""
    found, inside = set(), False
    for line in listing("showcs-deps.txt").splitlines():
        word = line.strip()
        if word == "Requires:":
            inside = True
        elif not word:
            inside = False
        elif inside and word != "None":
            found.add(word)
    return found


def test_the_package_requires_tzdata_and_its_libraries():
    found = requirements()
    assert "trove: tzdata:rpm" in found
    assert {r.split("(")[0] for r in found if r.startswith("soname:")} == {
        "soname: ELF64/" + n for n in (
            "ld-linux-aarch64.so.1", "libc.so.6", "libcap.so.2",
            "libm.so.6", "libseccomp.so.2")}
    assert {r for r in found if not r.startswith(("soname:", "abi:"))} == {
        "trove: tzdata:rpm", "trove: chrony:config", "trove: chrony:data",
        "trove: chrony:lib"}


# the scratch roots

def stand_in(directory):
    """Write a recipe directory holding the service files of the real recipe,
    with its own calls, and programs that nothing compiles."""
    cls, _, calls = recorded_setup(recipe_text())
    os.makedirs(directory)
    local = sorted(n for n in cls.local_sha256 if not n.endswith(".sh"))
    examples = sorted(cls.examples_sha256)
    body = []
    for source, names_ in ((RECIPE_DIR, local), (EXAMPLES, examples)):
        for name in names_:
            shutil.copy(os.path.join(source, name), directory)
            body.append("r.addSource(%r)" % name)
    body.append("r.Run('mkdir examples && mv %s examples/')"
                % " ".join(examples))
    for name, args, kwargs in calls:
        # the documentation is not copied: it is no service file
        ours = ["chrony.conf"] + local + ["examples/" + n for n in examples]
        if not (name in ("Create", "TagSpec", "Requires", "Config",
                         "Transient", "InitialContents")
                or name == "Run" and "> chrony.conf" in args[0]
                or name == "Install" and args[0] in ours):
            continue
        given = [repr(a) for a in args] \
            + ["%s=%r" % item for item in sorted(kwargs.items())]
        body.append("r.%s(%s)" % (name, ", ".join(given)))
    for program in ("chronyd", "chronyc"):
        body.append(create("%(bindir)s/" + program, "#!/bin/sh\n", 0o755))
    with open(os.path.join(directory, "chrony.recipe"), "w") as f:
        f.write("class Chrony(PackageRecipe):\n    name = 'chrony'\n"
                "    version = '4.9'\n    clearBuildReqs()\n"
                "    def setup(r):\n%s"
                % "".join("        %s\n" % line for line in body))


def scenarios(presets):
    start = SEED + presets + [up(HANDLERS + "=1.0")]
    install = up("chrony=4.9", "timesyncd=1")
    edited = local_edit(CONF, "pool pool.ntp.org iburst",
                        "pool ntp.example iburst")
    keys = "1 MD5 HEX:0123456789ABCDEF0123456789ABCDEF\n"
    return {
        "install": [["proc"]] + start + [install, LOOK] + ENABLED
        + [["tags", "chrony"], ["verify", "chrony"]],
        "update": [["proc"]] + start + [
            install, edited, LOOK, up("chrony=4.9.1"), LOOK,
            ["verify", "chrony"]],
        "keys_edited": [["proc"]] + start + [
            install, cmd("sh", "-c", "printf '%%s' '%s' >> {root}%s"
                         % (keys, KEYS)),
            LOOK, up("chrony=4.9.1"), LOOK, ["verify", "chrony"]],
    }


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    missing = [b for b in BINARIES if not os.path.exists(b)]
    if missing:
        pytest.skip("not here: %s" % ", ".join(missing))
    presets = fedora_presets()
    if presets is None:
        pytest.skip("no preset rpms in work/rpms")
    directory = str(tmp_path_factory.mktemp("stand-in") / "chrony")
    stand_in(directory)
    timesyncd = ("timesyncd", "1", [create(
        UNIT_DIR + TIMESYNCD,
        "[Service]\nExecStart=/bin/sh\n[Install]\n"
        "WantedBy=multi-user.target\n")])
    result = scratch_conary.run(
        tmp_path_factory.mktemp("chrony"), scenarios(presets),
        recipes=[{"dir": HANDLER_RECIPE}], packages=[], groups=[],
        binaries=BINARIES, tags_from=[HANDLERS + "=1.0"],
        tagged=[{"dir": directory},
                {"dir": directory, "version": "4.9.1",
                 "append": {"chrony.conf.example2": "# second build\n"}},
                timesyncd])
    if "skip" in result:
        pytest.skip(result["skip"])
    return result


class Steps:
    def __init__(self, results, name):
        steps = steps_of(results, name)
        jobs = [s for s in steps if "jobs" in s]
        assert [failures(s) for s in jobs] == [[]] * len(jobs)
        self.stats = [s["stat"] for s in steps if "stat" in s]
        self.enabled = [s["output"].strip() for s in steps
                        if "is-enabled" in s["step"]]
        self.tags = [s["tags"] for s in steps if "tags" in s]
        self.verify = [s["output"] for s in steps
                       if s["step"][0] == "verify"]


def assert_owners_and_modes(entry):
    """What the handlers leave, whatever was installed or updated before."""
    uid, gid = ids(entry["/etc/passwd"], "chrony")
    assert uid and "chrony" in names(entry["/etc/group"])
    for path in DIRS:
        assert mode_and_owner(entry[path]) == (0o750, uid, gid), path
    mode, owner, group, _ = entry[KEYS]
    assert (stat.S_IMODE(mode), owner, group) == (0o640, 0, gid)
    assert stat.S_IMODE(entry[CONF][0]) == 0o644


def host_group(gid):
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return None


def changed_in_verify(output, path):
    """The attribute lines "conary verify" prints for PATH."""
    lines = output.splitlines()
    return [lines[i + 1] for i, line in enumerate(lines)
            if line.startswith("   Mod ") and line.endswith(" " + path)]


def test_install_creates_the_user_directories_and_key_file_owner(results):
    steps = Steps(results, "install")
    entry, = steps.stats
    assert_owners_and_modes(entry)
    assert entry[KEYS][3] == ""
    conf = entry[CONF][3]
    assert "\npool pool.ntp.org iburst\n" in conf
    assert "\nleapseclist /usr/share/zoneinfo/leap-seconds.list\n" in conf
    assert steps.tags[0]["/usr/bin/chronyd"] == ["unit-program"]
    for unit in UNITS:
        assert steps.tags[0][UNIT_DIR + unit] == ["units"]


def test_only_chronyd_is_enabled(results):
    assert Steps(results, "install").enabled \
        == ["enabled", "disabled", "disabled", "disabled"]


def test_verify_lists_the_group_of_the_key_file(results):
    """Conary packaged the file as root:root and names a group id by what the
    system it runs on calls it, "+ID" where it has no name."""
    steps = Steps(results, "install")
    _, gid = ids(steps.stats[0]["/etc/passwd"], "chrony")
    output, = steps.verify
    changed, = changed_in_verify(output, KEYS)
    words = changed.split()
    assert words[0] == "--->", output
    assert words[1:] in (["+%d" % gid], [host_group(gid)]), output
    assert changed_in_verify(output, CONF) == []


def test_an_update_keeps_the_edited_configuration_and_the_key_file(results):
    steps = Steps(results, "update")
    before, after = steps.stats
    conf = after[CONF][3]
    assert "\npool ntp.example iburst\n" in conf
    assert conf.endswith("# second build\n")
    assert_owners_and_modes(after)
    assert after[KEYS][:3] == before[KEYS][:3]
    assert len(changed_in_verify(steps.verify[0], KEYS)) == 1


def test_an_update_keeps_the_administrators_keys(results):
    steps = Steps(results, "keys_edited")
    before, after = steps.stats
    assert after[KEYS] == before[KEYS]
    assert after[KEYS][3].startswith("1 MD5 HEX:")
    assert_owners_and_modes(after)
    assert len(changed_in_verify(steps.verify[0], KEYS)) == 1
