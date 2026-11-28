"""Bounded, on-demand EIA context. No market signals or automatic brief inclusion."""

import argparse
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from dotenv import dotenv_values

from acquire import ROOT, utc, write_json

# alias: (source series, expected units). Keep source units and signs unchanged.
PETROLEUM = {
    "crude_stocks": ("WCESTUS1", "MBBL"),
    "spr": ("WCSSTUS1", "MBBL"),
    "distillate_stocks": ("WDISTUS1", "MBBL"),
    "crude_exports": ("WCREXUS2", "MBBL/D"),
    "refinery_inputs": ("WCRRIUS2", "MBBL/D"),
    "refinery_utilization": ("WPULEUS3", "%"),
}
BALANCES = {
    "production": ("PAPR_WORLD", "million barrels per day"),
    "consumption": ("PATC_WORLD", "million barrels per day"),
    "inventory_withdrawals": ("T3_STCHANGE_WORLD", "million barrels per day"),
}


def query(dataset, names, start, end):
    if dataset not in ("balances", "petroleum"):
        raise ValueError("Unknown EIA dataset")
    monthly = dataset == "balances"
    catalog = BALANCES if monthly else PETROLEUM
    pattern = r"\d{4}-\d{2}" if monthly else r"\d{4}-\d{2}-\d{2}"
    for period in (start, end):
        if not re.fullmatch(pattern, period):
            raise ValueError("Use YYYY-MM for balances, YYYY-MM-DD for petroleum")
        date.fromisoformat(period + "-01" if monthly else period)
    if start > end or int(end[:4]) - int(start[:4]) > 5:
        raise ValueError("Request an ordered interval of at most five calendar years")
    if not names or len(names) != len(set(names)) or set(names) - catalog.keys():
        raise ValueError(f"Select unique series from: {', '.join(catalog)}")
    field = "seriesId" if monthly else "series"
    params = {
        "frequency": "monthly" if monthly else "weekly",
        "data[0]": "value",
        "start": start,
        "end": end,
        "length": "5000",
        "sort[0][column]": "period",
        "sort[0][direction]": "asc",
        "sort[1][column]": field,
        "sort[1][direction]": "asc",
        **{f"facets[{field}][{i}]": catalog[n][0] for i, n in enumerate(sorted(names))},
    }
    route = "steo" if monthly else "petroleum/sum/sndw"
    return f"https://api.eia.gov/v2/{route}/data/?" + urllib.parse.urlencode(params)


def normalize(payload, dataset, names, start, end):
    monthly = dataset == "balances"
    catalog = BALANCES if monthly else PETROLEUM
    selected = {catalog[n][0]: (n, catalog[n][1]) for n in names}
    response = payload["response"]
    rows = response["data"]
    if not rows or len(rows) != int(response["total"]):
        raise ValueError("EIA response empty or truncated; narrow the request")
    output, seen, present = [], set(), set()
    for row in rows:
        code = row["seriesId" if monthly else "series"]
        if code not in selected:
            raise ValueError("EIA returned an unrequested series")
        alias, units = selected[code]
        period = row["period"]
        pattern = r"\d{4}-\d{2}" if monthly else r"\d{4}-\d{2}-\d{2}"
        if not re.fullmatch(pattern, period) or not start <= period <= end:
            raise ValueError("EIA returned an invalid or out-of-range period")
        date.fromisoformat(period + "-01" if monthly else period)
        if row["unit" if monthly else "units"] != units:
            raise ValueError("EIA source units changed")
        if (code, period) in seen:
            raise ValueError("EIA returned duplicate series/period")
        try:
            value = Decimal(str(row["value"]))
        except InvalidOperation:
            raise ValueError("EIA returned a missing or nonnumeric value") from None
        if not value.is_finite():
            raise ValueError("EIA returned a nonfinite value")
        seen.add((code, period))
        present.add(code)
        output.append(
            {
                "series": code,
                "name": alias,
                "period": period,
                "value": str(value),
                "units": units,
            }
        )
    if present != selected.keys():
        raise ValueError("EIA omitted a requested series")
    return sorted(output, key=lambda r: (r["series"], r["period"]))


def fetch(dataset, names, start, end, *, refresh=False):
    url = query(dataset, names, start, end)
    key = os.environ.get("EIA_API_KEY") or dotenv_values(ROOT / ".env").get(
        "EIA_API_KEY"
    )
    if not key:
        raise ValueError("EIA_API_KEY is missing")
    cache = ROOT / "cache" / "eia"
    cache.mkdir(parents=True, exist_ok=True)
    index = cache / (hashlib.sha256(url.encode()).hexdigest() + ".json")
    cached = False
    if index.exists() and not refresh:
        receipt = json.loads(index.read_text())
        age = (
            datetime.now(UTC) - datetime.fromisoformat(receipt["fetched_at"])
        ).total_seconds()
        raw = cache / receipt["sha256"]
        cached = 0 <= age < 3600 and raw.exists()
    if cached:
        body = raw.read_bytes()
        if hashlib.sha256(body).hexdigest() != receipt["sha256"]:
            raise ValueError("EIA cached response hash mismatch")
        payload = json.loads(body)
    else:
        request = urllib.request.Request(
            url + "&api_key=" + urllib.parse.quote(key),
            headers={"User-Agent": "hormuz-research/0.1"},
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                body = response.read(2 * 1024**2 + 1)
        except urllib.error.HTTPError as exc:
            raise ValueError(f"EIA HTTP {exc.code}") from None
        except (OSError, urllib.error.URLError):
            raise ValueError("EIA network request failed") from None
        if len(body) > 2 * 1024**2:
            raise ValueError("EIA response exceeds 2 MiB")
        # EIA can echo request parameters. Redact before any persistence.
        body = body.replace(key.encode(), b"REDACTED").replace(
            urllib.parse.quote(key).encode(), b"REDACTED"
        )
        payload = json.loads(body)
        normalize(payload, dataset, names, start, end)  # Never cache invalid responses.
        digest = hashlib.sha256(body).hexdigest()
        raw = cache / digest
        temporary = raw.with_suffix(".tmp")
        temporary.write_bytes(body)
        temporary.replace(raw)
        receipt = {
            "url": url,
            "fetched_at": utc(),
            "sha256": digest,
            "bytes": len(body),
            "raw": str(raw),
            "redacted": True,
        }
        write_json(index, receipt)
    return {
        "schema": "hormuz.eia/1",
        "dataset": dataset,
        "start": start,
        "end": end,
        "basis": "latest estimates/forecasts; not realized observations"
        if dataset == "balances"
        else "published US weekly data; subject to revision",
        "release_time": None,
        "receipt": {**receipt, "cached": cached},
        "rows": normalize(payload, dataset, names, start, end),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("petroleum", "balances"))
    parser.add_argument(
        "--series",
        nargs="+",
        required=True,
        help="petroleum: "
        + ", ".join(PETROLEUM)
        + "; balances: "
        + ", ".join(BALANCES),
    )
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument(
        "--refresh", action="store_true", help="Bypass the one-hour cache"
    )
    args = parser.parse_args()
    try:
        result = fetch(
            args.dataset, args.series, args.start, args.end, refresh=args.refresh
        )
    except ValueError as exc:
        parser.exit(1, f"EIA request failed: {exc}. No output saved.\n")
    except (KeyError, TypeError):
        parser.exit(1, "EIA response structure changed. No output saved.\n")
    path = (
        ROOT
        / "data"
        / "eia"
        / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ") + ".json")
    )
    write_json(path, result)
    print(f"{len(result['rows'])} rows; cached={result['receipt']['cached']}; {path}")


if __name__ == "__main__":
    main()
