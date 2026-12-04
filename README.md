# conary-distro

OS build files for the Conary RPM capsule boot proof on aarch64: a pinned,
dependency-complete Fedora 45 RPM set, and (in later tasks) the scripts that
turn it into Conary capsule troves and a bootable image. Generated artefacts go
in `work/`, which is gitignored.

Everything runs in the Fedora 45 container of the sibling `conary` checkout,
which mounts this repo read-write at `/distro`. Run these from the `conary`
checkout (`devenv/run` is documented in `conary/devenv/README.md`):

    # fetch the pinned set (needs the network), writes work/rpms/ and work/manifest.tsv
    devenv/run bash /distro/fetch-rpms.sh /distro/roots.txt /distro/work

    # re-fetch exactly the NEVRAs of a manifest, fail if any sha256 differs
    devenv/run bash /distro/fetch-rpms.sh --manifest /distro/work/manifest.tsv \
        /distro/roots.txt /distro/work

    # offline closure check, size of each root's tree, weak deps of some rpms
    devenv/run python3 /distro/closure.py check /distro/work/rpms --roots /distro/roots.txt --oracle
    devenv/run python3 /distro/closure.py subtrees /distro/work/rpms /distro/roots.txt
    devenv/run python3 /distro/closure.py weakdeps /distro/work/rpms systemd

    # one CapsuleRecipe per manifest line under work/recipes/<name>/
    devenv/run python3 /distro/make-capsules.py /distro/work

    # tests (offline; build tiny rpms with rpmbuild) and lint
    devenv/run sh -c 'cd /distro && python3 -m pytest -q tests'
    devenv/run python3 -m pyflakes /distro/closure.py /distro/manifest.py /distro/capsules.py /distro/make-capsules.py /distro/tests
    shellcheck -x fetch-rpms.sh        # on the host, shellcheck is not in the container

## Files

- `roots.txt`: root package names, each with a reason. No dnf.
- `fetch-rpms.sh ROOTS WORKDIR`: resolve, download, write the manifest, check.
- `fetch-rpms.sh --manifest MANIFEST ROOTS WORKDIR`: pinned re-fetch.
- `closure.py`: the offline closure checker (library and CLI, stdlib plus the
  `rpm` python module).
- `manifest.py`: write, read and verify `manifest.tsv`.
- `make-capsules.py WORKDIR`, `capsules.py`: the capsule recipe generator.
- `tests/`: pytest tests.

## Manifest

`work/manifest.tsv`: one line per rpm, tab separated, no header:
`name  epoch  version  release  arch  sha256`, sorted by name in plain codepoint
order, names unique. **Epoch is a decimal integer, `0` when the rpm has no
Epoch tag** (never empty); make-capsules.py (task 4.4) reads it this way. The rpm
file is `work/rpms/<name>-<version>-<release>.<arch>.rpm` (no epoch).

## How the closure is resolved

`dnf --installroot=/build/fetch-root --use-host-config --releasever=45
--setopt=install_weak_deps=False --setopt=destdir=<staging> install --downloadonly`.

- The installroot is recreated empty on every run and its rpmdb must list 0
  packages, so alternative providers are chosen for an empty system, not for the
  container's installed set. dnf and its cache live on the `/build` volume (the
  dnf cache would otherwise be lost with each container run).
- The container is native aarch64; the script asserts it instead of forcing an
  arch. The set holds only `aarch64` and `noarch` rpms, one rpm per name.
- Rejected, observed on this container: `dnf download --resolve --alldeps`
  downloads every provider of a capability. It produced 222 rpms including both
  `coreutils` and `coreutils-single`, and both `systemd-sysusers` and
  `systemd-standalone-sysusers`, which conflict (rpm's `ts.check()` reports
  them). `install --downloadonly` picks one provider and needs no root.
- `install_weak_deps=False` is honoured: for example systemd Recommends
  `dbus` and `systemd-resolved` and neither is in the set (the script prints
  every weak dependency of cloud-init, systemd and openssh-server that is absent).
- `dnf` also accepts `--arch` only as a single value, hence no `--arch` flag.
- Files go to `work/rpms.new`, are checked, and replace `work/rpms` only on
  success, so stale rpms never mix in. `FETCH_REFRESH=1` forces a metadata refresh.

## The closure check (closure.py)

Every requirement of every rpm (what `rpm -qp --requires` prints, including
`Requires(pre/post/...)` and rich dependencies) must be met by the set:

- A package satisfies its own requires.
- Versions are compared by rpm itself (`rpm.ds(...).Compare`): epoch, omitted
  release matching any release, an unversioned provide satisfying any range.
- File requirements match an exact path in some file list or a path-shaped
  provide; symlinks are not resolved (rpm does not).
- `rpmlib(...)` is satisfied by rpm, not by a package. The feature list comes
  from `rpm --showrc` of the container's rpm 6.1, the rpm that installs the set
  (`rpm.ds.Rpmlib()` segfaults on 6.1). `rpmlib(X) <= v` needs the feature
  version to overlap.
- `RPMSENSE_MISSINGOK` requirements are skipped as not mandatory.
- Rich dependencies: and, or, if, if-else, unless, unless-else, with, without,
  nested. `with`/`without` are evaluated per providing package.
- Declared `Conflicts` between packages of the set are also reported (rpm's
  `ts.check()` aborts on them); rich Conflicts are not evaluated.
- Set rules: one rpm per name, arch aarch64 or noarch, no dnf, dnf5, libdnf5,
  python3-libdnf5 or dnf-data, every root present (by name or virtual provide).

Failures are printed as `<requiring NEVRA>: <requirement>` and exit 1.
`--oracle` also runs rpm's own `ts.check()` over the same headers in a scratch
root and fails if the two disagree; rpm 6.1 aborts an install on any unmet
requirement, so this proves the evaluator matches the rpm that installs the set.

## Findings that later tasks depend on

- `kernel-core` hard-requires `dracut >= 027`, so dracut (and kmod, cpio, ...)
  is in the closure although it is not a root. The initramfs is still built in
  the container. rpm needs the closure complete, so it cannot be dropped.
- Kernel config (7.3.x aarch64): `virtio_blk`, `virtio_pci` and `ext4` are built
  in; `virtio_net` and `vfat` (for the ESP) are modules in `kernel-modules-core`,
  which is xz-compressed, so the initramfs builder needs xz-capable kmod.
- Networking for cloud-init and Lima: `systemd-networkd` is a root; whether it
  suffices is decided in the 4.10 boot proof.

## Capsule recipes (make-capsules.py)

`make-capsules.py WORKDIR` reads `WORKDIR/manifest.tsv` and writes, per line,
`WORKDIR/recipes/<name>/<name>.recipe`: a `CapsuleRecipe` subclass with
`name` = the rpm name, `version` = the mapped version and one
`r.addCapsule('<name>-<version>-<release>.<arch>.rpm')`. Output is
deterministic (sorted, no timestamps) and rerunnable: it overwrites its own
recipes, removes `recipes/<name>` directories whose name is no longer in the
manifest, and leaves other files in surviving directories (such as a `CONARY`
state file) alone. The whole manifest is validated first (names, versions,
collisions, rpm present with the manifest's sha256), so a failure writes and
removes nothing. Failures print `make-capsules: '<name>'-'<epoch>':'<version>'-'<release>'.'<arch>': <reason>` (each field quoted with repr, so a hostile value cannot forge the line)
and exit 1.

The recipe header comment records the NEVRA and sha256. **The rpm epoch and
release are not part of the Conary version**: Conary's own source and build
counts form the release (`1.3.1~rc1-1-1`).

### How the rpm reaches the cook

The rpm is placed **next to the recipe** as a regular file: a hard link to
`work/rpms/` (no extra disk; a copy would double the 177 MB of rpms), with a
copy fallback if linking fails (different filesystem). A local `cvc cook`
searches the recipe's directory first. Not a symlink: `cvc add` rejects
absolute symlink targets, and task 4.5 has to commit the rpm into `:source` as
a regular file. `sourceSearchDir /distro/work/rpms` in the cfg would also work
for a local cook, but is not enough for a commit. On a rerun a file with the
right sha256 is kept; anything else (wrong content, a symlink) is replaced.

### Version mapping

Taken from `conary/versions.py` (`Revision` parsing, the version field accepts
only `[A-Za-z0-9]` and `()+,.;_~`) and `conary/build/loadrecipe.py`
(`_validateRecipe` rejects `-` in `recipe.version`). **`~` is legal**
(contrary to the PRD); `~rc1` cooks and `libtommath=1.3.1~rc1` parses as a
troveSpec. rpm versions are `[A-Za-z0-9._+~^]`, so only `^` needs mapping:

| rpm version | Conary version | rule |
| --- | --- | --- |
| `2.25` | `2.25` | unchanged |
| `1.3.1~rc1` | `1.3.1~rc1` | `~` unchanged |
| `2026.2.92_v9.0.319` | same | `_` unchanged |
| `1.0+git` | same | `+` unchanged |
| `1.0^git123` | `1.0_git123` | `^` becomes `_` |
| `1-2`, empty, quotes, `\`, newline, `/`, `:`, `@`, space, `(),;$` | rejected | ValueError |

`^` -> `_` is not injective on purpose: if one package maps two versions to
one string (`1.0^a`, `1.0_a`) the generator fails naming both. `(),;` are legal
to Conary but are troveSpec and shell hazards, so they are rejected. Conary
orders versions by timestamp, not by string, so rpm's `~` and `^` ordering is
not reproduced. The real manifest has one `~` and one `_`, no `^`.

### Name mapping

The Conary name is the rpm name unchanged, or the line is rejected: first
character an ASCII letter or digit (a leading `_` is rejected, a leading digit
such as `389-ds-base` is fine), the rest `[A-Za-z0-9._+-]`, and no `info-`,
`group-` or `fileset-` prefix (Conary reserves them). `libstdc++`,
`libcom_err` and `python3-rpm` pass. No name mapping means no name collisions.
The recipe class is `Rpm_` plus the name with every non-alphanumeric character
escaped as `_%02x` (`libstdc++` -> `Rpm_libstdc_2b_2b`), injective and always a
valid identifier. All values reach recipe source through `repr()`.
