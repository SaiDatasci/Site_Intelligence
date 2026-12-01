/**
 * Types for GET /v1/epidemiology/{meshUi}.
 *
 * Aliased from the generated client, not hand-written: if the response schema changes,
 * this module must fail to compile rather than silently read a field the API no longer
 * sends. Regenerate with
 *   npx openapi-typescript http://127.0.0.1:8100/openapi.json -o src/api/site-intelligence.d.ts
 */
import type { components } from "../../api/site-intelligence";

type S = components["schemas"];

export type PrevalenceSourceOut = S["PrevalenceSourceOut"];
export type PrevalenceCountry = S["PrevalenceCountry"];
export type PrevalenceSourceBlock = S["PrevalenceSourceBlock"];
export type PrevalenceResponse = S["PrevalenceResponse"];

/**
 * Narrowed locally. OpenAPI emits these as bare strings, but the choropleth must branch on
 * them: RATE_PER_100K and NUMBER are not percentages, and a NUMBER source has no density to
 * shade at all. BROADER/NARROWER means the figure is not a like-for-like estimate.
 */
export type PrevalenceMetric = "PERCENT" | "RATE_PER_100K" | "NUMBER";
export type MatchTier = "EXACT" | "BROADER" | "NARROWER" | "MANUAL";

export const metricOf = (country: PrevalenceCountry): PrevalenceMetric =>
  country.metric as PrevalenceMetric;

export const tierOf = (block: PrevalenceSourceBlock): MatchTier =>
  block.matchTier as MatchTier;
