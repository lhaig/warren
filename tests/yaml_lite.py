"""Just enough YAML for the Lima file repo-vm.sh writes (no PyYAML needed).

Top level `key: value` lines become strings (flow lists stay as their text);
a `key:` with no value followed by `  - k: v` items becomes a list of dicts.
"""


def parse(text):
    out = {}
    key = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith(" "):
            k, _, v = raw.partition(":")
            v = v.strip()
            if v:
                out[k] = v
                key = None
            else:
                out[k] = []
                key = k
            continue
        line = raw.strip()
        if line.startswith("- "):
            out[key].append({})
            line = line[2:]
        k, _, v = line.partition(":")
        out[key][-1][k.strip()] = v.strip()
    return out
