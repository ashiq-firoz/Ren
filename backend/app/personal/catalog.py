"""Regional app catalog — the remote config the Flutter app consumes (spec §8).

Data lives in `catalog/*.json`: `common.json` (productive apps shared by every region + the device policy lists used
for Credential Lock / payment detection) and one file per region with its consumer apps. Edit the JSON to change
the catalog; the app refreshes on start and on region change, and the ETag lets it skip unchanged catalogs.
"""
from __future__ import annotations

import copy
import hashlib
import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).with_name("catalog")
REGIONS = {"IN": "India", "US": "United States", "AU": "Australia", "AE": "United Arab Emirates"}
CONFIDENCE = {"F": "Fact verified", "E": "Estimate", "U": "Uncertain"}
INTEGRATION_MODES = ("web", "web_desktop", "handoff", "external")
REQUIRED = ("id", "name", "category", "kind", "url", "domains", "confidence", "integration")


class CatalogError(ValueError):
    pass


def _load(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _validate(region: str, apps: list[dict]) -> None:
    seen = set()
    for app in apps:
        missing = [k for k in REQUIRED if k not in app]
        if missing:
            raise CatalogError(f"{region}: app {app.get('id')!r} is missing {missing}")
        if app["id"] in seen:
            raise CatalogError(f"{region}: duplicate app id {app['id']!r}")
        seen.add(app["id"])
        if app["category"] not in ("consumer", "productive"):
            raise CatalogError(f"{region}: {app['id']} has category {app['category']!r}")
        if app["confidence"] not in CONFIDENCE:
            raise CatalogError(f"{region}: {app['id']} has confidence {app['confidence']!r}")
        mode = (app["integration"] or {}).get("mode")
        if mode not in INTEGRATION_MODES:
            raise CatalogError(f"{region}: {app['id']} has integration mode {mode!r}")
        if not app["url"].startswith("https://"):
            raise CatalogError(f"{region}: {app['id']} url must be https")


@lru_cache(maxsize=8)
def region_catalog(region: str) -> dict:
    """Merged catalog for one region: its consumer apps, then the productive apps with region overrides applied."""
    region = (region or "").upper()
    if region not in REGIONS:
        raise CatalogError(f"Unknown region {region!r}; expected one of {', '.join(REGIONS)}")
    common = _load("common.json")
    local = _load(f"{region}.json")
    apps = [{**a, "region": region} for a in local["apps"]]
    for base in common["productive_apps"]:
        app = copy.deepcopy(base)
        override = (app.pop("regions", {}) or {}).get(region, {})
        app.update(override)
        app["region"] = region
        apps.append(app)
    _validate(region, apps)
    body = {
        "region": region,
        "name": REGIONS[region],
        "version": max(common["version"], local["version"]),
        "currency": local.get("currency"),
        "apps": apps,
        "services": [{k: v for k, v in s.items() if k != "auth"} for s in common.get("services", [])
                     if region in s.get("regions", [])],
        "policy": common["policy"],
        "confidence_legend": CONFIDENCE,
        "source": common.get("source"),
    }
    body["etag"] = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
    return body


def regions() -> list[dict]:
    return [{"code": code, "name": name, "version": region_catalog(code)["version"],
             "app_count": len(region_catalog(code)["apps"])} for code, name in REGIONS.items()]


@lru_cache(maxsize=1)
def all_services() -> dict[str, dict]:
    """Official agent APIs (MCP servers) by provider id, with their OAuth settings."""
    return {s["id"]: s for s in _load("common.json").get("services", [])}


def find_app(region: str, app_id: str) -> dict | None:
    return next((a for a in region_catalog(region)["apps"] if a["id"] == app_id), None)


def reload() -> None:
    region_catalog.cache_clear()
    all_services.cache_clear()
