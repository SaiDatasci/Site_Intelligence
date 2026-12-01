/**
 * Typed client for the Hakase Site Intelligence API.
 *
 * Every type comes from `site-intelligence.d.ts`, generated from the live OpenAPI schema:
 *   npx openapi-typescript http://127.0.0.1:8100/openapi.json -o src/api/site-intelligence.d.ts
 * Re-run it whenever the API changes; TypeScript then flags every place the UI must follow.
 *
 * The browser never holds the API key: requests go to a same-origin path (default "/si-api")
 * that a proxy (Vite in development, your backend/gateway in production) forwards with the key.
 */
import type { components } from "./site-intelligence";

type S = components["schemas"];
export type RecommendRequest = S["RecommendRequest"];
export type RecommendResponse = S["RecommendResponse"];
export type RunMetadata = S["RunMetadata"];
export type SiteResult = S["SiteResult"];
export type AreaResult = S["AreaResult"];
export type CriterionValue = S["CriterionValue"];
export type CriterionId = S["CriterionId"];
export type TrialRef = S["TrialRef"];
export type LinkedRegistration = S["LinkedRegistration"];
export type MapFeatureCollection = S["MapFeatureCollection"];
export type MapFeature = S["MapFeature"];
export type ConditionOption = S["ConditionOption"];
export type ConditionSearchResponse = S["ConditionSearchResponse"];
export type SiteProfile = S["SiteProfile"];
export type TrialDetailResponse = S["TrialDetailResponse"];
export type MetaResponse = S["MetaResponse"];
export type ErrorResponse = S["ErrorResponse"];
export type WeightConstraint = S["WeightConstraint"];

/** Every non-2xx response, carrying the API's ErrorResponse fields. */
export class SiteIntelligenceError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, string> = {},
    readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "SiteIntelligenceError";
  }
}

export interface ClientOptions {
  /** Same-origin path forwarded by your proxy. Default "/si-api". */
  baseUrl?: string;
  /** For tests or server-side use (e.g. Node, where the key may be sent directly). */
  fetchImpl?: typeof fetch;
  headers?: Record<string, string>;
}

export interface RecommendResult {
  response: RecommendResponse;
  cache: "HIT" | "MISS" | null;
  runId: string;
}

export function createSiteIntelligenceClient({ baseUrl = "/si-api", fetchImpl, headers = {} }: ClientOptions = {}) {
  const doFetch = fetchImpl ?? ((input: RequestInfo | URL, init?: RequestInit) => fetch(input, init));

  async function call<T>(path: string, init: RequestInit = {}): Promise<{ data: T; headers: Headers }> {
    const response = await doFetch(`${baseUrl}${path}`, {
      ...init,
      headers: { Accept: "application/json", ...(init.body ? { "Content-Type": "application/json" } : {}),
                 ...headers, ...(init.headers as Record<string, string> | undefined) },
    });
    if (!response.ok) {
      let body: Partial<ErrorResponse> = {};
      try { body = (await response.json()) as ErrorResponse; } catch { /* non-JSON error (proxy, network) */ }
      throw new SiteIntelligenceError(
        response.status,
        body.code ?? `http_${response.status}`,
        body.message ?? response.statusText,
        body.details ?? {},
        response.headers.get("X-Request-ID"),
      );
    }
    return { data: (await response.json()) as T, headers: response.headers };
  }

  const query = (params: Record<string, string | number | boolean | undefined>) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined) q.set(k, String(v));
    const s = q.toString();
    return s ? `?${s}` : "";
  };

  return {
    meta: (signal?: AbortSignal) => call<MetaResponse>("/v1/meta", { signal }).then((r) => r.data),

    searchConditions: (q: string, opts: { limit?: number; allCategories?: boolean; signal?: AbortSignal } = {}) =>
      call<ConditionSearchResponse>(
        `/v1/conditions/search${query({ q, limit: opts.limit, allCategories: opts.allCategories })}`,
        { signal: opts.signal },
      ).then((r) => r.data),

    async recommend(body: RecommendRequest, opts: { limit?: number; signal?: AbortSignal } = {}): Promise<RecommendResult> {
      const { data, headers } = await call<RecommendResponse>(`/v1/recommendations${query({ limit: opts.limit })}`, {
        method: "POST", body: JSON.stringify(body), signal: opts.signal,
      });
      const cache = headers.get("X-Cache");
      return { response: data, cache: cache === "HIT" || cache === "MISS" ? cache : null, runId: data.run.runId };
    },

    runMap: (runId: string, signal?: AbortSignal) =>
      call<MapFeatureCollection>(`/v1/recommendations/${encodeURIComponent(runId)}/map`, { signal }).then((r) => r.data),

    areas: (body: RecommendRequest, opts: { limit?: number; sort?: "competition" | "activity" | "recruiting";
                                             signal?: AbortSignal } = {}) =>
      call<AreaResult[]>(`/v1/areas${query({ limit: opts.limit, sort: opts.sort })}`, {
        method: "POST", body: JSON.stringify(body), signal: opts.signal,
      }).then((r) => r.data),

    site: (siteId: string, opts: { offset?: number; limit?: number; signal?: AbortSignal } = {}) =>
      call<SiteProfile>(`/v1/sites/${encodeURIComponent(siteId)}${query({ offset: opts.offset, limit: opts.limit })}`,
                        { signal: opts.signal }).then((r) => r.data),

    /** Trial UID ("CTGOV:NCT…"), NCT number or EU CT number. */
    trial: (ref: string, signal?: AbortSignal) =>
      call<TrialDetailResponse>(`/v1/trials/${encodeURIComponent(ref)}`, { signal }).then((r) => r.data),
  };
}

export type SiteIntelligenceClient = ReturnType<typeof createSiteIntelligenceClient>;

/** Default client for the app (same-origin, proxied). */
export const siteIntelligence = createSiteIntelligenceClient();
