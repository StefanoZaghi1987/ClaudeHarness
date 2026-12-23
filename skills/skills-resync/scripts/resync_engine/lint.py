"""The lint of the installed files and the shadowing report."""
import os
import re
from typing import List, Optional, Tuple

from .base import fs, slash
from .tree import regime_flag
from .target import Fleet, Target


# --- lint and the shadowing report (§11) -----------------------------------------------------------
class Linter:
    """§11: the sweep of the skills a session loads. The first root is scanned; a name is resolved
    against the union of all roots, the later root winning on a shared name, so for a project
    target the list is [project skills, user skills]."""

    def __init__(self, skills_roots: List[str]):
        self.roots = [slash(r) for r in skills_roots]
        self.root = self.roots[0]

    def _skill_md(self, name: str) -> Optional[str]:
        """The SKILL.md a session reads for name: the last root that holds one (§11: the user copy
        wins), None when no root holds the name."""
        for r in reversed(self.roots):
            p = r + '/' + name + '/SKILL.md'
            if os.path.isfile(fs(p)):
                return p
        return None

    def is_skill(self, name: str) -> bool:
        return self._skill_md(name) is not None

    def slash_only(self, name: str) -> bool:
        # One rule with the regime test: regime_flag reads the frontmatter only (D3).
        p = self._skill_md(name)
        if p is None:
            return False
        try:
            with open(fs(p), 'rb') as fh:
                return regime_flag(fh.read())
        except OSError:
            return False

    def run(self) -> List[Tuple[str, str, str, str]]:
        """(name, file:line, class, detail) of every finding in the first root: a path that does
        not resolve (PATH, UPATH) and an instruction that cannot run (INSTR, COND)."""
        findings: List[Tuple[str, str, str, str]] = []
        root = self.root
        MD_LINK = re.compile(r'\]\(([^)\s]+)\)')
        CODE_PATH = re.compile(r'`([^`\n]+?\.md)`')
        DISPATCH = [
            re.compile(r'call the skill tool with ["\'`]([A-Za-z][\w-]*)["\'`]', re.I),
            re.compile(r'\binvoke [`"]([A-Za-z][\w-]*)[`"]', re.I),
            re.compile(r'\bwith (?:the )?`([A-Za-z][\w-]*)` skill\b', re.I),
            re.compile(r'\b(?:use|run|execute) (?:the )?`([A-Za-z][\w-]*)` skill\b', re.I),
            # the build-mcp-server hand-off form, bold optional: load the **`build-mcp-app`** skill
            re.compile(r'\bload (?:the )?\**`([A-Za-z][\w-]*)`\** skill\b', re.I),
        ]
        INTRA_DIRS = ('references', 'scripts', 'assets', 'agents')
        PLACEHOLDER = re.compile(r'[<>{}\[\]*?]')

        def path_class(dirpath, t):
            """None = resolves, or no intra-tree intent to verify. PATH/UPATH = a finding."""
            if not t or '://' in t or t.startswith(('http', 'mailto:', '/', '~')):
                return None
            if PLACEHOLDER.search(t) or ' ' in t:
                return None
            if t.startswith('skills/'):
                return None if os.path.exists(fs(os.path.normpath(os.path.join(root, t)))) else 'UPATH'
            seg1 = t.split('/', 1)[0]
            if t.startswith(('./', '../')) or seg1 in INTRA_DIRS:
                base = dirpath
            elif '/' in t and os.path.isdir(fs(os.path.join(root, seg1))):
                base = root    # sibling-skill path, skills-root-relative (the build-mcp-* unit's form)
            else:
                return None
            return 'PATH' if not os.path.exists(fs(os.path.normpath(os.path.join(base, t)))) else None

        names = sorted(d for d in os.listdir(fs(root))
                       if os.path.isfile(fs(os.path.join(root, d, 'SKILL.md'))))
        for name in names:
            if name == 'skills-resync':
                continue    # its body quotes the instruction forms this sweep matches - taxonomy, not fleet
            base = os.path.join(root, name)
            for dirpath, dirnames, filenames in os.walk(fs(base)):
                dirnames.sort()
                for fn in sorted(filenames):
                    if not fn.endswith('.md'):
                        continue
                    path = os.path.join(dirpath, fn)
                    rel = os.path.relpath(path, fs(base)).replace(os.sep, '/')
                    try:
                        with open(fs(path), encoding='utf-8', errors='replace') as fh:
                            lines = fh.read().splitlines()
                    except OSError:
                        continue
                    for i, line in enumerate(lines, 1):
                        where = '%s:%d' % (rel, i)
                        targets = [m.group(1).split('#')[0] for m in MD_LINK.finditer(line)]
                        targets += [m.group(1) for m in CODE_PATH.finditer(line)]
                        for t in targets:
                            cls = path_class(dirpath, t)
                            if cls:
                                findings.append((name, where, cls, t))
                        hits = []
                        for rx in DISPATCH:
                            hits += rx.findall(line)
                        for t in sorted(set(hits)):
                            if t == name or not re.fullmatch(r'[a-z][a-z0-9-]*', t):
                                continue
                            if 'available' in line.lower():
                                # a guarded dispatch is still dead when the target is missing or
                                # unreachable - carry the verdict, not just the guard
                                why = ('non-vendored' if not self.is_skill(t)
                                       else 'unreachable (slash-only)' if self.slash_only(t) else 'reachable')
                                findings.append((name, where, 'COND', 'guarded, %s: %s' % (why, t)))
                            elif not self.is_skill(t):
                                findings.append((name, where, 'INSTR', 'non-vendored: ' + t))
                            elif self.slash_only(t):
                                findings.append((name, where, 'INSTR', 'unreachable (slash-only): ' + t))
        return findings


def shadow_report(t: Target, fleet: Fleet, user: Optional[Tuple[Target, Fleet]]) -> List[str]:
    """§11: the shadowing report of a project target whose user target is a target: every dest
    both manifests hold (P11), with both locked commits and the copy a session loads, by kind."""
    if t.kind != 'project' or user is None:
        return []
    ufleet = user[1]

    def commit7(f: Fleet, dest: str) -> str:
        row = next((r for r in f.rows if r.dest.lower() == dest.lower()), None)
        lock = f.lock.get(row.name) if row is not None else None
        return lock.commit[:7] if lock is not None and lock.commit != '-' else '-'

    lines = []
    for row in sorted(fleet.rows, key=lambda r: r.dest.lower()):
        if not any(r.dest.lower() == row.dest.lower() for r in ufleet.rows):
            continue
        loads = {'skills': 'user copy loads', 'agents': 'project copy loads'}.get(
            row.dest.split('/', 1)[0].lower(), 'both-load')
        lines.append('shadow: %s project %s user %s - %s'
                     % (row.dest, commit7(fleet, row.dest), commit7(ufleet, row.dest), loads))
    return lines
