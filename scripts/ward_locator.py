"""Suggest a PMC Care ward/prabhag from a GPS point, for confirmation by the user.

Uses a bundled prabhag boundary polygon set (scripts/data/pmc_prabhag_boundaries.json
— see that file's "_source"/"_note" for provenance) to find which prabhag a
point falls inside, then name-matches that guess's ward/prabhag names against
a live wards()/prabhags() call so the IDs returned are always real ones from
the API, never the bundled dataset's own ward_id/prabhag_id. This is a
suggestion to confirm, not an authoritative lookup: the boundary data is a
third-party digitization, not something served by PMC Care's own API.
"""

from __future__ import annotations

import difflib
import json
import math
from pathlib import Path

import pmc_client

DATA_PATH = Path(__file__).resolve().parent / "data" / "pmc_prabhag_boundaries.json"

_MATCH_CUTOFF = 0.6  # difflib.get_close_matches similarity threshold
_MAX_FALLBACK_KM = 3.0  # give up if the nearest boundary is farther than this


def _normalize(name: str) -> str:
    return " ".join(name.lower().replace("-", " ").split())


def _load_features() -> list[dict]:
    return json.loads(DATA_PATH.read_text())["features"]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _point_in_ring(lat: float, lon: float, ring: list[list[float]]) -> bool:
    """Even-odd ray-casting test. ring is a list of [lat, lon] points."""
    inside = False
    n = len(ring)
    for i in range(n):
        lat1, lon1 = ring[i]
        lat2, lon2 = ring[(i + 1) % n]
        if (lon1 > lon) != (lon2 > lon):
            x = lat1 + (lat2 - lat1) * (lon - lon1) / (lon2 - lon1)
            if lat < x:
                inside = not inside
    return inside


def _point_in_polygon(lat: float, lon: float, polygon: dict) -> bool:
    if not _point_in_ring(lat, lon, polygon["outer"]):
        return False
    return not any(_point_in_ring(lat, lon, hole) for hole in polygon["inners"])


def _nearest_vertex_km(lat: float, lon: float, polygon: dict) -> float:
    return min(haversine_km(lat, lon, p[0], p[1]) for p in polygon["outer"])


def find_feature(lat: float, lon: float) -> tuple[dict, float] | None:
    """Return (feature, distance_km) — the containing prabhag (distance 0.0),
    or the nearest one if the point falls just outside every boundary."""
    features = _load_features()
    for feat in features:
        if any(_point_in_polygon(lat, lon, poly) for poly in feat["polygons"]):
            return feat, 0.0

    best_feat, best_km = None, math.inf
    for feat in features:
        km = min(_nearest_vertex_km(lat, lon, poly) for poly in feat["polygons"])
        if km < best_km:
            best_feat, best_km = feat, km
    if best_feat is not None and best_km <= _MAX_FALLBACK_KM:
        return best_feat, best_km
    return None


def _best_match(target: str, candidates: dict[str, str]) -> str | None:
    """candidates: {id: name}. Returns the matching id, or None."""
    norm_to_id = {_normalize(name): _id for _id, name in candidates.items()}
    hit = difflib.get_close_matches(_normalize(target), norm_to_id.keys(), n=1,
                                     cutoff=_MATCH_CUTOFF)
    return norm_to_id[hit[0]] if hit else None


def detect_chain(s: dict, lat: float, lon: float) -> dict | None:
    """Suggest ward_id/ward_name/prabhag_id/prabhag_name for (lat, lon), using session s.

    Returns None if no boundary is close enough, or the ward name can't be
    matched against the live API's ward list. If the ward matches but the
    bundled prabhag name doesn't match a real prabhag under it, prabhag_id/
    prabhag_name come back as None and the caller should let the user
    pick a prabhag manually.
    """
    hit = find_feature(lat, lon)
    if hit is None:
        return None
    feat, distance_km = hit

    wards = {str(w["id"]): w["name"] for w in pmc_client.wards(s)}
    ward_id = _best_match(feat["ward"], wards)
    if ward_id is None:
        return None

    result = {"ward_id": int(ward_id), "ward_name": wards[ward_id],
              "prabhag_id": None, "prabhag_name": None, "distance_km": round(distance_km, 2)}

    if feat["prabhag"]:
        prabhags = {str(p["id"]): p["name"] for p in pmc_client.prabhags(s, ward_id)}
        prm_id = _best_match(feat["prabhag"], prabhags)
        if prm_id is not None:
            result["prabhag_id"] = int(prm_id)
            result["prabhag_name"] = prabhags[prm_id]

    return result
