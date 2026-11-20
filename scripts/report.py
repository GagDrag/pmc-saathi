#!/usr/bin/env python3
"""Report pothole photos to PMC Care, one by one."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import legacy_status
import pmc_client
import ward_locator

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
TOKEN_CACHE_PATH = Path(__file__).resolve().parent.parent / ".token_cache.json"


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines from path into os.environ."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def exif_gps(path: Path) -> tuple[float, float] | None:
    """Return (lat, lon) read from a photo's EXIF data, or None."""
    try:
        from PIL import Image, ExifTags
    except ImportError:
        return None
    try:
        img = Image.open(path)
        exif = img._getexif() or {}
    except Exception:
        return None
    gps_ifd = None
    for tag, val in exif.items():
        if ExifTags.TAGS.get(tag) == "GPSInfo":
            gps_ifd = val
    if not gps_ifd:
        return None
    g = {ExifTags.GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}

    def _dms(dms, ref):
        d, m, s = (float(x) for x in dms)
        val = d + m / 60 + s / 3600
        return -val if ref in ("S", "W") else val

    try:
        lat = _dms(g["GPSLatitude"], g.get("GPSLatitudeRef", "N"))
        lon = _dms(g["GPSLongitude"], g.get("GPSLongitudeRef", "E"))
        return lat, lon
    except Exception:
        return None


def pick_from_list(label: str, items: list[dict]) -> dict:
    """Prompt the user to pick one of items ({"id", "name"}) and return it."""
    print(f"\n{label}:")
    for i, it in enumerate(items, 1):
        print(f"  {i}. {it['name']}")
    while True:
        raw = input(f"Pick 1-{len(items)}: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return items[int(raw) - 1]


def resolve_category_subcategory(s: dict) -> dict:
    """Prompt the user through category -> sub-category, once for the whole batch."""
    cat = pick_from_list("Category", pmc_client.categories(s))
    sub = pick_from_list("Sub-category", pmc_client.subcategories(s, cat["id"]))
    return {"category_id": cat["id"], "category_detail_id": sub["id"]}


def manual_ward_prabhag(s: dict, ward: dict | None = None) -> dict:
    """Prompt the user through ward -> prabhag. If ward is given, skip straight to prabhag."""
    ward = ward or pick_from_list("Ward", pmc_client.wards(s))
    prm = pick_from_list("Prabhag", pmc_client.prabhags(s, ward["id"]))
    return {"ward_id": ward["id"], "ward_name": ward["name"],
            "prabhag_id": prm["id"], "prabhag_name": prm["name"]}


def resolve_ward_prabhag_for(s: dict, lat: float, lon: float, cache: dict) -> dict:
    """Get a ward/prabhag for (lat, lon): reuse the last confirmed pick if this
    point is close to it, else try auto-detecting from GPS (confirmed by the
    user), else fall back to the manual ward -> prabhag prompt."""
    if cache.get("chain") is not None:
        clat, clon = cache["coords"]
        if ward_locator.haversine_km(lat, lon, clat, clon) < 0.3:
            return cache["chain"]

    chain = None
    hit = ward_locator.detect_chain(s, lat, lon)
    if hit:
        prabhag_desc = (f"prabhag '{hit['prabhag_name']}'" if hit["prabhag_name"]
                        else "prabhag: couldn't confidently match one from the name")
        where = ("inside its mapped boundary" if hit["distance_km"] == 0.0
                 else f"~{hit['distance_km']} km outside the nearest mapped boundary")
        print(f"    detected location -> ward '{hit['ward_name']}', {prabhag_desc}"
              f" ({where} — third-party boundary data, not an official PMC lookup)")
        if input("    use this ward/prabhag? [Y/n] ").strip().lower() in ("", "y", "yes"):
            if hit["prabhag_id"] is not None:
                chain = {k: hit[k] for k in ("ward_id", "ward_name", "prabhag_id", "prabhag_name")}
            else:
                print("    pick the prabhag manually:")
                chain = manual_ward_prabhag(s, {"id": hit["ward_id"], "name": hit["ward_name"]})

    chain = chain or manual_ward_prabhag(s)
    cache["chain"], cache["coords"] = chain, (lat, lon)
    return chain


def load_cached_session(mobile: str) -> dict | None:
    """The session saved by the last login for this number (in any format), or None."""
    try:
        data = json.loads(TOKEN_CACHE_PATH.read_text())
        same = pmc_client.normalize_mobile(data["mobile"]) == pmc_client.normalize_mobile(mobile)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not same or not data.get("token") or time.time() - data.get("cached_at", 0) > 179 * 86400:
        return None
    return {k: data.get(k) for k in ("mobile", "token", "user_id", "first_name", "email")}


def login(mobile: str) -> dict | None:
    """Cached session, else check the number and run the OTP flow. None if we can't log in."""
    s = load_cached_session(mobile)
    if s:
        return s
    state = pmc_client.user_state(mobile)
    if state == "unregistered":
        print(f"\n{mobile} is not registered with PMC Care yet.\n"
              f"Register at: {pmc_client.REGISTRATION_URL}\n", file=sys.stderr)
        input("Press Enter once you've finished registering there (Ctrl+C to quit)... ")
        state = pmc_client.user_state(mobile)
    if state != "registered":
        print(f"PMC says this number is {state}, can't continue.", file=sys.stderr)
        return None
    pmc_client.request_otp(mobile)
    s = pmc_client.verify_otp(mobile, input(f"Enter the OTP sent to {mobile}: "))
    if s is None:
        print("Wrong or expired OTP.", file=sys.stderr)
        return None
    TOKEN_CACHE_PATH.write_text(json.dumps({**s, "cached_at": time.time()}))
    return s


def main() -> int:
    """Parse args, log in, and report photos or print status."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", help="folder of pothole photos to report")
    ap.add_argument("--description", default="Pothole on the road, please repair.")
    ap.add_argument("--photo-base-url", help="public base URL where --dir's photos are"
                     " also hosted (e.g. https://your-bucket.example.com/potholes/) "
                     "— filename is appended. Required to attach a photo.")
    ap.add_argument("--yes", action="store_true", help="don't ask before each submit")
    ap.add_argument("--status", action="store_true", help="list your complaints and exit")
    ap.add_argument("--check-token", help="look up a complaint's status by token number"
                     " (e.g. WA256398) — no login needed, exits after printing")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    if args.check_token:
        print(json.dumps(legacy_status.check_status(args.check_token),
                          ensure_ascii=False, indent=2))
        return 0

    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        print(f"No .env found. Run 'python scripts/init.py' first to set your "
              f"mobile number.", file=sys.stderr)
        return 2
    load_dotenv(env_path)
    pmc_client.DEBUG = args.debug
    try:
        mobile = pmc_client.normalize_mobile(os.environ.get("PMCCARE_MOBILE", ""))
    except ValueError as e:
        print(f"PMCCARE_MOBILE in .env: {e}. Run 'python scripts/init.py' to fix it.",
              file=sys.stderr)
        return 2

    print(f"Logging in as {mobile} ...")
    s = login(mobile)
    if s is None:
        return 2
    print("Logged in.")

    if args.status:
        print(json.dumps(pmc_client.my_complaints(s), ensure_ascii=False, indent=2))
        return 0

    if not args.dir:
        print("Nothing to do: pass --dir <folder> or --status.", file=sys.stderr)
        return 2

    photos = sorted(p for p in Path(args.dir).expanduser().iterdir()
                    if p.suffix.lower() in IMAGE_EXTS)
    if not photos:
        print(f"No images found in {args.dir}", file=sys.stderr)
        return 1
    print(f"Found {len(photos)} photo(s).")

    cat_chain = resolve_category_subcategory(s)
    ward_cache: dict = {}

    filed = []
    for i, photo in enumerate(photos, 1):
        gps = exif_gps(photo)
        if gps:
            lat, lon = gps
            src = "EXIF"
        else:
            print(f"[{i}/{len(photos)}] {photo.name}: no GPS in EXIF.")
            raw = input("  enter 'lat,lon' (or blank to skip this photo): ").strip()
            if not raw:
                print("  skipped.")
                continue
            lat, lon = (float(x) for x in raw.split(","))
            src = "manual"

        image_url = f"{args.photo_base_url.rstrip('/')}/{photo.name}" if args.photo_base_url else None

        print(f"\n[{i}/{len(photos)}] {photo.name}")
        print(f"    location : {lat:.6f}, {lon:.6f} ({src})")
        ward_chain = resolve_ward_prabhag_for(s, lat, lon, ward_cache)
        print(f"    ward     : {ward_chain['ward_name']} / {ward_chain['prabhag_name']}")
        print(f"    text     : {args.description}")
        print(f"    photo url: {image_url or '(none — submitting without a photo)'}")
        if not args.yes:
            if input("    submit this complaint? [y/N] ").strip().lower() != "y":
                print("    skipped.")
                continue

        try:
            token = pmc_client.file_complaint(s, description=args.description, latitude=lat,
                                              longitude=lon, image_url=image_url,
                                              **cat_chain, **ward_chain)
        except pmc_client.PMCError as e:
            print(f"    {e}")
            continue
        print(f"    submitted -> {token}")
        filed.append((photo.name, token))

    print(f"\nDone. Filed {len(filed)} complaint(s):")
    for name, tok in filed:
        print(f"  {name} -> {tok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())