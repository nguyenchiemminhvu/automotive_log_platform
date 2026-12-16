import { useEffect, useRef } from 'react';
import * as L from 'leaflet';
import 'leaflet/dist/leaflet.css';

export type GeoPoint = {
  id: number;
  line_no: number;
  lat: number;
  lon: number;
  altitude: number | null;
  timestamp: string | number | null;
};

type Props = { points: GeoPoint[] };

function escapeHtml(value: unknown): string {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export default function GeoMap({ points }: Props) {
  const elementRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerRef = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    if (!elementRef.current || mapRef.current) return;

    const map = L.map(elementRef.current, {
      zoomControl: true,
      scrollWheelZoom: true,
      preferCanvas: true,
    }).setView([0, 0], 2);

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(map);

    mapRef.current = map;
    layerRef.current = L.layerGroup().addTo(map);
    window.requestAnimationFrame(() => map.invalidateSize());

    return () => {
      map.remove();
      mapRef.current = null;
      layerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const layer = layerRef.current;
    if (!map || !layer) return;

    layer.clearLayers();
    if (points.length === 0) return;

    const coordinates = points.map(point => [point.lat, point.lon] as L.LatLngExpression);

    if (coordinates.length > 1) {
      L.polyline(coordinates, {
        color: '#29a5e0',
        weight: 4,
        opacity: 0.9,
        lineJoin: 'round',
      }).addTo(layer);
    }

    const altitudeValues = points
      .map(point => point.altitude)
      .filter((value): value is number => value !== null && Number.isFinite(value));
    const minAltitude = altitudeValues.length ? Math.min(...altitudeValues) : 0;
    const maxAltitude = altitudeValues.length ? Math.max(...altitudeValues) : 0;

    points.forEach((point, index) => {
      const ratio = maxAltitude > minAltitude && point.altitude !== null
        ? (point.altitude - minAltitude) / (maxAltitude - minAltitude)
        : 0.5;
      const color = index === 0 ? '#35c98a' : index === points.length - 1 ? '#ff765e' : `hsl(${205 - ratio * 35}, 78%, 54%)`;
      const timestamp = point.timestamp === null ? '' : `<div><b>Time:</b> ${escapeHtml(point.timestamp)}</div>`;
      const altitude = point.altitude === null ? '' : `<div><b>Altitude:</b> ${point.altitude.toFixed(2)}</div>`;
      const popup = `<div class="geo-popup"><b>${index === 0 ? 'Start' : index === points.length - 1 ? 'End' : 'GNSS point'}</b>${timestamp}${altitude}<div><b>Latitude:</b> ${point.lat.toFixed(7)}</div><div><b>Longitude:</b> ${point.lon.toFixed(7)}</div><div><b>Source line:</b> ${point.line_no}</div></div>`;
      L.circleMarker([point.lat, point.lon], {
        radius: index === 0 || index === points.length - 1 ? 7 : 4,
        color: '#10202b',
        weight: 1.5,
        fillColor: color,
        fillOpacity: 0.95,
      }).bindPopup(popup).addTo(layer);
    });

    if (coordinates.length === 1) {
      map.setView(coordinates[0], 16);
    } else {
      map.fitBounds(L.latLngBounds(coordinates), { padding: [28, 28], maxZoom: 17 });
    }
    window.requestAnimationFrame(() => map.invalidateSize());
  }, [points]);

  return <div className="geo-map" ref={elementRef} aria-label="Interactive GNSS trajectory map" />;
}
