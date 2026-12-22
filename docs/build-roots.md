# Warren build roots: how rMake picks toolchain troves across labels

Research note for tasks 12.2 and 14.1 (Phases 12-14, self-hosting toolchain). Paths
are relative to the `rmake` checkout (`/rmake` in the container) unless they start
with `conary/` (`/src`) or `warren/`. Line numbers are those of rmake f85963e and
the conary working tree at the time of writing.

Short answers:

1. Build requirements are resolved by `installLabelPath` order alone. The first
   label that has the requested name wins. `buildLabel` is not searched.
2. Stage 1 works with label order: put `:1-stage1` ahead of fc45 and fc45-devel.
3. Stage 2 cannot be guaranteed by label order. A name missing on `:1-stage1`
   falls through, and dependency resolution adds troves the recipe never named.
   Add a post-resolve check on the job's installed-trove list (14.1).
4. Capsule names (`glibc-devel`) and Conary components (`glibc:devel`) are
   different trove names. A recipe must name the component for a from-source
   build root.
5. rMake's chroot install does not report file conflicts, so a mixed root fails
   silently, not loudly.

## 1. How rMake picks each build requirement

Config keys (`rmake/build/buildcfg.py:137-140`): `resolveTroves` (default
`group-dist`), `resolveTrovesOnly`, plus the Conary keys `installLabelPath`,
`buildLabel` and `flavor`. `extra/rmake-host.sh:144-151` writes `buildLabel $2`,
`installLabelPath $3` and `resolveTroves []`. Warren passes
`"$TOOLS_LABEL $LABEL $DEVEL_LABEL"` as `$3` (`warren/build-source.sh:139`), and
the `lib/rmake.sh` `rmake_write_config` wrapper hands both through.

The worker resolves in two steps (`rmake/worker/resolver.py`):

- `_resolve` (235-295) finds the trove for each name in the recipe's
  `buildRequires` with `searchSource.findTroves(installLabelPath, reqs,
  searchFlavor, acrossLabels=False)`. Conary builds one search queue per name
  that walks the labels in order and stops at the first label with a match
  (`conary/conary/repository/findtrove.py:86-100` `addSearchQueue`, 171-182
  `createQueryNoAffinity`, `acrossLabels` False for a label path). A name that
  exists on two labels comes from the earlier one, whatever its version.
- Then `client.resolver.resolveDependencies(... resolveSource=resolveSource)`
  (277-281) satisfies the runtime dependencies (sonames, files, `rpm:` and
  `trove:` deps) of everything chosen so far. Candidates are ranked in
  `rmake/worker/resolvesource.py:546-600` `_selectMatchingResolutionTrove`: troves
  built in this job, then `resolveTroves` members, then the position of the
  trove's label in `installLabelPath` (584-588). The troves it adds are the
  ones the recipe never named. `_addPackages` (299-312) also adds the package
  trove of each chosen component.
- With `resolveTrovesOnly` the label path becomes `None` and the repository
  `None` (`resolver.py:85-113`, 136-142): only troves inside the
  `resolveTroves` groups can be found.

Experiment (throwaway repository, no write to conary-repo; commands in the
appendix). Two troves named `probe` with `/usr/share/probe/marker` holding
`MARKER-from-a` on `localhost@exp:a` and `MARKER-from-b` on `localhost@exp:b`.
A recipe `seen` with `buildRequires = ['probe', ...]` prints the marker in
`setup`. All runs use `buildLabel localhost@exp:a`:

| Run | installLabelPath (after the exp labels: fc45, rmake:support) | probe in the chroot | marker the cook saw |
|-----|-----------------------------------------|---------------------|---------------------|
| R1 | `exp:a exp:b ...` | `probe=localhost@exp:a/1-1-1` | `MARKER-from-a` |
| R2 | `exp:b exp:a ...` | `probe=localhost@exp:b/1-1-1` | `MARKER-from-b` |
| R3 | `exp:a exp:b ...`, build requirement `probeb`, which exists on `exp:b` only | `probeb=localhost@exp:b/1-1-1` | `MARKER-only-on-b` |
| R4 | `exp:b ...` (no `exp:a`) | `probe=localhost@exp:b/1-1-1` | `MARKER-from-b` |
| R5 | no exp label at all | job Failed: `Could not satisfy build requirements: probe=[]` | none |

Reading the table:

- Label order decides (R1 vs R2), and the last two lines of the table show
  that neither the trove's own `buildLabel` (R2, R4: `exp:a` is the build label
  and still loses or is absent) nor the label of the trove being built is
  searched first or at all (R5).
- A name missing on an earlier label falls through to a later one (R3). That is
  the property that breaks stage 2 below.
- Build requirement names are exact trove names. `probe:runtime` was "not
  found" (first attempt, `Could not satisfy build requirements:
  probe:runtime=[], conary-policy:runtime=[]`) because the probe's file under
  `/usr/share` lands in `probe:data`, and `conary-policy` has only `:lib`.
  Name the package (`probe`) or an existing component.

Data rMake exposes after a build, which a check can read:

- `rmake query JOB --info --troves --logs` lists the chroot contents as
  `installing N of M:` blocks of `name=label/version[flavor]` lines (observed in
  R1: `probe=localhost@exp:a/1-1-1`, `probe:data=...`, then the fc45 troves, each
  with its `:rpm` component). The same set is logged as `Resolved troves:` /
  `Build Requirements:` by `resolver.py:210-222`, and each dependency-driven
  addition is logged as `Required: ... Adding: glibc:rpm=localhost@bootstrap:fc45/...`.
- `BuildTrove.getBuildRequirements()` (`rmake/build/buildtrove.py:372`) is the
  same set as Python data, and the cook records it on the committed binary
  trove (`conary/conary/build/cook.py` `getRecursiveBuildRequirements`), shown by
  `conary rq TROVE --buildreqs` (`conary/conary/cmds/conarycmd.py:557`). The
  `rq --buildreqs` path was not exercised here; the `rmake query` output was.

## 2. Stage 1: from-source toolchain ahead of the capsules

Yes. For stage 1 (`:1-stage1`, later packages) use:

    buildLabel          localhost@warren:1-stage1
    installLabelPath    localhost@warren:tools localhost@warren:1-stage1 localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel
    resolveTroves       []

Names present on `:1-stage1` (for example `binutils`, `gmp`, `mpfr`, `libmpc`,
`kernel-headers`, `glibc`) come from there (R1/R2). Everything else (`bash`,
`python3`, `make`, ...) falls through to fc45 and fc45-devel (R3).
`localhost@warren:tools` stays first because the chroot needs its `conary` and
`conary-policy` to cook, as today.

Caveats that apply even in stage 1:

- A recipe that buildRequires the capsule name `glibc-devel` still reaches
  fc45-devel, because `:1-stage1` has no package of that name (section 4).
- Dependency resolution may take a capsule for a soname when a from-source trove
  with the same soname sits on `:1-stage1`: the label-path index ranks
  `:1-stage1` first, so the source trove wins when it provides the dependency,
  and the capsule is used only when it does not.

## 3. Stage 2: excluding the capsule toolchain

Label order alone cannot guarantee it. Three leaks:

a. **Fall-through (R3).** A toolchain name that `:1-stage1` lacks resolves from
   fc45 or fc45-devel without any error.
b. **Dependency resolution.** In the R1 log the `conary` capsule's soname
   requirements added `glibc:rpm`, `openssl-libs:rpm`, `python3-libs:rpm` and
   others that no recipe named (`Required: soname: ELF64/libc.so.6(...)`,
   `Adding: glibc:rpm=localhost@bootstrap:fc45/2.44-1-1`). Those capsules
   require `rpm:` and soname deps; the capsule `glibc-devel:rpm` provides
   `trove: glibc-devel`, `rpm: glibc-devel`, `rpm: glibc-headers` and
   `soname: ELF64/crt1.o(...)`. A from-source `glibc:devel` provides none of the
   `rpm:` names. A capsule that requires `rpm: glibc-devel` or
   `rpm: glibc-headers` therefore pulls in the capsule.
c. **Names.** The capsules are packages with one `:rpm` component:
   `glibc-devel`, `glibc`, `libgcc`, `libstdc++`, `gcc`, `cpp`, `binutils`.
   Source troves are `glibc:devel`, `glibc:lib`, `gcc:runtime` and so on. A
   recipe that says `glibc-devel` always reaches fc45-devel.

Also:

- **File conflicts are not reported.** The chroot install runs with
  `checkPathConflicts=False` and `replaceFiles=True`
  (`rmake/worker/chroot/rootfactory.py:187,196`). A source `glibc:lib` and the
  `glibc` capsule own the same paths (`/usr/lib64/libc.so.6`); whichever is
  installed last silently owns them, so a mixed root builds with no error and
  with an unknown libc. That is a second reason stage 2 must not mix the two.
  (Reading of the code; a mixed install was not run.)
- The fc45 label also holds toolchain runtime capsules, not only fc45-devel:
  see the name list below.

### Blocker: every capsule requires the glibc capsule by rpm name

**Superseded (FR-7 and the stage-1 glibc).** Source troves can now carry `rpm:`
provisions and the stage-1 glibc declares those the capsules ask for, so a
stage-2 chroot holds no glibc capsule; what follows is the state of
2026-12-20.

Checked after the experiment (read-only `conary rq --deps`, 2026-12-20):

- Every ELF capsule on fc45 requires `rpm: rtld[GNU_HASH]` (`bash:rpm` and
  `python3:rpm`, for example). The only trove on fc45 or fc45-devel that
  provides it is `glibc:rpm=2.44-2-1`
  (`conary rq --what-provides 'rpm: rtld[GNU_HASH]' --install-label localhost@bootstrap:fc45`).
- A recipe cannot add an `rpm:` provision. `r.Provides` accepts only `file`,
  `soname:` and `abi:`, and "other prefixes are reserved"
  (`conary/build/packagepolicy.py:2653-2658`, `_markProvides` at about line 3383).

So while the stage-2 chroot holds any fc45 capsule (bash, coreutils, python3,
conary's dependencies), dependency resolution adds the glibc capsule, and the
14.1 check as specified can never pass. Mechanisms 1 to 4 below detect the leak
but do not remove it. The options for removing it:

- **A. Let source troves carry `rpm:` provisions.** Extend Conary's `Provides`
  policy (in this port) to accept `rpm:` provisions, so the from-source glibc
  can declare `rpm: rtld[GNU_HASH]`, `rpm: glibc` and so on. Likewise libgcc
  and libstdc++ for capsules that require them by rpm name. This is a Conary
  change and needs approval.
- **B. Narrow the stage-2 rule.** No capsule compiler, assembler, linker,
  headers or static/devel parts (`gcc`, `cpp`, `binutils`, `glibc-devel`,
  `kernel-headers`, `libmpc`, `gmp`/`mpfr` devel parts) in the chroot. The
  glibc, libgcc and libstdc++ runtime capsules stay because the capsules need
  them, and the comparison in 14.2 shows whether the result depends on them.
  This needs a PRD change, and it leaves the silent path-overwrite problem
  above between `glibc:lib` and `glibc:rpm`.
- **C. A chroot of source troves only.** Every build requirement of the seven
  packages, built from source (bash, coreutils, make, sed, gawk, grep, perl,
  python3, ...). That is most of milestone 4 and out of scope here.

`libxcrypt` is in the deny set below only because `glibc-devel` pulls it.
It is not one of the seven packages. If stage 2 needs `crypt.h` or libcrypt,
the deny set cannot include it without adding libxcrypt to the build list.
That is a scope question for 14.1.

### Mechanisms, in the order to prefer

1. **Post-resolve check (recommended for 14.1).** Keep the label path
   `tools :1-stage1 fc45` (drop fc45-devel only if the non-toolchain
   requirements, `make`, `cmake`, `tar`, `patch`, `bzip2` which live there today,
   allow it; see 12.2) and add a check on the finished job. After
   `rmake build` and `rmake poll`, run `rmake query JOB --info --troves --logs`,
   take every `name=label/...` line of the `installing` blocks, strip the
   component (`gcc:rpm` is `gcc`), and fail the task if the name is in the deny
   set and the label starts with `localhost@bootstrap:`. The check does not
   depend on how the trove got there (leaks a, b and c all show up as a
   `localhost@bootstrap:` label), so it also catches dependency pulls.
2. **Recipe names.** In stage 2 the recipes name components that exist on
   `:1-stage1` (`glibc:devel`, `gcc:runtime`), so leak c does not occur.
3. **`resolveTroves` plus `resolveTrovesOnly True`.** Strongest: the chroot can
   only contain troves of the listed groups (`resolver.py:85-113`). It needs a
   group on `:1-stage1` that holds every build requirement, including
   `conary`, `bash`, `python3` and their dependencies, so it is heavier: the group
   must be rebuilt whenever a fc45 capsule or a stage-1 trove moves. Worth it only
   if the post-resolve check fails too often.
4. **rMake change (not done; no rMake edits in this task).** A `denyLabels` or
   per-name label filter in `resolvesource.py` would stop the leak at resolution
   time. The check in 1 is cheaper.

### Deny set for the 14.1 check

**As built** (`source_state.py`, `check_toolchain_troves`): any trove whose name,
without its component, matches the pattern below and whose label starts with
`localhost@bootstrap:`; and a list with no toolchain trove from 1-stage1 fails.
One exception, decided for 14.1: the runtime capsule `libxcrypt` from fc45
(package and `libxcrypt:rpm`), which fc45 capsules need for `libcrypt.so.2` and
which no Warren package replaces. `libxcrypt-devel`, `gcc-c++` and
`libstdc++-devel` stay denied. `STAGE=2 build-source.sh` runs it on the dry run
and on the real job.

Names of the seven packages and what they pull, from the hosted labels (read-only
`conary rq`, 2026-12-20):

- `localhost@bootstrap:fc45-devel`: `binutils`, `cpp`, `gcc`, `glibc-devel`,
  `kernel-headers`, `libasan`, `libatomic`, `libmpc`, `libubsan`,
  `libxcrypt-devel`.
- `localhost@bootstrap:fc45`: `glibc`, `glibc-common`, `glibc-minimal-langpack`,
  `gmp`, `libgcc`, `libgomp`, `libstdc++`, `libxcrypt`, `mpfr`.
- Added to `localhost@bootstrap:fc45-devel` on 2026-12-22 to build the stage-1
  gcc: `gcc-c++`, `libstdc++-devel`. In neither label: `glibc-static`.

As a pattern, after removing the component: `^(binutils|cpp|gcc|gcc-c\+\+|glibc|libasan|libatomic|libgcc|libgomp|libmpc|libstdc\+\+|libubsan|libxcrypt|gmp|mpfr|kernel-headers)(-.*)?$`.
`glibc-minimal-langpack` and `glibc-common` match the `glibc` prefix on purpose.
The other fc45-devel names (`make`, `cmake*`, `patch`, `tar`, `bzip2`, `ed`,
`jansson`, `jsoncpp`, `libuv`, `rhash`, `vim-filesystem`, `emacs-filesystem`) are
not toolchain and are allowed.

## 4. Capsule names and Conary components

Capsule troves carry the Fedora package name and exactly one component `:rpm`
(`conary rq glibc-devel=localhost@bootstrap:fc45-devel --components` shows only
`glibc-devel:rpm`). Their provides are Fedora's: `trove: glibc-devel`,
`trove: glibc-devel:rpm`, `rpm: glibc-devel`, `rpm: glibc-headers`,
`soname: ELF64/crt1.o(SysV aarch64)`, and `file:` paths for `gcc`
(`file: /usr/bin/gcc`). Their requires are `rpm:` names, `abi:`, `file:` and
`soname:` (`glibc-devel:rpm` requires `rpm: glibc`).

A source-built trove gets the components Conary policy assigns
(`conary/config/components/base/`, for example `devel.py`): `glibc:runtime`,
`glibc:lib`, `glibc:devel`, `glibc:data`, `gcc:runtime`, and its provides are
`trove:`, `soname:` and `file:` (and no `rpm:`). Consequences:

- `buildRequires = ['glibc-devel']` finds the capsule, never `glibc:devel`. For a
  from-source root the recipe must say `glibc:devel` (or `glibc`, the package,
  which installs all components). `libstdc++` becomes `libstdc++:lib` (or
  `gcc:lib`, wherever the recipe puts it); `gcc-c++` becomes `gcc:runtime`;
  `gcc`, `binutils`, `gmp`, `mpfr`, `libmpc` and `kernel-headers` keep their
  package names, which also exist as source packages, so `gcc` is the one name
  that works at every stage.
- `glibc-devel` has no equivalent package from source. One way to keep recipes
  stage-neutral is to commit the stage-1 and stage-2 recipes with the
  `buildRequires` line chosen by `build-source.sh` (a sed on the committed copy);
  a class-level `buildRequires` cannot read an rMake macro. This was not tried.
- The mixed root needs matching runtime dependencies. A capsule that requires
  `rpm: glibc` is satisfied only by the glibc capsule: a from-source `glibc` does
  not provide `rpm: glibc`. During stage 1, tools that come from fc45 (`bash`,
  `python3`, `conary`) keep requiring `soname: libc.so.6(GLIBC_2.xx ...)`, which
  the source glibc can provide, so the soname path is the one that works.
  `rpm:` requirements against toolchain capsules do not resolve to source
  troves: expect a missing-dependency failure, not a quiet fallback, unless a
  capsule is also present. That is the case the post-resolve check exists for.
  Whether a source glibc can satisfy every soname version string fc45 asks for is
  something the first stage-1 glibc build will show.
- Dependency class mismatches (`file:` and `soname:` against `rpm:` and
  `trove:`) are the reason a name-only recipe change is not enough on its own.

## 5. Recommendations

**12.2, `build-source.sh`.**

- Take the stage from the environment variable `STAGE` (`1` or `2`; unset is
  today's behaviour for the existing `zlib-ng-compat`, `conary`,
  `conary-policy` builds, which stay on `localhost@bootstrap:fc45`). The
  packages of a stage are listed in `toolchain-stage1.txt` and
  `toolchain-stage2.txt`; a stage-2 package declared `devel` there goes to
  `localhost@warren:1-devel`. Built in 12.2, see `docs/build-notes.md`.
- Stage 1: `buildLabel localhost@warren:1-stage1`, ILP
  `localhost@warren:tools localhost@warren:1-stage1 localhost@bootstrap:fc45
  localhost@bootstrap:fc45-devel`.
- Stage 2 (as built: `localhost@warren:tools localhost@warren:1-stage1
  localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel`; see
  `build-notes.md`): the recommendation was `buildLabel localhost@warren:1`, ILP
  `localhost@warren:tools localhost@warren:1-stage1 localhost@bootstrap:fc45`,
  adding `localhost@bootstrap:fc45-devel` last only if non-toolchain build
  requirements need it (`make`, `cmake`, `patch`, `tar`, `bzip2`); the 14.1 check
  allows those names. If fc45-devel is present, the check is what keeps the
  toolchain out, not the label order.
- Pass the label and ILP through `rmake_write_config "$LABEL" "$ILP"`; keep
  `resolveTroves []`.
- Log the ILP and the number of build requirements per label from the
  `installing` blocks of `rmake query JOB --info --troves --logs`, like the
  existing `buildreqs from N localhost@warren:tools` line.
- A node on a busy host does not take commands (see the load note below); long
  builds should set the node's `loadThreshold` in the node config, not in
  Warren's scripts.

**14.1, stage-2 check.**

- Input: the job id of each stage-2 build. Command: `rmake query JOB --info
  --troves --logs`.
- Parse every `name=label/version[flavor]` line inside an `installing N of M:`
  block. Drop `:component` from the name. Fail if the name matches the deny
  pattern of section 3 and the label starts with `localhost@bootstrap:`.
  Also fail if no `localhost@warren:1-stage1` toolchain trove appears (a check
  that sees zero troves proves nothing); print the offending lines.
- Unit-test the parser on a captured listing that contains one fc45 `glibc:rpm`
  line, and run one positive control (R1-style job whose chroot holds a probe on a
  denied name).

**12.1 findings that surprised.**

- `rmake query --troves --logs` is the only complete list; `getBuildRequirements`
  and `conary rq --buildreqs` were not compared against it.
- Dispatcher load gate: `rmake/multinode/server/dispatcher.py:433` withholds
  commands from a node whose one-minute load average exceeds `loadThreshold`
  (`rmake/node/nodecfg.py:77`, default 2). On this host (load 14-35) a job sat
  at `State: Loading` for 8 minutes with no node log line until `loadThreshold
  1000` was written into the node config. A Warren build run on a busy host
  looks hung for the same reason.

## Appendix: experiment

Run from the `conary` checkout, with the rMake e2e host library and Warren's
`lib/repo.sh`; nothing is written to conary-repo and nothing stays running.

- A copy of the local e2e repository (`/build/rmake-e2e/bootstrap`, fc45
  capsules and `conary-policy` on `localhost@rmake:support`) is placed under
  `/tmp/spike`, served on `127.0.0.1:17720` by the Conary repository server,
  with the probe troves committed and cooked by `repo_cvc` as the owner of the
  state directory.
- rMake server, node and message bus are started with `rmake_prepare`,
  `rmake_bus_certs`, `rmake_write_rmakerc`, `rmake_write_serverrc`,
  `rmake_write_noderc`, `rmake_start_server`, `rmake_start_node` from
  `extra/rmake-host.sh`. The generated `rmakerc` was checked:
  `repositoryMap       localhost http://127.0.0.1:17720/conary/` and no
  `host.docker.internal`.
- Each run rewrites `rmakerc` with its `buildLabel` and `installLabelPath`, then
  `rmake build --no-watch seen.recipe`, `rmake poll JOB`, `rmake query JOB
  --info --troves --logs`.
- The container (`devenv/run-rmake --root`) is removed on exit; the script's trap
  also stops the node, the server and the repository.
