import { CircleMarker, MapContainer, Popup, TileLayer, Tooltip } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import type { MapFeature, MapFeatureCollection } from "../../api/siteIntelligence";
import { pct, titleCase } from "./format";

/**
 * GeoJSON from GET /v1/recommendations/{runId}/map. GeoJSON (RFC 7946) orders coordinates
 * [longitude, latitude]; Leaflet wants [latitude, longitude] — converted in `latLng` below.
 * Positions are registry city centroids (precision CITY): several sites in one city share a
 * point. CTIS-only sites have no coordinates yet (roadmap 9b: gazetteer).
 */
const latLng = (f: MapFeature): [number, number] => {
  const [lon, lat] = f.geometry.coordinates;
  return [lat, lon];
};

interface Props {
  map: MapFeatureCollection | null;
  selectedSiteId: string | null;
  onSelect: (siteId: string) => void;
  height?: number;
}

export function SiteMap({ map, selectedSiteId, onSelect, height = 420 }: Props) {
  const features = map?.features ?? [];
  const sites = features.filter((f) => f.properties.kind === "site");
  const areas = features.filter((f) => f.properties.kind === "area");
  const center = features.length > 0 ? latLng(features[0]) : ([20, 0] as [number, number]);

  return (
    <div className="si-map">
      <MapContainer key={map?.runId ?? "empty"} center={center} zoom={features.length > 0 ? 5 : 2} style={{ height }}
                    scrollWheelZoom>
        <TileLayer url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
                   attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' />
        {areas.map((f) => (
          <CircleMarker key={f.id} center={latLng(f)} radius={8 + Math.sqrt(f.properties.distinctTrials ?? 0) * 3}
                        pathOptions={{ color: "#64748b", weight: 1, fillOpacity: 0.12 }}>
            <Tooltip>
              {titleCase(f.properties.name)} — {f.properties.distinctTrials ?? 0} trials,{" "}
              {f.properties.recruitingTrials ?? 0} recruiting
              {(f.properties.maskedLocationCount ?? 0) > 0 && `, ${f.properties.maskedLocationCount} masked locations`}
            </Tooltip>
          </CircleMarker>
        ))}
        {sites.map((f) => {
          const selected = f.properties.refId === selectedSiteId;
          return (
            <CircleMarker key={f.id} center={latLng(f)} radius={5 + (f.properties.topKAcceptability ?? 0) * 12}
                          eventHandlers={{ click: () => onSelect(f.properties.refId) }}
                          pathOptions={{ color: selected ? "#b91c1c" : "#1d4ed8", weight: selected ? 3 : 1, fillOpacity: 0.7 }}>
              <Popup>
                <strong>{f.properties.name}</strong><br />
                P(top K): {pct(f.properties.topKAcceptability, 1)}<br />
                {f.properties.distinctTrials ?? 0} trials in window
              </Popup>
            </CircleMarker>
          );
        })}
      </MapContainer>
      <p className="si-muted">Positions are city centres from the registries. Sites without registry coordinates are not shown.</p>
    </div>
  );
}
