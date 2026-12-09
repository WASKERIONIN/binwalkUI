#!/usr/bin/env sh
# BinwalkUI bootstrap. Only Python 3.9+ is needed; UI dependencies install in a private venv.
set -eu
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  exec python3 -m binwalkui.launcher "$@"
elif command -v python >/dev/null 2>&1; then
  exec python -m binwalkui.launcher "$@"
else
  echo "BinwalkUI требует Python 3.9 или новее. Установите Python и повторите запуск." >&2
  exit 1
fi
