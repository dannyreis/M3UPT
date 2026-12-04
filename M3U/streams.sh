#!/bin/bash

# MIT License — Copyright (c) 2021 LITUATUI
# Copied from https://github.com/LITUATUI/M3UPT
# See LICENSE in this repository.

# Method 1

# Update the stream URL of all TVI channels

TOKEN=$(wget -qO- --timeout=15 --tries=2 https://services.iol.pt/matrix?userId)

# If the token comes back empty (endpoint down), keep the existing valid token
# instead of blanking it across all files.
if [ -z "$TOKEN" ]; then
  echo "Empty token from IOL endpoint — keeping existing tokens."
  exit 0
fi

# Same wmsAuthSign replacement as upstream *.m3u8, also applied to this
# repo's playlist. nullglob skips a missing *.m3u8 glob instead of failing.
shopt -s nullglob
sed -i "s#wmsAuthSign=[^&]*#wmsAuthSign=${TOKEN}#g" *.m3u8 M3UPT.m3u

exit 0
