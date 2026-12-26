#!/bin/sh
# ShowNet Tester launcher. Extra options are passed through, e.g.  ./start.sh --lan
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed. Install it with your package manager, e.g."
  echo "  sudo apt install python3      (Debian, Ubuntu, Mint, Raspberry Pi OS)"
  echo "  sudo dnf install python3      (Fedora)"
  exit 1
fi
exec python3 shownet_tester.py "$@"
