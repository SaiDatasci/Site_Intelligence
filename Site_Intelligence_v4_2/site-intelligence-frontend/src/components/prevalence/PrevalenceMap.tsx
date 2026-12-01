/**
 * Choropleth of staged prevalence, shaded by `prevalencePct`.
 *
 * SHADING HONESTY. Two rules the colour scale must not break:
 *  1. A country with no staged estimate is rendered as "no data" (hatched, not pale) —
 *     absent is not low. Several indications legitimately have no estimate at all.
 *  2. A source whose metric is NUMBER has no `prevalencePct`, so it cannot be shaded; the
 *     component says so instead of mapping raw counts onto a percentage ramp.
 *
 * GEOMETRY. Country polygons are NOT bundled — a world-boundary GeoJSON is ~250 KB–2 MB
 * and is a licensing decision of its own (Natural Earth is public domain, GADM is not
 * redistributable commercially). Pass one in via `boundaries`; until then the component
 * degrades to proportional circle markers at country centroids, which needs no polygons
 * and is honest about its own precision.
 */
import { useMemo } from "react";
import { CircleMarker, GeoJSON, MapContainer, TileLayer, Tooltip } from "react-leaflet";
// Imported here as well as in SiteMap. Bundlers de-duplicate it, and without a local
// import this component renders unstyled the moment SiteMap is lazy-loaded, moved or
// removed — an invisible dependency on an unrelated component's side effect.
import "leaflet/dist/leaflet.css";
import { COUNTRY_CENTROIDS, type LatLon } from "./centroids";
import { colourFor, markersFor, NO_DATA, quantileBreaks, RAMP } from "./scale";
import type { PrevalenceCountry, PrevalenceSourceBlock } from "./types";

/**
 * Minimal structural type for the boundary collection. Declared locally rather than
 * imported from "geojson" on purpose: @types/geojson is present in the pnpm store only as
 * a transitive dependency of @types/leaflet and is not hoisted, so importing it would
 * force a new direct devDependency and a lockfile change before the repo would install.
 */
export interface BoundaryFeatureCollection {
  type: "FeatureCollection";
  features: Array<{
    type: "Feature";
    properties: Record<string, unknown> | null;
    geometry: unknown;
  }>;
}

interface Props {
  block: PrevalenceSourceBlock | null;
  /** Optional world boundaries keyed by ISO alpha-2 in `feature.properties.iso_a2`. */
  boundaries?: BoundaryFeatureCollection | null;
  /**
   * Country centroids [lat, lon] for the no-polygon fallback. Defaults to the bundled
   * table, so the fallback draws something without the caller having to supply one —
   * before this default it silently rendered an empty map.
   */
  centroids?: Readonly<Record<string, LatLon>>;
  selectedCountries: string[];
  height?: number;
  /**
   * Render a labelled SAMPLE dataset when the API returns nothing.
   *
   * OFF by default and ignored outside a dev build. It exists to exercise the render
   * path without a populated crosswalk, and it is deliberately NOT a silent fallback on
   * empty data: the empty state is the normal production state until `mesh_cause_map`
   * is reviewed, so a fallback that triggers on "no data" would put invented prevalence
   * next to a site shortlist in every real session. When active the map is watermarked
   * and the figures are not real.
   */
  devSample?: boolean;
}

/** Illustrative figures for `devSample`. Not prevalence; never rendered unwatermarked. */
const SAMPLE_ROWS: PrevalenceCountry[] = [
  { countryIso: "DE", year: 2021, metric: "PERCENT", value: 5.2, prevalencePct: 5.2,
    lowerBound: 3.4, upperBound: 6.8, sex: "BOTH", ageGroup: "ALL_AGES" },
  { countryIso: "ES", year: 2021, metric: "PERCENT", value: 4.8, prevalencePct: 4.8,
    lowerBound: 2.9, upperBound: 6.2, sex: "BOTH", ageGroup: "ALL_AGES" },
  { countryIso: "US", year: 2021, metric: "PERCENT", value: 6.1, prevalencePct: 6.1,
    lowerBound: 4.2, upperBound: 7.9, sex: "BOTH", ageGroup: "ALL_AGES" },
] as PrevalenceCountry[];

export function PrevalenceMap({ block, boundaries = null, centroids = COUNTRY_CENTROIDS,
                                selectedCountries, height = 320, devSample = false }: Props) {
  const sampling = devSample && import.meta.env.DEV && (block == null || block.countries.length === 0);
  const rows: PrevalenceCountry[] = sampling ? SAMPLE_ROWS : (block?.countries ?? []);
  const byCountry = useMemo(() => {
    const m = new Map<string, PrevalenceCountry>();
    for (const c of rows) m.set(c.countryIso, c);
    return m;
  }, [rows]);

  const breaks = useMemo(
    () => quantileBreaks([...byCountry.values()].map((c) => c.prevalencePct ?? NaN)),
    [byCountry]);

  const shadeable = [...byCountry.values()].some((c) => c.prevalencePct != null);

  /** Fallback markers, computed by the shared pure helper so it can be unit tested. */
  const markers = useMemo(
    () => markersFor(rows, centroids, breaks), [rows, centroids, breaks]);

  if (!block && !sampling) {
    return <div className="si-prev-map-empty" style={{ height }}>Select an indication to see burden estimates.</div>;
  }
  // Only a real block can be unshadeable; the sample rows are always percentages.
  if (block && !sampling && !shadeable) {
    // Two different reasons land here and must not be conflated. With no rows at all the
    // earlier wording claimed the source "reports this indication as NUMBER" — inferred
    // from `countries[0]?.metric ?? "NUMBER"` on an empty array, which asserted a metric
    // nobody had published.
    const metrics = [...new Set(block.countries.map((c) => c.metric))];
    return (
      <div className="si-prev-map-empty" style={{ height }}>
        {metrics.length === 0 ? (
          <>
            {block.source.sourceName} has no estimate staged for the selected countries.
            The indication is mapped, so this is missing data rather than an unmapped concept.
          </>
        ) : (
          <>
            {block.source.sourceName} reports this indication as <strong>{metrics.join(" / ")}</strong>,
            which has no percentage to shade. Figures are in the table below.
          </>
        )}
      </div>
    );
  }

  return (
    <div className="si-prev-map"
         // Explicit box. Leaflet measures its container on mount; a parent with no
         // resolved height leaves the map at 0px and nothing is drawn.
         style={{ height: `${height}px`, width: "100%", display: "block" }}>
      {sampling && (
        <div className="si-prev-sample" role="status">
          SAMPLE DATA — illustrative figures, not prevalence
        </div>
      )}
      <MapContainer center={[25, 10]} zoom={1} scrollWheelZoom={false} style={{ height: "100%", width: "100%" }}>
        <TileLayer attribution='&copy; OpenStreetMap contributors'
                   url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
        {boundaries ? (
          <GeoJSON
            // react-leaflet types `data` against @types/geojson, which is not hoisted here;
            // the structural shape is identical, so the cast is safe and local.
            data={boundaries as unknown as Parameters<typeof GeoJSON>[0]["data"]}
            style={(feature) => {
              const iso = String(feature?.properties?.iso_a2 ?? "").toUpperCase();
              const row = byCountry.get(iso);
              return {
                fillColor: colourFor(row?.prevalencePct ?? null, breaks),
                fillOpacity: row ? 0.78 : 0.35,
                color: selectedCountries.includes(iso) ? "#0f172a" : "#94a3b8",
                weight: selectedCountries.includes(iso) ? 2 : 0.5,
                dashArray: row ? undefined : "3 3",      // hatched = no data, never "low"
              };
            }}
          />
        ) : (
          markers.map(({ iso, at, radius, fillOpacity, colour }) => {
            const row = byCountry.get(iso)!;
            return (
              <CircleMarker key={iso} center={at as [number, number]} radius={radius}
                            pathOptions={{ fillColor: colour, fillOpacity,
                                           color: selectedCountries.includes(iso) ? "#0f172a" : "#475569",
                                           weight: selectedCountries.includes(iso) ? 2 : 1 }}>
                <Tooltip>
                  <strong>{iso}</strong> · {row.prevalencePct?.toFixed(2) ?? "—"}%
                  {row.lowerBound != null && row.upperBound != null && (
                    <> ({row.lowerBound.toFixed(2)}–{row.upperBound.toFixed(2)})</>
                  )}
                  <br />{row.year} · {row.metric}
                </Tooltip>
              </CircleMarker>
            );
          })
        )}
      </MapContainer>
      <div className="si-prev-legend">
        {RAMP.map((c, i) => (
          <span key={c}><i style={{ background: c }} />{i === 0 ? "low" : i === RAMP.length - 1 ? "high" : ""}</span>
        ))}
        <span className="si-prev-legend-nodata"><i style={{ background: NO_DATA }} />no data</span>
      </div>
    </div>
  );
}

export { colourFor, quantileBreaks } from "./scale";   // re-exported for convenience
