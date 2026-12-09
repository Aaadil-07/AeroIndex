export type AirportOption = {
  iata: string;
  city: string;
  name: string;
};

const CITY_ALIASES: Record<string, string> = {
  delhi: "new delhi",
  bombay: "mumbai",
  bangalore: "bengaluru",
  madras: "chennai",
  calcutta: "kolkata",
  cochin: "kochi",
  trivandrum: "thiruvananthapuram",
  vizag: "visakhapatnam",
  goa: "vasco da gama",
};

function normalize(value: string) {
  return value.trim().replace(/\s+/g, " ").toLocaleLowerCase();
}

function normalizeCity(value: string) {
  const normalized = normalize(value);
  return CITY_ALIASES[normalized] ?? normalized;
}

export function searchAirports(
  airports: AirportOption[],
  query: string,
  limit = 7
) {
  const normalized = normalize(query);
  if (!normalized) return [];

  const canonical = normalizeCity(query);
  const matches = airports.filter((airport) => {
    const city = normalize(airport.city);
    const name = normalize(airport.name);
    const code = airport.iata.toLocaleLowerCase();
    const aliases = Object.entries(CITY_ALIASES)
      .filter(([, value]) => value === city)
      .map(([alias]) => alias);

    return (
      city.includes(normalized) ||
      city.includes(canonical) ||
      name.includes(normalized) ||
      code.includes(normalized) ||
      aliases.some((alias) => alias.includes(normalized))
    );
  });

  return matches
    .sort((a, b) => {
      const aCity = normalize(a.city);
      const bCity = normalize(b.city);
      const aExact = aCity === canonical || a.iata.toLocaleLowerCase() === normalized;
      const bExact = bCity === canonical || b.iata.toLocaleLowerCase() === normalized;
      if (aExact !== bExact) return aExact ? -1 : 1;
      return aCity.localeCompare(bCity) || a.iata.localeCompare(b.iata);
    })
    .slice(0, limit);
}

export function resolveAirport(
  airports: AirportOption[],
  value: string
): AirportOption | undefined {
  const selectedCode = value.match(/\(([A-Z]{3})\)\s*$/i)?.[1];
  if (selectedCode) {
    return airports.find(
      (airport) => airport.iata === selectedCode.toLocaleUpperCase()
    );
  }

  const normalized = normalize(value);
  const code = airports.find(
    (airport) => airport.iata.toLocaleLowerCase() === normalized
  );
  if (code) return code;

  const city = normalizeCity(value);
  const matches = airports.filter(
    (airport) =>
      normalize(airport.city) === city || normalize(airport.name) === normalized
  );
  const uniqueCodes = new Set(matches.map((airport) => airport.iata));
  return uniqueCodes.size === 1 ? matches[0] : undefined;
}
