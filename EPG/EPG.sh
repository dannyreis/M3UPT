#!/usr/bin/env bash

# MIT License — Copyright (c) 2021 LITUATUI
# Adapted from https://github.com/LITUATUI/M3UPT
# See LICENSE in this repository.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
EPG_DIR="$SCRIPT_DIR"
IPTV_EPG_DIR="${IPTV_EPG_DIR:-$REPO_ROOT/iptv-org-epg}"
EPG_SCOPE="${EPG_SCOPE:-playlist}"
FALLBACK_EPG_URL="${FALLBACK_EPG_URL:-https://iptv-epg.org/files/epg-pt.xml.gz}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

if [ ! -d "$IPTV_EPG_DIR" ]; then
  echo "::error::iptv-org-epg directory not found at $IPTV_EPG_DIR" >&2
  exit 1
fi

if [ ! -d "$IPTV_EPG_DIR/node_modules" ]; then
  if [ -f "$IPTV_EPG_DIR/package-lock.json" ]; then
    (cd "$IPTV_EPG_DIR" && npm ci --no-audit --no-fund)
  else
    (cd "$IPTV_EPG_DIR" && npm install --no-audit --no-fund)
  fi
fi

validate_xmltv() {
  local xml_file="$1"
  python3 - "$xml_file" <<'PY'
import sys
import xml.etree.ElementTree as ET

path = sys.argv[1]
try:
    programmes = 0
    channels = 0
    for _, elem in ET.iterparse(path, events=("end",)):
        if elem.tag == "programme":
            programmes += 1
            elem.clear()
        elif elem.tag == "channel":
            channels += 1
            elem.clear()
    if channels == 0 or programmes == 0:
        print(f"XMLTV validation failed for {path}: channels={channels}, programmes={programmes}", file=sys.stderr)
        sys.exit(1)
    print(f"Validated {path}: {channels} channels, {programmes} programmes")
except Exception as exc:
    print(f"XMLTV parse error for {path}: {exc}", file=sys.stderr)
    sys.exit(1)
PY
}

compress_and_install() {
  local xml_file="$1"
  local base_name="$2"
  local also_gzip="${3:-0}"

  if ! validate_xmltv "$xml_file"; then
    return 1
  fi

  xz -c -9 "$xml_file" > "$EPG_DIR/${base_name}.xml.xz.tmp"
  mv -f "$EPG_DIR/${base_name}.xml.xz.tmp" "$EPG_DIR/${base_name}.xml.xz"

  if [ "$also_gzip" = "1" ]; then
    gzip -c -9 "$xml_file" > "$EPG_DIR/${base_name}.xml.gz.tmp"
    mv -f "$EPG_DIR/${base_name}.xml.gz.tmp" "$EPG_DIR/${base_name}.xml.gz"
  fi
}

grab_epg() {
  local base_name="$1"
  local also_gzip="$2"
  local backfill_channels="${3:-}"
  shift 3

  local tmp_xml="$TMP_DIR/${base_name}.xml"
  rm -f "$tmp_xml"

  if ! (cd "$IPTV_EPG_DIR" && npm run grab --- "$@" -o "$tmp_xml" --days=7 --maxConnections=20); then
    echo "::warning::Grab failed for ${base_name}; keeping existing archive." >&2
    return 1
  fi

  if [ -n "$backfill_channels" ]; then
    # Tier 2: Secondary iptv-org/epg fallback sources (only grabbed if any listed channel had 0 programmes)
    if [ -f "$EPG_DIR/fallback.channels.xml" ]; then
      local missing_cfg="$TMP_DIR/${base_name}.missing.channels.xml"
      local fallback_xml="$TMP_DIR/${base_name}.fallback.xml"
      rm -f "$missing_cfg" "$fallback_xml"
      python3 "$REPO_ROOT/scripts/backfill_epg.py" "$tmp_xml" "$backfill_channels" \
        --write-missing-channels "$EPG_DIR/fallback.channels.xml" "$missing_cfg" || true
      if [ -f "$missing_cfg" ]; then
        if (cd "$IPTV_EPG_DIR" && npm run grab --- -c "$missing_cfg" -o "$fallback_xml" --days=7 --maxConnections=20); then
          python3 "$REPO_ROOT/scripts/backfill_epg.py" "$tmp_xml" "$backfill_channels" --fallback-file "$fallback_xml" || true
        else
          echo "::warning::Secondary iptv-org/epg fallback grab failed." >&2
        fi
      fi
    fi

    # Tier 3: External iptv-epg.org fallback for any channel still at 0 programmes (e.g. TVI Ficção)
    if [ -n "$FALLBACK_EPG_URL" ]; then
      python3 "$REPO_ROOT/scripts/backfill_epg.py" "$tmp_xml" "$backfill_channels" --fallback-url "$FALLBACK_EPG_URL" || true
    fi
  fi

  if ! compress_and_install "$tmp_xml" "$base_name" "$also_gzip"; then
    echo "::warning::Invalid/empty XMLTV for ${base_name}; keeping existing archive." >&2
    return 1
  fi
}

fetch_url() {
  local url="$1"
  local dest="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 60 --retry 3 --retry-delay 5 -o "$dest" "$url"
  else
    wget -qO "$dest" --timeout=60 --tries=3 "$url"
  fi
}

REQUIRED_FAILED=0

# Primary playlist EPG (required)
if ! grab_epg "epg-m3upt" 1 "$EPG_DIR/m3upt.channels.xml" -c "$EPG_DIR/m3upt.channels.xml"; then
  echo "::error::Primary epg-m3upt grab failed." >&2
  REQUIRED_FAILED=1
fi

if [ "$EPG_SCOPE" = "all" ]; then
  LOCO_XML="$TMP_DIR/epg-locomotion.xml"
  if fetch_url "http://epg.locomotiontv.com/guia.xml" "$LOCO_XML"; then
    compress_and_install "$LOCO_XML" "epg-locomotion" 0 || true
  else
    echo "::warning::Failed to download Locomotion EPG; keeping existing archive." >&2
  fi
  grab_epg "epg-rtp-pt" 0 "" -s rtp.pt || true
  grab_epg "epg-sic-pt" 0 "" -s opto.sic.pt || true
  grab_epg "epg-tvi-pt" 0 "" -s tvi.iol.pt || true
  grab_epg "epg-sporttv-pt" 0 "" -s sporttv.pt || true
  grab_epg "epg-vodafone-pt" 0 "" -s vodafone.pt || true
  grab_epg "epg-nos-pt" 0 "" -s nostv.pt || true
  grab_epg "epg-meo-pt" 0 "" -s meo.pt || true
  grab_epg "epg-mitv-br" 0 "" -c sites/mi.tv/mi.tv_br.channels.xml || true
  grab_epg "epg-vivoplay-br" 0 "" -s vivoplay.com.br || true
  grab_epg "epg-sky-it" 0 "" -s guidatv.sky.it || true
  grab_epg "epg-sky-uk" 0 "" -s sky.com || true
  grab_epg "epg-freeview-uk" 0 "" -s freeview.co.uk || true

  RYTEC_XZ="$TMP_DIR/epg-rytec-pt.xml.xz"
  if fetch_url "http://www.xmltvepg.nl/rytecPT.xz" "$RYTEC_XZ" && xz -t "$RYTEC_XZ"; then
    mv -f "$RYTEC_XZ" "$EPG_DIR/epg-rytec-pt.xml.xz"
  else
    echo "::warning::Failed to download or verify Rytec PT EPG; keeping existing archive." >&2
  fi
fi

exit "$REQUIRED_FAILED"
