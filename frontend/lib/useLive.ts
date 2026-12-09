"use client";
import { useEffect, useRef, useState } from "react";
import { API } from "./api";

export type LiveEvent = { type: string; origin?: string; dest?: string; date?: string; status?: string; min_fare?: number | null };

/** Subscribes to the server-sent event stream; reconnects automatically (EventSource does this natively). */
export function useLive(onEvent: (e: LiveEvent) => void) {
  const [connected, setConnected] = useState(false);
  const cb = useRef(onEvent);
  cb.current = onEvent;
  useEffect(() => {
    const es = new EventSource(`${API}/api/stream`);
    es.addEventListener("hello", () => setConnected(true));
    es.addEventListener("update", (m) => { try { cb.current(JSON.parse((m as MessageEvent).data)); } catch {} });
    es.onerror = () => setConnected(false);
    return () => es.close();
  }, []);
  return connected;
}
