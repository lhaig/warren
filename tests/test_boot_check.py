"""boot_check.py: serial-log parsing, trove-count comparison, Lima yaml."""
import subprocess
import sys

import pytest

import boot_check as bc

OK = "BOOTSTRAP-SELFTEST OK troves=224"


@pytest.mark.parametrize("text, expected, want", [
    ("", 224, "none"),
    ("boot noise\nlogin: \n", 224, "none"),
    (OK + "\n", 224, "ok"),
    (OK + "\r\n", 224, "ok"),                       # serial output is CRLF
    ("a\r\nb\r\n" + OK + "\r\nlogin: ", 224, "ok"),
    (OK, 224, "ok"),                                # no final newline
    ("BOOTSTRAP-SELFTEST OK troves=222\n", 224, "mismatch"),
    ("BOOTSTRAP-SELFTEST OK troves=0\n", 224, "mismatch"),
    ("BOOTSTRAP-SELFTEST FAIL conary query exited 1\n", 224, "fail"),
    (OK + "\n" + OK + "\n", 224, "duplicate"),
    (OK + "\nBOOTSTRAP-SELFTEST FAIL x\n", 224, "duplicate"),
    # the unit Description echoed by systemd, and a prefix that is not at the
    # start of the line, are not result lines
    ("[  OK  ] Finished bootstrap-selftest.service - BOOTSTRAP-SELFTEST OK troves=224\n",
     224, "none"),
    ("  BOOTSTRAP-SELFTEST OK troves=224\n", 224, "none"),
    ("BOOTSTRAP-SELFTEST OK troves=224 extra\n", 224, "none"),
    ("BOOTSTRAP-SELFTEST OK troves=\n", 224, "none"),
    ("BOOTSTRAP-SELFTEST OK troves=22x\n", 224, "none"),
    ("BOOTSTRAP-SELFTEST FAIL\n", 224, "none"),      # a reason is required
    ("bootstrap-selftest: failed units: none\n", 224, "none"),
])
def test_decide(text, expected, want):
    assert bc.decide(text, expected).verdict == want


def test_decide_messages_name_the_cause():
    assert "224" in bc.decide("BOOTSTRAP-SELFTEST OK troves=222\n", 224).message
    assert "222" in bc.decide("BOOTSTRAP-SELFTEST OK troves=222\n", 224).message
    assert "conary query exited 1" in bc.decide(
        "BOOTSTRAP-SELFTEST FAIL conary query exited 1\n", 224).message
    assert bc.decide(OK + "\n", 224).troves == 224


def test_exit_codes():
    assert bc.EXIT == {"ok": 0, "fail": 1, "mismatch": 1, "duplicate": 1, "none": 3}


@pytest.mark.parametrize("text, want", [
    ("", None),
    ("bootstrap-selftest: failed units: none\n", []),
    ("x\r\nbootstrap-selftest: failed units: a.service,b.socket\r\n", ["a.service", "b.socket"]),
])
def test_failed_units(text, want):
    assert bc.failed_units(text) == want


@pytest.mark.parametrize("text, want", [
    ("", 2),
    ("a\t0\n", 3),
    ("a\t0\n\nb\t0\n", 4),     # blank lines are not troves
    ("a\t0\nb\t0", 4),
    ("a\t0\n  \t\nb\t0\n", 4),
])
def test_expected_troves(text, want):
    assert bc.expected_troves(text) == want


@pytest.mark.parametrize("got, expected, ok", [
    ("224\n", 224, True), ("   224", 224, True), ("224", 224, True),
    ("223", 224, False), ("", 224, False), ("22 4", 224, False),
    ("224\n224\n", 224, False), ("abc", 224, False),
])
def test_same_count(got, expected, ok):
    assert bc.same_count(got, expected) is ok


def test_lima_yaml():
    y = bc.lima_yaml("/w/img copy.raw")
    lines = y.splitlines()
    assert "vmType: vz" in lines
    assert "arch: aarch64" in lines
    assert "cpus: 2" in lines
    assert "memory: 2GiB" in lines
    assert "mounts: []" in lines
    assert "containerd:" in lines
    assert "  system: false" in lines and "  user: false" in lines
    assert '- location: "/w/img copy.raw"' in lines
    assert "  arch: aarch64" in lines
    assert "disk: 10GiB" in lines
    assert "plain: true" in lines
    assert "plain: false" in bc.lima_yaml("/w/i.raw", plain=False).splitlines()


@pytest.mark.parametrize("bad", ['/a"b', "/a\nb", "rel/x.raw", ""])
def test_lima_yaml_refuses_odd_paths(bad):
    with pytest.raises(bc.BootError):
        bc.lima_yaml(bad)


def cli(*args, stdin=None):
    return subprocess.run([sys.executable, bc.__file__, *args], input=stdin,
                          capture_output=True, text=True)


def test_cli_check(tmp_path):
    log = tmp_path / "l"
    log.write_bytes(b"x\r\n" + OK.encode() + b"\r\n")
    r = cli("check", str(log), "224")
    assert r.returncode == 0 and "troves=224" in r.stdout
    assert cli("check", str(log), "225").returncode == 1
    log.write_text("")
    assert cli("check", str(log), "224").returncode == 3
    assert cli("check", str(tmp_path / "missing"), "224").returncode == 3
    assert cli("check", str(log)).returncode == 2


def test_cli_check_reads_invalid_utf8(tmp_path):
    log = tmp_path / "l"
    log.write_bytes(b"\xff\xfe\x1b[0m\r\n" + OK.encode() + b"\r\n")
    assert cli("check", str(log), "224").returncode == 0


def test_cli_expected_and_same_count_and_yaml(tmp_path):
    m = tmp_path / "m.tsv"
    m.write_text("a\t0\nb\t0\n")
    assert cli("expected", str(m)).stdout == "4\n"
    assert cli("same-count", " 4\n", "4").returncode == 0
    assert cli("same-count", "5", "4").returncode == 1
    r = cli("lima-yaml", "/w/i.raw")
    assert r.returncode == 0 and "vmType: vz" in r.stdout
    assert cli("lima-yaml", "i.raw").returncode == 1
    assert "plain: false" in cli("lima-yaml", "/w/i.raw", "full").stdout
    assert cli("lima-yaml", "/w/i.raw", "weird").returncode == 2
    assert cli("nonsense").returncode == 2


def test_cli_failed_units(tmp_path):
    log = tmp_path / "l"
    log.write_text("bootstrap-selftest: failed units: a.service\n")
    assert cli("failed-units", str(log)).stdout == "a.service\n"
    log.write_text("nothing\n")
    assert cli("failed-units", str(log)).stdout == "unknown\n"
    log.write_text("bootstrap-selftest: failed units: none\n")
    assert cli("failed-units", str(log)).stdout == "none\n"


@pytest.mark.parametrize("prefix", [
    "\x1bP+q6E616D65\x1b\\",            # terminal query of a login shell, seen in a boot
    "\x1b[6n", "\x1b[0;32m", "\x1b]0;title\x07", "\x1b]0;title\x1b\\",
])
def test_terminal_control_before_the_result_is_ignored(prefix):
    v = bc.decide(prefix + "BOOTSTRAP-SELFTEST OK troves=225\r\n", 225)
    assert (v.verdict, v.troves) == ("ok", 225)
    v = bc.decide(prefix + "BOOTSTRAP-SELFTEST FAIL no db\r\n", 225)
    assert v.verdict == "fail"
    assert bc.failed_units(
        prefix + "bootstrap-selftest: failed units: a.service\n") == ["a.service"]


def test_an_open_control_string_does_not_swallow_later_lines():
    log = "\x1bP+q6E61\nBOOTSTRAP-SELFTEST FAIL no db\nx\x1b\\\n"
    assert bc.decide(log, 225).verdict == "fail"
    # text before the result still disqualifies the line
    assert bc.decide("\x1b[0mx BOOTSTRAP-SELFTEST OK troves=225\n",
                             225).verdict == "none"


@pytest.mark.parametrize("extra, want", [([], "4"), (["4"], "8")])
def test_cli_expected_with_extra_troves(tmp_path, extra, want):
    (tmp_path / "m").write_text("a\nb\n")
    p = subprocess.run([sys.executable, bc.__file__, "expected",
                        str(tmp_path / "m")] + extra,
                       capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.strip() == want


NONE = "bootstrap-selftest: failed units: none\n"


@pytest.mark.parametrize("console, started", [
    ("[ 9.1] systemd[1]: Started chronyd.service - NTP client/server.\r\n", True),
    ("Started \x1b[0;1;39mchronyd.service\x1b[0m - NTP.\n", True),
    ("login: [ 9.1] systemd[1]: Started chronyd.service\n", True),
    ("Started chronyd.service.\n", True),
    ("Started chronyd.service.d - x\n", False),
    ("Started chronyd-restricted.service - NTP.\n", False),
    ("Starting chronyd.service - NTP client/server...\n", False),
])
def test_not_started(console, started):
    assert (not bc.not_started(console + NONE, ["chronyd.service"])) is started


@pytest.mark.parametrize("failed, reason", [
    ("bootstrap-selftest: failed units: a.service\n", "failed units: a.service"),
    ("", "no failed-units line"),
])
def test_started_needs_a_selftest_without_failed_units(tmp_path, failed, reason):
    log = tmp_path / "log"
    log.write_text("Started chronyd.service - x\n" + failed)
    p = subprocess.run([sys.executable, bc.__file__, "started", str(log),
                        "chronyd.service"], capture_output=True, text=True)
    assert p.returncode == 1 and reason in p.stdout
