/**
 * Fetches the staged prevalence layer for one MeSH descriptor.
 *
 * Same-origin through the /si-api proxy, like every other call: the browser never holds a
 * key, and it never talks to WHO or IHME directly. Direct browser calls were rejected at
 * design time because IHME sends no CORS headers and because a live figure would change
 * under a saved runId.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { PrevalenceResponse } from "./types";

export type PrevalenceStatus = "idle" | "loading" | "success" | "error";

export interface PrevalenceState {
  status: PrevalenceStatus;
  data: PrevalenceResponse | null;
  error: string | null;
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

export function usePrevalence(meshUi: string | null, countries: string[], baseUrl = "/si-api") {
  const [state, setState] = useState<PrevalenceState>({ status: "idle", data: null, error: null });
  const inFlight = useRef<AbortController | null>(null);
  const key = `${meshUi ?? ""}|${[...countries].sort().join(",")}`;

  const load = useCallback(async () => {
    if (!meshUi) {
      setState({ status: "idle", data: null, error: null });
      return;
    }
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setState((s) => ({ ...s, status: "loading", error: null }));
    try {
      const q = new URLSearchParams();
      for (const c of countries) q.append("countries", c);
      const suffix = q.toString() ? `?${q}` : "";
      const response = await fetch(`${baseUrl}/v1/epidemiology/${encodeURIComponent(meshUi)}${suffix}`,
                                   { headers: { Accept: "application/json" }, signal: controller.signal });
      if (!response.ok) throw new Error(`prevalence request failed (${response.status})`);
      setState({ status: "success", data: (await response.json()) as PrevalenceResponse, error: null });
    } catch (e) {
      if (isAbort(e)) return;
      setState({ status: "error", data: null, error: e instanceof Error ? e.message : "request failed" });
    }
  }, [meshUi, key]);                                    // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { void load(); }, [load]);
  useEffect(() => () => inFlight.current?.abort(), []);
  return state;
}
