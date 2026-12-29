"""The dispatch of the commands, and main()."""
import importlib.util
import os
import sys
from typing import List, Mapping

from .base import Interrupted, canonical_path, git_version_ok, install_signal_handlers, setup_stdio, slash
from .tree import tree_hash
from .target import FleetError, moved_variable, select_target
from .migrate import _io_reason
from .engine import Args, Engine, USAGE, parse_args


# --- main -----------------------------------------------------------------------------------------
def run_self_test(script_dir: str) -> int:
    spec = importlib.util.spec_from_file_location('resync_selftest', script_dir + '/resync_selftest.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(sys.modules['__main__'])


def usage_error() -> int:
    print(USAGE)
    return 2


def cmd_hash(args: Args, engine: Engine) -> int:
    path = slash(args.names[0])
    value = tree_hash(path)
    if not value:
        print('hash: %s does not exist' % path, file=sys.stderr)
        return 1
    print(value)
    return 0


def cmd_self_test(args: Args, engine: Engine) -> int:
    return run_self_test(engine.script_dir)


def cmd_clean(args: Args, engine: Engine) -> int:
    return engine.cmd_clean(engine.target, args.dry_run)


def cmd_targets(args: Args, engine: Engine) -> int:
    return engine.cmd_targets()


def cmd_forget(args: Args, engine: Engine) -> int:
    return engine.cmd_forget(args.names[0])


def cmd_init(args: Args, engine: Engine) -> int:
    return engine.cmd_init(engine.target, args.from_)


def cmd_migrate(args: Args, engine: Engine) -> int:
    return engine.cmd_migrate(engine.target, args)


def cmd_refresh(args: Args, engine: Engine) -> int:
    return engine.cmd_refresh(engine.target)


def cmd_check(args: Args, engine: Engine) -> int:
    return engine.cmd_check(engine.target)


def cmd_status(args: Args, engine: Engine) -> int:
    return engine.cmd_status(engine.target)


def cmd_plan(args: Args, engine: Engine) -> int:
    return engine.cmd_plan(engine.target, args.install, args.format, args.no_patch)


def cmd_diff(args: Args, engine: Engine) -> int:
    return engine.cmd_diff(engine.target, args.names[0], args.incoming)


def cmd_snapshot(args: Args, engine: Engine) -> int:
    return engine.cmd_snapshot(engine.target, args.names)


def cmd_adopt(args: Args, engine: Engine) -> int:
    return engine.cmd_adopt(engine.target, args.names[0], args.at)


def cmd_drop_commit(args: Args, engine: Engine) -> int:
    return engine.cmd_drop_commit(engine.target, args.names)


def cmd_verify_engine(args: Args, engine: Engine) -> int:
    return engine.cmd_verify_engine(engine.target)


def cmd_apply(args: Args, engine: Engine) -> int:
    return engine.cmd_apply(engine.target, args.plan_id, args.install, args.names, args.no_patch)


def cmd_lint(args: Args, engine: Engine) -> int:
    return engine.cmd_lint(engine.target)


# The commands cli() runs, each in the task that builds it (P2). A command of §7 that is not
# here is wrong usage.
DISPATCH = {
    '--hash': cmd_hash,
    '--self-test': cmd_self_test,
    '--clean': cmd_clean,
    '--init': cmd_init,
    '--migrate': cmd_migrate,
    '--refresh': cmd_refresh,
    '--status': cmd_status,
    '--check': cmd_check,
    '--plan': cmd_plan,
    '--apply': cmd_apply,
    '--diff': cmd_diff,
    '--snapshot': cmd_snapshot,
    '--adopt': cmd_adopt,
    '--drop-commit': cmd_drop_commit,
    '--verify-engine': cmd_verify_engine,
    '--lint': cmd_lint,
    '--targets': cmd_targets,
    '--forget': cmd_forget,
}


def cli(argv: List[str], env: Mapping[str, str], script_dir: str) -> int:
    args = parse_args(argv)
    if args is None:
        return usage_error()
    run = DISPATCH.get(args.command)
    if args.command == '--help':
        print(USAGE)
        return 0
    if run is None:
        return usage_error()
    moved = moved_variable(env, args.command)
    if moved is not None:
        print('resync: %s' % moved, file=sys.stderr)
        return 1
    try:
        if args.all:
            return Engine(env, script_dir).each_target(run, args)
        target = select_target(args, env, script_dir)
        engine = Engine(env, script_dir)
        if args.self_copy_of:
            # The copy of a self-update (ADR-013): the marker names the engine being updated.
            engine.self_copy_of = args.self_copy_of
            engine.engine_dir = canonical_path(args.self_copy_of)
        engine.target = target
        if target is not None and not engine.self_copy_of:
            # The parent run of a self-update printed the target line already.
            engine.target_line(target, args.format == 'json')
        return run(args, engine)
    except FleetError as e:
        print('resync: %s' % e, file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        # The last net (D1): what the disk or a committed file holds never gives a traceback.
        print('resync: %s' % _io_reason(e), file=sys.stderr)
        return 1


def main(argv: List[str], script_dir: str) -> int:
    setup_stdio()
    install_signal_handlers()
    try:
        if not git_version_ok():
            print('resync: needs git 2.30+ on PATH', file=sys.stderr)
            return 1
        return cli(argv, os.environ, slash(script_dir))
    except Interrupted as e:
        return e.code
