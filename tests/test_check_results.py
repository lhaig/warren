"""recipes/{tcl,binutils}/check-results.sh: the comparison of a test run with
the list of accepted failures, run on small fixtures of the real formats."""
import os
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TCL = os.path.join(HERE, "recipes", "tcl", "check-results.sh")
BINUTILS = os.path.join(HERE, "recipes", "binutils", "check-results.sh")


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


def bu_check(tmp_path, sums, expected="# comment\n"):
    paths = []
    for i, text in enumerate(sums):
        if text is None:
            paths.append(tmp_path / ("missing%d.sum" % i))
            continue
        p = tmp_path / ("s%d.sum" % i)
        p.write_text(text)
        paths.append(p)
    (tmp_path / "expected").write_text(expected)
    return run(BINUTILS, tmp_path / "expected", *paths)


def test_binutils_clean_summaries_pass_and_are_printed(tmp_path):
    r = bu_check(tmp_path, [sum_text(), sum_text(7)])
    assert r.returncode == 0, r.stderr
    assert "# of expected passes\t10" in r.stdout and "\t7" in r.stdout


def test_binutils_accepted_failures_pass_and_are_printed(tmp_path):
    r = bu_check(tmp_path, [sum_text(lines=["FAIL: Build pr26094-1", "FAIL: merge4"])],
                 "FAIL: Build pr26094-1\tenvironment\nFAIL: merge4\tenvironment\n")
    assert r.returncode == 0, r.stderr
    assert "FAIL: Build pr26094-1" in r.stdout


@pytest.mark.parametrize("line", ["FAIL: ld-aarch64/new", "XPASS: something",
                                  "UNRESOLVED: a test", "ERROR: boom"])
def test_binutils_any_other_failure_line_fails_and_is_named(tmp_path, line):
    r = bu_check(tmp_path, [sum_text(lines=["FAIL: merge4", line])],
                 "FAIL: merge4\tenvironment\n")
    assert r.returncode == 1
    assert "UNEXPECTED: " + line in r.stderr


def test_binutils_whole_lines_are_compared_not_prefixes(tmp_path):
    r = bu_check(tmp_path, [sum_text(lines=["FAIL: merge42"])],
                 "FAIL: merge4\tenvironment\n")
    assert r.returncode == 1
    assert "UNEXPECTED: FAIL: merge42" in r.stderr


def test_binutils_a_missing_summary_means_the_suite_did_not_run(tmp_path):
    r = bu_check(tmp_path, [sum_text(), None])
    assert r.returncode == 1
    assert "missing or empty" in r.stderr


def test_binutils_a_suite_without_passes_fails(tmp_path):
    assert bu_check(tmp_path, [sum_text(passes=0)]).returncode == 1
    assert bu_check(tmp_path, ["Running x.exp ...\n"]).returncode == 1


def test_binutils_expected_failures_that_did_not_occur_are_only_a_note(tmp_path):
    r = bu_check(tmp_path, [sum_text()], "FAIL: gone\tfixed\n")
    assert r.returncode == 0
    assert "expected failure did not occur: FAIL: gone" in r.stdout


def test_binutils_a_missing_list_fails(tmp_path):
    (tmp_path / "s.sum").write_text(sum_text())
    assert run(BINUTILS, tmp_path / "nolist", tmp_path / "s.sum").returncode == 1
