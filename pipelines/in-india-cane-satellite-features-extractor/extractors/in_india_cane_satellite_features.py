"""Research-grade, leakage-safe satellite features for India's cane belt.

This module promotes the earlier catalogue feasibility check into a bounded
pixel pipeline.  It deliberately emits a *generic cropland proxy*, never a
sugarcane observation: no public, independently validated, versioned India
cane mask was found that is defensible for production use.

Sources
-------
* Districts: geoBoundaries gbOpen IND ADM2, boundary year 2021, pinned to
  commit ``9469f09``; ODbL 1.0.
* Land cover: ESA WorldCover 2021 v200, class 40 (cropland); CC BY 4.0.
* Imagery: Copernicus Sentinel-2 L2A COGs discovered through Element 84 Earth
  Search. Red/NIR are masked pixel-by-pixel with the SCL classification.

Raw reference files, STAC responses, and per-scene feature records are cached
under ``cache/in_india_cane_satellite``.  Cache keys include source/model
versions, making interrupted and repeated runs resumable and reproducible.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd
import requests

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import save_dataset  # noqa: E402

from extractors.in_india_cane_satellite_feasibility import (  # noqa: E402
    CATALOG_PROVIDER,
    MISSION_DATA_PRODUCER,
    STAC_COLLECTION,
    STAC_SEARCH_URL,
    REQUEST_TIMEOUT,
    _canonical_sha256,
    _session,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_DIR = ROOT / "cache" / "in_india_cane_satellite"

BOUNDARY_VERSION = "geoBoundaries-gbOpen-IND-ADM2-2021-9469f09"
BOUNDARY_URL = (
    "https://github.com/wmgeolab/geoBoundaries/raw/9469f09/releaseData/"
    "gbOpen/IND/ADM2/geoBoundaries-IND-ADM2.geojson"
)
BOUNDARY_SHA256 = "8bef6929fd65432e7dc775e7c44473e84efff064ebddbfd6b834e6291546db40"
BOUNDARY_LICENSE = "Open Data Commons Open Database License 1.0"
BOUNDARY_SOURCE = "Pathways Data Pvt. Ltd.; India Local Government Directory"

MASK_VERSION = "ESA_WorldCover_10m_2021_v200"
MASK_CLASS = 40
MASK_CLASS_NAME = "cropland"
MASK_SCOPE = "generic_cropland_context_not_sugarcane"
MASK_LICENSE = "Creative Commons Attribution 4.0 International (CC BY 4.0)"
MASK_TILE_TEMPLATE = (
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
    "ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
)

BHUWAN_WMS_URL = "https://bhuvan-ras2.nrsc.gov.in/mapcache?"
BHUWAN_LAYER = "p1_sugarcane_grossbiomass"
BHUWAN_CAPABILITIES_URL = (
    BHUWAN_WMS_URL + "SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.1.1"
)
BHUWAN_DOCUMENTATION_URL = (
    "https://bhuvan-app1.nrsc.gov.in/bioenergy/documents/"
    "bhuvan_jaivoorja_technical_note.pdf"
)
BHUWAN_TERMS_URL = "https://bhuvan.nrsc.gov.in/terms.php"
BHUWAN_PRIOR_VINTAGE = "multitemporal crop maps 2013-2016; biomass downscaled to 1 km"

FEATURE_SPEC_VERSION = "s2-l2a-scl-worldcover-cropland-v1"
SCL_CLEAR_LAND_CLASSES = (4, 5, 7)  # vegetation, bare soil, unclassified
SCL_REJECTED_CLASSES = (0, 1, 2, 3, 6, 8, 9, 10, 11)
DEFAULT_RESOLUTION_M = 120.0
DEFAULT_MIN_TILE_DISTRICT_CROP_COVERAGE = 0.20
DEFAULT_MIN_CLEAR_CROP_COVERAGE = 0.05
DEFAULT_HISTORY_SEASONS = 2

OUTPUT_FEATURES = "IN_INDIA_CANE_SATELLITE_PIXEL_FEATURES.csv"
OUTPUT_ANOMALIES = "IN_INDIA_CANE_SATELLITE_SEASONAL_ANOMALIES.csv"
OUTPUT_ANNUAL = "IN_INDIA_CANE_SATELLITE_ANNUAL_FEATURES.csv"
OUTPUT_QA = "IN_INDIA_CANE_SATELLITE_ADMISSION_QA.csv"
OUTPUT_SOURCES = "IN_INDIA_CANE_SATELLITE_SOURCE_MANIFEST.csv"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(
        json.dumps(_json_safe(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    )
    os.replace(temporary, path)


def download_cached(
    session: requests.Session,
    url: str,
    path: Path,
    *,
    expected_sha256: Optional[str] = None,
) -> tuple[Path, bool, str]:
    """Download atomically, reuse a verified cache, and return cache status/hash."""
    if path.exists():
        digest = _sha256_file(path)
        if expected_sha256 is None or digest == expected_sha256:
            return path, True, digest
        raise RuntimeError(f"cached source hash mismatch: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    response = session.get(url, timeout=REQUEST_TIMEOUT, stream=True)
    try:
        response.raise_for_status()
        with temporary.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)
    finally:
        response.close()
    digest = _sha256_file(temporary)
    if expected_sha256 and digest != expected_sha256:
        temporary.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded source hash mismatch: {url}")
    os.replace(temporary, path)
    return path, False, digest


def load_district_boundary(
    district: str,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    session: Optional[requests.Session] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load one real ADM2 polygon from the pinned geoBoundaries release."""
    client = session or _session()
    source_path, cache_hit, digest = download_cached(
        client,
        BOUNDARY_URL,
        cache_dir / "reference" / "geoBoundaries-IND-ADM2.geojson",
        expected_sha256=BOUNDARY_SHA256,
    )
    payload = json.loads(source_path.read_text())
    matches = [
        feature
        for feature in payload.get("features", [])
        if str(feature.get("properties", {}).get("shapeName", "")).casefold()
        == district.casefold()
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"expected one geoBoundaries ADM2 match for {district!r}; found {len(matches)}"
        )
    feature = matches[0]
    geometry = feature.get("geometry", {})
    if geometry.get("type") not in {"Polygon", "MultiPolygon"}:
        raise RuntimeError(f"invalid ADM2 geometry for {district!r}")
    properties = feature["properties"]
    if properties.get("shapeType") != "ADM2" or properties.get("shapeGroup") != "IND":
        raise RuntimeError(f"wrong boundary level/country for {district!r}")
    provenance = {
        "district": properties["shapeName"],
        "district_shape_id": properties["shapeID"],
        "boundary_version": BOUNDARY_VERSION,
        "boundary_sha256": digest,
        "boundary_cache_hit": cache_hit,
        "boundary_source_url": BOUNDARY_URL,
        "boundary_license": BOUNDARY_LICENSE,
    }
    return feature, provenance


def _coordinate_pairs(value: Any) -> Iterable[tuple[float, float]]:
    if (
        isinstance(value, list)
        and len(value) >= 2
        and isinstance(value[0], (int, float))
        and isinstance(value[1], (int, float))
    ):
        yield float(value[0]), float(value[1])
        return
    if isinstance(value, list):
        for child in value:
            yield from _coordinate_pairs(child)


def geometry_bounds(geometry: dict[str, Any]) -> tuple[float, float, float, float]:
    pairs = list(_coordinate_pairs(geometry.get("coordinates")))
    if not pairs:
        raise ValueError("geometry has no coordinates")
    xs, ys = zip(*pairs)
    return min(xs), min(ys), max(xs), max(ys)


def worldcover_tiles(geometry: dict[str, Any]) -> list[dict[str, str]]:
    """Return the immutable WorldCover 3x3-degree COGs touching a geometry."""
    west, south, east, north = geometry_bounds(geometry)
    lon_starts = range(math.floor(west / 3) * 3, math.floor((east - 1e-9) / 3) * 3 + 1, 3)
    lat_starts = range(math.floor(south / 3) * 3, math.floor((north - 1e-9) / 3) * 3 + 1, 3)
    rows = []
    for latitude in lat_starts:
        for longitude in lon_starts:
            tile = (
                f"{'N' if latitude >= 0 else 'S'}{abs(latitude):02d}"
                f"{'E' if longitude >= 0 else 'W'}{abs(longitude):03d}"
            )
            rows.append({"tile": tile, "href": MASK_TILE_TEMPLATE.format(tile=tile)})
    return rows


def cache_worldcover_tiles(
    session: requests.Session, geometry: dict[str, Any], *, cache_dir: Path
) -> list[dict[str, Any]]:
    """Cache immutable WorldCover tiles so repeated warps are local and hashed."""
    output = []
    for source in worldcover_tiles(geometry):
        path, cache_hit, digest = download_cached(
            session,
            source["href"],
            cache_dir / "reference" / Path(source["href"]).name,
        )
        output.append({
            **source,
            "local_path": str(path),
            "cache_hit": cache_hit,
            "sha256": digest,
        })
    return output


def assess_bhuvan_sugarcane_prior(
    session: requests.Session,
    geometry: dict[str, Any],
    *,
    cache_dir: Path,
) -> dict[str, Any]:
    """Pin and inspect the official Bhuvan layer without admitting it as a mask."""
    capabilities_path, capabilities_cache_hit, capabilities_hash = download_cached(
        session,
        BHUWAN_CAPABILITIES_URL,
        cache_dir / "reference" / "bhuvan-jaivoorja-wms-capabilities.xml",
    )
    try:
        root = ET.fromstring(capabilities_path.read_bytes())
    except ET.ParseError as exc:
        raise RuntimeError("invalid Bhuvan WMS GetCapabilities XML") from exc
    layer_names = {
        (element.text or "").strip()
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1] == "Name"
    }
    if BHUWAN_LAYER not in layer_names:
        raise RuntimeError(f"Bhuvan capabilities lacks {BHUWAN_LAYER}")

    west, south, east, north = geometry_bounds(geometry)
    request_parameters = {
        "SERVICE": "WMS",
        "REQUEST": "GetMap",
        "VERSION": "1.1.1",
        "LAYERS": BHUWAN_LAYER,
        "STYLES": "",
        "SRS": "EPSG:4326",
        "BBOX": f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}",
        "WIDTH": "512",
        "HEIGHT": "512",
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE",
    }
    request_json = json.dumps(request_parameters, sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(request_json.encode()).hexdigest()
    getmap_url = BHUWAN_WMS_URL + urllib.parse.urlencode(request_parameters)
    image_path, image_cache_hit, image_hash = download_cached(
        session,
        getmap_url,
        cache_dir / "reference" / f"bhuvan-{BHUWAN_LAYER}-{request_hash}.png",
    )
    import rasterio

    with rasterio.open(image_path) as image:
        if image.driver != "PNG" or image.count not in (3, 4):
            raise RuntimeError("Bhuvan GetMap was not an RGB/RGBA PNG")
        if image.count == 4:
            alpha = image.read(4)
            alpha_positive = int((alpha > 0).sum())
            alpha_opaque = int((alpha == 255).sum())
            alpha_semtransparent = int(((alpha > 0) & (alpha < 255)).sum())
        else:
            alpha_positive = image.width * image.height
            alpha_opaque = alpha_positive
            alpha_semtransparent = 0
        pixel_count = image.width * image.height
    return {
        "bhuvan_layer": BHUWAN_LAYER,
        "bhuvan_capabilities_url": BHUWAN_CAPABILITIES_URL,
        "bhuvan_capabilities_sha256": capabilities_hash,
        "bhuvan_capabilities_cache_hit": capabilities_cache_hit,
        "bhuvan_getmap_request_json": request_json,
        "bhuvan_getmap_request_sha256": request_hash,
        "bhuvan_getmap_response_sha256": image_hash,
        "bhuvan_getmap_cache_hit": image_cache_hit,
        "bhuvan_rendered_pixel_count": pixel_count,
        "bhuvan_alpha_positive_pixel_count": alpha_positive,
        "bhuvan_alpha_opaque_pixel_count": alpha_opaque,
        "bhuvan_alpha_semtransparent_pixel_count": alpha_semtransparent,
        "bhuvan_alpha_positive_fraction": alpha_positive / pixel_count,
        "bhuvan_prior_vintage": BHUWAN_PRIOR_VINTAGE,
        "bhuvan_admission_status": "REJECTED_LICENSE_RENDERED_SEMANTICS_AND_STALE_VINTAGE",
    }


def build_district_search_query(
    geometry: dict[str, Any], start_date: dt.date, end_date: dt.date, max_items: int
) -> dict[str, Any]:
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date")
    if not 1 <= max_items <= 1_000:
        raise ValueError("max_items must be in [1, 1000]")
    return {
        "collections": [STAC_COLLECTION],
        # Earth Search currently returns zero for this valid geoBoundaries ring
        # through ``intersects`` while the equivalent bbox returns the expected
        # scenes. The real polygon is still applied to every raster pixel below.
        "bbox": list(geometry_bounds(geometry)),
        "datetime": (
            f"{start_date.isoformat()}T00:00:00Z/"
            f"{end_date.isoformat()}T23:59:59Z"
        ),
        "limit": max_items,
        "sortby": [{"field": "properties.datetime", "direction": "asc"}],
    }


def search_district_cached(
    session: requests.Session,
    geometry: dict[str, Any],
    start_date: dt.date,
    end_date: dt.date,
    *,
    max_items: int,
    cache_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    query = build_district_search_query(geometry, start_date, end_date, max_items)
    query_hash = _canonical_sha256(query)
    cache_path = cache_dir / "stac" / f"{query_hash}.json"
    cache_hit = cache_path.exists()
    if cache_hit:
        payload = json.loads(cache_path.read_text())
    else:
        response = session.post(STAC_SEARCH_URL, json=query, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        _atomic_json(cache_path, payload)
    if payload.get("type") != "FeatureCollection":
        raise RuntimeError("invalid STAC FeatureCollection")
    features = payload.get("features")
    if not isinstance(features, list):
        raise RuntimeError("STAC FeatureCollection has no feature list")
    return payload, {
        "stac_query_sha256": query_hash,
        "stac_response_sha256": _canonical_sha256(payload),
        "stac_cache_hit": cache_hit,
        "stac_returned_count": len(features),
        "stac_results_at_limit": len(features) >= max_items,
    }


def _asset(feature: dict[str, Any], key: str) -> str:
    href = feature.get("assets", {}).get(key, {}).get("href")
    if not isinstance(href, str) or not href.startswith("https://"):
        raise RuntimeError(f"{feature.get('id')} lacks public HTTPS {key} asset")
    return href


def _mgrs_tile(feature: dict[str, Any]) -> str:
    properties = feature.get("properties", {})
    values = (
        properties.get("mgrs:utm_zone"),
        properties.get("mgrs:latitude_band"),
        properties.get("mgrs:grid_square"),
    )
    if all(value is not None for value in values):
        return f"{int(values[0]):02d}{values[1]}{values[2]}"
    parts = str(feature.get("id", "")).split("_")
    return parts[1] if len(parts) > 1 else ""


def select_scene(
    payload: dict[str, Any], *, preferred_mgrs_tile: Optional[str] = None
) -> dict[str, Any]:
    """Choose one complete, least-catalogue-cloud scene deterministically."""
    candidates = []
    for feature in payload.get("features", []):
        assets = feature.get("assets", {})
        if not all(assets.get(key, {}).get("href") for key in ("red", "nir", "scl")):
            continue
        if preferred_mgrs_tile and _mgrs_tile(feature) != preferred_mgrs_tile:
            continue
        cloud = pd.to_numeric(feature.get("properties", {}).get("eo:cloud_cover"), errors="coerce")
        cloud_rank = float(cloud) if pd.notna(cloud) else float("inf")
        candidates.append((cloud_rank, str(feature.get("id")), feature))
    if not candidates:
        tile_note = f" in MGRS {preferred_mgrs_tile}" if preferred_mgrs_tile else ""
        raise RuntimeError(f"no complete Sentinel-2 scene{tile_note}")
    return min(candidates, key=lambda row: (row[0], row[1]))[2]


def summarize_masked_grid(
    red: np.ndarray,
    nir: np.ndarray,
    scl: np.ndarray,
    cropland_mask: np.ndarray,
    district_mask: np.ndarray,
) -> dict[str, Any]:
    """Apply pixel SCL/cloud and land-cover masks and summarize NDVI/EVI2."""
    shapes = {array.shape for array in (red, nir, scl, cropland_mask, district_mask)}
    if len(shapes) != 1:
        raise ValueError("all grids must have the same shape")
    candidate = district_mask.astype(bool) & cropland_mask.astype(bool)
    observable = candidate & (scl != 0)
    clear = observable & np.isin(scl, SCL_CLEAR_LAND_CLASSES)
    reflectance_ok = (
        np.isfinite(red)
        & np.isfinite(nir)
        & (red > 0)
        & (nir > 0)
        & (red < 20_000)
        & (nir < 20_000)
    )
    denominator = nir + red
    valid = clear & reflectance_ok & np.isfinite(denominator) & (denominator != 0)
    ndvi_grid = np.full(red.shape, np.nan, dtype="float32")
    ndvi_grid[valid] = (nir[valid] - red[valid]) / denominator[valid]
    # EVI2 uses reflectance; Sentinel-2 L2A integer bands use scale 1/10000.
    red_refl = red / 10_000.0
    nir_refl = nir / 10_000.0
    evi_denom = nir_refl + 2.4 * red_refl + 1.0
    evi2_grid = np.full(red.shape, np.nan, dtype="float32")
    evi_valid = valid & np.isfinite(evi_denom) & (evi_denom != 0)
    evi2_grid[evi_valid] = 2.5 * (nir_refl[evi_valid] - red_refl[evi_valid]) / evi_denom[evi_valid]

    candidate_count = int(candidate.sum())
    observable_count = int(observable.sum())
    clear_count = int(clear.sum())
    valid_count = int(valid.sum())
    ndvi = ndvi_grid[valid]
    evi2 = evi2_grid[evi_valid]
    return {
        "tile_district_cropland_pixel_count": candidate_count,
        "observable_cropland_pixel_count": observable_count,
        "clear_cropland_pixel_count": clear_count,
        "valid_vegetation_pixel_count": valid_count,
        "pixel_clear_fraction": clear_count / observable_count if observable_count else np.nan,
        "pixel_cloud_or_rejected_fraction": (
            1.0 - clear_count / observable_count if observable_count else np.nan
        ),
        "ndvi_mean": float(np.mean(ndvi)) if valid_count else np.nan,
        "ndvi_median": float(np.median(ndvi)) if valid_count else np.nan,
        "ndvi_p25": float(np.percentile(ndvi, 25)) if valid_count else np.nan,
        "ndvi_p75": float(np.percentile(ndvi, 75)) if valid_count else np.nan,
        "evi2_median": float(np.median(evi2)) if evi2.size else np.nan,
    }


def _grid_for_bounds(bounds: tuple[float, float, float, float], resolution_m: float):
    from rasterio.transform import from_origin

    left, bottom, right, top = bounds
    width = max(1, math.ceil((right - left) / resolution_m))
    height = max(1, math.ceil((top - bottom) / resolution_m))
    return from_origin(left, top, resolution_m, resolution_m), width, height


def _reproject_geometry(geometry: dict[str, Any], destination_crs: Any) -> dict[str, Any]:
    from rasterio.warp import transform_geom

    return transform_geom("EPSG:4326", destination_crs, geometry, precision=3)


def _read_warped(
    href: str,
    destination_crs: Any,
    destination_transform: Any,
    width: int,
    height: int,
    *,
    resampling: Any,
    dtype: str,
    destination_nodata: float | int,
) -> np.ndarray:
    import rasterio
    from rasterio.warp import reproject

    destination = np.full((height, width), destination_nodata, dtype=dtype)
    with rasterio.open(href) as source:
        reproject(
            source=rasterio.band(source, 1),
            destination=destination,
            src_transform=source.transform,
            src_crs=source.crs,
            src_nodata=source.nodata,
            dst_transform=destination_transform,
            dst_crs=destination_crs,
            dst_nodata=destination_nodata,
            resampling=resampling,
        )
    return destination


def _read_same_crs_grid(
    href: str,
    destination_crs: Any,
    destination_transform: Any,
    width: int,
    height: int,
    *,
    resampling: Any,
    dtype: str,
    destination_nodata: float | int,
) -> np.ndarray:
    """Read a remote COG window directly when no reprojection is needed."""
    import rasterio
    from rasterio.transform import array_bounds
    from rasterio.windows import from_bounds

    bounds = array_bounds(height, width, destination_transform)
    with rasterio.open(href) as source:
        if source.crs != destination_crs:
            return _read_warped(
                href,
                destination_crs,
                destination_transform,
                width,
                height,
                resampling=resampling,
                dtype=dtype,
                destination_nodata=destination_nodata,
            )
        window = from_bounds(*bounds, transform=source.transform)
        return source.read(
            1,
            window=window,
            out_shape=(height, width),
            resampling=resampling,
            out_dtype=dtype,
            boundless=True,
            fill_value=destination_nodata,
        )


def _worldcover_grid(
    tile_hrefs: Iterable[str],
    crs: Any,
    transform: Any,
    width: int,
    height: int,
) -> np.ndarray:
    from rasterio.enums import Resampling

    result = np.zeros((height, width), dtype="uint8")
    for href in tile_hrefs:
        tile = _read_warped(
            href,
            crs,
            transform,
            width,
            height,
            resampling=Resampling.nearest,
            dtype="uint8",
            destination_nodata=0,
        )
        result[tile != 0] = tile[tile != 0]
    return result


def extract_scene_feature(
    feature: dict[str, Any],
    district_feature: dict[str, Any],
    boundary_provenance: dict[str, Any],
    *,
    resolution_m: float = DEFAULT_RESOLUTION_M,
    min_tile_district_crop_coverage: float = DEFAULT_MIN_TILE_DISTRICT_CROP_COVERAGE,
    min_clear_crop_coverage: float = DEFAULT_MIN_CLEAR_CROP_COVERAGE,
    worldcover_sources: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Read public COG overviews and calculate one district/tile research feature."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask

    if resolution_m < 20:
        raise ValueError("research resolution must be at least 20 metres")
    geometry = district_feature["geometry"]
    mask_tiles = worldcover_sources or worldcover_tiles(geometry)
    worldcover_hrefs = [row.get("local_path", row["href"]) for row in mask_tiles]
    red_href, nir_href, scl_href = (_asset(feature, key) for key in ("red", "nir", "scl"))
    gdal_options = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_MULTIRANGE": "YES",
        "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
        "GDAL_HTTP_CONNECTTIMEOUT": "10",
        "GDAL_HTTP_TIMEOUT": "30",
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
    }
    with rasterio.Env(**gdal_options), rasterio.open(red_href) as red_source:
        crs = red_source.crs
        projected_geometry = _reproject_geometry(geometry, crs)
        district_bounds = geometry_bounds(projected_geometry)
        full_transform, full_width, full_height = _grid_for_bounds(
            district_bounds, resolution_m
        )
        full_district = geometry_mask(
            [projected_geometry],
            out_shape=(full_height, full_width),
            transform=full_transform,
            invert=True,
        )
        full_worldcover = _worldcover_grid(
            worldcover_hrefs, crs, full_transform, full_width, full_height
        )
        full_crop_count = int((full_district & (full_worldcover == MASK_CLASS)).sum())

        left = max(district_bounds[0], red_source.bounds.left)
        bottom = max(district_bounds[1], red_source.bounds.bottom)
        right = min(district_bounds[2], red_source.bounds.right)
        top = min(district_bounds[3], red_source.bounds.top)
        if left >= right or bottom >= top:
            raise RuntimeError(f"scene {feature.get('id')} does not intersect district")
        transform, width, height = _grid_for_bounds((left, bottom, right, top), resolution_m)
        red = _read_same_crs_grid(
            red_href, crs, transform, width, height,
            resampling=Resampling.bilinear, dtype="float32", destination_nodata=np.nan,
        )
        nir = _read_same_crs_grid(
            nir_href, crs, transform, width, height,
            resampling=Resampling.bilinear, dtype="float32", destination_nodata=np.nan,
        )
        scl = _read_same_crs_grid(
            scl_href, crs, transform, width, height,
            resampling=Resampling.nearest, dtype="uint8", destination_nodata=0,
        )
        worldcover = _worldcover_grid(worldcover_hrefs, crs, transform, width, height)
        district = geometry_mask(
            [projected_geometry], out_shape=(height, width), transform=transform, invert=True
        )

    summary = summarize_masked_grid(
        red, nir, scl, worldcover == MASK_CLASS, district
    )
    tile_crop = summary["tile_district_cropland_pixel_count"]
    valid = summary["valid_vegetation_pixel_count"]
    tile_fraction = tile_crop / full_crop_count if full_crop_count else np.nan
    clear_fraction = valid / tile_crop if tile_crop else np.nan
    admitted = (
        full_crop_count > 0
        and tile_fraction >= min_tile_district_crop_coverage
        and clear_fraction >= min_clear_crop_coverage
    )
    properties = feature.get("properties", {})
    observed_at = pd.to_datetime(properties.get("datetime"), utc=True)
    row = {
        "district": boundary_provenance["district"],
        "district_shape_id": boundary_provenance["district_shape_id"],
        "observation_date": observed_at.date().isoformat(),
        "observed_at_utc": observed_at.isoformat(),
        "catalog_item_id": feature.get("id"),
        "mgrs_tile": _mgrs_tile(feature),
        "platform": properties.get("platform"),
        "tile_catalog_cloud_pct": pd.to_numeric(
            properties.get("eo:cloud_cover"), errors="coerce"
        ),
        "analysis_resolution_m": resolution_m,
        "district_cropland_pixel_count": full_crop_count,
        "tile_district_cropland_coverage_fraction": tile_fraction,
        "clear_valid_crop_coverage_fraction": clear_fraction,
        **summary,
        "feature_admission_status": (
            "ADMITTED_RESEARCH_CROPLAND_PROXY" if admitted else "BLOCKED_COVERAGE"
        ),
        "forecast_admission_status": "BLOCKED_NO_VALIDATED_CANE_MASK",
        "crop_identity": MASK_SCOPE,
        "is_sugarcane_mask": False,
        "mask_version": MASK_VERSION,
        "mask_class": MASK_CLASS,
        "mask_class_name": MASK_CLASS_NAME,
        "mask_license": MASK_LICENSE,
        "pixel_cloud_mask": "Sentinel-2 L2A SCL clear classes 4,5,7",
        "scl_rejected_classes": ",".join(map(str, SCL_REJECTED_CLASSES)),
        "feature_spec_version": FEATURE_SPEC_VERSION,
        "catalog_provider": CATALOG_PROVIDER,
        "catalog_search_url": STAC_SEARCH_URL,
        "mission_data_producer": MISSION_DATA_PRODUCER,
        **boundary_provenance,
        "worldcover_tiles": ",".join(row["tile"] for row in mask_tiles),
        "worldcover_tile_sha256": ",".join(
            row.get("sha256", "REMOTE_UNHASHED") for row in mask_tiles
        ),
        "red_asset_href": red_href,
        "nir_asset_href": nir_href,
        "scl_asset_href": scl_href,
    }
    row["feature_record_sha256"] = _canonical_sha256(
        {key: value for key, value in row.items() if key != "feature_record_sha256"}
    )
    return row


def cane_season(observation_date: dt.date, start_month: int = 6) -> dict[str, Any]:
    """Assign June-May crop seasons without using any post-observation data."""
    if not 1 <= start_month <= 12:
        raise ValueError("start_month must be in [1, 12]")
    start_year = observation_date.year - (observation_date.month < start_month)
    month_index = (observation_date.month - start_month) % 12 + 1
    season_start = dt.date(start_year, start_month, 1)
    return {
        "crop_season_start_year": start_year,
        "crop_season": f"{start_year}-{str(start_year + 1)[-2:]}",
        "monsoon_year": start_year,
        "target_crop_start_year": start_year,
        "target_crop_year": f"{start_year}-{str(start_year + 1)[-2:]}",
        "season_month_index": month_index,
        "season_day_index": (observation_date - season_start).days + 1,
        "season_dating_rule": "June-May; labeled by start year; observation-time only",
    }


def add_leakage_safe_anomalies(
    features: pd.DataFrame, *, min_history_seasons: int = DEFAULT_HISTORY_SEASONS
) -> pd.DataFrame:
    """Compare each feature only with the same phase in strictly prior seasons."""
    if min_history_seasons < 1:
        raise ValueError("min_history_seasons must be positive")
    frame = features.copy()
    season_rows = frame["observation_date"].map(
        lambda value: cane_season(dt.date.fromisoformat(str(value)))
    )
    season_frame = pd.DataFrame(season_rows.tolist(), index=frame.index)
    frame = pd.concat([frame, season_frame], axis=1)
    frame = frame.sort_values(
        ["district", "season_month_index", "crop_season_start_year", "observation_date"]
    ).reset_index(drop=True)
    output = []
    for _, row in frame.iterrows():
        history = frame[
            (frame["district"] == row["district"])
            & (frame["season_month_index"] == row["season_month_index"])
            & (frame["crop_season_start_year"] < row["crop_season_start_year"])
            & frame["feature_admission_status"].eq("ADMITTED_RESEARCH_CROPLAND_PROXY")
        ]
        # One deterministic value per season prevents seasons with more scenes
        # from receiving extra climatology weight.
        history = history.sort_values("observation_date").drop_duplicates(
            "crop_season_start_year", keep="last"
        )
        history_ndvi = pd.to_numeric(history["ndvi_median"], errors="coerce").dropna()
        history_evi2 = pd.to_numeric(history["evi2_median"], errors="coerce").dropna()
        history_count = int(history["crop_season_start_year"].nunique())
        ndvi_baseline = float(history_ndvi.median()) if len(history_ndvi) else np.nan
        evi2_baseline = float(history_evi2.median()) if len(history_evi2) else np.nan
        ndvi_value = pd.to_numeric(row["ndvi_median"], errors="coerce")
        evi2_value = pd.to_numeric(row["evi2_median"], errors="coerce")
        anomaly_computable = (
            row["feature_admission_status"] == "ADMITTED_RESEARCH_CROPLAND_PROXY"
            and history_count >= 1
            and pd.notna(ndvi_baseline)
        )
        anomaly_admitted = anomaly_computable and history_count >= min_history_seasons
        values = row.to_dict()
        values.update({
            "historical_baseline_rule": (
                "same season_month_index; one value per strictly prior crop season"
            ),
            "history_season_count": history_count,
            "history_latest_season_start_year": (
                int(history["crop_season_start_year"].max()) if history_count else np.nan
            ),
            "ndvi_prior_season_median": ndvi_baseline,
            "ndvi_anomaly": (
                float(ndvi_value - ndvi_baseline)
                if anomaly_computable and pd.notna(ndvi_value) else np.nan
            ),
            "evi2_prior_season_median": evi2_baseline,
            "evi2_anomaly": (
                float(evi2_value - evi2_baseline)
                if anomaly_computable and pd.notna(evi2_value) and pd.notna(evi2_baseline)
                else np.nan
            ),
            "anomaly_value_status": (
                "ADMITTED" if anomaly_admitted else
                "PROVISIONAL_TOO_FEW_PRIOR_SEASONS" if anomaly_computable else
                "NOT_COMPUTABLE"
            ),
            "anomaly_admission_status": (
                "ADMITTED_RESEARCH_ONLY" if anomaly_admitted
                else "BLOCKED_INSUFFICIENT_PRIOR_SEASONS_OR_COVERAGE"
            ),
            "minimum_prior_seasons_required": min_history_seasons,
        })
        output.append(values)
    return pd.DataFrame(output)


def annual_aligned_features(anomalies: pd.DataFrame) -> pd.DataFrame:
    """Expose the already aligned annual column expected by forecast gates.

    The July feature is not known at the start of the monsoon.  Its forecast
    origin is explicitly the search-window end, so it is admissible only for a
    same-season July/August nowcast whose as-of date is on or after that date.
    """
    frame = anomalies.copy()
    value = pd.to_numeric(frame["ndvi_anomaly"], errors="coerce").where(
        frame["anomaly_admission_status"].eq("ADMITTED_RESEARCH_ONLY")
    )
    annual = pd.DataFrame({
        "district": frame["district"],
        "monsoon_year": frame["monsoon_year"].astype(int),
        "target_crop_start_year": frame["target_crop_start_year"].astype(int),
        "target_crop_year": frame["target_crop_year"],
        "forecast_origin_date": frame["feature_available_date"],
        "feature_available_date": frame["feature_available_date"],
        "satellite_cropland_ndvi_anomaly": value,
        "satellite_cropland_ndvi_anomaly_unadmitted": pd.to_numeric(
            frame["ndvi_anomaly"], errors="coerce"
        ),
        "satellite_cropland_ndvi_median": pd.to_numeric(
            frame["ndvi_median"], errors="coerce"
        ),
        "history_season_count": frame["history_season_count"].astype(int),
        "tile_district_cropland_coverage_fraction": pd.to_numeric(
            frame["tile_district_cropland_coverage_fraction"], errors="coerce"
        ),
        "pixel_clear_fraction": pd.to_numeric(
            frame["pixel_clear_fraction"], errors="coerce"
        ),
        "anomaly_admission_status": frame["anomaly_admission_status"],
        "forecast_admission_status": frame["forecast_admission_status"],
        "crop_identity": frame["crop_identity"],
        "feature_spec_version": frame["feature_spec_version"],
        "alignment_rule": (
            "July calendar-month feature -> same monsoon-year June-May crop; "
            "usable only at forecast origins on/after feature_available_date"
        ),
    })
    return annual.sort_values(["district", "monsoon_year"]).reset_index(drop=True)


def source_manifest(
    boundary_provenance: dict[str, Any],
    geometry: dict[str, Any],
    bhuvan_assessment: Optional[dict[str, Any]] = None,
    worldcover_provenance: Optional[list[dict[str, Any]]] = None,
) -> pd.DataFrame:
    mask_tiles = worldcover_provenance or worldcover_tiles(geometry)
    return pd.DataFrame([
        {
            "source_role": "district_boundary",
            "source_name": "geoBoundaries gbOpen IND ADM2",
            "version": BOUNDARY_VERSION,
            "source_url": BOUNDARY_URL,
            "license": BOUNDARY_LICENSE,
            "producer": BOUNDARY_SOURCE,
            "content_sha256": boundary_provenance["boundary_sha256"],
            "semantic_scope": "real administrative district geometry",
            "admission_status": "ADMITTED_PINNED_SOURCE",
            "decision_rationale": (
                "Public ODbL geometry, derived from LGD/Pathways, available at an immutable "
                "Git commit and verified by SHA-256"
            ),
        },
        {
            "source_role": "land_cover_mask",
            "source_name": "ESA WorldCover",
            "version": MASK_VERSION,
            "source_url": ",".join(row["href"] for row in mask_tiles),
            "license": MASK_LICENSE,
            "producer": "European Space Agency / WorldCover consortium",
            "content_sha256": ",".join(
                row.get("sha256", "REMOTE_UNHASHED") for row in mask_tiles
            ),
            "semantic_scope": MASK_SCOPE,
            "admission_status": "ADMITTED_GENERIC_CROPLAND_ONLY",
            "decision_rationale": (
                "Versioned public land-cover class supports cropland context but has no "
                "crop identity; all cane and forecast admissions remain blocked"
            ),
        },
        {
            "source_role": "optical_imagery",
            "source_name": "Copernicus Sentinel-2 Level-2A",
            "version": "Earth Search sentinel-2-l2a item processing baseline per row",
            "source_url": STAC_SEARCH_URL,
            "license": "Copernicus Data Space Legal Notice / free, full and open access",
            "producer": MISSION_DATA_PRODUCER,
            "content_sha256": None,
            "semantic_scope": "red/NIR vegetation indices with pixel-level SCL mask",
            "admission_status": "ADMITTED_BOUNDED_RESEARCH",
            "decision_rationale": (
                "Credential-free public COGs expose red, NIR and SCL together; one stable "
                "MGRS tile per season bounds cost and preserves a consistent sensor spec"
            ),
        },
        {
            "source_role": "cane_mask",
            "source_name": "NRSC Bhuvan Jaivoorja sugarcane gross biomass WMS",
            "version": BHUWAN_PRIOR_VINTAGE,
            "source_url": BHUWAN_WMS_URL,
            "license": (
                "Bhuvan terms: viewing/access licence; derivative works and "
                "redistribution restricted"
            ),
            "producer": "NRSC/ISRO",
            "content_sha256": (
                bhuvan_assessment.get("bhuvan_getmap_response_sha256")
                if bhuvan_assessment else None
            ),
            "semantic_scope": (
                "official crop-specific static spatial prior; rendered gross-biomass map, "
                "not a current crop classification"
            ),
            "admission_status": "BLOCKED_NOT_AVAILABLE",
            "decision_rationale": (
                "The official WMS is semantically stronger than WorldCover, but GetMap "
                "offers rendered PNG/JPEG only, no numeric legend or queryable values; "
                "alpha includes semitransparent rendering pixels; the 2013-2016 prior is "
                "stale; and Bhuvan terms restrict derivative works and redistribution. "
                "It is pinned and audited but not intersected into the feature mask"
            ),
            **(bhuvan_assessment or {}),
        },
        {
            "source_role": "boundary_candidate_not_used",
            "source_name": "Survey of India Administrative Boundary Database",
            "version": "portal product OVSF/1M/7; unpinned",
            "source_url": "https://onlinemaps.surveyofindia.gov.in/Digital_Product_Show.aspx/Home.aspx",
            "license": "portal terms; not established as a stable redistribution licence",
            "producer": "Survey of India",
            "content_sha256": None,
            "semantic_scope": "official district boundary candidate",
            "admission_status": "DEFERRED_NO_REPRODUCIBLE_ENDPOINT",
            "decision_rationale": (
                "The official free shapefile is delivered through an interactive portal; "
                "the pilot did not find an immutable unauthenticated file URL, release "
                "identifier, checksum, or clear redistribution licence"
            ),
        },
        {
            "source_role": "boundary_candidate_not_used",
            "source_name": "NWIC India-WRIS administrative layers",
            "version": "unpinned service candidate",
            "source_url": "https://indiawris.gov.in/wris/",
            "license": "not established for a versioned ADM2 redistribution",
            "producer": "National Water Informatics Centre",
            "content_sha256": None,
            "semantic_scope": "water-information portal; district layer candidate",
            "admission_status": "DEFERRED_NO_REPRODUCIBLE_ENDPOINT",
            "decision_rationale": (
                "No stable public versioned district-polygon download with checksum and "
                "redistribution terms was identified; NWIC is retained for water features, "
                "not used as the authoritative boundary artifact"
            ),
        },
        {
            "source_role": "optical_candidate_not_used",
            "source_name": "NASA Harmonized Landsat Sentinel-2 v2.0 (HLS L30/S30)",
            "version": "v2.0",
            "source_url": "https://hls.gsfc.nasa.gov/data-products/",
            "license": "NASA Earth Science data policy; Earthdata access controls apply",
            "producer": "NASA LP DAAC / HLS science team",
            "content_sha256": None,
            "semantic_scope": "30 m harmonized reflectance plus pixel Fmask",
            "admission_status": "DEFERRED_AUTH_AND_CROSS_SENSOR_VALIDATION",
            "decision_rationale": (
                "HLS would extend Landsat-era history and increase revisit frequency, but "
                "operational Earthdata Cloud assets require authenticated access and mixing "
                "HLS with this Sentinel-2/SCL series requires a separately validated feature spec"
            ),
        },
        {
            "source_role": "soil_moisture_candidate_not_used",
            "source_name": "SMAP Enhanced L3 Radiometer Global Daily Soil Moisture",
            "version": "SPL3SMP_E v005 candidate",
            "source_url": "https://nsidc.org/data/spl3smp_e/versions/5",
            "license": "NASA Earth Science data policy; Earthdata access controls apply",
            "producer": "NASA NSIDC DAAC / SMAP mission",
            "content_sha256": None,
            "semantic_scope": "9 km grid district hydrology context, not crop pixels",
            "admission_status": "REJECTED_FOR_PIXEL_FEATURE_DEFERRED_CONTEXT",
            "decision_rationale": (
                "The enhanced product is posted to a 9 km grid and its passive-radiometer "
                "footprint is coarser; it cannot support cane/cropland pixel attribution. "
                "A separately validated district soil-moisture anomaly may be considered later"
            ),
        },
    ])


def _feature_cache_key(
    feature: dict[str, Any],
    boundary: dict[str, Any],
    resolution: float,
    worldcover_provenance: list[dict[str, Any]],
) -> str:
    return _canonical_sha256({
        "item_id": feature.get("id"),
        "feature_spec": FEATURE_SPEC_VERSION,
        "boundary_sha256": boundary["boundary_sha256"],
        "district_shape_id": boundary["district_shape_id"],
        "mask_version": MASK_VERSION,
        "mask_sha256": [row["sha256"] for row in worldcover_provenance],
        "resolution_m": resolution,
    })


def run_research_pilot(
    district: str,
    years: Iterable[int],
    *,
    window_month: int = 7,
    preferred_mgrs_tile: Optional[str] = None,
    resolution_m: float = DEFAULT_RESOLUTION_M,
    max_items: int = 100,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    session: Optional[requests.Session] = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Run one scene per year for a fixed calendar-month, resumably."""
    years = sorted(set(int(year) for year in years))
    if not years:
        raise ValueError("at least one year is required")
    if not 1 <= window_month <= 12:
        raise ValueError("window_month must be in [1, 12]")
    client = session or _session()
    district_feature, boundary = load_district_boundary(
        district, cache_dir=cache_dir, session=client
    )
    geometry = district_feature["geometry"]
    worldcover_provenance = cache_worldcover_tiles(
        client, geometry, cache_dir=cache_dir
    )
    bhuvan_assessment = assess_bhuvan_sugarcane_prior(
        client, geometry, cache_dir=cache_dir
    )
    rows = []
    for year in years:
        start = dt.date(year, window_month, 1)
        if window_month == 12:
            end = dt.date(year, 12, 31)
        else:
            end = dt.date(year, window_month + 1, 1) - dt.timedelta(days=1)
        payload, search_provenance = search_district_cached(
            client, geometry, start, end, max_items=max_items, cache_dir=cache_dir
        )
        selected = select_scene(payload, preferred_mgrs_tile=preferred_mgrs_tile)
        cache_key = _feature_cache_key(
            selected, boundary, resolution_m, worldcover_provenance
        )
        feature_path = cache_dir / "features" / f"{cache_key}.json"
        if feature_path.exists():
            row = json.loads(feature_path.read_text())
            row["feature_cache_hit"] = True
        else:
            row = extract_scene_feature(
                selected,
                district_feature,
                boundary,
                resolution_m=resolution_m,
                worldcover_sources=worldcover_provenance,
            )
            row["feature_cache_hit"] = False
            _atomic_json(feature_path, row)
        row.update(search_provenance)
        row["search_window_start"] = start.isoformat()
        row["search_window_end"] = end.isoformat()
        # Selection uses the complete fixed month, so availability is month-end,
        # never the selected scene date (which would leak later scene selection).
        row["feature_available_date"] = end.isoformat()
        rows.append(row)
    features = pd.DataFrame(rows).sort_values("observation_date").reset_index(drop=True)
    anomalies = add_leakage_safe_anomalies(features)
    annual = annual_aligned_features(anomalies)
    current = anomalies.iloc[-1]
    qa = pd.DataFrame([{
        "district": district,
        "pilot_year_count": len(years),
        "processed_scene_count": len(features),
        "research_feature_admitted_count": int(
            features["feature_admission_status"].eq("ADMITTED_RESEARCH_CROPLAND_PROXY").sum()
        ),
        "anomaly_admitted_count": int(
            anomalies["anomaly_admission_status"].eq("ADMITTED_RESEARCH_ONLY").sum()
        ),
        "median_tile_district_cropland_coverage_fraction": pd.to_numeric(
            features["tile_district_cropland_coverage_fraction"], errors="coerce"
        ).median(),
        "median_pixel_clear_fraction": pd.to_numeric(
            features["pixel_clear_fraction"], errors="coerce"
        ).median(),
        "latest_observation_date": current["observation_date"],
        "latest_anomaly_admission_status": current["anomaly_admission_status"],
        "feature_scope": MASK_SCOPE,
        "forecast_admission_status": "BLOCKED_NO_VALIDATED_CANE_MASK",
        "blocker": (
            "ESA WorldCover class 40 is generic cropland, not sugarcane; research features "
            "require validation against a versioned independent cane map and yield history"
        ),
        "boundary_version": BOUNDARY_VERSION,
        "mask_version": MASK_VERSION,
        "feature_spec_version": FEATURE_SPEC_VERSION,
    }])
    qa["bhuvan_cane_prior_admission_status"] = bhuvan_assessment[
        "bhuvan_admission_status"
    ]
    qa["bhuvan_cane_prior_alpha_positive_fraction"] = bhuvan_assessment[
        "bhuvan_alpha_positive_fraction"
    ]
    return (
        features,
        anomalies,
        annual,
        qa,
        source_manifest(
            boundary,
            geometry,
            bhuvan_assessment,
            worldcover_provenance,
        ),
    )


def _parse_years(value: str) -> list[int]:
    try:
        return [int(part.strip()) for part in value.split(",") if part.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("years must be comma-separated integers") from exc


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--district", default="Kolhapur")
    parser.add_argument("--years", type=_parse_years, default=[2024, 2025, 2026])
    parser.add_argument("--window-month", type=int, default=7)
    parser.add_argument("--preferred-mgrs-tile", default="43QDU")
    parser.add_argument("--resolution-m", type=float, default=DEFAULT_RESOLUTION_M)
    parser.add_argument("--max-items", type=int, default=100)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    features, anomalies, annual, qa, sources = run_research_pilot(
        args.district,
        args.years,
        window_month=args.window_month,
        preferred_mgrs_tile=args.preferred_mgrs_tile,
        resolution_m=args.resolution_m,
        max_items=args.max_items,
        cache_dir=args.cache_dir,
    )
    if not args.dry_run:
        save_dataset(features, OUTPUT_FEATURES)
        save_dataset(anomalies, OUTPUT_ANOMALIES)
        save_dataset(annual, OUTPUT_ANNUAL)
        save_dataset(qa, OUTPUT_QA)
        save_dataset(sources, OUTPUT_SOURCES)
    print(qa.to_string(index=False))
    print(
        f"district={args.district} scenes={len(features)} "
        f"anomalies_admitted={qa.iloc[0]['anomaly_admitted_count']} "
        f"forecast_admission=BLOCKED_NO_VALIDATED_CANE_MASK saved={not args.dry_run}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
