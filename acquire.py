"""Source requests, immutable cached responses and a per-run transfer budget."""

import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
BBOX = (49.8, 25.8, 56.8, 29.6)  # Kharg Island through eastern Hormuz; W,S,E,N.
POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [
            [BBOX[0], BBOX[1]],
            [BBOX[2], BBOX[1]],
            [BBOX[2], BBOX[3]],
            [BBOX[0], BBOX[3]],
            [BBOX[0], BBOX[1]],
        ]
    ],
}
CATALOGUE = "https://catalogue.dataspace.copernicus.eu/odata/v1/Products"
PORTWATCH = json.loads((ROOT / "sources.json").read_text())["portwatch"]["endpoint"]
GFW = "https://gateway.api.globalfishingwatch.org/v3/4wings/report"
UKMTO = "https://www.ukmto.org/recent-incidents"


def utc():
    return datetime.now(UTC).isoformat()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


class Client:
    def __init__(self, budget=12 * 1024**3):
        self.cache = ROOT / "cache"
        self.cache.mkdir(exist_ok=True)
        self.env = {**dotenv_values(ROOT / ".env"), **os.environ}
        self.budget, self.bytes = budget, 0
        self.receipts = []
        self.s3 = boto3.client(
            "s3",
            endpoint_url=self.env["COPERNICUS_S3_ENDPOINT"],
            region_name="default",
            aws_access_key_id=self.env["COPERNICUS_S3_ACCESS_KEY_ID"],
            aws_secret_access_key=self.env["COPERNICUS_S3_SECRET_ACCESS_KEY"],
            config=Config(
                connect_timeout=20, read_timeout=60, retries={"total_max_attempts": 2}
            ),
        )

    def read(self, stream, path, limit):
        if limit > self.budget - self.bytes:
            raise ValueError("Run transfer budget would be exceeded")
        temporary = path.with_suffix(".part")
        size = 0
        try:
            with temporary.open("wb") as target:
                while chunk := stream.read(min(1024**2, limit - size + 1)):
                    size += len(chunk)
                    self.bytes += len(chunk)
                    if size > limit:
                        raise ValueError("Response exceeds the declared download limit")
                    target.write(chunk)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return size

    def http(
        self, url, *, params=None, payload=None, token=None, ttl=3600, limit=8 * 1024**2
    ):
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = (
            json.dumps(payload, sort_keys=True).encode()
            if payload is not None
            else None
        )
        identity = hashlib.sha256(url.encode() + (body or b"")).hexdigest()
        index = self.cache / (identity + ".json")
        if index.exists():
            receipt = json.loads(index.read_text())
            path = self.cache / receipt["sha256"]
            if time.time() - index.stat().st_mtime < ttl and path.exists():
                self.receipts.append({**receipt, "cached": True})
                return path
        headers = {"User-Agent": "hormuz-research/0.1"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if body:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=headers)
        download = self.cache / (identity + ".download")
        with urllib.request.urlopen(request, timeout=90) as response:
            size = self.read(response, download, limit)
        digest = hashlib.sha256(download.read_bytes()).hexdigest()
        path = self.cache / digest
        download.replace(path)
        receipt = {
            "url": url,
            "payload": payload,
            "fetched_at": utc(),
            "bytes": size,
            "sha256": digest,
        }
        write_json(index, receipt)
        self.receipts.append({**receipt, "cached": False})
        return path

    def objects(self, product):
        prefix = product["S3Path"].removeprefix("/eodata/") + "/"
        result = self.s3.list_objects_v2(Bucket="eodata", Prefix=prefix, MaxKeys=1000)
        if result.get("IsTruncated"):
            raise ValueError("Product object listing truncated")
        return result.get("Contents", [])

    def object(self, obj):
        identity = hashlib.sha256((obj["Key"] + obj["ETag"]).encode()).hexdigest()
        path = self.cache / identity
        cached = path.exists() and path.stat().st_size == obj["Size"]
        if not cached:
            if obj["Size"] > self.budget - self.bytes:
                raise ValueError("Object exceeds remaining run transfer budget")
            print(
                f"Downloading {Path(obj['Key']).name}: {obj['Size'] / 1e6:.1f} MB",
                flush=True,
            )
            response = self.s3.get_object(Bucket="eodata", Key=obj["Key"])
            with response["Body"] as stream:
                size = self.read(stream, path, obj["Size"])
            if size != obj["Size"]:
                path.unlink()
                raise ValueError("Incomplete S3 object")
        self.receipts.append(
            {
                "url": "s3://eodata/" + obj["Key"],
                "etag": obj["ETag"],
                "bytes": obj["Size"],
                "cached": cached,
                "file": str(path),
            }
        )
        return path

    def catalogue(self, mission, start, *, bbox=BBOX, end=None):
        w, s, e, n = bbox
        if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
            raise ValueError("Invalid catalogue bounds")
        points = f"{w} {s},{e} {s},{e} {n},{w} {n},{w} {s}"
        product_filter = (
            "contains(Name,'IW_GRDH') and contains(Name,'COG.SAFE')"
            if mission == "SENTINEL-1"
            else "contains(Name,'MSIL2A')"
        )
        query = (
            f"Collection/Name eq '{mission}' and {product_filter} and "
            f"ContentDate/Start ge {start} and "
            f"OData.CSC.Intersects(area=geography'SRID=4326;POLYGON(({points}))')"
        )
        if end is not None:
            query += f" and ContentDate/Start lt {end}"
        params = {
            "$filter": query,
            "$orderby": "ContentDate/Start desc",
            "$top": "100",
            "$expand": "Attributes",
        }
        url, products = CATALOGUE, []
        for _ in range(5):
            page = json.loads(self.http(url, params=params).read_bytes())
            products.extend(page["value"])
            url = page.get("@odata.nextLink")
            if not url:
                return products
            if not url.startswith(CATALOGUE + "?"):
                raise ValueError("Unexpected catalogue pagination URL")
            params = None
        raise ValueError(
            "Catalogue query exceeded five pages; narrow the time interval"
        )


def validate_portwatch(data):
    if "error" in data:
        raise ValueError("PortWatch API returned an error")
    rows = [feature["attributes"] for feature in data["features"]]
    if not rows:
        raise ValueError("PortWatch returned no Hormuz observations")
    for row in rows:
        date.fromisoformat(row["date"])
        if row["portid"] != "chokepoint6":
            raise ValueError("Unexpected chokepoint")
        for field in ("n_tanker", "n_total"):
            value = row[field]
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("Invalid vessel count")
    return rows


def portwatch(client):
    data = json.loads(
        client.http(
            PORTWATCH,
            params={
                "f": "json",
                "where": "portid = 'chokepoint6'",
                "outFields": "date,portid,portname,n_tanker,n_total",
                "returnGeometry": "false",
                "orderByFields": "date DESC",
                "resultRecordCount": "35",
            },
        ).read_bytes()
    )
    rows = validate_portwatch(data)
    if len({r["date"] for r in rows}) != len(rows):
        raise ValueError("Duplicate PortWatch observation dates")
    return sorted(rows, key=lambda r: r["date"])


def gfw(client, now):
    token = client.env.get("GFW_API_TOKEN")
    if not token:
        raise ValueError("GFW_API_TOKEN is missing")
    # Leave three complete days for publication; returned dates remain authoritative.
    end = now.date() - timedelta(days=3)
    start = end - timedelta(days=14)
    params = {
        "datasets[0]": "public-global-presence:latest",
        "date-range": f"{start},{end}",
        "format": "JSON",
        "temporal-resolution": "DAILY",
        "group-by": "FLAG",
        "spatial-aggregation": "true",
        "spatial-resolution": "LOW",
    }
    path = client.http(GFW, params=params, payload={"geojson": POLYGON}, token=token)
    data = json.loads(path.read_bytes())
    if data.get("nextOffset") is not None:
        raise ValueError("GFW report is paginated; refusing a partial aggregate")
    if "entries" not in data:
        raise ValueError("Unexpected GFW report format")
    return {"requested_start": str(start), "requested_end": str(end), "report": data}


def ukmto(client):
    from bs4 import BeautifulSoup

    page = client.http(UKMTO)
    soup = BeautifulSoup(page.read_bytes(), "html.parser")
    for tag in soup(["script", "style", "nav", "footer"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    links = [
        {
            "title": a.get_text(" ", strip=True),
            "url": urllib.parse.urljoin(UKMTO, a["href"]),
        }
        for a in soup.select("a[href]")
        if ".pdf" in a["href"].lower()
    ]
    return {
        "url": UKMTO,
        "text": text,
        "links": links,
        "status": "reports_available" if links else "manual_review_required",
        "caveat": "A page without rendered reports is not evidence of no incidents.",
    }
