#!/usr/bin/env python3
"""Validate M3UPT playlist integrity, local asset references, EPG archives, and optionally stream health."""

from __future__ import annotations

import argparse
import gzip
import lzma
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

REQUIRED_TV_IDS = ("RTP1.pt", "RTP2.pt", "SIC.pt", "TVI.pt")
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
HEALTH_CHECK_IDS = (
    "RTP1.pt",
    "RTP2.pt",
    "SIC.pt",
    "TVI.pt",
    "RTPNoticias.pt",
    "SICNoticias.pt",
    "CNNPortugal.pt",
    "ARTV.pt",
    "RTPMemoria.pt",
    "RTPAcores.pt",
    "RTPMadeira.pt",
    "RTPAfrica.pt",
    "RTPMundo.pt",
)


def parse_blocks(lines: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        if line.strip() == "":
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)
    return blocks


def validate_epg_archive(path: pathlib.Path) -> tuple[int, int]:
    if path.suffix == ".xz":
        opener = lzma.open
    elif path.suffix == ".gz":
        opener = gzip.open
    else:
        raise ValueError(f"Unsupported EPG archive format: {path}")

    channels = 0
    programmes = 0
    with opener(path, "rb") as fh:
        for _, elem in ET.iterparse(fh, events=("end",)):
            if elem.tag == "channel":
                channels += 1
                elem.clear()
            elif elem.tag == "programme":
                programmes += 1
                elem.clear()
    return channels, programmes


def check_stream_url(
    url: str,
    headers: dict[str, str],
    repo_root: pathlib.Path,
    own_prefix: str,
) -> tuple[str, str]:
    """Return (status_label, detail) for a stream URL."""
    target_url = url
    if url.startswith(f"{own_prefix}M3U/") and url.endswith(".m3u8"):
        local_m3u8 = repo_root / "M3U" / pathlib.Path(url).name
        if not local_m3u8.is_file():
            return "FAIL", f"missing local file {local_m3u8.name}"
        inner = next(
            (l.strip() for l in local_m3u8.read_text(encoding="utf-8").splitlines() if l.strip().startswith(("http://", "https://"))),
            "",
        )
        if not inner:
            return "FAIL", f"no stream URL inside {local_m3u8.name}"
        target_url = inner

    req = urllib.request.Request(target_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = getattr(resp, "status", 200)
            resp.read(256)
            return "OK", f"HTTP {code}"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return "WARN", f"HTTP {exc.code} (geo-block or auth)"
        return "FAIL", f"HTTP {exc.code}"
    except Exception as exc:
        return "FAIL", str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate M3UPT playlist, assets, and EPG files.")
    parser.add_argument(
        "--repo-owner",
        default=os.environ.get("GITHUB_REPOSITORY", "dannyreis/M3UPT"),
        help="Expected GitHub owner/repo (default: GITHUB_REPOSITORY or dannyreis/M3UPT)",
    )
    parser.add_argument("--check-streams", action="store_true", help="Probe key Portuguese live streams over HTTP")
    parser.add_argument("--fail-on-stream-errors", action="store_true", help="Exit non-zero if a probed stream fails")
    args = parser.parse_args()

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    own_prefix = f"https://raw.githubusercontent.com/{args.repo_owner}/main/"
    playlist_path = repo_root / "M3U" / "M3UPT.m3u"

    errors: list[str] = []
    warnings: list[str] = []

    if not playlist_path.is_file():
        print(f"ERROR: Playlist not found at {playlist_path}", file=sys.stderr)
        return 1

    text = playlist_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    # 1. Header & upstream leak check
    if not lines or not lines[0].startswith("#EXTM3U"):
        errors.append("M3U/M3UPT.m3u must start with #EXTM3U")

    upstream_leaks = [
        idx for idx, line in enumerate(lines, 1) if "raw.githubusercontent.com/LITUATUI/M3UPT/" in line
    ]
    if upstream_leaks:
        errors.append(
            f"Found {len(upstream_leaks)} reference(s) still pointing to LITUATUI/M3UPT (lines: {upstream_leaks[:10]})"
        )

    # 2. url-tvg EPG archives
    m_tvg = re.search(r'url-tvg="([^"]+)"', lines[0] if lines else "")
    if not m_tvg:
        errors.append("Missing url-tvg attribute on #EXTM3U header")
    else:
        for epg_url in [u.strip() for u in m_tvg.group(1).split(",") if u.strip()]:
            if epg_url.startswith(f"{own_prefix}EPG/"):
                rel = epg_url[len(own_prefix) :]
                epg_file = repo_root / rel
                if not epg_file.is_file():
                    errors.append(f"Referenced EPG archive missing: {rel}")
                else:
                    try:
                        ch, prog = validate_epg_archive(epg_file)
                        if ch == 0 or prog == 0:
                            errors.append(f"EPG archive {rel} is empty (channels={ch}, programmes={prog})")
                    except Exception as exc:
                        errors.append(f"EPG archive {rel} failed XMLTV validation: {exc}")

    # 3. EPG/m3upt.channels.xml
    channels_xml = repo_root / "EPG" / "m3upt.channels.xml"
    if not channels_xml.is_file():
        errors.append("Missing EPG/m3upt.channels.xml")
    else:
        try:
            tree = ET.parse(channels_xml)
            count = len(tree.findall(".//channel"))
            if count == 0:
                errors.append("EPG/m3upt.channels.xml contains 0 <channel> entries")
        except Exception as exc:
            errors.append(f"Invalid EPG/m3upt.channels.xml: {exc}")

    # 4. Playlist entries, logos, local .m3u8 references, required TV channels
    tv_ids_seen: dict[str, int] = {}
    checked_m3u8: set[pathlib.Path] = set()
    active_entries = 0
    commented_entries = 0
    health_targets: dict[str, tuple[str, str, dict[str, str]]] = {}

    for block in parse_blocks(lines):
        extinf = next((l for l in block if l.startswith("#EXTINF:")), None)
        if extinf is None:
            continue

        stream_url = next((l.strip() for l in block if l.strip().startswith(("http://", "https://"))), None)
        commented_url = next((l.strip() for l in block if re.match(r"^#https?://", l.strip())), None)
        is_active = stream_url is not None

        if is_active:
            active_entries += 1
        elif commented_url:
            commented_entries += 1
        else:
            errors.append(f"#EXTINF block missing stream URL: {extinf[:80]}")
            continue

        m_logo = re.search(r'tvg-logo="([^"]+)"', extinf)
        if m_logo and m_logo.group(1).startswith(f"{own_prefix}logos/"):
            logo_name = m_logo.group(1)[len(f"{own_prefix}logos/") :]
            if not (repo_root / "logos" / logo_name).is_file():
                msg = f"Missing logo file logos/{logo_name} (referenced by {extinf.split(',')[-1].strip()})"
                if is_active:
                    errors.append(msg)
                else:
                    warnings.append(f"[commented-out channel] {msg}")

        m_group = re.search(r'group-title="([^"]+)"', extinf)
        m_id = re.search(r'tvg-id="([^"]+)"', extinf)
        if not m_group or m_group.group(1) not in ALLOWED_GROUPS:
            errors.append(f"Non-TV entry found: {extinf[:80]}")
        if not is_active:
            errors.append(f"Commented-out/inactive entry found: {extinf[:80]}")
        if not m_id:
            errors.append(f"Missing tvg-id: {extinf[:80]}")
        else:
            tid = m_id.group(1)
            is_pt = (tid.endswith(".pt") and tid not in EXCLUDED_PT_TVG_IDS) or tid in EXTRA_PT_TVG_IDS
            if not is_pt:
                errors.append(f"Non-Portugal entry found ({tid}): {extinf[:80]}")
        if is_active and m_group and m_group.group(1) == "TV" and m_id:
            for l in block:
                if l.startswith(("#KODIPROP:inputstream.adaptive.drm_legacy=", "#KODIPROP:inputstream.adaptive.drm=")):
                    errors.append(f"Unexpanded Kodi v21/v22 DRM tag (breaks TiviMate): {l[:80]}")
            tvg_id = m_id.group(1)
            tv_ids_seen[tvg_id] = tv_ids_seen.get(tvg_id, 0) + 1
            if tvg_id in HEALTH_CHECK_IDS and tvg_id not in health_targets:
                headers: dict[str, str] = {}
                for l in block:
                    if l.startswith("#EXTVLCOPT:http-user-agent="):
                        headers["User-Agent"] = l.split("=", 1)[1].strip().strip('"')
                    elif l.startswith("#EXTVLCOPT:http-origin="):
                        headers["Origin"] = l.split("=", 1)[1].strip()
                    elif l.startswith("#EXTVLCOPT:http-referrer="):
                        headers["Referer"] = l.split("=", 1)[1].strip()
                name = extinf.rsplit(",", 1)[-1].strip()
                assert stream_url is not None
                health_targets[tvg_id] = (name, stream_url, headers)

        if is_active and stream_url and stream_url.startswith(f"{own_prefix}M3U/") and stream_url.endswith(".m3u8"):
            m3u8_path = repo_root / stream_url[len(own_prefix) :]
            if m3u8_path not in checked_m3u8:
                checked_m3u8.add(m3u8_path)
                if not m3u8_path.is_file():
                    errors.append(f"Referenced M3U8 missing: {m3u8_path.relative_to(repo_root)}")
                else:
                    m3u8_text = m3u8_path.read_text(encoding="utf-8")
                    if not m3u8_text.startswith("#EXTM3U"):
                        errors.append(f"{m3u8_path.name} does not start with #EXTM3U")
                    m_tok = re.search(r"wmsAuthSign=([A-Za-z0-9+/=_-]+)", m3u8_text)
                    if not m_tok or len(m_tok.group(1)) < 40:
                        errors.append(f"{m3u8_path.name} is missing a valid wmsAuthSign token")

    for req_id in REQUIRED_TV_IDS:
        count = tv_ids_seen.get(req_id, 0)
        if count == 0:
            errors.append(f"Required TV channel missing from group-title=\"TV\": {req_id}")
        elif count > 1:
            errors.append(f"Duplicate TV channel in group-title=\"TV\": {req_id} (count={count})")

    print(
        f"Playlist stats: {active_entries} active entries, {commented_entries} commented-out entries, "
        f"{len(checked_m3u8)} local .m3u8 file(s) verified."
    )

    for w in warnings:
        print(f"WARNING: {w}")

    # 5. Optional live HTTP probe
    stream_failures = 0
    if args.check_streams:
        summary_lines = [
            "### Stream Health Check",
            "",
            "| Channel | tvg-id | Status | Detail |",
            "| --- | --- | --- | --- |",
        ]
        for tvg_id in HEALTH_CHECK_IDS:
            if tvg_id not in health_targets:
                continue
            name, url, headers = health_targets[tvg_id]
            status, detail = check_stream_url(url, headers, repo_root, own_prefix)
            if status == "FAIL":
                stream_failures += 1
            print(f"  [{status}] {name} ({tvg_id}): {detail}")
            summary_lines.append(f"| {name} | `{tvg_id}` | {status} | {detail} |")

        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary:
            with open(step_summary, "a", encoding="utf-8") as sf:
                sf.write("\n".join(summary_lines) + "\n")

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if args.fail_on_stream_errors and stream_failures > 0:
        print(f"ERROR: {stream_failures} probed stream(s) failed.", file=sys.stderr)
        return 1

    print("Validation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
