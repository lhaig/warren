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

    # tests (offline; build tiny rpms with rpmbuild) and lint
    devenv/run sh -c 'cd /distro && python3 -m pytest -q tests'
    devenv/run python3 -m pyflakes /distro/closure.py /distro/manifest.py /distro/tests
    shellcheck -x fetch-rpms.sh        # on the host, shellcheck is not in the container

## Files

- `roots.txt`: root package names, each with a reason. No dnf.
- `fetch-rpms.sh ROOTS WORKDIR`: resolve, download, write the manifest, check.
- `fetch-rpms.sh --manifest MANIFEST ROOTS WORKDIR`: pinned re-fetch.
- `closure.py`: the offline closure checker (library and CLI, stdlib plus the
  `rpm` python module).
- `manifest.py`: write, read and verify `manifest.tsv`.
- `tests/`: pytest tests for both.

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
