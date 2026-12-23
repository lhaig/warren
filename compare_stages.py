#!/usr/bin/env python3
"""Compare two installed roots of the same packages, file by file: the file
list, types, modes, link targets and contents (owners and times are not
compared).

  compare_stages.py ROOT_A ROOT_B [--exclude PATH]...

PATH is relative to a root; it and everything below it is left out of both
(conary's own database, for one).

Files with the same bytes are equal.  Otherwise ELF files and ar members are
compared section by section, with the program headers, after removing only
this, each listed in the output with the files where it hid a difference:

  build-id             .note.gnu.build-id
  debuglink            .gnu_debuglink
  debug-sections       what `strip -g` removes, on both sides
  symbol-table         .symtab and .strtab, of linked programs and shared
                       libraries only (in an object they carry meaning)
  comment-ident        .comment, when the two differ in "GCC: (...) N.N.N"
                       strings only; both values are printed
  executable-checksum  the 16 bytes of the symbol executable_checksum, in cc1
                       and cc1plus only
  ar-header            date, uid and gid of an archive member (its name, its
                       place, its mode and its contents are compared)
  ar-symbol-index      the archive's symbol index
  ar-name-table        the archive's table of long names (the names are
                       compared)
  layout               section file offsets and the order of the section name
                       table (the names are compared)

A byte outside every section that is not zero and differs is a difference, and
so is a file whose bytes differ for none of the reasons above.

Exit status: 0 no other difference, 1 differences (DIFF lines), 2 an error (a
missing tool, an unreadable file, an empty root): never a match.
"""
import argparse
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile

IDENT_RE = re.compile(rb"^GCC: \([^)]*(\([^)]*\))?[^)]*\) \d+\.\d+\.\d+( .*)?$")
CHECKSUM_FILES = ("cc1", "cc1plus")
CHECKSUM_SYMBOL = b"executable_checksum"
SHT_SYMTAB, SHT_RELA, SHT_NOBITS, SHT_REL = 2, 4, 8, 9
ET_REL = 1


class Error(Exception):
    pass


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def walk(root, exclude):
    """{relative path: lstat} of everything below ROOT.  A root that is absent
    or no directory fails in os.walk."""

    def fail(exc):
        raise exc

    out = {}
    for top, dirs, files in os.walk(root, onerror=fail):
        for name in dirs + files:
            path = os.path.join(top, name)
            rel = os.path.relpath(path, root)
            if not any(rel == e or rel.startswith(e + "/") for e in exclude):
                out[rel] = os.lstat(path)
    if all(stat.S_ISDIR(s.st_mode) for s in out.values()):
        raise Error("%s holds no file" % root)
    return out


def kind(st):
    for name, test in (("directory", stat.S_ISDIR), ("file", stat.S_ISREG),
                       ("symlink", stat.S_ISLNK)):
        if test(st.st_mode):
            return name
    return "special %o:%d" % (stat.S_IFMT(st.st_mode), st.st_rdev)


class Elf:
    """A 64-bit little-endian ELF file (all a Warren package holds)."""

    def __init__(self, data, where):
        if data[4:6] != b"\x02\x01":
            raise Error("%s: not a 64-bit little-endian ELF file" % where)
        try:
            self._parse(data)
        except (struct.error, IndexError, ValueError) as exc:
            raise Error("%s: cannot parse the ELF file: %s" % (where, exc))

    def _parse(self, data):
        head = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
        ident, self.type, machine, version, entry = head[:5]
        phoff, shoff, flags, _, phsize, phnum, shsize, shnum, strndx = head[5:]
        self.header = (ident, self.type, machine, version, entry, flags)
        self.segments = [struct.unpack_from("<IIQQQQQQ", data,
                                            phoff + i * phsize)
                         for i in range(phnum)]
        raw = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shsize)
               for i in range(shnum)]
        names = data[raw[strndx][4]:raw[strndx][4] + raw[strndx][5]] \
            if raw else b""
        self.sections = []
        self.offsets = [h[4] for h in raw]
        rest = bytearray(data)
        for at, size in ([(0, 64), (phoff, phnum * phsize),
                          (shoff, shnum * shsize)]
                         + [(h[4], h[5]) for h in raw if h[1] != SHT_NOBITS]):
            rest[at:at + size] = bytes(len(rest[at:at + size]))
        # what no header and no section covers, without the zero padding
        self.padding = bytes(rest).replace(b"\0", b"")
        for h in raw:
            body = b"" if h[1] == SHT_NOBITS else data[h[4]:h[4] + h[5]]
            if h[1] != SHT_NOBITS and len(body) != h[5]:
                raise ValueError("a section ends past the end of the file")
            self.sections.append({
                "name": names[h[0]:names.index(b"\0", h[0])].decode(),
                "type": h[1], "flags": h[2], "addr": h[3], "size": h[5],
                "link": h[6], "info": h[7], "align": h[8], "entsize": h[9],
                "data": body})

    def named(self, name):
        return [s["data"] for s in self.sections if s["name"] == name]

    def symbol(self, name):
        """(section index, address, size) of the symbol NAME, or None."""
        for tab in self.sections:
            if tab["type"] != SHT_SYMTAB:
                continue
            strings = self.sections[tab["link"]]["data"]
            for off in range(0, len(tab["data"]), 24):
                n, _, _, shndx, value, size = struct.unpack_from(
                    "<IBBHQQ", tab["data"], off)
                if strings[n:strings.index(b"\0", n)] == name:
                    return shndx, value, size
        return None


class Comparison:
    def __init__(self, strip, tmp):
        self.strip = strip
        self.tmp = tmp
        self.diffs = []
        self.used = {}      # normalisation -> files
        self.comments = []

    def diff(self, where, what):
        self.diffs.append("DIFF %s: %s" % (where, what))

    def note(self, name, where):
        files = self.used.setdefault(name, [])
        if where not in files:
            files.append(where)

    def stripped(self, data, where):
        src, out = (os.path.join(self.tmp, n) for n in ("in", "out"))
        with open(src, "wb") as fh:
            fh.write(data)
        r = subprocess.run([self.strip, "-g", "-o", out, src],
                           capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
        if r.returncode:
            raise Error("%s: strip -g failed: %s" % (where, r.stderr.strip()))
        result = read(out)
        os.unlink(out)
        return result

    def contents(self, a, b, where, shown, name):
        """A and B, bytes of the file or member SHOWN; WHERE is the file the
        normalisations are listed under."""
        if a == b:
            return
        if a[:4] == b[:4] == b"\x7fELF":
            self.elf(a, b, where, shown, name)
        elif a[:8] == b[:8] == b"!<arch>\n" and where == shown:
            self.archive(a, b, where)
        else:
            self.diff(shown, "contents differ")

    def elf(self, a, b, where, shown, name):
        full = [Elf(x, shown) for x in (a, b)]
        bare = [Elf(self.stripped(x, shown), shown) for x in (a, b)]
        linked = full[0].type != ET_REL and full[1].type != ET_REL
        removed = {".note.gnu.build-id": "build-id",
                   ".gnu_debuglink": "debuglink"}
        for section, norm in removed.items():
            if full[0].named(section) != full[1].named(section):
                self.note(norm, where)
        debug = [[s["data"] for s in f.sections
                  if s["name"].startswith((".debug", ".zdebug", ".rela.debug"))]
                 for f in full]
        if debug[0] != debug[1]:
            self.note("debug-sections", where)
        if linked:
            removed.update({".symtab": "symbol-table",
                            ".strtab": "symbol-table"})
            for section in (".symtab", ".strtab"):
                if bare[0].named(section) != bare[1].named(section):
                    self.note("symbol-table", where)

        if full[0].padding != full[1].padding:
            self.diff(shown, "non-zero bytes outside every section differ")
        if bare[0].offsets != bare[1].offsets \
                or bare[0].named(".shstrtab") != bare[1].named(".shstrtab"):
            self.note("layout", where)
        if bare[0].header != bare[1].header:
            self.diff(shown, "ELF header differs")
        if bare[0].segments != bare[1].segments:
            self.diff(shown, "program headers differ")
        sides = []
        for f in bare:
            names = [s["name"] for s in f.sections]
            kept = []
            for s in f.sections:
                if s["name"] in removed:
                    continue
                s = dict(s)
                if s["link"] < len(names):
                    s["link"] = names[s["link"]]
                if s["type"] in (SHT_REL, SHT_RELA) and s["info"] < len(names):
                    s["info"] = names[s["info"]]
                # the name table follows the names compared here
                if s["name"] == ".shstrtab":
                    s["data"], s["size"] = b"", 0
                kept.append(s)
            sides.append(kept)
        if [s["name"] for s in sides[0]] != [s["name"] for s in sides[1]]:
            self.diff(shown, "section lists differ: %s != %s" % tuple(
                " ".join(s["name"] for s in side) for side in sides))
            return
        if name in CHECKSUM_FILES:
            self.mask_checksum(bare, sides, where)
        for x, y in zip(*sides):
            if x["name"] == ".comment" and x["data"] != y["data"] \
                    and self.idents_only(x, y, shown, where):
                continue
            for key in ("type", "flags", "addr", "size", "link", "info",
                        "align", "entsize"):
                if x[key] != y[key]:
                    self.diff(shown, "section %s: %s %s != %s"
                              % (x["name"], key, x[key], y[key]))
            if x["data"] != y["data"]:
                at = [i for i, (p, q) in enumerate(zip(x["data"], y["data"]))
                      if p != q]
                first = at[0] if at else min(x["size"], y["size"])
                self.diff(shown, "section %s contents differ (%d bytes of the "
                          "common length, first at 0x%x)"
                          % (x["name"], len(at), first))

    def mask_checksum(self, elves, sides, where):
        found = [f.symbol(CHECKSUM_SYMBOL) for f in elves]
        if None in found or found[0] != found[1] or found[0][2] != 16:
            return
        shndx, value, size = found[0]
        section = elves[0].sections[shndx]["name"]
        start = value - elves[0].sections[shndx]["addr"]
        cut = []
        for side in sides:
            s = next(s for s in side if s["name"] == section)
            cut.append(s["data"][start:start + size])
            s["data"] = (s["data"][:start] + bytes(size)
                         + s["data"][start + size:])
        if cut[0] != cut[1]:
            self.note("executable-checksum", where)

    def idents_only(self, x, y, shown, where):
        strings = [[s for s in sec["data"].split(b"\0") if s]
                   for sec in (x, y)]
        other = [[s for s in side if not IDENT_RE.match(s)]
                 for side in strings]
        if other[0] != other[1]:
            return False
        self.note("comment-ident", where)
        self.comments.append("%s .comment: A %s B %s" % ((shown,) + tuple(
            "[%s]" % ", ".join('"%s"' % s.decode(errors="replace")
                               for s in side) for side in strings)))
        return True

    def archive(self, a, b, where):
        sides = [members(x, where) for x in (a, b)]
        if sides[0][0] != sides[1][0]:
            self.note("ar-symbol-index", where)
        if [m[1] for m in sides[0][1]] != [m[1] for m in sides[1][1]]:
            self.note("ar-header", where)
        if sides[0][2] != sides[1][2]:
            self.note("ar-name-table", where)
        x, y = sides[0][1], sides[1][1]
        if [m[0] for m in x] != [m[0] for m in y]:
            self.diff(where, "archive members differ (names, number or order):"
                      " %s != %s" % (" ".join(m[0] for m in x),
                                     " ".join(m[0] for m in y)))
            return
        for (name, _, mode, data), (_, _, mode2, data2) in zip(x, y):
            shown = "%s(%s)" % (where, name)
            if mode != mode2:
                self.diff(shown, "mode %s != %s" % (mode, mode2))
            self.contents(data, data2, where, shown, name)


def members(data, where):
    """(symbol index, [(name, (date, uid, gid), mode, contents)], long names)
    of an archive, by position: two members may have one name."""
    index, longnames, out, at = [], b"", [], 8
    while at < len(data):
        head = data[at:at + 60]
        if len(head) != 60 or head[58:] != b"`\n":
            raise Error("%s: cannot parse the archive at %d" % (where, at))
        name = head[:16].decode().rstrip()
        size = int(head[48:58])
        body = data[at + 60:at + 60 + size]
        if len(body) != size:
            raise Error("%s: the archive is cut short" % where)
        at += 60 + size + (size & 1)
        if name in ("/", "/SYM64/"):
            index.append(body)
            continue
        if name == "//":
            longnames = body
            continue
        if name.startswith("/"):
            start = int(name[1:])
            name = longnames[start:longnames.index(b"\n", start)].decode()
        out.append((name.rstrip("/"), head[16:40], head[40:48].decode().strip(),
                    body))
    return index, out, longnames


def compare(root_a, root_b, exclude, strip, tmp):
    a, b = walk(root_a, exclude), walk(root_b, exclude)
    c = Comparison(strip, tmp)
    identical = normalised = different = 0
    for rel in sorted(set(a) | set(b)):
        before = len(c.diffs)
        same = False
        if rel not in b:
            c.diff(rel, "only in A")
        elif rel not in a:
            c.diff(rel, "only in B")
        elif kind(a[rel]) != kind(b[rel]):
            c.diff(rel, "type %s != %s" % (kind(a[rel]), kind(b[rel])))
        else:
            modes = [stat.S_IMODE(s[rel].st_mode) for s in (a, b)]
            if modes[0] != modes[1]:
                c.diff(rel, "mode %04o != %04o" % tuple(modes))
            pa, pb = os.path.join(root_a, rel), os.path.join(root_b, rel)
            if stat.S_ISLNK(a[rel].st_mode):
                if os.readlink(pa) != os.readlink(pb):
                    c.diff(rel, "link target %s != %s"
                           % (os.readlink(pa), os.readlink(pb)))
                same = True
            elif stat.S_ISREG(a[rel].st_mode):
                x, y = read(pa), read(pb)
                same = x == y
                c.contents(x, y, rel, rel, os.path.basename(rel))
                if not same and len(c.diffs) == before and not any(
                        rel in files for files in c.used.values()):
                    c.diff(rel, "the bytes differ and no normalisation "
                                "accounts for it")
            else:
                same = True
        if len(c.diffs) > before:
            different += 1
        elif same:
            identical += 1
        else:
            normalised += 1
    return c, (len(set(a) | set(b)), identical, normalised, different)


def main(argv):
    ap = argparse.ArgumentParser(prog="compare_stages.py")
    ap.add_argument("root_a")
    ap.add_argument("root_b")
    ap.add_argument("--exclude", action="append", default=[])
    args = ap.parse_args(argv)
    try:
        strip = shutil.which("strip")
        if not strip:
            raise Error("strip is not on PATH")
        exclude = [e.strip("/") for e in args.exclude]
        with tempfile.TemporaryDirectory() as tmp:
            c, counts = compare(args.root_a, args.root_b, exclude, strip, tmp)
    except (Error, OSError, ValueError) as exc:
        sys.stderr.write("compare-stages: error: %s\n" % exc)
        return 2
    print("A = %s\nB = %s" % (args.root_a, args.root_b))
    for e in exclude:
        print("excluded: %s" % e)
    for name, files in sorted(c.used.items()):
        print("normalisation %s: %d file%s" % (name, len(files),
                                              "" if len(files) == 1 else "s"))
        for f in files:
            print("    %s" % f)
    for line in c.comments + c.diffs:
        print(line)
    print("%d paths, %d identical, %d equal after normalisation, %d different"
          % counts)
    return 1 if c.diffs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
