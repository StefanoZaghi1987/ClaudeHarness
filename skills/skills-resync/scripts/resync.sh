#!/bin/sh
# The launcher of the skills-resync engine, resync.py beside this script. It finds a Python 3.8+
# (the probes of resync.cmd: python3, python, py -3) and exec's the engine, so the exit code is
# the engine's. No other logic lives here (ADR-012).
PY=
PYARGS=
probe() {
    "$@" -c "import sys; sys.exit(sys.version_info < (3, 8))" >/dev/null 2>&1 || return 1
    PY=$1
    PYARGS=$2
}
probe python3 || probe python || probe py -3
if [ -z "$PY" ]; then
    echo "resync: needs Python 3.8+ (python3, python or py -3) - install it from https://www.python.org/downloads/" >&2
    exit 1
fi
exec "$PY" $PYARGS -I -B -X utf8 "$(dirname "$0")/resync.py" "$@"
