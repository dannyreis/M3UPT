#!/usr/bin/env python3
"""Backfill channels with 0 programmes in a primary XMLTV file from fallback XMLTV sources.

Supports:
- Extracting a filtered subset of a fallback channels.xml containing only channels that
  currently have 0 programmes in the primary XMLTV file (--write-missing-channels).
- Merging missing channels from a local .xml / .xml.gz fallback file (--fallback-file)
  or a remote gzipped XMLTV URL (--fallback-url). Fails open on network/parse errors.
"""

from __future__ import annotations

import argparse
import gzip
import pathlib
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET


def load_expected_ids(channels_xml: pathlib.Path) -> set[str]:
    tree = ET.parse(channels_xml)
    return {
        c.get("xmltv_id", "").strip()
        for c in tree.findall(".//channel")
        if c.get("xmltv_id", "").strip()
    }


def find_missing_ids(root: ET.Element, expected_ids: set[str]) -> set[str]:
    prog_counts: dict[str, int] = {}
    for elem in root.findall("programme"):
        cid = elem.get("channel", "")
        prog_counts[cid] = prog_counts.get(cid, 0) + 1
    return {cid for cid in expected_ids if prog_counts.get(cid, 0) == 0}


def write_missing_channels(
    primary_xml: pathlib.Path,
    channels_xml: pathlib.Path,
    fallback_channels_xml: pathlib.Path,
    out_channels_xml: pathlib.Path,
) -> int:
    expected_ids = load_expected_ids(channels_xml)
    root = ET.parse(primary_xml).getroot()
    missing_ids = find_missing_ids(root, expected_ids)
    if not missing_ids:
        return 0

    fb_tree = ET.parse(fallback_channels_xml)
    matched = [c for c in fb_tree.findall(".//channel") if (c.get("xmltv_id") or "").strip() in missing_ids]
    if not matched:
        return 0

    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<channels>"]
    for elem in matched:
        lines.append("  " + ET.tostring(elem, encoding="unicode").strip())
    lines.append("</channels>")
    out_channels_xml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Prepared fallback channels list for: {[c.get('xmltv_id') for c in matched]}")
    return 0


def open_xmltv(path: pathlib.Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rb")
    return open(path, "rb")


def backfill(
    primary_xml: pathlib.Path,
    channels_xml: pathlib.Path,
    fallback_file: pathlib.Path | None,
    fallback_url: str | None,
) -> int:
    expected_ids = load_expected_ids(channels_xml)
    tree = ET.parse(primary_xml)
    root = tree.getroot()

    existing_channels = {elem.get("id", "") for elem in root.findall("channel")}
    missing_ids = find_missing_ids(root, expected_ids)
    if not missing_ids:
        print("All configured EPG channels have programmes; no fallback needed.")
        return 0

    print(f"Channels with 0 programmes in primary EPG: {sorted(missing_ids)}")

    tmp_path: pathlib.Path | None = None
    try:
        if fallback_file is not None:
            if not fallback_file.is_file():
                return 0
            source_path = fallback_file
        elif fallback_url:
            fd, tmp_name = tempfile.mkstemp(suffix=".xml.gz")
            tmp_path = pathlib.Path(tmp_name)
            try:
                req = urllib.request.Request(fallback_url, headers={"User-Agent": "M3UPT-EPG-Backfill/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp, open(fd, "wb") as out:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
            except Exception as exc:
                print(f"::warning::Failed to download fallback EPG from {fallback_url}: {exc}", file=sys.stderr)
                return 0
            source_path = tmp_path
        else:
            return 0

        added_channels: dict[str, ET.Element] = {}
        added_progs: dict[str, int] = {}

        try:
            with open_xmltv(source_path) as fh:
                for _, elem in ET.iterparse(fh, events=("end",)):
                    if elem.tag == "channel":
                        raw_id = elem.get("id", "")
                        base_id = raw_id.split("@")[0]
                        target_id = raw_id if raw_id in missing_ids else (base_id if base_id in missing_ids else None)
                        if target_id and target_id not in existing_channels and target_id not in added_channels:
                            elem.set("id", target_id)
                            added_channels[target_id] = elem
                        else:
                            elem.clear()
                    elif elem.tag == "programme":
                        raw_id = elem.get("channel", "")
                        base_id = raw_id.split("@")[0]
                        target_id = raw_id if raw_id in missing_ids else (base_id if base_id in missing_ids else None)
                        if target_id:
                            elem.set("channel", target_id)
                            root.append(elem)
                            added_progs[target_id] = added_progs.get(target_id, 0) + 1
                        else:
                            elem.clear()
        except Exception as exc:
            print(f"::warning::Failed to parse fallback EPG: {exc}", file=sys.stderr)
            return 0

        if not added_progs:
            print("Fallback EPG had no programmes for missing channels.")
            return 0

        insert_idx = 0
        for idx, child in enumerate(list(root)):
            if child.tag == "channel":
                insert_idx = idx + 1
        for cid, ch_elem in added_channels.items():
            if added_progs.get(cid, 0) > 0:
                root.insert(insert_idx, ch_elem)
                insert_idx += 1

        tree.write(primary_xml, encoding="utf-8", xml_declaration=True)
        summary = ", ".join(f"{cid}={cnt}" for cid, cnt in sorted(added_progs.items()))
        print(f"Backfilled from fallback EPG: {summary}")
        return 0
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill missing channels in primary XMLTV from fallback sources.")
    parser.add_argument("primary_xml", type=pathlib.Path)
    parser.add_argument("channels_xml", type=pathlib.Path)
    parser.add_argument("--fallback-file", "--fallback-gz", dest="fallback_file", type=pathlib.Path, default=None)
    parser.add_argument("--fallback-url", default=None)
    parser.add_argument(
        "--write-missing-channels",
        nargs=2,
        metavar=("FALLBACK_CHANNELS_XML", "OUT_XML"),
        default=None,
        help="Write a subset of FALLBACK_CHANNELS_XML for channels currently missing programmes in primary_xml",
    )
    args = parser.parse_args()
    if args.write_missing_channels:
        return write_missing_channels(
            args.primary_xml,
            args.channels_xml,
            pathlib.Path(args.write_missing_channels[0]),
            pathlib.Path(args.write_missing_channels[1]),
        )
    return backfill(args.primary_xml, args.channels_xml, args.fallback_file, args.fallback_url)


if __name__ == "__main__":
    sys.exit(main())
