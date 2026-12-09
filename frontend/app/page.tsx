"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import AirportField from "@/components/AirportField";
import Chat from "@/components/Chat";
import { AirportOption, resolveAirport } from "@/lib/airports";

type RecentRoute = {
  origin: string;
  dest: string;
  date: string;
};

const RECENT_KEY = "aeroindex_recent_routes";

function addDaysLocal(days: number) {
  const d = new Date(Date.now() + days * 864e5);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate()
  ).padStart(2, "0")}`;
}

export default function HomePage() {
  const router = useRouter();

  const [origin, setOrigin] = useState("New Delhi (DEL)");
  const [dest, setDest] = useState("Mumbai (BOM)");
  const [date, setDate] = useState(() => addDaysLocal(7));
  const [recent, setRecent] = useState<RecentRoute[]>([]);
  const [airports, setAirports] = useState<AirportOption[]>([]);
  const [airportLoadError, setAirportLoadError] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(RECENT_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) setRecent(parsed.slice(0, 4));
      }
    } catch {
      // Ignore storage access errors
    }

    let active = true;
    void (async () => {
      try {
        const response = await fetch("/api/airports");
        if (!response.ok) {
          throw new Error(`Airport directory request failed (${response.status}).`);
        }

        const data: unknown = await response.json();
        if (!Array.isArray(data)) {
          throw new Error("Airport directory returned an invalid response.");
        }

        const options = data.filter(
          (airport): airport is AirportOption =>
            airport !== null &&
            typeof airport === "object" &&
            typeof airport.iata === "string" &&
            /^[A-Z]{3}$/.test(airport.iata) &&
            typeof airport.city === "string" &&
            typeof airport.name === "string"
        );

        if (!options.length) {
          throw new Error("No scheduled airports were found in the directory.");
        }

        if (active) setAirports(options);
      } catch (loadError) {
        if (active) {
          setAirportLoadError(
            loadError instanceof Error
              ? loadError.message
              : "Unable to load airport suggestions."
          );
        }
      }
    })();

    return () => {
      active = false;
    };
  }, []);

  function saveRecent(entry: RecentRoute) {
    try {
      const filtered = recent.filter(
        (r) =>
          !(
            r.origin === entry.origin &&
            r.dest === entry.dest &&
            r.date === entry.date
          )
      );
      const next = [entry, ...filtered].slice(0, 4);
      setRecent(next);
      window.localStorage.setItem(RECENT_KEY, JSON.stringify(next));
    } catch {
      // Ignore storage access errors
    }
  }

  function swapAirports() {
    setOrigin(dest);
    setDest(origin);
    setError("");
  }

  function handleSearch(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const from = resolveAirport(airports, origin);
    const to = resolveAirport(airports, dest);

    if (
      !from ||
      !to ||
      from.iata === to.iata ||
      !date
    ) {
      setError(
        airportLoadError
          ? "Airport suggestions are unavailable. Please try again later."
          : !from || !to
            ? "Choose a city or airport from the suggestions for both fields."
            : from.iata === to.iata
              ? "Choose two different origin and destination airports."
              : "Choose a valid travel date."
      );
      return;
    }

    setError("");
    saveRecent({ origin: from.iata, dest: to.iata, date });
    router.push(
      `/route/${from.iata}/${to.iata}?date=${encodeURIComponent(date)}`
    );
  }

  return (
    <div className="landing-wrap">
      <section className="landing-hero">
        <div className="eyebrow">AEROINDEX · INDIAN AIRFARE INTELLIGENCE</div>
        <h1>Real fares between Indian cities.</h1>
        <p className="page-subtitle">
          Search a route for live fare observations or ask the assistant below.
        </p>

        <form className="flight-search" onSubmit={handleSearch}>
          <AirportField
            label="FROM"
            value={origin}
            airports={airports}
            onChange={setOrigin}
          />

          <button
            type="button"
            className="swap-button"
            onClick={swapAirports}
            title="Swap origin and destination"
            aria-label="Swap origin and destination"
          >
            ⇄
          </button>

          <AirportField
            label="TO"
            value={dest}
            airports={airports}
            onChange={setDest}
          />

          <label className="search-field date-field">
            <span>DEPARTURE</span>
            <input
              aria-label="Departure date"
              type="date"
              value={date}
              min={addDaysLocal(0)}
              onChange={(e) => setDate(e.target.value)}
              required
            />
            <small>Select travel date</small>
          </label>

          <button className="search-button" type="submit">
            Search fares <span>→</span>
          </button>
        </form>

        <div className="search-helpers">
          <div className="quick-dates">
            <span>Quick dates:</span>
            {[
              { label: "Tomorrow", days: 1 },
              { label: "+3 days", days: 3 },
              { label: "+7 days", days: 7 },
              { label: "+14 days", days: 14 },
            ].map((chip) => {
              const target = addDaysLocal(chip.days);
              return (
                <button
                  key={chip.label}
                  type="button"
                  className={`chip-btn ${date === target ? "active" : ""}`}
                  onClick={() => setDate(target)}
                >
                  {chip.label}
                </button>
              );
            })}
          </div>

          {recent.length > 0 && (
            <div className="recent-routes">
              <span>Recent:</span>
              {recent.map((r) => (
                <button
                  key={`${r.origin}-${r.dest}-${r.date}`}
                  type="button"
                  className="chip-btn"
                  onClick={() =>
                    router.push(
                      `/route/${r.origin}/${r.dest}?date=${encodeURIComponent(
                        r.date
                      )}`
                    )
                  }
                >
                  {r.origin} → {r.dest} ({r.date})
                </button>
              ))}
            </div>
          )}
        </div>

        {airportLoadError && (
          <div className="alert" role="alert">
            Airport suggestions are unavailable: {airportLoadError}
          </div>
        )}

        {error && (
          <div className="alert" role="alert">
            <span>{error}</span>
          </div>
        )}
      </section>

      <section id="assistant" className="landing-assistant">
        <Chat />
      </section>
    </div>
  );
}
