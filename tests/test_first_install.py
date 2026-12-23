"""A user's first install from the bootstrap zip, in a project and in the user target, and the
upgrade of a v1.x user target: through the launchers, with a local harness repository tagged like
a release, and with nothing of the home of who runs the tests."""
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from installs import World, apply, bootstrap, git, harness_repo, plan, run, run_installed, starter_version, tag_commit

VERSION = starter_version()
AGENTS = ("architect", "code-reviewer", "implementation-plan-reviewer", "spec-reviewer")
ROWS = frozenset(AGENTS) | {"effort-escalation", "model-config-sync", "skills-resync"}
# The harness rows a v1.x user has unchanged: --migrate writes no lock line for them, so the
# upgrade adopts them; skills-resync is the engine itself, and code-reviewer is the edit.
ADOPTED = ROWS - {"code-reviewer", "skills-resync"}
EDITED = "A line the user added to the agent.\n"
DEMO = b"---\nname: demo\ndescription: A skill a third party ships.\n---\n\nBody.\n"


class TestFirstInstall(unittest.TestCase):
    def setUp(self) -> None:
        self.world = World()
        self.addCleanup(self.world.close)

    def output(self, r, command: str) -> str:
        """stdout of a run that exits 0 and prints nothing on stderr."""
        self.assertEqual((r.returncode, r.stderr), (0, ""),
                         "%s: exit %d\n%s%s" % (command, r.returncode, r.stdout, r.stderr))
        return r.stdout

    def first_install(self, target: str) -> dict:
        """What a user does with the unpacked zip: --init, --refresh, the install plan, --apply;
        then the installed engine, with the unpacked folder gone and no --target given from
        another directory. The plan of the target comes back."""
        world = self.world
        repo = harness_repo(world, VERSION)
        folder = bootstrap(world, repo)
        scripts = folder / "skills" / "skills-resync" / "scripts"
        self.output(run(world, scripts, "--init", "--target", target,
                        "--from", world.slash(folder / "starters" / "harness")), "--init")
        self.output(run(world, scripts, "--refresh", "--target", target), "--refresh")
        p = plan(world, scripts, "--install", "--target", target)
        self.assertEqual(p["held"], [], p["table"])
        self.assertEqual({item["name"] for item in p["items"]}, ROWS, p["table"])
        for item in p["items"]:
            self.assertEqual((item["action"], item["at"], item["risk"]),
                             ("install", "newest", ["local-source", "new"]), item["name"])
        self.output(apply(world, scripts, p, "--target", target), "--apply")
        shutil.rmtree(str(folder))
        root = p["target"]["root"]
        elsewhere = world.path / "elsewhere"
        elsewhere.mkdir()
        out = self.output(run_installed(world, root, "--status", cwd=world.slash(elsewhere)), "--status")
        lines = out.split("\n")
        self.assertEqual(lines[0], "target: %s (%s)" % (root, p["target"]["kind"]))
        self.assertEqual([line.split("\t")[0] for line in lines[1:] if line], sorted(ROWS))
        commit = tag_commit(world, repo, VERSION)[:7]
        for line in lines[1:]:
            if line:
                name, _source, locked, state = line.split("\t")
                self.assertEqual((locked, state), (commit, "identical"), name)
        installed = Path(root) / "skills" / "skills-resync" / "scripts" / "resync.cmd"
        self.assertNotIn(b"\r", installed.read_bytes())
        bogus = run_installed(world, root, "--bogus", cwd=world.slash(elsewhere))
        self.assertEqual(bogus.returncode, 2, bogus.stdout + bogus.stderr)
        return p

    def test_first_install_in_a_project(self):
        target = self.world.slash(self.world.path / "proj" / ".claude")
        p = self.first_install(target)
        self.assertEqual(p["target"], {"root": target, "kind": "project"})
        self.assertFalse((self.world.path / "config").exists())

    def test_first_install_in_the_user_target(self):
        p = self.first_install("user")
        self.assertEqual(p["target"], {"root": self.world.slash(self.world.path / "config"), "kind": "user"})

    def v1_user_target(self, repo: Path, scripts: Path) -> None:
        """The user target of a v1.x user: the agents, the rule and model-config-sync from the
        repository, one of them edited; a vendored skill of a local third-party repository; and the
        old engine directory with its inventory (one row for the vendored skill) and no patch."""
        world = self.world
        user = world.path / "config"
        for name in AGENTS:
            (user / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(repo / "agents" / (name + ".md")), str(user / "agents" / (name + ".md")))
        (user / "rules").mkdir(parents=True)
        shutil.copy2(str(repo / "rules" / "effort-escalation.md"), str(user / "rules" / "effort-escalation.md"))
        shutil.copytree(str(repo / "skills" / "model-config-sync"), str(user / "skills" / "model-config-sync"))
        agent = user / "agents" / "code-reviewer.md"
        agent.write_bytes(agent.read_bytes() + EDITED.encode("utf-8"))
        third = world.path / "third"
        (third / "skills" / "demo").mkdir(parents=True)
        (third / "skills" / "demo" / "SKILL.md").write_bytes(DEMO)
        git(world, third, "init", "-q", "-b", "main")
        git(world, third, "add", "-A")
        git(world, third, "commit", "-qm", "demo")
        shutil.copytree(str(third / "skills" / "demo"), str(user / "skills" / "demo"))
        old = user / "skills" / "skills-resync" / "scripts"
        old.mkdir(parents=True)
        (old / "patches").mkdir()
        baseline = self.output(run(world, scripts, "--hash", world.slash(user / "skills" / "demo")), "--hash").strip()
        (old / "inventory.tsv").write_bytes(("demo\tgit+%s@main\tskills/demo\t%s\n"
                                             % (world.slash(third), baseline)).encode("utf-8"))

    def test_upgrade_from_v1(self):
        world = self.world
        repo = harness_repo(world, VERSION)
        folder = bootstrap(world, repo)
        scripts = folder / "skills" / "skills-resync" / "scripts"
        self.v1_user_target(repo, scripts)
        user = world.path / "config"
        self.output(run(world, scripts, "--migrate", "--target", "user",
                        "--from", world.slash(folder / "starters" / "harness")), "--migrate")
        self.assertTrue((user / "fleet" / "legacy" / "skills-resync" / "scripts" / "inventory.tsv").is_file())
        self.output(run(world, scripts, "--refresh", "--target", "user"), "--refresh")
        p = plan(world, scripts, "--install", "--target", "user")
        actions = {item["name"]: item["action"] for item in p["items"]}
        expected = {name: "adopt" for name in ADOPTED}
        expected["skills-resync"] = "install"
        self.assertEqual(actions, expected, p["table"])
        self.assertEqual([(h["name"], h["state"]) for h in p["held"]], [("code-reviewer", "conflict")])
        self.output(apply(world, scripts, p, "--target", "user"), "--apply")
        # The stored resolution still counts: the manifest did not change, so no --refresh is needed.
        commit = tag_commit(world, repo, VERSION)
        self.output(run_installed(world, user, "--adopt", "code-reviewer", "--at", commit, "--target", "user"),
                    "--adopt")
        self.output(run_installed(world, user, "--snapshot", "code-reviewer", "--target", "user"), "--snapshot")
        out = self.output(run_installed(world, user, "--check", "--target", "user"), "--check")
        lines = out.split("\n")
        self.assertEqual(lines[0], "target: %s (user)" % world.slash(user))
        states = {}
        for line in lines[1:]:
            if not line:
                break    # the states come first, then an empty line and the buckets
            states[line[:32].strip()] = line[33:51].strip()
        self.assertEqual(states, {name: ("local-only" if name == "code-reviewer" else "identical")
                                  for name in ROWS | {"demo"}})
        self.assertIn(EDITED, (user / "agents" / "code-reviewer.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
