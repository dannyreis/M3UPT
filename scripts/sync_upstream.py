#!/usr/bin/env python3
"""Sync playlist, logos, channel m3u8 templates, and EPG channel map from upstream LITUATUI/M3UPT.

Preserves local customizations:
- Injects M3U/custom_entries.m3u (RTP 1, RTP 2, SIC) at the top of the TV section,
  auto-updating ClearKey license keys & MPD URLs from upstream's DRM test section when present.
- Retargets all raw.githubusercontent.com/LITUATUI/M3UPT/main/ URLs to this repository.
- Fixes known upstream broken logo filenames when a matching logo exists locally.
- Preserves fresh local wmsAuthSign tokens inside M3U/*.m3u8 files.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

UPSTREAM_REPO_URL = "https://github.com/LITUATUI/M3UPT.git"
UPSTREAM_RAW_PREFIX = "https://raw.githubusercontent.com/LITUATUI/M3UPT/main/"
CUSTOM_TVG_IDS = ("RTP1.pt", "RTP2.pt", "SIC.pt")
ALLOWED_GROUPS = {"TV"}
EXTRA_PT_TVG_IDS = {"EuronewsPortuguese.fr"}
EXCLUDED_PT_TVG_IDS = {
    "TVE24h.pt",
    "Famatv.pt",
    "TDS.pt",
    "NMTTV.pt",
    "RFPtv.pt",
    "AssimePortugal.pt",
    "ONFM.pt",
    "RadioSines.pt",
    "KuriakosTV.pt",
    "KuriakosCine.pt",
    "KuriakosKids.pt",
    "KuriakosMusic.pt",
    "TVMana1.pt",
    "TVMana2.pt",
    "TVManaBrasil.pt",
    "TVCancaoNova.pt",
}
# Override broken upstream EPG site mappings with working Portuguese-language sources.
EPG_CHANNEL_OVERRIDES = {
    "TVIInternacional.pt": {
        "site": "tv.blue.ch",
        "site_id": "1483",
        "lang": "pt",
        "text": "TVI Internacional",
    },
}
LOGO_FIXES = {
    "/logos/RTP-Mundo.png": "/logos/RTPMundo.pt.png",
    "/logos/RTP-África.png": "/logos/RTPAfrica.pt.png",
}


def split_blocks(lines: list[str]) -> list[list[str]]:
    """Group playlist lines into blank-line-separated blocks."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip() == "":
            if current:
                blocks.append(current)
                current = []
        else:
            current.append(line)
    if current:
        blocks.append(current)
    return blocks


def extract_drm_test_updates(upstream_text: str) -> dict[str, tuple[str, str]]:
    """Extract (clearkey, stream_url) for RTP1.pt, RTP2.pt, SIC.pt from upstream DRM test entries."""
    updates: dict[str, tuple[str, str]] = {}
    for block in split_blocks(upstream_text.splitlines()):
        extinf = next((l for l in block if l.startswith("#EXTINF:")), "")
        if 'group-title="DRM test"' not in extinf:
            continue
        m_id = re.search(r'tvg-id="([^"]+)"', extinf)
        if not m_id or m_id.group(1) not in CUSTOM_TVG_IDS:
            continue
        tvg_id = m_id.group(1)
        url = next((l.strip() for l in block if l.strip().startswith(("http://", "https://"))), "")
        if not url:
            continue

        key: str | None = None
        for line in block:
            m_legacy = re.search(r"drm_legacy=org\.w3\.clearkey\|([0-9a-fA-F]+:[0-9a-fA-F]+)", line)
            if m_legacy:
                key = m_legacy.group(1)
                break
            m_json = re.search(r'"keyids":\{"([0-9a-fA-F]+)":"([0-9a-fA-F]+)"\}', line)
            if m_json:
                key = f"{m_json.group(1)}:{m_json.group(2)}"
        if key:
            updates[tvg_id] = (key, url)
    return updates


def update_custom_entries(custom_path: pathlib.Path, drm_updates: dict[str, tuple[str, str]], target_prefix: str) -> str:
    """Refresh ClearKey license keys & stream URLs in M3U/custom_entries.m3u from upstream DRM tests."""
    text = custom_path.read_text(encoding="utf-8")
    text = text.replace(UPSTREAM_RAW_PREFIX, target_prefix)

    updated_blocks: list[str] = []
    for block in split_blocks(text.splitlines()):
        extinf = next((l for l in block if l.startswith("#EXTINF:")), "")
        m_id = re.search(r'tvg-id="([^"]+)"', extinf)
        tvg_id = m_id.group(1) if m_id else None

        new_block = list(block)
        if tvg_id and tvg_id in drm_updates:
            new_key, new_url = drm_updates[tvg_id]
            for i, line in enumerate(new_block):
                if line.startswith("#KODIPROP:inputstream.adaptive.license_key="):
                    new_block[i] = f"#KODIPROP:inputstream.adaptive.license_key={new_key}"
                elif line.strip().startswith(("http://", "https://")):
                    new_block[i] = new_url
        updated_blocks.append("\n".join(new_block))

    result = "\n\n".join(updated_blocks) + "\n"
    if result != custom_path.read_text(encoding="utf-8"):
        custom_path.write_text(result, encoding="utf-8")
    return result


def sync_logos(
    upstream_logos: pathlib.Path,
    local_logos: pathlib.Path,
    used_logos: set[str],
) -> tuple[int, int]:
    local_logos.mkdir(parents=True, exist_ok=True)
    updated = 0
    if upstream_logos.is_dir():
        for name in sorted(used_logos):
            src = upstream_logos / name
            if not src.is_file():
                continue
            dst = local_logos / name
            if not dst.exists() or dst.read_bytes() != src.read_bytes():
                shutil.copy2(src, dst)
                updated += 1

    removed = 0
    for dst in list(local_logos.iterdir()):
        if dst.is_file() and dst.name not in used_logos:
            dst.unlink()
            removed += 1
    return updated, removed


def is_portugal_tvg_id(tvg_id: str) -> bool:
    return (tvg_id.endswith(".pt") and tvg_id not in EXCLUDED_PT_TVG_IDS) or tvg_id in EXTRA_PT_TVG_IDS


def sync_channels_xml(upstream_xml: pathlib.Path, local_xml: pathlib.Path, allowed_tvg_ids: set[str]) -> bool:
    if not upstream_xml.is_file():
        return False
    tree = ET.parse(upstream_xml)
    root = tree.getroot()
    kept_channels = [elem for elem in root.findall("channel") if elem.get("xmltv_id") in allowed_tvg_ids]
    if not kept_channels:
        raise RuntimeError("Filtered EPG/m3upt.channels.xml would contain 0 channels")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!--",
        "MIT License — Copyright (c) 2021 LITUATUI",
        "Filtered from https://github.com/LITUATUI/M3UPT to Portugal TV channels only.",
        "See LICENSE in this repository.",
        "-->",
        "<channels>",
    ]
    for elem in kept_channels:
        xid = elem.get("xmltv_id", "")
        if xid in EPG_CHANNEL_OVERRIDES:
            ov = EPG_CHANNEL_OVERRIDES[xid]
            elem = ET.Element(
                "channel",
                {"site": ov["site"], "site_id": ov["site_id"], "lang": ov["lang"], "xmltv_id": xid},
            )
            elem.text = ov["text"]
        lines.append("  " + ET.tostring(elem, encoding="unicode").strip())
    lines.append("</channels>")
    rendered = "\n".join(lines) + "\n"

    if not local_xml.exists() or local_xml.read_text(encoding="utf-8") != rendered:
        local_xml.write_text(rendered, encoding="utf-8")
        return True
    return False


def sync_m3u8_files(upstream_m3u_dir: pathlib.Path, local_m3u_dir: pathlib.Path) -> int:
    token_re = re.compile(r"wmsAuthSign=([^&\s]*)")

    # Find any valid existing local token to preserve
    existing_token = ""
    for local_file in sorted(local_m3u_dir.glob("*.m3u8")):
        m = token_re.search(local_file.read_text(encoding="utf-8"))
        if m and len(m.group(1)) >= 40:
            existing_token = m.group(1)
            break

    changed = 0
    for src in sorted(upstream_m3u_dir.glob("*.m3u8")):
        dst = local_m3u_dir / src.name
        content = src.read_text(encoding="utf-8")

        # Keep our local token if we have one (streams.sh refreshes every 2 hours anyway)
        local_token = existing_token
        if dst.is_file():
            m = token_re.search(dst.read_text(encoding="utf-8"))
            if m and len(m.group(1)) >= 40:
                local_token = m.group(1)
        if local_token:
            content = token_re.sub(lambda _: f"wmsAuthSign={local_token}", content)

        if not dst.is_file() or dst.read_text(encoding="utf-8") != content:
            dst.write_text(content, encoding="utf-8")
            changed += 1
    return changed


def expand_clearkey_kodiprops(block: list[str]) -> list[str]:
    """Expand Kodi v21/v22 ClearKey DRM tags into TiviMate-compatible multi-line KODIPROP tags."""
    out: list[str] = []
    for line in block:
        key: str | None = None
        m_legacy = re.match(
            r"^#KODIPROP:inputstream\.adaptive\.drm_legacy=org\.w3\.clearkey\|([0-9a-fA-F]+:[0-9a-fA-F]+)\s*$",
            line,
        )
        if m_legacy:
            key = m_legacy.group(1)
        else:
            m_json = re.search(
                r'^#KODIPROP:inputstream\.adaptive\.drm=.*"org\.w3\.clearkey".*"keyids":\{"([0-9a-fA-F]+)":"([0-9a-fA-F]+)"\}',
                line,
            )
            if m_json:
                key = f"{m_json.group(1)}:{m_json.group(2)}"

        if key:
            out.extend(
                [
                    "#KODIPROP:inputstream=inputstream.adaptive",
                    "#KODIPROP:inputstream.adaptive.manifest_type=mpd",
                    "#KODIPROP:inputstream.adaptive.license_type=org.w3.clearkey",
                    f"#KODIPROP:inputstream.adaptive.license_key={key}",
                ]
            )
        else:
            out.append(line)
    return out


def build_playlist(
    upstream_playlist: pathlib.Path,
    custom_entries_text: str,
    logo_dirs: list[pathlib.Path],
    target_prefix: str,
) -> tuple[str, set[str], set[str]]:
    raw = upstream_playlist.read_text(encoding="utf-8").replace("\r\n", "\n")
    raw = raw.replace(UPSTREAM_RAW_PREFIX, target_prefix)

    for bad_suffix, good_suffix in LOGO_FIXES.items():
        good_name = pathlib.Path(good_suffix).name
        if any((d / good_name).is_file() for d in logo_dirs):
            raw = raw.replace(bad_suffix, good_suffix)

    # Keep only the playlist header + active Portugal '# 📺 TV' entries (with our custom RTP1/RTP2/SIC injected).
    lines = raw.splitlines()
    if lines and lines[0].startswith("#EXTM3U"):
        lines[0] = f'#EXTM3U url-tvg="{target_prefix}EPG/epg-m3upt.xml.gz"'
    for i, line in enumerate(lines[:5]):
        if line.startswith("# M3UPT"):
            lines[i] = "# M3UPT - IPTV playlist in M3U format with live TV stations from Portugal. Public and official streams only."
            break

    blocks = split_blocks(lines)
    filtered_blocks: list[list[str]] = []
    kept_tvg_ids: set[str] = set()
    in_tv_section = False
    injected = False

    custom_blocks = split_blocks(custom_entries_text.splitlines())

    for block in blocks:
        if not in_tv_section:
            filtered_blocks.append(block)
            if any(l.strip() == "# 📺 TV" for l in block):
                filtered_blocks.extend(custom_blocks)
                for cb in custom_blocks:
                    cext = next((l for l in cb if l.startswith("#EXTINF:")), "")
                    cm = re.search(r'tvg-id="([^"]+)"', cext)
                    if cm:
                        kept_tvg_ids.add(cm.group(1))
                in_tv_section = True
                injected = True
            continue

        extinf = next((l for l in block if l.startswith("#EXTINF:")), "")
        if not extinf:
            # Stop at the next section header after '# 📺 TV'
            break

        # Skip commented-out/offline entries
        has_active_url = any(l.strip().startswith(("http://", "https://")) for l in block)
        if not has_active_url:
            continue

        m_group = re.search(r'group-title="([^"]+)"', extinf)
        if not m_group or m_group.group(1) not in ALLOWED_GROUPS:
            continue

        m_id = re.search(r'tvg-id="([^"]+)"', extinf)
        if not m_id:
            continue
        tvg_id = m_id.group(1)
        if tvg_id in CUSTOM_TVG_IDS or not is_portugal_tvg_id(tvg_id):
            continue

        kept_tvg_ids.add(tvg_id)
        filtered_blocks.append(expand_clearkey_kodiprops(block))

    if not injected:
        raise RuntimeError("Could not locate '# 📺 TV' section marker in upstream M3UPT.m3u")

    playlist_text = "\n\n".join("\n".join(b) for b in filtered_blocks) + "\n"
    used_logos = set(re.findall(re.escape(f"{target_prefix}logos/") + r'([^"]+)', playlist_text))
    return playlist_text, kept_tvg_ids, used_logos


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync M3UPT assets and playlist from upstream.")
    parser.add_argument("--upstream-dir", type=pathlib.Path, default=None, help="Existing local clone of LITUATUI/M3UPT")
    parser.add_argument(
        "--repo-owner",
        default=os.environ.get("GITHUB_REPOSITORY", "dannyreis/M3UPT"),
        help="Target GitHub owner/repo (default: GITHUB_REPOSITORY or dannyreis/M3UPT)",
    )
    args = parser.parse_args()

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    target_prefix = f"https://raw.githubusercontent.com/{args.repo_owner}/main/"

    tmp_ctx = tempfile.TemporaryDirectory() if args.upstream_dir is None else None
    try:
        if args.upstream_dir is not None:
            upstream_dir = args.upstream_dir.resolve()
        else:
            assert tmp_ctx is not None
            upstream_dir = pathlib.Path(tmp_ctx.name) / "upstream"
            subprocess.run(
                ["git", "clone", "--depth", "1", UPSTREAM_REPO_URL, str(upstream_dir)],
                check=True,
            )

        upstream_playlist = upstream_dir / "M3U" / "M3UPT.m3u"
        if not upstream_playlist.is_file():
            raise FileNotFoundError(f"Upstream playlist not found at {upstream_playlist}")

        m3u8_changes = sync_m3u8_files(upstream_dir / "M3U", repo_root / "M3U")

        upstream_text = upstream_playlist.read_text(encoding="utf-8")
        drm_updates = extract_drm_test_updates(upstream_text)
        custom_entries_path = repo_root / "M3U" / "custom_entries.m3u"
        custom_entries_text = update_custom_entries(custom_entries_path, drm_updates, target_prefix)

        new_playlist, kept_tvg_ids, used_logos = build_playlist(
            upstream_playlist,
            custom_entries_text,
            [upstream_dir / "logos", repo_root / "logos"],
            target_prefix,
        )
        logo_updated, logo_removed = sync_logos(upstream_dir / "logos", repo_root / "logos", used_logos)
        xml_changed = sync_channels_xml(
            upstream_dir / "EPG" / "m3upt.channels.xml",
            repo_root / "EPG" / "m3upt.channels.xml",
            kept_tvg_ids,
        )
        local_playlist = repo_root / "M3U" / "M3UPT.m3u"
        playlist_changed = (not local_playlist.is_file()) or (local_playlist.read_text(encoding="utf-8") != new_playlist)
        if playlist_changed:
            local_playlist.write_text(new_playlist, encoding="utf-8")

        print(
            f"Sync complete: pt_channels={len(kept_tvg_ids)}, logos_updated={logo_updated}, "
            f"logos_removed={logo_removed}, m3u8={m3u8_changes}, "
            f"channels_xml={'updated' if xml_changed else 'unchanged'}, "
            f"playlist={'updated' if playlist_changed else 'unchanged'}, "
            f"drm_keys_matched={sorted(drm_updates.keys())}"
        )
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    sys.exit(main())
