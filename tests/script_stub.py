"""Run a copy of a warren shell script against a stub lib/repo.sh.

The scripts source lib/repo.sh from their own directory, so a test runs a byte
copy in a scratch directory whose lib/repo.sh only records calls to
$BOOT/calls.log.  capsule_state.py is symlinked from the real tree;
capsule_epochs.py is a stub that logs its call and prints $BOOT/stub-epochs.txt
(exit 3 without the file).  Nothing starts a server or touches a repository.
"""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUB_COMMON = r'''
: "${BOOT:?}"
: "${SRC:=/src}"
_log() { echo "$*" >> "$BOOT/calls.log"; }
repo_init() { mkdir -p "$BOOT/logs" "$BOOT/tmp" "$BOOT/checkouts"; _log repo_init; }
repo_start() { _log repo_start; }
repo_stop() { _log repo_stop; }
repo_probe() { _log repo_probe; }
repo_cvc() { _log repo_cvc "$@"; }
'''


STUB_EPOCHS = """#!/usr/bin/env python3
import os, sys
boot = os.environ["BOOT"]
with open(os.path.join(boot, "calls.log"), "a") as log:
    log.write("capsule_epochs " + " ".join(sys.argv[1:]) + "\\n")
path = os.path.join(boot, "stub-epochs.txt")
if not os.path.exists(path):
    sys.exit(3)
sys.stdout.write(open(path).read())
"""


def script_copy(tmp_path, script, stub_extra):
    """Copy ``script`` into tmp_path/w with a stub lib/repo.sh; return w."""
    w = tmp_path / "w"
    (w / "lib").mkdir(parents=True)
    with open(os.path.join(HERE, script), "rb") as src:
        (w / script).write_bytes(src.read())
    (w / "lib" / "repo.sh").write_text(STUB_COMMON + stub_extra)
    os.symlink(os.path.join(HERE, "capsule_state.py"), w / "capsule_state.py")
    (w / "capsule_epochs.py").write_text(STUB_EPOCHS)
    return w
