"""recipes/{tcl,binutils,gcc,glibc}/check-results.sh: the comparison of a test run with
the list of accepted failures, run on small fixtures of the real formats."""
import os
import re
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TCL = os.path.join(HERE, "recipes", "tcl", "check-results.sh")
BINUTILS = os.path.join(HERE, "recipes", "binutils", "check-results.sh")
GLIBC = os.path.join(HERE, "recipes", "glibc", "check-results.sh")
# gcc's is a copy of binutils' (build-source.sh takes recipes/NAME only)
GCC = os.path.join(HERE, "recipes", "gcc", "check-results.sh")


@pytest.fixture(params=[BINUTILS, GCC], ids=["binutils", "gcc"])
def dejagnu(request):
    return request.param


def run(script, *args):
    return subprocess.run(["sh", script, *map(str, args)], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)


# ---- tcl: the all.tcl summary line and the "==== NAME ... FAILED" lines ----

def tcl_log(total=100, passed=90, failed=0, failing=(), files=()):
    lines = ["cmdIL.test"]
    for name in failing:
        # tcltest prints each failure twice, with and without its description
        lines += ["==== %s some words, with: punctuation FAILED" % name,
                  "---- Result was:", "x", "==== %s FAILED" % name, ""]
    lines.append("Tests ended at 2026-12-21 20:12:44 UTC")
    lines.append("all.tcl:\tTotal\t%d\tPassed\t%d\tSkipped\t%d\tFailed\t%d"
                 % (total, passed, total - passed - failed, failed))
    lines.append("Sourced 168 Test Files.")
    if files:
        lines += ["", "Test files exiting with errors:  ", ""]
        lines += ["  " + f for f in files] + [""]
    return "\n".join(lines) + "\n"


def tcl_check(tmp_path, log, expected="# a comment\n"):
    (tmp_path / "log").write_text(log)
    (tmp_path / "expected").write_text(expected)
    return run(TCL, tmp_path / "expected", tmp_path / "log")


def test_tcl_a_clean_run_passes(tmp_path):
    r = tcl_check(tmp_path, tcl_log())
    assert r.returncode == 0, r.stderr
    assert "Total\t100\tPassed\t90" in r.stdout


def test_tcl_accepted_failures_pass_and_are_printed(tmp_path):
    r = tcl_check(tmp_path, tcl_log(failed=2, failing=["socket-5.1", "socket-5.3"]),
                  "socket-5.1\tno network\nsocket-5.3\tno network\n")
    assert r.returncode == 0, r.stderr
    assert "tcl test failure: socket-5.1" in r.stdout
    assert "tcl test failure: socket-5.3" in r.stdout


def test_tcl_an_unexpected_failure_fails_and_is_named(tmp_path):
    r = tcl_check(tmp_path, tcl_log(failed=2, failing=["socket-5.1", "io-1.2"]),
                  "socket-5.1\tno network\n")
    assert r.returncode == 1
    assert "UNEXPECTED failure: io-1.2" in r.stderr
    assert "socket-5.1" not in r.stderr


def test_tcl_a_failing_test_file_that_exited_is_a_failure_too(tmp_path):
    log = tcl_log(files=["main.test"])
    assert tcl_check(tmp_path, log).returncode == 1
    r = tcl_check(tmp_path, log, "exit: main.test\tlocale\n")
    assert r.returncode == 0, r.stderr


def test_tcl_no_summary_line_means_the_run_did_not_finish(tmp_path):
    r = tcl_check(tmp_path, "cmdIL.test\nTest file error: boom\n")
    assert r.returncode == 1
    assert "did not finish" in r.stderr


def test_tcl_nothing_passed_fails(tmp_path):
    assert tcl_check(tmp_path, tcl_log(total=5, passed=0)).returncode == 1


def test_tcl_the_failed_count_must_match_the_names_found(tmp_path):
    # Failed 3 in the summary, one name in the log: a parsing gap, not a pass
    r = tcl_check(tmp_path, tcl_log(failed=3, failing=["a-1"]), "a-1\tx\n")
    assert r.returncode == 1
    assert "Failed 3" in r.stderr


def test_tcl_the_exit_status_of_the_test_run_is_not_what_decides(tmp_path):
    # the script never sees an exit status: only the log
    log = tcl_log(failed=1, failing=["io-1.2"])
    assert tcl_check(tmp_path, log, "").returncode == 1
    assert tcl_check(tmp_path, log, "io-1.2\treason\n").returncode == 0


# ---- binutils: the DejaGnu .sum files ----

def sum_text(passes=10, lines=()):
    body = "\n".join(["Running x.exp ...", "PASS: a test"] + list(lines))
    return body + "\n\n\t\t=== ld Summary ===\n\n# of expected passes\t%d\n" % passes


def bu_check(script, tmp_path, sums, expected="# comment\n"):
    paths = []
    for i, text in enumerate(sums):
        if text is None:
            paths.append(tmp_path / ("missing%d.sum" % i))
            continue
        p = tmp_path / ("s%d.sum" % i)
        p.write_text(text)
        paths.append(p)
    (tmp_path / "expected").write_text(expected)
    return run(script, tmp_path / "expected", *paths)


def test_binutils_clean_summaries_pass_and_are_printed(dejagnu, tmp_path):
    r = bu_check(dejagnu, tmp_path, [sum_text(), sum_text(7)])
    assert r.returncode == 0, r.stderr
    assert "# of expected passes\t10" in r.stdout and "\t7" in r.stdout


def test_binutils_accepted_failures_pass_and_are_printed(dejagnu, tmp_path):
    r = bu_check(dejagnu, tmp_path, [sum_text(lines=["FAIL: Build pr26094-1", "FAIL: merge4"])],
                 "FAIL: Build pr26094-1\tenvironment\nFAIL: merge4\tenvironment\n")
    assert r.returncode == 0, r.stderr
    assert "FAIL: Build pr26094-1" in r.stdout


@pytest.mark.parametrize("line", ["FAIL: ld-aarch64/new", "XPASS: something",
                                  "UNRESOLVED: a test", "ERROR: boom"])
def test_binutils_any_other_failure_line_fails_and_is_named(dejagnu, tmp_path, line):
    r = bu_check(dejagnu, tmp_path, [sum_text(lines=["FAIL: merge4", line])],
                 "FAIL: merge4\tenvironment\n")
    assert r.returncode == 1
    assert "UNEXPECTED: " + line in r.stderr


def test_binutils_whole_lines_are_compared_not_prefixes(dejagnu, tmp_path):
    r = bu_check(dejagnu, tmp_path, [sum_text(lines=["FAIL: merge42"])],
                 "FAIL: merge4\tenvironment\n")
    assert r.returncode == 1
    assert "UNEXPECTED: FAIL: merge42" in r.stderr


def test_binutils_a_missing_summary_means_the_suite_did_not_run(dejagnu, tmp_path):
    r = bu_check(dejagnu, tmp_path, [sum_text(), None])
    assert r.returncode == 1
    assert "missing or empty" in r.stderr


def test_binutils_a_suite_without_passes_fails(dejagnu, tmp_path):
    assert bu_check(dejagnu, tmp_path, [sum_text(passes=0)]).returncode == 1
    assert bu_check(dejagnu, tmp_path, ["Running x.exp ...\n"]).returncode == 1


def test_binutils_expected_failures_that_did_not_occur_are_only_a_note(dejagnu, tmp_path):
    r = bu_check(dejagnu, tmp_path, [sum_text()], "FAIL: gone\tfixed\n")
    assert r.returncode == 0
    assert "expected failure did not occur: FAIL: gone" in r.stdout


def test_binutils_a_missing_list_fails(dejagnu, tmp_path):
    (tmp_path / "s.sum").write_text(sum_text())
    assert run(dejagnu, tmp_path / "nolist", tmp_path / "s.sum").returncode == 1


# ---- glibc: the build directory's tests.sum and the log of make check ----

SUMMARY = "\t\t=== Summary of results ===\n      3 PASS\n"


def glibc_check(tmp_path, lines=(), expected="# comment\n", log=SUMMARY,
                minpass=3, subdirs=("elf", "math"), outputs=()):
    build = tmp_path / "build"
    build.mkdir(exist_ok=True)
    body = ["\t\t=== glibc tests ===", "", "Running elf ...", "PASS: elf/a",
            "PASS: elf/b", "Running math ...", "PASS: math/c",
            "UNSUPPORTED: math/d", "XFAIL: math/e"] + list(lines)
    (build / "tests.sum").write_text("\n".join(body) + "\n")
    for name, text in outputs:
        (build / name).parent.mkdir(exist_ok=True)
        (build / name).write_text(text)
    (tmp_path / "log").write_text(log)
    (tmp_path / "expected").write_text(expected)
    return run(GLIBC, tmp_path / "expected", build, tmp_path / "log", minpass,
               *subdirs)


def test_glibc_a_clean_run_passes_and_prints_the_counts(tmp_path):
    r = glibc_check(tmp_path)
    assert r.returncode == 0, r.stderr
    assert re.search(r"3 PASS$", r.stdout, re.M)
    assert re.search(r"1 UNSUPPORTED math$", r.stdout, re.M)
    assert re.search(r"2 PASS elf$", r.stdout, re.M)


@pytest.mark.parametrize("line", ["FAIL: elf/new", "XPASS: elf/new",
                                  "UNRESOLVED: elf/new",
                                  "ERROR: test results for elf directory missing"])
def test_glibc_any_unlisted_failure_line_fails_and_is_named(tmp_path, line):
    r = glibc_check(tmp_path, [line])
    assert r.returncode == 1
    assert "UNEXPECTED: " + line in r.stderr
    assert line in r.stdout


def test_glibc_accepted_failures_pass_and_are_printed(tmp_path):
    r = glibc_check(tmp_path, ["FAIL: elf/x"], "FAIL: elf/x\treason\n")
    assert r.returncode == 0, r.stderr
    assert "FAIL: elf/x" in r.stdout


def test_glibc_whole_lines_are_compared_not_prefixes(tmp_path):
    r = glibc_check(tmp_path, ["FAIL: elf/x2"], "FAIL: elf/x\treason\n")
    assert r.returncode == 1
    assert "expected failure did not occur: FAIL: elf/x" in r.stdout


def test_glibc_the_output_of_an_unexpected_failure_is_printed(tmp_path):
    r = glibc_check(tmp_path, ["FAIL: elf/bad", "FAIL: elf/ok"],
                    "FAIL: elf/ok\treason\n",
                    outputs=[("elf/bad.out", "the reason it failed\n"),
                             ("elf/bad.test-result", "FAIL: elf/bad\n"),
                             ("elf/ok.out", "accepted output\n")])
    assert r.returncode == 1
    assert "the reason it failed" in r.stdout
    assert "accepted output" not in r.stdout


def test_glibc_a_run_without_its_summary_was_cut_short(tmp_path):
    r = glibc_check(tmp_path, log="make: *** Error 2\n")
    assert r.returncode == 1
    assert "did not finish" in r.stderr


def test_glibc_too_few_passes_fail(tmp_path):
    r = glibc_check(tmp_path, minpass=4)
    assert r.returncode == 1
    assert "only 3 passes" in r.stderr


def test_glibc_a_directory_without_passes_fails(tmp_path):
    r = glibc_check(tmp_path, subdirs=("elf", "nptl"))
    assert r.returncode == 1
    assert "no test of nptl passed" in r.stderr


def test_glibc_a_missing_summary_file_or_list_fails(tmp_path):
    (tmp_path / "log").write_text(SUMMARY)
    (tmp_path / "expected").write_text("# c\n")
    r = run(GLIBC, tmp_path / "expected", tmp_path, tmp_path / "log", 1, "elf")
    assert r.returncode == 1 and "did not run" in r.stderr
    r = run(GLIBC, tmp_path / "nolist", tmp_path, tmp_path / "log", 1, "elf")
    assert r.returncode == 1 and "nolist" in r.stderr
