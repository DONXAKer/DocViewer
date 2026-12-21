#!/bin/zsh
set -eu
cd -- "${0:A:h}"
project=${1:-$(osascript -e 'POSIX path of (choose folder with prompt "Выберите проект для DocViewer")')}
[[ -n "$project" ]] || exit 1
export DOCVIEWER_HOME="${DOCVIEWER_HOME:-$HOME/.docviewer-scanner}"
if [[ ! -x .venv/bin/python || ! -f web/dist/app.js ]]; then
  echo 'Подготовьте окружение и интерфейс по README.md'
  exit 1
fi
exec .venv/bin/python -m scanner "$project" --incremental --open
