"""Put the repo root on sys.path; provide a tiny-rpm builder (rpmbuild)."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# conary itself (for conary.versions); a missing checkout is an error, not a skip
sys.path.insert(1, os.environ.get('CONARY_SRC', '/src'))

SPEC = """\
Name: {name}
Version: {version}
Release: {release}
{epoch}Summary: test package {name}
License: MIT
BuildArch: noarch
AutoReqProv: no
{requires}
%description
test package

%install
mkdir -p %{{buildroot}}/usr/share/{name}
echo {name} > %{{buildroot}}/usr/share/{name}/{name}.txt

%files
/usr/share/{name}/{name}.txt
"""


@pytest.fixture
def tiny_rpms(tmp_path):
    """Build tiny noarch rpms; returns a function giving the rpm directory."""
    counter = []

    def build(names, requires=None, epochs=None, version="1.0", release="1",
              conflicts=None):
        requires = requires or {}
        conflicts = conflicts or {}
        epochs = epochs or {}
        counter.append(1)
        top = tmp_path / ("top%d" % len(counter))
        out = top / "out"
        out.mkdir(parents=True)
        for name in names:
            spec = top / (name + ".spec")
            spec.write_text(SPEC.format(
                name=name, version=version, release=release,
                epoch=("Epoch: %d\n" % epochs[name]) if name in epochs else "",
                requires="".join("Requires: %s\n" % r
                                 for r in requires.get(name, []))
                + "".join("Conflicts: %s\n" % c
                          for c in conflicts.get(name, []))))
            subprocess.run(
                ["rpmbuild", "-bb", "--quiet", "--define", "_topdir " + str(top),
                 "--define", "_rpmdir " + str(out), "--define",
                 "_builddir " + str(top / "b"), "--define",
                 "_buildrootdir " + str(top / "br"), str(spec)],
                check=True, capture_output=True)
        rpms = out / "noarch"
        return rpms

    return build
