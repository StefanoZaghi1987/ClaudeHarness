"""The project door (spec 16): the engine a project holds updates that project and nothing else,
a manifest pinned to the old release shows nothing to do while a new one exists, a personal engine
checks the engine of a project, and the door from a container that mounts the project. Through the
launchers, with a local harness repository tagged like two releases, and with nothing of the home
of who runs the tests."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from installs import (RELEASE_LINE, World, apply, bootstrap, harness_repo, next_release, plan, run, run_installed,
                      set_ref, starter_version, tag_commit)

VERSION = starter_version()
# The release after VERSION: a second commit of the harness repository, with this tag.
_major, _minor, _patch = (int(part) for part in VERSION[1:].split("."))
NEXT = "v%d.%d.0" % (_major, _minor + 1)
AGENTS = ("architect", "code-reviewer", "implementation-plan-reviewer", "spec-reviewer")
ROWS = frozenset(AGENTS) | {"effort-escalation", "model-config-sync", "skills-resync"}
# What the release moves: the agent it edits, with the project's patch, and the engine's own row.
UPDATE = {"architect": ("update", ["local-source", "patch"]),
          "skills-resync": ("update", ["local-source", "self"])}
EDIT = "A line the project added to the agent."
RULING = "- architect: the added line is a ruling of the project."
# What the one container runs: its cache is empty in every new container, so the refresh, the plan
# and the two applies share it.
CONTAINER = """E=/project/.claude/skills/skills-resync/scripts/resync.sh
sh "$E" --refresh --target /project/.claude || exit 10
sh "$E" --plan --format json --target /project/.claude > /project/door-plan.json || exit 11
ID=$(python3 -I -B -c 'import json, sys; print(json.load(open(sys.argv[1]))["plan_id"])' /project/door-plan.json) || exit 12
sh "$E" --apply --target /project/.claude --plan-id __HOST_ID__; host=$?
sh "$E" --apply --target /project/.claude --plan-id "$ID"; own=$?
echo "door: host id exit $host, own id exit $own"
exit $own
"""


def files_bytes(root: Path) -> dict:
    """Every file under root: its path from root, and its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def states_of(report: str) -> dict:
    """The states in the text of a --check: the row name and its state."""
    states = {}
    for line in report.split("\n")[1:]:
        if not line:
            break    # the states come first, then an empty line and the buckets
        states[line[:32].strip()] = line[33:51].strip()
    return states


class TestDoor(unittest.TestCase):
    def setUp(self) -> None:
        self.world = World()
        self.addCleanup(self.world.close)

    def output(self, r, command: str) -> str:
        """stdout of a run that exits 0 and prints nothing on stderr."""
        self.assertEqual((r.returncode, r.stderr), (0, ""),
                         "%s: exit %d\n%s%s" % (command, r.returncode, r.stdout, r.stderr))
        return r.stdout

    def install(self, folder: Path, target: str) -> None:
        """What a user does with the unpacked zip: --init, --refresh, the install plan, --apply."""
        world = self.world
        scripts = folder / "skills" / "skills-resync" / "scripts"
        self.output(run(world, scripts, "--init", "--target", target,
                        "--from", world.slash(folder / "starters" / "harness")), "--init")
        self.output(run(world, scripts, "--refresh", "--target", target), "--refresh")
        p = plan(world, scripts, "--install", "--target", target)
        self.assertEqual((p["held"], {item["name"] for item in p["items"]}), ([], ROWS), p["table"])
        self.output(apply(world, scripts, p, "--target", target), "--apply")

    def installed_project(self) -> tuple:
        """The harness repository, and VERSION installed into <proj>/.claude with the unpacked
        folder gone: (the repository, the project folder, the target)."""
        world = self.world
        repo = harness_repo(world, VERSION)
        folder = bootstrap(world, repo)
        proj = world.path / "proj"
        target = world.slash(proj / ".claude")
        self.install(folder, target)
        shutil.rmtree(str(folder))
        return repo, proj, target

    def test_the_project_engine_updates_the_project(self):
        world = self.world
        repo, proj, target = self.installed_project()
        root = Path(target)
        # The user target is a target of its own: one manifest row and one unrelated file.
        user = world.path / "config"
        (user / "fleet").mkdir(parents=True)
        (user / "fleet" / "manifest.tsv").write_bytes(
            ("# format 1\narchitect\tgit+%s@%s\tagents/architect.md\tagents/architect.md\n"
             % (world.slash(repo), VERSION)).encode("utf-8"))
        (user / "unrelated.txt").write_bytes(b"A file of no row.\n")
        user_before = files_bytes(user)
        # A protected edit of the project, and its ruling.
        agent = root / "agents" / "architect.md"
        lines = agent.read_text(encoding="utf-8").split("\n")
        lines.insert(len(lines) // 2, EDIT)
        agent.write_bytes("\n".join(lines).encode("utf-8"))
        self.output(run_installed(world, root, "--snapshot", "architect"), "--snapshot")
        rulings = root / "fleet" / "RULINGS.md"
        rulings.write_bytes(rulings.read_bytes() + (RULING + "\n").encode("utf-8"))
        rulings_before = rulings.read_bytes()
        # The release, then the line the user edits.
        next_release(world, repo, NEXT)
        set_ref(root, NEXT)
        engine = root / "skills" / "skills-resync" / "scripts"
        self.output(run(world, engine, "--refresh", cwd=world.slash(proj)), "--refresh")
        p = plan(world, engine)
        self.assertEqual(p["target"], {"root": target, "kind": "project"})
        self.assertEqual({item["name"]: (item["action"], item["risk"]) for item in p["items"]}, UPDATE, p["table"])
        self.output(apply(world, engine, p), "--apply")
        out = self.output(run(world, engine, "--status", cwd=world.slash(proj)), "--status")
        commit = tag_commit(world, repo, NEXT)[:7]
        locked = {line.split("\t")[0]: line.split("\t")[2] for line in out.split("\n")[1:] if line}
        for name in UPDATE:
            self.assertEqual(locked[name], commit, name)
        text = agent.read_text(encoding="utf-8")
        self.assertIn(EDIT, text)
        self.assertIn(RELEASE_LINE % NEXT, text)
        self.assertEqual(rulings.read_bytes(), rulings_before)
        self.assertEqual(files_bytes(user), user_before)

    def test_without_a_ref_change_nothing_moves(self):
        world = self.world
        repo, proj, target = self.installed_project()
        next_release(world, repo, NEXT)
        engine = Path(target) / "skills" / "skills-resync" / "scripts"
        self.output(run(world, engine, "--refresh", cwd=world.slash(proj)), "--refresh")
        out = self.output(run(world, engine, "--plan", cwd=world.slash(proj)), "--plan")
        self.assertEqual(out.split("\n")[1], "nothing to do", out)
        out = self.output(run(world, engine, "--check", cwd=world.slash(proj)), "--check")
        self.assertEqual(states_of(out), {name: "identical" for name in ROWS})

    def test_a_personal_engine_checks_the_project(self):
        world = self.world
        repo = harness_repo(world, VERSION)
        folder = bootstrap(world, repo)
        user = world.path / "config"
        target = world.slash(world.path / "proj" / ".claude")
        self.install(folder, "user")
        self.install(folder, target)
        shutil.rmtree(str(folder))
        r = run_installed(world, user, "--verify-engine", "--target", target)
        out = self.output(r, "--verify-engine")
        self.assertIn("verify-engine: ok", out.split("\n"), out)
        resync = Path(target) / "skills" / "skills-resync" / "scripts" / "resync.py"
        resync.write_bytes(resync.read_bytes() + b"#")
        r = run_installed(world, user, "--verify-engine", "--target", target)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("verify-engine: the live copy differs from the locked tree", r.stderr)

    @unittest.skipUnless(os.environ.get("DOOR_IMAGE") and hasattr(os, "getuid"),
                         "DOOR_IMAGE names no image, or the system has no uid (Windows)")
    def test_the_door_in_a_container(self):
        image = os.environ["DOOR_IMAGE"]
        world = self.world
        repo, proj, target = self.installed_project()
        next_release(world, repo, NEXT)
        set_ref(target, NEXT)
        engine = Path(target) / "skills" / "skills-resync" / "scripts"
        self.output(run(world, engine, "--refresh", cwd=world.slash(proj)), "--refresh")
        host_id = plan(world, engine)["plan_id"]
        source = world.slash(repo)
        r = subprocess.run(["docker", "run", "--rm", "--user", "%d:%d" % (os.getuid(), os.getgid()),
                            "-e", "SKILLS_RESYNC_CACHE=/tmp/cache", "-v", world.slash(proj) + ":/project",
                            "-v", source + ":" + source + ":ro",
                            image, "sh", "-c", CONTAINER.replace("__HOST_ID__", host_id)],
                           env=world.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, "docker run: exit %d\n%s%s" % (r.returncode, r.stdout, r.stderr))
        self.assertIn("plan changed since it was shown", r.stderr)
        self.assertIn("door: host id exit 1, own id exit 0", r.stdout.split("\n"), r.stdout)
        p = json.loads((proj / "door-plan.json").read_bytes().decode("utf-8"))
        self.assertEqual(p["target"], {"root": "/project/.claude", "kind": "project"})
        self.assertNotEqual(p["plan_id"], host_id)
        # Back on the host: the project is up to date, and the container wrote as the host's user.
        self.output(run(world, engine, "--refresh", cwd=world.slash(proj)), "--refresh")
        out = self.output(run(world, engine, "--check", cwd=world.slash(proj)), "--check")
        self.assertEqual(states_of(out), {name: "identical" for name in ROWS})
        uid = os.getuid()
        for path in [proj] + sorted(proj.rglob("*")):
            self.assertEqual(path.lstat().st_uid, uid, world.slash(path))


if __name__ == "__main__":
    unittest.main()
