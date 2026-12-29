#!/usr/bin/env python3
"""Check the harness tree and build the bootstrap into dist/: the engine directory and the starters
in claude-harness-<version>.zip, a copy named claude-harness.zip, and SHA256SUMS. --check-starters
reports the third-party rows of the starters that are behind upstream."""
import hashlib, json, os, re, shutil, stat, subprocess, sys, tempfile, zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
SKIP = {"__pycache__", ".DS_Store", "Thumbs.db", "README.md"}  # READMEs document the repo, not ~/.claude
NAME_OK = re.compile(r"[a-z0-9-]{1,64}")  # official skill-name charset
HARNESS = "git+github.com/StefanoZaghi1987/ClaudeHarness"
RELEASE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
CHANGELOG_KINDS = ("Engine", "Rows", "Patches", "Agents", "Rules", "Documentation")
FULL_COMMIT = re.compile(r"[0-9a-fA-F]{40}")
ENGINE = Path("skills") / "skills-resync" / "scripts" / "resync.py"
NOTICES = Path("starters") / "THIRD-PARTY-NOTICES.md"
# What the zip holds (§15): the engine installs the rest of the harness from the repository.
BOOTSTRAP = (Path("skills") / "skills-resync", Path("starters"))
USAGE = ("usage: build_release.py [<version>] | --write-notices | --check-tag <tag> | "
         "--check-starters")
# --check-starters: the states of a third-party row that is behind upstream, or whose patch
# rejects there, and those of a row installed as its lock says.
BEHIND = ("update-available", "patch-rejects")
INSTALLED = ("identical", "local-only")


class ReleaseError(Exception):
    """A refusal of the release tooling: main prints error: <text> and returns 1."""


def git_env() -> Dict[str, str]:
    """os.environ without every GIT_* variable: a GIT_DIR of the shell, as a hook exports it, would
    send the git calls of the release tooling to another repository."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(root: Path, *args: str) -> str:
    """A git command run in the repository of root, without any GIT_* variable; its stdout, or a
    ReleaseError with the stderr of git."""
    run = subprocess.run(["git"] + list(args), cwd=str(root), env=git_env(), stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, encoding="utf-8")
    if run.returncode != 0:
        raise ReleaseError("git %s: %s" % (args[0], run.stderr.strip()))
    return run.stdout


def read_rows(path: Path) -> List[List[str]]:
    """The tab-separated fields of every line that is not empty and not a comment; CRLF folded."""
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if not line.strip() or line.startswith("#"):
            continue
        rows.append(line.split("\t"))
    return rows


def starters(root: Path) -> List[Path]:
    """Every directory of starters/ that holds manifest.tsv, sorted by name."""
    base = root / "starters"
    found = []
    if base.is_dir():
        found = sorted((p for p in base.iterdir() if p.is_dir() and (p / "manifest.tsv").is_file()),
                       key=lambda p: p.name)
    if not found:
        raise ReleaseError("no starters/")
    return found


def harness_rows(root: Path) -> Dict[str, Tuple[str, str]]:
    """name -> (path, dest) of everything the repository ships: one row for each directory of
    skills/, each agents/*.md but README.md, and each rules/*.md. A new agent without a starter
    row therefore fails the build."""
    rows: Dict[str, Tuple[str, str]] = {}
    for d in ("skills", "agents", "rules"):
        base = root / d
        if not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if d == "skills":
                if p.is_dir():
                    rows[p.name] = ("skills/" + p.name, "-")
            elif p.is_file() and p.suffix == ".md" and p.name != "README.md":
                rows[p.stem] = (d + "/" + p.name, d + "/" + p.name)
    return rows


def _scratch_env(scratch: Path) -> Dict[str, str]:
    """The environment of the engine run against the scratch target scratch/target: a scratch
    home, config and cache, so the run reads and writes nothing of the person who runs the
    tooling. The four directories are made."""
    home = str(scratch / "home")
    for d in ("home", "config", "cache", "target"):
        (scratch / d).mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_")
           and k not in ("SKILLS_DIR", "INVENTORY", "PATCHES", "XDG_CACHE_HOME", "XDG_CONFIG_HOME")}
    env.update({"CLAUDE_CONFIG_DIR": str(scratch / "config"), "HOME": home,
                "USERPROFILE": home, "LOCALAPPDATA": home,
                "SKILLS_RESYNC_CACHE": str(scratch / "cache")})
    return env


def _engine(root: Path, env: Dict[str, str], *args: str) -> subprocess.CompletedProcess:
    """The engine of this tree, run with args: stdout and stderr are captured, not printed."""
    return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(root / ENGINE)] + list(args),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")


def _first_line(run: subprocess.CompletedProcess, command: str) -> str:
    """The refusal of an engine command that failed: its first stderr line, else its first stdout
    line, else a line with the exit code."""
    lines = run.stderr.splitlines() or run.stdout.splitlines()
    return lines[0] if lines else "%s exited %d with no output" % (command, run.returncode)


def _remove_tree(path: Path) -> None:
    """shutil.rmtree, after the read-only attribute is off every file: git writes the objects of
    a repository read-only, and on Windows rmtree refuses such a file."""
    if os.name == "nt" and path.is_dir():
        for dirpath, _dirnames, filenames in os.walk(str(path)):
            for name in filenames:
                os.chmod(os.path.join(dirpath, name), stat.S_IWRITE)
    shutil.rmtree(str(path))


def _init_ok(root: Path, starter: Path, scratch: Path, label: str) -> None:
    """The engine installs the starter into a scratch target (--init is the whole fleet check:
    exit 0 means every fleet file is valid). Its first stderr line is the refusal text."""
    run = _engine(root, _scratch_env(scratch), "--init", "--target", str(scratch / "target"),
                  "--from", str(starter))
    if run.returncode != 0:
        raise ReleaseError("%s: %s" % (label, _first_line(run, "init")))


def check_starter(root: Path, starter: Path) -> str:
    """The version the starter's harness rows name, after the engine installed it and every row
    matched the repository."""
    label = starter.relative_to(root).as_posix()
    with tempfile.TemporaryDirectory(prefix="starter-check-") as td:
        _init_ok(root, starter, Path(td), label)
    harness: Dict[str, Tuple[str, str]] = {}
    names: List[str] = []
    refs: List[str] = []
    for row in read_rows(starter / "manifest.tsv"):
        name, source, path, dest = row[0], row[1], row[2], row[3]
        names.append(name)
        repo, _, ref = source.rpartition("@")
        if repo == HARNESS:
            harness[name] = (path, dest)
            refs.append(ref)
    expected = harness_rows(root)
    missing = sorted(set(expected) - set(harness))
    not_in_repo = sorted(set(harness) - set(expected))
    wrong = sorted(n for n in set(expected) & set(harness) if expected[n] != harness[n])
    if missing or not_in_repo or wrong:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(missing))
        if not_in_repo:
            parts.append("not in the repository: " + ", ".join(not_in_repo))
        if wrong:
            parts.append("wrong path or dest: " + ", ".join(wrong))
        raise ReleaseError("%s: harness rows: %s" % (label, "; ".join(parts)))
    unique = sorted(set(refs))
    if len(unique) != 1 or RELEASE_TAG.fullmatch(unique[0]) is None:
        raise ReleaseError("%s: harness rows name %s, not one release tag v<x>.<y>.<z>"
                           % (label, " ".join(unique)))
    lock = {row[0]: row for row in read_rows(starter / "lock.tsv")}
    locked = sorted(set(lock) & set(harness))
    if locked:
        # A commit cannot record itself (ADR-011): the harness rows are the build's own output.
        raise ReleaseError("%s: %s: a harness row has a lock line" % (label, locked[0]))
    for name in sorted(set(names) - set(harness)):
        row = lock.get(name)
        if row is None or not row[2].startswith("https://") or FULL_COMMIT.fullmatch(row[3]) is None:
            raise ReleaseError("%s: %s: no lock line with an https URL and a full commit"
                               % (label, name))
    patches = starter / "patches"
    if patches.is_dir():
        for p in sorted(patches.iterdir()):
            if p.is_file() and p.stem not in names:
                raise ReleaseError("%s: patches/%s: no row has this name" % (label, p.name))
    return unique[0]


def check_starters(root: Path) -> str:
    """Every starter checked; they all name one version, which comes back."""
    versions = sorted({check_starter(root, starter) for starter in starters(root)})
    if len(versions) > 1:
        raise ReleaseError("the starters name different versions: " + " ".join(versions))
    return versions[0]


def drift_verdict(status: str, harness: str) -> Tuple[List[str], List[str], Dict[str, int]]:
    """(behind, unchecked, own) from the lines of `--status`: each one is the name of a row, its
    source, its locked commit and its state. behind: the third-party rows that are behind upstream
    or whose patch rejects there, as `<name> (<state>)`. unchecked: the other third-party rows
    that are not identical or local-only, in the same form: the check could not run for them. own:
    state -> number of the rows whose source starts with harness, the rows of this repository:
    they do not count."""
    behind: List[str] = []
    unchecked: List[str] = []
    own: Dict[str, int] = {}
    for line in status.splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        name, state = fields[0], fields[3]
        if fields[1].startswith(harness):
            own[state] = own.get(state, 0) + 1
        elif state in BEHIND:
            behind.append("%s (%s)" % (name, state))
        elif state not in INSTALLED:
            unchecked.append("%s (%s)" % (name, state))
    return behind, unchecked, own


def starter_drift(root: Path, starter: Path) -> Tuple[List[str], List[str], Dict[str, int]]:
    """drift_verdict for one starter after a fresh install: --init into a scratch target, --refresh,
    --plan --install, --apply --install, then --check, whose report goes to the output. It needs
    the network. The exit of --refresh is not read: a row that did not resolve keeps a state that
    the verdict reports."""
    label = starter.relative_to(root).as_posix()
    scratch = Path(tempfile.mkdtemp(prefix="starter-drift-"))
    try:
        env = _scratch_env(scratch)
        target = str(scratch / "target")
        run = _engine(root, env, "--init", "--target", target, "--from", str(starter))
        if run.returncode != 0:
            raise ReleaseError("%s: %s" % (label, _first_line(run, "--init")))
        _engine(root, env, "--refresh", "--target", target)
        run = _engine(root, env, "--plan", "--install", "--format", "json", "--target", target)
        try:
            plan_id = json.loads(run.stdout)["plan_id"]
        except (ValueError, KeyError, TypeError):
            raise ReleaseError("%s: no plan: %s" % (label, _first_line(run, "--plan")))
        run = _engine(root, env, "--apply", "--install", "--plan-id", plan_id, "--target", target)
        if run.returncode != 0:
            raise ReleaseError("%s: the install failed: %s" % (label, _first_line(run, "--apply")))
        sys.stdout.write(_engine(root, env, "--check", "--target", target).stdout)
        run = _engine(root, env, "--status", "--target", target)
        if run.returncode != 0:
            raise ReleaseError("%s: %s" % (label, _first_line(run, "--status")))
        return drift_verdict(run.stdout, HARNESS + "@")
    finally:
        _remove_tree(scratch)


def check_drift(root: Path) -> None:
    """Every starter installed and checked (starter_drift), one line per starter in the output.
    A ReleaseError names the third-party rows that are behind upstream, and those for which the
    check could not run."""
    behind_all: List[str] = []
    unchecked_all: List[str] = []
    for starter in starters(root):
        label = starter.relative_to(root).as_posix()
        behind, unchecked, own = starter_drift(root, starter)
        rows = [row for row in read_rows(starter / "manifest.tsv")
                if row[1].rpartition("@")[0] != HARNESS]
        if not rows:
            line = "%s: no third-party row" % label
        else:
            found = []
            if behind:
                found.append("%d behind upstream" % len(behind))
            if unchecked:
                found.append("%d not checked" % len(unchecked))
            line = "%s: %d third-party rows, %s" % (
                label, len(rows), ", ".join(found) or "all at the newest upstream")
        if own:
            line += "; %d rows of this repository left out (%s)" % (
                sum(own.values()), ", ".join("%d %s" % (n, s) for s, n in sorted(own.items())))
        print(line)
        behind_all += ["%s: %s" % (label, item) for item in behind]
        unchecked_all += ["%s: %s" % (label, item) for item in unchecked]
    if unchecked_all:
        raise ReleaseError("the check could not run for: %s" % ", ".join(unchecked_all))
    if behind_all:
        raise ReleaseError("%d third-party rows need a refresh (behind upstream, or with a patch "
                           "that rejects on it): %s. See CONTRIBUTING.md, Refresh the starters "
                           "before a release." % (len(behind_all), ", ".join(behind_all)))


def check_changelog(root: Path, tag: str) -> None:
    """CHANGELOG.md has a section for tag, each subsection heading of the section is one of the
    six kinds, and the section holds at least one entry."""
    path = root / "CHANGELOG.md"
    lines = path.read_text(encoding="utf-8").split("\n") if path.is_file() else []
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == "## " + tag:
            start = i
            break
    if start is None:
        raise ReleaseError("CHANGELOG.md has no section for %s" % tag)
    entries = 0
    for line in lines[start + 1:]:
        text = line.rstrip()
        if text.startswith("## "):
            break
        if text.startswith("### "):
            heading = text[4:].strip()
            if heading not in CHANGELOG_KINDS:
                raise ReleaseError("CHANGELOG.md: %s: %s is not one of %s"
                                   % (tag, heading, ", ".join(CHANGELOG_KINDS)))
        elif text.startswith("- "):
            entries += 1
    if entries == 0:
        raise ReleaseError("CHANGELOG.md: %s: the section is empty" % tag)


def previous_tag(root: Path, tag: str) -> Optional[str]:
    """The highest tag v<x>.<y>.<z> of root other than tag, in the order of the numbers, or None
    when there is no other one. It never fetches."""
    found = [(tuple(int(p) for p in name[1:].split(".")), name)
             for name in git(root, "tag", "-l").split("\n")
             if RELEASE_TAG.fullmatch(name.strip()) and name.strip() != tag]
    if not found:
        return None
    numbers, previous = max(found)
    if numbers >= tuple(int(p) for p in tag[1:].split(".")):
        raise ReleaseError("%s is not newer than %s" % (tag, previous))
    return previous


def is_root_commit(root: Path) -> bool:
    """HEAD is the only commit of its history. In a shallow clone the last commit shows no parent
    whatever its history is, so there the answer is no."""
    return (git(root, "rev-parse", "--is-shallow-repository").strip() == "false"
            and git(root, "rev-list", "--count", "HEAD").strip() == "1")


def check_clean(root: Path) -> None:
    """No tracked file of root has an uncommitted change. The checks read the files on disk, so a
    tree with a change would pass a tag that does not hold what they checked. Untracked files do
    not count: a tag holds no file that is not committed."""
    changed = sorted(line[3:].strip() for line in
                     git(root, "status", "--porcelain", "--untracked-files=no").splitlines())
    if changed:
        raise ReleaseError("uncommitted changes: " + ", ".join(changed))


def check_tree(root: Path, tag: Optional[str] = None) -> str:
    """Every check of a release on the files of root, in the order of the build: the starters, which
    name the version; the changelog; the notices; each skill. With tag, the starters must name it.
    The version comes back."""
    version = check_starters(root)
    if tag is not None and version != tag:
        raise ReleaseError("the starters name %s, not %s" % (version, tag))
    check_changelog(root, version)
    check_notices(root)
    # Both skills ship as rows, so both are validated, though the zip holds the engine only.
    for s in sorted(p.name for p in (root / "skills").iterdir() if p.is_dir()):
        validate_skill(root, s)
    return version


def check_tag(root: Path, tag: str) -> None:
    """The checks of release CI on the tree of root, which is at HEAD and clean: the form of tag,
    every check of the build, and that HEAD descends from the previous release tag. The first
    release has no previous tag: HEAD is then a root commit (ADR-016). They run before the tag
    exists too (P9): a published tag is never moved, so a failure in release CI would cost a
    version number."""
    if RELEASE_TAG.fullmatch(tag) is None:
        raise ReleaseError("%s is not a release tag of the form v<x>.<y>.<z>" % tag)
    check_clean(root)
    check_tree(root, tag)
    previous = previous_tag(root, tag)
    if previous is None:
        if not is_root_commit(root):
            raise ReleaseError("no earlier release tag: fetch the tags (git fetch --tags)")
        return
    run = subprocess.run(["git", "merge-base", "--is-ancestor", previous, "HEAD"], cwd=str(root),
                         env=git_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    if run.returncode != 0:
        raise ReleaseError("%s does not descend from %s" % (tag, previous))


def third_party(root: Path) -> List[str]:
    """The sorted distinct repository URLs named in the lock of every starter."""
    urls = set()
    for starter in starters(root):
        for row in read_rows(starter / "lock.tsv"):
            urls.add(row[2])
    return sorted(urls)


def patched(root: Path) -> List[str]:
    """The sorted distinct URLs of the lock lines whose row ships a patch in the same starter."""
    urls = set()
    for starter in starters(root):
        patches = starter / "patches"
        names = {p.stem for p in patches.iterdir() if p.is_file()} if patches.is_dir() else set()
        for row in read_rows(starter / "lock.tsv"):
            if row[0] in names:
                urls.add(row[2])
    return sorted(urls)


def _license_file(url: str) -> str:
    """licenses/<owner>--<repo>.txt: the name the last two parts of the URL give."""
    owner, repo = url.rstrip("/").rsplit("/", 2)[-2:]
    return "%s--%s.txt" % (owner, repo)


def render_notices(root: Path) -> str:
    """The full text of the notices: the licenses.tsv table, the boundary of what the repository
    ships, and the license text of every repository with a shipped patch. Deterministic, LF."""
    parts = ["# Third-party notices",
             "",
             "This file is generated from licenses.tsv and the starters: run "
             "`python build_release.py --write-notices` to write it again.",
             "",
             "| Repository | License | Copyright holder |",
             "|---|---|---|"]
    for row in read_rows(root / "licenses.tsv"):
        parts.append("| " + " | ".join(row) + " |")
    parts += ["",
              "The repository ships rows that name these sources, and patches that carry parts of "
              "their text. One upstream file ships complete: `code-reviewer.md` of "
              "`obra/superpowers`, inside `starters/author/patches/subagent-driven-development.patch`.",
              "",
              "The repository ships no copy of a vendored skill or of `references/`. When such a "
              "copy ships, its license text and its notices must ship with it.",
              "",
              "## License texts"]
    for url in patched(root):
        text = (root / "licenses" / _license_file(url)).read_text(encoding="utf-8")
        text = text.replace("\r\n", "\n")
        if not text.endswith("\n"):
            text += "\n"
        parts += ["", "### " + url, "", "```\n" + text + "```"]
    return "\n".join(parts) + "\n"


def check_notices(root: Path) -> None:
    """licenses.tsv has three columns per line, an entry for every URL the locks name and a text
    file for every URL with a shipped patch, and the notices file is the one render_notices writes."""
    path = root / "licenses.tsv"
    table: Dict[str, Tuple[str, str]] = {}
    if path.is_file():
        for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
            if line.endswith("\r"):
                line = line[:-1]
            if not line.strip() or line.startswith("#"):
                continue
            row = line.split("\t")
            if len(row) != 3:
                raise ReleaseError("licenses.tsv: line %d: three columns are needed" % n)
            table[row[0]] = (row[1], row[2])
    for url in third_party(root):
        if url not in table:
            raise ReleaseError("licenses.tsv: no entry for %s" % url)
    for url in patched(root):
        if not (root / "licenses" / _license_file(url)).is_file():
            raise ReleaseError("licenses/%s is missing: a patch of %s ships"
                               % (_license_file(url), url))
    generated = root / NOTICES
    if not generated.is_file() or generated.read_text(encoding="utf-8").replace("\r\n", "\n") \
            != render_notices(root):
        raise ReleaseError("%s is not current: run python build_release.py --write-notices"
                           % NOTICES.as_posix())


def write_notices(root: Path) -> None:
    """render_notices(root) written to starters/THIRD-PARTY-NOTICES.md with LF line ends."""
    (root / NOTICES).write_bytes(render_notices(root).encode("utf-8"))


def validate_skill(root: Path, name: str) -> None:
    src = root / "skills" / name
    if not (src / "SKILL.md").is_file():
        raise ReleaseError(f"skills/{name} has no SKILL.md")
    lines = (src / "SKILL.md").read_text(encoding="utf-8").splitlines()[:8]
    fm = lambda key: next((l.split(":", 1)[1].strip().strip('"\'')
                           for l in lines if l.startswith(key + ":")), "")
    if fm("name") != name:
        raise ReleaseError(f"skills/{name}: frontmatter name is {fm('name')!r}, expected {name!r}")
    if not NAME_OK.fullmatch(name) or "claude" in name or "anthropic" in name:
        raise ReleaseError(f"skills/{name}: name must be [a-z0-9-]{{1,64}} without 'claude'/'anthropic'")
    if not fm("description"):
        raise ReleaseError(f"skills/{name}: frontmatter has no description")
    if not fm("compatibility"):
        raise ReleaseError(f"skills/{name}: frontmatter has no compatibility (Claude Code-only declaration)")

def build_zip(root: Path, version: str, dist: Path) -> List[Path]:
    """The bootstrap zip claude-harness-<version>.zip in dist, a copy of it named
    claude-harness.zip, and SHA256SUMS (one `<sha256>  <file name>` line per zip, LF, for
    sha256sum -c); the three paths come back. The entries are every file of BOOTSTRAP minus SKIP,
    sorted by repository path, and nothing else."""
    files = []
    for d in BOOTSTRAP:
        if not (root / d).is_dir():
            raise ReleaseError("missing %s/" % d.as_posix())
        files += [(p.relative_to(root).as_posix(), p) for p in (root / d).rglob("*")
                  if p.is_file() and not SKIP.intersection(p.parts)]
    files.sort()
    dist.mkdir(parents=True, exist_ok=True)
    versioned = dist / f"claude-harness-{version}.zip"
    with zipfile.ZipFile(versioned, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, p in files:
            z.write(p, rel)
    plain = dist / "claude-harness.zip"
    shutil.copyfile(versioned, plain)
    sums = dist / "SHA256SUMS"
    sums.write_bytes("".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), p.name)
                             for p in (versioned, plain)).encode("ascii"))
    return [versioned, plain, sums]

def main(argv: List[str]) -> int:
    try:
        if argv == ["--write-notices"]:
            write_notices(ROOT)
            print("wrote %s" % NOTICES.as_posix())
            return 0
        if argv[:1] == ["--check-tag"]:
            if len(argv) != 2:
                raise ReleaseError(USAGE)
            check_tag(ROOT, argv[1])
            return 0
        if argv == ["--check-starters"]:
            check_drift(ROOT)
            return 0
        # A version never starts with -, and nothing follows it: an unknown option is not a name.
        if len(argv) > 1 or (argv and argv[0].startswith("-")):
            raise ReleaseError(USAGE)
        version = argv[0] if argv else "dev"
        check_tree(ROOT)
        for out in build_zip(ROOT, version, ROOT / "dist"):
            print(f"built {out.as_posix()}")
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
