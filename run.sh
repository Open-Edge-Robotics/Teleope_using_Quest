#!/usr/bin/env bash
# USB: bash run.sh      무선: bash run.sh --wifi
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv || { echo "가상환경을 만들지 못했습니다. 'sudo apt install python3-venv' 를 먼저 하세요."; rm -rf .venv; exit 1; }
  .venv/bin/pip install -q -r requirements.txt || exit 1
fi
exec .venv/bin/python main.py "$@"
