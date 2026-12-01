/**
 * React hooks over the typed client: loading/error state, request cancellation, and
 * the follow-up map request for each recommendation run.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  siteIntelligence,
  SiteIntelligenceError,
  type ConditionOption,
  type MapFeatureCollection,
  type RecommendRequest,
  type RecommendResponse,
  type SiteIntelligenceClient,
} from "../api/siteIntelligence";

export type Status = "idle" | "loading" | "success" | "error";

export interface RecommendationsState {
  status: Status;
  data: RecommendResponse | null;
  map: MapFeatureCollection | null;
  cache: "HIT" | "MISS" | null;
  error: SiteIntelligenceError | null;
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

function asApiError(e: unknown): SiteIntelligenceError {
  return e instanceof SiteIntelligenceError
    ? e
    : new SiteIntelligenceError(0, "network_error", e instanceof Error ? e.message : "request failed");
}

/** Run a recommendation; a new run cancels the one in flight. The map loads right after. */
export function useRecommendations(client: SiteIntelligenceClient = siteIntelligence) {
  const [state, setState] = useState<RecommendationsState>({
    status: "idle", data: null, map: null, cache: null, error: null,
  });
  const inFlight = useRef<AbortController | null>(null);

  const run = useCallback(async (request: RecommendRequest, limit?: number) => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setState((s) => ({ ...s, status: "loading", error: null }));
    try {
      const { response, cache } = await client.recommend(request, { limit, signal: controller.signal });
      setState({ status: "success", data: response, map: null, cache, error: null });
      const map = await client.runMap(response.run.runId, controller.signal);
      setState((s) => (s.data?.run.runId === response.run.runId ? { ...s, map } : s));
    } catch (e) {
      if (isAbort(e)) return;
      setState((s) => ({ ...s, status: "error", error: asApiError(e) }));
    }
  }, [client]);

  useEffect(() => () => inFlight.current?.abort(), []);
  return { ...state, run };
}

/** Debounced indication typeahead (≥ 2 characters). */
export function useConditionSearch(query: string, debounceMs = 250, client: SiteIntelligenceClient = siteIntelligence) {
  const [options, setOptions] = useState<ConditionOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<SiteIntelligenceError | null>(null);

  useEffect(() => {
    const q = query.trim();
    if (q.length < 2) {
      setOptions([]);
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setLoading(true);
      try {
        const result = await client.searchConditions(q, { limit: 10, signal: controller.signal });
        setOptions(result.options);
        setError(null);
      } catch (e) {
        if (!isAbort(e)) setError(asApiError(e));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, debounceMs);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query, debounceMs, client]);

  return { options, loading, error };
}
