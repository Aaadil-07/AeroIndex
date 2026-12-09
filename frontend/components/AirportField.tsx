"use client";

import { useId, useMemo, useState } from "react";
import { AirportOption, searchAirports } from "@/lib/airports";

type Props = {
  label: string;
  value: string;
  airports: AirportOption[];
  onChange: (value: string) => void;
};

export default function AirportField({
  label,
  value,
  airports,
  onChange,
}: Props) {
  const inputId = useId();
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const matches = useMemo(
    () => searchAirports(airports, value),
    [airports, value]
  );

  function choose(airport: AirportOption) {
    onChange(`${airport.city || airport.name} (${airport.iata})`);
    setOpen(false);
  }

  function handleKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Escape") {
      setOpen(false);
      return;
    }

    if (!matches.length) return;

    if (event.key === "ArrowDown") {
      event.preventDefault();
      setOpen(true);
      setActiveIndex((index) => (index + 1) % matches.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setOpen(true);
      setActiveIndex((index) => (index - 1 + matches.length) % matches.length);
    } else if (event.key === "Enter" && open) {
      event.preventDefault();
      choose(matches[activeIndex] ?? matches[0]);
    }
  }

  return (
    <div className="search-field airport-field">
      <label htmlFor={inputId}>{label}</label>
      <div className="field-control">
        <input
          id={inputId}
          aria-label={`${label} city or airport`}
          aria-autocomplete="list"
          aria-controls={`${inputId}-options`}
          aria-expanded={open && matches.length > 0}
          aria-activedescendant={
            open && matches.length > 0
              ? `${inputId}-option-${activeIndex}`
              : undefined
          }
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
            setActiveIndex(0);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={handleKeyDown}
          placeholder="City, airport, or code"
          autoComplete="off"
        />
      </div>
      <small>Type a city or airport name</small>
      {open && matches.length > 0 && (
        <div
          className="airport-options"
          id={`${inputId}-options`}
          role="listbox"
          aria-label={`${label} airport suggestions`}
        >
          {matches.map((airport, index) => (
            <button
              type="button"
              role="option"
              aria-selected={index === activeIndex}
              id={`${inputId}-option-${index}`}
              className={`airport-option ${index === activeIndex ? "active" : ""}`}
              key={airport.iata}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(airport)}
            >
              <span className="airport-option-copy">
                <strong>{airport.city || airport.name}</strong>
                <small>{airport.name}</small>
              </span>
              <span className="airport-option-code">{airport.iata}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
