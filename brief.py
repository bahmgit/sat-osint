"""Deterministic evidence summaries and a static, escaped review gallery."""

import math
from collections import defaultdict
from datetime import date, timedelta
from html import escape
from pathlib import Path

from acquire import BBOX


def weekly_change(rows):
    if len(rows) < 14:
        return None
    recent = rows[-14:]
    end = date.fromisoformat(recent[-1]["date"])
    if [r["date"] for r in recent] != [
        str(end - timedelta(days=i)) for i in range(13, -1, -1)
    ]:
        return None
    if any(r["n_tanker"] is None for r in recent):
        return None
    previous = sum(r["n_tanker"] for r in recent[:7])
    current = sum(r["n_tanker"] for r in recent[7:])
    return {
        "previous": previous,
        "current": current,
        "change_pct": round((current / previous - 1) * 100, 1) if previous else None,
        "start": recent[7]["date"],
        "end": recent[-1]["date"],
    }


def presence_days(data):
    daily = defaultdict(float)
    for entry in data["report"]["entries"]:
        for dataset, rows in entry.items():
            if not dataset.startswith("public-global-presence:"):
                raise ValueError("Unexpected GFW dataset")
            for row in rows or []:
                day = row["date"]
                date.fromisoformat(day)
                hours = row["hours"]
                if (
                    not isinstance(hours, (int, float))
                    or not math.isfinite(hours)
                    or hours < 0
                ):
                    raise ValueError("Invalid GFW presence hours")
                daily[day] += hours
    return dict(sorted(daily.items()))


def summary(report):
    lines = [
        f"Hormuz research brief — generated {report['generated_at']}",
        f"Hormuz–Kharg extent: {BBOX}; water only. Research candidates require human review.",
    ]
    rows = report.get("portwatch", [])
    if rows:
        last = rows[-1]
        lines.append(
            f"PortWatch latest: {last['date']}; {last['n_tanker']} tanker transits, {last['n_total']} total transits. These are reported counts, not cargo volume."
        )
        change = weekly_change(rows)
        if change:
            delta = (
                f" ({change['change_pct']:+.1f}%)"
                if change["change_pct"] is not None
                else ""
            )
            lines.append(
                f"Seven days ending {change['end']}: {change['current']} tanker transits versus {change['previous']} in the preceding seven days{delta}."
            )
        else:
            lines.append(
                "Week-on-week comparison unavailable: incomplete dates or counts."
            )
    if report.get("gfw"):
        days = presence_days(report["gfw"])
        if days:
            latest = max(days)
            lines.append(
                f"GFW AIS presence (all vessel types): latest returned date {latest}, {days[latest]:.1f} vessel-hours within the regional polygon. Presence is not passage count; missing days are not assumed zero."
            )
        else:
            lines.append(
                "GFW returned no presence rows; this does not establish absence of vessels."
            )
    total_water = sum(tile["water_km2"] for tile in report.get("tiles", []))
    for kind in ("radar", "optical"):
        items = report[kind]
        if not items:
            lines.append(f"{kind.title()}: no successfully processed imagery.")
            continue
        observed = sum(i["water_km2"] * i["water_coverage_fraction"] for i in items)
        dates = sorted(i["acquired_at"][:10] for i in items)
        lines.append(
            f"{kind.title()}: {len(items)} water tiles; acquisitions {dates[0]} through {dates[-1]}; {observed:.0f} of {total_water:.0f} km² of buffered water observed. This is a multi-date regional view, not simultaneous coverage."
        )
        if kind == "radar":
            lines.append(
                f"Radar screening produced {sum(i['candidate_count'] for i in items)} unconfirmed candidate observations. They are not a unique-vessel count, tanker count or flow estimate."
            )
        else:
            cloud = sum(
                i["water_km2"]
                * i["water_coverage_fraction"]
                * i["cloud_shadow_fraction_of_observed_water"]
                for i in items
            )
            lines.append(
                f"Optical cloud/shadow flags affect {cloud / max(observed, 1):.0%} of observed water. No automated incident classification."
            )
    u = report.get("ukmto")
    if u:
        lines.append(
            "UKMTO: public report links collected; their contents require review."
            if u["links"]
            else "UKMTO: report content unavailable in retrieved HTML. No incident conclusion is possible."
        )
    lines += [
        "Cross-check limit: AIS aggregates, chokepoint transits and image snapshots measure different things and may cover different dates/areas. No individual vessel identity matches are established.",
        "No smoke, fire, oil slick or other incident has been established by this automated run. The pilot has no validated incident classifier.",
        "GFW-derived output is for non-commercial research. Review before publishing; no automatic publication.",
    ]
    for source, error in report["errors"].items():
        lines.append(f"Unavailable — {source}: {error}")
    return lines


def table(headers, rows):
    return (
        "<table><thead><tr>"
        + "".join(f"<th>{escape(str(h))}</th>" for h in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table>"
    )


def render(report, directory):
    assets = directory / "assets"
    assets.unlink(missing_ok=True)
    assets.symlink_to("../../cache/processed", target_is_directory=True)
    lines = summary(report)
    (directory / "brief.txt").write_text("\n\n".join(lines) + "\n")
    blocks = [
        "<header><p>MARITIME OSINT · HORMUZ</p><h1>Evidence review</h1>",
        f"<p>{escape(report['generated_at'])}</p></header>",
        "<section><h2>Research brief</h2>"
        + "".join("<p>" + escape(s) + "</p>" for s in lines[1:])
        + "</section>",
    ]
    if (directory / "overview.png").exists():
        blocks.append(
            '<section><h2>Kharg → Hormuz · radar mosaic</h2><p>Tile labels show acquisition dates. Blue: excluded coast/land; dark red: unobserved water. This mosaic combines different dates.</p><a href="overview.png"><img class="overview" src="overview.png" alt="Regional dated radar mosaic"></a></section>'
        )
    if report.get("portwatch"):
        blocks.append(
            "<section><h2>PortWatch · daily transits</h2>"
            + table(
                ["Date", "Tankers", "All vessels"],
                [
                    (r["date"], r["n_tanker"], r["n_total"])
                    for r in report["portwatch"][-14:]
                ],
            )
            + "</section>"
        )
    if report.get("gfw"):
        blocks.append(
            "<section><h2>GFW · all-vessel presence</h2><p>Vessel-hours, not unique ships or transits.</p>"
            + table(
                ["Date", "Vessel-hours"],
                [(d, round(h, 1)) for d, h in presence_days(report["gfw"]).items()],
            )
            + "</section>"
        )
    for kind in ("radar", "optical"):
        for item in report[kind]:
            base = "assets/" + Path(item["directory"]).name
            blocks.append(
                f"<section><details><summary>{kind.title()} · tile {item['tile']} · {escape(item['acquired_at'])}</summary><p class='mono'>{escape(item['product'])}</p><p>{escape(item['method'])}</p><p>{escape(item['limitations'])}</p><a href='{base}/overview.png'><img class='overview' src='{base}/overview.png' alt='{kind} water-only overview'></a>"
            )
            if kind == "radar":
                blocks.append(
                    '<p>North up. Grey: radar backscatter; blue: excluded land/coast; dark red: missing coverage. Candidate crops cover 1.28 × 1.28 km.</p><div class="grid">'
                )
                for candidate in item["candidates"]:
                    blocks.append(
                        f"<figure><img loading='lazy' src='{base}/{candidate['image']}' alt='Unconfirmed radar candidate {candidate['id']}'><figcaption>Candidate {candidate['id']} · unreviewed<br>Radar response {candidate['response_extent_m']} m; not hull length</figcaption></figure>"
                    )
                blocks.append("</div>")
            else:
                blocks.append(
                    f"<p><a href='{base}/optical-full.png'>Open full review image</a></p>"
                )
            blocks.append("</details></section>")
    blocks.append(
        "<section><h2>Scope and provenance</h2><p>Water-only tiles across Hormuz–Kharg. Each tile uses the newest available footprint covering at least 80% of its water; otherwise the greatest available footprint. Search window: 14 days. Acquisition dates differ; uncovered water remains explicit.</p>"
    )
    blocks.append(
        f"<p>New source payload downloaded this run: {report['download_bytes'] / 1e6:.1f} MB. Cached inputs are reused.</p>"
    )
    blocks.append(
        '<p><a href="evidence.json">Run manifest and source receipts</a> · <a href="brief.txt">Plain-text brief</a></p><p>Sources: <a href="https://dataspace.copernicus.eu/">Copernicus Data Space</a> · <a href="https://portwatch.imf.org/">IMF PortWatch</a> · <a href="https://globalfishingwatch.org/">Powered by Global Fishing Watch</a> · <a href="https://www.ukmto.org/recent-incidents">UKMTO</a>.</p><p>Contains modified Copernicus Sentinel data (2026). Shoreline: <a href="https://github.com/GenericMappingTools/gshhg-gmt">GSHHG 2.3.7</a> (LGPL-3.0), modified with a 300 m land buffer. GFW API data accessed on the run date; <a href="https://globalfishingwatch.org/our-apis/">API attribution</a>.</p></section>'
    )
    css = "body{margin:0 auto;max-width:1120px;padding:28px;background:#101821;color:#dce7f0;font:16px/1.55 system-ui}h1,h2{color:#fff;line-height:1.2}h1{font-size:38px}section{margin:24px 0;padding:24px;background:#192530;border:1px solid #344454;border-radius:10px}a{color:#87c9ff}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:8px;border-bottom:1px solid #344454}.overview{max-width:100%;max-height:950px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}figure{margin:0}figure img{width:100%;image-rendering:pixelated}figcaption{font-size:13px}.mono{font:12px monospace;overflow-wrap:anywhere}header>p{color:#90a7bb}section>p{max-width:95ch}"
    (directory / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hormuz research brief</title><style>'
        + css
        + "</style><body>"
        + "".join(blocks)
        + "</body></html>"
    )
