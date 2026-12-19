#!/usr/bin/env python3
"""The rpm epoch of every capsule on a label.

  capsule_epochs.py LABEL [--rq RQLABELS]
  -> one line per ``NAME:rpm`` leaf: ``name<TAB>conary-version<TAB>epoch``
     (the upstream part of the Conary version, as capsule_state.py reads it;
     a header without an Epoch tag is epoch 0, as in the manifest)

``conary rq`` prints no capsule troveinfo, and the rpm file names of
``rq --ls`` carry no epoch, so this reads troveinfo capsule (trove.py
TroveRpmCapsule) of the binary ``:rpm`` component with the client API, in two
round trips: one leaves query, one getTroveInfo.  Read-only.  Troves without a
capsule (source builds) are not listed.  Same setup as resolve_deps.py: conary
on PYTHONPATH and a conaryrc (HOME) that maps the label's host; lib/repo.sh
sets both.  Exits non-zero on any error.

``--rq`` takes the ``conary rq --labels`` output of the same label and makes an
empty answer an error when that output lists capsule binaries, so a query that
returned nothing can never switch the epoch check off.
"""
import sys

from conary import conarycfg, conaryclient, trove
from conary.versions import Label

import capsule_state


def capsule_epochs(repos, label):
    """[(name, upstream version, epoch)] of the :rpm leaves on label."""
    leaves = repos.getTroveLeavesByLabel({None: {Label(label): None}})
    tups = [(name, version, flavor)
            for name, versions in leaves.items() if name.endswith(":rpm")
            for version, flavors in versions.items() for flavor in flavors]
    infos = repos.getTroveInfo(trove._TROVEINFO_TAG_CAPSULE, tups) if tups else []
    out = []
    for (name, version, _), info in zip(tups, infos):
        if info is None or info.type() != "rpm":
            continue
        upstream = version.trailingRevision().asString().split("-")[0]
        out.append((name[:-len(":rpm")], upstream, info.rpm.epoch() or 0))
    return sorted(out)


def lists_capsules(rq_text, label):
    """True when ``rq --labels`` output shows a capsule binary on label."""
    binaries, _ = capsule_state.parse_rq(rq_text, label)
    return bool(set(binaries) - capsule_state.NON_CAPSULE)


def main(argv):
    if len(argv) not in (1, 3) or argv[1:2] not in ([], ["--rq"]):
        sys.stderr.write(__doc__)
        return 2
    rq_text = ""
    if len(argv) == 3:
        with open(argv[2]) as fh:
            rq_text = fh.read()
    repos = conaryclient.ConaryClient(
        conarycfg.ConaryConfiguration(True)).getRepos()
    rows = capsule_epochs(repos, argv[0])
    if not rows and lists_capsules(rq_text, argv[0]):
        sys.stderr.write("capsule_epochs: %s has capsule binaries but no "
                         ":rpm leaves were returned\n" % argv[0])
        return 1
    for name, version, epoch in rows:
        print("%s\t%s\t%s" % (name, version, epoch))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
