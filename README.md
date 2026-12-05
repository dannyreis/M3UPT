# M3UPT

This is a self-updating mirror of [LITUATUI/M3UPT](https://github.com/LITUATUI/M3UPT) that preserves the RTP 1, RTP 2, and SIC entries from [discussion 251](https://github.com/LITUATUI/M3UPT/discussions/251) and hosts its own refreshed TVI tokens, logos, and EPG guides.

The playlist file is [M3U/M3UPT.m3u](M3U/M3UPT.m3u).

## Automation

| Workflow | Schedule (UTC) | What it does |
| --- | --- | --- |
| [Update streams](.github/workflows/streams.yml) | Every 2 hours (`0 */2 * * *`) | Refreshes `wmsAuthSign` tokens in `M3U/*.m3u8` after validating the token response. |
| [Update EPG](.github/workflows/epg.yml) | Daily at `00:30` | Rebuilds and XMLTV-validates `epg-m3upt.xml.{xz,gz}` for the Portugal TV channels in `EPG/m3upt.channels.xml`, with automatic fallbacks (`EPG/fallback.channels.xml` + `iptv-epg.org`) for any channel returning 0 programmes (full provider set optional via manual trigger). |
| [Sync upstream](.github/workflows/sync-upstream.yml) | Daily at `03:15` | Pulls updates from `LITUATUI/M3UPT`, keeps only active TV channels from Portugal with `M3U/custom_entries.m3u` injected (auto-syncing ClearKey updates from upstream's `DRM test` entries before filtering), trims `EPG/m3upt.channels.xml` to match, rewrites URLs to this repo, and validates before committing. |
| [Validate playlist](.github/workflows/validate.yml) | On push/PR + Mondays at `06:00` | Verifies playlist syntax, zero upstream URL leaks, local logo/EPG/`.m3u8` integrity, and runs a weekly HTTP stream health summary. |

All workflows also support manual runs via **Actions → Run workflow** (`workflow_dispatch`) and share a `concurrency` group to prevent push collisions. Note that GitHub pauses scheduled workflows on public repositories after 60 days without manual repository activity.
