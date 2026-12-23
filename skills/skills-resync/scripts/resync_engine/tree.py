"""The hash of a tree on disk or in git, and the regime line of a SKILL.md."""
import hashlib
import os
import re
from typing import Iterable, List, Optional, Tuple

from .base import _is_link_like, _stat_is_link, fs


# --- tree -----------------------------------------------------------------------------------------
# Text content is hashed with CRLF folded to LF: a clone made under core.autocrlf=true (the Git
# for Windows default) holds the same upstream in CRLF, and a raw-byte hash would read every row
# as moved on one machine and moved back on the other. A NUL in the first 8 KB marks a file as
# binary, git's own heuristic, and binary bytes are hashed untouched. An all-LF tree hashes
# exactly as it did before the fold, so existing baselines stay valid.
def is_text(data: bytes) -> bool:
    return b'\0' not in data[:8000]


def inventory_hash(root: str) -> str:
    """The S2 tree hash: every file, the ignored ones included (V11). --migrate compares the old
    baselines with the same value taken in memory, hash_entries(entries, ignore=False); the fleet
    engine hashes with tree_hash below."""
    if not root or not os.path.isdir(fs(root)):
        return ''
    top = fs(root)
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for name in sorted(filenames):
            p = os.path.join(dirpath, name)
            h.update(os.path.relpath(p, top).replace(os.sep, '/').encode() + b'\0')
            with open(p, 'rb') as fh:
                data = fh.read()
            if is_text(data):
                data = data.replace(b'\r\n', b'\n')
            h.update(data)
            h.update(b'\0')
    return h.hexdigest()[:16]


# --- fleet tree ------------------------------------------------------------------------------------
def is_ignored(rel: str) -> bool:
    """§5.2: a __pycache__ segment, or a .DS_Store or Thumbs.db base name."""
    segs = rel.split('/')
    return '__pycache__' in segs or segs[-1] in ('.DS_Store', 'Thumbs.db')


def _walk_key(rel):
    # §3.5: files first, then subdirectories, each by code point - the key sorts a path's own
    # directories after every file of the directory it sits in.
    segs = rel.split('/')
    return tuple((1, s) for s in segs[:-1]) + ((0, segs[-1]),)


def hash_entries(entries: Iterable[Tuple[str, bytes, bool]], ignore: bool = True) -> str:
    """The §3.5 hash of (relative path, bytes, executable) entries: the executable flag is not
    hashed, text is CRLF-folded, the value is the first 16 hex digits."""
    h = hashlib.sha256()
    for rel, data, _exec in sorted(entries, key=lambda e: _walk_key(e[0])):
        if ignore and is_ignored(rel):
            continue
        if is_text(data):
            data = data.replace(b'\r\n', b'\n')
        h.update(rel.encode('utf-8', 'surrogateescape') + b'\0')
        h.update(data)
        h.update(b'\0')
    return h.hexdigest()[:16]


# What read_disk gives as the content of a link, before the link's target. The NUL makes it binary:
# no patch holds it, and it is not equal to a file whose text is the target.
LINK_MARK = b'\0link\0'


def link_in(entries: Iterable[Tuple[str, bytes, bool]]) -> Optional[str]:
    """The path of the first link among the entries of read_disk, None without one."""
    return next((rel for rel, data, _ in entries if data.startswith(LINK_MARK) and not is_ignored(rel)), None)


def _raise(error: OSError) -> None:
    raise error


def read_disk(path: str, name: Optional[str] = None) -> List[Tuple[str, bytes, bool]]:
    """(relative path, bytes, executable) of every file under a directory, or of one file under
    the name it carries as a row. A link under the directory is one entry, LINK_MARK and its
    target: nothing behind it is read, and a live copy with a link never equals an upstream tree.
    A directory that cannot be listed raises OSError, as a file that cannot be read does."""
    if os.path.isdir(fs(path)):
        top = fs(path)
        out: List[Tuple[str, bytes, bool]] = []
        for dirpath, dirnames, filenames in os.walk(top, onerror=_raise):
            # Before Python 3.12 os.walk enters a junction.
            links = [n for n in dirnames if _is_link_like(os.path.join(dirpath, n))]
            dirnames[:] = sorted(n for n in dirnames if n not in links)
            for fn in sorted(filenames + links):
                p = os.path.join(dirpath, fn)
                st = os.lstat(p)
                if _stat_is_link(st):
                    data, executable = LINK_MARK + os.fsencode(os.readlink(p)), False
                else:
                    executable = bool(st.st_mode & 0o111)
                    with open(p, 'rb') as fh:
                        data = fh.read()
                out.append((os.path.relpath(p, top).replace(os.sep, '/'), data, executable))
        return out
    with open(fs(path), 'rb') as fh:
        data = fh.read()
    return [(name or os.path.basename(path), data, bool(os.lstat(fs(path)).st_mode & 0o111))]


def tree_hash(path: str, name: Optional[str] = None) -> str:
    """The §3.5 hash a lock line holds and --hash prints; '' when the path is absent."""
    if not path or not os.path.lexists(fs(path)):
        return ''
    return hash_entries(read_disk(path, name))


# --- fleet regime ----------------------------------------------------------------------------------
FLAG_LINE = b'disable-model-invocation: true'
# P4: a frontmatter line that names the flag, optional blanks, true in any case and optionally
# quoted, optional blanks, an optional # comment.
FLAG_RE = re.compile(rb'^disable-model-invocation:[ \t]*(?i:"true"|\'true\'|true)[ \t]*(?:#.*)?$')


def _keepends(data: bytes) -> List[bytes]:
    """The lines of data, each keeping its own line end; the last may be unterminated."""
    parts = data.split(b'\n')
    lines = [p + b'\n' for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _fence(line: bytes) -> bool:
    return line.rstrip(b'\r\n') == b'---'


def _frontmatter_lines(data: bytes) -> Optional[Tuple[List[bytes], int, int]]:
    """(lines, opening fence index, closing fence index) by P4: the first line is --- and a later
    line is ---. None without both."""
    lines = _keepends(data)
    if not lines or not _fence(lines[0]):
        return None
    for i in range(1, len(lines)):
        if _fence(lines[i]):
            return (lines, 0, i)
    return None


def frontmatter(data: bytes) -> Optional[Tuple[int, int]]:
    fm = _frontmatter_lines(data)
    return None if fm is None else (fm[1], fm[2])


def regime_flag(data: bytes) -> bool:
    fm = _frontmatter_lines(data)
    if fm is None:
        return False
    lines, opening, closing = fm
    return any(FLAG_RE.match(l.rstrip(b'\r\n')) for l in lines[opening + 1:closing])


def drop_flag(data: bytes) -> bytes:
    fm = _frontmatter_lines(data)
    if fm is None:
        return data
    lines, opening, closing = fm
    return b''.join(l for i, l in enumerate(lines)
                    if not (opening < i < closing and FLAG_RE.match(l.rstrip(b'\r\n'))))


def set_flag(data: bytes, on: bool) -> Optional[bytes]:
    fm = _frontmatter_lines(data)
    if fm is None:
        return None
    if not on:
        return drop_flag(data)
    out = drop_flag(data)
    lines, _opening, closing = _frontmatter_lines(out)
    # The new line takes the closing fence's own line end; a fence at the end of the file gets a
    # plain LF.
    end = lines[closing][3:] or b'\n'
    lines.insert(closing, FLAG_LINE + end)
    return b''.join(lines)


def without_flag(entries: List[Tuple[str, bytes, bool]]) -> List[Tuple[str, bytes, bool]]:
    """entries with the regime line dropped from the top-level SKILL.md only."""
    return [(rel, drop_flag(data) if rel == 'SKILL.md' else data, ex) for rel, data, ex in entries]
