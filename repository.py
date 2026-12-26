"""The repository hosts of repository.conf and the labels on them."""
import os

CONF = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "repository.conf")


def read_conf(path=CONF):
    """The NAME=value lines of path; ValueError for any other line."""
    values = {}
    with open(path) as conf:
        for line in conf:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, sep, value = line.partition("=")
            if not sep or not name.isidentifier() or not value or \
                    not all(c.isalnum() or c in ".-" for c in value):
                raise ValueError("bad line in %s: %r" % (path, line))
            values[name] = value
    return values


_conf = read_conf()
WARREN_HOST = _conf["WARREN_HOST"]
CAPSULE_HOST = _conf["CAPSULE_HOST"]

TOOLS_LABEL = WARREN_HOST + "@warren:tools"
STAGE1 = WARREN_HOST + "@warren:1-stage1"
ONE = WARREN_HOST + "@warren:1"
ONE_DEVEL = WARREN_HOST + "@warren:1-devel"
ONE_TEST = WARREN_HOST + "@warren:1-test"
FC45 = CAPSULE_HOST + "@bootstrap:fc45"
FC45_DEVEL = CAPSULE_HOST + "@bootstrap:fc45-devel"
