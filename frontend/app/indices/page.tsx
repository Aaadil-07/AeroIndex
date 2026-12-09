"use client";

import { useCallback, useEffect, useState } from "react";
import LineChart from "@/components/LineChart";
import { IndexData, get, pct } from "@/lib/api";

export default function PriceIndicesPage() {
  const [hours, setHours] = useState(72);
  const [index, setIndex] = useState<IndexData | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const data = await get<IndexData>("/api/index", { hours });
      setIndex(data);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load index data");
    }
  }, [hours]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="wrap">
      <div className="page-header-bar">
        <div>
          <div className="eyebrow">BENCHMARK</div>
          <h1>Price indices</h1>
          <p className="page-subtitle">
            National Indian domestic airfare index derived from observed route
            series.
          </p>
        </div>

        <select
          value={hours}
          onChange={(e) => setHours(+e.target.value)}
          aria-label="Index window"
        >
          <option value={24}>24 hours</option>
          <option value={72}>72 hours</option>
          <option value={168}>7 days</option>
        </select>
      </div>

      {error && <div className="alert">{error}</div>}

      <section className="stats">
        <div className="stat">
          <b>{index?.latest == null ? "—" : index.latest.toFixed(2)}</b>
          <span>Latest Aeroindex</span>
        </div>
        <div className="stat">
          <b>{pct(index?.change_pct)}</b>
          <span>Change ({hours}h)</span>
        </div>
        <div className="stat">
          <b>{index?.n_series ?? "—"}</b>
          <span>Included route-date series</span>
        </div>
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">INDEX SERIES</div>
            <h2>National airfare index history</h2>
          </div>
        </div>

        <LineChart
          height={250}
          format={(n) => n.toFixed(1)}
          series={[
            {
              name: "Aeroindex",
              color: "var(--navy)",
              points: (index?.series ?? []).map((p) => ({
                ts: p.ts,
                min: p.value,
              })),
            },
          ]}
        />

        {index?.definition && (
          <p className="panel-foot">
            <strong>Methodology:</strong> {index.definition}
          </p>
        )}
      </section>
    </div>
  );
}
