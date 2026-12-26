"""Run a copy of a warren shell script against a stub lib/repo.sh.

The scripts source lib/repo.sh from their own directory, so a test runs a byte
copy in a scratch directory whose lib/repo.sh only records calls to
$BOOT/calls.log.  capsule_state.py, lib/group_commit.sh, repository.conf and
repository.py are symlinked from the real tree;
capsule_epochs.py is a stub that logs its call and prints $BOOT/stub-epochs.txt
(exit 3 without the file).  Nothing starts a server or touches a repository.
script_copy(links=...) symlinks more real files of the tree into the copy;
stub_tools writes executable stubs for PATH that log to $BOOT/calls.log.
"""
import os
import stat
import subprocess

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


def script_copy(tmp_path, script, stub_extra, links=()):
    """Copy ``script`` into tmp_path/w with a stub lib/repo.sh; return w.
    ``links`` are more paths of the real tree (e.g. "group_state.py",
    "lib/root_guard.sh") symlinked into w."""
    w = tmp_path / "w"
    (w / "lib").mkdir(parents=True)
    with open(os.path.join(HERE, script), "rb") as src:
        (w / script).write_bytes(src.read())
    (w / "lib" / "repo.sh").write_text(STUB_COMMON + stub_extra)
    # the real commit and cook steps: they call the stub's repo_cvc
    os.symlink(os.path.join(HERE, "lib", "group_commit.sh"),
               w / "lib" / "group_commit.sh")
    for rel in ("capsule_state.py", "repository.conf", "repository.py"):
        os.symlink(os.path.join(HERE, rel), w / rel)
    (w / "capsule_epochs.py").write_text(STUB_EPOCHS)
    for rel in links:
        os.makedirs(os.path.dirname(w / rel), exist_ok=True)
        os.symlink(os.path.join(HERE, rel), w / rel)
    return w


def run_copy(w, script, boot, args, **env):
    """Run w/script with ARGS and BOOT=boot plus ``env`` added to the
    environment; returns (process, text of $BOOT/calls.log or "")."""
    p = subprocess.run(["bash", str(w / script)] + [str(a) for a in args],
                       env=dict(os.environ, BOOT=str(boot), **env),
                       stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=60)
    calls = boot / "calls.log"
    return p, calls.read_text() if calls.exists() else ""


def stub_tools(tmp_path, tools):
    """Write PATH stubs ``{name: sh body}`` into tmp_path/stubs and return the
    directory.  Each stub appends "name args" to $BOOT/calls.log, then runs
    its body."""
    d = tmp_path / "stubs"
    d.mkdir(exist_ok=True)
    for name, body in tools.items():
        f = d / name
        f.write_text('#!/bin/sh\necho "%s $*" >> "$BOOT/calls.log"\n%s\n'
                     % (name, body))
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d
