"""On-demand, tiled research refresh. Run: uv run python refresh.py"""

import fcntl
import hashlib
import json
import urllib.error
from datetime import UTC, datetime, timedelta

from botocore.exceptions import BotoCoreError, ClientError
from rasterio.errors import RasterioError
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom
from shapely.geometry import shape

import acquire
import imagery
from acquire import ROOT, Client, write_json
from brief import render
from terminals import collect as collect_terminals
from views import render as render_views


def select_product(products, grid, water):
    """Newest footprint covering >=80% of tile water; otherwise greatest coverage."""
    area = shape(grid.polygon)
    best, best_fraction = None, 0
    for product in products:
        footprint = product["GeoFootprint"]
        if not shape(footprint).intersects(area):
            continue
        covered = geometry_mask(
            [transform_geom("EPSG:4326", imagery.CRS, footprint)],
            grid.shape,
            grid.transform,
            invert=True,
        )
        fraction = float((covered & water).sum() / water.sum())
        if fraction >= 0.8:
            return product, fraction
        if fraction > best_fraction:
            best, best_fraction = product, fraction
    return best, best_fraction


def main():
    with (ROOT / ".refresh.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another refresh is running")
        now = datetime.now(UTC)
        directory = ROOT / "runs" / now.strftime("%Y%m%dT%H%M%S.%fZ")
        directory.mkdir(parents=True)
        client = Client()
        report = {
            "generated_at": now.isoformat(),
            "bbox": acquire.BBOX,
            "radar": [],
            "optical": [],
            "errors": {},
            "tiles": [],
        }

        def attempt(name, operation):
            print(name, flush=True)
            try:
                return operation()
            except (
                urllib.error.URLError,
                TimeoutError,
                BotoCoreError,
                ClientError,
                RasterioError,
                ValueError,
            ) as error:
                detail = (
                    f"HTTP {error.code}"
                    if isinstance(error, urllib.error.HTTPError)
                    else str(error)
                )
                report["errors"][name] = detail
                print(f"{name}: {detail}", flush=True)
                return None

        for name, operation in [
            ("portwatch", lambda: acquire.portwatch(client)),
            ("gfw", lambda: acquire.gfw(client, now)),
            ("ukmto", lambda: acquire.ukmto(client)),
        ]:
            report[name] = attempt(name, operation)
        start = (now.date() - timedelta(days=14)).isoformat() + "T00:00:00.000Z"
        catalogues = {
            kind: attempt(
                "catalogue " + kind,
                lambda mission=mission: client.catalogue(mission, start),
            )
            for kind, mission in [("radar", "SENTINEL-1"), ("optical", "SENTINEL-2")]
        }
        report["catalogue"] = catalogues
        terminal_directory = directory / "terminals"
        terminal_report = attempt(
            "Fixed-site terminal acquisitions",
            lambda: collect_terminals(
                client, start, now.isoformat(), terminal_directory
            ),
        )
        report["terminals"] = {
            "manifest": str(terminal_directory / "evidence.json"),
            "status": "acquired" if terminal_report is not None else "failed",
            "note": "Requires agent berth review before inclusion in the analyst brief.",
        }
        if terminal_report and terminal_report["errors"]:
            report["errors"]["terminal coverage"] = terminal_report["errors"]
        code_hash = hashlib.sha256(
            b"".join(
                (ROOT / name).read_bytes()
                for name in ["imagery.py", "acquire.py", "uv.lock"]
            )
        ).hexdigest()
        for number, grid in enumerate(imagery.tiles(), 1):
            coarse = imagery.Grid(grid.bbox, 200)
            coarse_water = attempt(
                f"Tile {number} water mask",
                lambda coarse=coarse: imagery.water_mask(client, coarse),
            )
            if coarse_water is None:
                continue
            if coarse_water.sum() * coarse.resolution**2 < 1e6:
                continue
            water = attempt(
                f"Tile {number} full-resolution water",
                lambda grid=grid: imagery.water_mask(client, grid),
            )
            if water is None or not water.any():
                continue
            tile = {
                "number": number,
                "bbox": grid.bbox,
                "water_km2": round(float(water.sum() * grid.resolution**2 / 1e6), 2),
            }
            report["tiles"].append(tile)
            for kind in ("radar", "optical"):
                product, fraction = select_product(
                    catalogues[kind] or [], coarse, coarse_water
                )
                tile[kind + "_planned_fraction"] = fraction
                if product is None:
                    report["errors"][f"{kind} tile {number}"] = (
                        "No intersecting product in 14-day window"
                    )
                    continue
                key = hashlib.sha256(
                    (product["Id"] + code_hash + str(grid.bbox)).encode()
                ).hexdigest()[:24]
                output = ROOT / "cache" / "processed" / key
                result_file = output / "result.json"

                def process(
                    product=product,
                    kind=kind,
                    result_file=result_file,
                    output=output,
                    water=water,
                    grid=grid,
                ):
                    if result_file.exists():
                        return json.loads(result_file.read_text())
                    before = len(client.receipts)
                    function = (
                        imagery.radar_review
                        if kind == "radar"
                        else imagery.optical_review
                    )
                    result = function(client, product, water, output, grid)
                    result["inputs"] = client.receipts[before:]
                    write_json(result_file, result)
                    return result

                result = attempt(f"{kind} tile {number}: " + product["Name"], process)
                if result is not None:
                    report[kind].append(
                        {
                            **result,
                            "tile": number,
                            "directory": str(output),
                            "water_km2": tile["water_km2"],
                        }
                    )
            # Recoverable checkpoint for long, bounded regional refreshes.
            write_json(directory / "evidence.json", report)
        report["download_bytes"] = client.bytes
        report["receipts"] = client.receipts
        report["code_sha256"] = {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in [
                "acquire.py",
                "imagery.py",
                "brief.py",
                "refresh.py",
                "views.py",
                "terminals.py",
                "terminals.json",
                "terminal_review.py",
            ]
        }
        write_json(directory / "evidence.json", report)
        attempt(
            "Regional radar overview",
            lambda: imagery.regional_overview(client, report["radar"], directory),
        )
        write_json(directory / "evidence.json", report)
        attempt(
            "Radar and optical context views",
            lambda: render_views(report, directory / "views", client),
        )
        write_json(directory / "evidence.json", report)
        render(report, directory)
        temporary = ROOT / ".latest.tmp"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(directory.relative_to(ROOT), target_is_directory=True)
        temporary.replace(ROOT / "latest")
        print(f"Brief: {directory / 'brief.txt'}", flush=True)
        print(f"Gallery: {directory / 'index.html'}", flush=True)
        return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
