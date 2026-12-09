"""Provider interface: anything that can return fares for one route and date."""
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol


@dataclass
class ProviderResult:
    provider: str                       # 'scraper' | 'api' | 'demo'
    rows: list = field(default_factory=list)      # scraper-format dicts (Source, Flight, Departure, ...)
    workers: list = field(default_factory=list)   # per-source status dicts (scraper only)
    error: Optional[str] = None


class FareProvider(Protocol):
    name: str
    # Source names the validator should accept from this provider. None = accept any name.
    allowed_sources: Optional[set]

    async def fetch(self, origin: str, dest: str, date_iso: str,
                    on_event: Optional[Callable[[str], None]] = None) -> ProviderResult: ...
