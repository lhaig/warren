# Warren

Warren is an experimental Linux distribution built with
[Conary](https://github.com/warrenlinux/conary), the package manager behind rPath
Linux and Foresight Linux. Conary keeps packages in versioned repositories with
branches, and updates can be rolled back.

The name: "conery" is an old English word for a rabbit warren.

Warren and the Python 3 port of Conary were written with Claude, Anthropic's AI
model.

## Status

Warren is a proof of concept. There is nothing to download or install yet.

What works, on aarch64:

- 223 Fedora 45 RPMs, wrapped as Conary packages ("capsules") and committed to
  a Conary repository.
- Conary itself, ported to Python 3 and built from source as a Conary package.
- One group, `group-bootstrap`, that installs all of it into an empty root.
- A disk image made from that root, which boots under QEMU and Lima and checks
  its own package count.
- The same build from a repository server in a VM: PostgreSQL, gunicorn and
  nginx, with verified TLS.

What is missing:

- No installer and no desktop.
- No public package repository.
- No x86_64 build.
- The packages are Fedora's binaries. The plan is to replace them with packages
  built from source.

## Build it

The build runs on an Apple silicon Mac. It needs Docker Desktop, QEMU and
[Lima](https://lima-vm.io), and network access to the Fedora mirrors.

Clone the three repositories next to each other:

    git clone https://github.com/warrenlinux/conary.git
    git clone https://github.com/warrenlinux/conary-policy.git
    git clone https://github.com/warrenlinux/warren.git

Build Conary in its Fedora container (the first run also builds the container
image):

    cd conary
    devenv/run sh -c 'make -C conary/lib/ext &&
        make -C conary/lib elf.so filename_wrapper.so &&
        make -C conary constants.py'

Run the whole build, from fetching the RPMs to booting the image:

    cd ../warren
    ./run-proof.sh

It ends with `ALL STAGES PASSED`. A full run took about 10 minutes with the
local repository. The image is `work/image.raw`.

To use the repository server in a VM instead:

    ./repo-vm.sh up
    ./run-proof.sh --repo hosted

## How it fits together

| stage | what it does |
|-------|--------------|
| `fetch` | resolves and downloads the RPMs, records a SHA-256 for each |
| `recipes` | writes one Conary recipe per RPM |
| `repo` | commits and builds every recipe into the repository |
| `conary` | builds Conary from the sibling checkout |
| `source` | builds zlib-ng-compat from source with rMake (hosted repository only) |
| `group` | builds `group-bootstrap` with dependency checks on |
| `root` | installs the group into an empty root and checks it |
| `image` | makes a bootable GPT disk image |
| `boot-qemu`, `boot-lima` | boot the image and check the result |

The toolchain stages (`STAGE=1`, `2`) and the service stages (`STAGE=test`,
`release`) are stages of `build-source.sh`, not of `run-proof.sh`.

`./live-updates.sh` (hosted repository) boots a clone of the image and tries
updates of a test service on its running systemd.

`commit-test-group.sh` (hosted repository) makes `group-warren-test`,
`group-bootstrap` plus the service packages, on `repo.warrenlinux.org@warren:1-test`. Its
root, image and boot checks are options of `install-root.sh`, `make-image.sh`
and `boot-vm.sh`; the commands are in
[docs/build-notes.md](docs/build-notes.md), "Boot proof of the service
packages".

`./run-proof.sh --from STAGE` and `--only STAGE` run part of it. The details of
every stage are in [docs/build-notes.md](docs/build-notes.md).

## Tests

From the `conary` checkout:

    devenv/run sh -c 'cd /distro && python3 -m pytest -q tests'

## Licence

Copyright (c) 2026 Lance Haig. Licensed under the Apache License, Version 2.0
(see `LICENSE`), the same licence as Conary.

This repository holds only scripts, recipes and documentation. The Fedora RPMs
it fetches and the images it builds are generated into the gitignored `work/`
and are not part of it; they remain under their own licences. Fedora is a
trademark of Red Hat, Inc. This project is not affiliated with or endorsed by
Red Hat, the Fedora Project, SAS Institute Inc. or rPath.
