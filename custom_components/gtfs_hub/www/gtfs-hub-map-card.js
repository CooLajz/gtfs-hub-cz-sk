// HA may replace both customElements and HTMLElement during frontend startup.
// Wait before declaring classes, so cards use the final scoped-registry polyfill.
// Standalone previews without the HA root keep registering immediately.
if (globalThis.document?.querySelector?.("home-assistant")) {
  // Do not bind whenDefined() to the old registry: its promise can stay pending.
  while (!customElements.get("home-assistant")) {
    await new Promise(resolve => setTimeout(resolve, 25));
  }
}

// Version the dictionary with the card to invalidate browser caches.
const { resolveLanguage, validateLanguage, locale, translate, languageOptions, editorConfig } =
  await import(new URL("./localize.js", import.meta.url).href + new URL(import.meta.url).search);

/* Vehicle data travel through HA WebSocket; no per-vehicle entities. */
const TYPE = "gtfs-hub-map-card";
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
// Match the transport symbols used by the departures card.
const TRANSPORT_ICONS = {
  tram: "tram",
  bus: "bus",
  rail: "train",
  trolleybus: "bus-electric",
  subway: "subway-variant",
  ferry: "ferry",
  aerial_lift: "gondola",
  cable_tram: "tram",
  funicular: "train",
  monorail: "train",
};
const directionColor = (direction) =>
  String(direction) === "0"
    ? "#16834a"
    : String(direction) === "1"
      ? "#1769c2"
      : "#586777";
const vehicleIcon = (mode) =>
  Object.hasOwn(TRANSPORT_ICONS, mode) ? TRANSPORT_ICONS[mode] : "map-marker";
let leaflet;
function loadMap() {
  if (window.L) return Promise.resolve(window.L);
  if (!leaflet)
    leaflet = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/gtfs_hub/map-vendor/leaflet.js";
      script.onload = () => resolve(window.L);
      script.onerror = () => {
        leaflet = null;
        script.remove();
        reject(new Error("map.library_error"));
      };
      document.head.append(script);
    });
  return leaflet;
}
const css = `:host{display:block}*{box-sizing:border-box}ha-card{display:block;overflow:hidden;background:var(--ha-card-background,var(--card-background-color,#fff));color:var(--primary-text-color,#172b3a);border-radius:16px}header{padding:12px 16px;display:flex;align-items:center;gap:12px}.heading{flex:1;min-width:0}h2{font-size:18px;line-height:1.3;margin:0;overflow-wrap:anywhere}header button{flex-shrink:0}header button[aria-checked="true"]{background:var(--primary-color,#1769c2);color:var(--text-primary-color,#fff);border-color:var(--primary-color,#1769c2)}button,select{font:inherit;padding:8px;border:1px solid var(--divider-color,#ccc);border-radius:8px;background:var(--card-background-color,#fff);color:var(--primary-text-color,#172b3a)}button{cursor:pointer}.detail{padding:10px 16px;font-size:13px;line-height:1.5}.status{margin-top:4px;font-size:12px;line-height:1.4;overflow-wrap:anywhere;color:var(--secondary-text-color,#536475)}.stops-status{margin-top:4px;color:var(--warning-color,#a46600);font-size:12px;line-height:1.4}.stops-status[hidden]{display:none}.map{height:var(--map-height,400px);isolation:isolate;background:#e6ede9}.vehicle{background:none;border:0;text-align:center;white-space:nowrap}.vehicle-badge{display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;background:var(--vehicle-color);color:white;border:2px solid white;border-radius:12px;box-shadow:0 2px 6px #0005;font:bold 13px/16px sans-serif}.vehicle ha-icon{display:block;width:26px;height:26px;--mdc-icon-size:26px}.vehicle-number{display:block;max-width:100%;padding:0 2px;overflow:hidden;text-overflow:ellipsis}.leaflet-container{font-family:inherit}.detail:empty{display:none}.detail ol{max-height:150px;overflow:auto;padding-left:22px}@media(max-width:450px){header{padding:12px}h2{font-size:16px}}`;
class MapCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.generation = 0;
    this.overview = false;
  }
  setConfig(config) {
    validateLanguage(config.language);
    const t = (key) => translate(resolveLanguage(config.language, this._hass?.language), key);
    if (
      config.selections &&
      (!Array.isArray(config.selections) ||
        config.selections.length > 20 ||
        config.selections.some(
          (s) =>
            typeof s.route_id !== "string" || typeof s.direction !== "string",
        ))
    )
      throw new Error(t("map.selections_error"));
    const interval = config.refresh_interval ?? 30;
    if (!Number.isInteger(interval) || interval < 5 || interval > 3600)
      throw new Error(
        t("map.interval_error"),
      );
    const previous = this.config;
    this.config = {
      ...config,
      refresh_interval: interval,
      selections: config.selections || [],
    };
    if ((this.map || this.initializing) && previous?.entry_id === this.config.entry_id &&
        previous?.refresh_interval === interval &&
        JSON.stringify(previous?.selections) === JSON.stringify(this.config.selections)) {
      this.restoreOverview();
      this.renderLanguage();
      return;
    }
    this.generation++;
    this.selected = null;
    this.stopsLoaded = false;
    this.stopsError = "";
    if (this.map) {
      this.markers.clearLayers();
      this.route.clearLayers();
      this.permanentStops.clearLayers();
      this.detail.textContent = "";
      this.showStopsStatus();
    }
    this.fitted = false;
    this.restoreOverview();
    this.startTimer();
    this.renderLanguage();
    this.init();
    this.refresh();
  }
  set hass(value) {
    const language = this.language;
    this._hass = value;
    if (language !== this.language) this.renderLanguage();
    this.restoreOverview();
    this.init();
  }
  get language() {
    return resolveLanguage(this.config?.language, this._hass?.language);
  }
  t(key, values) {
    return translate(this.language, key, values);
  }
  showStatus(key) {
    this.statusKey = key;
    if (this.status) this.status.textContent = this.t(key);
  }
  renderLanguage() {
    this.lang = this.language;
    if (!this.status) return;
    this.shadowRoot.querySelector("h2").textContent = this.config.title || this.t("map.title");
    const button = this.shadowRoot.querySelector('button[role="switch"]');
    button.textContent = this.t("map.overview");
    button.title = this.t("map.overview_hint");
    this.shadowRoot.querySelector(".map").setAttribute("aria-label", this.t("map.label"));
    if (this.statusKey) this.showStatus(this.statusKey);
    else if (this.vehicleData) this.renderVehicleStatus(this.vehicleData);
    this.showStopsStatus(this.stopsStatusKey);
    if (this.selected && this.selectedStops) this.renderTripDetail(this.selected, this.selectedStops);
    else if (this.selected && this.tripStatus) this.detail.textContent = this.t(this.tripStatus, {
      line: this.selected.line, destination: this.selected.destination,
    });
  }
  renderVehicleStatus(data) {
    this.vehicleData = data;
    this.statusKey = undefined;
    const count = (data.vehicles || []).filter(v => !v.stale && v.position &&
      Number.isFinite(v.position.lat) && Number.isFinite(v.position.lon)).length;
    this.status.textContent = !data.realtime_enabled ? this.t("map.disabled") : data.stale ? this.t("map.stale")
      : this.t("map.vehicles", { count, time: data.updated_at ? new Date(data.updated_at).toLocaleTimeString(locale(this.language)) : this.t("map.no_update") }) +
        (count ? "" : ` · ${this.t("map.no_positions")}`);
  }
  restoreOverview() {
    if (!this.config || !this._hass) return;
    const key =
      "gtfs-hub-map:overview:" +
      JSON.stringify([
        this._hass.user?.id || "",
        this.config.entry_id || "",
        this.config.title || "",
        this.config.selections.map((s) => [s.route_id, s.direction]).sort(),
      ]);
    if (key === this.overviewKey) return;
    this.overviewKey = key;
    try {
      const saved = localStorage.getItem(key);
      if (saved !== null) this.overview = saved === "true";
    } catch {
      /* Keep the current choice when browser storage is disabled. */
    }
    this.updateOverviewButton();
  }
  updateOverviewButton() {
    this.shadowRoot
      .querySelector('button[role="switch"]')
      ?.setAttribute("aria-checked", String(this.overview));
  }
  static getConfigElement() {
    return document.createElement(`${TYPE}-editor`);
  }
  static getStubConfig() {
    return { language: "auto", refresh_interval: 30, selections: [] };
  }
  getCardSize() {
    return 7;
  }
  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: 8 };
  }
  connectedCallback() {
    this.visible = true;
    this.visibilityObserver = new IntersectionObserver(([entry]) => {
      this.visible = entry.isIntersecting;
      this.startTimer();
      if (this.visible && !document.hidden) this.refresh();
    });
    this.visibilityObserver.observe(this);
    this.onVisibility = () => {
      this.startTimer();
      if (!document.hidden) this.refresh();
    };
    document.addEventListener("visibilitychange", this.onVisibility);
    this.init();
    this.startTimer();
  }
  startTimer() {
    clearInterval(this.timer);
    if (this.isConnected && this.config && this.visible !== false && !document.hidden)
      this.timer = setInterval(
        () => this.refresh(),
        this.config.refresh_interval * 1000,
      );
  }
  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this.onVisibility);
    clearInterval(this.timer);
    this.generation++;
    this.observer?.disconnect();
    this.visibilityObserver?.disconnect();
    this.map?.remove();
    this.map = null;
    this.stopsLoaded = false;
    this.initializing = false;
  }
  async init() {
    if (
      !this.config ||
      !this._hass ||
      !this.isConnected ||
      this.map ||
      this.initializing
    )
      return;
    this.initializing = true;
    this.lang = this.language;
    this.shadowRoot.innerHTML = `<link rel="stylesheet" href="/gtfs_hub/map-vendor/leaflet.css"><style>${css}</style><ha-card><header><div class="heading"><h2>${esc(this.config.title || this.t("map.title"))}</h2><div class="status" role="status"></div><div class="stops-status" role="status" hidden></div></div><button role="switch" aria-checked="${this.overview}" title="${this.t("map.overview_hint")}">${this.t("map.overview")}</button></header><div class="map" aria-label="${this.t("map.label")}"></div><div class="detail"></div></ha-card>`;
    this.status = this.shadowRoot.querySelector(".status");
    this.detail = this.shadowRoot.querySelector(".detail");
    this.showStatus("map.loading");
    try {
      this.L = await loadMap();
      if (!this.isConnected) return;
      this.map = this.L.map(this.shadowRoot.querySelector(".map")).setView(
        [49.2, 16.6],
        10,
      );
      this.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution:
          '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      }).addTo(this.map);
      this.markers = this.L.featureGroup().addTo(this.map);
      this.route = this.L.featureGroup().addTo(this.map);
      this.permanentStops = this.L.featureGroup().addTo(this.map);
      this.map.on("zoomend", () => this.updateStopLabels());
      this.map.on("click", () => this.closeDetail());
      this.shadowRoot.querySelector("button").onclick = () => {
        this.overview = !this.overview;
        this.updateOverviewButton();
        try {
          localStorage.setItem(this.overviewKey, String(this.overview));
        } catch {
          /* The switch still works without browser storage. */
        }
        if (this.overview) this.fit();
      };
      this.observer = new ResizeObserver(() => this.map?.invalidateSize());
      this.observer.observe(this);
      await this.refresh();
    } catch (error) {
      this.showStatus(error.message === "map.library_error" ? "map.library_error" : "map.unavailable");
    } finally {
      this.initializing = false;
    }
  }
  call(action, extra = {}) {
    return this._hass.callWS({
      type: "gtfs_hub/map",
      entry_id: this.config.entry_id,
      action,
      ...extra,
    });
  }
  fit() {
    const bounds = this.markers.getBounds();
    const stopBounds = this.permanentStops.getBounds();
    if (stopBounds.isValid()) bounds.extend(stopBounds);
    if (bounds.isValid())
      this.map.fitBounds(bounds, {
        padding: [30, 30],
        maxZoom: 14,
        animate: false,
      });
  }
  closeDetail() {
    this.selected = null;
    this.tripStatus = undefined;
    this.route?.clearLayers();
    if (this.detail) this.detail.textContent = "";
  }
  addStop(stop, layer) {
    this.L.circleMarker([stop.lat, stop.lon], {
      radius: 6,
      weight: 3,
      opacity: 1,
      color: directionColor(stop.direction),
      fillOpacity: 1,
      fillColor: "white",
      bubblingMouseEvents: false,
    })
      .bindTooltip(esc(stop.name), { direction: "top", offset: [0, -6] })
      .addTo(layer);
  }
  updateStopLabels() {
    if (!this.map || !this.permanentStops) return;
    const visible = this.map.getZoom() >= 13;
    this.permanentStops.eachLayer((marker) => {
      marker.getTooltip().options.permanent = visible;
      if (visible) marker.openTooltip();
      else marker.closeTooltip();
    });
  }
  showStopsStatus(key = "") {
    this.stopsStatusKey = key;
    const status = this.shadowRoot.querySelector(".stops-status");
    if (!status) return;
    status.textContent = key ? this.t(key) : "";
    status.hidden = !key;
  }
  async loadStops() {
    const generation = this.generation;
    if (this.stopsLoaded || this.stopsPending === generation) return;
    const selections = this.config.selections
      .filter((s) => s.show_stops)
      .map(({ route_id, direction }) => ({ route_id, direction }));
    if (!selections.length) {
      this.stopsLoaded = true;
      return;
    }
    this.stopsPending = generation;
    try {
      const data = await this.call("stops", { selections });
      if (generation !== this.generation || !this.isConnected) return;
      this.permanentStops.clearLayers();
      const seen = new Set();
      for (const stop of data.stops || []) {
        if (
          !Number.isFinite(stop.lat) ||
          !Number.isFinite(stop.lon) ||
          seen.has(stop.stop_key || stop.stop_id)
        )
          continue;
        seen.add(stop.stop_key || stop.stop_id);
        this.addStop(stop, this.permanentStops);
      }
      this.stopsLoaded = true;
      this.stopsError = "";
      this.showStopsStatus(
        data.stops?.length ? "" : "map.no_stops",
      );
      if (this.overview || !this.fitted) this.fit();
      this.updateStopLabels();
    } catch {
      if (generation === this.generation && this.isConnected) {
        this.stopsError = "map.stops_error";
        this.showStopsStatus(this.stopsError);
      }
    } finally {
      if (this.stopsPending === generation) this.stopsPending = null;
    }
  }
  async refresh() {
    if (!this.map || !this.isConnected || this.visible === false || document.hidden) return;
    this.shadowRoot.querySelector("h2").textContent =
      this.config.title || this.t("map.title");
    if (!this.config.entry_id || !this.config.selections.length) {
      this.showStatus("map.choose_source");
      return;
    }
    this.loadStops();
    const generation = this.generation;
    if (this.pending === generation) return;
    this.pending = generation;
    try {
      const data = await this.call("vehicles", {
        selections: this.config.selections.map(({ route_id, direction }) => ({
          route_id,
          direction,
        })),
      });
      if (generation !== this.generation || !this.isConnected) return;
      this.markers.clearLayers();
      const vehicles = (data.vehicles || []).filter(
        (v) =>
          !v.stale &&
          v.position &&
          Number.isFinite(v.position.lat) &&
          Number.isFinite(v.position.lon),
      );
      this.renderVehicleStatus(data);

      for (const v of vehicles) {
        this.L.marker([v.position.lat, v.position.lon], {
          title: `${v.line} → ${v.destination}`,
          bubblingMouseEvents: false,
          icon: this.L.divIcon({
            className: "vehicle",
            html: `<span class="vehicle-badge" style="--vehicle-color:${directionColor(v.direction)}"><ha-icon icon="mdi:${vehicleIcon(v.transport_mode)}" aria-hidden="true"></ha-icon><span class="vehicle-number">${esc(v.line)}</span></span>`,
            iconSize: [44, 52],
            iconAnchor: [22, 26],
          }),
        })
          .addTo(this.markers)
          .on("click", () => this.showTrip(v));
      }
      if (this.selected) {
        const current = vehicles.find((v) => v.id === this.selected.id &&
          v.trip_id === this.selected.trip_id && v.service_date === this.selected.service_date);
        if (current) {
          // Preserve identity while a geometry request is still in flight.
          Object.assign(this.selected, current);
          if (this.selectedStops) this.renderTripDetail(this.selected, this.selectedStops);
        } else {
          this.closeDetail();
        }
      }
      if (
        (this.overview || !this.fitted) &&
        (vehicles.length || this.permanentStops.getLayers().length)
      ) {
        this.fit();
        this.fitted = true;
      }
    } catch (error) {
      if (generation !== this.generation || !this.isConnected) return;
      this.markers.clearLayers();
      this.route.clearLayers();
      this.selected = null;
      this.detail.textContent = "";
      this.showStatus("map.unavailable");
    } finally {
      if (this.pending === generation) this.pending = null;
    }
  }
  async showTrip(vehicle) {
    this.selected = vehicle;
    this.tripStatus = "map.trip_loading";
    this.selectedStops = null;
    this.route.clearLayers();
    this.detail.textContent = this.t("map.trip_loading", { line: vehicle.line, destination: vehicle.destination });
    const generation = this.generation;
    try {
      const trip = await this.call("trip", {
        trip_id: vehicle.trip_id,
        service_date: vehicle.service_date,
      });
      if (
        this.selected !== vehicle ||
        generation !== this.generation ||
        !this.isConnected
      )
        return;
      const stops = (trip.stops || []).filter(
        (s) => Number.isFinite(s.lat) && Number.isFinite(s.lon),
      );
      this.L.polyline(
        stops.map((s) => [s.lat, s.lon]),
        {
          color: directionColor(vehicle.direction),
          weight: 3,
          dashArray: "6 8",
        },
      ).addTo(this.route);
      for (const stop of stops)
        this.addStop({ ...stop, direction: vehicle.direction }, this.route);
      if (!this.overview && this.route.getBounds().isValid())
        this.map.fitBounds(this.route.getBounds(), {
          padding: [24, 24],
          maxZoom: 14,
          animate: false,
        });
      this.selectedStops = stops;
      this.renderTripDetail(vehicle, stops);
    } catch {
      if (this.selected === vehicle && generation === this.generation) {
        this.tripStatus = "map.trip_error";
        this.detail.textContent = this.t("map.trip_error");
      }
    }
  }
  renderTripDetail(vehicle, stops) {
    this.tripStatus = undefined;
    const delay = vehicle.current_stop?.delay_seconds;
    const delayKey = vehicle.current_stop?.delay_source === "vehicle_estimate" ? "map.estimated_delay" : "map.delay";
    this.detail.innerHTML = `<strong>${esc(vehicle.line)} → ${esc(vehicle.destination)}</strong><br>${esc(this.t("map.vehicle_position", { vehicle: vehicle.label || vehicle.id, time: new Date(vehicle.updated_at).toLocaleTimeString(locale(this.language)) }))}${delay != null ? ` · ${esc(this.t(delayKey, { minutes: Math.round(delay / 60) }))}` : ""}<br>${this.t("map.route_hint")}<ol>${stops.map((s) => `<li>${esc(s.name)}</li>`).join("")}</ol>`;
  }
}
class MapEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }
  setConfig(config) {
    this.config = { ...config, selections: config.selections || [] };
    this.render();
    this.load();
  }
  set hass(value) {
    const language = resolveLanguage(this.config?.language, this._hass?.language);
    if (this._hass?.connection !== value.connection) {
      this.sources = undefined;
      this.routeEntry = undefined;
      this.failedEntry = undefined;
      this.loadFailed = false;
    }
    this._hass = value;
    if (language !== resolveLanguage(this.config?.language, value.language)) this.render();
    this.load();
  }
  async load() {
    if (!this._hass || !this.config || this.loading) return;
    const entry = this.config.entry_id;
    if (this.loadFailed && this.failedEntry === entry) return;
    if (this.sources && (!entry || this.routeEntry === entry)) return;
    this.loading = true;
    const connection = this._hass.connection;
    try {
      if (!this.sources) {
        const sources = await this._hass.callWS({
          type: "gtfs_hub/map_sources",
        });
        if (connection !== this._hass.connection) return;
        this.sources = sources;
      }
      if (entry && this.routeEntry !== entry) {
        const data = await this._hass.callWS({
          type: "gtfs_hub/map",
          entry_id: entry,
          action: "routes",
        });
        if (
          this.config.entry_id === entry &&
          connection === this._hass.connection
        ) {
          this.routes = data.routes;
          this.routeEntry = entry;
        }
      }
      if (
        this.config.entry_id === entry &&
        connection === this._hass.connection
      ) {
        this.error = "";
        this.failedEntry = undefined;
        this.loadFailed = false;
      }
    } catch {
      if (
        this.config.entry_id === entry &&
        connection === this._hass.connection
      ) {
        this.failedEntry = entry;
        this.loadFailed = true;
        this.error = "map.catalogue_error";
      }
    } finally {
      this.loading = false;
      this.render();
      if (
        entry !== this.config.entry_id ||
        connection !== this._hass.connection
      )
        this.load();
    }
  }
  change() {
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this.config },
        bubbles: true,
        composed: true,
      }),
    );
    this.render();
  }
  render() {
    if (!this.config) return;
    const language = resolveLanguage(this.config.language, this._hass?.language);
    const t = (key) => translate(language, key);
    const routes =
      this.routeEntry === this.config.entry_id ? this.routes || [] : [];
    const renderKey = JSON.stringify([
      this.config.entry_id,
      this.config.selections,
      this.sources,
      routes,
      this.error,
      language,
      this.config.language,
    ]);
    if (renderKey === this.renderKey) {
      for (const [id, value] of [
        ["title", this.config.title || ""],
        ["interval", this.config.refresh_interval ?? 30],
      ]) {
        const input = this.shadowRoot.querySelector(`#${id}`);
        if (input && input !== this.shadowRoot.activeElement)
          input.value = value;
      }
      return;
    }
    this.renderKey = renderKey;
    const markup = `<style>:host{display:block}*{box-sizing:border-box}label{min-width:0;display:block;margin:12px 0;font-size:14px}select,input{display:block;width:100%;padding:10px;margin-top:6px;font:inherit;background:var(--card-background-color,white);color:var(--primary-text-color);border:1px solid var(--divider-color,#bbb);border-radius:8px}.stop-option{display:flex;align-items:center;gap:8px;margin:0 0 16px}.stop-option input{width:auto;margin:0}.row{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;gap:8px;align-items:end;margin:10px 0}button{padding:10px;cursor:pointer}p{font-size:13px}</style><label>${t("language.label")}<select id="language">${languageOptions(language).map(o=>`<option value="${o.value}" ${o.value === (this.config.language ?? "default") ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select></label><label>${t("map.source")}<select id="source"><option value="">${t("map.connection")}</option>${(this.sources || []).map((s) => `<option value="${esc(s.id)}" ${s.id === this.config.entry_id ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select></label><label>${t("map.heading")}<input id="title" value="${esc(this.config.title || "")}" placeholder="${t("map.title")}"></label><label>${t("map.interval")}<input id="interval" type="number" min="5" max="3600" step="1" value="${esc(this.config.refresh_interval ?? 30)}"></label><p>${t("map.interval_help")}</p><p>${t("map.selections_help")}</p>${this.config.selections
      .map((s, i) => {
        const route = routes.find((r) => r.id === s.route_id);
        return `<div class="row"><label>${t("line")}<select data-route="${i}"><option value="">${t("map.choose_line")}</option>${routes.map((r) => `<option value="${esc(r.id)}" ${r.id === s.route_id ? "selected" : ""}>${esc(r.line)} · ${esc(r.name)}</option>`).join("")}</select></label><label>${t("direction")}<select data-direction="${i}"><option value="*">${t("map.both_directions")}</option>${(route?.directions || []).map((d) => `<option value="${esc(d.id)}" ${s.direction === d.id ? "selected" : ""}>${esc(d.label || t("map.unknown_direction"))}</option>`).join("")}</select></label><button data-remove="${i}" aria-label="${t("map.remove")}">×</button></div><label class="stop-option"><input type="checkbox" data-stops="${i}" ${s.show_stops ? "checked" : ""}>${t("map.show_stops")}</label>`;
      })
      .join(
        "",
      )}<button id="add" ${!routes.length || this.config.selections.length >= 20 ? "disabled" : ""}>${t("map.add")}</button><p role="status">${this.error ? t(this.error) : ""}</p>${this.error ? `<button id="retry">${t("map.retry")}</button>` : ""}`;
    // HA updates hass frequently; identical content must keep the existing form nodes.
    if (markup === this.markup) return;
    const active = this.shadowRoot.activeElement;
    const draft =
      active?.tagName === "INPUT" && active.id
        ? {
            id: active.id,
            value: active.value,
            start: active.selectionStart,
            end: active.selectionEnd,
          }
        : null;
    this.markup = markup;
    this.shadowRoot.innerHTML = markup;
    if (draft) {
      const input = this.shadowRoot.querySelector(`#${draft.id}`);
      if (input) {
        input.value = draft.value;
        input.focus();
        if (draft.start !== null)
          input.setSelectionRange(draft.start, draft.end);
      }
    }
    const retry = this.shadowRoot.querySelector("#retry");
    const languageSelect = this.shadowRoot.querySelector("#language");
    languageSelect.onchange = (e) => {
      this.config = editorConfig(this.config, { language: e.target.value });
      this.change();
    };
    if (active?.id === "language") languageSelect.focus();
    if (retry)
      retry.onclick = () => {
        this.failedEntry = undefined;
        this.loadFailed = false;
        this.load();
      };
    this.shadowRoot.querySelector("#source").onchange = (e) => {
      this.config = {
        ...this.config,
        entry_id: e.target.value,
        selections: [],
      };
      this.change();
      this.load();
    };
    this.shadowRoot.querySelector("#title").onchange = (e) => {
      this.config = { ...this.config, title: e.target.value };
      this.change();
    };
    this.shadowRoot.querySelector("#interval").onchange = (e) => {
      const interval = Number(e.target.value);
      if (!Number.isInteger(interval) || interval < 5 || interval > 3600) {
        e.target.reportValidity();
        return;
      }
      this.config = { ...this.config, refresh_interval: interval };
      this.change();
    };
    for (const input of this.shadowRoot.querySelectorAll("[data-stops]"))
      input.onchange = (e) => {
        const index = Number(input.dataset.stops);
        this.config = {
          ...this.config,
          selections: this.config.selections.map((s, i) =>
            i === index ? { ...s, show_stops: e.target.checked } : s,
          ),
        };
        this.change();
      };
    this.shadowRoot.querySelector("#add").onclick = () => {
      this.config = {
        ...this.config,
        selections: [
          ...this.config.selections,
          { route_id: routes[0].id, direction: "*" },
        ],
      };
      this.change();
    };
    for (const input of this.shadowRoot.querySelectorAll(
      "[data-route],[data-direction]",
    ))
      input.onchange = (e) => {
        const index = Number(input.dataset.route ?? input.dataset.direction);
        this.config = {
          ...this.config,
          selections: this.config.selections.map((s, i) =>
            i === index
              ? input.dataset.route != null
                ? { ...s, route_id: e.target.value, direction: "*" }
                : { ...s, direction: e.target.value }
              : s,
          ),
        };
        this.change();
      };
    for (const button of this.shadowRoot.querySelectorAll("[data-remove]"))
      button.onclick = () => {
        this.config = {
          ...this.config,
          selections: this.config.selections.filter(
            (_, i) => i !== Number(button.dataset.remove),
          ),
        };
        this.change();
      };
  }
}
if (!customElements.get(TYPE)) customElements.define(TYPE, MapCard);
if (!customElements.get(`${TYPE}-editor`))
  customElements.define(`${TYPE}-editor`, MapEditor);
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === TYPE))
  window.customCards.push({
    type: TYPE,
    name: translate("cs", "map.name"),
    description: translate("cs", "map.description"),
    preview: true,
  });
