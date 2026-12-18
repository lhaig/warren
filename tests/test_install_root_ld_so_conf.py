"""install-root.sh check 3: --ld-so-conf is passed only for a root with a
source-built trove. The c3 function text is extracted from the script and run
with repo_conary, source_built_names, shipped_ld_so_conf and rpm stubbed."""
import os
import re
import subprocess

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "install-root.sh")
CHECKS = os.path.join(HERE, "root_checks.py")

SHIPPED = "include ld.so.conf.d/*.conf\n"
VERIFY = (
    "   Mod -rw-r--r--    1 root  root  26 2026-03-31 15:27:12 UTC "
    "/etc/ld.so.conf\n   --->  -rw-r--r--    1 root  root  38 "
    "2026-03-31 15:27:12 UTC\n")


def c3_source():
    with open(SCRIPT) as f:
        m = re.search(r"^c3\(\) \{\n.*?^\}\n", f.read(), re.M | re.S)
    assert m, "c3() not found in install-root.sh"
    text = m.group(0)
    assert "--ld-so-conf" in text and "verify-classify" in text
    return text


def run_c3(tmp_path, source_built):
    boot, root = tmp_path / "boot", tmp_path / "root"
    (boot / "logs").mkdir(parents=True)
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "ld.so.conf").write_text(SHIPPED + "/usr/lib64\n")
    (boot / "verify.out").write_text(VERIFY)
    # c3 runs `python3 "$CHECKS"`: log the argv, then run the real script
    wrapper = tmp_path / "checks_wrapper.py"
    wrapper.write_text(
        "import runpy, sys\n"
        "open(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.argv[0] = %r\n"
        "sys.path.insert(0, %r)\n"
        "runpy.run_path(%r, run_name='__main__')\n"
        % (str(boot / "checks.args"), CHECKS, HERE, CHECKS))
    names = "echo zlib-ng-compat" if source_built else ":"
    script = f"""set -euo pipefail
export BOOT={boot} ROOT={root} WORK={tmp_path}/work CHECKS={wrapper}
source_built_names() {{ {names}; }}
shipped_ld_so_conf() {{ touch "$BOOT/shipped.called"; printf 'include ld.so.conf.d/*.conf\\n'; }}
repo_conary() {{ echo "$*" >> "$BOOT/conary.args"; cat "$BOOT/verify.out"; }}
rpm() {{ :; }}
eval "$C3"
c3
"""
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**os.environ, "C3": c3_source()})
    return r, boot


def checks_args(boot):
    return (boot / "checks.args").read_text()


def test_source_built_root_passes_ld_so_conf_and_accepts(tmp_path):
    r, boot = run_c3(tmp_path, True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 unexplained" in r.stdout
    assert (boot / "shipped.called").exists()
    assert (boot / "logs" / "ir-ld.so.conf.shipped").read_text() == SHIPPED
    assert "--ld-so-conf %s %s" % (
        boot / "logs" / "ir-ld.so.conf.shipped",
        tmp_path / "root" / "etc" / "ld.so.conf") in checks_args(boot)


def test_capsule_only_root_reports_unexplained_difference(tmp_path):
    r, boot = run_c3(tmp_path, False)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "1 unexplained" in r.stdout
    assert not (boot / "shipped.called").exists()
    assert not (boot / "logs" / "ir-ld.so.conf.shipped").exists()
    assert "--ld-so-conf" not in checks_args(boot)
