#!/usr/bin/env python3
"""Mechanical half of skills-resync: resolve upstream, classify drift, re-vendor, clean up.

Judgement stays in this skill's documents - SKILL.md carries the procedure; the rulings of a target
are in its fleet/RULINGS.md. Everything this engine does is decidable without reading prose.
"""
import importlib.util
import os
import sys

# Kept above the first import of the engine so that an older interpreter reaches this message
# instead of a syntax or import error.
if sys.version_info < (3, 8):
    sys.stderr.write('resync: needs python 3.8+\n')
    sys.exit(1)

sys.dont_write_bytecode = True
# -B stops only the writing. Python would load a planted __pycache__/*.pyc in place of a module, and
# the tree hash, so --verify-engine too, ignores that directory. No cache path exists under a file.
sys.pycache_prefix = os.path.abspath(__file__)

if os.name == 'nt':
    # Without it, CreateProcess takes a git.exe of the current directory, which can be an untrusted
    # clone, before the one on PATH. resync.cmd sets it for the start of Python.
    os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'

# The modules of resync_engine/. Each one imports only from the modules before it.
MODULES = ('base', 'address', 'tree', 'target', 'lock', 'sources', 'state', 'plan', 'apply', 'lint',
           'migrate', 'engine', 'main')


def load(script_dir):
    """Import every module of the package beside this file, found by its path: under -I the script
    directory is not on sys.path, and there a module of the engine could hide one of the standard
    library. All of them load now, so a run never mixes two versions of the engine."""
    package = script_dir + '/resync_engine'
    spec = importlib.util.spec_from_file_location('resync_engine', package + '/__init__.py',
                                                  submodule_search_locations=[package])
    module = importlib.util.module_from_spec(spec)
    sys.modules['resync_engine'] = module
    spec.loader.exec_module(module)
    return [importlib.import_module('resync_engine.' + name) for name in MODULES]


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENGINE = load(SCRIPT_DIR)
main = ENGINE[-1].main

if __name__ == '__main__':
    sys.exit(main(sys.argv[1:], SCRIPT_DIR))
