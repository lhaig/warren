"""build-source.sh: the mode handling that needs no container, and its shape."""
import os
import subprocess

import pytest

import source_state
from script_stub import run_copy, script_copy, stub_tools
from test_source_state import fixture

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "build-source.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"


def run(tmp_path, *args, **env):
    # a PATH with nothing on it but the shell's own builtins' needs: the local
    # mode must not call rmake, cvc or conary
    bin = tmp_path / "bin"
    bin.mkdir(exist_ok=True)
    for tool in ("rmake", "rmake-server", "rmake-node", "cvc", "conary"):
        p = bin / tool
        p.write_text("#!/bin/sh\necho CALLED %s >> %s/calls\nexit 9\n"
                     % (tool, tmp_path))
        p.chmod(0o755)
    e = {"PATH": "%s:/usr/bin:/bin" % bin, "HOME": str(tmp_path)}
    e.update(env)
    r = subprocess.run([BASH, SCRIPT, *args], env=e, capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=60)
    return r


def test_local_mode_logs_a_skip_and_calls_nothing(tmp_path):
    r = run(tmp_path, str(tmp_path), REPO_MODE="local")
    assert r.returncode == 0, r.stderr
    assert "source: --repo local builds no source packages" in r.stdout
    assert "keeps the zlib-ng-compat capsule" in r.stdout
    assert not (tmp_path / "calls").exists()


def test_default_mode_is_local(tmp_path):
    r = run(tmp_path, str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "builds no source packages" in r.stdout


def test_usage_and_bad_mode(tmp_path):
    assert run(tmp_path).returncode == 2
    r = run(tmp_path, str(tmp_path), REPO_MODE="both")
    assert r.returncode == 2 and "REPO_MODE" in r.stderr


def test_no_tls_opt_out_and_no_password_on_a_command_line():
    text = open(SCRIPT).read() + open(os.path.join(HERE, "lib", "rmake.sh")).read()
    # the password is written by rMake's shared start-up library
    shared = os.path.join(os.environ.get("RMAKE_SRC") or "/rmake", "extra", "rmake-host.sh")
    if not os.path.exists(shared):
        pytest.skip("the rMake checkout (RMAKE_SRC, /rmake) is not mounted")
    text += open(shared).read()
    low = text.lower()
    for bad in ("--no-verify", "verify=false", "-k ", "--insecure", "sslverify",
                "tlsverify", "verify_off"):
        assert bad not in low, bad
    # the password is read from a file into a 0600 rc file, never echoed
    assert "echo \"$PW\"" not in text and "echo $PW" not in text
    assert "umask 077" in text


def test_runs_cvc_as_the_owner_not_as_root():
    text = open(SCRIPT).read()
    assert "setpriv" in text or "runuser" in text


# ---- hosted mode against stubs: which label the chroot is built against ----

TOOLS = "repo.warrenlinux.org@warren:tools"
STUB_RMAKE_LIB = r'''
rmake_prepare() { :; }
rmake_stop() { :; }
rmake_sampler_stop() { :; }
rmake_write_config() { echo "rmake_write_config $*" >> "$TEST_LOG"; exit 7; }
'''
STUB_COMMIT_SOURCE = r'''#!/bin/bash
echo "commit-source $*" >> "$TEST_LOG"
case $1 in
rq) case "$*" in
    *"$TOOLS_AT"*) echo "conary=$TOOLS_AT/1-1-1"; echo "conary-policy=$TOOLS_AT/1-1-1" ;;
    esac ;;
recipe-state) echo unchanged ;;
decision) printf 'build\tx\n' ;;
esac
'''


def host_stubs(tmp_path):
    """(BOOT, PATH stub directory) for a hosted run: the files and tools the
    script checks before it reaches rMake are stubs."""
    boot = tmp_path / "boot"
    boot.mkdir()
    (tmp_path / "rmake" / "rmake").mkdir(parents=True)
    for f in ("ca.crt", "pw"):
        (tmp_path / f).write_text("x\n")
    return boot, stub_tools(tmp_path, {
        "id": "echo 0",
        "awk": "echo 0000000000200000",
        "getent": "exit 0",
        "stat": "echo %d:%d" % (os.getuid(), os.getgid()),
        "setpriv": 'while [ "$1" != env ]; do shift; done; exec "$@"',
    })


def hosted_run(tmp_path, tools_at):
    """build-source.sh in hosted mode, up to rmake_write_config (the stub
    library exits 7 there); the files it needs are stubs."""
    if os.getuid() == 0:
        pytest.skip("the stub owner of /build must not be root")
    w = script_copy(tmp_path, "build-source.sh", "", links=(
        "source_state.py", "source-built.txt",
        "recipes/zlib-ng-compat/zlib-ng-compat.recipe"))
    (w / "lib" / "rmake.sh").write_text(STUB_RMAKE_LIB)
    cs = w / "commit-source.sh"
    cs.write_text(STUB_COMMIT_SOURCE)
    boot, stubs = host_stubs(tmp_path)
    log = tmp_path / "test.log"
    p, _ = run_copy(
        w, "build-source.sh", boot, [tmp_path], REPO_MODE="hosted",
        PATH="%s:%s" % (stubs, os.environ["PATH"]), RMAKE_SRC=str(tmp_path / "rmake"),
        REPO_CA=str(tmp_path / "ca.crt"), REPO_PWFILE=str(tmp_path / "pw"),
        TEST_LOG=str(log), TOOLS_AT=tools_at)
    return p, log.read_text() if log.exists() else ""


def test_hosted_uses_the_warren_tools_label(tmp_path):
    p, log = hosted_run(tmp_path, TOOLS)
    assert p.returncode == 7, p.stderr
    assert "commit-source rq conary conary-policy --install-label %s" % TOOLS in log
    assert "rmake:support" not in log
    assert ("rmake_write_config localhost@bootstrap:fc45 %s localhost@bootstrap:fc45 "
            "localhost@bootstrap:fc45-devel" % TOOLS) in log
    assert "source: conary and conary-policy found on %s" % TOOLS in p.stdout


def test_hosted_stops_when_the_tools_are_only_on_rmake_support(tmp_path):
    p, log = hosted_run(tmp_path, "localhost@rmake:support")
    assert p.returncode == 1
    assert TOOLS in p.stderr and "commit-tools.sh" in p.stderr
    assert "prep-hosted" not in p.stderr
    assert "rmake_write_config" not in log


# ---- STAGE=1 and STAGE=2: the toolchain labels, against a stub rMake ----

STAGE1_ILP = ("repo.warrenlinux.org@warren:tools repo.warrenlinux.org@warren:1-stage1 "
              "localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel")
STAGE2_ILP = STAGE1_ILP
# the installing blocks the stub rMake reports: an invented stage-1 job, and
# for stage 2, whose chroot is checked, those of real jobs
STAGE_INFO = {"1": "rmake-installing.log", "2": "rmake-installing-stage2-m4.log",
              "test": "rmake-installing-service.log",
              "release": "rmake-installing-service.log"}
CAPSULE_INFO = "rmake-installing-stage1-glibc.log"
BUILT_TROVES = "gmp=6.3.0-1-1\n  gmp:runtime=6.3.0-1-1\n  gmp:devel=6.3.0-1-1\n"
RECIPE = "class Gmp(AutoPackageRecipe):\n    version = '6.3.0'\n"
CAPSULE_RECIPE = "class Gmp(CapsuleRecipe):\n    version = '6.3.0'\n"
STUB_STAGE_LIB = r'''
RMAKE_BUS_DIR=/nonexistent
rmake_prepare() { :; }
rmake_stop() { :; }
rmake_sampler_stop() { :; }
rmake_sampler_start() { : > "$2"; }
rmake_secret_pattern() { :; }
rmake_argv_control() { :; }
rmake_start() { echo "rmake_start" >> "$TEST_LOG"; }
rmake_check_bus_bind() { echo 127.0.0.1; }
rmake_dump_logs() { :; }
rmake_scan_secret() { echo 0; }
rmake_write_config() { echo "rmake_write_config $*" >> "$TEST_LOG"; }
rmake() {
    echo "rmake $*" >> "$TEST_LOG"
    case $1 in
    build) echo "${3%%=*}" > "$TEST_LOG.built"; echo "Created job 7"
        [ -z "${RMAKE_CWD:-}" ] || echo "rmake-cwd: $(ls "$RMAKE_CWD" | tr '\n' ' ')" >> "$TEST_LOG" ;;
    poll) echo "poll ok"; [ -z "${STUB_POLL_FAILS:-}" ] || return 1 ;;
    query) case "$*" in *--troves*) cat "$STUB_INFO" ;; *) echo "State: ${STUB_JOB_STATE:-Built}" ;; esac ;;
    changeset) : > "$3" ;;
    commit) cat "$TEST_LOG.built" >> "$TEST_LOG.done"; echo "committed" ;;
    esac
}
'''
STUB_STAGE_COMMIT_SOURCE = r'''#!/bin/bash
echo "commit-source $* [label $REPO_LABEL]" >> "$TEST_LOG"
case $1 in
rq) case "$*" in
    *"$TOOLS_AT"*) echo "conary=$TOOLS_AT/1-1-1"; echo "conary-policy=$TOOLS_AT/1-1-1" ;;
    *--troves*--all-versions*)
        [ -z "$STUB_RQ_ERROR" ] || { echo "cannot connect" >&2; exit 1; }
        found=$(cat "$STUB_BINARIES" 2>/dev/null | grep -E "^ *$2[:=]") ||
            { echo "error: $2 was not found on path" >&2; exit 1; }
        echo "$found" ;;
    *--troves*) cat "$STUB_POST_TROVES" ;;
    esac ;;
recipe-state | dir-state)
    # with STUB_LABELS, what each label holds is a directory per package
    # ($STUB_LABELS/1-test/NAME), compared as commit-source.sh compares it
    held=$STUB_LABELS/${REPO_LABEL##*:}/$2
    here=$(dirname "$0")
    if [ -z "$STUB_LABELS" ]; then echo "$STUB_STATE"
    elif [ ! -d "$held" ]; then echo commit
    elif [ "$1" = dir-state ]; then
        python3 "$here/source_state.py" dir-decision "$here/recipes/$2" "$held"
    else
        python3 "$here/source_state.py" recipe-decision "$here/recipes/$2/$2.recipe" "$held/$2.recipe"
    fi ;;
decision)
    built="$2=1.0 already built from 1.0-1 (1.0-1-1)"
    tested=$STUB_TESTED/$2
    if [ "$REPO_LABEL" = repo.warrenlinux.org@warren:1-test ] && [ -f "$tested" ]; then
        [ "$(cat "$tested")" != unreadable ] || { echo "cannot connect" >&2; exit 1; }
        cat "$tested"
    elif [ -n "$STUB_DECISION" ]; then printf '%s\t%s\n' "$STUB_DECISION" "$built"
    elif grep -qx "$2" "$TEST_LOG.done" 2>/dev/null; then printf 'skip\t%s\n' "$built"
    else printf 'build\t%s=1.0: no binary built from 1.0-1\n' "$2"; fi ;;
showcs) case "$*" in
    *--capsules*) cat "$STUB_CAPS" ;;
    *--deps*)
        which=$(basename "$2" .ccs)
        [ "$STUB_SHOWCS_FAILS" != "$which" ] || { echo "not a changeset" >&2; exit 1; }
        # as conary does: without --all-troves a NotByDefault component is not
        # listed, so its requirements are not seen
        case "$*" in
        *--all-troves*) cat "$STUB_DEPS.$which" ;;
        *) cat "$STUB_DEPS.plain" ;;
        esac ;;
    *) cat "$STUB_TROVES" ;;
    esac ;;
capsule-files) cat "$STUB_POST_CAPS" ;;
esac
'''


# `showcs --deps --all-troves` of real changesets
CLEAN_DEPS = fixture("showcs-deps-clean.txt")
OWNED_DEPS = fixture("showcs-deps-owned.txt")


def stage_run(tmp_path, stage, listing, recipes=("gmp",), troves=BUILT_TROVES,
              caps="", post_troves=BUILT_TROVES, post_caps="", state="unchanged", decision="", recipe_text=RECIPE,
              write_list=True, extra_files=None, info=None, binaries="",
              dry_deps=CLEAN_DEPS, job_deps=CLEAN_DEPS, held=None,
              tested=None, services=None, **env):
    """build-source.sh with STAGE=stage in hosted mode, every rMake and
    repository call a stub that logs to $TEST_LOG.  STAGE="" is the unstaged
    run: listing is then source-built.txt.  ``held`` is what the labels hold,
    {label suffix: {name: {file: text}}}; ``tested`` {name: decision line} of
    repo.warrenlinux.org@warren:1-test; ``services`` a services.txt next to another
    stage's list."""
    if os.getuid() == 0:
        pytest.skip("the stub owner of /build must not be root")
    w = script_copy(tmp_path, "build-source.sh", "", links=("source_state.py",))
    (w / "lib" / "rmake.sh").write_text(STUB_STAGE_LIB)
    (w / "commit-source.sh").write_text(STUB_STAGE_COMMIT_SOURCE)
    if write_list:
        (w / ("services.txt" if stage in ("test", "release")
              else "toolchain-stage%s.txt" % stage if stage
              else "source-built.txt")).write_text(listing)
    if services is not None:
        (w / "services.txt").write_text(services)
    for label, packages in (held or {}).items():
        for n, files in packages.items():
            d = tmp_path / "labels" / label / n
            d.mkdir(parents=True)
            (d / "CONARY").write_text("state\n")
            for f, text in files.items():
                (d / f).write_text(text)
    (tmp_path / "tested").mkdir()
    for n, line in (tested or {}).items():
        (tmp_path / "tested" / n).write_text(line)
    for n in recipes:
        (w / "recipes" / n).mkdir(parents=True)
        (w / "recipes" / n / (n + ".recipe")).write_text(recipe_text)
        for f, text in ((extra_files or {}).get(n) or {}).items():
            (w / "recipes" / n / f).write_text(text)
    boot, stubs = host_stubs(tmp_path)
    for f, text in (("info", open(os.path.join(
            HERE, "tests", "fixtures", info or STAGE_INFO[stage or "1"])).read()),
            ("binaries", binaries),
            ("troves", troves), ("caps", caps), ("ptroves", post_troves),
            ("pcaps", post_caps), ("node.log", "Creating chroot\n"),
            ("deps.dry", dry_deps), ("deps.job", job_deps),
            ("deps.plain", CLEAN_DEPS)):
        (tmp_path / f).write_text(text)
    log = tmp_path / "test.log"
    p, _ = run_copy(
        w, "build-source.sh", boot, [tmp_path], REPO_MODE="hosted", STAGE=stage,
        PATH="%s:%s" % (stubs, os.environ["PATH"]), RMAKE_SRC=str(tmp_path / "rmake"),
        REPO_CA=str(tmp_path / "ca.crt"), REPO_PWFILE=str(tmp_path / "pw"),
        RMAKE_NODE_LOG=str(tmp_path / "node.log"), TEST_LOG=str(log),
        TOOLS_AT=TOOLS, STUB_STATE=state, STUB_DECISION=decision,
        STUB_INFO=str(tmp_path / "info"), STUB_TROVES=str(tmp_path / "troves"),
        STUB_CAPS=str(tmp_path / "caps"), STUB_POST_TROVES=str(tmp_path / "ptroves"),
        STUB_POST_CAPS=str(tmp_path / "pcaps"),
        STUB_BINARIES=str(tmp_path / "binaries"),
        STUB_DEPS=str(tmp_path / "deps"),
        STUB_TESTED=str(tmp_path / "tested"),
        STUB_LABELS="" if held is None else str(tmp_path / "labels"),
        **dict({"STUB_RQ_ERROR": "", "STUB_SHOWCS_FAILS": "",
                "STAGE1_REBUILD": ""}, **env))
    return p, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("stage, label, ilp", [
    ("1", "repo.warrenlinux.org@warren:1-stage1", STAGE1_ILP),
    ("2", "repo.warrenlinux.org@warren:1", STAGE2_ILP)])
def test_stage_builds_and_commits_to_its_label(tmp_path, stage, label, ilp):
    p, log = stage_run(tmp_path, stage, "gmp\n")
    assert p.returncode == 0, p.stderr
    assert "rmake_write_config %s %s\n" % (label, ilp) in log
    assert "source: ILP %s" % ilp in p.stdout
    assert "commit-source recipe-state gmp [label %s]" % label in log
    assert "rmake build --no-watch gmp=%s" % label in log
    assert "rmake commit 7" in log
    # the build requirements per label, from the installing blocks
    counts = source_state.buildreq_labels(
        open(os.path.join(HERE, "tests", "fixtures", STAGE_INFO[stage])).read())
    assert {"localhost@bootstrap:fc45", "repo.warrenlinux.org@warren:1-stage1",
            "repo.warrenlinux.org@warren:tools"} <= set(counts)
    for where, n in counts.items():
        assert "source: buildreqs from %d %s\n" % (n, where) in p.stdout


def test_stage_logs_the_job_troves_and_the_installing_blocks_only(tmp_path):
    # the capture the parsers' fixtures are made from: the job's changeset
    # listing and the installing blocks, and nothing else of the rMake log
    p, _ = stage_run(tmp_path, "1", "gmp\n")
    assert p.returncode == 0, p.stderr
    out = p.stdout.splitlines()
    assert "source: job troves: gmp=6.3.0-1-1" in out
    assert "source: job troves:   gmp:devel=6.3.0-1-1" in out
    assert ("source: job installing: [12:00:02] [7] installing 1 of 3:" in out)
    assert ("source: job installing:     make=localhost@bootstrap:fc45/"
            "4.4.1-1-1[is: aarch64]" in out)
    assert len([l for l in out if l.startswith("source: job installing: ")]) == 11
    assert "Creating chroot" not in p.stdout
    assert "notabuildreq" not in p.stdout
    assert "Running policy" not in p.stdout


@pytest.mark.parametrize("listing", ["gmp\nmake devel\n", "make devel\ngmp\n"])
def test_stage_two_devel_package_uses_the_devel_label(tmp_path, listing):
    # in both orders: the configuration is for the stage's runtime label even
    # when a devel package is the first to build
    p, log = stage_run(tmp_path, "2", listing, recipes=("gmp", "make"))
    assert p.returncode == 0, p.stderr
    # one rMake, configured once, for the runtime label
    assert log.count("rmake_write_config") == 1
    assert "rmake_write_config repo.warrenlinux.org@warren:1 " in log
    for step in ("recipe-state make", "decision make"):
        assert "commit-source %s [label repo.warrenlinux.org@warren:1-devel]" % step in log
    assert "rmake build --no-watch make=repo.warrenlinux.org@warren:1-devel" in log
    assert "rmake build --no-watch gmp=repo.warrenlinux.org@warren:1\n" in log
    assert "commit-source recipe-state gmp [label repo.warrenlinux.org@warren:1]" in log


def test_stage_refuses_an_rpm_component_before_the_commit(tmp_path):
    capsule = "gmp=6.3.0-1-1\n  gmp:rpm=6.3.0-1-1\n"
    p, log = stage_run(tmp_path, "1", "gmp\n", troves=capsule)
    assert p.returncode == 1
    assert "gmp:rpm" in p.stderr or "capsule" in p.stderr
    assert "rmake build --no-watch gmp=" in log
    assert "rmake commit" not in log
    # the positive control: the same run with a clean job commits
    p, log = stage_run(tmp_path / "ok", "1", "gmp\n")
    assert p.returncode == 0 and "rmake commit 7" in log


def test_stage_refuses_a_capsule_file_before_the_commit(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\n", caps="gmp-6.3.0-1.fc45.aarch64.rpm\n")
    assert p.returncode == 1
    assert "capsule" in p.stderr
    assert "rmake commit" not in log


@pytest.mark.parametrize("kw", [
    {"post_troves": "gmp=6.3.0-1-1\n  gmp:rpm=6.3.0-1-1\n"},
    {"post_caps": "gmp-6.3.0-1.fc45.aarch64.rpm\n"}])
def test_stage_dies_when_the_label_holds_a_capsule_after_the_commit(tmp_path, kw):
    # the job itself was clean; what the label holds after rmake commit is not
    p, log = stage_run(tmp_path, "1", "gmp\n", **kw)
    assert p.returncode == 1
    assert "capsule" in p.stderr
    assert "rmake commit 7" in log
    # the positive control: without a capsule on the label the run is green
    p, log = stage_run(tmp_path / "ok", "1", "gmp\n")
    assert p.returncode == 0, p.stderr


def test_stage_refuses_a_capsule_recipe(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\n", recipe_text=CAPSULE_RECIPE)
    assert p.returncode == 1
    assert "capsule recipe" in p.stderr
    assert "rmake" not in log and "commit-source" not in log


def test_stage_rerun_with_an_unchanged_recipe_builds_and_commits_nothing(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\n", decision="skip")
    assert p.returncode == 0, p.stderr
    assert "source: gmp: recipe unchanged on repo.warrenlinux.org@warren:1-stage1" in p.stdout
    assert "source: skip:" in p.stdout
    assert "commit-source decision gmp" in log
    for later in ("rmake build", "rmake commit", "commit-source commit",
                  "rmake_write_config", "rmake_start"):
        assert later not in log


def test_stage_dies_for_a_name_without_a_recipe_before_anything_starts(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\nmpfr\n", recipes=("gmp",))
    assert p.returncode == 1
    assert "mpfr" in p.stderr and "recipes/mpfr/mpfr.recipe" in p.stderr
    assert log == ""


@pytest.mark.parametrize("listing, write", [("", True), ("# only comments\n", True),
                                            ("", False)])
def test_stage_with_an_empty_or_absent_list_builds_nothing(tmp_path, listing, write):
    p, log = stage_run(tmp_path, "1", listing, write_list=write)
    assert p.returncode == 0, p.stderr
    assert "source: stage 1: toolchain-stage1.txt lists no package; nothing to build" in p.stdout
    assert log == ""


def test_unknown_stage_exits_2(tmp_path):
    r = run(tmp_path, str(tmp_path), REPO_MODE="hosted", STAGE="3")
    assert r.returncode == 2 and "STAGE" in r.stderr


def test_stage_in_local_mode_logs_and_exits_0(tmp_path):
    r = run(tmp_path, str(tmp_path), REPO_MODE="local", STAGE="1")
    assert r.returncode == 0, r.stderr
    assert "stage 1" in r.stdout and "--repo local" in r.stdout
    assert not (tmp_path / "calls").exists()


def test_the_unstaged_path_keeps_the_fc45_label_and_list(tmp_path):
    p, log = hosted_run(tmp_path, TOOLS)
    assert p.returncode == 7, p.stderr
    assert ("rmake_write_config localhost@bootstrap:fc45 %s localhost@bootstrap:fc45 "
            "localhost@bootstrap:fc45-devel\n" % TOOLS) in log
    assert "ILP" not in p.stdout


def test_stage_dry_run_directory_holds_the_recipe_and_the_files_it_adds(tmp_path):
    # tcl and binutils add sources (check scripts, expected-fail lists, patches)
    # that live next to the recipe: the dry run builds the recipe from a
    # directory that has them, and not the files of an earlier package
    p, log = stage_run(tmp_path, "1", "gmp\nmpfr\n", recipes=("gmp", "mpfr"),
                       state="commit", extra_files={
                           "gmp": {"check.sh": "x\n", "list.txt": "y\n"}})
    assert p.returncode == 0, p.stderr
    assert "rmake-cwd: check.sh gmp.recipe list.txt \n" in log
    assert "rmake-cwd: mpfr.recipe \n" in log


def test_dry_run_only_commits_nothing_and_looks_at_one_package(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\nmpfr\n", recipes=("gmp", "mpfr"),
                       state="commit", DRY_RUN_ONLY="mpfr")
    assert p.returncode == 0, p.stderr
    assert "rmake build --no-watch mpfr.recipe" in log
    assert "DRY_RUN_ONLY, nothing is committed" in p.stdout
    # the chroot and the job's troves are logged
    assert "source: dry run job troves: gmp=6.3.0-1-1" in p.stdout
    assert "source: dry run installing: [12:00:02] [7] installing 1 of 3:" in p.stdout
    for later in ("gmp.recipe", "commit-source commit", "rmake commit",
                  "recipe-state gmp", "commit-source decision"):
        assert later not in log, later


@pytest.mark.parametrize("failure", [{"STUB_JOB_STATE": "Failed"},
                                     {"STUB_POLL_FAILS": "1"}])
@pytest.mark.parametrize("stage", ["1", "2"])
def test_a_dry_run_that_does_not_build_costs_no_source_count(tmp_path, stage,
                                                             failure):
    p, log = stage_run(tmp_path, stage, "gmp\n", state="commit", **failure)
    assert p.returncode == 1
    assert "job 7 " in p.stderr
    assert "rmake build --no-watch gmp.recipe" in log
    assert "commit-source commit" not in log
    assert "rmake commit" not in log
    # the positive control: the same dry run, built, commits the source
    p, log = stage_run(tmp_path / "ok", stage, "gmp\n", state="commit")
    assert p.returncode == 0, p.stderr
    assert "commit-source commit gmp" in log


def test_dry_run_only_keeps_the_changeset_only_when_asked(tmp_path):
    kept = tmp_path / "kept.ccs"
    p, log = stage_run(tmp_path, "1", "gmp\n", state="commit",
                       DRY_RUN_ONLY="gmp", KEEP_DRY_CHANGESET=str(kept))
    assert p.returncode == 0, p.stderr
    assert kept.exists()
    assert "source: gmp: dry run changeset kept in %s" % kept in p.stdout
    assert "rmake commit" not in log
    # unset, as before: nothing is kept and nothing says so
    p, _ = stage_run(tmp_path / "unset", "1", "gmp\n", state="commit",
                     DRY_RUN_ONLY="gmp")
    assert p.returncode == 0, p.stderr
    assert "changeset kept" not in p.stdout
    assert not list((tmp_path / "unset").rglob("kept.ccs"))


def test_dry_run_only_does_nothing_for_a_recipe_that_is_on_the_label(tmp_path):
    p, log = stage_run(tmp_path, "1", "gmp\n", state="unchanged",
                       decision="build", DRY_RUN_ONLY="gmp")
    assert p.returncode == 0, p.stderr
    assert "no dry run" in p.stdout
    assert "rmake build" not in log and "rmake commit" not in log


# ---- STAGE=2: the build root holds no Fedora toolchain ----

def test_stage_two_refuses_the_build_root_of_the_dry_run(tmp_path):
    p, log = stage_run(tmp_path, "2", "gmp\n", state="commit", info=CAPSULE_INFO)
    assert p.returncode == 1
    assert "rmake build --no-watch gmp.recipe" in log
    # nothing is committed: not even the source
    assert "commit-source commit" not in log
    assert "rmake commit" not in log
    assert "glibc-devel=localhost@bootstrap:fc45-devel" in p.stderr
    assert "nothing is committed" in p.stderr
    # the troves are printed with their labels
    assert ("source: dry run installing:     glibc-devel:rpm="
            "localhost@bootstrap:fc45-devel/") in p.stdout


def test_stage_two_refuses_the_build_root_of_the_job(tmp_path):
    # the recipe is the label's: no dry run, the real job is checked
    p, log = stage_run(tmp_path, "2", "gmp\n", info=CAPSULE_INFO)
    assert p.returncode == 1
    assert "rmake build --no-watch gmp=repo.warrenlinux.org@warren:1\n" in log
    assert "rmake commit" not in log
    assert "glibc=localhost@bootstrap:fc45" in p.stderr
    # an earlier step or run has put the source on the label
    assert "the binary is not committed (its source is already" in p.stderr
    assert "nothing is committed" not in p.stderr
    assert "source: job installing:     glibc:rpm=localhost@bootstrap:fc45/" in p.stdout


def test_stage_two_refuses_the_build_root_in_a_dry_run_only(tmp_path):
    p, log = stage_run(tmp_path, "2", "gmp\n", state="commit",
                       DRY_RUN_ONLY="gmp", info=CAPSULE_INFO)
    assert p.returncode == 1
    assert "toolchain capsules" in p.stderr


def test_stage_two_commits_from_a_clean_build_root_and_prints_it_once(tmp_path):
    p, log = stage_run(tmp_path, "2", "gmp\n", state="commit", decision="")
    assert p.returncode == 0, p.stderr
    assert "commit-source commit gmp" in log and "rmake commit 7" in log
    for which in ("dry run", "job"):
        line = ("source: %s installing:     gcc:runtime=repo.warrenlinux.org@warren:"
                "1-stage1/16.2.0-1-1" % which)
        assert sum(l.startswith(line) for l in p.stdout.splitlines()) == 1
    assert "no toolchain capsule among" in p.stdout


def test_stage_one_build_root_is_not_checked(tmp_path):
    # stage 1 is built against the Fedora toolchain
    p, log = stage_run(tmp_path, "1", "gmp\n", info=CAPSULE_INFO)
    assert p.returncode == 0, p.stderr
    assert "rmake commit 7" in log


# ---- STAGE=1 is frozen: a changed recipe never replaces a binary unasked ----

BINARIES = "mpfr=4.2.2-1-1\n  mpfr:lib=4.2.2-1-1\n"


def frozen(tmp_path, **kw):
    kw.setdefault("state", "commit")
    kw.setdefault("binaries", BINARIES)
    # a named rebuild is checked for a clean build root, as stage 2 is
    if kw.get("STAGE1_REBUILD"):
        kw.setdefault("info", STAGE_INFO["2"])
    return stage_run(tmp_path, kw.pop("stage", "1"), "gmp\nmpfr\n",
                     recipes=("gmp", "mpfr"), **kw)


def test_stage_one_refuses_a_changed_recipe_of_a_package_with_a_binary(tmp_path):
    p, log = frozen(tmp_path)
    assert p.returncode == 1
    assert "frozen" in p.stderr and "mpfr" in p.stderr
    assert "308a258" in p.stderr and "STAGE1_REBUILD=NAME" in p.stderr
    # refused before anything: gmp, listed first and without a binary, is not
    # built or committed either
    for later in ("rmake_start", "rmake build", "rmake commit",
                  "commit-source commit"):
        assert later not in log, later


@pytest.mark.parametrize("kw", [
    {"STAGE1_REBUILD": "mpfr"},
    {"state": "unchanged"},
    {"binaries": ""},
    # a capsule is no build of this recipe
    {"binaries": "mpfr=4.2.2-1-1\n  mpfr:rpm=4.2.2-1-1\n"},
    {"stage": "2"}], ids=["switch", "unchanged", "no-binary", "capsule", "stage2"])
def test_stage_one_freeze_lets_the_rest_through(tmp_path, kw):
    p, log = frozen(tmp_path, **kw)
    assert p.returncode == 0, p.stderr
    assert "rmake commit 7" in log


def test_stage_one_freeze_leaves_a_dry_run_usable(tmp_path):
    p, log = frozen(tmp_path, DRY_RUN_ONLY="mpfr")
    assert p.returncode == 0, p.stderr
    assert "rmake build --no-watch mpfr.recipe" in log
    assert "commit-source commit" not in log


def test_stage_one_freeze_stops_when_the_label_cannot_be_read(tmp_path):
    p, log = frozen(tmp_path, STUB_RQ_ERROR="1")
    assert p.returncode == 1
    assert "cannot read gmp" in p.stderr
    assert "rmake_start" not in log and "commit-source commit" not in log


# ---- STAGE1_REBUILD=NAME: one package, and nothing else ----

@pytest.mark.parametrize("state", ["commit", "unchanged"])
def test_stage_one_rebuild_processes_only_the_named_package(tmp_path, state):
    # gmp is listed first, has no binary and its recipe differs too: it is left
    # alone, not dry-run, committed or built
    p, log = frozen(tmp_path, STAGE1_REBUILD="mpfr", state=state)
    assert p.returncode == 0, p.stderr
    assert "rmake build --no-watch mpfr=repo.warrenlinux.org@warren:1-stage1\n" in log
    for word in ("recipe-state gmp", "decision gmp", "gmp.recipe",
                 "commit-source commit gmp", "gmp=localhost", "rq gmp "):
        assert word not in log, word
    assert log.count("rmake commit") == 1
    assert ("commit-source commit mpfr" in log) == (state == "commit")


@pytest.mark.parametrize("kw, word", [
    ({"STAGE1_REBUILD": "1"}, "takes a package name"),
    ({"STAGE1_REBUILD": "libfoo"}, "not listed in toolchain-stage1.txt"),
    ({"STAGE1_REBUILD": "mpfr", "DRY_RUN_ONLY": "gmp"}, "another package"),
    ({"STAGE1_REBUILD": "mpfr", "stage": "2"}, "only with STAGE=1")],
    ids=["old-switch", "unknown-name", "other-dry-run", "stage2"])
def test_stage_one_rebuild_refusals_start_nothing(tmp_path, kw, word):
    p, log = frozen(tmp_path, **kw)
    assert p.returncode == 1, p.stdout
    assert word in p.stderr
    assert log == ""


def test_stage_one_rebuild_is_refused_without_a_stage(tmp_path):
    r = run(tmp_path, str(tmp_path), REPO_MODE="hosted", STAGE1_REBUILD="gcc")
    assert r.returncode == 1 and "only with STAGE=1" in r.stderr
    assert not (tmp_path / "calls").exists()


def test_stage_one_rebuild_accepts_a_dry_run_of_the_same_package(tmp_path):
    p, log = frozen(tmp_path, STAGE1_REBUILD="mpfr", DRY_RUN_ONLY="mpfr")
    assert p.returncode == 0, p.stderr
    assert "rmake build --no-watch mpfr.recipe" in log
    assert "commit-source commit" not in log and "rmake commit" not in log
    # the build root is checked, and printed once
    assert p.stdout.count("no toolchain capsule among") == 1
    line = ("source: dry run installing:     gcc:runtime=repo.warrenlinux.org@warren:"
            "1-stage1/16.2.0-1-1")
    assert sum(l.startswith(line) for l in p.stdout.splitlines()) == 1


@pytest.mark.parametrize("extra, state, stopped_before", [
    ({"DRY_RUN_ONLY": "mpfr"}, "commit", "commit-source commit"),
    ({}, "commit", "commit-source commit"),
    ({}, "unchanged", "rmake commit")],
    ids=["dry-run-only", "dry-run", "job"])
def test_stage_one_rebuild_refuses_a_toolchain_capsule_in_the_build_root(
        tmp_path, extra, state, stopped_before):
    p, log = frozen(tmp_path, STAGE1_REBUILD="mpfr", state=state,
                    info=CAPSULE_INFO, **extra)
    assert p.returncode == 1, p.stdout
    assert "toolchain capsules" in p.stderr
    assert stopped_before not in log and "rmake commit" not in log


# ---- no package may require userinfo: or groupinfo: ----

# the unstaged run (source-built.txt, fc45) and the two stages
STAGES_AND_NONE = ["", "1", "2"]
# `showcs --troves`: the output of another query
TROVES_SHAPED = fixture("showcs-deps-troves.txt")


@pytest.mark.parametrize("stage", STAGES_AND_NONE)
def test_owner_requirement_refuses_the_dry_run_before_the_source_commit(
        tmp_path, stage):
    p, log = stage_run(tmp_path, stage, "gmp\n", state="commit",
                       dry_deps=OWNED_DEPS)
    assert p.returncode == 1, p.stdout
    assert "owned:debuginfo requires userinfo: ownu, groupinfo: owng" in p.stderr
    assert "tmpfiles.d" in p.stderr and "nothing is committed" in p.stderr
    assert "rmake build --no-watch gmp.recipe" in log
    assert "commit-source commit" not in log
    assert "rmake commit" not in log


@pytest.mark.parametrize("stage", STAGES_AND_NONE)
def test_owner_requirement_refuses_the_job_before_rmake_commit(tmp_path, stage):
    # the recipe is the label's: there is no dry run, only the job
    p, log = stage_run(tmp_path, stage, "gmp\n", job_deps=OWNED_DEPS)
    assert p.returncode == 1, p.stdout
    assert "owned:config requires userinfo: ownu, groupinfo: owng" in p.stderr
    assert "the binary is not committed (its source is already" in p.stderr
    host = "repo.warrenlinux.org@warren:" if stage else "localhost@bootstrap:"
    assert "rmake build --no-watch gmp=" + host in log
    assert "rmake commit" not in log


@pytest.mark.parametrize("stage", STAGES_AND_NONE)
def test_root_owned_build_is_checked_twice_and_commits(tmp_path, stage):
    p, log = stage_run(tmp_path, stage, "gmp\n", state="commit")
    assert p.returncode == 0, p.stderr
    assert "commit-source commit gmp" in log and "rmake commit 7" in log
    lines = log.splitlines()
    checks = [i for i, l in enumerate(lines)
              if "--deps --all-troves" in l and l.startswith("commit-source")]
    source = next(i for i, l in enumerate(lines)
                  if l.startswith("commit-source commit gmp"))
    binary = lines.index('rmake commit 7 -m gmp: build from source')
    assert len(checks) == 2 and checks[0] < source < checks[1] < binary
    # one changeset of each job, never two
    assert sum(l.startswith("rmake changeset") for l in lines) == 2


def test_owner_requirement_refuses_a_dry_run_only_and_keeps_no_changeset(tmp_path):
    kept = tmp_path / "kept.ccs"
    p, log = stage_run(tmp_path, "1", "gmp\n", state="commit", DRY_RUN_ONLY="gmp",
                       KEEP_DRY_CHANGESET=str(kept), dry_deps=OWNED_DEPS)
    assert p.returncode == 1, p.stdout
    assert "owned:data requires groupinfo: owng" in p.stderr
    assert not kept.exists()
    assert "commit-source commit" not in log and "rmake commit" not in log


@pytest.mark.parametrize("which", ["dry", "job"])
@pytest.mark.parametrize("kw", [
    {"STUB_SHOWCS_FAILS": True}, {"deps": ""}, {"deps": TROVES_SHAPED}],
    ids=["showcs-fails", "empty", "troves-shaped"])
def test_unreadable_owner_query_stops_the_build(tmp_path, which, kw):
    if "deps" in kw:
        kw = {which + "_deps": kw["deps"]}
    else:
        kw = {"STUB_SHOWCS_FAILS": which}
    p, log = stage_run(tmp_path, "1", "gmp\n",
                       state="commit" if which == "dry" else "unchanged", **kw)
    assert p.returncode == 1, p.stdout
    # this check stopped it, on this changeset, and not something earlier
    where = "dry run" if which == "dry" else "job"
    assert ("showcs --deps of the changeset of the %s failed" % where
            if "STUB_SHOWCS_FAILS" in kw else
            "the %s did not pass the check for userinfo:" % where) in p.stderr
    assert "rmake commit" not in log and "commit-source commit" not in log


# ---- STAGE=test and STAGE=release: the service packages of services.txt ----

ONE, DEVEL, TEST = ("repo.warrenlinux.org@warren:1", "repo.warrenlinux.org@warren:1-devel",
                    "repo.warrenlinux.org@warren:1-test")
FC45S = "localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel"
SERVICE_ILP = {"test": "%s %s %s %s %s" % (TOOLS, TEST, ONE, DEVEL, FC45S),
               "release": "%s %s %s %s" % (TOOLS, ONE, DEVEL, FC45S)}
SERVICE_LABEL = {"test": TEST, "release": ONE}
HANDLERS, SERVICE = "warren-tag-handlers", "warren-test-service"
SERVICES = "# order\n%s\n%s test\n" % (HANDLERS, SERVICE)
HANDLER_FILES = {"30-units": "units\n", "warren-tags.sh": "tags\n"}
TREE = dict(HANDLER_FILES, **{HANDLERS + ".recipe": RECIPE})
TESTED = "skip\t%s=6.3.0 already built from 6.3.0-1 (6.3.0-1-1)\n" % HANDLERS
NEW_STAGES = ["test", "release"]


def service_run(tmp_path, stage, listing=SERVICES, on_label=False, **kw):
    """A run of STAGE=test or release.  :1-test holds what the tree has of the
    handlers, tested; the stage's label does too only with ``on_label``."""
    held = {"1-test": {HANDLERS: TREE}}
    if on_label:
        held.setdefault(SERVICE_LABEL[stage].rpartition(":")[2], {})[HANDLERS] = TREE
    elif stage == "test":
        held = {}
    kw.setdefault("held", held)
    kw.setdefault("tested", {HANDLERS: TESTED} if stage == "release" else {})
    kw.setdefault("extra_files", {HANDLERS: HANDLER_FILES})
    return stage_run(tmp_path, stage, listing, recipes=(HANDLERS, SERVICE), **kw)


def nothing_started(log):
    for word in ("rmake_start", "rmake build", "rmake commit",
                 "commit-source commit"):
        assert word not in log, word


def test_stage_test_builds_every_service_in_order_to_the_test_label(tmp_path):
    p, log = service_run(tmp_path, "test")
    assert p.returncode == 0, p.stderr
    assert "rmake_write_config %s %s\n" % (TEST, SERVICE_ILP["test"]) in log
    assert "source: ILP %s\n" % SERVICE_ILP["test"] in p.stdout
    assert ONE + "\n" not in log and "1-stage1" not in log
    lines = log.splitlines()
    # the handlers are on the label before the service's dry run, which needs
    # them
    handlers = lines.index("rmake commit 7 -m %s: build from source" % HANDLERS)
    dry = lines.index("rmake build --no-watch %s.recipe" % SERVICE)
    assert handlers < dry
    for name in (HANDLERS, SERVICE):
        for step in ("dir-state", "commit", "decision"):
            assert "commit-source %s %s [label %s]" % (step, name, TEST) in log
        assert "rmake build --no-watch %s=%s\n" % (name, TEST) in log
    assert "recipe-state" not in log
    # the build root is checked for the dry run and the job of both
    assert p.stdout.count("no toolchain capsule among") == 4


def test_stage_release_builds_only_the_released_services_to_one(tmp_path):
    p, log = service_run(tmp_path, "release")
    assert p.returncode == 0, p.stderr
    assert "rmake_write_config %s %s\n" % (ONE, SERVICE_ILP["release"]) in log
    assert TEST not in SERVICE_ILP["release"].split()
    assert "source: ILP %s\n" % SERVICE_ILP["release"] in p.stdout
    assert "rmake build --no-watch %s=%s\n" % (HANDLERS, ONE) in log
    assert "commit-source commit %s [label %s]" % (HANDLERS, ONE) in log
    assert SERVICE not in log
    # :1-test is only read, and before anything starts
    on_test = [l for l in log.splitlines() if "[label %s]" % TEST in l]
    assert on_test == ["commit-source %s %s [label %s]" % (s, HANDLERS, TEST)
                       for s in ("dir-state", "decision")]
    assert log.index(on_test[-1]) < log.index("rmake_start")
    assert p.stdout.count("no toolchain capsule among") == 2


@pytest.mark.parametrize("stage", NEW_STAGES)
def test_service_stage_rerun_builds_nothing(tmp_path, stage):
    p, log = service_run(tmp_path, stage, listing=HANDLERS + "\n",
                         on_label=True, decision="skip")
    assert p.returncode == 0, p.stderr
    assert "source: skip:" in p.stdout
    nothing_started(log)


@pytest.mark.parametrize("stage", NEW_STAGES)
def test_service_stage_commits_when_only_an_extra_file_differs(tmp_path, stage):
    label = SERVICE_LABEL[stage].rpartition(":")[2]
    # :1-test tested for a release; the stage's own label has an older script
    held = {"1-test": {HANDLERS: TREE}}
    held[label] = {HANDLERS: dict(TREE, **{"30-units": "older\n"})}
    p, log = service_run(tmp_path, stage, listing=HANDLERS + "\n", held=held,
                         decision="")
    assert p.returncode == 0, p.stderr
    assert "commit-source commit %s [label %s]" % (
        HANDLERS, SERVICE_LABEL[stage]) in log


ROOT_CASES = [({}, {}, "commit-source commit"),
              ({"DRY_RUN_ONLY": HANDLERS}, {}, "commit-source commit"),
              ({}, {"on_label": True}, "rmake commit")]


@pytest.mark.parametrize("stage", NEW_STAGES)
@pytest.mark.parametrize("env, how, stopped_before", ROOT_CASES,
                         ids=["dry-run", "dry-run-only", "job"])
def test_service_stage_refuses_a_stage1_toolchain_or_capsule_root(
        tmp_path, stage, env, how, stopped_before):
    # the root of a stage-2 build: its toolchain is that of 1-stage1
    p, log = service_run(tmp_path, stage, info=STAGE_INFO["2"], **how, **env)
    assert p.returncode == 1, p.stdout
    assert "toolchain troves of another label" in p.stderr
    assert stopped_before not in log and "rmake commit" not in log
    p, log = service_run(tmp_path / "capsule", stage, info=CAPSULE_INFO, **how,
                         **env)
    assert p.returncode == 1, p.stdout
    assert "toolchain capsules" in p.stderr
    assert stopped_before not in log and "rmake commit" not in log


@pytest.mark.parametrize("stage", NEW_STAGES)
@pytest.mark.parametrize("kw, word, how, stopped_before", [
    ({"dry_deps": OWNED_DEPS}, "userinfo:", {}, "commit-source commit"),
    ({"job_deps": OWNED_DEPS}, "userinfo:", {"on_label": True}, "rmake commit"),
    ({"troves": "a=1-1-1\n  a:rpm=1-1-1\n"}, "capsule", {}, "rmake commit"),
    ({"caps": "a-1.fc45.aarch64.rpm\n"}, "capsule", {}, "rmake commit")],
    ids=["owner-dry", "owner-job", "rpm", "capsule-file"])
def test_service_stage_owner_and_capsule_refusals(tmp_path, stage, kw, word,
                                                  how, stopped_before):
    p, log = service_run(tmp_path, stage, **kw, **how)
    assert p.returncode == 1, p.stdout
    assert word in p.stderr
    assert stopped_before not in log and "rmake commit" not in log


@pytest.mark.parametrize("stage", NEW_STAGES)
def test_service_stage_refuses_a_capsule_recipe(tmp_path, stage):
    p, log = service_run(tmp_path, stage, recipe_text=CAPSULE_RECIPE)
    assert p.returncode == 1 and "capsule recipe" in p.stderr
    assert log == ""


def untested(**kw):
    out = {"held": {"1-test": {HANDLERS: TREE}}, "tested": {HANDLERS: TESTED}}
    out.update(kw)
    return out


@pytest.mark.parametrize("kw, said", [
    (untested(held={"1-test": {HANDLERS: dict(
        TREE, **{HANDLERS + ".recipe": RECIPE + "# new\n"})}}), "differs"),
    (untested(held={"1-test": {HANDLERS: dict(TREE, **{"30-units": "old\n"})}}),
     "differs"),
    (untested(held={"1-test": {HANDLERS: dict(TREE, gone="x\n")}}), "differs"),
    (untested(held={}), "differs"),
    (untested(tested={HANDLERS: "build\t%s=6.3.0: no binary built from 6.3.0-1\n"
                      % HANDLERS}), "no binary of the tested source"),
    (untested(tested={HANDLERS: "skip\t%s=6.4.0 already built from 6.4.0-1 "
                      "(6.4.0-1-1)\n" % HANDLERS}), "no binary of the tested source"),
    (untested(tested={HANDLERS: "unreadable"}), "cannot read")],
    ids=["recipe", "extra-file", "removed-file", "no-source", "no-binary",
         "other-version", "unreadable"])
def test_stage_release_refuses_what_was_not_tested(tmp_path, kw, said):
    p, log = service_run(tmp_path, "release", **kw)
    assert p.returncode == 1, p.stdout
    assert said in p.stderr and HANDLERS in p.stderr and TEST in p.stderr
    nothing_started(log)
    # the positive control
    p, log = service_run(tmp_path / "ok", "release")
    assert p.returncode == 0, p.stderr
    assert "rmake commit 7" in log


def test_one_untested_package_stops_the_release_before_a_tested_one(tmp_path):
    p, log = stage_run(tmp_path, "release", "gmp\nmpfr\n",
                       recipes=("gmp", "mpfr"),
                       held={"1-test": {"gmp": {"gmp.recipe": RECIPE}}},
                       tested={"gmp": "skip\tgmp=6.3.0 already built from "
                                      "6.3.0-1 (6.3.0-1-1)\n"})
    assert p.returncode == 1 and "mpfr" in p.stderr
    nothing_started(log)


def test_stage_release_dry_run_only_needs_no_tested_package(tmp_path):
    p, log = service_run(tmp_path, "release", held={}, tested={},
                         DRY_RUN_ONLY=HANDLERS)
    assert p.returncode == 0, p.stderr
    assert "DRY_RUN_ONLY, nothing is committed" in p.stdout
    assert TEST not in log
    assert "commit-source commit" not in log and "rmake commit" not in log


def test_a_test_package_marked_in_services_reaches_no_other_stage(tmp_path):
    p, log = stage_run(tmp_path, "2", "gmp\n", services="gmp test\n")
    assert p.returncode == 1
    assert "gmp" in p.stderr and "test package" in p.stderr
    assert log == ""


@pytest.mark.parametrize("stage, name", [
    ("test", "warren-absent"), ("release", "warren-absent"),
    ("release", SERVICE)])
def test_service_stage_refuses_a_dry_run_of_a_name_it_does_not_build(
        tmp_path, stage, name):
    p, log = service_run(tmp_path, stage, DRY_RUN_ONLY=name)
    assert p.returncode == 1, p.stdout
    assert "DRY_RUN_ONLY" in p.stderr and name in p.stderr
    assert log == ""


def test_stage_release_of_test_packages_only_builds_nothing(tmp_path):
    p, log = service_run(tmp_path, "release", listing=SERVICE + " test\n")
    assert p.returncode == 0, p.stderr
    assert "nothing to build" in p.stdout
    assert log == ""


@pytest.mark.parametrize("stage", NEW_STAGES)
def test_service_stage_in_local_mode_logs_and_exits_0(tmp_path, stage):
    r = run(tmp_path, str(tmp_path), REPO_MODE="local", STAGE=stage)
    assert r.returncode == 0, r.stderr
    assert "stage %s" % stage in r.stdout and "--repo local" in r.stdout
    assert not (tmp_path / "calls").exists()
