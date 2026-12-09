"""Primary provider: the browser scraper, run as parallel worker agents (one per airline/portal)."""
from ..config import Settings
from ..validator import KNOWN_SOURCES
from .base import ProviderResult


class ScraperProvider:
    name = "scraper"
    allowed_sources = KNOWN_SOURCES

    def __init__(self, settings: Settings):
        self.settings = settings

    async def fetch(self, origin, dest, date_iso, on_event=None) -> ProviderResult:
        # imported lazily so the API can start (and tests can run) without zendriver installed
        from scrapers import workers

        try:
            result = await workers.search_flights(
                origin, dest, date_iso,
                max_concurrent=self.settings.scraper_max_concurrent,
                timeout=self.settings.scraper_timeout,
                headless=self.settings.scraper_headless,
                use_cache=False,  # the database is the cache
                on_event=on_event,
            )
        except Exception as exc:
            return ProviderResult(provider=self.name, error=f"{type(exc).__name__}: {exc}"[:300])
        return ProviderResult(provider=self.name, rows=result["rows"], workers=result["workers"])
