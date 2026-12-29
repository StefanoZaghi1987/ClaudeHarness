"""The world of an install test: a temporary directory whose path holds a space and a non-ASCII
letter, a local harness repository tagged like a release, the bootstrap built from the repository
and unpacked, and the launchers of the engine started as a user starts them."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from subprocess import CompletedProcess
from typing import Dict, List, Optional, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build_release

ROOT = Path(__file__).resolve().parents[1]
# What cmd.exe and the Python launchers need to start, and what Windows needs to place its caches;
# nothing else of the session is kept. Without SystemDrive and ProgramData, the unit tests leave a
# cache under %SystemDrive%/ in the root of the repository.
SYSTEM_VARIABLES = ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "SystemDrive",
                    "ProgramData")
# The identity and the settings a commit in a scratch repository needs, on the command line as in
# commit_files of resync_selftest.py: the global configuration of who runs the tests never applies.
GIT_OPTIONS = ("-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
               "-c", "core.autocrlf=false", "-c", "maintenance.auto=false", "-c", "gc.auto=0")


class World:
    """A temporary directory with a space and a non-ASCII letter in its path, stored as
    os.path.realpath(): the engine prints canonical_path(root), on macOS a temporary /var/… is
    /private/var/…, and a Windows TEMP can hold an 8.3 name."""

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="installs-"))
        self.path = Path(os.path.realpath(str(self.tmp))) / "install Nicolò"
        self.path.mkdir()
        for name in ("home", "tmp"):
            (self.path / name).mkdir()

    def slash(self, path) -> str:
        """The path with / as the separator: the form in which a test compares a path with the
        engine's output."""
        return str(path).replace(os.sep, "/")

    def env(self) -> Dict[str, str]:
        """The environment of the Global Constraints inside the world: PATH kept; the home, the
        user target, the cache and the temp root inside it; and no SKILLS_DIR, INVENTORY, PATCHES,
        XDG_* nor GIT_* variable."""
        home = str(self.path / "home")
        tmp = str(self.path / "tmp")
        e = {k: os.environ[k] for k in SYSTEM_VARIABLES if k in os.environ}
        e.update({"CLAUDE_CONFIG_DIR": str(self.path / "config"),
                  "HOME": home, "USERPROFILE": home, "LOCALAPPDATA": home,
                  "SKILLS_RESYNC_CACHE": str(self.path / "cache"),
                  "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp})
        return e

    def close(self) -> None:
        remove_tree(self.tmp)


def remove_tree(path: Path) -> None:
    """shutil.rmtree, after the read-only attribute is off every file: git writes the objects of a
    repository read-only, and on Windows rmtree refuses such a file."""
    if os.name == "nt" and path.is_dir():
        for dirpath, _dirnames, filenames in os.walk(str(path)):
            for name in filenames:
                os.chmod(os.path.join(dirpath, name), stat.S_IWRITE)
    shutil.rmtree(str(path))


def git(world: World, cwd: Path, *args: str) -> str:
    """A git call in cwd with the environment of the world and the options of a scratch repository
    (GIT_OPTIONS, and a core.hooksPath that holds no hook); its stdout without the ends, or an
    AssertionError with the output."""
    no_hooks = "-c", "core.hooksPath=" + world.slash(world.path / "no-hooks")
    command = ["git"] + list(GIT_OPTIONS) + list(no_hooks) + list(args)
    r = subprocess.run(command, cwd=str(cwd), env=world.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise AssertionError("git %s failed in %s:\n%s%s" % (args[0], cwd, r.stdout, r.stderr))
    return r.stdout.strip()


def harness_repo(world: World, version: str) -> Path:
    """A git repository with the working copies of .gitattributes, agents/, rules/ and skills/ of
    this repository (the tracked files), one commit on master and the tag <version>. The root
    .gitattributes is in place before git add: it keeps the blob of resync.cmd LF as it is on
    GitHub; without it a Windows checkout commits the CRLF file, and the test installs a file that
    no user gets."""
    repo = world.path / "harness"
    repo.mkdir()
    parts = (".gitattributes", "agents", "rules", "skills")
    tracked = git(world, ROOT, "ls-files", "-z", "--", *parts)
    for rel in tracked.split("\0"):
        if rel:
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(ROOT / rel), str(target))
    git(world, repo, "init", "-q", "-b", "master")
    git(world, repo, "add", "-A")
    git(world, repo, "commit", "-qm", "ClaudeHarness %s" % version)
    git(world, repo, "tag", version)
    return repo


def starter_version() -> str:
    """The one release tag the harness rows of the harness starter name."""
    prefix = build_release.HARNESS + "@"
    refs = {row[1].rpartition("@")[2] for row in build_release.read_rows(ROOT / "starters" / "harness" / "manifest.tsv")
            if row[1].startswith(prefix)}
    if len(refs) != 1:
        raise AssertionError("the harness starter names %s, not one tag" % " ".join(sorted(refs)))
    return refs.pop()


def bootstrap(world: World, repo: Path) -> Path:
    """The zip built from the repository, unpacked under the world. In both starters of the unpacked
    folder the harness repository is the local one: the only difference from what a user has."""
    versioned, _plain, _sums = build_release.build_zip(ROOT, starter_version(), world.path / "dist")
    folder = world.path / "bootstrap"
    with zipfile.ZipFile(str(versioned)) as z:
        z.extractall(str(folder))
    local = "git+" + world.slash(repo) + "@"
    for starter in build_release.starters(folder):
        path = starter / "manifest.tsv"
        path.write_bytes(path.read_text(encoding="utf-8").replace(build_release.HARNESS + "@", local).encode("utf-8"))
    return folder


def run(world: World, scripts: Path, *argv: str, cwd: Optional[str] = None) -> CompletedProcess:
    """The launcher in scripts, as a user starts it: sh resync.sh, or on Windows one string through
    cmd /s /c. With an argument list, cmd /c removes the first and the last quote when more than
    one argument holds a space, and every path of the world holds one. The output is UTF-8."""
    launcher = world.slash(scripts) + "/resync." + ("cmd" if os.name == "nt" else "sh")
    command: Union[str, List[str]]
    if os.name == "nt":
        command = 'cmd /s /c "%s"' % subprocess.list2cmdline([launcher] + list(argv))
    else:
        command = ["sh", launcher] + list(argv)
    return subprocess.run(command, cwd=cwd, env=world.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace")


def run_installed(world: World, root, *argv: str, cwd: Optional[str] = None) -> CompletedProcess:
    """run() with the engine installed in root: <root>/skills/skills-resync/scripts."""
    return run(world, Path(root) / "skills" / "skills-resync" / "scripts", *argv, cwd=cwd)


def plan(world: World, scripts: Path, *argv: str) -> dict:
    """The JSON plan of --plan with the given arguments."""
    r = run(world, scripts, "--plan", "--format", "json", *argv)
    if r.returncode != 0:
        raise AssertionError("--plan exited %d:\n%s%s" % (r.returncode, r.stdout, r.stderr))
    return json.loads(r.stdout)


def apply(world: World, scripts: Path, plan: dict, *argv: str) -> CompletedProcess:
    """--apply with the id and the mode of that plan."""
    return run(world, scripts, "--apply", "--plan-id", plan["plan_id"],
               *(["--install"] if plan["mode"] == "install" else []), *argv)


def tag_commit(world: World, repo: Path, version: str) -> str:
    """The full SHA of the commit the tag names."""
    return git(world, repo, "rev-parse", version + "^{commit}")


# What next_release adds to the agent: the line a test looks for beside the edit a project made.
RELEASE_LINE = "A line that release %s added to the agent."


def next_release(world: World, repo: Path, version: str) -> None:
    """A second commit of the harness repository, tagged <version>: one line at the end of
    agents/architect.md and one comment line at the end of skills/skills-resync/scripts/resync.py,
    so the architect row and the engine's own row have an update and no other row has. Each file
    keeps its line ends: a Windows checkout can give the agent CRLF."""
    agent = repo / "agents" / "architect.md"
    engine = repo / "skills" / "skills-resync" / "scripts" / "resync.py"
    for path, line in ((agent, RELEASE_LINE % version), (engine, "# release %s" % version)):
        data = path.read_bytes()
        path.write_bytes(data + line.encode("utf-8") + (b"\r\n" if b"\r\n" in data else b"\n"))
    git(world, repo, "add", "-A")
    git(world, repo, "commit", "-qm", "ClaudeHarness %s" % version)
    git(world, repo, "tag", version)


def set_ref(root, version: str) -> None:
    """The ref of every git row of <root>/fleet/manifest.tsv becomes @<version>: in a manifest
    from the harness starter these are its harness rows, and this is the line a user edits to see
    a new release."""
    path = Path(root) / "fleet" / "manifest.tsv"
    lines = []
    for line in path.read_bytes().decode("utf-8").split("\n"):
        fields = line.split("\t")
        if len(fields) > 1 and fields[1].startswith("git+") and "@" in fields[1]:
            fields[1] = fields[1].rpartition("@")[0] + "@" + version
            line = "\t".join(fields)
        lines.append(line)
    path.write_bytes("\n".join(lines).encode("utf-8"))
