"""
Secondary (fallback) provider: a licensed flight-search API used when scraping is blocked or thin.

You plug in any API by subclassing `ApiFareProvider` and implementing `search()`. Point the
FALLBACK_PROVIDER env var at it:   FALLBACK_PROVIDER=myproject.providers.amadeus:AmadeusProvider

`search()` must return rows in the scraper's format (keys below). The validator checks them exactly like
scraped rows, so a bad API response can't pollute the index. Template:

    import httpx
    from app.providers.api_fallback import ApiFareProvider

    class AmadeusProvider(ApiFareProvider):
        async def search(self, origin, dest, date_iso):
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.get(URL, params={...}, headers={"Authorization": f"Bearer {TOKEN}"})
                resp.raise_for_status()
            return [
                {"Source": "Amadeus", "Flight": "6E2145", "Route": f"{origin}->{dest}", "Date": date_iso,
                 "Departure": "06:00", "Arrival": "08:10", "Fare_INR": 4120, "Raw_Summary": ""}
                for offer in resp.json()["data"]
            ]
"""
import importlib
from typing import Optional

from .base import ProviderResult


class NotConfigured(Exception):
    pass


class ApiFareProvider:
    """Base class for fallback API adapters."""
    name = "api"
    allowed_sources = None  # accept whatever source names the API reports

    async def search(self, origin: str, dest: str, date_iso: str) -> list:
        raise NotImplementedError

    async def fetch(self, origin, dest, date_iso, on_event=None) -> ProviderResult:
        try:
            rows = await self.search(origin, dest, date_iso)
        except NotConfigured as exc:
            return ProviderResult(provider=self.name, error=str(exc))
        except Exception as exc:
            return ProviderResult(provider=self.name, error=f"{type(exc).__name__}: {exc}"[:300])
        return ProviderResult(provider=self.name, rows=rows)


class UnconfiguredApiProvider(ApiFareProvider):
    async def search(self, origin, dest, date_iso):
        raise NotConfigured("no fallback API configured (set FALLBACK_PROVIDER)")


def build_fallback(spec: str, demo_mode: bool = False) -> Optional[ApiFareProvider]:
    """'none' -> None; 'demo' -> synthetic dev provider; 'pkg.mod:Class' -> that class, instantiated."""
    spec = (spec or "none").strip()
    if spec.lower() == "none":
        return None
    if spec.lower() == "demo":
        if not demo_mode:
            raise ValueError("FALLBACK_PROVIDER=demo produces synthetic fares and requires DEMO_MODE=true")
        from .demo import DemoProvider
        return DemoProvider()
    if ":" not in spec:
        raise ValueError(f"FALLBACK_PROVIDER must be 'none', 'demo' or 'module:ClassName' (got {spec!r})")
    module_name, cls_name = spec.split(":", 1)
    cls = getattr(importlib.import_module(module_name), cls_name)
    provider = cls()
    if not hasattr(provider, "fetch"):
        raise TypeError(f"{spec} must implement fetch() (subclass ApiFareProvider)")
    return provider
