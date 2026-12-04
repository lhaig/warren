"""Offline tests for manifest.py (write, read, verify) and the fetch helpers."""
import hashlib
import subprocess
import sys

import pytest

import manifest
from manifest import Entry

SHA = "a" * 64


def E(name, epoch="0", version="1.0", release="1", arch="aarch64", sha=SHA):
    return Entry(name, epoch, version, release, arch, sha)


def test_write_sorted_tab_separated_and_round_trip(tmp_path):
    entries = [E("zlib"), E("bash", epoch="2"), E("Zed"), E("a-b", arch="noarch")]
    path = tmp_path / "m.tsv"
    manifest.write_manifest(entries, path)
    text = path.read_text()
    lines = text.splitlines()
    assert text.endswith("\n") and len(lines) == 4
    # plain codepoint sort: uppercase before lowercase
    assert [ln.split("\t")[0] for ln in lines] == ["Zed", "a-b", "bash", "zlib"]
    assert lines[2] == "\t".join(["bash", "2", "1.0", "1", "aarch64", SHA])
    assert manifest.read_manifest(path) == sorted(entries, key=lambda e: e.name)


BAD_LINES = [
    "bash\t0\t1.0\t1\taarch64",                       # five fields
    "bash\t0\t1.0\t1\taarch64\t" + SHA + "\textra",   # seven fields
    "bash\t\t1.0\t1\taarch64\t" + SHA,                # empty epoch not allowed
    "bash\tx\t1.0\t1\taarch64\t" + SHA,               # non numeric epoch
    "bash\t0\t1.0\t1\tx86_64\t" + SHA,                # wrong arch
    "bash\t0\t1.0\t1\taarch64\t" + "g" * 64,          # not hex
    "bash\t0\t1.0\t1\taarch64\t" + "a" * 63,          # short sha
    "ba sh\t0\t1.0\t1\taarch64\t" + SHA,              # space in name
    "-x\t0\t1.0\t1\taarch64\t" + SHA,                 # leading dash
    "bash\t0\t1 0\t1\taarch64\t" + SHA,               # space in version
    "bash\t0\t1.0\t$(x)\taarch64\t" + SHA,            # shell metachar release
]


@pytest.mark.parametrize("line", BAD_LINES)
def test_read_rejects_malformed_line(tmp_path, line):
    path = tmp_path / "m.tsv"
    path.write_text(line + "\n")
    with pytest.raises(ValueError):
        manifest.read_manifest(path)


def test_read_rejects_duplicate_names_and_blank_lines(tmp_path):
    path = tmp_path / "m.tsv"
    manifest.write_manifest([E("a")], path)
    row = path.read_text()
    path.write_text(row + row)
    with pytest.raises(ValueError, match="duplicate"):
        manifest.read_manifest(path)
    path.write_text(row + "\n")
    with pytest.raises(ValueError):
        manifest.read_manifest(path)


def test_nevra_and_filename():
    e = E("bash", epoch="1", version="5.3", release="2.fc45")
    assert manifest.nevra(e) == "bash-1:5.3-2.fc45.aarch64"
    assert manifest.filename(e) == "bash-5.3-2.fc45.aarch64.rpm"


def make_dir(tmp_path, files):
    d = tmp_path / "rpms"
    d.mkdir()
    entries = []
    for name, data in files.items():
        (d / ("%s-1.0-1.aarch64.rpm" % name)).write_bytes(data)
        entries.append(E(name, sha=hashlib.sha256(data).hexdigest()))
    return d, entries


def test_verify_ok_and_count_equals_file_count(tmp_path):
    d, entries = make_dir(tmp_path, {"a": b"1", "b": b"2"})
    assert manifest.verify_dir(entries, d) == []
    assert len(entries) == len(list(d.glob("*.rpm")))


def test_verify_reports_tampered_sha_missing_and_extra(tmp_path):
    d, entries = make_dir(tmp_path, {"a": b"1", "b": b"2", "c": b"3"})
    entries[0] = entries[0]._replace(sha256="0" * 64)           # tampered
    (d / "c-1.0-1.aarch64.rpm").unlink()                         # missing
    (d / "extra-1.0-1.aarch64.rpm").write_bytes(b"x")            # extra
    problems = manifest.verify_dir(entries, d)
    joined = "\n".join(problems)
    assert len(problems) == 3
    assert "sha256 mismatch" in joined and "a-1.0-1.aarch64.rpm" in joined
    assert "missing" in joined and "c-1.0-1.aarch64.rpm" in joined
    assert "extra" in joined and "extra-1.0-1.aarch64.rpm" in joined


def test_verify_lists_every_mismatch(tmp_path):
    d, entries = make_dir(tmp_path, {"a": b"1", "b": b"2"})
    entries = [e._replace(sha256="0" * 64) for e in entries]
    assert len(manifest.verify_dir(entries, d)) == 2


def run_cli(*args):
    return subprocess.run([sys.executable, manifest.__file__, *map(str, args)],
                          capture_output=True, text=True)


def test_cli_verify_tampered_manifest_copy_fails(tmp_path):
    d, entries = make_dir(tmp_path, {"a": b"1", "b": b"2"})
    good = tmp_path / "good.tsv"
    manifest.write_manifest(entries, good)
    assert run_cli("verify", good, d).returncode == 0
    bad = tmp_path / "bad.tsv"
    lines = good.read_text().splitlines()
    first = lines[0].split("\t")
    first[5] = ("f" if first[5][0] != "f" else "e") + first[5][1:]
    bad.write_text("\t".join(first) + "\n" + "\n".join(lines[1:]) + "\n")
    r = run_cli("verify", bad, d)
    assert r.returncode == 1
    assert "sha256 mismatch" in r.stdout + r.stderr


def test_cli_specs_prints_one_nevra_per_line(tmp_path):
    path = tmp_path / "m.tsv"
    manifest.write_manifest([E("b", epoch="1"), E("a", arch="noarch")], path)
    r = run_cli("specs", path)
    assert r.stdout.splitlines() == ["a-0:1.0-1.noarch", "b-1:1.0-1.aarch64"]


def test_entries_from_real_rpms_epoch_and_sha(tiny_rpms):
    d = tiny_rpms(["plain", "withepoch"], epochs={"withepoch": 3})
    entries = manifest.entries_from_dir(d)
    assert [e.name for e in entries] == ["plain", "withepoch"]
    plain, we = entries
    assert (plain.epoch, plain.version, plain.release, plain.arch) == (
        "0", "1.0", "1", "noarch")
    assert we.epoch == "3"
    data = (d / manifest.filename(plain)).read_bytes()
    assert plain.sha256 == hashlib.sha256(data).hexdigest()
    assert manifest.verify_dir(entries, d) == []


def test_cli_write_then_verify_on_real_rpms(tiny_rpms, tmp_path):
    d = tiny_rpms(["a", "b"])
    out = tmp_path / "m.tsv"
    assert run_cli("write", d, out).returncode == 0
    assert len(out.read_text().splitlines()) == len(list(d.glob("*.rpm")))
    assert run_cli("verify", out, d).returncode == 0
