"""Water-only Sentinel review: calibrated radar candidates and optical context."""

import hashlib
import io
import math
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import rasterio
import shapefile
from PIL import Image, ImageDraw
from rasterio.control import GroundControlPoint
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.transform import GCPTransformer, from_origin
from rasterio.warp import reproject, transform_bounds, transform_geom
from rasterio.windows import Window
from scipy import ndimage
from scipy.interpolate import interp1d
from shapely.geometry import box, mapping, shape

from acquire import BBOX

RESOLUTION = 20
CRS = "EPSG:32639"


@dataclass
class Grid:
    bbox: tuple
    resolution: int = RESOLUTION
    crs: str = CRS

    def __post_init__(self):
        west, south, east, north = transform_bounds("EPSG:4326", self.crs, *self.bbox)
        west = math.floor(west / self.resolution) * self.resolution
        north = math.ceil(north / self.resolution) * self.resolution
        self.transform = from_origin(west, north, self.resolution, self.resolution)
        self.shape = (
            math.ceil((north - south) / self.resolution),
            math.ceil((east - west) / self.resolution),
        )

    @property
    def polygon(self):
        w, s, e, n = self.bbox
        return {
            "type": "Polygon",
            "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
        }


def tiles():
    for west in np.arange(BBOX[0], BBOX[2], 0.7):
        for south in np.arange(BBOX[1], BBOX[3], 0.7):
            yield Grid(
                (
                    round(west, 5),
                    round(south, 5),
                    min(round(west + 0.7, 5), BBOX[2]),
                    min(round(south + 0.7, 5), BBOX[3]),
                )
            )


def warp(
    source, src_transform=None, src_crs=None, gcps=None, categorical=False, *, grid
):
    result = np.zeros(grid.shape, dtype=np.uint8 if categorical else np.float32)
    reproject(
        source,
        result,
        src_transform=src_transform,
        src_crs=src_crs,
        gcps=gcps,
        dst_transform=grid.transform,
        dst_crs=grid.crs,
        src_nodata=0,
        dst_nodata=0,
        resampling=Resampling.nearest if categorical else Resampling.bilinear,
        num_threads=2,
    )
    return result


COAST_URL = (
    "https://github.com/GenericMappingTools/gshhg-gmt/releases/download/2.3.7/"
    "gshhg-shp-2.3.7.zip"
)
COAST_SHA256 = "8dbbe7e071e77e9e75f2d639239099ebca8d5c16d6a07df8169729d49f15cf41"


@lru_cache(maxsize=2)
def coastal_land(archive, buffer_m=0):
    """Mapped land for imagery; optional offshore-screen exclusion in metres."""
    if hashlib.sha256(archive.read_bytes()).hexdigest() != COAST_SHA256:
        raise ValueError("GSHHG archive checksum mismatch")
    region = box(BBOX[0] - 0.1, BBOX[1] - 0.1, BBOX[2] + 0.1, BBOX[3] + 0.1)
    polygons = []
    with zipfile.ZipFile(archive) as bundle:
        prefix = "GSHHS_shp/h/GSHHS_h_L1"
        with shapefile.Reader(
            **{
                ext: io.BytesIO(bundle.read(prefix + "." + ext))
                for ext in ("shp", "shx", "dbf")
            }
        ) as reader:
            for feature in reader.iterShapes(bbox=region.bounds):
                land = shape(feature.__geo_interface__).intersection(region)
                if not land.is_empty:
                    projected = shape(transform_geom("EPSG:4326", CRS, mapping(land)))
                    polygons.append(
                        mapping(projected.buffer(buffer_m) if buffer_m else projected)
                    )
    if not polygons:
        raise ValueError("No coastline polygons found for research region")
    return polygons


def water_mask(client, grid, *, buffer_m=0):
    archive = client.http(COAST_URL, ttl=365 * 86400, limit=200 * 1024**2)
    ocean = geometry_mask(coastal_land(archive, buffer_m), grid.shape, grid.transform)
    inside = geometry_mask(
        [transform_geom("EPSG:4326", CRS, grid.polygon)],
        grid.shape,
        grid.transform,
        invert=True,
    )
    return ocean & inside


def lut(root, vector_tag, value_tag, rows, cols):
    vectors = root.findall(".//" + vector_tag)
    lines = [int(v.findtext("line")) for v in vectors]
    if len(lines) < 2 or np.any(np.diff(lines) <= 0):
        raise ValueError("Invalid calibration/noise line coordinates")
    values = [
        np.interp(
            cols,
            np.fromstring(v.findtext("pixel"), sep=" "),
            np.fromstring(v.findtext(value_tag), sep=" "),
        )
        for v in vectors
    ]
    return interp1d(
        lines, np.array(values, dtype=np.float32), axis=0, bounds_error=True
    )(rows).astype(np.float32)


def calibrate(amplitude, calibration, noise, rows, cols, already_denoised):
    power = amplitude.astype(np.float32) ** 2
    valid = amplitude != 0
    if not already_denoised:
        thermal = lut(noise, "noiseRangeVector", "noiseRangeLut", rows, cols)
        azimuth = np.full(power.shape, np.nan, dtype=np.float32)
        for vector in noise.findall(".//noiseAzimuthVector"):
            r = (rows >= int(vector.findtext("firstAzimuthLine"))) & (
                rows <= int(vector.findtext("lastAzimuthLine"))
            )
            c = (cols >= int(vector.findtext("firstRangeSample"))) & (
                cols <= int(vector.findtext("lastRangeSample"))
            )
            factors = np.interp(
                rows[r],
                np.fromstring(vector.findtext("line"), sep=" "),
                np.fromstring(vector.findtext("noiseAzimuthLut"), sep=" "),
            )
            azimuth[np.ix_(r, c)] = factors[:, None]
        if not np.isfinite(azimuth[valid]).all():
            raise ValueError("Noise annotation does not cover valid image samples")
        power -= thermal * azimuth
    sigma = lut(calibration, "calibrationVector", "sigmaNought", rows, cols)
    if np.any(sigma <= 0):
        raise ValueError("Non-positive calibration coefficient")
    power /= sigma**2
    power[~valid] = 0
    return power, valid.astype(np.uint8)


def radar_grid(client, product, grid):
    objects = client.objects(product)

    def asset(fragment):
        matches = [o for o in objects if fragment in o["Key"] and "-vv-" in o["Key"]]
        if len(matches) != 1:
            raise ValueError(f"Expected one VV asset: {fragment}")
        return client.object(matches[0])

    calibration = ET.parse(asset("/annotation/calibration/calibration-")).getroot()
    noise = ET.parse(asset("/annotation/calibration/noise-")).getroot()
    annotation = ET.parse(asset("/annotation/s1")).getroot()
    correction = annotation.findtext(".//thermalNoiseCorrectionPerformed")
    if correction not in ("true", "false"):
        raise ValueError("Unknown thermal-noise correction status")
    with rasterio.open(asset("/measurement/")) as ds:
        gcps, crs = ds.gcps
        if crs != rasterio.crs.CRS.from_epsg(4326) or len(gcps) < 6:
            raise ValueError("Expected geographic GCPs")
        # Densify the AOI boundary before mapping it to curved radar image coordinates.
        x = np.linspace(grid.bbox[0], grid.bbox[2], 30)
        y = np.linspace(grid.bbox[1], grid.bbox[3], 30)
        xs = np.r_[x, x, np.full(30, grid.bbox[0]), np.full(30, grid.bbox[2])]
        ys = np.r_[np.full(30, grid.bbox[1]), np.full(30, grid.bbox[3]), y, y]
        with GCPTransformer(gcps) as transformer:
            rr, cc = transformer.rowcol(xs, ys)
        r0, r1 = max(0, min(rr) - 30), min(ds.height, max(rr) + 31)
        c0, c1 = max(0, min(cc) - 30), min(ds.width, max(cc) + 31)
        if r0 >= r1 or c0 >= c1:
            raise ValueError("Scene does not intersect the pilot grid")
        amplitude = ds.read(1, window=Window(c0, r0, c1 - c0, r1 - r0))
        power, valid = calibrate(
            amplitude,
            calibration,
            noise,
            np.arange(r0, r1),
            np.arange(c0, c1),
            correction == "true",
        )
        shifted = [
            GroundControlPoint(row=g.row - r0, col=g.col - c0, x=g.x, y=g.y, z=0)
            for g in gcps
        ]
        return (
            warp(power, src_crs=crs, gcps=shifted, grid=grid),
            warp(valid, src_crs=crs, gcps=shifted, categorical=True, grid=grid).astype(
                bool
            ),
        )


def detect(power, water, valid, ratio=10, outer=41, guard=15):
    """CA-CFAR-style candidate extraction. Ratio is not a calibrated false-alarm rate."""
    good = water & valid & np.isfinite(power)
    # Require the complete training window to be water and valid image data.
    eligible = ndimage.minimum_filter(good, size=outer, mode="constant", cval=0)
    samples = np.where(good, np.maximum(power, 0), 0)
    background = (
        ndimage.uniform_filter(samples, outer, mode="constant") * outer**2
        - ndimage.uniform_filter(samples, guard, mode="constant") * guard**2
    )
    background /= outer**2 - guard**2
    hits = eligible & (power > np.maximum(background * ratio, 10 ** (-15 / 10)))
    labels, _ = ndimage.label(ndimage.binary_dilation(hits), structure=np.ones((3, 3)))
    candidates = []
    for label, region in enumerate(ndimage.find_objects(labels), 1):
        if region is None:
            continue
        member = (labels[region] == label) & hits[region]
        rr, cc = np.nonzero(member)
        if len(rr) < 3:
            continue
        height, width = np.ptp(rr) + 1, np.ptp(cc) + 1
        if not 3 <= max(height, width) <= 40:
            continue
        row, col = (
            float(rr.mean() + region[0].start),
            float(cc.mean() + region[1].start),
        )
        candidates.append(
            {
                "id": len(candidates) + 1,
                "row": row,
                "col": col,
                "bright_pixels": len(rr),
                "response_extent_m": int(max(height, width) * RESOLUTION),
                "peak_sigma0_db": round(
                    float(10 * np.log10(power[region][member].max())), 1
                ),
            }
        )
    return candidates, eligible


def radar_review(client, product, water, directory, grid):
    power, valid = radar_grid(client, product, grid)
    offshore = water_mask(client, grid, buffer_m=300)
    candidates, eligible = detect(power, offshore, valid)
    db = 10 * np.log10(np.maximum(power, 1e-8))
    grey = np.uint8(np.clip((db + 30) / 35, 0, 1) * 255)
    image = Image.fromarray(grey).convert("RGB")
    rgb = np.asarray(image).copy()
    rgb[~water] = [24, 34, 43]
    rgb[water & ~valid] = [90, 48, 60]
    image = Image.fromarray(rgb)
    overview = image.copy()
    draw = ImageDraw.Draw(overview)
    directory.mkdir(parents=True, exist_ok=True)
    for item in candidates:
        x, y = int(item["col"]), int(item["row"])
        crop = image.crop((x - 32, y - 32, x + 32, y + 32)).resize(
            (256, 256), Image.Resampling.NEAREST
        )
        filename = f"candidate-{item['id']:03d}.png"
        crop.save(directory / filename)
        item["image"] = filename
        draw.rectangle((x - 14, y - 14, x + 14, y + 14), outline="#ffcf66", width=3)
        draw.text((x + 16, y), str(item["id"]), fill="#ffcf66", font_size=28)
    overview.thumbnail((1400, 1400))
    overview.save(directory / "overview.png")
    with rasterio.open(
        directory / "sigma0.tif",
        "w",
        driver="GTiff",
        height=grid.shape[0],
        width=grid.shape[1],
        count=1,
        dtype="float32",
        crs=CRS,
        transform=grid.transform,
        compress="deflate",
        nodata=0,
    ) as ds:
        ds.write(np.where(water & valid, power, 0).astype(np.float32), 1)
    result = {
        "bbox": grid.bbox,
        "product": product["Name"],
        "id": product["Id"],
        "acquired_at": product["ContentDate"]["Start"],
        "published_at": product["PublicationDate"],
        "water_coverage_fraction": round(float((water & valid).sum() / water.sum()), 4),
        "searched_water_km2": round(float(eligible.sum() * RESOLUTION**2 / 1e6), 2),
        "coastal_water_context_km2": round(
            float((water & ~offshore & valid).sum() * grid.resolution**2 / 1e6), 2
        ),
        "coastal_classification": "Retained in imagery; not classified by the offshore detector. Requires infrastructure-aware review.",
        "candidate_count": len(candidates),
        "candidates": candidates,
        "method": "Sigma0 calibration; annotated thermal noise removal; GCP ocean geolocation; 20 m grid; all mapped coastal water retained in imagery; offshore detector retains 300 m coast exclusion plus complete training windows; local 10x clutter threshold with -15 dB floor.",
        "limitations": "Unvalidated candidates, not ship counts or identities. Radar response size is not hull length. GCP geolocation is not precision terrain correction. No incident classifier.",
    }
    return result


def optical_review(client, product, water, directory, grid):
    objects = client.objects(product)

    def band(suffix):
        matches = [o for o in objects if o["Key"].endswith(suffix)]
        if len(matches) != 1:
            raise ValueError(f"Expected one optical asset: {suffix}")
        return client.object(matches[0])

    with rasterio.open(band("_TCI_10m.jp2")) as ds:
        rgb = np.stack(
            [
                warp(rasterio.band(ds, i), ds.transform, ds.crs, grid=grid)
                for i in (1, 2, 3)
            ],
            axis=-1,
        )
    with rasterio.open(band("_SCL_20m.jp2")) as ds:
        scl = warp(
            rasterio.band(ds, 1), ds.transform, ds.crs, categorical=True, grid=grid
        )
    valid = (scl != 0) & water
    cloud = np.isin(scl, [3, 8, 9, 10]) & valid
    rgb[~water] = [24, 34, 43]
    rgb[water & ~valid] = [90, 48, 60]
    directory.mkdir(parents=True, exist_ok=True)
    image = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))
    image.save(directory / "optical-full.png")
    image.thumbnail((1400, 1400))
    image.save(directory / "overview.png")
    result = {
        "bbox": grid.bbox,
        "product": product["Name"],
        "id": product["Id"],
        "acquired_at": product["ContentDate"]["Start"],
        "water_coverage_fraction": round(float(valid.sum() / water.sum()), 4),
        "cloud_shadow_fraction_of_observed_water": round(
            float(cloud.sum() / max(1, valid.sum())), 4
        ),
        "method": "20 m true-colour review image; scene classification cloud/shadow summary.",
        "limitations": "Optical review only; smoke, fire and oil slicks are not automatically classified. Dark red indicates missing coverage.",
    }
    return result


def regional_overview(client, results, directory):
    """A dated mosaic for navigation, not a simultaneous vessel-count image."""
    from rasterio.warp import transform

    grid = Grid(BBOX, 200)
    water = water_mask(client, grid)
    rgb = np.zeros((*grid.shape, 3), dtype=np.uint8)
    rgb[:] = [24, 34, 43]
    rgb[water] = [90, 48, 60]
    for result in results:
        with rasterio.open(result["directory"] + "/sigma0.tif") as ds:
            power = warp(rasterio.band(ds, 1), ds.transform, ds.crs, grid=grid)
        valid = (power != 0) & water
        grey = np.uint8(
            np.clip((10 * np.log10(np.maximum(power, 1e-8)) + 30) / 35, 0, 1) * 255
        )
        rgb[valid] = np.repeat(grey[valid, None], 3, axis=1)
    image = Image.fromarray(rgb)
    draw = ImageDraw.Draw(image)
    for result in results:
        w, s, e, n = result["bbox"]
        xx, yy = transform("EPSG:4326", CRS, [(w + e) / 2], [(s + n) / 2])
        col, row = ~grid.transform * (xx[0], yy[0])
        draw.text(
            (col, row),
            f"{result['tile']} · {result['acquired_at'][:10]}",
            fill="#ffcf66",
            font_size=18,
        )
    for name, lon, lat in [("Kharg Island", 50.33, 29.24), ("Hormuz", 56.4, 26.5)]:
        xx, yy = transform("EPSG:4326", CRS, [lon], [lat])
        col, row = ~grid.transform * (xx[0], yy[0])
        draw.text((col, row), name, fill="#8bd9ff", font_size=30)
    image.thumbnail((1800, 1800))
    image.save(directory / "overview.png")
