#!/bin/zsh
set -eu
echo "[DocViewer] Проверяю Python..."
cd -- "${0:A:h}"
for interpreter in python3.12 python3.11 python3; do
  if command -v "$interpreter" >/dev/null && "$interpreter" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    exec "$interpreter" -m scripts.portable "$@"
  fi
done
echo "Установите Python 3.12 и запустите Start.command заново."
exit 1
