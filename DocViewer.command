#!/bin/zsh
set -eu
unsetopt BG_NICE
cd -- "${0:A:h}"
open_demo() {
  local demo="$PWD/dist/DocViewer.html"
  if [[ ! -s "$demo" && -x .venv/bin/python && -f web/dist/index.html ]]; then
    .venv/bin/python -m scripts.demo || true
  fi
  if [[ -s "$demo" ]]; then
    echo "Сервер недоступен. Открываю автономное демо без импорта данных."
    open "$demo" || echo "Откройте через Finder: $demo"
  else
    echo "Демонстрация не собрана. См. README.md."
  fi
  exit 1
}

port="${DOCVIEWER_PORT:-8765}"
if [[ "$port" != <1-65535> ]]; then
  echo 'DOCVIEWER_PORT должен быть числом от 1 до 65535.'
  exit 1
fi
url="http://127.0.0.1:$port/"

# Only reuse a server that returns both the DocViewer UI and its catalog.
check_docviewer() {
  local page catalog
  page=$(curl --noproxy '*' -fs --max-time 2 "$url") || return 1
  [[ "$page" == *'<title>DocViewer'* ]] || return 1
  catalog=$(curl --noproxy '*' -fs --max-time 3 "${url}api/catalog") || return 1
  [[ "$catalog" == *'"revision":'* && "$catalog" == *'"nodes":'* ]]
}

if check_docviewer; then
  # The desktop launcher compares the loaded API with this installation.
  exec .venv/bin/python -m scripts.launch serve
fi
if /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN; then
  echo "Порт $port уже занят, DocViewer на нём не отвечает. Проверьте процесс выше."
  open_demo
fi
if [[ ! -x .venv/bin/python || ! -f web/dist/index.html ]]; then
  echo 'Подготовьте окружение и соберите интерфейс по разделу «Локальная разработка» в README.md.'
  open_demo
fi
.venv/bin/python -m alembic upgrade head || open_demo
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$port" &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM HUP
for attempt in {1..40}; do
  if ! kill -0 "$server" 2>/dev/null; then
    echo 'Сервер остановился. Проверьте сообщение выше.'
    trap - EXIT
    open_demo
  fi
  if check_docviewer; then
    echo "DocViewer запущен на $url. Для остановки нажмите Ctrl+C."
    open "$url" || echo "Откройте $url в браузере."
    wait "$server"
    exit 0
  fi
  sleep 0.25
done
echo "DocViewer не ответил на $url."
open_demo
