"""Fixed-site terminal evidence; all acquisitions, no offshore detector or land mask."""

import argparse
import fcntl
import hashlib
import json
from datetime import UTC, date, datetime, timedelta

import numpy as np
import rasterio
from PIL import Image, ImageDraw
from rasterio.warp import transform
from shapely.geometry import box, shape

from acquire import ROOT, Client, utc, write_json
from imagery import Grid, radar_grid, warp
from views import framed

SITES = json.loads((ROOT / "terminals.json").read_text())


def observations(products, bbox):
    """Keep partial footprints; collapse only reprocessing of the same acquisition/tile."""
    unique = {}
    for p in products:
        if not shape(p["GeoFootprint"]).intersects(box(*bbox)):
            continue
        # S2 tiles can overlap; retain both. S1 slices remain distinct.
        parts = p["Name"].split("_")
        identity = (
            p["ContentDate"]["Start"],
            parts[0],
            next(
                (part for part in parts if part.startswith("T") and len(part) == 6), ""
            ),
            p["ContentDate"]["End"],
        )
        if (
            identity not in unique
            or p["PublicationDate"] > unique[identity]["PublicationDate"]
        ):
            unique[identity] = p
    return sorted(unique.values(), key=lambda p: (p["ContentDate"]["Start"], p["Id"]))


def optical(client, product, grid):
    objects = client.objects(product)

    def asset(suffix):
        matches = [o for o in objects if o["Key"].endswith(suffix)]
        if len(matches) != 1:
            raise ValueError(f"Expected one asset: {suffix}")
        return client.object(matches[0])

    with rasterio.open(asset("_TCI_10m.jp2")) as ds:
        rgb = np.stack(
            [
                warp(rasterio.band(ds, i), ds.transform, ds.crs, grid=grid)
                for i in (1, 2, 3)
            ],
            axis=-1,
        )
    with rasterio.open(asset("_SCL_20m.jp2")) as ds:
        scl = warp(
            rasterio.band(ds, 1), ds.transform, ds.crs, categorical=True, grid=grid
        )
    valid = scl != 0
    clear = valid & ~np.isin(scl, [1, 3, 8, 9, 10, 11])
    return np.clip(rgb, 0, 255).astype(np.uint8), valid, clear


def render(client, product, site, sensor, directory):
    grid = Grid(tuple(site["bbox"]), 10, site["crs"])
    if sensor == "optical":
        rgb, valid, clear = optical(client, product, grid)
    else:
        power, valid = radar_grid(client, product, grid)
        grey = np.uint8(
            np.clip((10 * np.log10(np.maximum(power, 1e-8)) + 30) / 35, 0, 1) * 255
        )
        rgb = np.repeat(grey[:, :, None], 3, axis=2)
        clear = valid
    rgb[~valid] = [90, 48, 60]
    directory.mkdir(parents=True, exist_ok=True)
    image = Image.fromarray(rgb)
    image.save(directory / "native.png")
    np.savez_compressed(directory / "coverage.npz", valid=valid, clear=clear)
    # Enlarging preserves samples; no generated imagery or sharpening.
    scale = max(1, min(3, 1200 / image.width))
    image = image.resize(
        (round(image.width * scale), round(image.height * scale)),
        Image.Resampling.NEAREST,
    )
    footer = [
        f"WGS84 W,S,E,N: {', '.join(f'{v:.5f}' for v in site['bbox'])} | north up",
        f"{sensor} | {product['ContentDate']['Start']} | {grid.resolution} m grid",
        f"Product: {product['Id']}",
        "Terminal context; land/infrastructure retained. Boxes locate review areas, not detections.",
    ]
    framed(image, site["name"], footer).save(directory / "clean.png")
    marked = image.copy()
    draw = ImageDraw.Draw(marked)
    for region in site["regions"]:
        w, s, e, n = region["bbox"]
        xx, yy = transform("EPSG:4326", grid.crs, [w, e], [n, s])
        points = [(~grid.transform @ (x, y)) for x, y in zip(xx, yy)]
        x0, x1 = sorted(p[0] * scale for p in points)
        y0, y1 = sorted(p[1] * scale for p in points)
        draw.rectangle((x0, y0, x1, y1), outline="#ffcf66", width=2)
        draw.text(
            (x0, y0),
            region["id"],
            fill="#ffcf66",
            stroke_width=1,
            stroke_fill="black",
            font_size=15,
        )
    framed(marked, site["name"], footer).save(directory / "annotated.png")
    return {
        "valid_fraction": float(valid.mean()),
        "clear_fraction": float(clear.mean()) if sensor == "optical" else None,
        "directory": str(directory),
        "grid": {
            "crs": grid.crs,
            "resolution": grid.resolution,
            "transform": list(grid.transform)[:6],
        },
    }


def collect(client, start, end, directory, sites=None, sensors=("radar", "optical")):
    sites = sites or SITES
    report = {
        "generated_at": utc(),
        "start": start,
        "end_exclusive": end,
        "sites": sites,
        "observations": [],
        "errors": {},
        "catalogues": {},
    }
    code_hash = hashlib.sha256(
        b"".join(
            (ROOT / name).read_bytes()
            for name in [
                "terminals.py",
                "terminals.json",
                "imagery.py",
                "acquire.py",
                "views.py",
                "uv.lock",
            ]
        )
    ).hexdigest()
    report["processing_sha256"] = code_hash
    directory.mkdir(parents=True, exist_ok=True)
    # Let failures stop the invocation. The checkpoint names the failed operation;
    # successful processed scenes remain reusable on explicit retry.
    operation = "initialise"
    try:
        for site in sites:
            for sensor in sensors:
                operation = f"{site['id']} {sensor} catalogue"
                products = client.catalogue(
                    "SENTINEL-1" if sensor == "radar" else "SENTINEL-2",
                    start,
                    bbox=site["bbox"],
                    end=end,
                )
                report["catalogues"][operation] = products
                selected = observations(products, site["bbox"])
                if not selected:
                    report["errors"][operation] = (
                        "No acquisitions in requested interval"
                    )
                for p in selected:
                    operation = f"{site['id']} {sensor} {p['Id']}"
                    print(operation, flush=True)
                    key = hashlib.sha256(
                        (code_hash + site["id"] + p["Id"]).encode()
                    ).hexdigest()[:24]
                    output = ROOT / "cache" / "terminals" / key
                    result_file = output / "result.json"
                    if result_file.exists():
                        result = json.loads(result_file.read_text())
                    else:
                        before = len(client.receipts)
                        result = render(client, p, site, sensor, output)
                        result["inputs"] = client.receipts[before:]
                        write_json(result_file, result)
                    report["observations"].append(
                        {
                            "id": f"{site['id']}:{p['Id']}",
                            "site": site["id"],
                            "sensor": sensor,
                            "product_id": p["Id"],
                            "product_name": p["Name"],
                            "acquired_at": p["ContentDate"]["Start"],
                            "attributes": p["Attributes"],
                            "review_status": "unreviewed",
                            **result,
                        }
                    )
                    write_json(directory / "evidence.json", report)
    except Exception as error:
        report["errors"][operation] = str(error)
        raise
    finally:
        report["download_bytes"] = client.bytes
        report["receipts"] = client.receipts
        write_json(directory / "evidence.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument(
        "--end", type=date.fromisoformat, required=True, help="Exclusive UTC date"
    )
    parser.add_argument("--sites", nargs="+", choices=[s["id"] for s in SITES])
    parser.add_argument(
        "--sensors",
        nargs="+",
        choices=["radar", "optical"],
        default=["radar", "optical"],
    )
    args = parser.parse_args()
    if not 0 < (args.end - args.start).days <= 62 or args.end > datetime.now(
        UTC
    ).date() + timedelta(days=1):
        parser.error(
            "Use a positive window of at most 62 days, ending no later than tomorrow UTC"
        )
    with (ROOT / ".refresh.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        directory = (
            ROOT / "terminal-runs" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        )
        report = collect(
            Client(),
            f"{args.start}T00:00:00.000Z",
            f"{args.end}T00:00:00.000Z",
            directory,
            [s for s in SITES if not args.sites or s["id"] in args.sites],
            tuple(args.sensors),
        )
        print(directory / "evidence.json")
        return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
