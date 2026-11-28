"""Dated clean/annotated context PNGs from existing imagery; no new scene requests."""

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image, ImageDraw
from rasterio.warp import transform

from acquire import BBOX, ROOT, Client, write_json
from imagery import CRS, Grid, warp, water_mask

LAND = (24, 34, 43)
MISSING = (90, 48, 60)


def pixel(grid, lon, lat):
    x, y = transform("EPSG:4326", CRS, [lon], [lat])
    col, row = ~grid.transform @ (x[0], y[0])
    return col, row


def locate(grid, candidate):
    x, y = grid.transform @ (candidate["col"] + 0.5, candidate["row"] + 0.5)
    lon, lat = transform(CRS, "EPSG:4326", [x], [y])
    return lon[0], lat[0]


def framed(image, title, footer):
    canvas = Image.new(
        "RGB", (image.width, image.height + max(96, 62 + 18 * len(footer))), "white"
    )
    canvas.paste(image, (0, 38))
    draw = ImageDraw.Draw(canvas)
    draw.text((12, 10), title, fill="black", font_size=17)
    for i, line in enumerate(footer):
        draw.text((12, image.height + 45 + i * 18), line, fill="black", font_size=13)
    return canvas


def detail(result, candidate, output, *, label="Screening candidate"):
    """Reusable evidence card; preserves the original crop and run-scoped ID."""
    grid = Grid(tuple(result["bbox"]))
    lon, lat = locate(grid, candidate)
    image = Image.open(Path(result["directory"]) / candidate["image"]).convert("RGB")
    image = image.resize((640, 640), Image.Resampling.NEAREST)
    identifier = f"T{result['tile']:03}:C{candidate['id']:03}"
    title = f"{identifier} | {label}"
    footer = [
        f"{result['acquired_at'][:19]} UTC | {lat:.5f} N, {lon:.5f} E | 1.28 km crop",
        f"Sentinel-1 | product {result['id']}",
    ]
    framed(image, title, footer).save(output)
    return {
        "id": identifier,
        "product_id": result["id"],
        "acquired_at": result["acquired_at"],
        "longitude": lon,
        "latitude": lat,
        "source_crop": str(Path(result["directory"]) / candidate["image"]),
        "image": str(output),
        "label": label,
    }


def annotate(image, grid, candidates, scale):
    draw = ImageDraw.Draw(image)
    for c in candidates:
        x, y = (c["col"] + 0.5) * scale, (c["row"] + 0.5) * scale
        radius = 32 * scale  # Original 64-pixel candidate review window.
        draw.rectangle(
            (x - radius, y - radius, x + radius, y + radius), outline="#ffcf66", width=1
        )
        draw.text(
            (x + radius + 2, y),
            f"C{c['id']:03}",
            fill="#ffcf66",
            font_size=11,
            stroke_width=1,
            stroke_fill="black",
        )


def render(report, directory, client):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    region = Grid(BBOX, 200)
    regional_water = water_mask(client, region)
    index = {
        "source_generated_at": report["generated_at"],
        "tiles": [],
        "note": "IDs are scoped to source acquisition/run; optical overlays are radar locations, not optical detections.",
    }
    radars = {r["tile"]: r for r in report["radar"]}
    for kind in ("radar", "optical"):
        mosaic = np.zeros((*region.shape, 3), dtype=np.uint8)
        mosaic[:] = LAND
        mosaic[regional_water] = MISSING
        for result in report[kind]:
            grid = Grid(tuple(result["bbox"]))
            source = Path(result["directory"])
            water = water_mask(client, grid)
            if kind == "radar":
                with rasterio.open(source / "sigma0.tif") as ds:
                    power = ds.read(1)
                grey = np.uint8(
                    np.clip((10 * np.log10(np.maximum(power, 1e-8)) + 30) / 35, 0, 1)
                    * 255
                )
                rgb = np.repeat(grey[:, :, None], 3, axis=2)
                rgb[~water] = LAND
                rgb[water & (power == 0)] = MISSING
            else:
                rgb = np.asarray(
                    Image.open(source / "optical-full.png").convert("RGB")
                ).copy()
            if rgb.shape[:2] != grid.shape:
                raise ValueError("Context image and geospatial grid dimensions differ")
            regional = np.stack(
                [
                    warp(
                        rgb[:, :, i], grid.transform, CRS, categorical=True, grid=region
                    )
                    for i in range(3)
                ],
                axis=-1,
            )
            # Projected tile rectangles overlap; clip to the named geographic tile.
            from rasterio.features import geometry_mask
            from rasterio.warp import transform_geom

            inside = geometry_mask(
                [transform_geom("EPSG:4326", CRS, grid.polygon)],
                region.shape,
                region.transform,
                invert=True,
            )
            mosaic[inside & regional_water] = regional[inside & regional_water]
            tile = result["tile"]
            radar = radars.get(tile)
            candidates = radar["candidates"] if radar else []
            im = Image.fromarray(rgb)
            im.thumbnail((2000, 2000))
            scale = im.width / grid.shape[1]
            w, s, e, n = result["bbox"]
            footer = [
                f"W {w:.4f} | S {s:.4f} | E {e:.4f} | N {n:.4f} degrees (WGS84 extent)",
                "Dark blue: mapped land. Burgundy: no coverage. Coastal water retained; IDs/coordinates: index.json.",
            ]
            title = f"T{tile:03} {kind.upper()} | {result['acquired_at']} | 20 m source grid"
            stem = f"T{tile:03}-{kind}"
            framed(im, title, footer).save(directory / (stem + "-clean.png"))
            marked = im.copy()
            annotate(marked, grid, candidates, scale)
            if kind == "optical" and radar:
                footer[1] = (
                    f"Boxes: RADAR locations from {radar['acquired_at'][:16]} UTC; not optical identifications."
                )
            else:
                footer[1] = (
                    "Boxes: original candidate crop windows; C IDs unchanged. Candidates are not confirmed vessels."
                )
            framed(marked, title, footer).save(directory / (stem + "-annotated.png"))
            index["tiles"].append(
                {
                    "tile": tile,
                    "sensor": kind,
                    "product_id": result["id"],
                    "acquired_at": result["acquired_at"],
                    "bbox": result["bbox"],
                    "source_directory": str(source),
                    "clean": stem + "-clean.png",
                    "annotated": stem + "-annotated.png",
                    "references": [
                        {
                            "id": f"T{tile:03}:C{c['id']:03}",
                            "source_product_id": radar["id"],
                            "source_acquired_at": radar["acquired_at"],
                            "lon_lat": locate(grid, c),
                            "crop": str(Path(radar["directory"]) / c["image"]),
                        }
                        for c in candidates
                    ],
                }
            )
        im = Image.fromarray(mosaic)
        im.thumbnail((2200, 2200))
        scale = im.width / region.shape[1]
        footer = [
            "Kharg-Hormuz | 49.8-56.8 E, 25.8-29.6 N | Mixed acquisition dates; not a simultaneous scene.",
            "Dark blue: masked land. Burgundy: no coverage. Tile labels link to T### detail views.",
        ]
        framed(
            im,
            f"{kind.upper()} regional context | source run {report['generated_at']}",
            footer,
        ).save(directory / f"regional-{kind}-clean.png")
        marked = im.copy()
        draw = ImageDraw.Draw(marked)
        for result in report[kind]:
            w, s, e, n = result["bbox"]
            corners = [
                pixel(region, x, y) for x, y in [(w, s), (e, s), (e, n), (w, n), (w, s)]
            ]
            draw.line(
                [(x * scale, y * scale) for x, y in corners], fill="#ffcf66", width=1
            )
            x, y = pixel(region, (w + e) / 2, (s + n) / 2)
            draw.text(
                (x * scale, y * scale),
                f"T{result['tile']:03}\n{result['acquired_at'][5:10]}",
                fill="#ffcf66",
                font_size=13,
                stroke_width=1,
                stroke_fill="black",
            )
        framed(
            marked,
            f"{kind.upper()} regional context | tile outlines and acquisition dates",
            footer,
        ).save(directory / f"regional-{kind}-annotated.png")
    write_json(directory / "index.json", index)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "latest/evidence.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = render(json.loads(args.manifest.read_text()), args.output, Client())
    print(f"{len(result['tiles'])} sensor/tile pairs rendered to {args.output}")


if __name__ == "__main__":
    main()
