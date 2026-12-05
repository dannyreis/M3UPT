#!/usr/bin/env bash

# MIT License — Copyright (c) 2021 LITUATUI
# Adapted from https://github.com/LITUATUI/M3UPT
# See LICENSE in this repository.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOKEN_URL="https://services.iol.pt/matrix?userId"

fetch_token() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 15 --retry 3 --retry-delay 5 "$TOKEN_URL"
  else
    wget -qO- --timeout=15 --tries=3 "$TOKEN_URL"
  fi
}

TOKEN="$(fetch_token | tr -d '\r\n')"

# Guard against empty responses or HTML error pages before touching any files.
if [ -z "$TOKEN" ] || [ "${#TOKEN}" -lt 40 ] || ! [[ "$TOKEN" =~ ^[A-Za-z0-9+/=_-]+$ ]]; then
  echo "::error::Invalid or empty token from IOL endpoint — keeping existing tokens." >&2
  exit 1
fi

shopt -s nullglob
TARGETS=("$SCRIPT_DIR"/*.m3u8 "$SCRIPT_DIR/M3UPT.m3u")

python3 - "$TOKEN" "${TARGETS[@]}" <<'PY'
import pathlib
import re
import sys

token = sys.argv[1]
paths = [pathlib.Path(p) for p in sys.argv[2:]]
pattern = re.compile(r"wmsAuthSign=[^&\s]*")
updated = 0

for path in paths:
    if not path.is_file():
        continue
    original = path.read_text(encoding="utf-8")
    replaced, count = pattern.subn(lambda _: f"wmsAuthSign={token}", original)
    if count > 0 and replaced != original:
        path.write_text(replaced, encoding="utf-8")
        updated += 1

print(f"Updated wmsAuthSign token in {updated} file(s).")
PY
