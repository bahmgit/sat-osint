"""Bounded, on-demand GFW identity-level research; never image matching."""

import argparse
import hashlib
import json
import math
from datetime import UTC, date, datetime

from acquire import GFW, ROOT, Client, utc, write_json

SITES = {s["id"]: s for s in json.loads((ROOT / "terminals.json").read_text())}


def presence_query(site, start, end):
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    if site not in SITES or not 1 <= days <= 31:
        raise ValueError("Select a configured terminal and an interval of 1–31 days")
    w, s, e, n = SITES[site]["bbox"]
    return {
        "datasets[0]": "public-global-presence:latest",
        "date-range": f"{start},{end}",
        "format": "JSON",
        "temporal-resolution": "DAILY",
        "group-by": "VESSEL_ID",
        "spatial-aggregation": "true",
        "spatial-resolution": "HIGH",
    }, {
        "geojson": {
            "type": "Polygon",
            "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
        }
    }


def presence_summary(response, start, end):
    entries = response.get("entries")
    if (
        not isinstance(entries, list)
        or len(entries) != 1
        or response.get("total") != 1
        or response.get("nextOffset") is not None
    ):
        raise ValueError("Unexpected or paginated GFW presence response")
    entry = entries[0]
    if not isinstance(entry, dict) or len(entry) != 1:
        raise ValueError("Expected one GFW presence dataset")
    dataset, rows = next(iter(entry.items()))
    if not dataset.startswith("public-global-presence:"):
        raise ValueError("Unexpected GFW dataset")
    if rows is None or rows == []:
        return {
            "status": "no_returned_observations",
            "dataset": dataset,
            "dates": [],
            "vessel_ids": [],
            "row_count": 0,
        }
    if not isinstance(rows, list):
        raise TypeError("Invalid GFW rows")
    seen = set()
    for row in rows:
        day, vessel, hours = row["date"], row["vesselId"], row["hours"]
        date.fromisoformat(day)
        if not start <= day < end or not isinstance(vessel, str) or not vessel:
            raise ValueError("Invalid GFW observation date or vessel ID")
        if (
            isinstance(hours, bool)
            or not isinstance(hours, (int, float))
            or not math.isfinite(hours)
            or not 0 <= hours <= 24
        ):
            raise ValueError("Invalid daily presence hours")
        if (day, vessel) in seen:
            raise ValueError("Duplicate GFW vessel/day")
        seen.add((day, vessel))
    return {
        "status": "observations",
        "dataset": dataset,
        "dates": sorted({day for day, _ in seen}),
        "vessel_ids": sorted({vessel for _, vessel in seen}),
        "row_count": len(rows),
    }


def fetch(client, kind, *, site=None, start=None, end=None, imo=None):
    if kind == "presence":
        params, payload = presence_query(site, start, end)
        url = GFW
        request = {
            "site": site,
            "bbox": SITES[site]["bbox"],
            "start": start,
            "end_exclusive": end,
        }
    elif kind == "identity":
        if (
            not isinstance(imo, str)
            or len(imo) != 7
            or not imo.isascii()
            or not imo.isdigit()
        ):
            raise ValueError("IMO must contain seven ASCII digits")
        params = {"query": imo, "datasets[0]": "public-global-vessel-identity:latest"}
        payload = None
        url = "https://gateway.api.globalfishingwatch.org/v3/vessels/search"
        request = {"imo_query": imo}
    else:
        raise ValueError("Unknown GFW request kind")
    token = client.env.get("GFW_API_TOKEN")
    if not token:
        raise ValueError("GFW_API_TOKEN is missing")
    path = client.http(
        url, params=params, payload=payload, token=token, limit=8 * 1024**2
    )
    receipt = client.receipts[-1]
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
        raise ValueError("GFW response hash mismatch")
    response = json.loads(raw)
    if kind == "presence":
        summary = presence_summary(response, start, end)
    else:
        entries = response.get("entries")
        if (
            not isinstance(entries, list)
            or response.get("total") != len(entries)
            or response.get("nextOffset") is not None
        ):
            raise ValueError("Incomplete GFW identity search")
        summary = {"status": "search_results", "result_count": len(entries)}
    return {
        "schema": "hormuz.gfw/1",
        "generated_at": utc(),
        "kind": kind,
        "request": request,
        "summary": summary,
        "receipt": receipt,
        "response": response,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="kind", required=True)
    presence = commands.add_parser("presence")
    presence.add_argument("--site", choices=SITES, required=True)
    presence.add_argument("--start", required=True)
    presence.add_argument("--end", required=True, help="Exclusive UTC date")
    identity = commands.add_parser("identity")
    identity.add_argument("--imo", required=True)
    args = vars(parser.parse_args())
    result = fetch(Client(budget=8 * 1024**2), **args)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    path = ROOT / "data" / "gfw" / f"{stamp}-{args['kind']}.json"
    write_json(path, result)
    print(path)
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
