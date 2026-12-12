/**
 * Reusable MapLibre GL JS mapping module shared across StockMesh:
 * - Find Stock Nearby
 * - Transport & Deliveries (routes, vehicle pins, real-data heatmap)
 * - Registration Shop Location Picker
 * - Admin/Network Map (/dashboard/map)
 */

let cachedGeoConfig = null;

export async function getGeoConfig() {
  if (!cachedGeoConfig) {
    try {
      const res = await fetch("/geo/config", { cache: "no-store" });
      cachedGeoConfig = res.ok ? await res.json() : { mode: "local-vector" };
    } catch {
      cachedGeoConfig = { mode: "local-vector", attribution: "StockMesh Local Vector Basemap" };
    }
  }
  return cachedGeoConfig;
}

function buildLocalVectorGeoJSON() {
  // Subtle light grid + regional corridors & waterways centered across Western India (Pune/Mumbai/Nashik)
  const gridLines = [];
  for (let lon = 72.0; lon <= 76.0; lon += 0.05) {
    gridLines.push({
      type: "Feature",
      geometry: { type: "LineString", coordinates: [[lon, 17.5], [lon, 20.5]] },
      properties: { kind: "grid" },
    });
  }
  for (let lat = 17.5; lat <= 20.5; lat += 0.05) {
    gridLines.push({
      type: "Feature",
      geometry: { type: "LineString", coordinates: [[72.0, lat], [76.0, lat]] },
      properties: { kind: "grid" },
    });
  }

  // Representative highway corridors & river basins for clean street-map context when offline
  const waterways = [
    {
      type: "Feature",
      geometry: {
        type: "Polygon",
        coordinates: [[[73.79, 18.515], [73.83, 18.522], [73.865, 18.532], [73.92, 18.545], [73.92, 18.539], [73.865, 18.527], [73.83, 18.517], [73.79, 18.51], [73.79, 18.515]]],
      },
      properties: { name: "Mula-Mutha River" },
    },
    {
      type: "Feature",
      geometry: {
        type: "Polygon",
        coordinates: [[[72.81, 18.92], [72.87, 19.04], [72.93, 19.16], [72.97, 19.16], [72.91, 19.04], [72.86, 18.92], [72.81, 18.92]]],
      },
      properties: { name: "Thane Creek" },
    },
  ];
  const roads = [
    [[73.8567, 18.5204], [73.76, 18.59], [73.5, 18.75], [73.1, 18.98], [72.8777, 19.0760]],
    [[73.78, 18.52], [73.8567, 18.5204], [73.94, 18.54]],
    [[73.8567, 18.45], [73.8567, 18.5204], [73.8567, 18.63]],
    [[73.81, 18.49], [73.8567, 18.5204], [73.91, 18.56]],
    [[72.82, 18.95], [72.8777, 19.0760], [72.97, 19.22]],
    [[73.8567, 18.5204], [73.85, 19.2], [73.7898, 19.9975]],
  ].map((coords) => ({
    type: "Feature",
    geometry: { type: "LineString", coordinates: coords },
    properties: { kind: "arterial" },
  }));

  return {
    grid: { type: "FeatureCollection", features: gridLines },
    water: { type: "FeatureCollection", features: waterways },
    roads: { type: "FeatureCollection", features: roads },
  };
}

export function buildMapStyle(config, { theme = "light", styleMode = "local" } = {}) {
  if (config?.style_url && styleMode === "local" && theme !== "dark") {
    return config.style_url;
  }
  const vec = buildLocalVectorGeoJSON();
  const sources = {
    "local-grid": { type: "geojson", data: vec.grid },
    "local-water": { type: "geojson", data: vec.water },
    "local-roads": { type: "geojson", data: vec.roads },
  };
  const isDark = theme === "dark";
  const layers = isDark
    ? [
        { id: "bg", type: "background", paint: { "background-color": "#0b101d" } },
        { id: "grid-line", type: "line", source: "local-grid", paint: { "line-color": "#162036", "line-width": 1 } },
        { id: "water-fill", type: "fill", source: "local-water", paint: { "fill-color": "#101b33", "fill-opacity": 0.95 } },
        { id: "roads-casing", type: "line", source: "local-roads", paint: { "line-color": "#1f2b45", "line-width": 5 } },
        { id: "roads-core", type: "line", source: "local-roads", paint: { "line-color": "#2b3959", "line-width": 2.4 } },
      ]
    : [
        { id: "bg", type: "background", paint: { "background-color": "#f3f6f4" } },
        { id: "grid-line", type: "line", source: "local-grid", paint: { "line-color": "#e3ebe6", "line-width": 1 } },
        { id: "water-fill", type: "fill", source: "local-water", paint: { "fill-color": "#cfe7f7", "fill-opacity": 0.9 } },
        { id: "roads-casing", type: "line", source: "local-roads", paint: { "line-color": "#d7e0db", "line-width": 5 } },
        { id: "roads-core", type: "line", source: "local-roads", paint: { "line-color": "#ffffff", "line-width": 2.8 } },
      ];

  if (styleMode === "satellite" || styleMode === "hybrid") {
    sources["esri-imagery"] = {
      type: "raster",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
      tileSize: 256,
      maxzoom: 18,
      attribution: "Imagery © Esri, Maxar, Earthstar Geographics",
    };
    layers.push({ id: "esri-imagery-layer", type: "raster", source: "esri-imagery", paint: { "raster-opacity": 0.96 } });
    if (styleMode === "hybrid") {
      sources["esri-roads"] = {
        type: "raster",
        tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}"],
        tileSize: 256,
        maxzoom: 18,
      };
      sources["esri-labels"] = {
        type: "raster",
        tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}"],
        tileSize: 256,
        maxzoom: 18,
      };
      layers.push({ id: "esri-roads-layer", type: "raster", source: "esri-roads", paint: { "raster-opacity": 0.92 } });
      layers.push({ id: "esri-labels-layer", type: "raster", source: "esri-labels", paint: { "raster-opacity": 0.95 } });
    }
  } else if (styleMode === "street") {
    sources["street-tiles"] = {
      type: "raster",
      tiles: [config?.tile_url || "https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png"],
      tileSize: 256,
      maxzoom: 19,
      attribution: config?.attribution || "© OpenStreetMap contributors © CARTO",
    };
    layers.push({ id: "street-tiles-layer", type: "raster", source: "street-tiles", paint: { "raster-opacity": 0.96 } });
  } else if (styleMode === "terrain") {
    sources["terrain-tiles"] = {
      type: "raster",
      tiles: ["https://tile.opentopomap.org/{z}/{x}/{y}.png"],
      tileSize: 256,
      maxzoom: 17,
      attribution: "Map data © OpenStreetMap contributors, SRTM | Style © OpenTopoMap",
    };
    layers.push({ id: "terrain-tiles-layer", type: "raster", source: "terrain-tiles", paint: { "raster-opacity": 0.92 } });
  } else if (!isDark && config?.tile_url) {
    sources["raster-base"] = {
      type: "raster",
      tiles: [config.tile_url],
      tileSize: 256,
      attribution: config.attribution || "",
    };
    layers.push({ id: "raster-base-layer", type: "raster", source: "raster-base", paint: { "raster-opacity": 0.92 } });
  }

  return {
    version: 8,
    sources,
    layers,
  };
}

export async function createStockMeshMap(
  container,
  {
    center = [73.8567, 18.5204],
    zoom = 11.5,
    theme = "light",
    styleMode = "local",
    controls = false,
    onStyleFallback = null,
  } = {}
) {
  const ml = globalThis.maplibregl;
  if (!ml) {
    throw new Error("MapLibre GL JS library is not loaded");
  }
  const config = await getGeoConfig();
  let activeStyleMode = styleMode;
  const style = buildMapStyle(config, { theme, styleMode });

  const map = new ml.Map({
    container,
    style,
    center,
    zoom,
    maxZoom: 19,
    attributionControl: true,
  });

  if (controls) {
    map.addControl(new ml.NavigationControl({ showCompass: true, showZoom: true, visualizePitch: true }), "bottom-right");
    map.addControl(new ml.ScaleControl({ maxWidth: 110, unit: "metric" }), "bottom-left");
    map.addControl(new ml.FullscreenControl(), "top-right");
  }

  let tileErrors = 0;
  let fallbackTriggered = false;
  map.on("error", (ev) => {
    if (activeStyleMode !== "local" && !fallbackTriggered && (ev?.sourceId || "").match(/esri|street|terrain/)) {
      tileErrors += 1;
      if (tileErrors >= 2) {
        fallbackTriggered = true;
        const prev = activeStyleMode;
        activeStyleMode = "local";
        // Hide failing external raster layer cleanly so local vector map renders without a blank canvas
        ["esri-imagery-layer", "esri-roads-layer", "esri-labels-layer", "street-tiles-layer", "terrain-tiles-layer"].forEach((lid) => {
          if (map.getLayer(lid)) map.setLayoutProperty(lid, "visibility", "none");
        });
        if (onStyleFallback) {
          onStyleFallback(prev, "External tile provider unavailable offline or blocked; switched to local vector basemap.");
        }
      }
    }
  });

  const markers = [];
  await new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (!settled) {
        settled = true;
        resolve();
      }
    };
    map.once("load", finish);
    setTimeout(finish, 1800);
  });

  return {
    map,
    config,
    addMarker(lngLat, element, popupHtml = null) {
      const m = new ml.Marker({ element }).setLngLat(lngLat);
      if (popupHtml) {
        const popup = new ml.Popup({ offset: 18 }).setHTML(popupHtml);
        m.setPopup(popup);
      }
      m.addTo(map);
      markers.push(m);
      return m;
    },
    clearMarkers() {
      while (markers.length) {
        markers.pop().remove();
      }
    },
    setGeoJSON(sourceId, data) {
      const existing = map.getSource(sourceId);
      if (existing) {
        existing.setData(data);
      } else {
        map.addSource(sourceId, { type: "geojson", data });
      }
    },
    fitCoordinates(coords, padding = 64, maxZoom = 14.5) {
      if (!coords || !coords.length) return;
      if (coords.length === 1) {
        map.easeTo({ center: coords[0], zoom: 12.5 });
        return;
      }
      const bounds = coords.reduce(
        (b, c) => b.extend(c),
        new ml.LngLatBounds(coords[0], coords[0])
      );
      map.fitBounds(bounds, { padding, maxZoom, duration: 500 });
    },
    resetOrientation() {
      map.easeTo({ bearing: 0, pitch: 0, duration: 300 });
    },
    destroy() {
      this.clearMarkers();
      try {
        map.remove();
      } catch {
        // Ignore already removed instance
      }
    },
  };
}
