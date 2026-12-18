"""group_state: the group-bootstrap recipe generator, version digest, plan
and verify."""
import ast
import io
import os
import subprocess
import sys

import pytest

import capsules
import group_state
import manifest

LABEL = "localhost@bootstrap:fc45"
SHA = "0" * 64
CONARY = "2.5.9_gite610af0b3d4e"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def E(name, version="1.0"):
    return manifest.Entry(name, "0", version, "1.fc45", "aarch64", SHA)


ENTRIES = [E("zlib-ng-compat", "2.3.1"), E("bash", "5.3.15"),
           E("glibc", "2.43"), E("weird", "1.0^20260101git")]


def write(tmp_path, entries=ENTRIES):
    m = tmp_path / "manifest.tsv"
    manifest.write_manifest(entries, m)
    return str(m)


def rq(*lines):
    return "\n".join(lines) + "\n"


# ---- members -------------------------------------------------------------

def test_members_are_sorted_mapped_and_include_conary():
    assert group_state.members(ENTRIES, CONARY) == [
        ("bash", "5.3.15"), ("conary", CONARY), ("glibc", "2.43"),
        ("weird", "1.0_20260101git"), ("zlib-ng-compat", "2.3.1")]


def test_members_are_independent_of_the_input_order():
    assert group_state.members(list(reversed(ENTRIES)), CONARY) == \
        group_state.members(ENTRIES, CONARY)


@pytest.mark.parametrize("bad", [
    E("bad name"), E("group-x"), E("ok", "1-2"), E("ok", "")])
def test_members_reject_a_bad_name_or_version(bad):
    with pytest.raises(ValueError):
        group_state.members([bad], CONARY)


@pytest.mark.parametrize("conary", ["", "1-2", "a b", "x'y"])
def test_members_reject_a_bad_conary_version(conary):
    with pytest.raises(ValueError):
        group_state.members(ENTRIES, conary)


def test_a_manifest_naming_conary_is_refused():
    with pytest.raises(ValueError):
        group_state.members([E("conary")], CONARY)


# ---- version digest ------------------------------------------------------

def test_version_shape_passes_the_conary_version_rule():
    v = group_state.group_version(ENTRIES, CONARY, LABEL)
    assert v.startswith("fc45_") and len(v) == len("fc45_") + 12
    assert capsules.conary_version(v) == v and "-" not in v


def test_version_is_stable_and_order_independent():
    a = group_state.group_version(ENTRIES, CONARY, LABEL)
    assert a == group_state.group_version(list(reversed(ENTRIES)), CONARY,
                                          LABEL)
    assert a == group_state.group_version(ENTRIES, CONARY, LABEL)


def test_version_changes_with_one_manifest_version():
    changed = [E("bash", "5.3.16") if e.name == "bash" else e
               for e in ENTRIES]
    assert group_state.group_version(changed, CONARY, LABEL) != \
        group_state.group_version(ENTRIES, CONARY, LABEL)


def test_version_changes_with_conary_membership_and_label():
    base = group_state.group_version(ENTRIES, CONARY, LABEL)
    assert group_state.group_version(ENTRIES, "2.5.9_git0123abcd4567",
                                     LABEL) != base
    assert group_state.group_version(ENTRIES[:-1], CONARY, LABEL) != base
    assert group_state.group_version(ENTRIES, CONARY,
                                     "localhost@bootstrap:fc46") != base


def test_version_changes_with_the_recipe_settings(monkeypatch):
    base = group_state.group_version(ENTRIES, CONARY, LABEL)
    monkeypatch.setattr(group_state, "SETTINGS",
                        dict(group_state.SETTINGS, checkOnlyByDefaultDeps=False))
    assert group_state.group_version(ENTRIES, CONARY, LABEL) != base


def test_version_changes_with_a_path_conflict_exception(monkeypatch):
    base = group_state.group_version(ENTRIES, CONARY, LABEL)
    monkeypatch.setattr(group_state, "PATH_CONFLICT_EXCEPTIONS",
                        {"/usr/x": "reason"})
    assert group_state.group_version(ENTRIES, CONARY, LABEL) != base


# ---- render --------------------------------------------------------------

def adds(tree):
    out = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "r" and node.func.attr == "add"):
            out.append(tuple(ast.literal_eval(a) for a in node.args))
    return out


def test_render_has_one_add_per_manifest_line_plus_conary():
    text = group_state.render_recipe(ENTRIES, CONARY, LABEL)
    tree = ast.parse(text)
    assert adds(tree) == [
        ("bash", LABEL + "/5.3.15"),
        ("conary", LABEL + "/" + CONARY),
        ("glibc", LABEL + "/2.43"),
        ("weird", LABEL + "/1.0_20260101git"),
        ("zlib-ng-compat", LABEL + "/2.3.1")]


def class_attrs(cls):
    out = {}
    for node in cls.body:
        if isinstance(node, ast.Assign):
            out[node.targets[0].id] = ast.literal_eval(node.value)
    return out


def test_render_ast_shape_and_settings():
    text = group_state.render_recipe(ENTRIES, CONARY, LABEL)
    compile(text, "group-bootstrap.recipe", "exec")
    tree = ast.parse(text)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    assert len(classes) == 1
    cls = classes[0]
    assert [b.id for b in cls.bases] == ["GroupRecipe"]
    attrs = class_attrs(cls)
    assert attrs["name"] == "group-bootstrap"
    assert attrs["version"] == group_state.group_version(ENTRIES, CONARY,
                                                         LABEL)
    # autoResolve False: with it on, the dependency closure is not checked
    # and providers are added quietly
    assert attrs["autoResolve"] is False
    assert attrs["depCheck"] is True
    assert attrs["checkPathConflicts"] is True
    assert attrs["checkOnlyByDefaultDeps"] is True
    # the default build requirements (bash, coreutils, python, ...) are not
    # in the repository: the cook would stop on them
    clears = [n for n in cls.body if isinstance(n, ast.Expr)
              and isinstance(n.value, ast.Call)
              and getattr(n.value.func, "id", "") == "clearBuildReqs"]
    assert len(clears) == 1
    setups = [n for n in cls.body if isinstance(n, ast.FunctionDef)]
    assert [f.name for f in setups] == ["setup"]
    search = [n for n in ast.walk(setups[0]) if isinstance(n, ast.Call)
              and getattr(n.func, "attr", "") == "setSearchPath"]
    assert len(search) == 1
    assert ast.literal_eval(search[0].args[0]) == LABEL


def test_render_is_deterministic_in_process_and_across_hash_seeds(tmp_path):
    m = write(tmp_path)
    outs = set()
    for seed in ("0", "1", "2"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        r = subprocess.run(
            [sys.executable, os.path.join(HERE, "group_state.py"), "render",
             m, CONARY], env=env, capture_output=True, check=True)
        outs.add(r.stdout)
    assert len(outs) == 1
    assert b"r.add('bash'" in outs.pop()


def test_render_without_a_path_conflict_exception_has_no_pathconflicts_call():
    assert "r.PathConflicts(" not in group_state.render_recipe(
        ENTRIES, CONARY, LABEL)


def test_render_emits_documented_path_conflict_exceptions(monkeypatch):
    monkeypatch.setattr(group_state, "PATH_CONFLICT_EXCEPTIONS",
                        {"/usr/lib/x\\..*": "shared by design"})
    text = group_state.render_recipe(ENTRIES, CONARY, LABEL)
    tree = ast.parse(text)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "PathConflicts"]
    assert len(calls) == 1
    kw = calls[0].keywords[0]
    assert kw.arg == "exceptions"
    assert ast.literal_eval(kw.value) == ["/usr/lib/x\\..*"]
    assert "shared by design" in text


def test_render_refuses_a_quote_in_the_label():
    with pytest.raises(ValueError):
        group_state.render_recipe(ENTRIES, CONARY, "a'b@c:d")


def test_checkpath_conflicts_is_never_switched_off():
    assert group_state.SETTINGS["checkPathConflicts"] is True
    assert group_state.SETTINGS["depCheck"] is True
    assert group_state.SETTINGS["autoResolve"] is False


# ---- plan ----------------------------------------------------------------

def test_plan_follows_the_capsule_rules():
    v = "fc45_0123456789ab"
    assert group_state.plan(v, "", LABEL) == "full"
    assert group_state.plan(v, rq("group-bootstrap:source=%s/%s-1" % (LABEL, v)),
                            LABEL) == "cook"
    assert group_state.plan(v, rq("group-bootstrap:source=%s/fc45_x-1" % LABEL),
                            LABEL) == "resync"
    assert group_state.plan(
        v, rq("group-bootstrap:source=%s/%s-1" % (LABEL, v),
              "group-bootstrap=%s/%s-1-1" % (LABEL, v)), LABEL) == "skip"


# ---- conary on the label -------------------------------------------------

def test_conary_version_from_the_label():
    text = rq("conary:source=%s/%s-1" % (LABEL, CONARY),
              "conary=%s/%s-1-1" % (LABEL, CONARY),
              "bash=%s/5.3.15-1-1" % LABEL)
    assert group_state.label_conary_versions(text, LABEL) == [CONARY]
    assert group_state.pick_conary_version([CONARY], None) == CONARY


def test_conary_missing_says_to_run_commit_conary():
    with pytest.raises(ValueError, match="commit-conary.sh"):
        group_state.pick_conary_version([], None)


def test_conary_several_uses_the_head_one_or_fails():
    two = ["2.5.9_gitaaaaaaaaaaaa", "2.5.9_gitbbbbbbbbbbbb"]
    assert group_state.pick_conary_version(two, "2.5.9_gitbbbbbbbbbbbb") == \
        "2.5.9_gitbbbbbbbbbbbb"
    with pytest.raises(ValueError, match="more than one"):
        group_state.pick_conary_version(two, "2.5.9_gitcccccccccc")
    with pytest.raises(ValueError, match="more than one"):
        group_state.pick_conary_version(two, None)


# ---- verify the cooked members -------------------------------------------

def troves(version="fc45_0123456789ab", entries=ENTRIES, conary=CONARY):
    # the shape of ``conary rq group-bootstrap=LABEL --troves``, captured
    lines = ["group-bootstrap=%s-1-1" % version]
    for name, v in group_state.members(entries, conary):
        lines.append("  %s=%s-1-1" % (name, v))
    return rq(*lines)


def test_parse_members_reads_the_indented_trove_list():
    assert group_state.parse_members(troves()) == {
        n: [v] for n, v in group_state.members(ENTRIES, CONARY)}


@pytest.mark.parametrize("line", ["garbage", "  x=/other@l:t/1-1-1",
                                  "  x=1", "  x:runtime=1-1-1",
                                  "other-group=1-1-1"])
def test_parse_members_rejects_unknown_lines(line):
    with pytest.raises(ValueError):
        group_state.parse_members(troves() + line + "\n")


def test_parse_members_needs_the_group_line():
    with pytest.raises(ValueError):
        group_state.parse_members("  a=1-1-1\n")
    with pytest.raises(ValueError):
        group_state.parse_members("")


def test_verify_accepts_the_exact_set():
    n, problems = group_state.verify(ENTRIES, CONARY, troves())
    assert (n, problems) == (len(ENTRIES) + 1, [])


def test_verify_reports_missing_extra_and_wrong_version():
    text = troves().replace("  bash=", "  bashx=")
    text = text.replace("  glibc=2.43-", "  glibc=2.44-")
    n, problems = group_state.verify(ENTRIES, CONARY, text)
    assert "missing: bash" in problems
    assert "extra: bashx" in problems
    assert any(p.startswith("version: glibc") for p in problems)


def test_verify_reports_a_duplicate_member():
    text = troves() + "  bash=5.3.15-1-2\n"
    _, problems = group_state.verify(ENTRIES, CONARY, text)
    assert any(p.startswith("duplicate: bash") for p in problems)


def test_verify_without_the_conary_member_fails():
    text = "".join(line + "\n" for line in troves().splitlines()
                   if "conary=" not in line)
    _, problems = group_state.verify(ENTRIES, CONARY, text)
    assert "missing: conary" in problems


# ---- CLI -----------------------------------------------------------------

def test_cli_render_version_plan_verify(tmp_path, capsys, monkeypatch):
    m = write(tmp_path)
    assert group_state.main(["render", m, CONARY]) == 0
    out = capsys.readouterr().out
    assert out == group_state.render_recipe(ENTRIES, CONARY, LABEL)
    assert group_state.main(["version", m, CONARY]) == 0
    v = capsys.readouterr().out.strip()
    assert v == group_state.group_version(ENTRIES, CONARY, LABEL)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert group_state.main(["plan", v, LABEL]) == 0
    assert capsys.readouterr().out.strip() == "full"
    monkeypatch.setattr("sys.stdin", io.StringIO(troves(v)))
    assert group_state.main(["verify", m, CONARY]) == 0
    assert "group-bootstrap members: 5 (4 capsules + conary)" in \
        capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(troves(v) + "  zz=x\n"))
    assert group_state.main(["verify", m, CONARY]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO(
        "conary=%s/%s-1-1\n" % (LABEL, CONARY)))
    assert group_state.main(["conary", LABEL]) == 0
    assert capsys.readouterr().out.strip().endswith(CONARY)


def test_cli_usage_error():
    assert group_state.main([]) == 2


# ---- source-built members (6.9) --------------------------------------------
# zlib-ng-compat's source build has the upstream version of the capsule, so
# the group pins the full version: otherwise commit-group would skip and keep
# the capsule.

SRC = {"zlib-ng-compat": "2.3.1-2-1"}


def test_a_source_pin_replaces_the_upstream_version_in_the_add():
    text = group_state.render_recipe(ENTRIES, CONARY, LABEL, sources=SRC)
    assert "r.add('zlib-ng-compat', 'localhost@bootstrap:fc45/2.3.1-2-1')" in text
    assert "r.add('bash', 'localhost@bootstrap:fc45/5.3.15')" in text
    assert "'localhost@bootstrap:fc45/2.3.1')" not in text


def test_the_group_version_changes_with_the_source_build_version():
    base = group_state.group_version(ENTRIES, CONARY, LABEL)
    one = group_state.group_version(ENTRIES, CONARY, LABEL, sources=SRC)
    two = group_state.group_version(ENTRIES, CONARY, LABEL,
                                    sources={"zlib-ng-compat": "2.3.1-3-1"})
    assert len({base, one, two}) == 3
    # no pins: the digest is the one it was before the source stage existed
    assert group_state.group_version(ENTRIES, CONARY, LABEL, sources={}) == base


def test_a_source_pin_for_a_name_not_in_the_manifest_is_refused():
    with pytest.raises(ValueError):
        group_state.members(ENTRIES, CONARY, sources={"nope": "1.0-2-1"})


@pytest.mark.parametrize("bad", ["2.3.1", "2.3.1-2", "a b-1-1", "2.3.1-x-1",
                                 "2.3.2-2-1"])
def test_a_bad_source_pin_is_refused(bad):
    with pytest.raises(ValueError):
        group_state.members(ENTRIES, CONARY, sources={"zlib-ng-compat": bad})


def test_verify_checks_the_full_version_of_a_source_built_member():
    ok = troves(entries=ENTRIES).replace("zlib-ng-compat=2.3.1-1-1",
                                         "zlib-ng-compat=2.3.1-2-1")
    assert group_state.verify(ENTRIES, CONARY, ok, sources=SRC)[1] == []
    # the capsule (count 1) passes the upstream check but not the source one
    assert group_state.verify(ENTRIES, CONARY, troves(), sources=SRC)[1] == [
        "version: zlib-ng-compat has ['2.3.1-1-1'], wanted 2.3.1-2-1"]
    assert group_state.verify(ENTRIES, CONARY, troves())[1] == []


def test_cli_source_option_pins_render_version_and_verify(tmp_path, capsys,
                                                         monkeypatch):
    m = write(tmp_path)
    assert group_state.main(["--source", "zlib-ng-compat=2.3.1-2-1",
                             "render", m, CONARY]) == 0
    assert "2.3.1-2-1" in capsys.readouterr().out
    assert group_state.main(["--source", "zlib-ng-compat=2.3.1-2-1",
                             "version", m, CONARY]) == 0
    v = capsys.readouterr().out.strip()
    assert v == group_state.group_version(ENTRIES, CONARY, LABEL, sources=SRC)
    monkeypatch.setattr("sys.stdin", io.StringIO(troves(v)))
    assert group_state.main(["--source", "zlib-ng-compat=2.3.1-2-1",
                             "verify", m, CONARY]) == 1
    assert group_state.main(["--source", "bad", "render", m, CONARY]) == 1
