#!/bin/sh
# ShowNet Tester with the simulated rig: no hardware or network needed.
cd "$(dirname "$0")" || exit 1
exec ./start.sh --demo "$@"
