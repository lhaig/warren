# Warren build notes

How each stage of the Warren build works, and why. Start with the
[README](../README.md).

The build takes a pinned, dependency-complete Fedora 45 RPM set for aarch64 and
turns it into Conary capsule troves and a bootable image. Generated artefacts go
in `work/`, which is gitignored.

**Repository names.** `repository.conf` holds the two repository hosts.
`repo.warrenlinux.org` is for packages built from `recipes/`; `localhost` is for
the Fedora capsules and `group-bootstrap`, and is not published. The scripts
source the file and the Python modules read it through `repository.py`. Recipes
stand alone in the repository, so they spell the host out;
`tests/test_repository_conf.py` compares them with the file. Until 2026-12-26
the packages from `recipes/` were on `localhost@warren:*`. Versions and results
with that name in these notes are from those builds, and the builds are repeated
under the new name.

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

    # commit and cook every capsule into the local repository
    devenv/run bash /distro/commit-capsules.sh /distro/work

    # dependency proof: an rpm requirement is a Conary dependency (needs root for rpm's chroot)
    devenv/run --root bash /distro/dep-proof.sh /distro/work

    # tests (offline; build tiny rpms with rpmbuild) and lint
    devenv/run sh -c 'cd /distro && python3 -m pytest -q tests'
    devenv/run python3 -m pyflakes /distro/closure.py /distro/manifest.py /distro/capsules.py /distro/make-capsules.py /distro/capsule_state.py /distro/depproof.py /distro/conary_state.py /distro/group_state.py /distro/resolve_deps.py /distro/tests
    shellcheck -x run-proof.sh fetch-rpms.sh commit-capsules.sh commit-conary.sh commit-group.sh check-conary.sh dep-proof.sh lib/repo.sh        # on the host, shellcheck is not in the container

## Files

- `roots.txt`: root package names, each with a reason. No dnf.
- `fetch-rpms.sh ROOTS WORKDIR`: resolve, download, write the manifest, check.
- `fetch-rpms.sh --manifest MANIFEST ROOTS WORKDIR`: pinned re-fetch.
- `closure.py`: the offline closure checker (library and CLI, stdlib plus the
  `rpm` python module).
- `manifest.py`: write, read and verify `manifest.tsv`.
- `make-capsules.py WORKDIR`, `capsules.py`: the capsule recipe generator.
- `commit-capsules.sh WORKDIR`, `lib/repo.sh`, `capsule_state.py`: the repository stage (below).
- `dep-proof.sh WORKDIR`, `depproof.py`: the dependency proof (below).
- `commit-conary.sh WORKDIR`, `check-conary.sh`, `conary_state.py`, `resolve_deps.py`, `recipes/conary/conary.recipe`: conary as a source-built trove (below).
- `commit-group.sh WORKDIR`, `group_state.py`: the generated `group-bootstrap` group (below).
- `boot-vm.sh qemu|lima IMAGE`, `boot_check.py`: boot the image and check the selftest line, on the macOS host (below).
- `live-updates.sh [IMAGE]`, `lib/live-updates-guest.sh`, `lib/lima-vm.sh`: the tag handlers on a running systemd, in a throwaway Lima VM (below).
- `repo-vm.sh up|status|deploy|down|destroy`, `lib/repo-vm-guest.sh`: the hosted Conary repository in a Lima VM, on the macOS host (below).
- `build-source.sh WORKDIR`, `commit-source.sh`, `lib/rmake.sh`, `source_state.py`, `source-built.txt`: the `source` stage, zlib-ng-compat built from source by rMake (below).
- `commit-devel.sh WORKDIR`, `devel/manifest-devel.tsv`: the toolchain, cmake and library capsules on `localhost@bootstrap:fc45-devel` (below).
- `run-proof.sh`: the whole proof in one command, on the macOS host (below).
- `compare_stages.py ROOT_A ROOT_B`: compare two installed roots of one package (below, "Self-hosting proof").
- `tests/`: pytest tests (`-m "not slow"` skips the ones that start a server).

## Manifest

`work/manifest.tsv`: one line per rpm, tab separated, no header:
`name  epoch  version  release  arch  sha256`, sorted by name in plain codepoint
order, names unique. **Epoch is a decimal integer, `0` when the rpm has no
Epoch tag** (never empty); make-capsules.py reads it this way. The rpm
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

## Findings that later stages depend on

- `kernel-core` hard-requires `dracut >= 027`, so dracut (and kmod, cpio, ...)
  is in the closure although it is not a root. The initramfs is still built in
  the container. rpm needs the closure complete, so it cannot be dropped.
- Kernel config (7.3.x aarch64): `virtio_blk`, `virtio_pci` and `ext4` are built
  in; `virtio_net` and `vfat` (for the ESP) are modules in `kernel-modules-core`,
  which is xz-compressed, so the initramfs builder needs xz-capable kmod.
- Networking for cloud-init and Lima: `systemd-networkd` is a root; the boot
  proof below shows that it suffices.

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
absolute symlink targets, and commit-capsules.sh has to commit the rpm into `:source` as
a regular file. `sourceSearchDir /distro/work/rpms` in the cfg would also work
for a local cook, but is not enough for a commit. On a rerun a file with the
right sha256 is kept; anything else (wrong content, a symlink) is replaced.

### Version mapping

Taken from `conary/versions.py` (`Revision` parsing, the version field accepts
only `[A-Za-z0-9]` and `()+,.;_~`) and `conary/build/loadrecipe.py`
(`_validateRecipe` rejects `-` in `recipe.version`). **`~` is legal**; `~rc1` cooks and `libtommath=1.3.1~rc1` parses as a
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

## The bootstrap repository (commit-capsules.sh)

`devenv/run bash /distro/commit-capsules.sh /distro/work` commits every recipe
of `work/recipes` as a `:source` trove and cooks it into a standalone-server
SQLite repository on the `/build` volume, label `localhost@bootstrap:fc45`,
flavour `is: aarch64`. Order is manifest order; the first failure stops the
run with `FAILED <name>, log <path>` and a non-zero exit. The server binds
`127.0.0.1` only and is stopped on exit, INT and TERM.

### Layout (everything under `BOOT`, default `/build/bootstrap`)

| path | content |
| --- | --- |
| `repo/sqldb`, `repo/contents` | the repository (SQLite and content store) |
| `serverrc`, `conaryrc` (mode 600) | generated config; `home/.conaryrc` links to `conaryrc` |
| `etc/{arch,use,components,site}` | copies of `/src/config/...` without the Makefile |
| `etc/password`, `etc/user-added` | the repository user's generated password, and its marker |
| `logs/<name>.log` | output of the last attempt for each capsule; `logs/timings.tsv`, `logs/server.log` |
| `checkouts/<name>` | scratch checkout, recreated per attempt and removed on success |
| `rq.txt`, `plan.tsv` | the batch query and the per-capsule decision of the current run |
| `server.pid` | the running server |

No Conary state (`CONARY` files) is written under `/distro/work`: a checkout is
a copy in `checkouts/` (a hard link cannot cross filesystems), so
**resetting the repository is `devenv/run rm -rf /build/bootstrap`**.

### Config

`lib/repo.sh` also has a hosted mode (`REPO_MODE=hosted`, `REPO_URL`,
`REPO_CA`, `REPO_PWFILE`; see "Hosted repository mode"). It renders `conaryrc` and `serverrc` from `BOOT`, `REPO_PORT`
(default `17710`), `REPO_LABEL`, `REPO_ARCH`, `SRC` (`/src`) and `POLICY`
(`$CONARY_POLICY_PATH` or `/policy`). `conaryrc` holds: `root`
`$BOOT/buildroot`, `buildLabel`/`installLabelPath` the label, `buildFlavor is:
aarch64`, `policyDirs`, `enforceManagedPolicy False`, `defaultMacros
/src/config/macros`, `archDirs`/`useDirs`/`componentDirs`/`siteConfigPath` the
copies above, `name`/`contact`, `user` and `repositoryMap
localhost http://127.0.0.1:$REPO_PORT/conary/`, and `tmpDir`/`buildPath`/
`lookaside` on `/build`. `cvc cook` is always run with `--unknown-flags`
(the arch-only `buildFlavor` leaves flags unset). The port is fixed so that
`repositoryMap` is stable across tasks; a busy port makes `repo_start` fail
with a message, set `REPO_PORT` to change it. A server left by a crashed run
is recognised through `server.pid` and replaced; anything else on the port is
an error.

### Reuse by the later stages

    . /distro/lib/repo.sh     # no side effects, no set -e, no traps
    repo_init                 # idempotent: layout, config, user
    trap repo_stop EXIT       # also INT and TERM
    repo_start                # refuses a busy port, waits until it answers
    repo_cvc cook ...         # cvc with the generated config
    repo_conary update ...    # conary with the generated config

### Resume

One `conary rq --labels` batch up front, then `capsule_state.py plan` decides
per capsule, comparing the manifest's mapped Conary version with the troves:

| state on the label | action |
| --- | --- |
| binary `name=version` exists | skip |
| `name:source` at that version, no such binary | cook only (killed between commit and cook; `newpkg` would refuse an existing source) |
| `name:source` at another version | check out, replace the files, commit, cook (manifest version bump) |
| neither | `newpkg`, `add`, `commit`, cook |

The commit is atomic on the server, so killing the script at any point leaves
one of these four states. A second run with everything present only does the
batch query and the check below.

Resume keys on `name=version` only. A recipe that changes at the same version
(for example a new policy exception from capsules.py) is skipped and never
recommitted; reset the repository (`rm -rf /build/bootstrap`) after such a
change.

### The check

After the loop `capsule_state.py verify` parses `conary rq --labels` again
and requires the capsule names (`:source` and components ignored) to equal the
manifest's names, once each at the manifest's version; it prints
`capsule troves on <label>: N, manifest lines: N`. Otherwise the script fails.

## Dependency proof (dep-proof.sh)

`devenv/run --root bash /distro/dep-proof.sh /distro/work` picks (depproof.py)
a noarch capsule A whose rpm requires exactly one other package B of the set,
neither with scriptlets (an empty root has no `/bin/sh`), and runs, against an
empty scratch root `$BOOT/depproof-root`: `conary update A` (must fail naming
the requirement), then `update A --resolve` and `update A B` (reported, not
asserted). Output goes to `logs/dep-proof.log`.

Captured run (A = `fedora-release`, B = `fedora-release-common`), step 1:

    conary update fedora-release --root /build/bootstrap/depproof-root
    8 additional troves are needed:
        fedora-release-common:rpm=45-1-1 is required by:
           fedora-release:rpm=45-1-1
        ... (fedora-repos, fedora-gpg-keys, filesystem, setup, ... transitively)
    exit status 1

Step 2 (`--resolve`) and step 3 (`update A B`) resolve the closure; the rpm
install then stops with `package ... does not verify: Header OpenPGP V4
RSA/SHA256 signature, key ID 655a4b02f577861e: NOKEY` (rpm checks the
Fedora signature during `ts.run`, no key is imported in the empty root);
the install stage below handles this. Conary's own failure report then ends in `Error in
sys.excepthook ... TypeError: a bytes-like object is required, not 'str'`
(`util.excepthook` -> `formatTrace` -> `BoundedStringIO`), which hides the
traceback.

## Conary as a source-built trove (commit-conary.sh, check-conary.sh)

    devenv/run bash /distro/commit-conary.sh /distro/work
    devenv/run bash /distro/check-conary.sh

`commit-conary.sh` cooks conary itself, from the committed `HEAD` of the
conary checkout (`/src`), onto the label next to the capsules.

- **Version**: `<Makefile VERSION>_git<12 hex digits of HEAD>`, for example
  `2.5.9_gite610af0b3d4e` (`conary_state.py version`, validated with the
  capsules' Conary version rules). The same commit always gives the same
  version, every new commit a new one. A dirty `/src` prints a warning:
  uncommitted changes are not in the archive, so commit a conary fix before
  running the stage.
- **Tarball**: `work/conary/conary-<version>.tar.gz`, from `git archive
  --prefix=conary-<version>/ HEAD | gzip -n` (byte-identical for a commit).
  `work/conary/conary.recipe` is `recipes/conary/conary.recipe` with
  `@VERSION@` and `@CHANGESET@` filled in; the tracked recipe holds no hash.
  Both are committed as `conary:source` (copies, as for the capsules) and
  cooked; log `$BOOT/logs/conary.log`.
- **Resume**: the same plan as the capsules (`conary_state.py plan`, which
  reuses `capsule_state`). The binary exists: prints `skip`, exits 0. Another
  commit: `resync` (check out, replace the files, commit, cook). Resume keys
  on the version only: a changed recipe at the same commit is skipped, so
  commit a Conary change or reset the repository.
- **Capsule check**: `capsule_state.py verify` accepts the non-capsule troves
  of `capsule_state.NON_CAPSULE` (conary and group-bootstrap) and does not
  count them, so a rerun of `commit-capsules.sh` still ends with 220
  capsules.

### The recipe

`CPackageRecipe`, `clearBuildReqs()`: the capsule set is runtime rpms only
(no gcc, make, python3-devel, openssl-devel, zlib-devel), so the build uses
the container's toolchain and python3 (Fedora 45, the same python3 and
libraries as the capsules, hence the same sonames; the cook warns with
`EnforceSonameBuildRequirements`, no error). Build and install:
`make PYTHON=/usr/bin/python3 CHANGESET=<hash> NO_KID=1 lib=%(lib)s`
(`CHANGESET` explicit because a tarball has no `.git`; `NO_KID` because
`kidc` is not available; `lib=%(lib)s` is `lib64` on aarch64). The Makefile
installs the whole package, `.py` and `.so`, into one directory,
`/usr/lib64/python3.15/site-packages/conary` (Fedora's sitearch, which is where
the python3 capsules put theirs; `check-conary.sh` asserts that
`python3-libs:rpm` owns that directory). Also installed: `/usr/bin/conary`,
`cvc`, `conary-debug`, `ccs2tar`, `dbsh` (not `rpm2cpio`: the recipe removes it, the rpm capsule owns `/usr/bin/rpm2cpio`), `/etc/conary` (config,
macros, arch/use/components/site, keyrings as initial contents),
`/usr/libexec/conary/perlreqs.pl`, `/usr/lib64/conary/filename_wrapper.so`,
`/usr/share/conary`, man pages, docs. Components `:python :runtime :config
:data :lib :doc :supdoc`.

### Dependencies

The capsules provide `file:`, `soname:` and `python:` dependencies for their
own files (conary's capsule policy computes them), so the automatic
requirements of the cooked trove resolve against the capsules with no manual
trove requirements: `glibc`, `openssl-libs`, `zlib-ng-compat`,
`elfutils-libelf`, `bash`, `python3`, `python3-libs`, `python3-rpm`,
`python3-pycryptodomex`. `abi:` and `rpmlib:` are ignored by the client
(`conarycfg.ignoreDependencies`) and not checked. Three automatic
requirements have no provider and are dropped in the recipe
(`conary_state.DROPPED`, with the reason; the check lists each with its
provider or `none`): `file: /usr/bin/perl` (`perlreqs.pl`, used only when
cooking perl packages), `python: psycopg2` and `python: webob` (the optional
repository server). `check-conary.sh` resolves every remaining requirement
(`resolve_deps.py`: one `resolveDependencies` query, the one behind
`conary rq --what-provides`) and prints `requirement -> provider`; any
`UNRESOLVED` line fails it.

`lib/repo.sh` needed two fixes for this stage: it did not copy
`config/components/{base,invariant}` (so every file landed in `:runtime`), and
`repo_cvc` now puts `/usr/bin` before `/usr/sbin` in `PATH` (the container
lists `/usr/sbin` first, it is a symlink to `bin`, and the python dependency
policy takes the interpreter path from `PATH`, which gave an unprovided
`file: /usr/sbin/python3`).

### Smoke

`check-conary.sh` ends by making a changeset of the trove, unpacking it with
`ccs2tar` into `$BOOT/smoke`, and running, from a directory without a conary
package, with an empty environment except
`PYTHONPATH=$BOOT/smoke/usr/lib64/python3.15/site-packages`:
`python3 $BOOT/smoke/usr/bin/conary --version`, and the `__file__` of
`conary` and `conary.lib.ext.streams`, which must be under the scratch tree.

## The group (commit-group.sh, group_state.py)

    devenv/run bash /distro/commit-group.sh /distro/work

Generates, commits and cooks `group-bootstrap` on the label: one `r.add` per
manifest line (220) plus `conary`.

- **Generated, not tracked.** The recipe is written to
  `work/group-bootstrap/group-bootstrap.recipe` (`group_state.py render`, a
  deterministic function of `work/manifest.tsv`, conary's version and the
  label). The manifest it comes from is untracked, generated
  artefacts go in the ignored `work/`, and `lib/repo.sh` never writes tracked files under `/distro`, so
  the file is generated into `work/` like the capsule recipes. The generator
  and its tests are the tracked part.
- **Members, pinned.** `r.add('NAME', 'LABEL/UPSTREAM-VERSION')`: the version
  the capsule has on the label (the manifest version mapped by
  `capsules.conary_version`), not the full version, so a resync (source count
  bumped) still matches. `conary` is pinned to the conary on the label; the
  stage reads it from the label (`group_state.py conary`) and fails with "run
  commit-conary.sh first" if there is none. It is not derived from the
  checkout's `HEAD`, which can be ahead of the cooked conary (prds-only
  commits); the stage warns when they differ. Several conaries on the label:
  the `HEAD` one if it is cooked, otherwise an error.
- **Version.** `fc45_<12 hex>`: SHA-256 of the recipe text with a placeholder
  version, so members, settings, exceptions and the generator output are all
  covered, and the digest is over sorted members (Python 3 hash order is
  random). Same content: same version, the stage prints `skip` (and still
  verifies the members). Any change: `resync` (check out, replace the recipe,
  commit, cook). A fresh repository does `newpkg`, commit, cook. A stop
  between commit and cook resumes with the cook (`plan`: skip, cook, resync,
  full, as for the capsules).
- **Settings, and why.** `GroupRecipe` is an image group, so its `autoResolve`
  defaults to on, and an autoResolve group runs `resolveGroupDependencies`
  (quietly adding providers from the label) and skips the closure check. The
  recipe therefore sets the class attributes `autoResolve = False`,
  `depCheck = True`, `checkPathConflicts = True`,
  `checkOnlyByDefaultDeps = True` (every member is byDefault) and
  `clearBuildReqs()` (the default build requirements bash, coreutils, python
  ... are not in the repository). The cook log must say `Checking for
  dependency closure...`, never `Resolving dependencies...` (a test asserts
  it). The check ignores the `abi` and `rpmlib` classes only, like the
  client. `checkPathConflicts` is never switched off; a path exception would
  be `PATH_CONFLICT_EXCEPTIONS` in `group_state.py` (path regexp -> reason,
  rendered as `r.PathConflicts(exceptions=...)` with the reason as a
  comment); there is none. The later `conary update` checks conflicts itself,
  so an exception here would not weaken that check, but there should be none.
- **Verify.** After the cook,
  `conary rq group-bootstrap=localhost@bootstrap:fc45 --troves` lists the
  group and its members (`name=version-source-build`, two-space indent, no
  components); `group_state.py verify` requires exactly the manifest names
  plus conary at the pinned versions and prints
  `group-bootstrap members: 221 (220 capsules + conary)`. Warnings in the
  cook log are counted per class (`capsule_state.py warnings`).
- **NON_CAPSULE.** `capsule_state.NON_CAPSULE` is `{conary, group-bootstrap}`:
  `commit-capsules.sh`'s verify does not count or report them.
- Log: `$BOOT/logs/group.log`. Tests: `tests/test_group_state.py` (generator,
  AST shape, digest, plan, verify) and `tests/test_commit_group.py` (slow:
  tiny capsules, cook, skip, resync, an unresolved dependency fails the cook).

### Result on the first 220 capsules

The cook stops at the dependency check: `Group group-bootstrap has unresolved
dependencies` for 12 troves, 26 requirements (14 `rpm:`, 7 `python:`, 4
`soname:`, 1 `file:`). The stage exits 1 and commits no group binary. A one-off diagnostic cook of the same recipe with
`depCheck = False`, to a local changeset only (nothing committed), reaches the
path-conflict check and finds one conflicting set: `/usr/bin/rpm2cpio`, in
`conary:runtime` and `rpm:rpm`.

## Installing the group into a root (install-root.sh, root_checks.py)

```
devenv/run --root bash /distro/install-root.sh /distro/work          # empty or new /build/root
devenv/run --root bash /distro/install-root.sh /distro/work --force  # recreate it first
```

Needs the repository from `commit-capsules.sh`, `commit-conary.sh` and
`commit-group.sh`, and root (file ownership, `chroot` for the scriptlets, device
nodes). It runs `conary update group-bootstrap=localhost@bootstrap:fc45 --root
/build/root` with dependency checking on: no `--no-deps`, no `--resolve` (the
group is closed, and a request for `--resolve` would be a bug). One run
installs the group and its 221 members (222 troves); rpm's scriptlets run in the chroot.

**Guard.** `lib/root_guard.sh` (`root_prepare`) decides what may be removed.
`ROOT` (default `/build/root`; the `ROOT` variable is for the tests only) must
be an absolute, normalised path with at least two components, must not be a
symlink or reach its location through one, and must be absent, empty or (with
`--force`) is removed with `rm -rf -- "$ROOT"` and recreated. Nothing else is
ever removed. To reset by hand: `devenv/run --root bash /distro/install-root.sh
/distro/work --force`, or `rm -rf /build/root` from a `--root` shell.

**Checks** (`root_checks.py`; all five run and print, the exit status is 1 if
any failed; logs in `$BOOT/logs/install-root*.log`, the raw `conary verify`
output in `ir-verify.txt`/`ir-verify.err`):

1. `conary query --root` lists manifest lines + 2 troves (220 capsules, conary,
   group-bootstrap = 222).
2. `rpm --root -qa` NEVRAs (`%{EPOCHNUM}`, 0 for no epoch, like the manifest)
   equal the manifest's exactly; missing and extra ones are listed.
3. `conary verify --all --root`: every difference is explained or the stage
   fails (below).
4. `/etc/passwd` and `/etc/group` (parsed, not grepped) hold root, sshd, at
   least one `systemd-*` user, and the groups of the same names.
5. `chroot /build/root conary --version` prints 2.5.9... (the conary of the
   group, run with the root's `/usr/bin/python3`) and `chroot ... conary query`
   lists 222 troves.

**Accepted verify differences.** `conary verify` reports the files that rpm
owns but did not install, and files the scriptlets rewrote.

- *rpm %ghost files* (about 25,260 of the 25,267 differences: the 23,000
  man-page and locale directories of `filesystem`, the kernel's `/boot` files
  and dtbs, `/etc/machine-id`, `ld.so.cache`, the ca-certificates output, the
  alternatives symlinks, `rpmdb.sqlite`, `modules.*`, ...). The set of ghost
  paths is read from the installed rpmdb (`FILEFLAGS` `g`), so no glob is
  involved: a path is accepted only if rpm lists it as `%ghost`, whether it is
  missing (`Del`) or changed (`Mod`).
- `/etc/passwd`, `/etc/group`, `/etc/shadow`, `/etc/gshadow` (`Mod`): setup's
  config files, extended by the sysusers/useradd scriptlets.
- `/usr/lib64/gconv/gconv-modules.cache` (`Mod`): shipped empty by glibc, which
  regenerates it with `iconvconfig`.
- `/var/lib/dhcpcd` (`Mod`): verify reads the owner group of a file with the
  host's group database (`files.FileFromFilesystem` is not given the root), so
  the root's group `dhcpcd` (gid 995) shows as `+995`. The directory is right.

The table is `root_checks.ACCEPTED`; each entry has a reason and was added only
after the difference was seen. A new difference fails check 3.

**Notes.** rpm 6 verifies package signatures against the keyring of the target
root, which is empty; `rpmcapsule.doApply` takes the keys from the host's rpmdb
(the verification level is unchanged), so a host without the Fedora keys cannot
install these capsules. The host's `%_install_langs` and `%_excludedocs` are
overridden during the transaction: the Fedora container image sets
`%_install_langs en_US`, which dropped about 29,000 man and locale files that
the trove records.

Result: install 16 s, root 664 MB (`du -sxh /build/root`).
Tests: `tests/test_root_checks.py`, `tests/test_install_root_sh.py`.

## The disk image (make-image.sh, image_plan.py)

`make-image.sh` turns the installed root into a raw
GPT disk image that boots with systemd-boot on aarch64 UEFI. It needs root and
uses no loop devices and no mounts:

    devenv/run --root bash /distro/make-image.sh [ROOT [IMAGE [SIZE]]] </dev/null

Defaults: `ROOT=/build/root`, `IMAGE=/build/image.raw`, `SIZE=6G` (`<n>M` or
`<n>G`; it must hold 513 MiB + the root + 25% + 256 MiB). The image is copied
to `work/image.raw` (and the identifiers to `work/image.env`, which
`boot-vm.sh` reads) owned by the owner of `/build`, so uid 501 can replace it. The script
is rerunnable: `/build/image-work` is reset each time (`lib/root_guard.sh`,
nothing else is removed) and staging is deleted on exit (`KEEP_STAGING=1` keeps
it). Build on `/build` only, never on the case-insensitive `/src` or `/distro`.

**ROOT is never modified.** The
root is copied (`cp -a`: hardlinks, xattrs, owners, file capabilities) to
`/build/image-work/staging` and the image-specific files are written there, so
`/build/root` stays the verified product of `conary update`. Proof
printed by check 9: a manifest of every path with size, mode, owner, type and
link target (no atime or mtime) taken before and after is identical, and the
file capabilities are the same in ROOT and staging.

**Layout** (`sfdisk`, GPT, all offsets MiB aligned; `sfdisk --dump` is printed):

| partition | start | size | type GUID | content |
|---|---|---|---|---|
| 1 | 1 MiB | 512 MiB | `C12A7328-F81F-11D2-BA4B-00A0C93EC93B` (ESP) | vfat (FAT32), mounted at `/boot` |
| 2 | 513 MiB | rest, to the last whole MiB | `B921B045-1DF0-41C3-AF44-4C6F280D3FAE` (Linux root, aarch64) | ext4, `/` |

The UUIDs (ext4 UUID, vfat volume id, both PARTUUIDs) are generated up front
and passed to `mkfs.ext4 -U`, `mkfs.vfat -i` and `sfdisk`; they are in
`image.env`. The partition geometry is read back from `sfdisk --json` and never
computed by hand. The ext4 filesystem is built into a separate `root.img`
(`mkfs.ext4 -d staging`), the ESP into `esp.img` (`mkfs.vfat`, `mmd`, `mcopy`),
and both are `dd`ed into the image at the partition offsets
(`conv=notrunc,sparse`).

**ESP**: `/EFI/BOOT/BOOTAA64.EFI` (the root's `systemd-bootaa64.efi`),
`/vmlinuz` (the kernel's EFI zboot image from `/lib/modules/<kver>/vmlinuz`;
the rpm's `/boot` files are `%ghost` and `/boot` is empty), `/initramfs.img`,
`/loader/loader.conf` (`default conary-bootstrap.conf`, `timeout 0`) and
`/loader/entries/conary-bootstrap.conf`:
`options root=PARTUUID=<partition 2> rootfstype=ext4 rw console=hvc0 console=ttyAMA0 selinux=0 systemd.firstboot=off`
(`hvc0` first, see "Booting the image").
`systemd.firstboot=off` is needed: systemd-firstboot would prompt for locale,
timezone and root password on the serial console on the first boot (empty
machine-id, root `!unprovisioned`) and wait for input. The kernel version is
the one directory of `/lib/modules` that holds `vmlinuz`; none or several is an
error.

**Staging changes**: real `/dev/null`, `zero`, `urandom` nodes (see the finding
below); empty `/etc/machine-id` (the id baked at install time must not be shared
by every VM; systemd makes one at boot); `/etc/fstab` (`UUID=<ext4> / ext4
defaults 0 1`, `UUID=XXXX-XXXX /boot vfat umask=0077,nofail 0 0`: passno 0
because `fsck.vfat` is not in the image, `nofail` so a damaged ESP cannot stop
the boot); `/etc/cloud/cloud.cfg.d/90-datasource.cfg` with
`datasource_list: [ NoCloud, None ]`.

**Initramfs**: built by the root's own dracut (111-5.fc45) in a chroot of
staging: `dracut --no-hostonly --kver <kver> --add-drivers "virtio_net vfat" -f`
(44 MiB). `/proc` and `/sys` cannot be mounted in the container, so dracut
prints "/proc/ is not mounted" and only the systemd-modules-load module loses
its `modules-load.d` scan (process substitution needs `/proc/self/fd`); nothing
is needed from it to boot. The container's dracut with `--sysroot` was tried
and fails (its zstd binary does not match its library: "incorrect library
version"), so `lsinitrd` is also run inside the chroot. `virtio_blk`,
`virtio_pci` and `ext4` are built into the kernel (`modules.builtin`, checked);
`virtio_net` and `vfat`/`fat` are in the initramfs as `.ko.xz`. `isofs` (for a
cidata ISO) is in the root's kernel-modules-core. dracut's output and tmp
files are moved out of staging before `mkfs.ext4`.

**Checks** (all printed, exit 1 if any fails; `/build/image-work/checks.log`):
1. `sfdisk --dump` and `image_plan.py check-table`: label gpt, both type GUIDs,
   both PARTUUIDs, 512 MiB ESP, root to the end;
2. `fsck.ext4 -fn` on the root filesystem;
3. ext4 UUID and vfat volume id as generated; `mdir` of the ESP holds all five files;
4. the loader entry read back with `mtype`: `root=PARTUUID` equals partition 2
   of the image, `console=hvc0` before `console=ttyAMA0`, `selinux=0`;
5. fstab, `90-datasource.cfg`, `/etc/machine-id` and `/dev/null` read from the
   built `root.img` with `debugfs` (not from staging);
6. `lsinitrd` summary and the built-in drivers;
7. no credentials: no `ssh_host_*` in `/etc/ssh` of the built filesystem, no
   `authorized_keys`, `id_*`, `/root/.ssh`, `/var/lib/cloud/instance*`, no
   `PRIVATE KEY` in `/etc`, `/root`, `/home`, root's shadow field starts with `!` or `*`;
8. the two partitions inside `image.raw` are byte-identical to `esp.img` and
   `root.img` (`cmp`), and `fsck.ext4 -fn image.raw?offset=` is clean;
9. ROOT unchanged (above);
10. the selftest unit, its script, `99-dhcp.network` and `91-network.cfg`
   read back from `root.img` equal what `image_plan.py` renders, the script is
   0755, the wants link points at the unit, the Description does not contain
   the result prefix, the script holds the prefix once, and
   `systemd-networkd.service` is enabled.

**Access and security decisions.** No root password: root stays locked
(`root:!unprovisioned:`); no autologin; no ssh host keys baked in (sshd's
keygen units create them at first boot, seen in the exploratory boot); no
authorized keys or users from the build host. Lima gets its user and key from
cloud-init NoCloud (cidata disk). For QEMU debugging the only opt-in is
`DEBUG_SHELL=1`, which adds `systemd.debug_shell=ttyAMA0` to the loader entry
(a root shell on the serial console, no authentication): never for an image
that is shipped or shared. The serial getty's login prompt is still there but
no account can log in without cloud-init or the debug shell.

**Finding about the install root.** `/build/root/dev/null` is a 16-byte
regular file, not a device (conary laid down the rpm payload entry). Inside a
chroot, `>/dev/null` then truncates a plain file. The image's staging tree gets
real nodes; `/build/root` itself is left alone. Someone should decide whether
Conary's capsule install should create the node.

**Result** (6 GiB image): about 14 s wall time; image 6.0 GiB apparent,
714 MiB allocated on `/build`, 820 MiB in the container's view of
`work/image.raw` (the copy across the macOS bind mount is `cp --sparse=always`;
on the host `du` reports 4.5 GiB allocated, the mount does not keep it sparse).
Exploratory boot (qemu 11 `-M virt -accel hvf -cpu host`, edk2 code fd,
`-snapshot`): firmware, systemd-boot, kernel, initramfs, root, `/boot` mount
and the serial login prompt were reached in about 6 s; `systemd-logind` failed
to start repeatedly and cloud-init warned that it could not restart networkd or
set the hostname (both fixed, see "Booting the image").
Tests: `tests/test_image_plan.py` (pure parts), `tests/test_make_image_sh.py`
(argument and guard checks).

## Booting the image (boot-vm.sh, boot_check.py)

Both runners run on the macOS host (bash 3.2 compatible,
`#!/usr/bin/env bash`; python3 stdlib for `boot_check.py`), not in the container.
Each boots an APFS clone (`cp -c`, instant) of the image, never the image, and
removes the clone on every exit path.

    ./boot-vm.sh qemu work/image.raw     # QEMU/HVF, powers itself off
    ./boot-vm.sh lima work/image.raw     # Lima vz instance, stays up, then is deleted

The expected trove count is N+2: the lines of `work/manifest.tsv` (N RPM
capsules) plus the `conary` trove and `group-bootstrap`. It is never hard-coded
(`EXPECTED=<n>` overrides it for demonstrations only). Exit codes: 0 ok; 1 FAIL
line, count mismatch, duplicate line, qemu exited without a line, no poweroff,
`limactl start` failed; 2 usage; 124 timeout (`TIMEOUT`, default 300 s).
Other variables: `WORK`, `POLL`, `SHUTDOWN_WAIT`, `KILL_GRACE`, `QEMU`,
`QEMU_SHARE`, `EDK2_CODE`, `EDK2_VARS`, `LIMACTL`, `LIMA_HOME`, `LIMA_MODE` (`full` default, or
`plain`).

**The selftest.** `make-image.sh` writes, into staging only (not an RPM, and
`/build/root` stays unchanged), `/usr/lib/systemd/system/bootstrap-selftest.service`
(oneshot, `RemainAfterExit=yes`, `After=multi-user.target cloud-final.service`,
`WantedBy=multi-user.target` through a wants link in `/etc/systemd/system`),
and `/usr/libexec/bootstrap-selftest`. The script prints to `/dev/console` and
to stdout (the journal; the unit has `StandardOutput=journal`, so nothing
reaches the console twice) two lines:

    bootstrap-selftest: failed units: none          (or a,b from systemctl --failed)
    BOOTSTRAP-SELFTEST OK troves=<count>            (count of non-empty `conary query` lines)
    BOOTSTRAP-SELFTEST FAIL <reason>                (conary query failed, or listed nothing)

The unit's Description ("Boot check of the conary bootstrap image") does not
contain the prefix, because systemd echoes Descriptions on the console in its
"Starting ..." and "Finished ..." lines. The unit never calls
`systemctl is-system-running --wait` and has no `Before=`/`Requires=`: it is
part of the boot transaction and would deadlock itself.

**Console.** The loader entry is `console=hvc0 console=ttyAMA0`. `/dev/console`
is the last console that registers: ttyAMA0 under QEMU `virt` (no hvc0 there),
hvc0 under Lima's vz (no PL011 there), and Lima's `serialv.log` is the hvc0
stream. With `console=ttyAMA0` alone the line would never reach Lima's log.

**Poweroff discriminator.** The unit has `ImportCredential=bootstrap.selftest.*`.
The QEMU runner passes `-smbios type=11,value=io.systemd.credential:bootstrap.selftest.poweroff=1`;
systemd imports SMBIOS type 11 strings as system credentials (the console shows
"Received regular credentials: bootstrap.selftest.poweroff"). After printing the
line the script runs `systemctl poweroff --no-block` if
`$CREDENTIALS_DIRECTORY/bootstrap.selftest.poweroff` or
`/run/credentials/@system/bootstrap.selftest.poweroff` exists. vz offers no
SMBIOS OEM strings, so Lima never powers off. Only the presence is tested; the
value is never read, so the credential can trigger a poweroff and nothing
else. A later QEMU run that attaches a cidata seed still powers off, unlike
a "no cidata device" rule.

**qemu runner.** `qemu-system-aarch64 -M virt -accel hvf -cpu host -m 2G`, edk2
code (read only) and a per-run copy of `edk2-aarch64-vars.fd` (`edk2-arm-vars.fd`
before qemu 11.2) as pflash, the clone as
a virtio disk, `-nic user,model=virtio-net-pci` always (no stalls waiting for a
link), `-display none -monitor none -serial file:work/boot-qemu.log`, started in
the background with stdin from `/dev/null` (macOS has no `timeout`; a
`-serial stdio` job can stop on SIGTTIN). The script polls the log once a
second with `boot_check.py check` (CR and terminal control sequences stripped,
only a whole line
`BOOTSTRAP-SELFTEST (OK troves=<n>|FAIL <reason>)` counts, exactly one),
then waits up to 60 s for qemu to exit by itself, which is the proof of the
poweroff, and checks the log once more for a late duplicate. A trap stops qemu
(TERM, then KILL after 5 s) and removes the clone and the vars copy.

**lima runner.** It renders `work/lima-<instance>.yaml` (`boot_check.py lima-yaml`:
vmType vz, aarch64, the clone as the only image, 2 CPUs, 2 GiB, 10 GiB disk,
`mounts: []`, containerd off, `plain: false`), runs
`limactl start --name=<instance> --tty=false --timeout=10m`, waits for the
selftest line in `~/.lima/<instance>/serial*.log` (copied to
`work/boot-lima.log`), then `limactl shell <instance> sudo conary query | wc -l`
must equal N+2 and the guest must still be reachable (it stays up). The
`systemctl --failed` and `cloud-init status --long` output goes to
`work/boot-lima-shell.log`, `limactl list` before and after to
`work/boot-lima-list-before.txt` and `-after.txt`. The instance name is
`conary-proof-<pid>-<epoch>`, fixed before the trap is installed; the trap runs
`limactl stop -f` and `limactl delete -f` with exactly that name, never a
pattern, never `prune`, nothing under `~/.lima` is written by the script (Lima
itself manages its instance directory). Other Lima
instances are never touched.
`LIMA_MODE=plain` runs Lima's plain mode (no guest agent) for comparison.

What Lima needs from the image, found by booting it and reading existing
instances' `cidata.iso` (read only): cloud-init NoCloud reading the
cidata disk (`isofs`, in `kernel-modules-core`), sshd, `useradd` (shadow-utils),
sudo, iproute for the boot scripts and the NIC rename to `eth0`, `pam_systemd`
for the user session (`systemd-pam`), and vsock for the guest agent
(autoloaded; the agent reported running). `growpart` and `systemd-resolved` are
not in the set: cloud-init warns ("Running interface command systemctl restart
systemd-networkd systemd-resolved failed") and the 6 GiB partition table is not
grown (the kernel logs "GPT: Alternate GPT header not at the end of the disk"
when Lima resizes the disk to 10 GiB). None of it affects the proof.

**Fixes found by the first boot** (`systemd-logind` was failing):
`systemd-logind: Failed to connect to system bus: No such file or directory`
(journal forwarded to the console with `systemd.journald.forward_to_console=1`).
The cause was a missing D-Bus: systemd only Recommends it and the closure
drops weak dependencies. The /dev/null regular file in the root payload was
not involved. Roots added to `roots.txt`:

- `dbus-broker`: the system bus (logind, hostnamed, pam_systemd); pulls `dbus-common`.
- `systemd-pam`: `pam_systemd.so`; without it Lima's `user@501.service` failed
  ("$XDG_RUNTIME_DIR is not set") and `systemctl --failed` was not empty.

The set is now 223 RPMs (220 at first), so 225 troves. The
fresh fetch re-resolved some superseded NEVRAs: `audit-libs` 4.2.1-2 to 4.2.2-2,
`python3-audit` the same, `curl` and `libcurl` 8.21.0-9 to -10, `libcap-ng`
0.9.6-1 to 1.0-1 (plus the new `dbus-broker-37-9.fc45`, `dbus-common-1.16.4-2`
epoch 1, `systemd-pam-262.2-1`). The whole pipeline was rerun: `fetch-rpms.sh`,
`make-capsules.py`, `rm -rf /build/bootstrap`, `commit-capsules.sh`,
`commit-conary.sh`, `check-conary.sh`, `commit-group.sh`, `install-root.sh
--force`, `make-image.sh`; `install-root.sh` reports 225 troves and all checks
pass. Image changes (staging only): `systemctl enable systemd-networkd.service`
(Fedora's 90-default.preset disables it, so it was off), `/etc/systemd/network/99-dhcp.network`
(`Type=ether`, `DHCP=yes`; any Ethernet link, because Lima renames its NIC to
`eth0`), `/etc/cloud/cloud.cfg.d/91-network.cfg` (`renderers: [ 'networkd' ]`).
Hostname: with the datasource present cloud-init sets it through
systemd-hostnamed, which works now that D-Bus is there.

**Results** (Apple silicon host, HVF/vz, 2 CPUs, 2 GiB):

| runner | start to the OK line | outcome |
|---|---|---|
| qemu | 12 to 14 s (about 17 s wall including the clone and the poweroff) | `BOOTSTRAP-SELFTEST OK troves=225`, powers off 1 s later |
| lima (full, with guest agent) | 10 s including `limactl start` (9 s wall in total) | OK line, `conary query \| wc -l` = 225, `systemctl --failed` empty |
| lima (plain) | 8 s | the same, without the guest agent |

Failed units at the OK point: none in either runner (`bootstrap-selftest: failed
units: none` in both logs; `work/boot-lima-shell.log` for Lima). Demonstrations
(QEMU): a copy of the image with `/var/lib/conarydb` unlinked (`debugfs -w`, in the
container) makes the guest print `BOOTSTRAP-SELFTEST FAIL conary query listed no
troves` and the runner exits 1 (`work/boot-qemu-fail-demo.log`); `EXPECTED=999`
exits 1 ("guest counts 225 troves, expected 999"); `TIMEOUT=5` exits 124; qemu was
killed each time and no process or temp file remained.

Tests: `tests/test_boot_check.py` (log parsing: CRLF, duplicates, Description
lookalikes, count mismatch, FAIL, empty log; the count comparison; the Lima
yaml), `tests/test_boot_vm_sh.py` (both runners against a fake
`qemu-system-aarch64` and a fake `limactl` on PATH: OK, FAIL, mismatch, timeout,
no poweroff, a qemu that ignores TERM, SIGTERM to the script, the clone not the
image, the exact-name stop and delete on every path), and the new
`image_plan.py` pieces in `tests/test_image_plan.py`. Run with `shellcheck -x
boot-vm.sh make-image.sh` on the host.


## Live updates on a booted system (live-updates.sh)

On the macOS host, with the hosted repository up and versions 1 to 6 of the test
service on `localhost@warren:1-test`:

    ./live-updates.sh                  # work/image.raw
    ./live-updates.sh OTHER-IMAGE

In the container the script writes an absolute changeset of the handler package
and of each version to `work/live-updates/`, by the full version on the label
(`versions.log`; a file is made again only when that changes). It then boots a
Lima instance from a clone of the image (`lib/lima-vm.sh`, shared with
`boot-vm.sh`), copies the changesets and `lib/live-updates-guest.sh` into it,
runs the checks, reboots the guest and runs the rest. The guest has no
repository and gets no secret, and Conary merges the edited configuration file
from absolute changesets. The instance and its disk are removed on every exit
path. Reloads, stops and starts are counted in the journal of PID 1:

    Reload requested from client PID 1831 ('systemctl') (unit session-4.scope)...
    Reloading...
    Reloading finished in 72 ms.
    Stopping warrentestd.service - Warren test service...
    warrentestd.service: Deactivated successfully.
    Stopped warrentestd.service - Warren test service.
    Started warrentestd.service - Warren test service.

The guest's output is in `run.log` and `after-reboot.log`, its captures and the
Conary and journal logs of every job in `guest-logs.log`. A run takes about two
minutes. The whole of one:

    CHECK OK preflight: conary, systemd-sysusers, preset, dependencies without --no-deps
    CHECK OK install: handlers and version 1 in one job; user created
    CHECK OK start: started by hand, the program wrote its status
    CHECK OK update-unit-and-config: MainPID 1485 -> 1616, 1 reload, 1 stop, 1 start
    CHECK OK config-merge:  revision=2   greeting=edited-locally
    CHECK OK update-program: MainPID 1616 -> 1771, 1 reload, 1 stop, 1 start
    CHECK OK failed-start: reported in 10 of 10 rounds
    CHECK OK opted-out: MainPID 4518 kept, 1 reload, unit revision 6 loaded
    CHECK OK formats: captured list-units, show, template stop and oneshot
    CHECK OK after-reboot: MainPID 509, program 6
    CHECK OK remove-running: stopped with its files on disk; user and state stay; edited /etc/warrentestd.conf gone
    CHECK OK reinstall: handlers installed before, version 1 alone: enabled, not started; user existed already
    CHECK OK stays-stopped: unit changed while stopped: still inactive, 1 reload
    CHECK OK remove-handlers: MainPID 1346 kept, still enabled

`remove-running` watched the stop with an `ExecStop=` in a drop-in of the guest:

    Stopping warrentestd.service - Warren test service...
    live-updates-marker: files present
    warrentestd.service: Deactivated successfully.
    Stopped warrentestd.service - Warren test service.

Removing the package also removed the locally edited `/etc/warrentestd.conf`
without a message, as Conary does.

## The one-command proof (run-proof.sh)

Runs on the macOS host (bash 3.2 is enough), from this directory:

    ./run-proof.sh                      # the ten stages, in order
    ./run-proof.sh --clean              # reset the generated artefacts first
    ./run-proof.sh --from image         # image and both boots
    ./run-proof.sh --only group
    ./run-proof.sh --clean --from fetch
    ./run-proof.sh --repo hosted        # repository on the repo VM, see below

The conary checkout is `CONARY_SRC` (default `../conary`, must hold
`devenv/run`). `DEVENV` and `BOOT_VM` replace `devenv/run` and `boot-vm.sh`
(the tests use stubs). Container stages run as `devenv/run [--root] ... </dev/null`
from the checkout, the boot stages on the host.

| # | stage | command |
|---|-------|---------|
| 1 | `fetch` | `devenv/run bash /distro/fetch-rpms.sh /distro/roots.txt /distro/work` |
| 2 | `recipes` | `devenv/run python3 /distro/make-capsules.py /distro/work` |
| 3 | `repo` | `devenv/run bash /distro/commit-capsules.sh /distro/work` |
| 4 | `conary` | `devenv/run bash /distro/commit-conary.sh /distro/work`, then `check-conary.sh` |
| 5 | `source` | `devenv/run bash /distro/commit-tools.sh /distro/work`, then `devenv/run-rmake --root bash /distro/build-source.sh /distro/work` |
| 6 | `group` | `devenv/run bash /distro/commit-group.sh /distro/work` |
| 7 | `root` | `devenv/run --root bash /distro/install-root.sh /distro/work --force` |
| 8 | `image` | `devenv/run --root bash /distro/make-image.sh` |
| 9 | `boot-qemu` | `./boot-vm.sh qemu work/image.raw` |
| 10 | `boot-lima` | `./boot-vm.sh lima work/image.raw` |

Output: `PASS <stage> (<s>s)` per stage; the first failure prints
`FAIL <stage> (rc=N)`, the last 40 log lines and the log path, runs nothing
later and exits with that status. At the end a time table and the total, then
`ALL STAGES PASSED` (exit 0). After `--from` or `--only` it prints
`SELECTED STAGES PASSED: a..b` instead, never `ALL`. An unknown stage, a missing
argument or `--from` with `--only` is a usage error (exit 2). Logs are
`work/proof/logs/<n>-<stage>.log`, rewritten on each run.

### Hosted repository mode

`--repo hosted` (or `REPO_MODE=hosted`; the flag wins; the default is `local`,
any other value is a usage error, exit 2) runs the `repo`, `conary`, `source`,
`group` and `root` stages against the repository VM of `repo-vm.sh` instead of a local
server. Local mode is unchanged.

    ./repo-vm.sh up                     # once; work/repo-vm/ca.crt and admin-password appear
    ./run-proof.sh --repo hosted
    REPO_MODE=hosted REPO_URL=https://127.0.0.1:8443/conary/ ./run-proof.sh --only repo

- `REPO_URL` (default `https://host.docker.internal:8443/conary/`) must be
  `https://host[:port]/path`, else exit 2. The certificate covers
  `host.docker.internal`, `localhost` and `127.0.0.1` only; another host name
  fails TLS verification (which is never switched off).
- When one of those five stages is in range, `work/repo-vm/ca.crt` and
  `work/repo-vm/admin-password` must exist and be non-empty (exit 2 naming the
  file and `repo-vm.sh up`). The host only tests that they exist.
- devenv/run passes no environment, so those stages are run as
  `devenv/run [--root] env REPO_MODE=hosted REPO_URL=<url> bash ...`;
  `fetch`, `recipes` and `image` are not given it. The runner prints
  `run-proof: repository hosted <url>` before the stages.
- In the container `lib/repo.sh` renders `$BOOT/conaryrc` (mode 0600, on the
  container volume, re-rendered at every stage start, removed by `--clean`) with
  `trustedCerts /distro/work/repo-vm/ca.crt` and, for each host of
  `repository.conf`, `repositoryMap <host> <url>` and
  `user <host> admin <password>`; the label stays
  `localhost@bootstrap:fc45`. The password is read from
  `/distro/work/repo-vm/admin-password` by the shell inside the container and
  is on no command line, in no log and in no other file. No local server is
  started, no local user is created, `repo_stop` does nothing.
- `repo_start` is a TLS reachability probe (CA verified, host name checked, 5 s;
  any HTTP status, 401 included, counts as up). If it fails, the stage stops
  before anything is committed:
  `repo: cannot reach the hosted repository at <url> (<reason>); on the host
  run repo-vm.sh status, or repo-vm.sh up ...`. `--from` and `--only` get the
  same check, since every stage script calls `repo_start` first.
- Resume works as in local mode: the stage state queries (`capsule_state.py`,
  `conary_state.py`, `group_state.py`) read `repo_conary rq` output, which now
  asks the hosted repository; a repeated `repo` stage commits nothing new.
- The per-stage `PASS <stage> (<s>s)` lines and the time table are printed in
  both modes; compare the `repo` figure with the local one.

### Resume rules

There are no skip markers: every stage script is idempotent or resumable, so
running a stage again resumes or restarts it. `repo`, `conary` and `group` follow
their plans and skip what is already committed. **Resume there is keyed on
name=version**: after changing a recipe without changing its version, use
`--clean`. The `conary` stage cooks `git archive HEAD` of the checkout:
uncommitted changes are left out and the runner prints a warning. `root`
always passes `--force`, `image` resets its work directory.

`--clean` removes, under `work/` only, `rpms`, `rpms.new`, `manifest.tsv*`,
`recipes`, `conary`, `group-bootstrap`, `image.raw*`, `image.env*`,
`boot-*.log`, `lima-*.yaml`, `boot-lima-list-*.txt` and `proof`, and
(`devenv/run --root`) `/build/bootstrap`, `/build/image-work` and
`/build/image.raw`. `/build/root` is reset by the `root` stage. The dnf cache under
`/build` is a cache and is kept. Other files in `work/` are never touched.
It refuses to run unless `WORK` is this directory's `work/`.

### Temp-then-rename audit

A rerun must never use a half-written artefact.

| stage | artefact | verdict |
|-------|----------|---------|
| fetch | `rpms.new`, `manifest.tsv.pending`, then renamed | ok |
| recipes | recipes written to a temp file, `os.replace`; whole manifest validated first | ok |
| repo | each commit is atomic on the server; the plan has four states | ok |
| conary | tarball `.part` then `mv` (ok); `conary.recipe` was written in place, now `.part` then `mv` | fixed |
| group | `.part` then `mv` | ok |
| root | `/build/root` is built in place; `/build/root.ok` is removed first and written only after all 5 checks pass, `make-image.sh` refuses the default root without it | fixed |
| image | `work/image.raw` and `image.env` are `.tmp` then `mv`; the two `mv` are not atomic together; `/build/image.raw` is rebuilt in place but only the copy in `work/` is used | ok |
| boot | logs only | ok |

## The hosted repository VM (repo-vm.sh)

A Conary repository server in a Lima VM that the host and
the devenv container can reach over verified TLS.

    ./repo-vm.sh up        # create/start the Lima instance conary-repo and provision it
    ./repo-vm.sh status    # 0 only when everything below is healthy
    ./repo-vm.sh deploy    # ship the current conary checkout, rebuild, restart gunicorn, then status
    ./repo-vm.sh down      # stop the VM, keep its state
    ./repo-vm.sh destroy [--yes]   # delete the VM; asks "type conary-repo to confirm" on stdin

The instance is `conary-repo` only (a constant: no override, `limactl list` is
never iterated, no other name is ever passed to `limactl`): Fedora 45,
aarch64, vz, 40 GiB, no host mounts, 2 CPUs, 4 GiB (`REPO_VM_CPUS`,
`REPO_VM_MEMORY`). The generated Lima file is `work/repo-vm/conary-repo.yaml`.
Only guest port 443 is forwarded, to `127.0.0.1:REPO_VM_PORT` (8443); the rule
`guestPortRange [1,65535] ignore: true` after it stops Lima from also
forwarding gunicorn (7720, plain http, no nginx rules) and PostgreSQL (5432).
The URL is `https://127.0.0.1:8443/conary/`; a client uses repository name
`localhost` (label `localhost@bootstrap:fc45`) and the user `admin`.

What `up` provisions, in order (each step prints `<step>: done` or
`<step>: already done`; a second `up` changes no package, file, unit or row):

| step | what |
| --- | --- |
| instance | `limactl create` + `start` when missing, `start` when stopped |
| packages | the devenv list: python3-{psycopg2,gunicorn,webob,pycryptodomex}, postgresql-server, nginx, openssl, and gcc/make/-devel to build |
| user | system user `conary` (service user and PostgreSQL role) |
| selinux | port 7720 labelled `http_port_t` and `httpd_can_network_relay` on; SELinux stays enforcing |
| source | the checkout (`git ls-files -co --exclude-standard`: no `.git`, `tmp/`, host-built `.so`) as a tar on stdin into `/opt/conary/src`, skipped when the content hash matches the VM's |
| build | `make` of the extensions in the VM (the cython `.c` files are checked in; cython is not needed), `conary/constants.py`, an import check as `conary` |
| postgres, database | `postgresql-setup --initdb`; role and database `conary`; unix-socket peer auth, so there is no database password at all |
| certs | a private CA (10 years) and a server cert (SAN `IP:127.0.0.1`, `DNS:localhost`, `DNS:host.docker.internal`), generated only when missing or expiring |
| vhost | `/etc/conary-repos/vhosts/localhost` (the file is named after the serverName, because dispatch uses `X-Conary-Servername`), `gunicorn.conf`, `nginx-includes`; no `proxyAllowedUpstreams` (not a proxy) |
| admin | `server.py --add-user admin --admin` as `conary`, password on stdin; no anonymous user (D-3) |
| units | `conary-repos.service` and `/etc/sysconfig/conary-repos` from `extra/repos`, plus a drop-in setting `PYTHONPATH=/opt/conary/src` |
| nginx | `extra/repos/nginx-site.conf` rendered with `sed`, compared by content with the installed file, `nginx -t`, reload only on change |
| start | postgresql, conary-repos, nginx enabled and active |
| hostca | the public CA certificate copied to `work/repo-vm/ca.crt` |
| hostpw | the admin password copied to `work/repo-vm/admin-password` (0600), only when missing or different |

`status` needs postgresql, conary-repos and nginx active (each failing unit is
named), an authenticated `checkVersion` and trove listing as `admin` (run
inside the VM: the host cannot import Conary, whose C extensions are Linux
ELF, and the password is read from a root-only file there, never passed as an
argument), and a `curl --cacert work/repo-vm/ca.crt` through the forwarded host
port (any HTTP status proves the forward and the certificate; verification is
never disabled). Exit 3 when unhealthy.

`deploy` needs a running instance (it never creates or starts one; run `up`
first). It reinstalls the guest script, then runs source, build, vhost, units,
nginx and start. A changed tree (the hash covers every file, `.py` included,
and uncommitted files too) is shipped, rebuilt and conary-repos is restarted
once; postgresql and nginx are not restarted. If every step says `already
done`, it prints `deploy: nothing to deploy` and restarts nothing. Otherwise
it waits for `status` to be healthy (`TIMEOUT`).

Secrets: the admin password and the CA and server keys are generated
in the VM (`/etc/conary-repos/secret/admin-password`, root 0600, and
`/etc/pki`). The CA key never leaves the VM. `work/repo-vm/` (mode 700, git
ignored) holds the public `ca.crt`, the admin password in `admin-password`
(0600; the Conary client in the devenv container needs both), the yaml and the
logs. The password reaches the host over the stdout of a `limactl shell ...
cat` command straight into a 0600 file: never in an argument, a shell
variable, the log or the terminal; `--add-user` reads it from stdin in the VM.
`tests/test_repo_vm_sh.py` greps every output, log, fake `limactl` argv and
stdin for the generated secrets. `destroy` removes the host files with the VM.
The guest provisioner runs through
`limactl shell --workdir / conary-repo sudo bash /usr/local/libexec/repo-vm-guest.sh STEP`;
the tests run the same script locally against a fake
`limactl` and fake `dnf`/`systemctl`/`psql`/`semanage` (`ROOT=` prefix).

### Reaching the VM from the devenv container

On Docker Desktop for Mac, `host.docker.internal` resolves inside the
container (192.168.65.254) and Docker relays it to the host's loopback, so the
Lima forward on `127.0.0.1:8443` is reachable without changing it. The server
certificate has `DNS:host.docker.internal` in its SAN, so verification and the
name check both pass. In the container (`/distro` is this checkout):

    repositoryMap localhost https://host.docker.internal:8443/conary/
    trustedCerts  /distro/work/repo-vm/ca.crt
    user          localhost admin <contents of /distro/work/repo-vm/admin-password>

Build that conaryrc by reading the password file in the program that writes
it (mode 0600), not with `echo` in a `bash -c` string, so the password never
shows in a process list. The bind address stays `127.0.0.1`: the port is not
exposed on the LAN. This relay is Docker Desktop behaviour; a Linux Docker
host would need `--add-host=host.docker.internal:host-gateway` plus a
non-loopback forward, which is deliberately not configured.

### Packaged unit prerequisites

`extra/repos/conary-repos.service` runs as user `conary`, which must exist,
own `contents/` and `tmp/` and be a PostgreSQL role (peer authentication over
the unix socket: there is no database password), and its `PYTHONPATH` comes
from a drop-in. The unit is not self-sufficient on purpose. `repo-vm` creates
what it needs: `useradd --system conary` in step `user` (and the role in step
`database`), and
`/etc/systemd/system/conary-repos.service.d/pythonpath.conf` with
`PYTHONPATH=/opt/conary/src` in step `units`.

Environment: `WORK`, `REPO_VM_PORT`, `REPO_VM_CPUS`, `REPO_VM_MEMORY`,
`CONARY_SRC` (default `../conary`), `TIMEOUT` (900 s), `POLL`, `LIMACTL`, `CURL`.
Exit: 0 ok, 1 failure, 2 usage, 3 status unhealthy, 4 destroy not confirmed.

## zlib-ng-compat as a source-built trove (recipes/zlib-ng-compat)

`recipes/zlib-ng-compat/zlib-ng-compat.recipe` builds zlib-ng 2.3.3 (the
version of Fedora 45's `zlib-ng-compat-2.3.3-6.fc45`) from the upstream release
tarball in zlib compatibility mode. The trove name is the capsule's, so
`conary update` replaces the capsule by name. The `source` stage of
`run-proof.sh` commits it and builds it with rMake (next section).

Conary's source actions have no SHA-256 keyword, so the recipe pins the hash
and checks it with `sha256sum -c` before extracting; a changed digit fails the
cook. The pinned SHA-256 was computed from the GitHub archive after its SHA512
matched the one in Fedora dist-git (`rpms/zlib-ng`, branch f45, `sources`).

Fedora patches left out:

- `far.diff` defines `FAR` in `zconf.h` for old minizip. Only packages built
  against the headers need it, and none are built here.
- `pr2152.patch` fixes the RISC-V build without RVV. This is an aarch64 root.

Fedora's native (non compat) zlib-ng library is a different package output and
is not built. `-DWITH_NEW_STRATEGIES=OFF` and position independent code follow
Fedora's compat build; `r.CMake` sets only the prefix, so the recipe passes
`CMAKE_INSTALL_LIBDIR` and `CMAKE_INSTALL_INCLUDEDIR` itself.

Comparing the provides of the source build with the capsule's needs no rMake:
both are cooked locally with `repo_cvc cook ./recipe` (from `lib/repo.sh`) into
`.ccs` files, which are not committed. Then:

    devenv/run python3 /distro/provides_diff.py CAPSULE.ccs SOURCE.ccs

It lists every difference in soname provides and file paths over all
components. `tests/fixtures/zlib-ng-compat-{capsule,source}.deps` are the saved
`conary showcs --all --all-troves --file-deps --lsl` output of the two cooks;
`tests/test_provides_diff.py` compares them and names each accepted difference
(the capsule's `.build-id` links; the source build's `:devel`, `:devellib`,
`:debuginfo` and `:supdoc` files, the cmake package files and the development
`libz.so` soname). The `libz.so.1` and `libz.so.1.3.1.zlib-ng` sonames, with
every `ZLIB_1.2.x` symbol version, and their file paths are identical.

## The source stage: zlib-ng-compat built by rMake (build-source.sh)

`run-proof.sh` stage 5, `source`, first runs `commit-tools.sh WORKDIR` (below),
then `build-source.sh WORKDIR` in the rMake
container (`devenv/run-rmake --root`, `RMAKE_DEVENV`): it commits
`recipes/zlib-ng-compat` to `localhost@bootstrap:fc45`, builds it with a
single-host rMake in a chroot and commits the binary. `group-bootstrap` then
carries the source build, and the installed root and the image hold it as an
ordinary trove, not a capsule.

**commit-tools.sh.** Hosted mode only (local mode prints a skip). It commits
conary and conary-policy to `localhost@warren:tools` and nothing else: the
label is set in the script (`export REPO_LABEL=localhost@warren:tools`, before
`lib/repo.sh` is sourced) and never taken from the environment. Its state is
`$BOOT/tools` (logs, checkouts, `conaryrc`), so the conary stage's files are
untouched, and its trees are `WORKDIR/tools/conary` and
`WORKDIR/tools/conary-policy`. conary is `commit-conary.sh` with that label.
conary-policy is `<Makefile VERSION>_git<12 hex digits of HEAD>` of the checkout
at `$POLICY_SRC` (`/policy`): a git archive of `policy/`, rendered from
`recipes/conary-policy/conary-policy.recipe`, committed and cooked. Both are
idempotent: `conary_state.py plan` (`capsule_state.decide`) gives skip when the
binary of that version is on the label, cook when only the `:source` is, full or
resync otherwise, so a second run commits nothing. A new HEAD of either
checkout gives a new version.

**Modes.** `--repo hosted` only. In `--repo local` mode the script logs
`source: --repo local builds no source packages; group-bootstrap keeps the
zlib-ng-compat capsule` and exits 0: single-host rMake is proven only against
the hosted repository (TLS, proxy, nodes), so the local proof stays the capsule
baseline.

**Steps** (per name in `source-built.txt`):

1. `commit-source.sh recipe-state` compares the tracked recipe with the
   `:source` on the label (a checkout as the owner of `/build`; Conary does not
   cook as root). Unchanged recipe plus a binary built from the latest source
   that has no `:rpm` component: log `skip: zlib-ng-compat=2.3.3 already built
   from 2.3.3-2 (2.3.3-2-1)`, build nothing, exit 0 without starting rMake.
2. Otherwise rMake starts (server and one node as root, `lib/rmake.sh`, which
   sources rMake's `extra/rmake-host.sh`, the start-up and check library that
   rMake's end-to-end driver uses too). Before it starts, an argv sampler
   begins to watch for any process with the repository password or a bus
   private key in its argv (after a positive control with a canary), and once
   the node is registered the message bus must listen on 127.0.0.1:50900 and
   nowhere else (`/proc/net/tcp` and `tcp6`). Whenever the
   recipe state is `commit` (the tracked recipe differs from the label's, not
   only a recipe new to the label) it is first built from the recipe file in a
   dry run, which uses only rMake's internal repository: a source count on the
   label cannot be removed, so a recipe that does not build must not reach it.
3. The recipe is committed as the next count of the existing `:source` (the
   capsule's rpm and capsule recipe are `cvc remove`d; the first commit makes
   2.3.3-2). The tarball is fetched at commit time, outside the chroot, and the
   recipe checks its pinned SHA-256 before extracting.
4. `rmake build zlib-ng-compat=localhost@bootstrap:fc45`, `rmake commit`. The
   label must then hold a binary built from that source.
5. The repository password, and the private keys of rMake's message bus, must
   be in none of rMake's logs, files or databases, and the sampler must have
   seen none of them in the argv of any process (the log says `rMake processes
   with the repository password or a bus private key in argv: 0`; a hit prints
   pid and command name only).

The message bus uses mutual TLS. `rmake_write_config` makes a CA and the server,
node (CN `source-node`) and client certificates with rMake's
`commands/rmake-bus-certs` in `$SCRATCH/buscerts` (0700, keys 0600; an existing
CA there is reused, never replaced) and writes `messageBusCert`, `messageBusKey`
and `messageBusCA` into the server, node and client configurations. The server
and node files belong to the `rmake` user, which both daemons become before they
read their keys. `lib/rmake.sh` holds only Warren's names and paths; the
certificates, configuration writers, node wait and scans are in rMake's
`extra/rmake-host.sh`, so the checkout in `RMAKE_SRC` must have that file (the
script stops with a message when it is missing). `rmake_scan_secret` also counts the base64 lines of every bus
key (`rmake-bus-certs key-pattern`) and fails when there are none. See rMake's
`docs/message-bus-tls.md`.

**Build requirements** come from `localhost@bootstrap:fc45` (runtime capsules),
`localhost@bootstrap:fc45-devel` (gcc, make, binutils, glibc-devel, cmake and
what they need; `commit-devel.sh`, pinned in `devel/manifest-devel.tsv`) and
`localhost@warren:tools` (conary and conary-policy, which the cook in the
chroot needs). The last label is Warren's own, written by `commit-tools.sh`
(`run-proof.sh` runs it first in the source stage); `build-source.sh` queries
it, logs `source: conary and conary-policy found on localhost@warren:tools`, and
stops with a message naming `commit-tools.sh` when it is missing. rMake's
hosted end-to-end test keeps its own label, `localhost@rmake:support`
(`rmake_test/e2e/prep-hosted.sh`); Warren does not use it. The capsules' components are `:rpm`,
so the recipe names packages, not components. TLS is verified against
`work/repo-vm/ca.crt` everywhere; there is no switch to turn it off. The
password goes only into 0600 files in a scratch directory of the container.

**The group.** The source build has the capsule's upstream version, so
`group_state.py --source NAME=FULLVERSION` pins the full version
(`.../2.3.3-2-1`), which also changes the group's digest so that `commit-group.sh`
recooks, and `verify` checks the full version of the member.
`commit-group.sh` finds the pin on the label: the highest binary of that
upstream version without a `:rpm` component. No such binary, no pin: the capsule
stays. `install-root.sh` check 2 (rpm -qa equals the manifest) leaves out the
names of `source-built.txt` that the root holds as ordinary troves; it reads that
from the root. Checks 1 and 5 count packages (manifest lines + 2) and are
unchanged.

**Capsule dependencies.** No capsule of the set requires `zlib` or
`zlib-ng-compat` by name; the `libz.so.1` requirements are sonames, which the
source build provides with the same symbol versions (`conary rq NAME --deps`
shows no `rpm: libz` requirement on the label).

**Later Fedora bumps.** If the manifest's zlib-ng-compat upstream version
changes, `commit-capsules.sh` does not touch the name: `capsule_state.py plan`
gives it the action `hold` (the label holds a source build whose `:source` has
no rpm, and the manifest version is not the one built) and the repo stage stops
with "update recipes/zlib-ng-compat (version and sha256), then run the source
stage". Update the recipe's version and SHA-256, run the source stage (the
recipe differs from the label's, so it dry-runs, commits and rebuilds), then
the repo stage skips the name. Against the hosted repository, from the
directory of `run-proof.sh` (a hold only occurs on the hosted label):

    ./run-proof.sh --repo hosted --only source   # dry run, commit and rebuild of the updated recipe
    ./run-proof.sh --repo hosted --from repo     # repo skips the name; conary..boot-lima

`--only` and `--from` cannot be combined, and `--from repo` runs the source
stage again; it logs "skip" because the label already holds a binary of the
latest source. A release-only bump of the same upstream version
is skipped too: the source build stays. A source-built name that has only its
capsule on the label (`--repo local`) is planned like any other capsule.

### The toolchain stages (STAGE=1, STAGE=2)

`STAGE=1 build-source.sh WORKDIR` and `STAGE=2 build-source.sh WORKDIR` (hosted
mode, the same container and checks as above) build the recipes of a list file
and commit them to a Warren label instead of `localhost@bootstrap:fc45`. Unset
`STAGE` is the zlib-ng-compat path above, unchanged. `STAGE=test` and
`STAGE=release` build the service packages (see "Service packages"). Any other
value exits 2;
with `--repo local` a staged run logs that and exits 0. `run-proof.sh` does not
run a stage yet.

| Label | Holds | Built by | Install label path of the build |
|---|---|---|---|
| `localhost@warren:tools` | conary, conary-policy | `commit-tools.sh` | |
| `localhost@warren:1-stage1` | stage-1 toolchain, built against fc45 | `STAGE=1` | tools, 1-stage1, fc45, fc45-devel |
| `localhost@warren:1` | stage-2 runtime packages | `STAGE=2` | tools, 1-stage1, fc45, fc45-devel |
| `localhost@warren:1` | released service packages | `STAGE=release` | tools, 1, 1-devel, fc45, fc45-devel |
| `localhost@warren:1-test` | service packages to be tried | `STAGE=test` | tools, 1-test, 1, 1-devel, fc45, fc45-devel |
| `localhost@warren:1-devel` | stage-2 build-only packages | `STAGE=2`, names declared `devel` | as `:1` |

(all `localhost@warren:`/`localhost@bootstrap:` labels are written in full in the
configuration; `fc45` is `localhost@bootstrap:fc45`.) Only troves built from
`recipes/` are on a Warren label: no capsule ever lands on one.

Stage 2 keeps `fc45-devel` on its path, last, because `make`, `patch`, `tar`,
`bzip2` and `ed` exist only there; the build-root check below is what keeps the
toolchain capsules of that label out. `:1` and `:1-devel` are **not** on the
path: every stage-2 package is built by, and links against, the stage-1 troves
only, so that no chroot holds two versions of a library. Installs, and builds
after stage 2, search the two labels.

**Stage 1 is frozen.** The recipes as built for stage 1 are Warren commit
`308a258` and the `:source` troves on `localhost@warren:1-stage1` (the latter
are exact; gcc's recipe got a fix to its symbol version check after its source
was committed). Since the
recipes now describe stage 2, a plain `STAGE=1` run would commit them over
stage 1; it stops instead, before any commit, when a listed package has a
source-built binary on 1-stage1 and its recipe differs from the label's.
`DRY_RUN_ONLY` is not affected.

`STAGE1_REBUILD=NAME` rebuilds that one package of `toolchain-stage1.txt`.
Every other listed package is left alone (no dry run, commit or build), even
when its recipe differs; NAME may get a new source count. The package is built
by the stage-1 toolchain, so its build root is checked as that of `STAGE=2` is,
for the dry run and for the job. It is refused with another `STAGE`, with a
`DRY_RUN_ONLY` of another package, with the old value `1` and with a name that
is not listed.

The list files are `toolchain-stage1.txt` and `toolchain-stage2.txt`, in build
order, one `NAME [runtime|devel]` per line, `#` starts a comment; `runtime`
(the default) is the stage's label, `devel` (stage 2 only) is `:1-devel`. They
are read by `source_state.py stage-list`, not by the reader of
`source-built.txt`, which stays as it was. An absent list or one with no name
builds nothing (logged, exit 0). A listed name without
`recipes/NAME/NAME.recipe`, or whose recipe derives from `CapsuleRecipe`, stops
the script before rMake starts.

Per package the script sets the label first, so `recipe-state`, `commit`,
`decision`, `rq` and `rmake build NAME=LABEL` all follow it; rMake is
configured once, for the stage's runtime label (`rmake_write_config LABEL ILP`,
`resolveTroves []`). A rerun with the recipe unchanged and a non-capsule binary
built from the latest source commits nothing. The script logs `source: ILP ...`
and, per build, `source: buildreqs from N LABEL` from the `installing N of M:`
blocks of `rmake query JOB --info --troves --logs`.

The capsule check: `rmake query --troves` drops components, so before
`rmake commit` the script writes the job's changeset (`rmake changeset`) and
reads it with `conary showcs --troves` (an `:rpm` component) and
`showcs --capsules --ls` (rpm file names, listed for a capsule only). After the
commit it checks the label the same way (`rq NAME --troves` and a changeset of
the label's trove). A hit is fatal; so is a trove list that is empty, which
would prove nothing.

#### The bootstrap, in order

All commands run from the conary checkout, against the hosted repository
(`repo-vm.sh up`). Each package gets a dry run before its source is committed,
and a package that is current is skipped. A package on a label cannot be taken
back.

| Step | Command | Built by | Result |
|---|---|---|---|
| 1 | `devenv/run env REPO_MODE=hosted bash /distro/commit-tools.sh /distro/work` | conary | conary and conary-policy on `:tools` |
| 2 | `STAGE=1` | the Fedora capsules of fc45 and fc45-devel | `toolchain-stage1.txt` on `:1-stage1` |
| 3 | `STAGE=1 STAGE1_REBUILD=gcc` | the first stage-1 gcc | gcc again on `:1-stage1`, with branch protection |
| 4 | `STAGE=2` | the toolchain on `:1-stage1` | `toolchain-stage2.txt` on `:1` and `:1-devel` |

Steps 2 to 4 are this command with the settings of the table:

    devenv/run-rmake --root env REPO_MODE=hosted SETTINGS \
        RMAKE_BUILD_TIMEOUT=14400 bash /distro/build-source.sh /distro/work

With `DRY_RUN_ONLY=NAME` added it builds one package and commits nothing.

Stage 1, and why in this order: kernel-headers (glibc needs them); m4 (gmp's
build requirement); gmp, mpfr, libmpc (gcc's libraries, each on the one before);
tcl, expect, dejagnu (binutils' testsuite runs under `runtest`); binutils; bison
(glibc's build requirement); glibc; gcc, against the glibc and binutils of the
stage. Stage 2 is the same order without tcl, expect, dejagnu and bison, which
stay on `:1-stage1`.

This is how the labels were made, except that the first `STAGE=2` run came
before step 3 and was repeated after it, which gave the seven compiled packages
their second source count. Step 2 no longer runs as it stands: stage 1 is frozen
(above), and its recipes are Warren commit `308a258`.

The testsuite results of each package are in its section below, both stages side
by side in the stage 2 section, and the counts after the rebuild under "Branch
protection".

#### kernel-headers (first package of stage 1)

`recipes/kernel-headers/kernel-headers.recipe` is written by hand from the
upstream tarball `linux-7.3.3.tar.xz` (kernel.org, v7.x; sha256
`79c66dde...c764f3d1` from kernel.org's signed `sha256sums.asc`), the version of
the fc45-devel capsule. Fedora builds its package from its own generated
tarball, so Fedora's `sources` hash is no cross-check; Fedora's spec is a
reference only. No patches. The recipe checks the hash before extraction.

7.3.3's `make headers_install` still runs `rsync`, which neither fc45 nor
fc45-devel has (nor perl, bison or flex, which the build does not need: it
was run in a container with those four removed). So the recipe runs
`make ARCH=arm64 headers` (gcc builds `fixdep` and `unifdef`; the asm headers
use sh, awk and sed) and installs the `*.h` files of `usr/include` into
`%(includedir)s` with `install -D`; the `.install` and `.*.cmd` files that
`make headers` leaves are not copied.

Result on `localhost@warren:1-stage1` (STAGE=1, 2026-12-20): source
`kernel-headers:source=7.3.3-1`, binary `kernel-headers=7.3.3-1-1`, empty
flavor, components `:devel` (the 996 headers) and `:supdoc`. There is no
`:rpm` component. `:supdoc` is not intended: Conary's documentation policy
took the 135 README, COPYING and ChangeLog files of the unpacked kernel tree
into `/usr/share/doc/kernel-headers-7.3.3/`. The recipe was not changed after
the source commit (a source count cannot be taken back); excluding them is a
follow-up with the next source count.

File list against the Fedora capsule: `source_state.py compare-files
CAPSULE-LS SOURCE-LS` compares two `conary rq --ls` listings as sets of paths
(a path with an entry below it is a directory and is dropped) and prints
`missing:` and `extra:` lines and the counts; it exits 1 if a capsule file is
missing. The same script compares gmp, mpfr and libmpc later.

```
conary rq kernel-headers=localhost@bootstrap:fc45-devel --ls    # 1049 lines, 53 directories
conary rq kernel-headers=localhost@warren:1-stage1 --ls         # 1131 files
capsule files 996, source files 1131, missing 0, extra 135
```

Missing: none, all 996 header paths of the capsule are in `:devel`. Extra: the
135 `/usr/share/doc/kernel-headers-7.3.3/...` files of `:supdoc` described above;
`:devel` alone matches the capsule exactly (996 against 996, no difference).

The job's `rmake query --info --troves --logs` installing blocks and
`showcs --troves` listing of this build are kept as
`tests/fixtures/rmake-installing-kernel-headers.log` and
`tests/fixtures/kernel-headers-job.troves`; the stage branch of
`build-source.sh` logs them (`source: job installing:`, `source: job troves:`),
and nothing else of the rMake log, before the secret scan.

#### m4, gmp, mpfr, libmpc (stage 1)

`toolchain-stage1.txt` lists `kernel-headers`, `m4`, `gmp`, `mpfr`, `libmpc` in
that order. Each recipe is written by hand from the upstream tarball, pinned by
a sha256 the recipe checks before extraction. The SHA-512 of every tarball was
compared with Fedora dist-git's `sources` file (branch f45), which lists the
same file:

| Package | Version | Tarball | Fedora cross-check (rpms/..., f45) |
|---|---|---|---|
| m4 | 1.4.21 | ftp.gnu.org gnu/m4 `.tar.xz` | m4: SHA512 `efe5ec21...c829f7` |
| gmp | 6.3.0 | gmplib.org download/gmp `.tar.xz` | gmp: SHA512 `e85a0dab...f29fd2` |
| mpfr | 4.2.2 | www.mpfr.org `.tar.xz` (byte-identical to ftp.gnu.org gnu/mpfr) | mpfr: SHA512 `eb9e7f51...59a9` |
| libmpc | 1.4.1 | ftp.gnu.org gnu/mpc `mpc-1.4.1.tar.xz` | libmpc: SHA512 `cdfbe64e...a5b9` |

m4 is in neither fc45 nor fc45-devel; gmp's configure needs it, so it is
built first and gmp names `m4:runtime`. There is no gmp-devel, mpfr-devel or
libmpc-devel capsule: the `-devel` files are compared with the upstream install.

Configure: explicit `--build=` and `--host=aarch64-unknown-linux-gnu` (rMake's
`r.Configure` adds no `--host` outside bootstrap mode, so there is no second
flag), `--disable-static` (not m4: no library), mpfr also `--disable-assert`
(Fedora's flags), no `--enable-cxx` (no gcc-c++ or libstdc++-devel capsule).
gmp chose the generic
target: `config.status` has `MPN_PATH=" arm64 generic"`, `CFLAGS='-O2 -pedantic
-march=armv8-a'` (rehearsed in the container; the cook's own flags are Conary's).
`make check` is an `r.Make('check')` step before the install, so a failing test
fails the cook (rehearsal in the container: m4 314 pass, 68 skip, 0 fail; gmp 0
fail; mpfr 198 pass).

Patches: none. gmp 6.3.0's configure fails under gcc 15 and later (C23 is the
default): "long long reliability test 1", no working compiler. Fedora's
`gmp-6.3.0-c23.patch` (upstream gmp rev 8e7bb4ae7a18, `acinclude.m4`) needs
autoreconf, which has no capsule, so the recipe passes `CC='gcc -std=gnu17'` to
configure. Not applied from Fedora: the debuginfo, Intel CET and s390x patches,
`gmp-devel-arm64-pac-bti.patch` (needs autoreconf; its assembly part is applied
since gmp 6.3.0-2 of stage 2, see "Branch protection"),
the multilib `gmp.h` wrappers and the FIPS `.hmac` files. m4's
`gnulib-posix_addchdir` patch also needs autoreconf and is not needed: the
release's configure builds and passes `make check` unpatched.

All four need `gzip` as a build requirement (Conary's `NormalizeInfoPages`
compresses the info pages; without it the cook fails after the install, which
the first dry run of m4 showed, before any source count was taken).

Result on `localhost@warren:1-stage1` (STAGE=1, 2026-12-20), all with flavor
`is: aarch64` and no `:rpm` component:

| Trove | Source | Binary | Components |
|---|---|---|---|
| m4 | 1.4.21-1 | 1.4.21-1-1 | :runtime :doc :locale :supdoc |
| gmp | 6.3.0-2 | 6.3.0-2-1 | :lib :devel :devellib :doc :supdoc |
| mpfr | 4.2.2-1 | 4.2.2-1-1 | :lib :devel :devellib :doc :supdoc |
| libmpc | 1.4.1-1 | 1.4.1-1-1 | :lib :devel :devellib :doc :supdoc |

kernel-headers was skipped (no new source count) and a second run of the script
commits nothing: every package logs `recipe unchanged` and `skip: NAME=VERSION
already built from VERSION-1`. One source count per package was taken (m4 and
gmp in the first run that got past its dry run, mpfr and libmpc in the next).
The first mpfr dry run was lost to a stalled host (another project's docker
compose job held the Docker VM at 12 cores; the build never got past
compiling for 90 minutes and hit `RMAKE_BUILD_TIMEOUT`); a dry run costs no
source count, and the rerun built mpfr in 511 s.

Build requirements by label (`source: buildreqs from`): 260 from fc45, 28 from
fc45-devel and 10 from tools in every build; from `localhost@warren:1-stage1`
none for m4, 2 for gmp (m4, m4:runtime), 4 for mpfr (gmp and its three
components) and 8 for libmpc (gmp and mpfr with their three each). The
`gmp:lib`, `gmp:devel`, `gmp:devellib` (and for libmpc `mpfr:lib`, `mpfr:devel`,
`mpfr:devellib`) the recipes name come from `localhost@warren:1-stage1`; the
capsules have only a `:rpm` component, so naming components can never pick one.

FINDING (fixed in gmp 6.3.0-2): the gmp capsule was in the chroots of the mpfr
and libmpc builds next to the source `gmp:lib` (the `source: job installing:`
blocks listed `gmp:rpm=localhost@bootstrap:fc45/6.3.0-1-1` and
`gmp=...bootstrap:fc45` in block 3, with
`gmp:lib=localhost@warren:1-stage1/6.3.0-1-1`). The sonames of the source and
capsule match exactly (`soname: ELF64/libgmp.so.10(SysV aarch64)`), and gcc,
cpp, coreutils, gawk, gnutls, nettle, mpfr:rpm and libmpc:rpm all require gmp by
soname only. The one requirement that names the capsule is
`python3-pycryptodomex:rpm` (3.24.2, in the chroot through python3):
`rpm: gmp[aarch-64]`, which only the gmp capsule provided. `recipes/gmp/gmp.recipe`
now has `r.Provides('rpm: gmp[aarch-64]', '%(libdir)s/libgmp.so.10.5.0')`;
the second source count `gmp:source=6.3.0-2` built `gmp=6.3.0-2-1`, and
`conary rq --install-label localhost@warren:1-stage1 --what-provides
'rpm: gmp[aarch-64]'` answers `gmp:lib=6.3.0-2-1`. Its own build chroot still
held the capsule (it resolves against the 6.3.0-1-1 trove, which lacks the
provision). mpfr 4.2.2-1-1 and libmpc 1.4.1-1-1 were not rebuilt: they were
built against the same gmp 6.3.0 headers and soname either way, so no new
source counts were spent. The rebuild's first dry run
failed the pinned sha256 check on a gmplib.org download; the recipe now fetches
the same file (same sha256) from ftp.gnu.org.
The mpfr build also has the mpfr capsule (gcc and cpp require `libmpfr.so.6`
and no source mpfr exists yet) and the libmpc build the libmpc capsule (for
cc1's `libmpc.so.3`): expected. In the libmpc build the mpfr capsule is not in
the chroot: `mpfr:lib` from 1-stage1 satisfied the soname.

File lists (`source_state.py compare-files CAPSULE-LS SOURCE-LS`, from `conary rq
NAME=LABEL --ls`). The shared libraries have the same names as the capsules:
`libgmp.so.10`, `libgmp.so.10.5.0`, `libmpfr.so.6`, `libmpfr.so.6.2.2`,
`libmpc.so.3`, `libmpc.so.3.4.1` (all in `:lib`).

```
gmp    capsule files 11, source files 48, missing 9, extra 46
mpfr   capsule files 7,  source files 29, missing 4, extra 26
libmpc capsule files 7,  source files 12, missing 5, extra 10
m4     (upstream install) 32, source files 40, missing 4, extra 12
```

Differences, all explained:
- `.build-id` files (gmp, mpfr, libmpc): rpm debuginfo bookkeeping, no source
  equivalent.
- gmp `/usr/lib64/.libgmp.so.10.5.0.hmac` and `.libgmp.so.10.hmac`: Fedora's
  FIPS checksums (`fipshmac`), not built.
- Licence files under `/usr/share/licenses/NAME/` and Fedora's two doc files
  (`NEWS`, `README`): Conary's AutoDoc puts the unpacked tree's README, COPYING,
  NEWS and so on in `/usr/share/doc/NAME-VERSION/` (`:supdoc`; for gmp it also
  takes the `mpn/*/README` of every architecture). The files are present,
  under another path. As with kernel-headers, excluding `:supdoc` is a
  follow-up with a later source count.
- mpfr additionally installs its `/usr/share/doc/mpfr/` examples and FAQ (the
  upstream docdir); the capsule keeps only NEWS and README there.
- Extra, the `-devel` part (no devel capsule): gmp `gmp.h`, `libgmp.so`,
  `gmp.pc`, the info pages; mpfr `mpfr.h`, `mpf2mpfr.h`, `libmpfr.so`,
  `mpfr.pc`, info; libmpc `mpc.h`, `libmpc.so`, `mpc.pc`, info. These match the
  upstream install of the rehearsal build (which also has the `.la` files; the
  source troves have none, Conary removes them). Info and man pages are
  compressed (`.gz`) by Conary's policy: m4's four "missing" files are the
  `m4.info*` and `m4.1` that exist as `.gz`.
- Known difference: no `libgmpxx.so.4`, `libgmpxx.so` and `gmpxx.h`, `gmpxx.pc`
  (Fedora's gmp rpm ships libgmpxx.so.4 and gmp-devel the others): no C++
  toolchain on a capsule label, so `--enable-cxx` is off. Nothing in the chroots
  requires libgmpxx.

#### tcl, expect, dejagnu, binutils (stage 1)

`toolchain-stage1.txt` now lists `kernel-headers m4 gmp mpfr libmpc tcl expect
dejagnu binutils`. The first three are the binutils testsuite's tools (DejaGnu
needs expect, expect needs tcl); none of them is on fc45 or fc45-devel. All
four are built from tarballs whose sha256 is pinned in the recipe and checked
before extraction (`sha256sum -c`, one call for the tarball, the Fedora patches
and the recipe directory's own files). Versions and patches are those of Fedora
f45 (dist-git commits in each recipe header; the tarballs' SHA-512 matches
Fedora's `sources`). Each has explicit `--build/--host aarch64-unknown-linux-gnu`,
no Tk, no X11.

Result on `localhost@warren:1-stage1` (STAGE=1, 2026-12-21), flavor `is: aarch64`:

| package | version | trove | components |
|---|---|---|---|
| tcl | 9.0.4 | 9.0.4-1-1 | :runtime :lib :devel :devellib :data :doc :supdoc |
| expect | 5.45.4 | 5.45.4-1-1 | :runtime :lib :devel :devellib :doc :supdoc |
| dejagnu | 1.6.3 | 1.6.3-1-1 | :runtime :data :devel :doc :supdoc |
| binutils | 2.47 | 2.47-1-1 | :runtime :lib :devel :devellib :doc :supdoc :locale |

Every package got exactly one source count: the dry run of the recipe (a build
in rMake's internal repository, nothing committed) found each problem before
the source was committed. A second run of `build-source.sh` skips all nine
packages (`recipe unchanged`, `already built from`) and commits nothing.

**Chroots.** The ILP is `tools 1-stage1 fc45 fc45-devel`. The `gmp` capsule is in
none of the chroots (the cooks install the source `gmp:lib` from 1-stage1, as
do `mpfr:lib` and `libmpc:lib`, for cc1). The binutils chroot holds the
fc45-devel `binutils` capsule: the recipe's bare `binutils` buildRequire is the
capsule that supplies the `as` and `ld` which build binutils itself. Every
stage-1 chroot has it anyway, because `gcc:rpm` is the only capsule that
requires `rpm: binutils`. The binutils trove therefore provides
`r.Provides('rpm: binutils', '/usr/bin/ld.bfd')`. Later stage-1 recipes (glibc,
gcc) that list a bare `binutils` will resolve it to the 1-stage1 trove first,
since 1-stage1 is ahead of fc45-devel in the ILP.

**Which as and ld built binutils.** The capsule's `/usr/bin/as` and `ld`,
from the `binutils` capsule in the chroot (the recipe's own buildRequire). The
testsuite and the install ran with the capsule tools; the installed tools are
proven by the hello-world steps below.

**tcl.**
- Tcl 9 appends its script library to `libtcl9.0.so` as a zipfs zip, which
  Conary's strip can cut off. The recipe installs the library as files in
  `/usr/share/tcl9.0` and smoke-tests a stripped copy of the library
  (`info library`, `clock`).
- `make test` runs in the cook (`LC_ALL=C.UTF-8`: without it two test files exit
  with errors). The pass/fail decision is the `all.tcl: Total ... Failed N`
  line and the `==== NAME FAILED` names, parsed by `recipes/tcl/check-results.sh`;
  the exit code of `make test` is not used. Result: Total 68225, Passed 62387,
  Skipped 5834, Failed 4.
- The four expected failures (`socket_inet-5.1`, `socket_inet-5.3`,
  `socket_inet6-5.1`, `socket_inet6-5.3`) test that a bind to port 1 fails for
  a non-root user. The rMake container allows unprivileged binds to every port,
  so the bind succeeds. Not a tcl problem. A fifth failure (`unixInit-1.1`)
  only needed `/usr/bin/kill`: `util-linux-core` is a buildRequire now.
- Left out: Fedora's `tcl-9.0.0-conf.patch` (needs autoconf, which fc45-devel
  does not have), the bundled libtommath is used (`--with-system-libtommath=no`),
  no dtrace. tclConfig.sh is edited so it does not point into the build
  directory; the private headers go to `/usr/include/tcl-private/{generic,unix}`
  for expect.

**expect.**
- fc45-devel has no autoconf, so `configure` cannot be regenerated: Fedora's
  P1 (pkgpath) and P11 (configure-c99) are left out, as are P100-P106 (they
  regenerate or patch `configure`). The unpatched configure fails under
  gcc 16's default `-std=gnu23` (termios, WNOHANG not found), so configure runs
  with `CC='gcc -std=gnu89'` and make with `CC='gcc -std=gnu17'`. CFLAGS is not
  overridden (that would lose `-fPIC`).
- The first step after the build is the pty check, `expect -c 'spawn true;
  expect eof'`, run in the rMake chroot. It passed (ptys work in the chroot), so
  no BLOCKED. The installed expect is spawn-tested again against the installed
  libexpect. `make test` must report `Failed 0`.
- The library moves from `/usr/lib64/tcl9.0/expect5.45.4/` to `/usr/lib64`,
  with a hand-written `pkgIndex.tcl`. `cryptdir`, `decryptdir` and `autopasswd`
  are removed, as in Fedora's spec.

**dejagnu.**
- The two patches of Fedora (`rhbz460153`, `tcl9`). The recipe runs
  `make check-DEJAGNU RUNTESTFLAGS="--ignore pr48155.exp stats.exp"`, Fedora's
  exclusions, instead of `make check`: `check` first builds a C++ program and
  fc45-devel has no g++. The runtest run itself gives 15 expected passes.

**binutils 2.47.**
- Configured like Fedora's spec (`--enable-shared --enable-plugins
  --enable-64-bit-bfd --with-system-zlib` and so on, the full list is in the
  recipe) with these features off and why: gold (`--disable-gold`: fc45-devel
  has no g++; `dwp` is built with gold), gprofng (`--enable-gprofng=no`: C++,
  and jansson has no devel headers), debuginfod, zstd and xxhash
  (`--with-zstd=no --with-xxhash=no`: libzstd and xxhash are capsules without
  devel headers). The man pages of the Windows tools are removed.
  `MAKEINFO=true` (no texinfo on any label) and there is no perl, so the
  `pod2man` calls of the man page rules fail inside `make` and are not fatal.
- The tarball's own version is `2.47.20260726` (the release branch date), so
  the libraries are `libbfd-2.47.20260726.so` and `libopcodes-2.47.20260726.so`,
  the same names as in the capsule.
- `make -k check-gas check-ld check-binutils` runs in the cook; the three `.sum`
  files are logged. Result (all with the in-chroot gcc 16 and the capsule as/ld):

```
gas.sum       expected passes 1248, unsupported 10
ld.sum        expected passes 1899, unexpected failures 6, expected failures 9,
              untested 25, unsupported 157
binutils.sum  expected passes 283, expected failures 1, untested 3, unsupported 6
```

  Fedora's own aarch64 build (koji task 148374416, binutils-2.47-1.fc45) has no
  failures with gas 1248, ld 2262, binutils 284 passes. The numbers differ for
  ld: 1899 here, with 157 unsupported and 25 untested; the cause was not
  investigated (the C++ compiler is missing, which the gold and plugin tests may
  need). No test failed that is not in the list.
- The six accepted failures, all in `recipes/binutils/expected-fail.txt` with
  their reasons: `ld-aarch64/dt-memtag-mode`, `dt-memtag-stack`, `relr-text-pie`,
  `relr-text-shared` (Fedora's `binutils-ld-default-z-text.patch` adds
  `-z notext` to exactly these tests, and we build with
  `--enable-textrel-check=error` without the patch); `merge4` and `Build
  pr26094-1` (an unaligned `.data` symbol and non-PIC gcc 16 `ldr :lo12:`
  relocations, which Fedora's hardened specs file avoids). Anything else, an
  XPASS, UNRESOLVED or ERROR line, a missing `.sum` or one with no passes fails
  the cook (`recipes/binutils/check-results.sh`).
- Hello world with the installed tools, in the cook, after the install:
  `LD_LIBRARY_PATH=$D/usr/lib64`, `$D/usr/bin/as -o hello-asm.o hello.s`,
  `$D/usr/bin/ld -o hello-asm hello-asm.o`, run: `hello from stage-1 as and ld`;
  `ld` loads `libbfd-2.47.20260726.so` from `$D/usr/lib64` (not the capsule's).
  Then `gcc -B$D/usr/bin/` compiles and runs a C hello (`hello from gcc with
  stage-1 as and ld`); `gcc -print-prog-name=as` and `=ld` both print
  `$D/usr/bin/as` and `$D/usr/bin/ld`.

File lists (`conary rq binutils=LABEL --troves --ls`, 220 files in the capsule,
431 in the source trove): `capsule files 220, source files 431, missing 49,
extra 260`.
- missing `/usr/bin/dwp` and 13 `gold.mo` locale files: gold is off.
- missing 31 `/usr/lib/.build-id/*`: rpm debuginfo bookkeeping.
- missing `/usr/share/licenses/binutils/COPYING*` and
  `/usr/share/doc/binutils/README`: Conary's AutoDoc puts them (and a copy of
  every README, COPYING and similar file of the unpacked tree, bundled zlib and
  intl included) in `/usr/share/doc/binutils-2.47/` (`:supdoc`), which accounts
  for 244 of the 260 extra files. Excluding `:supdoc` is a follow-up with a
  later source count.
- extra, the `-devel` part (no devel capsule): 11 headers in `/usr/include`
  and the static `libbfd.a`, `libopcodes.a`, `libctf.a`, `libctf-nobfd.a`,
  `libsframe.a`.
- the tooldir `/usr/aarch64-unknown-linux-gnu` is removed. Fedora's triplet is
  `aarch64-redhat-linux`; ours is `aarch64-unknown-linux-gnu` (target of the
  configure line); `ld` is a hard link of `ld.bfd`, as in `make install`.

**build-source.sh and commit-source.sh changes.**
- The dry run directory is emptied and then holds the recipe and every other
  file of `recipes/NAME/` (the patches, check scripts and lists the recipe
  adds); before only the recipe was there and an earlier package's files stayed.
- `commit-source.sh` commits those files with the recipe (`cvc add --text`:
  cvc cannot tell `hello.s` from a binary), and keeps them when the package
  already is on the label (the capsule's rpm is still removed).
- `DRY_RUN_ONLY=NAME` dry-runs one package and commits nothing; it logs the job
  troves, the full build log, the `buildreqs from` lines and the `installing`
  blocks, and shows the whole log of a failed job (`QUERY_TAIL`). It does
  nothing for a recipe already on the label.

#### bison and glibc (stage 1)

`toolchain-stage1.txt` now ends `... binutils bison glibc`. Result on
`localhost@warren:1-stage1` (STAGE=1, 2026-12-22), flavor `is: aarch64`, one
source count each, no `:rpm` component:

| package | source | trove | components | rmake build |
|---|---|---|---|---|
| bison | 3.8.2-1 | 3.8.2-1-1 | :runtime :data :devel :devellib :doc :locale :supdoc | dry run 247 s, build 195 s |
| glibc | 2.44-1 | 2.44-1-1 | :lib :runtime :devel :devellib :data :config :locale :supdoc | dry run 899 s, build 894 s |

A second run of the script skips all eleven packages and commits nothing.

**bison.** No capsule label has bison and glibc's configure needs
it. Upstream `bison-3.8.2.tar.xz`, the version of Fedora 45; SHA512 as in
Fedora dist-git's `sources`. No patches, no `--disable-static` (`liby.a` is
static only). `yacc` and its man page are removed as in Fedora;
`bison:runtime` requires `m4:runtime`. `make check`: 776 tests, 377 passed, 0
failed, 399 skipped: 229 C++, 28 Java, 22 D, 95 C tests that need perl, 16
diagnostics tests that need the en_US.UTF-8 locale, 7 that need ruby, 2 that
need xsltproc.

**glibc: source.** `glibc-2.44.tar.xz` from ftp.gnu.org (sha256
`37f600f2...49429cc667`). Fedora builds the release branch snapshot
`glibc-2.44-101-g30ff431b19`, so its SHA512 cannot match, and
sourceware.org/pub/glibc has no 2.44. The second source is the kernel.org
mirror (same bytes), with the GPG signature verified and the contents equal to
the git tag `glibc-2.44`. No patches.

**glibc: deviations from Fedora 45.**
- The release tarball, not the branch snapshot: the branch fixes are absent.
- No `--enable-systemtap` (no `sys/sdt.h`), no annobin, no redhat hardened
  specs or package notes. CFLAGS are `-O2 -g -mbranch-protection=standard
  -fasynchronous-unwind-tables -fstack-clash-protection
  -fno-omit-frame-pointer -mno-omit-leaf-frame-pointer`; `--hash-style=both`
  for the libraries and the loader as Fedora. `--disable-werror` is not needed.
- `--with-headers=/usr/include`, `--enable-kernel=3.2` (aarch64's own minimum
  is higher), `--enable-bind-now`, `--enable-stack-protector=strong`,
  `--enable-fortify-source`, `--enable-memory-tagging`, `--disable-crypt`
  (libxcrypt), `--disable-build-nscd --disable-nscd --disable-sframe
  --disable-profile`.
- Layout as the spec, without a `configparms`: `slibdir=/lib64`,
  `rtlddir=/lib` and `rootsbindir=/sbin` are the defaults; `make
  install_root=` runs with `/bin /lib /lib64 /sbin` as links into `/usr`,
  which are removed afterwards, and `/usr/sbin` is moved to `/usr/bin`. The
  loader path in programs stays `/lib/ld-linux-aarch64.so.1`; the file is
  `/usr/lib/ld-linux-aarch64.so.1` (`FixupMultilibPaths` has an exception, or
  it would move the loader to `/usr/lib64`).
- Removed: `sln`, `share/zoneinfo` (tzdata), `libc_malloc_debug.so` (the link;
  the `.so.0` stays), `mtrace` (a perl script, no label has perl).
- Configuration: `/etc/ld.so.conf` (`include ld.so.conf.d/*.conf`), an empty
  `/etc/ld.so.conf.d`, `/etc/rpc`, an empty `/etc/gai.conf`; the files are in
  `:config`, so local edits survive an update. Not shipped: `ld.so.cache` and
  `aux-cache` (make install's ldconfig writes them; removed),
  `gconv-modules.cache` (Conary runs no iconvconfig scriptlet; iconv reads
  `gconv-modules`), `nsswitch.conf` (make install has none and the glibc
  capsules ship none).
- One locale, `C.utf8` in `/usr/lib/locale`, compiled after the install with
  the new `localedef` and loader (make install does not build it). No
  `locale-archive`, no other locale.
- No message catalogs (no msgfmt), no info manual (no makeinfo).
- Programs and shared libraries are not stripped. Conary's `strip` macro is
  `eu-strip`, which is not in the chroot, and the Strip policy skips it
  without an error; only `.a` and `.o` files are stripped (`strip_archive`,
  `strip -g`). `libc.so.6` is 10951312 bytes (capsule 2304936), `libm.so.6`
  2938264 (803656), `ld-linux-aarch64.so.1` 1273808 (932208). The same holds
  for the other stage-1 packages. Function is not affected; the fix
  (`r.macros.strip = 'strip -g'`) needs a new source count per package.

**glibc: components for Fedora's packages.** `glibc` -> `:lib` (loader,
libraries, gconv modules, crt objects, `libc.so`, C.utf8) and `:config`;
`glibc-common` -> `:runtime` (programs, `ld.so`), `:data` (`share/i18n`) and
`:locale` (`locale.alias`); `glibc-devel` -> `:devel` (headers) and
`:devellib` (static libraries, most `.so` links); `glibc-minimal-langpack` has
no files. `:devel` requires `:devellib` and `:lib`.

**glibc: build roots.** bison 3.8.2, m4, `kernel-headers:devel`,
`binutils:lib` and `binutils:runtime` came from 1-stage1; the binutils capsule
is not in the chroot. `as --version` and `ld --version` give 2.47.20260726
(the 1-stage1 binutils, `/usr/bin`), configure reports ld and bison 3.8.2 ok.
The `glibc`, `glibc-devel`, `glibc-common`, `glibc-minimal-langpack` and
`kernel-headers` capsules are in the chroot too. `/usr/include` held the
stage-1 copy of the kernel headers (`linux/version.h` is 215 bytes, the
capsule's 368; its sha256 `d45e7b85...e2806` is logged). `scsi/scsi.h` and the
other two glibc headers do not overlap with kernel-headers' `scsi/` files.

**glibc: testsuite.** `make -k -j8 check` with `TIMEOUTFACTOR=16` in the cook:
6024 PASS, 264 UNSUPPORTED, 16 XFAIL, no FAIL, XPASS or UNRESOLVED, so
`expected-fail.txt` is empty. The same counts in two dry runs, the dry run of
the real run and the real build. `check-results.sh` also requires 5900 passes,
the "Summary of results" line and a pass in each main directory. xtests are not
run. Fedora's aarch64 log (glibc-2.44-3.fc45) has 6948 PASS, 156 UNSUPPORTED,
16 XFAIL: 816 more tests in total. Compared by the `evaluate-test.sh` names of
its log, 684 of the difference are in stdio-common, where 677 of Fedora's
names are the `-mem` and mtrace tests, which are only built with perl; the
rest is spread over elf, conform, posix, intl, libio, math and others (perl
mtrace tests, C++ header and math tests, and probably msgfmt for intl). Extra
UNSUPPORTED here: malloc 85 (Fedora 42), nss 21 (1), elf 25 (14), debug 10
(0), nptl 15 (8), resolv 6 (0). The cause was not checked test by test;
container tests that need namespaces and huge page variants are likely.

**glibc: program check.** `version.c` is linked in the cook against the crt
files, headers, `libc.so.6` and loader of `%(destdir)s` (not the installed
`libc.so` script, which names `/lib64`, the capsule's copy) and run. It prints
`glibc 2.44` and its maps show `_ROOT_/usr/lib64/libc.so.6` and
`_ROOT_/usr/lib/ld-linux-aarch64.so.1`, no `/usr/lib64/libc.so.6`.

**glibc: files** (`compare-files`, the four capsules against the trove):
`capsule files 611, source files 1502, missing 50, extra 941`. The sonames and
file names of `libc.so.6`, `ld-linux-aarch64.so.1`, `libm.so.6` and the other
libraries match.
- missing: 39 `.build-id` files; `ld.so.cache`, `aux-cache`,
  `gconv-modules.cache`; the 5 licence files (AutoDoc puts them in
  `/usr/share/doc/glibc-2.44`, `:supdoc`); three directories the capsules hold
  empty (`gconv-modules.d`, `i18n/charmaps`, `i18n/locales`), which hold files
  here.
- extra: 604 `share/i18n` files and 247 gconv files (Fedora splits them into
  locale source and `glibc-gconv-extra` packages), 72 `:supdoc` files, and
  files of other Fedora packages: static libraries, `libnsl`, `nss_db`,
  `nss_hesiod`, `libmemusage.so`, `libc_malloc_debug.so.0`, `makedb`,
  `pcprofiledump`, `xtrace`, `/var/db/Makefile`.

**glibc: rpm: provisions.** `rq --deps` of the 137 capsules of a
stage-1 chroot has these `rpm:` requirements on glibc names:

| requirement | required by | provided |
|---|---|---|
| `rtld[GNU_HASH]` | 109 capsules | yes, the loader |
| `glibc` | libstdc++, glibc-common, glibc-devel, langpack | yes, `libc.so.6` |
| `glibc-devel`, `glibc-devel[aarch-64]` | gcc, libxcrypt-devel | yes, `stdio.h` |
| `glibc-common` | glibc | yes, `localedef` |
| `libBrokenLocale/libanl/libmvec/libresolv/libthread_db.so...[64bit]` | glibc-devel | yes, the library |
| `glibc-langpack` | glibc | no: no langpack in the trove |
| `glibc-2.44-3.fc45`, `glibc-common-2.44-3.fc45`, `glibc-langpack-2.44-3.fc45` | the glibc capsules | no: a Fedora build's name |

Also provided: `glibc[aarch-64]`, `glibc-common[aarch-64]`, `glibc-headers`,
`ldconfig` and each versioned library's `rpm: SONAME[64bit](VERSIONS)`; the
cook compares VERSIONS with `readelf -V`. Not provided: every name with a
version or release, `config[glibc]`, `bundled[gnulib]`, the `glibc-langpack`
and `glibc-minimal-langpack` names, `glibc-headers[aarch64]` and
`libpcprofile.so[64bit]` (nothing outside the glibc capsules requires them).

**Note for gcc.** The requirements of gcc, libstdc++ and libxcrypt-devel
are met by the source trove. The capsules `glibc-devel`, `glibc-common` and
`glibc-minimal-langpack` require `rpm: glibc-2.44-3.fc45`, and `glibc` requires
`glibc-common-2.44-3.fc45` and `glibc-langpack-2.44-3.fc45`: a buildRequire of
the bare name `glibc-devel` (or any capsule that drags one in) still brings all
of the capsule glibc back. The gcc recipe names
`glibc:devel` and friends. Since
1-stage1 is ahead of fc45 in the install label path, soname requirements now
resolve to the source glibc, so a chroot can get both; two glibcs share the
paths of `libc.so.6` and the loader (the last installed wins, silently), and a
mixed pair can break every program.

#### gcc (stage 1)

`toolchain-stage1.txt` now ends `... bison glibc gcc`. Result on
`localhost@warren:1-stage1` (STAGE=1, 2026-12-22), flavor `is: aarch64`, one
source count, no `:rpm` component:

| package | source | trove | components | rmake build |
|---|---|---|---|---|
| gcc | 16.2.0-1 | 16.2.0-1-1 | :lib :runtime :devel :devellib :data :doc :supdoc | dry run 1496 s, build 1639 s |

The whole run of `build-source.sh STAGE=1` took 3183 s. A second run skips all
twelve packages and commits nothing (13 s).

**The recipe differs from the label.** After the commit the recipe was changed
in two places, and `gcc:source=16.2.0-1` has neither: the symbol version check
(see rpm: provisions) and a guard against the source gcc in the build chroot
(see Rebuilding gcc). Superseded by stage 2: the guard is now the reverse, and
`build-source.sh STAGE=1` stops at the stage-1 freeze before it builds anything.
16.2.0-1 was accepted as it is on 2026-12-22, without a second source count:
stage 2 builds gcc again, with the working recipe's check.

**Source.** `gcc-16.2.0.tar.xz` from ftp.gnu.org (sha256
`e6738e29...81085c3e`), the newest release on 2026-12-22. Its sha512 matches
`sha512.sum` on gcc.gnu.org and the GPG signature verifies (Richard Guenther,
`13975A70...981C74C7`). Fedora builds `16.2.1-20261029`, a snapshot of the
release branch, so its hash cannot match and the branch fixes are absent. No
patches.

**Configure and make.** Out of tree, `--build`, `--host` and `--target`
`aarch64-unknown-linux-gnu`, `--enable-bootstrap`,
`--enable-languages=c,c++,lto`, then `make bootstrap`. BOOT_CFLAGS are not
changed: stages 2 and 3 are built with gcc's default `-g -O2`. The build log
has `Comparing stages 2 and 3` and `Comparison successful.`; the recipe fails
without both lines, so the committed build passed the same assertion.

rMake's log of the commit build is not kept. The comparison lines, the
testsuite counts and the program output reported below were read from an
earlier full dry run of the same recipe without the `r.Doc` line. For the
committed build they follow only from the cook's assertions: the comparison,
the testsuite minimum and failure list, and the program checks fail the cook.

Deviations from Fedora 45's `gcc.spec` (aarch64):
- The release, not the snapshot; none of Fedora's patches.
- Languages c, c++ and lto only (no fortran, objc, ada, go, d, m2, cobol,
  algol68, jit); no offload targets.
- `--disable-multilib` (Fedora: `--enable-multilib`, ILP32 libraries).
- `--without-isl` (no Graphite; Fedora ships `libisl.so.23`), `--without-zstd`
  (LTO streams use zlib), `--disable-nls` (no message catalogs),
  `--disable-libcc1`, `--disable-libquadmath`, `--disable-libssp`.
- No `--with-build-config=bootstrap-lto`, no `--enable-link-serialization`,
  no profiledbootstrap: the compiler is not LTO or PGO optimised.
- Fedora's `redhat-rpm-config` optflags, hardening specs, annobin and
  `LDFLAGS_FOR_TARGET=-Wl,-z,relro,-z,now` are not used.
- No `--with-bugurl`. `--enable-host-pie --enable-host-bind-now` and default
  PIE are not set (the first two are RHEL only in the spec).
- `MAKEINFO=true`: no info manuals (no label has makeinfo).

**Toolchain of the build.** The compiler is the capsules `gcc`,
`gcc-c++` and `libstdc++-devel` 16.2.1 from fc45-devel, which bring `cpp`,
`libgcc`, `libstdc++`, `libgomp`, `libatomic`, `libasan`, `libubsan` and
`libxcrypt` capsules. binutils, glibc, gmp, mpfr, libmpc and kernel-headers
are the 1-stage1 troves; `zlib-ng-compat` is the source trove on fc45. The
`installing` blocks of the job list no glibc, binutils, gmp, mpfr, libmpc or
kernel-headers capsule, and the recipe stops the cook if one is installed.
`libxcrypt-devel` (which requires the capsule glibc) is not needed.

**Rebuilding gcc.** The above holds for the first build, made when 1-stage1 had
no gcc. Now the resolver adds the source `gcc` (:runtime, :devel, :devellib,
:lib, :data) to the chroot next to the capsule: the `gcc-c++` capsule requires
`rpm: gcc` and the `gcc` capsule `rpm: cpp` and `rpm: libgcc`, the source trove
provides these, and 1-stage1 is ahead of fc45-devel. Naming the label in
buildRequires (`gcc=@bootstrap:fc45-devel`) does not change that. The two
compilers own the same paths and the source one was the `gcc` that ran. The
recipe then stopped such a cook (`conary query gcc:runtime`). Superseded by
stage 2: the recipe now requires `gcc:runtime` of 1-stage1 as its compiler and
refuses the capsules, so any rebuild of gcc is made by the stage-1 gcc.

**Packaging.**

| component | contents | Fedora packages |
|---|---|---|
| :lib | libgcc_s, libstdc++, libatomic, libgomp, libitm, libasan, libubsan, libtsan, liblsan, libhwasan | libgcc, libstdc++, libatomic, libgomp, libasan, libubsan (and libitm, libtsan, liblsan, libhwasan) |
| :runtime | gcc, g++, cc, c++, cpp, `/usr/lib/cpp`, gcov*, cc1, cc1plus, lto1, collect2, crt objects, plugin tool | gcc, gcc-c++, cpp |
| :devel | C, C++, sanitizer, OpenMP and plugin headers | gcc, libstdc++-devel, gcc-plugin-devel |
| :devellib | libgcc.a, libstdc++.a, libsupc++.a, the other static libraries, `.so` links and scripts, spec files | gcc, libstdc++-devel, libstdc++-static |
| :data | libstdc++ gdb printers | libstdc++ |
| :doc, :supdoc | man pages, two info files; README, NEWS, licences | gcc, cpp |

`:lib` requires no compiler part, so the runtime libraries can be installed
alone. `gcc:runtime` requires `gcc:devel`, `gcc:devellib`, `gcc:lib`,
`binutils:runtime`, `glibc:devel`, `glibc:devellib` and `kernel-headers:devel`.
c89 and c99 (Fedora shell wrappers) are not shipped.

**Stripping.** The recipe sets `r.macros.strip = 'strip -g'` and strips
libexec itself (the Strip policy does not look there): debug information is
removed, symbol tables stay, static libraries keep their symbols. Sizes in
bytes, capsule then trove: cc1 40668464 / 44778696, cc1plus 43720496 /
47678664, lto1 39278424 / 43202704, gcc 1485704 / 2645560, libstdc++.so.6
2760936 / 3355536, libasan.so.8 1615632 / 1880968, libgcc.a 3332192 /
3204760. Fedora strips fully and moves the debug data to debuginfo packages.

**Testsuite.** In the cook, 30 and 10 minute limits: `check-gcc
RUNTESTFLAGS=execute.exp` (24628 expected passes, 67 unsupported) and
`check-gcc-c++ RUNTESTFLAGS=dg.exp=eh/*` (884 passes, 41 unsupported). No
FAIL, XPASS, UNRESOLVED or ERROR, so `expected-fail.txt` is empty; the cook
requires 24000 and 850 passes. Not run: the rest of the gcc and g++
testsuites (including all compile, diagnostic, optimisation, sanitizer and LTO
tests) and the libstdc++, libgomp, libatomic, libitm and libgcc testsuites.

**Program checks.** In the cook the installed gcc and g++ compile and run
`hello.c` and `hello.cc` (vector, iostream, a thrown exception) with cc1,
cc1plus, headers, libstdc++.so.6 and libgcc_s.so.1 of `%(destdir)s`.

After the commit, `check-stage1-chroot.sh` assembles a root with
`conary update gcc=localhost@warren:1-stage1 filesystem --resolve`, refuses
any toolchain capsule (`source_state.py refuse-toolchain-capsules`, the deny
pattern of `build-roots.md`) and compiles and runs the same two programs in a
chroot, also with `-static-libstdc++ -static-libgcc` and `-static`:

```
devenv/run --root env REPO_MODE=hosted bash /distro/check-stage1-chroot.sh --force
```

The root has 17 troves: binutils, gcc, glibc, gmp, kernel-headers, libmpc and
mpfr from 1-stage1, and fedora-gpg-keys, fedora-release, fedora-release-common,
fedora-release-identity-basic, fedora-repos, filesystem,
redhat-systemd-presets, redhat-systemd-presets-common, setup and
zlib-ng-compat from fc45. `conary update` exits 1 there with `error:
/sbin/ldconfig is not available` (no `glibc:runtime`); the script accepts
exactly that error and no other.

**rpm: provisions.** Provided, each also as `[aarch-64]`: `gcc`, `cpp`,
`libgcc`, `libgomp`, `libatomic`, `libasan`, `libubsan`; and `SONAME[64bit]`
with symbol versions for libasan.so.8, libatomic.so.1, libgcc_s.so.1,
libgomp.so.1 and libubsan.so.1. The recipe compares these versions with
`readelf` in the cook. In the committed 16.2.0-1 that comparison is not
enforced: its `bad=1` was set in a pipeline subshell and lost, so a mismatch was
only printed. The dry run's log shows the five libraries with the expected
versions and no mismatch line. The fixed step, run on the libraries of the
committed `gcc:lib` with the real `readelf`, passes, and fails with a wrong
version in the list. It has not run in a cook. This
covers every unversioned requirement the capsules have on these names except
those below. Not provided:
- `libstdc++`, `libstdc++[aarch-64]`, `libstdc++-devel`, `libstdc++.so.6[64bit]`
  (required by the `gcc-c++` and `libstdc++-devel` capsules): Conary cannot
  parse an `rpm:` name with a `+`. A stage-2 build that drops those two
  capsules is not affected.
- `gcc-c++`: the same limit; nothing requires it.
- every name with a Fedora version or release (`gcc-16.2.1-3.fc45`,
  `cpp-16.2.1-3.fc45`, `libgomp-16.2.1-3.fc45`, ...), so the capsules that
  require them keep requiring each other.
- nothing for libtsan, liblsan, libitm or libhwasan: no capsule requires them.

**Files** (`compare-files`, the capsules gcc, cpp, gcc-c++, libstdc++-devel,
libstdc++, libgcc, libgomp, libatomic, libasan and libubsan against the trove,
`aarch64-redhat-linux` read as `aarch64-unknown-linux-gnu`): `capsule files
1193, source files 1627, missing 238, extra 672`.
- missing: 29 `.build-id` files; 43 locale files; 108 doc, 10 licence and 6
  info files (the licence texts are in `/usr/share/doc/gcc-16.2.0`); 8 files
  of `/usr/share/gcc-16` and 2 of `/usr/share/gdb` (all Python bytecode);
  `c89`, `c99`, `libisl.so.23`, `rpmver`, `/usr/libexec/getconf/default`;
  `/lib64/libgcc_s-16-20261029.so.1` (ours is `/usr/lib64/libgcc_s.so.1`).
- missing, moved: the static libraries, `.so` links and spec files that Fedora
  keeps in `/usr/lib/gcc/aarch64-redhat-linux/16` are in `/usr/lib64` here
  (gcc's own layout).
- missing, matters later: `/usr/lib64/bfd-plugins/liblto_plugin.so`. Plain
  `ar`, `nm` and `ranlib` do not load the LTO plugin without it; use
  `gcc-ar`, `gcc-nm` and `gcc-ranlib` for LTO static libraries.
- extra: 613 plugin headers, the triplet names of `gcc-ar`, `gcc-nm` and
  `gcc-ranlib`, `gtype.state`, `gengtype`, the sanitizer and libitm files of
  Fedora packages not compared, three man pages (fsf-funding, gfdl, gpl),
  `libitm.info` and the 7 files of `/usr/share/doc/gcc-16.2.0`.

**For stage 2.**
- A bare `gcc` in buildRequires now resolves to this trove (1-stage1 is ahead
  of fc45-devel), while the `gcc-c++` capsule requires
  `gcc-16.2.1-3.fc45`. Recipes of stage 2 have to name the source components
  and not ask for `gcc-c++`: with it the source gcc and the capsule gcc both
  land in the chroot (Rebuilding gcc above).
- A recipe that names the capsule `glibc-devel` still pulls in the capsule
  glibc (above).
- `check-stage1-chroot.sh` shows the deny check to reuse.

#### Stage 2: the toolchain rebuilt by the stage-1 toolchain

`toolchain-stage2.txt`, in build order:

| Name | Label |
|---|---|
| kernel-headers | `localhost@warren:1-devel` |
| m4 | `localhost@warren:1-devel` |
| gmp | `localhost@warren:1` |
| mpfr | `localhost@warren:1` |
| libmpc | `localhost@warren:1-devel` |
| binutils | `localhost@warren:1-devel` |
| glibc | `localhost@warren:1` |
| gcc | `localhost@warren:1` |

tcl, expect, dejagnu and bison are not rebuilt: they are build tools only. Commands, from the
conary checkout:

```
devenv/run-rmake --root env REPO_MODE=hosted STAGE=2 DRY_RUN_ONLY=NAME \
    RMAKE_BUILD_TIMEOUT=14400 bash /distro/build-source.sh /distro/work
devenv/run-rmake --root env REPO_MODE=hosted STAGE=2 \
    RMAKE_BUILD_TIMEOUT=14400 bash /distro/build-source.sh /distro/work
```

**Build-root check.** On the dry run, before the source commit, and on the real
job, before `rmake commit`, `STAGE=2` reads the `installing N of M:` blocks of
the job (top-level troves and components), prints them, and runs
`source_state.py refuse-toolchain-capsules FILE --allow libxcrypt`. It stops
the script, committing nothing, when a toolchain name comes from a
`localhost@bootstrap:` label or when no toolchain trove from 1-stage1 is
listed. The deny set and the libxcrypt exception are in `build-roots.md`.
Positive control against real rMake: a dry run of a copy of the m4 recipe that
asks for `glibc-devel` was refused:

```
source_state: toolchain capsules: glibc-common=localhost@bootstrap:fc45,
  glibc-devel=localhost@bootstrap:fc45-devel,
  glibc-minimal-langpack=localhost@bootstrap:fc45, glibc=localhost@bootstrap:fc45,
  kernel-headers=localhost@bootstrap:fc45-devel,
  libxcrypt-devel=localhost@bootstrap:fc45-devel
build-source: m4: the build root of the dry run is not free of the Fedora
  toolchain; nothing is committed
```

**Recipes.** Every recipe of the eight now names components of the source
troves (`gcc:runtime`, `gcc:devel`, `gcc:devellib`, `gcc:lib`,
`glibc:runtime`, `glibc:lib`, `glibc:devel`, `glibc:devellib`,
`binutils:runtime`, `binutils:lib`, `kernel-headers:devel`) instead of `gcc`,
`gcc-c++`, `libstdc++-devel`, `glibc-devel` and `binutils`, and logs the
compiler, assembler, linker, libc trove and the checksum of `libc.so.6` before
it builds. Other changes:

| Package | Change besides the build requirements and the log step |
|---|---|
| kernel-headers | `AutoDoc` excludes everything below the top directory (`:supdoc` holds COPYING and README) |
| m4 | `strip -g`; configure variable `ac_cv_func_posix_spawn_file_actions_addchdir=yes` (below) |
| gmp | `strip -g`; `AutoDoc` excludes the mpn READMEs |
| mpfr, libmpc | `strip -g` |
| binutils | `strip -g`; `merge4` and `Build pr26094-1` removed from `expected-fail.txt` (they pass with the stage-1 gcc) |
| glibc | `strip -g` |
| gcc | the guard is reversed: the compiler must be `gcc:runtime` 16.2.0 of 1-stage1, and no `gcc`, `cpp`, `gcc-c++` or `libstdc++-devel` capsule may be installed |

No configure or compiler flag of a package changed besides the m4 variable.
gmp's header still gives the missing `gcc-c++` capsule as the reason for no
`--enable-cxx`. That held for stage 1 only; g++ is in the stage-2 chroot, and
the option stays off so that both stages are configured alike. The comment was
corrected when gmp was rebuilt for branch protection.

**m4 and posix_spawn.** 1-stage1's glibc is built with its own kernel-headers
and headers of glibc 2.44, whose `spawn.h` redirects
`posix_spawn_file_actions_addchdir` to the `_np` symbol. gnulib decides the
function is missing and replaces it with a wrapper that, after the redirect,
calls itself; `make check` hangs in `test-posix_spawn_file_actions_addchdir`.
Stage 1 was not affected because the fc45-devel `glibc-devel` capsule's header
has no such redirect. Any later package that uses gnulib's posix_spawn modules
needs the same variable.

**Result (2026-12-22).** One source count and one binary per name, no `:rpm`
component, nothing else on either label. A second `STAGE=2` run skipped all
eight in 12 s. The trove list of 1-stage1 (99 lines) is unchanged.

| Binary | Label | Components | Dry run / commit build (s) | Troves in the chroot |
|---|---|---|---|---|
| kernel-headers=7.3.3-1-1 | 1-devel | devel, supdoc | 375 / 532 | 272 |
| m4=1.4.21-1-1 | 1-devel | doc, locale, runtime, supdoc | 331 / 167 | 274 |
| gmp=6.3.0-1-1 | 1 | devel, devellib, doc, lib, supdoc | 111 / 223 | 276 |
| mpfr=4.2.2-1-1 | 1 | devel, devellib, doc, lib, supdoc | 119 / 308 | 276 |
| libmpc=1.4.1-1-1 | 1-devel | devel, devellib, doc, lib, supdoc | 197 / 73 | 278 |
| binutils=2.47-1-1 | 1-devel | devel, devellib, doc, lib, locale, runtime, supdoc | 449 / 308 | 286 |
| glibc=2.44-1-1 | 1 | config, data, devel, devellib, lib, locale, runtime, supdoc | 1328 / 1571 | 279 |
| gcc=16.2.0-1-1 | 1 | data, devel, devellib, doc, lib, runtime, supdoc | 1710 / 1700 | 292 |

The whole run took 9679 s; the times include waiting for rMake's dispatcher on
a loaded host. Every job's chroot had `gcc:runtime`, `binutils:runtime` and the
one `glibc` of 1-stage1; make and tar came from fc45-devel, and the only
toolchain-named capsule was libxcrypt. Each build log records gcc 16.2.0, as
and ld 2.47.20260726 and `libc.so.6` with SHA-256 `08f31310...e55d`.

| Testsuite | Stage 1 | Stage 2 |
|---|---|---|
| m4 | 382: 311 pass, 71 skip | the same |
| gmp | 178: 177 pass, 1 skip | the same |
| mpfr, libmpc | 198 pass, 75 pass | the same |
| gas | 1248 pass, 10 unsupported | the same |
| ld | 1899 pass, 6 unexpected, 9 xfail, 25 untested, 157 unsupported | 2271 pass, 4 unexpected, 13 xfail, 3 untested, 156 unsupported |
| binutils | 283 pass, 1 xfail, 3 untested, 6 unsupported | the same |
| gcc execute.exp | 24628 pass, 67 unsupported | the same |
| g++ eh | 884 pass, 41 unsupported | the same |
| glibc | 6024 PASS, 264 UNSUPPORTED, 16 XFAIL | 6074 PASS, 202 UNSUPPORTED, 16 XFAIL |

No testsuite has a failure outside its expected-fail list. ld and glibc run
more tests because g++ is in the chroot. gcc's bootstrap comparison succeeded,
and its symbol version check ran in a cook for the first time and passed. Its
output, the versions read from the built libraries:

```
libasan.so.8:
libatomic.so.1: LIBATOMIC_1.0 LIBATOMIC_1.1 LIBATOMIC_1.2
libgcc_s.so.1: GCC_11.0 GCC_13.0.0 GCC_14.0 GCC_14.0.0 GCC_16.0 GCC_3.0
  GCC_3.3 GCC_3.3.1 GCC_3.4 GCC_3.4.2 GCC_3.4.4 GCC_4.0.0 GCC_4.2.0
  GCC_4.3.0 GCC_4.5.0 GCC_4.7.0 GCC_7.0.0 GLIBC_2.0
libgomp.so.1: GOACC_2.0 GOACC_2.0.1 GOACC_2.0.2 GOMP_1.0 GOMP_2.0 GOMP_3.0
  GOMP_4.0 GOMP_4.0.1 GOMP_4.5 GOMP_5.0 GOMP_5.0.1 GOMP_5.1 GOMP_5.1.1
  GOMP_5.1.2 GOMP_5.1.3 GOMP_6.0 GOMP_6.0.1 GOMP_PLUGIN_1.0 GOMP_PLUGIN_1.1
  GOMP_PLUGIN_1.2 GOMP_PLUGIN_1.3 GOMP_PLUGIN_1.4 OACC_2.0 OACC_2.0.1
  OACC_2.5 OACC_2.5.1 OACC_2.6 OACC_2.6.1 OMP_1.0 OMP_2.0 OMP_3.0 OMP_3.1
  OMP_4.0 OMP_4.5 OMP_5.0 OMP_5.0.1 OMP_5.0.2 OMP_5.1 OMP_5.1.1 OMP_5.2
libubsan.so.1:
```

**Requirements.** `conary update --resolve --test` with the install label path
`:1 :1-devel fc45` resolves all eight (with `zlib-ng-compat` from fc45): no
requirement of the stage-2 troves needs 1-stage1.

**Files against stage 1** (`compare-files` and `rq --lsl`). The paths, modes,
owners and link targets are equal, except:

- kernel-headers: 133 READMEs less under `/usr/share/doc`.
- gmp: 35 READMEs less under `/usr/share/doc`.
- Sizes: stage 1 was not stripped (gcc apart) and stage 2 is (`strip -g`):
  m4 979192 to 240560 bytes for `/usr/bin/m4`, `libc.so.6` 10951312 to
  2190416, `libgmp.so` 2299920 to 523856, `ld.bfd` 5747616 to 2719104. 27
  files of binutils and 306 of glibc differ in size (ELF objects, static and
  shared libraries). gcc's 1627 files have the same sizes in both stages.
  Contents were not compared byte for byte here; see "Self-hosting proof".

**Branch protection is lost in stage 2 (solved).** The first stage-1 gcc was
built by Fedora's capsule compiler without branch protection for anything gcc
builds for the target: its libraries and also `crtbegin*.o` and `crtend*.o`.
The linker keeps the AArch64 BTI/PAC/GCS property only if every input has it,
so no program linked by stage 1's gcc was marked, not even with
`-mbranch-protection=standard`, glibc's configure answered "no" for BTI and
GCS, and nothing in stage 2 was marked. Fedora's `libgcc.a` carries the
property as a note on 125 of 398 objects; the other 273, the C objects, carry
it in `.ARM.attributes`, so all 398 are marked and counting notes alone
understates it. See "Branch protection" below.

### Branch protection (2026-12-22)

gcc is configured with `--enable-standard-branch-protection`. The option makes
the compiler mark what it emits by default, for every program it compiles and
for its own target libraries. Nothing forces the property onto unmarked code
(no `-z force-bti`, no `-z gcs=always`).

**Order.** The compiler has to be rebuilt first, then everything it compiles:

1. `STAGE=1 STAGE1_REBUILD=gcc` with `DRY_RUN_ONLY=gcc`, then without it: gcc
   alone gets a second source count on `:1-stage1`. It is built by the first
   stage-1 gcc; the three-stage bootstrap makes the result independent of that.
2. `STAGE=2 DRY_RUN_ONLY=NAME` for each of the seven compiled packages, then one
   `STAGE=2` run. kernel-headers has no compiled file and is not rebuilt.

Each got one new source count: gcc 16.2.0-2 on `:1-stage1`; gcc 16.2.0-2,
glibc 2.44-2, gmp 6.3.0-2, mpfr 4.2.2-2 on `:1`; m4 1.4.21-2, libmpc 1.4.1-2,
binutils 2.47-2 on `:1-devel` (binaries `-2-1`). tcl, expect, dejagnu and bison
on `:1-stage1`, and the first stage-1 gcc count, stay unmarked: they are build
tools or superseded. A second `STAGE=2` run skipped all eight (10 s) and a
second `STAGE=1 STAGE1_REBUILD=gcc` run committed nothing (2 s).

| Build | Dry run / job (s) |
|---|---|
| gcc on 1-stage1 (run: 2917 s) | 1414 / 1485 |
| m4 | 146 / 90 |
| gmp | 74 / 75 |
| mpfr | 90 / 88 |
| libmpc | 46 / 45 |
| binutils | 259 / 258 |
| glibc | 928 / 933 |
| gcc | 1433 / 1529 |

The `STAGE=2` run took 6058 s. Every chroot, dry runs included, had
`gcc:runtime` 16.2.0-2-1 from `:1-stage1` for the seven stage-2 packages.

**The check.** Each of the seven recipes runs `check-branch-protection.sh` (the
same file in each recipe directory) on its destdir: every installed ELF program
and shared library must have BTI, PAC and GCS in its property note, except the
files named with a reason in an exceptions file. gcc also checks every member
of `libgcc.a` and `libgcc_eh.a` and the crt objects (by note or attributes),
and that a C and a C++ program linked by the installed gcc are marked. glibc
fails unless configure answers "yes" for BTI and for GCS.

| File | Before | After |
|---|---|---|
| `libc.so.6`, `ld-linux-aarch64.so.1` | none | BTI PAC GCS |
| `libgcc_s.so.1`, `libstdc++.so.6` | none | BTI PAC GCS |
| `libgmp.so.10`, `libmpfr.so.6`, `libmpc.so.3` | none | BTI PAC GCS |
| `gcc`, `cc1`, `ld.bfd`, `as`, `m4` | none | BTI PAC GCS |
| C, C++, shared and static test programs (6) | 0 marked | 6 marked |
| `libgcc.a` (398 objects) | 0 | 125 by note, 273 by attributes |
| `libgcc_eh.a` (12 objects) | 0 | 5 by note, 7 by attributes |

Checked files per package: gcc 36 (34 marked, 2 exceptions), glibc 292,
binutils 22, one each for m4, gmp, mpfr and libmpc, all marked. gcc, `cc1` and
`ld` are marked because a gcc built by the rebuilt stage 1 links them with
marked crt files and libraries, and its bootstrap compiles them with marking on.

**Exceptions** (both in gcc):

- `libhwasan.so.0`: not marked. libsanitizer links
  `hwasan_setjmp_x86_64.o`, which has no code on AArch64 and no property note,
  and one such input drops the marking of the whole library.
- `libitm.so.1`: BTI and PAC, no GCS. `libitm/config/aarch64/sjlj.S` declares
  only those two: `GTM_longjmp` leaves the frames of a transaction with `br
  x30` without popping the guarded control stack.

**gmp.** Its arm64 assembly had no property note and no landing pads.
`gmp-arm64-bti.patch` is the two `mpn/arm64` hunks of Fedora's patch by Bill
Roberts, Arm (rpms/gmp f45, commit `31c0c024...`; LGPLv3+ or GPLv2+, as gmp),
plus the GCS bit. The recipe writes the compiler's feature macros in front of
`config.m4`, so they are defined before `arm64-defs.m4` uses them, and checks
that every assembly function starts with `bti c`, `paciasp` or `pacibsp`. GCS
was claimed only after reading the assembly for returns that do not match a
call: `invert_limb` is reached by `bl` from `divrem_1`, the internal `bl` in
popcount and hamdist keeps `x30` in `x8` and returns normally, and there is no
`br` or `blr`. The comment in `gmp.recipe` about `--enable-cxx` is corrected.

**Does it run.** The container's CPU reports BTI and pointer authentication
(HWCAP2 BTI; `paca`, `pacg`), not GCS, on kernel 7.0.14-linuxkit. The
kernel enforces BTI: a program marked BTI that calls, through a pointer, an
assembly function without a landing pad is killed by SIGILL (rc 132), and the
same program built with `-mbranch-protection=none` exits 0. The testsuites and
the programs therefore ran under BTI, and **GCS marking was checked only
statically**. No testsuite or program raised
SIGILL. The committed `:1` and `:1-devel` packages were installed in a scratch
root (with bash, coreutils, sed, grep, gawk and findutils from fc45), and C,
C++, static and shared-library programs built there ran.

**Testsuites.** m4, gmp, mpfr, libmpc, binutils and gcc report the same counts
as in the table above. gmp: 177 pass, 1 skip. glibc: 6095 PASS, 243
UNSUPPORTED, 16 XFAIL (before: 6074, 202, 16): both changes are in
`misc`. The 21 more that pass match the 21 `tst-bti-*` tests that glibc's
aarch64 Makefile adds when the toolchain supports BTI, and the 41 more
unsupported fit its GCS tests, which this CPU cannot run. That is read from the
Makefile; the build log has no result per test. No failure is outside an expected-fail list.

**Installing with conary.** `conary update --resolve --test` with the install
label path `:1 :1-devel fc45` resolves all eight. The real install of them
into an empty root failed with `FileNotFoundError` in conary's `tmpDir` in three
of three runs, and worked with `threaded False` in the conary configuration. The
cause was in conary: rpm calls `chroot()` for the whole process while it
installs a capsule, and conary's download thread then lost its temporary
directory. Fixed in conary `edfa8476b` (2026-12-23): the thread has a root of its
own, and where the kernel or the container refuses that (`devenv/run`), such an
install runs without threads. `conary update` still exits
1 with the one line `/sbin/ldconfig is not available`.

### Self-hosting proof (2026-12-23)

Stage 1 against stage 2, and rMake building C with
`:1` and `:1-devel` in place of `fc45-devel`. Nothing was committed to a Warren
or bootstrap label.

#### Method (compare_stages.py)

`compare_stages.py ROOT_A ROOT_B` compares two installed roots of one package:
file list, type, mode, link target and contents (not owners or times). Files
with equal bytes are equal. ELF files and ar members that differ are compared
section by section, with the program headers, after removing only what its
header names; each removal is listed with the files where it hid a difference.
Moved section offsets are named as `layout`; a non-zero byte outside every
section, or a byte difference none of these explains, is a difference. Symbol
tables are removed from linked programs and libraries only. A missing tool, an
unreadable file or an empty root is exit 2, never a match.

The roots are scratch roots filled with `conary update NAME:COMP=LABEL/VERSION
--no-deps --root R` for every component (`threaded False`), with
`var/lib/conarydb` and `var/log/conary` excluded. The root's trove list is
checked against the request, not conary's exit status.

#### gcc: 1-stage1 16.2.0-2-1 against :1 16.2.0-2-1

All eight components, 1726 paths: 1707 identical, 17 equal after normalisation,
2 different.

| Difference | Files | Cause |
|---|---|---|
| ar member date | 15 static libraries | binutils is configured with `--enable-deterministic-archives=no` |
| `.note.gnu.build-id` | `cc1`, `cc1plus` | a hash of the file, so it follows the next row |
| 16 bytes of `.rodata`: `executable_checksum` | `cc1`, `cc1plus` | below |
| contents | `gcc-16.2.0-log.bz2`, `-xml.bz2` (`:debuginfo`) | the cook's own logs: label, hostname, times, `/proc` maps addresses and inodes, and which 1-stage1 gcc count compiled it (1-1 for stage 1, 2-1 for `:1`) |

The two build logs are the only paths reported (exit 1). They are records of the
cook, not binaries.

`executable_checksum` is located by symbol (cc1 `0x21bcb90`, cc1plus
`0x2414e30`); all 16 bytes differ and no other byte of `.rodata` does.
`gcc/genchecksum.cc` is an MD5 of its input files from byte 16 on.
`c/Make-lang.in` and `cp/Make-lang.in` give it the front-end objects,
`libbackend.a`, `libcommon-target.a`, `libcommon.a` and the other library
archives (stage 3 copies stage 2's result). gcc's `AR_FLAGS = rc` has no `D`,
and this `ar` records dates by default. Experiment: genchecksum built from the
tarball, run over an archive made by the `:1-devel` `ar` from the same two
objects 2 s apart, gave two different sums with `rc` and the same sum with
`rcD`. So the checksum differs between any two builds, whatever the host
compiler.

#### binutils: direct comparison proves nothing

`1-stage1` 2.47-1-1 was built by the Fedora gcc 16.2.1, without branch
protection and unstripped; `:1-devel` 2.47-2-1 by the Warren gcc, marked and
stripped. 569 paths: 540 identical, 29 different (16 programs, 5 shared
libraries, `libdep.so`, the members of 5 archives, 2 build logs). `as` is
3619104 bytes against 1321144, `.text` 0x4c00c against 0x4eb3c; `ld.bfd`
5747616 against 2784744, `.text` 0x610e4 against 0x64168.

**binutils is therefore proven by a fixed point, not by equality with stage 1.**

#### Fixed-point builds

A throwaway copy of the Warren tree in the container, never the working tree:

- stage-2 install label path: tools, `:1`, `:1-devel`, `1-stage1`, `fc45`,
  `fc45-devel`;
- stage-2 build labels: `localhost@warren:fixedpoint-none`, which holds
  nothing, so that the recipe counts as new and gets a dry run;
- the root check with `--require-label` for `:1` and `:1-devel`;
- both commit calls replaced by `die`.

Run as `STAGE=2 DRY_RUN_ONLY=NAME KEEP_DRY_CHANGESET=FILE build-source.sh`.
Both chroots had gcc and glibc from `:1`, binutils from `:1-devel`, no
toolchain trove of `1-stage1`, `gcc`, `as` and `ld` of those versions, and the
`libc.so.6` of `:1` (sha256
`5d33a68eb683dc0386613850c96c51e8fe82508338ddd6b31743f108ca4cc4e1`). m4 took
105 s, binutils 294 s. The changeset was installed without `:debuginfo` and
compared with the `:1-devel` package:

| Package | Paths | Identical | Equal after normalisation | Different |
|---|---|---|---|---|
| m4 1.4.21-2-1 | 107 | 106 | 1 | 0 |
| binutils 2.47-2-1 | 564 | 543 | 21 | 0 |

The normalisations: ar member date (5 archives of binutils);
`.note.gnu.build-id` and `.comment` (16 programs of binutils, `m4`). The label's
programs carry `GCC: (GNU) 16.2.1 20261029 (Red Hat 16.2.1-3)` and
`GCC: (GNU) 16.2.0`, the new ones only the second: the label's packages were
linked with `1-stage1`'s crt objects, which the Fedora gcc compiled. No code,
data, dynamic section or other note differs. The binutils testsuite counts are
those of the label build (1248, 2271 with 4 listed failures, 283).

#### rMake's e2e with Warren's toolchain

`E2E_TOOLCHAIN=warren` (rMake `rmake_test/e2e/driver.sh`, hosted mode only)
puts `:1` and `:1-devel` before `fc45` and `fc45-devel` and builds
`hello-warren.recipe`, which names components as the stage-2 recipes do.
`source_state.py refuse-toolchain-capsules --require-label` refuses a toolchain
trove of any other label (libxcrypt's fc45 capsule excepted), before the
commit. 23 tests passed on the first run (89 s), hello 1.0-38-1. The chroot's
280 troves held these toolchain builds, one of each:

| Trove | From |
|---|---|
| gcc (with cpp) 16.2.0-2-1 | `localhost@warren:1` |
| glibc 2.44-2-1 | `localhost@warren:1` |
| gmp 6.3.0-2-1, mpfr 4.2.2-2-1 | `localhost@warren:1` |
| binutils 2.47-2-1, libmpc 1.4.1-2-1 | `localhost@warren:1-devel` |
| kernel-headers 7.3.3-1-1 | `localhost@warren:1-devel` |
| libxcrypt 4.5.2-1-1 (runtime capsule, for python3 and coreutils) | `localhost@bootstrap:fc45` |

No trove of `1-stage1`; make, patch, tar and the like from `fc45-devel`. The
committed hello, installed with `:1`'s `glibc:lib` into a scratch root, printed
`hello from rmake` there and is marked BTI, PAC and GCS. GCS is checked only
statically: this CPU has no GCS. The password, TLS, wrong-CA and unchanged-label
checks ran in this mode too, and every version on the four `localhost@warren:`
labels was the same before and after.

Then the default hosted mode once (19 passed, 4 Warren-only skipped, hello
1.0-39-1) and the local e2e once (8 passed). Two hello counts in all. The first
start of the day stopped before any repository access, because
`/build/rmake-e2e` did not exist and the driver creates it as root; it was
recreated as the invoking user.

Trove lists of all eight labels, before and after: only `localhost@rmake:e2e`
(hello 1.0-38 and 1.0-39) and `localhost@rmake:support`
(conary `2.5.9_git5ae10fcda5e0`, because the conary checkout had moved) differ.

### The boot proof with the toolchain on its labels (2026-12-23)

The bootable system still holds the fc45 capsules and none of the
source-built toolchain. Only stages that commit nothing were run:

    ./run-proof.sh --repo hosted --from root

| Stage | Result |
|---|---|
| `root` | `group-bootstrap=fc45_1af4f4bbd959-1-1` installed in an empty root, 225 troves, all 5 checks passed (66 s) |
| `image` | all checks passed (201 s) |
| `boot-qemu` | `OK troves=225`, no failed unit, powered off by itself (110 s) |
| `boot-lima` | `OK troves=225`, `conary query` lists 225, no failed unit (22 s) |

`check-conary.sh` passed as well. The version lists of the eight labels were the
same before and after `root`, `image` and `check-conary.sh`; the boots do not
use the repository. Not run: `repo`, `conary`, `source` and `group`, which can
commit, and `fetch` and `recipes`, which would move the manifest to newer Fedora
packages than the group holds.

What the runs showed:

- qemu 11.2 renamed `edk2-arm-vars.fd`; `boot-vm.sh` takes either name.
- A login shell on the serial console can write a terminal query in front of the
  result line, which hid it in one of five qemu boots. `boot_check.py` now
  strips terminal control sequences.
- The qemu boots took 49 to 106 s to the result line instead of 12 to 14 s. qemu
  writes the serial log one byte at a time, and on a host with a busy disk each
  write took 0.4 to 1 ms. One boot had not powered off after the 60 s allowed;
  `SHUTDOWN_WAIT=180` was set for the last run.
- In one Lima boot cloud-init started before the D-Bus broker and logged `Failed
  to set the hostname`. The next boots did not.

## The devel label (commit-devel.sh)

`devel/manifest-devel.tsv` is the one pinned list of the capsules on
`localhost@bootstrap:fc45-devel`: the toolchain of rMake's end-to-end test (17
names, `glibc-devel` pinned to the version-release of the runtime glibc on
fc45, Fedora's signed build from Koji; re-pin it whenever the runtime glibc
moves, `commit-devel.sh` refuses to commit otherwise), the C++ compiler that
builds the stage-1 gcc (`gcc-c++` and `libstdc++-devel`, added 2026-12-22, the
same Fedora build as the `gcc` capsule; stage 2 must not use them), the closure
of cmake on top of fc45 and the toolchain (`cmake`, `cmake-data`,
`cmake-filesystem`, `emacs-filesystem`, `jsoncpp`, `libuv`, `rhash`,
`vim-filesystem`) and what chrony is built with (`libcap-devel` and
`libseccomp-devel`, added 2026-12-25, each the Fedora build of its runtime
capsule on fc45; their `pkg-config` is on fc45 too).
`commit-devel.sh WORKDIR` (hosted mode, as the owner of `/build`) refuses a name
that is on fc45, checks every rpm against its sha256 and Fedora's signature before
the first commit (a capsule on a label cannot be removed), then runs
`make-capsules.py` and `commit-capsules.sh` and verifies that the label holds
exactly the manifest. rMake's `prep-hosted-toolchain.sh` is a wrapper around it.

## How Conary calls tag handlers (tests/test_tag_handler_calls.py)

The service handlers (sysusers, tmpfiles, units) depend on what Conary tells a
tag handler. These tests settle it with the real client: `tests/scratch_conary.py`
builds an in-process scratch repository (no server, no port, no real label),
cooks small packages into it and installs them into scratch roots. The handler
(`tests/fixtures/tag-calls-handler.sh`) only logs its arguments, each file it is
given and whether that file is on disk. A call that fails is only reported by
Conary and the update goes on, so every test also requires that nothing was
reported.

Rollback logs are only faithful as root. Without root the installed files belong
to the caller, Conary sees local changes and calls the handlers a second time;
those tests skip. From the conary checkout:

    devenv/run sh -c 'cd /distro && python3 -m pytest -q -p no:cacheprovider tests/test_tag_handler_calls.py'
    ...............sssss                                                     [100%]
    15 passed, 5 skipped in 3.56s

    DEVENV_ROOT=1 devenv/run sh -c 'cd /distro && python3 -m pytest -q -p no:cacheprovider tests/test_tag_handler_calls.py'
    ....................                                                     [100%]
    20 passed in 3.39s

The handler package here serves two tags from one file, both with
`datasource multitag`: `unit` for unit files and `unit-program` for a daemon's
binary. The service package sets them with `r.TagSpec('unit', ...)` and
`r.TagSpec('unit-program', '/usr/sbin/d')`. Its descriptions also declare
`implements handler update`, which no Warren service tag does (see "Only files
update" below): the rows with `handler update` show what Conary does with such a
tag. Without it, the same job makes a `files update` call that names every
tagged file.

| Action | Calls, in order |
|---|---|
| First install, handler already installed | `files preupdate` (files absent), `files update` (present) |
| Update | `files preupdate` (present), `files update`; changed files only, a mode change counts |
| Update that renames unit b to c | `files preupdate` (c absent), `files preremove` b, `files update`, `files remove` b |
| Another package takes over the same paths | `files preupdate` (present), `files update`; no remove |
| Removal, or rollback of an install | `files preremove` (present), `files remove` (absent) |
| Rollback of an update | as an update |
| Rollback of a removal | as a first install |
| Handler and service in one job | `handler update` with every file; no `files preupdate` |
| Handler installed after the service, or installed again (also by rollback) | `handler update` with every file |
| Handler package updated alone | `handler update` with every file of ONE of its two tags |
| Handler and service updated in one job | `files preupdate` (every changed file), `handler update` (one tag, every file), `files update` (changed files of the other tag) |
| Handler removed, with or without the service | `handler preremove` with every file; no `files preremove` or `files remove` |

### First install or update

`files update` is the same call for both. `files preupdate` runs on a first
install too, with the unit not yet on disk:

    CALL files preupdate
      tags unit
      /usr/lib/systemd/system/a.service absent
    CALL files update
      tags unit
      /usr/lib/systemd/system/a.service present

and on an update with the unit present:

    CALL files preupdate
      tags unit
      /usr/lib/systemd/system/a.service present

It is not enough alone. In the same job as the handler package there is no
`files preupdate`, only a call with the files present (`handler update` here,
`files update` for a Warren tag), and that is what a handler update years later
looks like too.

**Chosen: a list of known units, kept by the handler outside the package**
(`/var/lib/warren/units`):

- `files preupdate` lists a unit that is already on disk and not listed (one that
  was there before, for instance from a capsule). It gets no preset. It drops a
  listed unit that is not on disk: the unit was removed while no handler was
  installed, so installing it is a first install.
- `files update` applies the preset to an unlisted unit and lists it.
- `files remove` drops the entry, if the file is really gone.
- Removing the handler package calls nothing and keeps the list, so installing
  it again applies no presets again.

Since `files update` can name every file, changed or not, the handler never
presets a listed unit and never restarts anything because that call names it.

Rejected: `files preupdate` alone, for the reason above.

### A binary that changed without its unit file

A package with only the `unit` tag, updated in its binary alone, calls nothing
at all (the logged update is empty). With the binary tagged:

    CALL files preupdate
      tags unit-program
      /usr/sbin/d present
        run by /usr/lib/systemd/system/a.service
    CALL files update
      tags unit-program
      /usr/sbin/d present
        run by /usr/lib/systemd/system/a.service

A job that changes unit and binary makes one `preupdate` and one `update` call
naming both.

**Chosen: a tag on the daemon's binary**, set in the service recipe, served by
the same handler file as the unit tag.

The `run by` lines show that a handler can find the units offline: it compares
the program of each `ExecStart=` with the changed file using `[ a -ef b ]`,
which follows symlinks (the test units name `/sbin/d`, the package ships
`/usr/sbin/d`). It reads only `/usr/lib/systemd/system`, not drop-ins or units
in `/etc`. Asking a running systemd (`systemctl show`) covers those; on a booted
VM it lists the drop-ins too (see "Units: a running system").

"One restart per job" comes from two things. Warren's tags declare no `handler
update`, so a job makes one `files update` call for both tags
(`tests/test_units_handler.py` runs the real descriptions under the logging
handler to show it). And the handler restarts only what `files preupdate` wrote
to a pending list, in that one `files update` call. Never in `files preremove`:
when an update also drops a unit, that call comes first and runs before the new
files are on disk, so it would restart the old program.

What that one call holds, under the real descriptions:

| Job | Tags in the `files update` call |
|---|---|
| Handler and service installed or updated together | both, every tagged file of a new or changed description |
| Service installed or updated | both (changed files) |
| Handler file updated alone | ONE of the two, with every file in the database |

With only the handler file changed, Conary takes one of the two descriptions; in
a job that updates the handler and a service, that tag arrives with every file
and the other with its changed files. So the names in `files update` never mean
"changed".

Rejected: trove scripts. They do work for packages, not only groups:

| Action | Package scripts that run, around the tag handlers |
|---|---|
| Install, or rollback of a removal | `preInstall` before, `postInstall` after |
| Update | `preUpdate` before, `postUpdate` after |
| Erase, or rollback of an install | `preErase` before, `postErase` after |
| Rollback of an update | `preRollback`, `preUpdate` before; `postUpdate`, `postRollback` after |

But every service recipe would have to carry them, they run for any update of
the package whether the binary changed or not, and they would restart a second
time beside the unit handler.

### Limits

- A handler removed in the same job as a service: the service's units get no
  `files preremove`. They are neither stopped nor disabled.
- A job that installs the handler package has no `files preupdate`: nothing is
  restarted, and every unit not yet listed gets its preset. That covers a capsule
  turned into a source package in that job.
- A handler first installed when a source-built service is already there also has
  no list yet: that service's units look new and get their preset, which can undo
  an administrator's choice. Install the handler package before, or together
  with, the first service.
- Rolling back a removal applies the preset again: removing the unit had already
  dropped it from the list.
- A rollback of files that were edited locally is two commits, so two rounds of
  calls and possibly two restarts: the older packages first, then the edits.
- A group update split into several jobs calls the handlers in each job. In the
  tests the handler package's job came before the service's, also when its name
  sorts after it; a handler installed in a later job is covered only by two
  separate updates.
- Only the tagged files are noticed. A new shared library or configuration file
  restarts nothing.
- `r.Create` expands macros in `contents`, which turns `%%` in a shell script
  into `%`. A handler written that way needs `macros=False`.

## The tag handlers (recipes/warren-tag-handlers)

The package gives a source-built service its users and directories and handles
its systemd units. A recipe gets it by build-requiring `warren-tag-handlers`:
the cook then tags the files below, and installing the package calls the
handlers. A daemon's binary is tagged by the recipe itself, so that an update of
the binary alone is noticed:

    r.TagSpec('unit-program', '%(bindir)s/chronyd')

| Files | Tag | Handler in /usr/libexec/conary/tags/ |
|---|---|---|
| `/usr/lib/sysusers.d/*.conf` | `sysusers` | `10-sysusers` |
| `/usr/lib/tmpfiles.d/*.conf` | `tmpfiles` | `20-tmpfiles` |
| `/usr/lib/systemd/system/*.{service,socket,device,mount,automount,swap,target,path,timer,slice}` | `units` | `30-units` |
| a daemon's binary (`r.TagSpec` in its recipe) | `unit-program` | `30-units` |

Only files directly in those directories are tagged. Conary runs the handlers
of one step in the order of their paths, which is why the names carry numbers:
users exist before their directories are made. The handlers read the file names
on standard input. They share `/usr/lib/warren/warren-tags.sh`, which is not in
the handler directory (every file there is taken to be a handler) and not below
`/usr/libexec` (the `NonBinariesInBindirs` policy refuses a sourced file there).

Install the handler package before, or together with, the first service. Later
is also fine: Conary then calls them with every tagged file in the database.

### Only "files update"

Neither tag description declares `implements handler update`, and none of the
Warren service tags may. Conary makes every `handler update` call of a job
before any `files update` call, whatever the handlers are called. With it, a job
that updates the tmpfiles handler and installs a new service ran `20-tmpfiles`
before `10-sysusers`. Without it Conary falls back to `files update` with every
tagged file in the database, in the same step as the other handlers. The test of
that job fails if the line is added.

The units handler serves both its tags with `datasource multitag` (a line of
tags, then the path) and implements `files preupdate`, `update`, `preremove` and
`remove`. It declares neither `handler update` nor `handler preremove`, so
removing the handler package touches no service.

A consequence: `files update` can name a file the administrator has deleted. The
handlers skip it with a message, because one missing name makes both systemd
tools stop before doing anything.

### Administrator's files and masks

The handlers pass bare file names (`systemd-sysusers -- chrony.conf`), so systemd
searches `/etc`, `/run`, `/usr/local/lib` and `/usr/lib` and an administrator's
file of the same name wins. An absolute path would read exactly the package's
file. A mask (a link to `/dev/null`) is checked by the handler itself: in a root
without `/dev` the link dangles, and both tools then read the package's file. A
dangling link of any other kind is skipped as well.

A handler left with no name calls nothing: without names both tools process
every file on the system.

A malformed `sysusers.d` file makes one call with all names create nothing, so
after a failure `10-sysusers` applies the files one by one. The good ones count,
the handler exits non-zero and systemd names the bad file and line.
`systemd-tmpfiles` goes on by itself. Lines marked `!` are not applied: there is
no `--boot`.

### A root without /proc

`systemd-tmpfiles` refuses to run in a chroot without `/proc`, also with
`--root`:

    # chroot $r /usr/bin/systemd-tmpfiles --create -- a.conf
    /proc/ is not mounted, but required for successful operation of systemd-tmpfiles. Please mount /proc/. Alternatively, consider using the --root= or --image= switches.

`20-tmpfiles` does not call it there. It prints

    20-tmpfiles: /proc is not mounted: the directories of warrentest.conf will be created at boot by systemd-tmpfiles-setup.service

and succeeds (a rejected path still fails it). It mounts nothing. **The current
`install-root.sh` installs into such a root**, so in an image made with it the
users exist at install time and the directories appear at the first boot.
`systemd-sysusers` needs neither `/proc` nor `/dev`. No boot has been tried with
this.

### Files not owned by root

Conary writes a package's files before any handler runs, so a file owned by a
user of that package would go to root. `build-source.sh` refuses such a build:
no component may require `userinfo:` or `groupinfo:`, which Conary records for
every packaged file or directory not owned by root, also when the same build
provides the user. This refuses `info-*` packages (`r.User`) too. Package the
file as root:root and let `tmpfiles.d` set the owner: a `d` line for a directory,
a `z` line for a packaged file. The check reads `showcs --deps --all-troves`
(plain `--deps` leaves out `:debuginfo`) of the dry run, before the source is
committed, and of the job, before `rmake commit`.

### Units: presets and the known list

Enablement is the same on a running system and in an offline root:

    SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl preset -- NEW_UNITS...

It changes links only and needs no `/proc`, `/dev` or `/run`. The log level
removes the three lines about `/proc` and also the `Created symlink` lines;
errors still show. One call names every new unit, so their order does not matter.
An administrator's file in `/etc/systemd/system-preset` wins, as everywhere.
A unit is new when `/var/lib/warren/units` (one name per line, written to a
second file and renamed over it) does not list it. An update therefore never
changes whether a unit is enabled. A masked unit is listed without a preset; a
unit whose preset failed is listed too.

**With no preset file at all, `systemctl preset` enables every unit.** Fedora's
final `disable *` is in `99-default-disable.preset` of the
`redhat-systemd-presets-common` capsule, and a preset is applied once: that
capsule must be installed before, or in the same job as, the first source-built
service. The handler does not check this.

A unit's `Also=` makes a preset enable the units it names, whatever the
administrator did to them. With `preset -- b.service`, b having `Also=a.service`
and a disabled by hand:

    # SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl disable a.service
    (exit 0)
    # SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl preset -- b.service
    (exit 0)
    # /usr/bin/find /etc/systemd/system -type l -printf "%P\n"
    multi-user.target.wants/a.service
    multi-user.target.wants/b.service

(the other links of that run are left out). The handler therefore removes every
link the preset added that does not lead to one of the new units. A new unit
whose preset says `disable` left the units of its `Also=` as they were in
systemd 262.2.

### Units: removal and renames

`files preremove` removes the links in `/etc/systemd/system` (and its `*.wants`,
`*.requires`, `*.upholds`) that lead to a removed unit file: what enables it,
instances of a template, and aliases. A link of that name that leads nowhere,
left by a unit file the administrator deleted, goes too. An administrator's mask
stays, as do their own files. A unit renamed by an update is disabled under the
old name, and the new one gets its preset.

`systemctl disable` is not used. It leaves the links of a masked unit, and it
also disables what `Also=` names although that stays installed:

    # SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl disable m.service      (m masked)
    (exit 0)
    # /usr/bin/find /etc/systemd/system -type l -printf "%P\n"
    multi-user.target.wants/a.service
    multi-user.target.wants/m.service
    m.service
    (exit 0)
    # SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl enable b.service       (b has Also=a.service)
    (exit 0)
    # SYSTEMD_OFFLINE=1 SYSTEMD_LOG_LEVEL=err systemctl disable b.service
    (exit 0)
    # /usr/bin/find /etc/systemd/system -type l -printf "%P\n"
    multi-user.target.wants/m.service
    m.service

An alias a package ships as a symlink (`x.service -> y.service`) is not a unit of
its own: no preset, no disable, no stop, not listed; systemd is only reloaded.
Drop-in directories (`x.service.d/`) are not tagged: an update that changes only
a shipped drop-in calls nothing, so nothing is reloaded or restarted.

A unit that moves to another package in one job is an update to Conary, not a
removal: it is not disabled.

### Units: a running system

The system counts as running when `/run/systemd/system` exists and `systemctl
is-system-running` does not print `offline`. The second test is for an image with
the host's `/run` mounted into it:

    # systemctl is-system-running          (in a chroot with /run/systemd/system)
    /proc/ is not mounted. This is not a supported mode of operation. Please fix
    your invocation environment to mount /proc/ and /sys/ properly. Proceeding anyway.
    Your mileage may vary.
    offline
    (exit 1)

Otherwise the handler never calls `daemon-reload`, `start`, `stop` or `restart`.
A root may have no `/dev`, so the handler redirects nothing to `/dev/null`.

On a running system:

- `files preupdate` writes the changed unit files and programs to
  `/run/warren/units-pending`, after the process id of Conary.
- `files update` makes one `daemon-reload`. Then it takes the services that are
  `active`, `reloading` or `activating` and picks those whose `FragmentPath` or a
  program of `ExecStart` is (`-ef`) a pending file. This finds template
  instances, units in `/etc` and drop-ins, and never starts a stopped service or
  one the job installed. A full override in `/etc` is not restarted because the
  package's own unit file changed.
- All of them are restarted by one `systemctl try-restart`, so that a dependency
  between them does not restart one twice. After `sleep 1` each is checked with
  `is-active`; one that is not makes the handler fail and is named, except a
  oneshot that is `inactive` because it has run. The update itself finishes, and
  `conary update` exits 1.
- Only `.service` units are restarted. Changed sockets, timers and the rest get
  the reload only.
- `files preremove` stops the removed units with one `systemctl stop` (templates
  as `t@*.service`), before their files go. A failed stop is reported, and they
  are disabled all the same. `files remove` reloads again, so a rename reloads
  twice.

**Opting out of the restart:** a line `X-RestartIfChanged=no` (or `false`, `off`,
`0`) in the `[Unit]` section; systemd ignores `X-` keys. The last such line of
the unit file and its drop-ins counts, so an administrator's drop-in can set it
either way. systemd is still reloaded. Use it for:

- a service that runs Conary itself (a restart would kill the update half way:
  handlers run before Conary commits its database);
- a oneshot with `RemainAfterExit=yes`, which counts as active and would run
  again.

The pending list is removed when `files update` ends, also after a failure. A job
interrupted between `files preupdate` and `files update` leaves it behind: the
next `files preupdate` overwrites it, and a `files update` of another Conary
process discards it with a message. **The services of an interrupted job are not
restarted by the next one.** `/run` is empty after a boot anyway. In a job that
updates the handler package, the old handler writes the list and the new one
reads it, so the format of this list and of the known list must stay compatible.

**Seen on a booted system** (`live-updates.sh`, below; systemd 262). The stand-in
of the tests, `tests/fixtures/units-systemctl.sh`, prints from the lines systemd
printed there (`units-systemctl-real.txt`):

    $ systemctl list-units --type=service --state=active\,reloading\,activating --plain --no-legend --full --no-pager
    ...
    warrentestd.service                         loaded active running Warren test service
    $ systemctl show -p FragmentPath -p DropInPaths -p ExecStart -- warrentestd.service
    FragmentPath=/usr/lib/systemd/system/warrentestd.service
    DropInPaths=/usr/lib/systemd/system/service.d/10-timeout-abort.conf /etc/systemd/system/warrentestd.service.d/50-live-updates.conf
    ExecStart={ path=/usr/bin/warrentestd ; argv[]=/usr/bin/warrentestd ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }

The columns are padded, and every service has Fedora's `10-timeout-abort.conf`
in `DropInPaths`. A stop pattern that matches no instance succeeds, and
`is-system-running` already answers `running` when `limactl start` returns:

    $ systemctl stop -- t@\*.service
    (exit 0)
    $ systemctl is-system-running
    running
    (exit 0)

**Why the handler waits a second.** Version 4 of the test service exits at once.
The first handler asked `is-active` right after the restart: the update finished
with version 4 installed and the unit failed, and in 0 of 10 rounds it said so.
`try-restart` of a `Type=simple` unit returns before the program has run, so the
`is-active` after it still answers `active`. The journal of one round:

    Started warrentestd.service - Warren test service.
    warrentestd.service: Main process exited, code=exited, status=1/FAILURE
    warrentestd.service: Failed with result 'exit-code'.

A separate experiment in a throwaway VM measured the gap (100 starts each, the
loaded run with 8 `sha256sum /dev/zero` on 2 CPUs), then added a `sleep` before
the `is-active` loop of a copy of that handler in the guest (10 updates each):

    idle: of 100 starts, is-active said active right after in 100; not active after min 4ms max 10ms
    loaded: of 100 starts, is-active said active right after in 25; not active after min 13ms max 38ms
    handler with sleep 0.1, idle: reported in 10 of 10
    handler with sleep 0.1, loaded: reported in 10 of 10
    handler with sleep 0.5, idle: reported in 10 of 10
    handler with sleep 0.5, loaded: reported in 10 of 10
    handler with sleep 1, idle: reported in 10 of 10
    handler with sleep 1, loaded: reported in 10 of 10

    [unit-program] 30-units: restarting warrentestd.service
    [unit-program] 30-units: warrentestd.service is not active after the restart (failed)

The handler as it is now waits once per job, only when it restarted something,
and `live-updates.sh` sees the report in 10 of 10 rounds. It catches a program
that fails as it starts, not one that fails later.

**A oneshot that was running** is restarted like the others: the handler
restarts `activating` services too. For a oneshot without `RemainAfterExit=`,
`try-restart` waits until it has run, and `is-active` then fails, which the
handler does not take for a failure (seen with `systemctl` alone; the handler's
part is tested with the stand-in):

    $ systemctl list-units --type=service --state=activating --plain --no-legend --full --no-pager
    live-busy.service loaded activating start start live-busy.service
    $ systemctl try-restart -- live-busy.service
    (exit 0)
    $ systemctl is-active -- live-busy.service
    inactive
    (exit 3)

A oneshot that had already finished is not listed, and so not restarted. Still
not tried: a service waiting in auto-restart, and a slow start, which blocks the
update until systemd's timeout.

### Removal

Removing a package disables its units, and stops them on a running system. It
keeps its users, groups and directories, as with RPM.

### Requirements

The package requires `file: /usr/bin/systemd-sysusers`, `file:
/usr/bin/systemd-tmpfiles`, and for the units handler `file:
/usr/bin/systemctl`, `mkdir`, `mv`, `rm` and `sleep`. Conary's `Provides`
policy exports the files of the bin directories as `file:`, also from capsules, so today they
resolve to the `systemd-sysusers`, `systemd` and `coreutils` capsules, and later
to a source-built systemd with no change to the recipe. A trove requirement such
as `systemd:rpm` would break then, and `r.Requires` has no `rpm:` form:
`r.Requires('rpm: systemd-tmpfiles', ...)` would be read as a trove name nothing
provides. A test cooks the real `bash`, `coreutils`, `systemd` and
`systemd-sysusers` capsules from `work/` and finds no requirement of the package
unmet.

### Once systemd is built from source

| Handler | Moves to |
|---|---|
| `sysusers` | the source-built package that owns `systemd-sysusers` |
| `tmpfiles` | the source-built `systemd` |
| units | the source-built `systemd` |

`warren-tag-handlers` goes away when the last one has moved.

### Tests (tests/test_tag_handlers.py)

The handlers run in scratch roots that hold bash and the dev container's own
`systemd-sysusers` (262.1, standalone) and `systemd-tmpfiles` (262.2), not the
capsules' binaries (262.2). The tag descriptions of an installed handler package
are copied to the container's `/etc/conary/tags` while the test packages are
cooked, so the tags come from the shipped descriptions. A logging script stands
in for `systemctl` and shows when `30-units` runs. Without root all but the requirements test skip, and the
directory tests need `/proc`, which only `run-rmake` can mount. From the conary
checkout:

    devenv/run-rmake --root sh -c 'cd /distro && python3 -m pytest -q -p no:cacheprovider tests/test_units_handler.py tests/test_tag_handlers.py'
    ..............................................                           [100%]
    46 passed in 7.11s

Under `DEVENV_ROOT=1 devenv/run` the eight tests of `test_tag_handlers.py` that
need `/proc` skip. Run `tests/test_tag_handler_calls.py` there, not under
`run-rmake`: its split group update fails there trying to reach the scratch
repository over the network.

`tests/test_units_handler.py` uses the dev container's `systemctl` 262.2 for
enablement, in roots without `/proc`, `/dev` and `/run`, and the stand-in above
for a running system. It skips without root.
The package has not been cooked by rMake or committed to any label.

## Service files in a recipe (tests/test_recipe_file_origins.py)

A file that a package installs as it is (a unit, a sysusers.d, tmpfiles.d or
preset file, a configuration file, a small script) lives in the recipe's own
directory, `recipes/NAME/`, and is added with a destination:

    r.addSource('chronyd.service',
                dest='%(prefix)s/lib/systemd/system/', mode=0o644)

A `dest` ending in `/` keeps the file's name. `r.addSource(f)` without `dest` or
`dir` only puts the file into the build directory (patches, check scripts).
Values that differ between versions are set with `r.Replace` after the add, not
with `macros=True`, which would turn every `%` of a script into a macro.

Where a file exists upstream, take the upstream one. Take Fedora's where
upstream has none or where Fedora's change is wanted. Every installed file is
listed in the class attribute `file_origins`, by the name of the file:

    file_origins = {
        'app.conf': 'Upstream app 1.2, GPL-2.0-only',
        'app.service': 'Fedora rpms/app <40 hex commit>, GPL-2.0-only',
        'app.sysusers': 'Warren',
    }

These are the only three forms. Fedora's is the dist-git repository, the full
commit and the licence of the file; upstream's is the project, its version and
the licence. (The lines show the form; take the commit, version and
licence from the files themselves.) Only files added with `addSource` can be
listed: a file that comes out of a tarball has its origin in the recipe's header
(see "chrony"). The test runs each recipe's `setup()`
against a recorder and fails for an installed file without an entry, an entry
for no installed file, any other form, and a recipe it cannot evaluate. A file
counts as installed with `dest` or `dir`, or when `r.Install`, `r.Copy`,
`r.Move` or a copying command of an `r.Run` that writes below `%(destdir)s`
names it. It does not see an install through `make`, through a script of the
recipe, or through a shell variable or a copied directory in an `r.Run`: use
`addSource` with `dest`.

A service package build-requires `warren-tag-handlers`, tags its daemon
(`r.TagSpec('unit-program', ...)`) and keeps every file root:root (see "Files
not owned by root").

### Presets

A package that wants its unit enabled ships a preset file in
`/usr/lib/systemd/system-preset/`. `warren-test-service` ships
`50-warren-test-service.preset` with `enable warrentestd.service`. The first
matching line wins and the files are read by name, so it comes before Fedora's
`85-display-manager`, `90-default`, `90-systemd` and `99-default-disable`
(`disable *`); no rpm of `work/rpms` has a file of that name. An administrator
overrides it with a file in `/etc/systemd/system-preset`. chrony needs no
preset of its own: `90-default.preset` already enables `chronyd.service`.

## The test service (recipes/warren-test-service)

A bash daemon, `/usr/bin/warrentestd`, that runs as the user `warrentest`,
reads `/etc/warrentestd.conf`, writes `program=`, `config=` and `greeting=` to
`/var/lib/warrentest/status` and waits. It also ships a unit, a preset, a
sysusers.d and a tmpfiles.d file (the state directory, 0750) and the
InitialContents file `/etc/warrentestd.initial`. Every difference between two
versions comes from a table in the recipe, so an update test edits the
`version` line alone and commits one version after another:

| version | what changed from the version before |
|---|---|
| 1 | base |
| 2 | unit and shipped configuration |
| 3 | program only |
| 4 | program that fails at start |
| 5 | good program; the unit opts out of restarts (`X-RestartIfChanged=no`) |
| 6 | program and unit, still opted out |

Updates to 2, 3 and 4 restart a running service; 5 and 6 do not. The
handler reports that version 4 fails (see "Units: a running system").
After 4 the service is failed, and 5 is opted out: start it by hand.

`tests/test_warren_test_service.py` covers this in scratch roots. The state
directory needs `/proc`:

    devenv/run-rmake --root sh -c 'cd /distro && python3 -m pytest -q -p no:cacheprovider tests/test_warren_test_service.py'

The package is listed in `services.txt` as `test`, so it goes to
`localhost@warren:1-test` only. Its versions 1 to 6 are committed there, in that
order, and the recipe stays at the last one: a version cannot go back (see
"Service packages").

## Service packages (build-source.sh with STAGE=test or STAGE=release)

`services.txt` lists the packages that are built with the stage-2 toolchain and
are not part of it: `NAME [release|test]`, in build order, `release` the
default. A `test` package exists to be tried and is never released.

| `STAGE` | builds | to | install label path of the build |
|---|---|---|---|
| `test` | every listed package | `localhost@warren:1-test` | tools, 1-test, 1, 1-devel, fc45, fc45-devel |
| `release` | those not marked `test` | `localhost@warren:1` | tools, 1, 1-devel, fc45, fc45-devel |

Both take the toolchain from `:1` and `:1-devel`. `1-stage1` is on neither path:
these packages are not part of the toolchain and need none of stage 1's build
tools. `test` searches `1-test` first, so a package finds the version of another
one that is being tried, `warren-tag-handlers` for one. `release` does not
search `1-test` at all: a released package is not built with test packages, and
`warren-tag-handlers` comes from `:1`.

A service package is built, tried and released like this (hosted mode, the same
container and checks as the other stages, from the `conary` checkout):

    devenv/run-rmake --root env REPO_MODE=hosted STAGE=test DRY_RUN_ONLY=NAME \
        bash /distro/build-source.sh /distro/work
    devenv/run-rmake --root env REPO_MODE=hosted STAGE=test \
        bash /distro/build-source.sh /distro/work
    # try the packages of localhost@warren:1-test
    devenv/run-rmake --root env REPO_MODE=hosted STAGE=release DRY_RUN_ONLY=NAME \
        bash /distro/build-source.sh /distro/work
    devenv/run-rmake --root env REPO_MODE=hosted STAGE=release \
        bash /distro/build-source.sh /distro/work

`DRY_RUN_ONLY` must name a package that the stage builds. It builds against what
the labels already hold, so the first `DRY_RUN_ONLY=warren-test-service` fails
until `warren-tag-handlers` is on `1-test`; a whole `STAGE=test` run works,
because each package is committed and built before the next one's dry run. A
release dry run needs the handlers on `:1` in the same way.

**Changed means any file.** A service package is mostly files next to its
recipe (handlers, units, configuration), so both stages compare the whole of
`recipes/NAME` with `NAME:source` (`commit-source.sh dir-state`: names and
bytes). The other stages compare the recipe file alone (`recipe-state`): there a
change to a patch or a check script only is not seen.

**The release guard.** Before rMake starts, `STAGE=release` checks every package
it builds: `recipes/NAME` equals `NAME:source` on `1-test`, and a binary of the
tree's version was built from the latest source there. A package that differs,
has no source or binary there, or cannot be read stops the run, also for the
other packages. `DRY_RUN_ONLY` is not affected.

**A test package never reaches `:1`.** `STAGE=release` leaves it out of the
list, every staged run checks each name and label against the marks of
`services.txt` (`source_state.py refuse-test-label`), and a name
`warren-test-*` that is not marked `test` is an error. Give every test package
such a name: a forgotten mark on another name is not noticed. All stages read
`services.txt` for this check, so a malformed line there stops the toolchain
stages too.

The other checks are those of the toolchain stages: no capsule recipe, no
capsule on the label, no `userinfo:` or `groupinfo:` requirement, and the build
root, for the dry run and for the job. The root check is that of `STAGE=2` with
`--require-label` for `:1` and `:1-devel`. A package that compiles nothing
passes it with the `glibc` and `gcc` libraries of `:1` that dependency
resolution brings in. Its recipe must still build-require `glibc:runtime`:
nothing else asks for `ldconfig`, and without it the build root is not set up
(`/sbin/ldconfig: No such file or directory`, `tag scripts exited with status
127`). The one capsule accepted is the `libxcrypt` runtime.

Limits:

- A release is a rebuild, not a promotion: the source and binary on `:1` are
  new troves, and their source counts can differ from those on `1-test`.
- The guard proves that a package's own files were tested, not that they were
  tested with the current `warren-tag-handlers`. A change to the handlers does
  not rebuild an unchanged service.
- **A version cannot go back.** The latest source is the highest version (10
  comes after 9), not the last committed one. After 6 is on a label, setting a
  recipe back to 1 commits a new source count of 1, then stops with "expected a
  source without a binary": the source count is spent and nothing is built.
  Give the old content a higher version instead.

## chrony (recipes/chrony)

chrony 4.9 from the upstream tarball, built with the stage-2 toolchain of
`localhost@warren:1` and `:1-devel`. It is the first real service package and is
listed in `services.txt` as `release`, after the handlers and the test service.

### Sources

| File | SHA-256 |
|---|---|
| `chrony-4.9.tar.gz`, chrony-project.org/releases | `4924c6f530105bcd5b9e9e33c48a2ae1bfd889222c8480bc41601110efc864d0` |
| `clknetsim-93750cc17ebe.tar.gz`, Fedora's source cache | `cc49ecc7f5d9a8165de072f07d28dfcd9383e753bf79881a1925ba6dcc98f49c` |

The tarball's SHA-512 is the one in Fedora's `sources`. Its GPG signature
(`chrony-4.9-tar-gz-asc.txt`, the key of dist-git) was checked once, on
2026-12-25, in a throwaway `GNUPGHOME`:

    gpg: Signature made Thu Aug 27 14:55:55 2026 CEST
    gpg:                using RSA key 8F375C7E8D0EE125A3D3BD51537E2B76F7680DAC
    gpg: Good signature from "Miroslav Lichvar <mlichvar@redhat.com>" [unknown]
    gpg: WARNING: This key is not certified with a trusted signature!

The key is the one Fedora ships; nothing else certifies it here.

Fedora's spec names `gitlab.com/chrony/clknetsim/-/archive/master/...`, which
now serves a newer master, and neither of GitLab's archive URLs gives the bytes
of Fedora's SHA-512. The recipe takes the file from Fedora's source cache. It
holds the same files as GitLab's archive of commit 93750cc17ebe:

    mkdir a b
    tar -xzf gitlab.tar.gz -C a --strip-components=1
    tar -xzf clknetsim.tar.gz -C b --strip-components=1
    diff -r a b && echo identical
    identical

`gitlab.tar.gz` is
`https://gitlab.com/chrony/clknetsim/-/archive/93750cc17ebe/clknetsim-93750cc17ebe.tar.gz`.

### Build

Build requirements: those of the stage-2 recipes (gcc, glibc, binutils and
kernel headers by component), `libcap-devel` and `libseccomp-devel` from
`fc45-devel`, and `warren-tag-handlers`. `pkg-config` comes as a dependency of
the `-devel` packages (`pkgconf-pkg-config`). No other package was added. g++
is used for clknetsim only.

One change to the test harness: `clknetsim.bash` looks for the programs with
`which`, which the chroot does not have, and then **all 69 simulation tests
fail** with `can't find chronyd in PATH` (the first dry run did). The recipe
replaces it with the shell's `command -v`.

configure is chrony's own script, not autoconf's. Compared with Fedora's spec:

| Option | Why |
|---|---|
| `--prefix --sysconfdir --localstatedir --bindir --mandir --docdir` | said outright: it takes no `--build`, `--host` or `--libdir` |
| `--sbindir=/usr/bin` | `/usr/sbin` is a link of the `filesystem` package, and Fedora's rpm has `/usr/bin/chronyd` too. The unit's `ExecStart=/usr/sbin/chronyd` works through the link |
| `--disable-nts --without-gnutls` | no gnutls |
| `--without-nettle --without-nss --without-tomcrypt` | no crypto library |
| `--without-editline` | no libedit |
| `--with-ntp-era=0` | see below |

The rest is Fedora's: `--enable-debug --enable-ntp-signd --enable-scfilter
--chronyrundir=/run/chrony --with-user=chrony --with-chronyc-user=chrony
--with-hwclockfile=/etc/adjtime --with-pidfile=/run/chrony/chronyd.pid
--with-sendmail=/usr/bin/sendmail`.

**NTP era.** Without `--with-ntp-era`, configure takes the time of the build and
the result does not repeat. `0` is 1970-01-01 00:00 UTC, which is also what
Fedora's `date -d` gives. configure prints
`NTP time mapped to 1970-01-01T00:00:00Z/2106-02-07T06:28:16Z`.

**Features**, which the cook compares with this exact line, because configure
leaves a feature out without an error when a library is not found:

    chronyd (chrony) version 4.9 (+CMDMON +REFCLOCK +RTC +PRIVDROP +SCFILTER +SIGND -NTS -SECHASH +IPV6 +DEBUG)
    chronyc (chrony) version 4.9 (-READLINE -SECHASH +IPV6 +DEBUG)

What a user notices against Fedora's chrony:

- **No NTS**: time from the default pool is not authenticated.
- **No SECHASH**: symmetric keys in `chrony.keys` can be MD5 only, no SHA and no
  AES-CMAC.
- No PPS reference clock (no `sys/timepps.h`, which is in `pps-tools`).
- `chronyc` has no line editing or history.

NTS and the stronger hashes need gnutls and nettle: a follow-up.

**Hardening.** The stage-2 recipes add no flags of their own beyond gcc's branch
protection, and Warren's gcc does not make PIE by default. chrony's configure
adds hardening only when `CFLAGS` is empty, and Conary sets it. The configure
command therefore gets `CFLAGS` with `%(cflags)s -D_FORTIFY_SOURCE=3 -fPIE
-fstack-protector-strong -fstack-clash-protection` and
`LDFLAGS='-pie -Wl,-z,relro,-z,now'`. Not in the recipe's environment: clknetsim
takes `LDFLAGS` from there, and with `-pie` its shared object does not link.
The cook fails unless `chronyd` and `chronyc` are PIE with `BIND_NOW` and
`GNU_RELRO`, and `check-branch-protection.sh` reports
`2 programs and shared libraries, 2 marked, 0 named exceptions`.

**Warnings of the log.** No missing build requirement is reported. Conary prints
`Failed to find possible build requirement for path "./configure"`,
`"./chronyd"` and `"for"`: its guess for the first word of an `r.Run`, here the
package's own programs and a shell keyword. `/etc/shadow created as
/etc/shadow.rpmnew` and the `/afs` message are those of every rMake chroot.

**SELinux.** Fedora adds a `SELinuxContext=` line to
`chronyd-restricted.service`. Warren has no decision on a policy yet: left out.

### Tests of the build

`CLKNETSIM_RANDOM_SEED=24508 make quickcheck`, the seed of Fedora's spec. The
cook fails on a failing test and also when the counts change: `quickcheck`
succeeds with every simulation test skipped when clknetsim is missing.

| Part | Result | Skips |
|---|---|---|
| unit | 18 pass, 8 skip | `cmac`, `siv` and `nts_ke_client`, `nts_ke_server`, `nts_ke_session`, `nts_ntp_auth`, `nts_ntp_client`, `nts_ntp_server`: CMAC and NTS are not built |
| simulation | 70 tests: 69 passed, 0 failed, 1 skipped | `139-nts`: NTS is not built |
| system | 17 tests, all skipped | `001`-`099` (11 tests) need root, which the build is not; `100`-`199` (6) change the clock or the system and upstream skips them unless asked |

The seccomp filter is therefore not exercised by the build. It loads in the
scratch root run below.

### Packaged files

Sources of the service files: `chronyd.service`, `chronyd-restricted.service`,
`chrony-wait.service`, `logrotate.d/chrony` and `chrony.conf` are the
tarball's `examples/` (upstream, chrony 4.9, GPL-2.0-only; the recipe pins
their hashes); `chrony.sysusers` and `chrony.tmpfiles` are Fedora's, commit
80c06117ad428ef728136913fb169fb270c5e586, unchanged; `chrony-keys.conf` is
Warren's.

Against `chrony-4.9-1.fc45.aarch64.rpm` (the test holds the whole table):

| File | Difference |
|---|---|
| `chrony.conf` | upstream's `pool pool.ntp.org iburst`, not `2.fedora.pool.ntp.org` (that vendor zone is Fedora's; the `2.` names also answer with IPv6 addresses); no `sourcedir /run/chrony-dhcp`. `leapseclist` enabled, as Fedora |
| `chrony.keys` | empty `0640` `root:root`, Fedora's is a `%ghost` `root:chrony`; see below |
| `tmpfiles.d/chrony-keys.conf` | new: `z /etc/chrony.keys 0640 root chrony -` |
| `chronyd-restricted.service` | no `SELinuxContext=` |
| `dhclient.d/chrony.sh`, the two NetworkManager dispatcher scripts | left out: Warren has neither |
| `/var/lib/chrony` (with `drift`, `rtc`), `/var/log/chrony` | ghosts in the rpm; `tmpfiles.d` makes the directories, chronyd the files |
| `/usr/lib/.build-id` | rpm's |

`sysconfig/chronyd` (`OPTIONS="-F 2"`), `ntp-units.d/50-chronyd.list`,
`logrotate.d/chrony`, the units, `FAQ`, `NEWS`, `README`,
`chrony.keys.example`, `COPYING` and the man pages are as Fedora ships them.
`r.AutoDoc` is off: it added a second copy of the documents, `INSTALL` and the
READMEs of `contrib` and clknetsim.

**A public release of Warren needs its own vendor zone from the NTP pool**
(https://www.ntppool.org/vendors.html) before it ships `pool.ntp.org` as the
default.

The package requires `tzdata:rpm` for the `leapseclist` line, a trove
requirement because the capsule provides no `file:` for
`/usr/share/zoneinfo/leap-seconds.list`. It must change when tzdata is built
from source. It does not require `warren-tag-handlers`: install that first or
with it, and `redhat-systemd-presets-common` (see "Units: presets and the known
list").

### Handlers and the key file

`90-default.preset` enables `chronyd.service` and disables
`systemd-timesyncd.service`; `chronyd-restricted` (which conflicts with
`chronyd`) and `chrony-wait` stay disabled by `99-default-disable`.
`chronyd.service` is `Type=notify`: a `chronyd` that fails at start makes the
`try-restart` of an update fail, and `30-units` then reports
`the restart of ... failed` and `is not active` and exits 1. A first install
starts nothing. This is from the handler and its tests; no update of chrony on a
running system has been tried.

`/etc/chrony.keys`:

- Conary writes it `0600` and then sets `0640`: never readable by others.
- Until `20-tmpfiles` runs it is `root:root`, and `chronyd` cannot read it.
  In a root without `/proc` that is until the first boot.
- The `z` line runs again at every boot: another mode or group set by hand is
  reset.
- An update keeps content, mode and group. `conary verify` lists the file from
  the installation on, for the group (`--->  +999`, or the name the system
  running Conary has for that id).
- **Removing the package leaves an edited key file as
  `/etc/chrony.keys.rpmsave`**, `0640 root:chrony`. See "Configuration files"
  below.
- A merge conflict would write `/etc/chrony.keys.conflicts` as `0644` with
  shipped lines only; the shipped file is empty.

### Dry run and a scratch root (2026-12-25)

From the `conary` checkout; nothing is committed:

    devenv/run-rmake --root env REPO_MODE=hosted STAGE=test DRY_RUN_ONLY=chrony \
        KEEP_DRY_CHANGESET=/distro/work/chrony-dry.ccs \
        bash /distro/build-source.sh /distro/work </dev/null

It passed in 146 s; the chroot holds no capsule of the toolchain. The changeset
was then installed into a scratch root that holds the handlers, Fedora's presets
and the dev container's systemd tools and libraries (not the capsules of
glibc, libcap and libseccomp), with `/proc` mounted:

    # /usr/bin/chronyd -v (exit 0)
    chronyd (chrony) version 4.9 (+CMDMON +REFCLOCK +RTC +PRIVDROP +SCFILTER +SIGND -NTS -SECHASH +IPV6 +DEBUG)
    # /usr/bin/chronyd -p (exit 0)
    pool pool.ntp.org iburst
    driftfile /var/lib/chrony/drift
    makestep 1.0 3
    rtcsync
    ntsdumpdir /var/lib/chrony
    leapseclist /usr/share/zoneinfo/leap-seconds.list
    logdir /var/log/chrony
    # /usr/bin/chronyc -v (exit 0)
    chronyc (chrony) version 4.9 (-READLINE -SECHASH +IPV6 +DEBUG)
    /etc/chrony.keys 0o100640 0 999
    /etc/chrony.conf 0o100644 0 0
    /var/lib/chrony 0o40750 999 999
    /var/log/chrony 0o40750 999 999
    chrony:x:999:999:chrony system user:/var/lib/chrony:/sbin/nologin
    chronyd.service enabled
    chronyd-restricted.service disabled
    chrony-wait.service disabled

With `/dev/null` and `/dev/urandom` added, `chronyd -d -x -F 2` (`-x`: the clock
is not touched) ran for three seconds:

    # chronyc tracking (exit 0)
    Reference ID    : 00000000 ()
    Stratum         : 0
    Leap status     : Not synchronised
    (further lines of chronyc tracking left out)
    # /usr/bin/chronyd -d -x -F 2 (exit 0)
    2026-12-24T23:34:39Z chronyd version 4.9 starting (+CMDMON +REFCLOCK +RTC +PRIVDROP +SCFILTER +SIGND -NTS -SECHASH +IPV6 +DEBUG)
    2026-12-24T23:34:39Z Disabled control of system clock
    2026-12-24T23:34:39Z Failed to open leap seconds list /usr/share/zoneinfo/leap-seconds.list
    2026-12-24T23:34:39Z Leap second list /usr/share/zoneinfo/leap-seconds.list failed check, ignoring
    2026-12-24T23:34:39Z Loaded seccomp filter (level 2)
    2026-12-24T23:34:42Z chronyd exiting

The scratch root has no tzdata, hence the leap seconds lines. No server was
reached.

### Tests (tests/test_chrony_recipe.py)

The recipe's text; the file list, modes, owners, tags and requirements of the
dry run's changeset (two listings in `tests/fixtures/chrony`, to be taken again
when the recipe changes what it packages) against Fedora's rpm; and, in scratch
roots, a package made of the recipe's own service files with a stand-in program.
The scratch part needs root and `/proc`:

    devenv/run-rmake --root sh -c 'cd /distro && python3 -m pytest -q -p no:cacheprovider tests/test_chrony_recipe.py'

## Configuration files (tests/test_config_files.py)

**An edited configuration or InitialContents file survives the removal of its
package as `FILE.rpmsave`**, with its owner, group and mode, and Conary says so:

    /etc/app.conf saved as /etc/app.conf.rpmsave

The same happens when an update drops the file from a package that stays (after
the warning `FILE has changed but has been removed on head`) and when the
installation of the package is rolled back. This is RPM's rule and RPM's suffix:
cron, run-parts and logrotate skip such files, so a saved job does not run on.

- A file without local changes is deleted. A changed mode or owner alone is no
  local change.
- An InitialContents file which nobody edited is saved as well if an update
  changed its shipped text since: the older text is still on disk, and Conary
  compares it with the installed version only.
- An older `FILE.rpmsave` is replaced.
- If `FILE.rpmsave` is a directory, the edited file stays where it is, with a
  warning.
- `conary rollback` of the removal restores the file; the copy stays.
- A new installation starts with the shipped text and does not read the copy:
  move it back by hand. `/etc/chrony.keys` is an example, and its copy holds the
  keys: delete it when it is no longer needed.
- `conary remove FILE` deletes that file without a copy.

Conary does this since 2026-12-25. `localhost@warren:tools`, which the build
chroots use, has it since 2026-12-26 (`2.5.9_gitd4c558e4f2ab`), and so does
`localhost@bootstrap:fc45`, which the root and the image are installed from
(`2.5.9_gitde22e5406b82` in `group-bootstrap=fc45_cac6e9ebcb76`). The output of
`live-updates.sh` in these notes was made with that older one.

### Which mark for which file

| RPM | Warren | Example |
|---|---|---|
| `%config(noreplace)` | `Config`, the default below `/etc` | `/etc/chrony.conf`: nothing to write |
| `%config` | `Config` as well; `Transient` only if local edits may be lost | `r.Transient(...)` and `r.Config(exceptions=...)` |
| written once, then the host's | `InitialContents` | `r.InitialContents(r'%(sysconfdir)s/warrentestd\.initial')` |
| `%ghost` | not packaged: a `tmpfiles.d` line makes it | `f /etc/chrony.keys 0640 root chrony -` |
| `%ghost`, a cache the package ships | `Transient` | `r.Transient(r'%(localstatedir)s/lib/app/cache')` |

A Conary `Config` file is **merged**, while RPM keeps one of the two texts and
leaves `.rpmnew` or `.rpmsave` beside it. A file below `/etc` is `Config` unless
excepted: `Transient` there needs `r.Config(exceptions=...)` too, or the cook
fails with "marked as both a transient file and a configuration or initial
contents file". `InitialContents` adds that exception itself. The arguments of
all three are regular expressions.

### Updates

| Case | Result |
|---|---|
| local edit and shipped change on distant lines | both are in the file, no message |
| both change the same line | the local text stays, see below |
| local edit, no shipped change | the edit stays |
| no local edit | the new shipped text |
| file deleted locally | stays deleted, `FILE is missing (use remove if this is intentional)` |
| `Transient`, edited | overwritten |
| `InitialContents`, any shipped change | never changed, also when not edited |
| `InitialContents` already on disk at the first install | kept |
| `Config` already on disk with other text at the first install | **the install is refused**: `is in the way of a newly created file` |
| rollback of an update | the edits stay |

### Both change the same line

The configuration has 14 lines `kN=shipped`. Locally line 2 became
`k2=local-secret-token`; the update changes lines 2, 3 and 12. Conary prints
(with the root in front of the path):

    conflicts from merging changes from head into /etc/app.conf saved as /etc/app.conf.conflicts

The file keeps the local line 2. Line 3 is in the same hunk and keeps its old
text. Line 12 is a hunk of its own and is updated:

    k1=shipped
    k2=local-secret-token
    k3=shipped
    ...
    k12=shipped-3

`/etc/app.conf.conflicts` holds the whole rejected hunk, shipped lines only:

    @@ -0,6 +0,6 @@
     k1=shipped
    -k2=shipped
    -k3=shipped
    +k2=shipped-3
    +k3=shipped-3
     k4=shipped
     k5=shipped
     k6=shipped

No local text is lost. The shipped change of the hunk is not applied, and the
next conflict **replaces** the `.conflicts` file, so the earlier hunk is gone;
a rollback leaves the file behind. It is mode 0644 also beside a 0640 file: it
holds no local text, but it does show the shipped lines of a protected file.

### From a capsule to a source package

A `%config(noreplace)` file of a capsule, updated by a source package of the
same name that has it as `Config`, is **not** merged. An edited file is saved as
`FILE.rpmsave` (`/etc/cap.conf saved as /etc/cap.conf.rpmsave`) and the new
shipped text takes its place; an unedited one is replaced. A host's settings
must be moved back by hand after such an update. The test builds a small rpm
and installs it with rpm's `_pkgverify_level` set to `digest` in that process,
since the rpm is not signed.

### A tmpfiles.d z line on a packaged file

Package the file root:root with its final mode (0640) and let
`z /etc/app.keys 0640 root appkeys -` set the group: it is then never
world-readable, also where `/proc` is missing and `tmpfiles.d` runs at boot
only. `20-tmpfiles` is not called again by an update that leaves its `.conf`
unchanged (the test service's test shows this with the mode of its state
directory), so what follows is Conary's doing alone.

- An update of the contents keeps the owner, group and mode.
- An update of the mode applies it and keeps the group.
- When the `z` line has changed the mode and the package then changes it too,
  **the local mode stays, and nothing is reported**: Conary's merge of file
  attributes returns no conflicts. A package cannot tighten such a mode; use a
  `z` line for it.
- `conary verify` lists the file for as long as it differs:

        Update  keys (/scratch@warren:tags/2-1-1 -> /scratch@warren:tags//local@local:LOCAL/2-1-1)
        Update  keys:config (/scratch@warren:tags/2-1-1 -> /scratch@warren:tags//local@local:LOCAL/2-1-1)
           Mod -rw-r-----    1 root     root           16 2026-12-24 19:50:46 UTC /etc/app.keys
          --->                          +4242

  `+4242` is a group id that the system running Conary has no name for. Conary
  reads owners with that system's names, also for an offline root: for a group
  id that it does name, `verify` prints its name (`nginx` for 999 in the dev
  container), which is not the root's. An update wrote the number back.

## Alternatives and /etc/shells

No handler exists for either yet. Of the rpms in `work/rpms`, the scriptlets of
`netcat` and `p11-kit-trust` use alternatives and those of `bash` write
`/etc/shells`. All three are capsules, so their rpm scriptlets do the work: a
handler is needed only when one of them is built from source.

## Boot proof of the service packages (group-warren-test)

`group-warren-test` on `localhost@warren:1-test` is `group-bootstrap` plus
every package of `services.txt`, each pinned to the full version that
`conary rq NAME=LABEL` (without `--all-versions`) prints. Same settings as
`group-bootstrap`: `depCheck` and `checkPathConflicts` on, `autoResolve` off.
`service_group.py` generates it, `commit-test-group.sh` commits it (version
`test_<digest of the recipe>`, skip when nothing changed). `group-bootstrap`
and `group_state.py` are unchanged; the commit and cook steps of
`commit-group.sh` moved to `lib/group_commit.sh`, which both scripts use.

"Latest" is Conary's order, not the name: on 2026-12-25 the latest
`group-bootstrap` was `fc45_1af4f4bbd959` (built 2026-12-22, equal to the
digest of the current manifest), not `fc45_42195567b960` (2026-12-18).

Its root has its own state directory, root, image and host copy:
`/build/warren-test/{bootstrap,root,image.raw}` and `work/test-image/`.

### Commands

From the `conary` checkout (the root install is the only step that changes
with a dry run):

    devenv/run env DRY_RUN=1 bash /distro/commit-test-group.sh /distro/work     # 5 s, commits nothing
    devenv/run bash /distro/commit-test-group.sh /distro/work                   # the commit
    DEVENV_ROOT=1 devenv/run env ROOT_GROUP=group-warren-test \
        REPO_LABEL=localhost@warren:1-test REPO_MODE=hosted \
        ROOT=/build/warren-test/root BOOT=/build/warren-test/bootstrap \
        ROOT_EXTRAS=/distro/work/group-warren-test/extras.txt \
        bash /distro/install-root.sh /distro/work --force                       # 67 s
    DEVENV_ROOT=1 devenv/run env REQUIRE_ROOT_OK=1 OUT_DIR=/distro/work/test-image \
        bash /distro/make-image.sh /build/warren-test/root /build/warren-test/image.raw   # 48 s

For the dry run add `ROOT_CHANGESET=/build/warren-test/dry/group-warren-test.ccs`
to the install. From the `warren` checkout, on the Mac:

    export BOOT_EXTRAS=$PWD/work/group-warren-test/extras.txt
    export BOOT_STARTED="chronyd.service warrentestd.service"
    ./boot-vm.sh qemu work/test-image/image.raw                        # 16 s
    BOOT_SERVICE_CHECK=1 ./boot-vm.sh lima work/test-image/image.raw   # 12 s
    ./live-updates.sh work/test-image/image.raw                        # about 3 min
    ./live-updates.sh work/image.raw                                   # about 3 min

The host disk needs about 5 GiB for the second host image (the copy is not
sparse there); delete it after use.

### Results with the committed group (2026-12-25)

`group-warren-test=/localhost@warren:1-test/test_263bd269384f-1-1`; a second run
of `commit-test-group.sh` prints `skip`. The group and its source are the only
new entries in the lists of the seven labels. All seven root checks pass, with
`conary verify --all`: 25253 differences accepted, 0 unexplained. QEMU and Lima
boot with 229 troves and no failed unit, the service check passes 10 of 10 and
`live-updates.sh` 14 of 14 on this image.

### Results with the dry run group (2026-12-25)

Nothing was committed; the version lists of the seven labels are unchanged.
The same steps with the committed group are under "Results with the committed
group". The dry run differs from the committed group in this: the group trove is a
local cook (`group-warren-test=...//local@local:COOK/test_263bd269384f-1-0.1`),
the members are the same. `conary verify --all` leaves a local cook and
everything below it out (it printed nothing at all), so with `ROOT_CHANGESET`
check 3 verifies the group by name. Check 3 fails when nothing is compared.

The dependency check looks into these troves: the same recipe without
`group-bootstrap` fails to cook with `Group group-warren-test has unresolved
dependencies` (`chrony:config: trove: tzdata:rpm`, the sonames of
`chrony:runtime`, the programs of the handlers).

Root: 229 troves (manifest 223 + 6). The offline install is one `conary
update` in 8 jobs; `redhat-systemd-presets-common:rpm` is in job 2, chrony, the
handlers and the test service are in job 6. `conary verify` shows no
difference for the four added troves: their accepted list is empty. In a root
without `/proc` `/etc/chrony.keys` stays `0640 root:root` and no directory of a
service exists:

    --- 6 the extra troves at their versions
    installed: group-warren-test=/localhost@warren:1-test//local@local:COOK/test_263bd269384f-1-0.1
    installed: warren-tag-handlers=/localhost@warren:1-test/1.0-2-1
    installed: warren-test-service=/localhost@warren:1-test/6-1-1
    installed: chrony=/localhost@warren:1-test/4.9-1-1
    check ok: 6 the extra troves at their versions
    --- 7 the service packages in the root
    user and group chrony created
    user and group warrentest created
    /var/lib/warren/units: chrony-wait.service chronyd-restricted.service chronyd.service warrentestd.service
    chronyd.service enabled: multi-user.target.wants
    warrentestd.service enabled: multi-user.target.wants
    chrony-wait.service not enabled
    chronyd-restricted.service not enabled
    systemd-timesyncd.service not enabled
    /etc/chrony.keys 640 uid 0 gid 0
    /var/lib/chrony absent: left to the boot
    /var/log/chrony absent: left to the boot
    /var/lib/warrentest absent: left to the boot
    check ok: 7 the service packages in the root

QEMU: `BOOTSTRAP-SELFTEST OK troves=229`, `failed units: none`, both services
`Started` in the serial log. Lima: the same count, and the service check below.
The directories of chrony and the test service were made at the first boot
(their birth times are after `uptime -s`), and `/etc/chrony.keys` got its group
then; in the running guest `conary verify chrony` lists that group. The empty
`machine-id` is not a first boot for systemd (`ConditionFirstBoot=yes` unmet),
each service started once and no preset ran; `/var/lib/warren/units` still
holds the four units it held in the root.

### Output of the service check (Lima)

    $ timeout 600 systemctl is-system-running --wait
    running
    (exit 0)
    CHECK OK system-running: running
    $ systemctl --failed --no-legend --plain
    (exit 0)
    CHECK OK failed-units: none expected
    $ systemctl is-active chronyd.service
    active
    (exit 0)
    $ systemctl is-active warrentestd.service
    active
    (exit 0)
    CHECK OK active: chronyd.service=active warrentestd.service=active
    $ systemctl is-enabled chronyd.service
    enabled
    (exit 0)
    $ systemctl is-enabled warrentestd.service
    enabled
    (exit 0)
    $ systemctl is-enabled chronyd-restricted.service
    disabled
    (exit 1)
    $ systemctl is-enabled chrony-wait.service
    disabled
    (exit 1)
    $ systemctl is-enabled systemd-timesyncd.service
    disabled
    (exit 1)
    CHECK OK enabled: chronyd.service=enabled warrentestd.service=enabled chronyd-restricted.service=disabled chrony-wait.service=disabled systemd-timesyncd.service=disabled
    $ grep -E \^\(Name\|Uid\|Gid\): /proc/520/status
    Name:	chronyd
    Uid:	994	994	994	994
    Gid:	994	994	994	994
    (exit 0)
    CHECK OK chronyd-user: MainPID 520, effective uid 994
    $ chronyc tracking
    Reference ID    : 00000000 ()
    Stratum         : 0
    Ref time (UTC)  : Thu Jan 01 00:00:00 1970
    System time     : 0.000000000 seconds fast of NTP time
    Last offset     : +0.000000000 seconds
    RMS offset      : 0.000000000 seconds
    Frequency       : 0.000 ppm slow
    Residual freq   : +0.000 ppm
    Skew            : 0.000 ppm
    Root delay      : 1.000000000 seconds
    Root dispersion : 1.000000000 seconds
    Update interval : 0.0 seconds
    Leap status     : Not synchronised
    (exit 0)
    CHECK OK tracking: chronyc answers; a time server need not be reachable
    $ stat -c %n\ %a\ %U:%G\ born\ %w /var/lib/chrony /var/log/chrony /etc/chrony.keys
    /var/lib/chrony 750 chrony:chrony born 2026-12-25 01:03:22.222040168 +0100
    /var/log/chrony 750 chrony:chrony born 2026-12-25 01:03:22.222092251 +0100
    /etc/chrony.keys 640 root:chrony born 2026-12-25 01:02:15.000000000 +0100
    (exit 0)
    $ uptime -s
    2026-12-25 01:03:18
    (exit 0)
    $ conary verify chrony
    Update  chrony (/localhost@warren:1-test/4.9-1-1 -> /localhost@warren:1-test//local@local:LOCAL/4.9-1-1)
    Update  chrony:config (/localhost@warren:1-test/4.9-1-1 -> /localhost@warren:1-test//local@local:LOCAL/4.9-1-1)
       Mod -rw-r-----    1 root     root            0 2026-12-24 23:44:42 UTC /etc/chrony.keys
      --->                          chrony
    (exit 0)
    CHECK OK chrony-files: directories 750 chrony:chrony, keys 640 root:chrony
    $ getent passwd warrentest
    warrentest:x:993:993:Warren test service:/var/lib/warrentest:/usr/sbin/nologin
    (exit 0)
    $ stat -c %n\ %a\ %U:%G\ born\ %w /var/lib/warrentest /var/lib/warrentest/status
    /var/lib/warrentest 750 warrentest:warrentest born 2026-12-25 01:03:22.231786210 +0100
    /var/lib/warrentest/status 644 warrentest:warrentest born 2026-12-25 01:03:22.461171335 +0100
    (exit 0)
    $ cat /var/lib/warrentest/status
    program=6
    config=2
    greeting=hello
    (exit 0)
    CHECK OK test-service: user, state directory, status of the program
    $ journalctl -b --no-pager -o short-monotonic -u systemd-sysusers -u systemd-tmpfiles-setup -u chronyd -u warrentestd
    [    1.288178] fedora systemd[1]: Starting systemd-tmpfiles-setup.service - Create System Files and Directories...
    [    1.292856] fedora systemd-tmpfiles[196]: /usr/lib/tmpfiles.d/systemd.conf:36: Duplicate line for path "/var/lib/systemd", ignoring.
    [    1.293005] fedora systemd-tmpfiles[196]: /usr/lib/tmpfiles.d/var.conf:14: Duplicate line for path "/var/log", ignoring.
    [    1.294274] fedora systemd[1]: Finished systemd-tmpfiles-setup.service - Create System Files and Directories.
    [    2.345582] fedora systemd[1]: systemd-tmpfiles-setup.service: Deactivated successfully.
    [    2.345623] fedora systemd[1]: Stopped systemd-tmpfiles-setup.service - Create System Files and Directories.
    [    3.648091] fedora systemd[1]: Starting systemd-sysusers.service - Create System Users...
    [    3.701170] fedora systemd[1]: Finished systemd-sysusers.service - Create System Users.
    [    3.752912] fedora systemd[1]: Starting systemd-tmpfiles-setup.service - Create System Files and Directories...
    [    3.811037] fedora systemd[1]: Finished systemd-tmpfiles-setup.service - Create System Files and Directories.
    [    4.007040] fedora systemd[1]: Starting chronyd.service - NTP client/server...
    [    4.030373] fedora systemd[1]: Started warrentestd.service - Warren test service.
    [    4.030967] fedora chronyd[520]: chronyd version 4.9 starting (+CMDMON +REFCLOCK +RTC +PRIVDROP +SCFILTER +SIGND -NTS -SECHASH +IPV6 +DEBUG)
    [    4.031911] fedora chronyd[520]: Using leap second list /usr/share/zoneinfo/leap-seconds.list
    [    4.032062] fedora chronyd[520]: Loaded seccomp filter (level 2)
    [    4.033805] fedora systemd[1]: Started chronyd.service - NTP client/server.
    (exit 0)
    CHECK OK journal: no error from sysusers, tmpfiles and the two services
    $ cat /var/lib/warren/units
    warrentestd.service
    chrony-wait.service
    chronyd-restricted.service
    chronyd.service
    (exit 0)
    $ sh -c find\ /etc/systemd/system\ -type\ l\ -path\ \"\*.wants/\*\"\ \|\ sort
    ... 43 links: the 35 of the installed root, unchanged, plus 8 of make-image.sh (networkd, the selftest) and Lima
    (exit 0)
    $ grep -Ei first\ boot\|preset\|machine\ id
    first-boot-complete.target - First Boot Complete skipped, unmet condition check ConditionFirstBoot=yes
    (exit 0)
    CHECK OK first-boot: chronyd.service: 1 start, 0 stop; warrentestd.service: 1 start, 0 stop;
    PHASE services END

While the VM runs, Lima forwards the guest's UDP port 323 (chronyd's command
port on the loopback address) to the same port of the Mac's loopback address.

### Live updates on both images

On the test image, which holds the packages already (version 6 runs and is
erased first), all 14 checks passed; on `work/image.raw` they passed too. From
the test image:

    CHECK OK preflight: conary, systemd-sysusers, preset, dependencies not tested, both packages are installed
    CHECK OK install: handlers installed before, version 1 alone; user existed already: its creation is not shown
    CHECK OK start: started by hand, the program wrote its status
    CHECK OK update-unit-and-config: MainPID 1605 -> 1737, 1 reload, 1 stop, 1 start
    CHECK OK config-merge:  revision=2   greeting=edited-locally
    CHECK OK update-program: MainPID 1737 -> 1895, 1 reload, 1 stop, 1 start
    CHECK OK failed-start: reported in 10 of 10 rounds
    CHECK OK opted-out: MainPID 4693 kept, 1 reload, unit revision 6 loaded
    CHECK OK formats: captured list-units, show, template stop and oneshot
    CHECK OK after-reboot: MainPID 515, program 6
    CHECK OK remove-running: stopped with its files on disk; user and state stay; edited /etc/warrentestd.conf gone
    CHECK OK reinstall: handlers installed before, version 1 alone: enabled, not started; user existed already
    CHECK OK stays-stopped: unit changed while stopped: still inactive, 1 reload
    CHECK OK remove-handlers: MainPID 1361 kept, still enabled

## Release of the handlers and chrony (2026-12-25)

`STAGE=release` committed the two packages of `services.txt` that are not marked
`test` to `localhost@warren:1` (365 seconds; chrony's build took 175):

| package | on `localhost@warren:1` | tested on `localhost@warren:1-test` as |
|---|---|---|
| warren-tag-handlers | 1.0-1-1 | 1.0-2-1 |
| chrony | 4.9-1-1 | 4.9-1-1 |

- The handlers' source count is lower on `:1` because each label counts its own
  source commits. The first version of the handlers was never on `:1`.
- `conary rq` lists the same files with the same SHA-1s, owners, modes, tags and
  dependencies for both packages on both labels.
- The build roots held no toolchain capsule (252 and 297 troves). The repository
  password and the bus private keys were in no rMake log, file or argv.
- A second run skipped both packages in 3 seconds and committed nothing.
- `run-proof.sh --repo hosted --from root` passed: root, image, QEMU and Lima.
  It proves that `group-bootstrap` is not affected. It does not install the new
  packages: they are not in that group. Their boot proof is the one of
  `group-warren-test`, with the builds of `1-test`.
- The version lists of all seven labels were compared before and after. Only the
  two packages and their sources were added, all on `:1`.
