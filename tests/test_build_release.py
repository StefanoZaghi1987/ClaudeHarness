"""The unit tests of build_release.py: the harness starter, the third-party notices, the refusals
around the build, the bootstrap zip, the checks of a release tag, and the verdict of
--check-starters."""
import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_release
from installs import starter_version

ROOT = Path(__file__).resolve().parents[1]
VERSION = starter_version()
SOURCE = build_release.HARNESS + "@" + VERSION
# The release after VERSION: the second tag a test needs, as the tag another starter names.
_major, _minor, _patch = (int(part) for part in VERSION[1:].split("."))
NEXT = "v%d.%d.0" % (_major, _minor + 1)
NAMES = {"architect", "code-reviewer", "effort-escalation", "implementation-plan-reviewer",
         "model-config-sync", "skills-resync", "spec-reviewer"}
VERSION_RE = r"^v[0-9]+\.[0-9]+\.[0-9]+$"
# The rows of the author's starter that declare a regime (the ledger of RULINGS.md).
SLASH = {"adversarial-code-review", "brainstorming", "build-mcp-app", "build-mcp-server",
         "build-mcpb", "claude-automation-recommender", "context-engineering",
         "dispatching-parallel-agents", "doubt-driven-development", "idea-refine", "skill-creator",
         "systematic-debugging", "writing-for-agents", "writing-prds"}
# What the engine directory held before the starters: no path under it keeps these names.
USER_DATA = ("inventory.tsv", "patches", "RULINGS.md")
# The URLs the author's lock names. show-me ships no patch, so its repository has no license text.
THIRD = {
    "https://github.com/RisorseArtificiali/skills",
    "https://github.com/addyosmani/agent-skills",
    "https://github.com/anthropics/claude-plugins-official",
    "https://github.com/humanlayer/skills",
    "https://github.com/mattpocock/skills",
    "https://github.com/obra/superpowers",
}
PATCHED = THIRD - {"https://github.com/humanlayer/skills"}


def tree(tmp: Path) -> Path:
    """The parts of the repository that build_release reads, copied under tmp. A copy whose
    CHANGELOG.md holds no section for VERSION gets a minimal one."""
    for name in ("agents", "rules", "skills", "starters",
                 "licenses.tsv", "licenses", "CHANGELOG.md"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, tmp / name)
        elif src.is_file():
            shutil.copy2(src, tmp / name)
    lines = (tmp / "CHANGELOG.md").read_text(encoding="utf-8").split("\n")
    if not any(l.rstrip() == "## " + VERSION for l in lines):
        # The changelog keeps the newest section first, so the new one goes in front.
        i = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
        lines[i:i] = ["## %s" % VERSION, "", "### Engine", "",
                      "- one entry, so the section is not empty.", ""]
        (tmp / "CHANGELOG.md").write_text("\n".join(lines), encoding="utf-8")
    return tmp


def git_run(root: Path, *args: str) -> subprocess.CompletedProcess:
    """A git command run in the scratch repository, without any GIT_* variable of the environment
    (a hook can export GIT_DIR); the test fails when it does not succeed. Automatic maintenance is off:
    a commit starts it in the background, and it can write while the scratch directory is removed."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0"] + list(args), cwd=str(root),
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
    assert out.returncode == 0, "git %s failed in %s:\n%s" % (" ".join(args), root, out.stderr)
    return out


def commit_all(root: Path, message: str) -> None:
    """Every change of the scratch repository in one commit. The identity is on the command line, and
    signing and hooks are off, as the engine's fixtures do."""
    git_run(root, "add", "-A")
    git_run(root, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=" + str(root / "no-hooks"), "commit", "-q", "--allow-empty", "-m", message)


def git_repo(tmp: Path, tags=("v1.7.0", "v1.10.0")) -> Path:
    """tree(tmp) as a git repository of three commits: the first two carry the tags of `tags`, in
    order, and the third is HEAD."""
    tree(tmp)
    (tmp / "no-hooks").mkdir()
    git_run(tmp, "init", "-q", "-b", "main")
    for i, message in enumerate(("v1.7.0", "v1.10.0", "the next release")):
        commit_all(tmp, message)
        if i < len(tags):
            git_run(tmp, "tag", tags[i])
    return tmp


def drop_description(root: Path) -> None:
    """The SKILL.md of model-config-sync without its description."""
    path = root / "skills" / "model-config-sync" / "SKILL.md"
    lines = path.read_text(encoding="utf-8").split("\n")
    path.write_text("\n".join(l for l in lines if not l.startswith("description:")), encoding="utf-8")


class TestCheckStarter(unittest.TestCase):
    def refusal(self, root: Path) -> str:
        """The text check_starter refuses the copied starter with."""
        with self.assertRaises(build_release.ReleaseError) as ctx:
            build_release.check_starter(root, root / "starters" / "harness")
        return str(ctx.exception)

    def append(self, path: Path, line: str) -> int:
        """A line added at the end of a fleet file; its 1-based number comes back."""
        text = path.read_text(encoding="utf-8")
        path.write_text(text + line + "\n", encoding="utf-8")
        return text.count("\n") + 1

    def replace_one(self, root: Path, old: str, new: str) -> None:
        """The first occurrence of a manifest row replaced."""
        path = root / "starters" / "harness" / "manifest.tsv"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_harness_starter(self):
        version = build_release.check_starter(ROOT, ROOT / "starters" / "harness")
        self.assertRegex(version, VERSION_RE)
        rows = build_release.read_rows(ROOT / "starters" / "harness" / "manifest.tsv")
        self.assertEqual({row[0] for row in rows}, NAMES)
        self.assertEqual(build_release.read_rows(ROOT / "starters" / "harness" / "lock.tsv"), [])

    def test_check_starter_refusals(self):
        third = "third\tgit+https://example.com/acme/third@v1.0.0\tskills/third\t-"
        sha = "1" * 40
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            n = self.append(root / "starters" / "harness" / "manifest.tsv", "only\tthree\tfields")
            text = self.refusal(root)
            self.assertTrue(text.startswith("starters/harness: resync: "), text)
            self.assertTrue(text.endswith(": line %d: a manifest line holds 4 or 5 "
                                         "tab-separated columns" % n), text)
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "harness" / "manifest.tsv"
            lines = path.read_text(encoding="utf-8").split("\n")
            self.assertTrue(any(l.startswith("spec-reviewer\t") for l in lines))
            path.write_text("\n".join(l for l in lines if not l.startswith("spec-reviewer\t")),
                            encoding="utf-8")
            self.assertEqual(self.refusal(root),
                             "starters/harness: harness rows: missing spec-reviewer")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            (root / "agents" / "x.md").write_text("# a new agent\n", encoding="utf-8")
            self.assertEqual(self.refusal(root), "starters/harness: harness rows: missing x")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.replace_one(root, "\tagents/architect.md\t", "\tagents/spec-reviewer.md\t")
            self.assertEqual(self.refusal(root),
                             "starters/harness: harness rows: wrong path or dest: architect")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.append(root / "starters" / "harness" / "manifest.tsv",
                        "ghost\t%s\tskills/ghost\t-" % SOURCE)
            self.assertEqual(self.refusal(root),
                             "starters/harness: harness rows: not in the repository: ghost")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.replace_one(root, SOURCE, SOURCE.replace(VERSION, "v9.9.9"))
            self.assertEqual(self.refusal(root),
                             "starters/harness: harness rows name %s, not one release tag "
                             "v<x>.<y>.<z>" % " ".join(sorted((VERSION, "v9.9.9"))))
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "harness" / "manifest.tsv"
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(SOURCE, SOURCE.replace(VERSION, "master")),
                            encoding="utf-8")
            self.assertEqual(self.refusal(root), "starters/harness: harness rows name master, "
                                                "not one release tag v<x>.<y>.<z>")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.append(root / "starters" / "harness" / "lock.tsv",
                        "architect\tagents/architect.md\t-\t-\t-\t-")
            self.assertEqual(self.refusal(root),
                             "starters/harness: architect: a harness row has a lock line")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.append(root / "starters" / "harness" / "manifest.tsv", third)
            self.assertEqual(self.refusal(root),
                             "starters/harness: third: no lock line with an https URL and a full commit")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.append(root / "starters" / "harness" / "manifest.tsv", third)
            self.append(root / "starters" / "harness" / "lock.tsv",
                        "third\tskills/third\t-\t%s\t-\t-" % sha)
            self.assertEqual(self.refusal(root),
                             "starters/harness: third: no lock line with an https URL and a full commit")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            self.append(root / "starters" / "harness" / "manifest.tsv", third)
            self.append(root / "starters" / "harness" / "lock.tsv",
                        "third\tskills/third\thttps://example.com/acme/third\t-\t-\t-")
            self.assertEqual(self.refusal(root),
                             "starters/harness: third: no lock line with an https URL and a full commit")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            patches = root / "starters" / "harness" / "patches"
            patches.mkdir()
            (patches / "none.patch").write_text("", encoding="utf-8")
            self.assertEqual(self.refusal(root),
                             "starters/harness: patches/none.patch: no row has this name")

    def test_check_starter_ignores_the_environment(self):
        keep = dict(os.environ)
        config = Path(tempfile.mkdtemp(prefix="t1-user-config-"))
        self.addCleanup(shutil.rmtree, config, True)
        try:
            os.environ["SKILLS_DIR"] = str(ROOT / "skills")
            os.environ["INVENTORY"] = "inventory.tsv"
            os.environ["PATCHES"] = "patches"
            os.environ["CLAUDE_CONFIG_DIR"] = str(config)
            os.environ["GIT_TRACE"] = str(config / "git-trace")  # git writes it when it gets the variable
            version = build_release.check_starter(ROOT, ROOT / "starters" / "harness")
        finally:
            os.environ.clear()
            os.environ.update(keep)
        self.assertRegex(version, VERSION_RE)
        self.assertEqual(list(config.iterdir()), [])


class TestAuthorStarter(unittest.TestCase):
    def test_author_starter(self):
        version = build_release.check_starters(ROOT)
        self.assertRegex(version, VERSION_RE)
        starter = ROOT / "starters" / "author"
        rows = build_release.read_rows(starter / "manifest.tsv")
        third = {row[0] for row in rows} - NAMES
        self.assertEqual(len(rows), 52)
        self.assertEqual(len(third), 45)
        self.assertEqual({row[0] for row in build_release.read_rows(starter / "lock.tsv")}, third)
        self.assertEqual(len(list((starter / "patches").iterdir())), 14)
        declared = {row[0]: row[4] for row in rows if len(row) == 5}
        self.assertEqual(declared, {name: "slash" for name in SLASH})
        engine = ROOT / "skills" / "skills-resync"
        left = [p.relative_to(ROOT).as_posix() for p in engine.rglob("*") if p.name in USER_DATA]
        self.assertEqual(left, [])

    def test_the_starters_name_one_version(self):
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "harness" / "manifest.tsv"
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(SOURCE, SOURCE.replace(VERSION, NEXT)), encoding="utf-8")
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.check_starters(root)
            self.assertEqual(str(ctx.exception), "the starters name different versions: %s"
                             % " ".join(sorted((VERSION, NEXT))))


class TestDrift(unittest.TestCase):
    """--check-starters without the network: the verdict of the lines of --status, the lines
    check_drift prints, its two refusals, and the tree it leaves behind."""

    def test_drift_verdict(self):
        harness = build_release.HARNESS + "@"
        status = "\n".join((
            "target: C:/scratch/t (folder)",
            "architect\t%s\t-\tupstream-missing" % harness,
            "skills-resync\t%s\t-\tidentical" % harness,
            "references\tagent-skills@addy-agent-skills\t702dac3\tidentical",
            "a\tagent-skills@addy-agent-skills\t702dac3\tlocal-only",
            "b\tagent-skills@addy-agent-skills\t702dac3\tupdate-available",
            "c\tsuperpowers@obra-superpowers\t22f0b46\tpatch-rejects",
            "d\tgit+github.com/o/r@main\t-\trefresh-needed",
            "e\tagent-skills@addy-agent-skills\t-\tmissing",
        ))
        self.assertEqual(build_release.drift_verdict(status, harness),
                         (["b (update-available)", "c (patch-rejects)"],
                          ["d (refresh-needed)", "e (missing)"],
                          {"upstream-missing": 1, "identical": 1}))

    def check(self, verdicts):
        """check_drift on the starters of the repository, starter_drift replaced by verdicts
        (starter name -> its verdict): its output lines, then the text it refuses with."""
        out = io.StringIO()
        with mock.patch.object(build_release, "starter_drift",
                               side_effect=lambda root, starter: verdicts[starter.name]), \
                contextlib.redirect_stdout(out):
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.check_drift(ROOT)
        return out.getvalue().splitlines(), str(ctx.exception)

    def test_check_drift_names_the_rows_behind(self):
        lines, error = self.check({"harness": ([], [], {"identical": 7}),
                                   "author": (["b (update-available)", "c (patch-rejects)"], [], {})})
        self.assertEqual(lines, ["starters/author: 45 third-party rows, 2 behind upstream",
                                 "starters/harness: no third-party row; 7 rows of this repository "
                                 "left out (7 identical)"])
        self.assertEqual(error, "2 third-party rows need a refresh (behind upstream, or with a patch "
                         "that rejects on it): starters/author: b (update-available), "
                         "starters/author: c (patch-rejects). See CONTRIBUTING.md, Refresh the "
                         "starters before a release.")

    def test_check_drift_refuses_a_row_it_could_not_check(self):
        lines, error = self.check({"harness": ([], [], {}),
                                   "author": ([], ["d (refresh-needed)"], {"upstream-missing": 7})})
        self.assertEqual(lines, ["starters/author: 45 third-party rows, 1 not checked; 7 rows of "
                                 "this repository left out (7 upstream-missing)",
                                 "starters/harness: no third-party row"])
        self.assertEqual(error, "the check could not run for: starters/author: d (refresh-needed)")

    def test_check_starters_runs_the_drift_check(self):
        with mock.patch.object(build_release, "check_drift") as check:
            self.assertEqual(build_release.main(["--check-starters"]), 0)
        check.assert_called_once_with(ROOT)

    def test_remove_tree_takes_a_read_only_file(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "objects"
            folder.mkdir()
            file = folder / "pack.pack"
            file.write_bytes(b"x")
            file.chmod(0o444)
            build_release._remove_tree(Path(td))
        self.assertFalse(os.path.exists(td))


class TestNotices(unittest.TestCase):
    def test_notices_are_current(self):
        build_release.check_notices(ROOT)
        self.assertEqual(set(build_release.third_party(ROOT)), THIRD)
        self.assertNotIn(build_release.HARNESS, build_release.third_party(ROOT))
        self.assertNotIn("https://github.com/StefanoZaghi1987/ClaudeHarness",
                         build_release.third_party(ROOT))
        self.assertEqual(set(build_release.patched(ROOT)), PATCHED)
        notices = (ROOT / "starters" / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
        for url in sorted(PATCHED):
            owner, repo = url.rstrip("/").rsplit("/", 2)[-2:]
            self.assertIn("### " + url, notices)
            text = (ROOT / "licenses" / ("%s--%s.txt" % (owner, repo))).read_text(encoding="utf-8")
            self.assertIn(text.replace("\r\n", "\n"), notices.replace("\r\n", "\n"))

    def test_the_boundary_names_each_complete_file(self):
        complete = []
        for starter in sorted((ROOT / "starters").iterdir()):
            for p in sorted((starter / "patches").glob("*.patch")):
                path = None
                for line in p.read_text(encoding="utf-8").split("\n"):
                    if line.startswith("+++ "):
                        path = line[4:].strip()
                        if path.startswith("b/"):
                            path = path[2:]
                    elif line.startswith("@@ -0,0 ") and path:
                        complete.append(path)
        self.assertEqual(sorted(complete), ["code-reviewer.md"])
        boundary = (ROOT / "starters" / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
        boundary = boundary.split("## License texts")[0]
        self.assertIn("code-reviewer.md", boundary)
        self.assertIn("starters/author/patches/subagent-driven-development.patch", boundary)

    def test_notices_refusals(self):
        def refusal(root: Path) -> str:
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.check_notices(root)
            return str(ctx.exception)

        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "licenses.tsv"
            lines = path.read_text(encoding="utf-8").split("\n")
            path.write_text("\n".join(l for l in lines
                                      if not l.startswith("https://github.com/humanlayer/")),
                            encoding="utf-8")
            self.assertEqual(refusal(root),
                             "licenses.tsv: no entry for https://github.com/humanlayer/skills")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "licenses.tsv"
            lines = path.read_text(encoding="utf-8").split("\n")
            i = next(i for i, l in enumerate(lines) if l.startswith("https://github.com/humanlayer/"))
            lines[i] = lines[i].rsplit("\t", 1)[0]
            path.write_text("\n".join(lines), encoding="utf-8")
            self.assertEqual(refusal(root),
                             "licenses.tsv: line %d: three columns are needed" % (i + 1))
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            (root / "licenses" / "obra--superpowers.txt").unlink()
            self.assertEqual(refusal(root),
                             "licenses/obra--superpowers.txt is missing: a patch of "
                             "https://github.com/obra/superpowers ships")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "author" / "lock.tsv"
            text = path.read_text(encoding="utf-8")
            path.write_text(text + "extra\tskills/extra\thttps://github.com/acme/extra\t%s\t-\t-\n"
                            % ("2" * 40), encoding="utf-8")
            self.assertEqual(refusal(root),
                             "licenses.tsv: no entry for https://github.com/acme/extra")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "THIRD-PARTY-NOTICES.md"
            path.write_text(path.read_text(encoding="utf-8").replace("Repository", "RepositorY", 1),
                            encoding="utf-8")
            self.assertEqual(refusal(root),
                             "starters/THIRD-PARTY-NOTICES.md is not current: "
                             "run python build_release.py --write-notices")
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "starters" / "THIRD-PARTY-NOTICES.md"
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            build_release.check_notices(root)


class TestBuildZip(unittest.TestCase):
    def test_zip_content(self):
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "dist"
            versioned, plain, sums = build_release.build_zip(ROOT, "dev", dist)
            self.assertEqual([p.name for p in (versioned, plain, sums)],
                             ["claude-harness-dev.zip", "claude-harness.zip", "SHA256SUMS"])
            with zipfile.ZipFile(versioned) as z:
                names = z.namelist()
            self.assertEqual(names, sorted(names))
            for name in names:
                self.assertTrue(name.startswith(("skills/skills-resync/", "starters/")), name)
            for wanted in ("starters/harness/manifest.tsv", "starters/THIRD-PARTY-NOTICES.md",
                           "skills/skills-resync/scripts/resync.sh", "skills/skills-resync/scripts/resync.cmd"):
                self.assertIn(wanted, names)
            self.assertEqual([n for n in names if n.startswith(("agents/", "rules/", "skills/model-config-sync/"))
                              or "__pycache__" in n], [])
            # Every file of the two directories, minus SKIP, at its repository path.
            on_disk = sorted(p.relative_to(ROOT).as_posix()
                             for d in ("skills/skills-resync", "starters")
                             for p in (ROOT / d).rglob("*")
                             if p.is_file() and not build_release.SKIP.intersection(p.parts))
            self.assertEqual(names, on_disk)
            self.assertEqual(versioned.read_bytes(), plain.read_bytes())
            lines = sums.read_bytes().decode("ascii").split("\n")
            self.assertEqual(lines[-1], "")
            self.assertEqual([line.split("  ")[1] for line in lines[:-1]],
                             ["claude-harness-dev.zip", "claude-harness.zip"])
            for line in lines[:-1]:
                digest, name = line.split("  ")
                self.assertEqual(digest, hashlib.sha256((dist / name).read_bytes()).hexdigest())


class TestCheckTag(unittest.TestCase):
    def test_check_tag_passes(self):
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            build_release.check_tag(root, VERSION)  # before the tag exists (P9)
            self.assertEqual(build_release.previous_tag(root, VERSION), "v1.10.0")
            git_run(root, "tag", VERSION)
            (root / "untracked.txt").write_text("not in the release\n", encoding="utf-8")
            build_release.check_tag(root, VERSION)  # again, the tag on HEAD

    def test_the_first_release_is_a_root_commit(self):
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td), tags=())
            git_run(root, "checkout", "-q", "--orphan", "first")
            commit_all(root, "the first release")
            build_release.check_tag(root, VERSION)  # before the tag exists (P9)
            git_run(root, "tag", VERSION)
            build_release.check_tag(root, VERSION)  # again, the tag on HEAD

    def test_a_shallow_clone_is_not_a_first_release(self):
        # The last commit of a shallow clone shows no parent, also when the history has more commits.
        with tempfile.TemporaryDirectory() as td:
            origin, clone = Path(td) / "origin", Path(td) / "clone"
            origin.mkdir()
            git_repo(origin, tags=())
            git_run(origin, "clone", "-q", "--depth", "1", origin.as_uri(), str(clone))
            self.assertEqual(git_run(clone, "rev-list", "--count", "HEAD").stdout, "1\n")
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.check_tag(clone, VERSION)
            self.assertEqual(str(ctx.exception),
                             "no earlier release tag: fetch the tags (git fetch --tags)")

    def test_the_scratch_repository_ignores_git_dir(self):
        # A git hook exports GIT_DIR: neither the tests nor the release check act on that repository.
        with tempfile.TemporaryDirectory() as td:
            victim, scratch = Path(td) / "victim", Path(td) / "scratch"
            victim.mkdir()
            scratch.mkdir()
            git_run(victim, "init", "-q", "-b", "main")
            commit_all(victim, "the only commit")
            with mock.patch.dict(os.environ, {"GIT_DIR": str(victim / ".git")}):
                root = git_repo(scratch)
                git_run(root, "tag", VERSION)
                build_release.check_tag(root, VERSION)
            self.assertEqual(git_run(victim, "tag", "-l").stdout, "")
            self.assertEqual(git_run(victim, "log", "--format=%s").stdout, "the only commit\n")

    def test_check_tag_refusals(self):
        def refusal(root: Path, tag: str) -> str:
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.check_tag(root, tag)
            return str(ctx.exception)

        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            for tag in ("2.0.0", "v2.0", "v2.0.0-rc1"):
                self.assertEqual(refusal(root, tag),
                                 "%s is not a release tag of the form v<x>.<y>.<z>" % tag)
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            for starter in ("harness", "author"):
                path = root / "starters" / starter / "manifest.tsv"
                text = path.read_text(encoding="utf-8")
                path.write_text(text.replace(SOURCE, SOURCE.replace(VERSION, NEXT)),
                                encoding="utf-8")
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION),
                             "the starters name %s, not %s" % (NEXT, VERSION))
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            path = root / "CHANGELOG.md"
            lines = path.read_text(encoding="utf-8").split("\n")
            path.write_text("\n".join(l for l in lines if l != "## " + VERSION), encoding="utf-8")
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION), "CHANGELOG.md has no section for %s" % VERSION)
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            path = root / "CHANGELOG.md"
            lines = path.read_text(encoding="utf-8").split("\n")
            i = lines.index("## " + VERSION)
            j = next(j for j in range(i + 1, len(lines)) if lines[j].startswith("### "))
            heading = lines[j][4:] + " and rows"
            lines[j] = "### " + heading
            path.write_text("\n".join(lines), encoding="utf-8")
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION),
                             "CHANGELOG.md: %s: %s is not one of Engine, Rows, "
                             "Patches, Agents, Rules, Documentation" % (VERSION, heading))
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            path = root / "CHANGELOG.md"
            lines = path.read_text(encoding="utf-8").split("\n")
            path.write_text("\n".join(lines[:lines.index("## " + VERSION) + 1]), encoding="utf-8")
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION), "CHANGELOG.md: %s: the section is empty" % VERSION)
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            path = root / "licenses" / "obra--superpowers.txt"
            path.write_text(path.read_text(encoding="utf-8") + "one more line\n", encoding="utf-8")
            self.assertEqual(refusal(root, VERSION),
                             "uncommitted changes: licenses/obra--superpowers.txt")
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION),
                             "starters/THIRD-PARTY-NOTICES.md is not current: "
                             "run python build_release.py --write-notices")
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            drop_description(root)
            commit_all(root, "the change")
            self.assertEqual(refusal(root, VERSION),
                             "skills/model-config-sync: frontmatter has no description")
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td), tags=())
            git_run(root, "tag", VERSION)
            self.assertEqual(refusal(root, VERSION),
                             "no earlier release tag: fetch the tags (git fetch --tags)")
        with tempfile.TemporaryDirectory() as td:
            root = git_repo(Path(td))
            with self.assertRaises(build_release.ReleaseError) as ctx:
                build_release.previous_tag(root, "v1.7.0")
            self.assertEqual(str(ctx.exception), "v1.7.0 is not newer than v1.10.0")
        with tempfile.TemporaryDirectory() as td:
            # A tag pushed from a clone whose history was rebuilt: HEAD holds the same files but
            # descends from nothing (the release case of the test matrix, section 18).
            root = git_repo(Path(td))
            git_run(root, "checkout", "-q", "--orphan", "flat")
            commit_all(root, "the same files, no parent")
            self.assertEqual(refusal(root, VERSION), "%s does not descend from v1.10.0" % VERSION)


class TestMain(unittest.TestCase):
    def refusal(self, root: Path, *argv: str) -> str:
        """The text main refuses with on the tree of root; it builds nothing."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(build_release, "ROOT", root), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self.assertEqual(build_release.main(list(argv)), 1, argv)
        self.assertEqual(out.getvalue(), "")
        self.assertFalse((root / "dist").exists())
        return err.getvalue()

    def test_the_build_runs_every_check(self):
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            path = root / "CHANGELOG.md"
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("## %s\n" % VERSION, "## v0.0.0\n"), encoding="utf-8")
            self.assertEqual(self.refusal(root, "dev"),
                             "error: CHANGELOG.md has no section for %s\n" % VERSION)
            path.write_text(text, encoding="utf-8")
            notices = root / "starters" / "THIRD-PARTY-NOTICES.md"
            kept = notices.read_bytes()
            notices.write_bytes(kept + b"one more line\n")
            self.assertEqual(self.refusal(root, "dev"),
                             "error: starters/THIRD-PARTY-NOTICES.md is not current: "
                             "run python build_release.py --write-notices\n")
            notices.write_bytes(kept)
            drop_description(root)
            self.assertEqual(self.refusal(root, "dev"),
                             "error: skills/model-config-sync: frontmatter has no description\n")

    def test_an_unknown_option_is_not_a_version(self):
        with tempfile.TemporaryDirectory() as td:
            root = tree(Path(td))
            for argv in (["--write-notices", "x"], ["--help"], ["-v"], ["dev", "--check-tag"]):
                self.assertEqual(self.refusal(root, *argv),
                                 "error: usage: build_release.py [<version>] | --write-notices | "
                                 "--check-tag <tag> | --check-starters\n")


class TestChangelog(unittest.TestCase):
    def test_changelog_has_the_next_release(self):
        build_release.check_changelog(ROOT, build_release.check_starters(ROOT))
