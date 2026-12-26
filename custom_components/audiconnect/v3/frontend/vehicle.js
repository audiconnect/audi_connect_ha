import { renderPanelContent } from "./presentation.js";
/* Audi Connect — normal user vehicle experience. Native HA state and actions only. */
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const title = (value) => String(value ?? "").replace(/_/g, " ");
const available = (state) =>
  !!state && !["unavailable", "unknown"].includes(state.state);
const TRIP_UNITS = {
  fuel: ["L/100 km", "km/L", "mpg US", "mpg UK"],
  electric: ["kWh/100 km", "km/kWh", "mi/kWh"],
};
const GALLON_LITERS = { "mpg US": 3.785411784, "mpg UK": 4.54609 };
const KM_PER_MILE = 1.609344;
const nonnegative = (value) =>
  typeof value === "number" && Number.isFinite(value) && value >= 0;
const TABS = [
  "Overview",
  "Charging",
  "Climate",
  "Access & Security",
  "Location",
  "Trips & Consumption",
  "Service & Health",
  "Vehicle & Documents",
  "Settings",
  "Engineering",
];
const TAB_LABEL = {
  "Access & Security": "Access",
  "Trips & Consumption": "Trips",
  "Service & Health": "Service",
  "Vehicle & Documents": "Vehicle",
};
// Presentation groups describe user journeys, not runtime data ownership.
const JOURNEY_GROUPS = {
  Climate: [
    [
      "Cabin climate",
      [
        "climate.climatisation",
        "sensor.climatisation_state",
        "sensor.outdoor_temperature",
        "sensor.next_climatisation_timer_local",
        "sensor.remaining_climatisation_time",
      ],
    ],
  ],
  "Access & Security": [["Central locking", ["lock.lock"]]],
  Location: [
    [
      "Last reported parking position",
      [
        "sensor.parked_in",
        "sensor.parking_address",
        "sensor.park_time",
        "sensor.position_last_updated",
        "device_tracker.position",
      ],
    ],
  ],
  "Trips & Consumption": [
    [
      "Last trip",
      [
        "sensor.last_trip_distance",
        "sensor.last_trip_duration",
        "sensor.last_trip_average_fuel_consumption",
        "sensor.last_trip_average_electric_consumption",
        "sensor.last_trip_fuel_consumption",
        "sensor.last_trip_electric_consumption",
      ],
    ],
    ["Short-term statistics", /^sensor\.shortterm_trip_/],
    ["Long-term statistics", /^sensor\.longterm_trip_/],
  ],
  "Service & Health": [
    ["Maintenance", ["sensor.service_overview", "sensor.mileage"]],
    [
      "Inspection",
      ["sensor.service_inspection_time", "sensor.service_inspection_distance"],
    ],
    ["Oil change", ["sensor.oil_change_time", "sensor.oil_change_distance"]],
    ["Service contact", ["sensor.local_dealer"]],
  ],
  "Vehicle & Documents": [
    ["Vehicle identity", ["sensor.car_type", "sensor.mileage"]],
    [
      "Powertrain",
      ["sensor.primary_engine_type", "sensor.secondary_engine_type"],
    ],
  ],
};
const OVERVIEW = [
  "sensor.state_of_charge",
  "sensor.tank_level",
  "sensor.range",
  "sensor.vehicle_data_freshness",
  "sensor.vehicle_data_age",
  "sensor.charging_state",
  "sensor.climatisation_state",
  "sensor.door_status",
  "sensor.window_status",
  "sensor.parked_in",
  "sensor.mileage",
  "sensor.service_overview",
  "binary_sensor.integration_problem",
];
const GROUPS = {
  Charging:
    /^(sensor\.(state_of_charge|range|hybrid_range|primary_engine_range|secondary_engine_range|charging_|charge_power_|energy_flow|external_power|max_charge_current|actual_charge_rate|plug_led|remaining_charging|target_state_of_charge|active_charging_profile|preferred_charging|charging_timer_|charging_current_|charging_plug_auto_unlock)|binary_sensor\.plug_|number\.|select\.|switch\.charging$|button\.(start_charging|stop_charging))/,
  Climate:
    /^(climate\.|sensor\.(climatisation_|outdoor_temperature|remaining_climatisation|next_climatisation|preheater_)|switch\.(climate|climatisation|preheater|window_heating)|binary_sensor\.glass_surface_heating|button\.(start_window|stop_window))/,
  "Access & Security":
    /^(lock\.|sensor\.(door|window)|binary_sensor\.(safelock|any_window|any_door|trunk|hood|left_|right_|sun_roof|roof_cover|parking_light)|button\.(flash_lights|start_engine|stop_engine))/,
  Location:
    /^(device_tracker\.|sensor\.(park|position_last_updated)|binary_sensor\.is_moving)/,
  "Trips & Consumption":
    /^sensor\.(last_trip|shortterm_|longterm_|trip_history)/,
  "Service & Health":
    /^(sensor\.(service_|oil_|local_dealer|mileage)|binary_sensor\.(oil_level|braking_status))/,
  "Vehicle & Documents":
    /^(sensor\.(model|car_type|primary_engine_type|secondary_engine_type|vehicle_reported_|vehicle_data_|last_update_time|mileage|cloud_last_successful_poll|integration_status|data_act_status|last_error)|binary_sensor\.integration_problem)/,
};
const QUICK = [
  "switch.charging",
  "switch.climate_quick_control",
  "lock.lock",
  "button.flash_lights",
  "button.start_charging_modern",
  "button.stop_charging_modern",
  "climate.climatisation",
  "button.v3_refresh_cloud",
  "button.refresh_vehicle_data",
  "button.wake_vehicle_modern",
];
const DOCS = [
  ["Owner's Manual", "https://ownersmanual.audi.com/"],
  ["myAudi", "https://my.audi.com/"],
  ["EU Data Act", "https://eu-data-act.vwgroup-datahub.com/"],
];
// Reviewed public model references, not VIN-specific build data or live telemetry.
// Add another record only with verified model/year applicability and source URLs.
const PUBLIC_MODEL_REFERENCES = [
  {
    model:
      /^(?:audi )?q8(?: suv)? (?:tfsi e|(?:55|60) tfsi e)(?: quattro)?(?: (?:290|360)\s*\(\s*(?:394|490)\s*\) kw\(ps\))?(?: tiptronic)?$/i,
    years: ["2025"],
    title: "Audi Q8 TFSI e",
    source:
      "https://www.audi.com/en/media-releases/maximum-efficiency-in-ample-space-the-new-audi-q7-tfsi-e-quattro-and-q8-tfsi-e-quattro-16001",
    modelDocument: "https://www.audi.com/en/audi-q8-tfsi-e-quattro-15964",
    assembly: {
      location: "Bratislava, Slovakia",
      source:
        "https://www.audi.com/en/audi-in-slovakia-bratislava-5537/profile-of-location-14530",
    },
    rescue: {
      nl: "https://media.audi.com/is/content/audi/microsites/audi-com/en/rescue/rescue-data-sheets/datenblaetter/q8/Audi_Q8_TFSIe_SUV_2024_5d_Hybrid_NL.pdf",
      fr: "https://media.audi.com/is/content/audi/microsites/audi-com/en/rescue/rescue-data-sheets/datenblaetter/q8/Audi_Q8_TFSIe_SUV_2024_5d_Hybrid_FR.pdf",
      de: "https://media.audi.com/is/content/audi/microsites/audi-com/en/rescue/rescue-data-sheets/datenblaetter/q8/Audi_Q8_TFSIe_SUV_2024_5d_Hybrid_DE.pdf",
      en: "https://media.audi.com/is/content/audi/microsites/audi-com/en/rescue/rescue-data-sheets/datenblaetter/q8/Audi_Q8_TFSIe_SUV_2024_5d_Hybrid_EN.pdf",
    },
    values: [
      ["Gross battery capacity", 25.9, "kWh"],
      ["Net battery capacity", 22, "kWh"],
      ["Maximum AC charging power", 7.4, "kW"],
      ["Nominal full charging time", 225, "min"],
      ["Engine displacement", 3, "l"],
    ],
  },
];
function imageURL(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      url.hostname === "mediaservice.audi.com" &&
      !url.username &&
      !url.password &&
      !url.port &&
      !url.hash
      ? url.href
      : "";
  } catch {
    return "";
  }
}
function quality(state) {
  if (!state) return "Unavailable";
  const a = state.attributes || {};
  if (a.state_is_optimistic) return "Requested";
  if (
    a.state_source === "last_known_vehicle" ||
    String(a.vehicle_freshness).startsWith("stale")
  )
    return "Last known";
  if (a.vehicle_freshness === "unknown" || a.state_source === "unknown")
    return "Current state unknown";
  if (!available(state))
    return state.state === "unknown" ? "Unknown" : "Unavailable";
  return a.vehicle_freshness === "fresh" ? "Fresh" : "";
}
function valueText(state) {
  if (!available(state))
    return state?.state === "unknown" ? "Unknown" : "Unavailable";
  if (state.attributes?.state_is_optimistic)
    return "Requested: " + title(state.state);
  return (
    title(state.state) +
    (state.attributes?.unit_of_measurement
      ? " " + state.attributes.unit_of_measurement
      : "")
  );
}
function actionsFor(row, state) {
  if (!row.control || !state || state.state === "unavailable") return [];
  const a = state.attributes || {};
  const domain = row.key.split(".")[0];
  if (domain === "button") return [{ service: "press", label: row.name }];
  if (domain === "lock")
    return [
      a.lock_enabled && { service: "lock", label: "Lock" },
      a.unlock_enabled && { service: "unlock", label: "Unlock" },
    ].filter(Boolean);
  if (domain === "climate")
    return [
      a.start_enabled && { service: "turn_on", label: "Start climate" },
      a.stop_enabled && { service: "turn_off", label: "Stop climate" },
    ].filter(Boolean);
  if (domain === "switch")
    return [
      (a.on_enabled ??
        a.control_actions?.start ??
        a.control_actions?.enable) === true && {
        service: "turn_on",
        label:
          row.key === "switch.charging"
            ? "Start charging"
            : row.key === "switch.climate_quick_control"
              ? "Start climate"
              : "Turn on",
      },
      (a.off_enabled ??
        a.control_actions?.stop ??
        a.control_actions?.disable) === true && {
        service: "turn_off",
        label:
          row.key === "switch.charging"
            ? "Stop charging"
            : row.key === "switch.climate_quick_control"
              ? "Stop climate"
              : "Turn off",
      },
    ].filter(Boolean);
  return [];
}
class AudiVehiclePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.vehicles = [];
    this.labels = {};
    this.selected = "";
    this.tab = "Overview";
    this.loading = false;
    this.loaded = false;
    this.reloadPending = false;
    this.revalidating = false;
    this.scopeVersion = 0;
    this.busy = new Set();
    this.drafts = new Map();
    this.message = "";
    this.archive = null;
    this.tripPeriod = {};
    this.tripLimit = 25;
    this.tripPreference = null;
    this.archiveLoading = false;
    this.expanded = new Set();
    this.serviceDraft = null;
    this.serviceOriginal = null;
    this.serviceBusy = false;
    this.mapCard = null;
    this.mapKey = "";
    this.mapLoading = false;
    this.shadowRoot.addEventListener("click", (event) => this.click(event));
    this.shadowRoot.addEventListener("input", (event) => {
      if (event.target.dataset.serviceField && this.serviceDraft)
        this.serviceDraft[event.target.dataset.serviceField] =
          event.target.value;
      if (event.target.dataset.editEntity)
        this.drafts.set(event.target.dataset.editEntity, event.target.value);
      if (event.target.dataset.tripDate)
        this.tripPeriod[event.target.dataset.tripDate] = event.target.value;
    });
    this.shadowRoot.addEventListener("change", (event) => {
      if (event.target.dataset.editEntity) {
        this.drafts.set(event.target.dataset.editEntity, event.target.value);
      }
      if (event.target.dataset.tripDate)
        this.tripPeriod[event.target.dataset.tripDate] = event.target.value;
      if (event.target.dataset.tripUnit) {
        this.setTripUnit(event.target.dataset.tripUnit, event.target.value);
      }
      if (event.target.dataset.tripLimit !== undefined) {
        const limit = Number(event.target.value);
        if ([25, 50, 100].includes(limit) && !this.archiveLoading) {
          this.tripLimit = limit;
          void this.trips(0, false, false, true);
        }
      }
      if (event.target.id === "vehicle-select") {
        this.selected = event.target.value;
        this.resetVehicleView();
        this.render();
        if (
          this.tab === "Trips & Consumption" &&
          this.row("sensor.trip_history")
        )
          void this.trips();
      }
    });
  }
  resetVehicleView() {
    this.engineeringElement = null;
    this.engineeringKey = "";
    this.scopeVersion++;
    this.drafts.clear();
    this.archive = null;
    this.tripPeriod = {};
    this.tripLimit = 25;
    this.expanded.clear();
    this.serviceDraft = null;
    this.serviceOriginal = null;
    this.mapCard = null;
    this.mapKey = "";
    this.message = "";
  }
  connectedCallback() {
    if (this._hass && !this.loaded) void this.load();
  }
  disconnectedCallback() {
    this.loaded = false;
    this.resetVehicleView();
    this.vehicles = [];
    this.revalidating = false;
    if (this.loading) this.reloadPending = true;
  }
  set panel(value) {
    this._panel = value;
  }
  engineeringContext() {
    if (
      !this._hass?.user?.is_admin ||
      this.revalidating ||
      this._hass.connected === false
    )
      return null;
    return this.current()?.engineering_context || null;
  }
  async mountEngineering() {
    const context = this.tab === "Engineering" && this.engineeringContext();
    const host = this.shadowRoot.querySelector?.("#engineering-workspace");
    if (!context || !host) {
      this.engineeringElement = null;
      this.engineeringKey = "";
      return;
    }
    const key = JSON.stringify(context);
    if (this.engineeringKey !== key) {
      this.engineeringElement = null;
      this.engineeringKey = key;
    }
    try {
      if (!customElements.get("audiconnect-v3-panel")) {
        const url =
          this._panel?.config?.workbench_module_url ||
          "/audiconnect_v3/panel.js";
        await import(url);
      }
      if (
        this.tab !== "Engineering" ||
        JSON.stringify(this.engineeringContext()) !== key ||
        this.shadowRoot.querySelector?.("#engineering-workspace") !== host
      )
        return;
      if (!this.engineeringElement) {
        this.engineeringElement = document.createElement(
          "audiconnect-v3-panel",
        );
        this.engineeringElement.applicationContext = context;
        this.engineeringElement.panel = this._panel;
      }
      if (this.engineeringElement.parentNode !== host)
        host.replaceChildren(this.engineeringElement);
      this.engineeringElement.hass = this._hass;
    } catch {
      if (this.shadowRoot.querySelector?.("#engineering-workspace") === host)
        host.textContent = this.tr("Engineering workspace unavailable");
    }
  }
  set hass(hass) {
    const before = this._hass;
    this._hass = hass;
    const userChanged =
      before &&
      (before.user?.id !== hass.user?.id ||
        before.user?.is_admin !== hass.user?.is_admin);
    if (hass.connected === false) {
      if (before?.connected !== false || userChanged) {
        if (userChanged) {
          this.resetVehicleView();
          this.vehicles = [];
        } else this.scopeVersion++;
        this.revalidating = true;
        this.reloadPending = this.loading;
        this.render();
      }
      return;
    }
    if (
      hass.language !== before?.language &&
      typeof hass.loadBackendTranslation === "function"
    ) {
      void hass
        .loadBackendTranslation("entity", "audiconnect")
        .then(() => this.render())
        .catch(() => {});
    }
    if (!this.loaded && !this.loading) {
      void this.load();
      return;
    }
    const rows = this.current()?.entities || [];
    const registryChanged =
      before &&
      (before.entities !== hass.entities ||
        before.devices !== hass.devices ||
        (before.connected === false && hass.connected === true) ||
        rows.some(
          (row) =>
            Boolean(before.states[row.entity_id]) !==
            Boolean(hass.states[row.entity_id]),
        ));
    if (userChanged || registryChanged) {
      if (userChanged) {
        this.resetVehicleView();
        this.vehicles = [];
      } else {
        // Suspend display and dispatch while checking the native scope.
        // Keep drafts private until the same scope has been authorized again.
        this.scopeVersion++;
      }
      this.revalidating = true;
      if (this.loading) this.reloadPending = true;
      else void this.load();
      this.render();
      return;
    }
    if (
      !before ||
      before.language !== hass.language ||
      rows.some((r) => before.states[r.entity_id] !== hass.states[r.entity_id])
    ) {
      this.render();
    } else if (this.tab === "Engineering") {
      void this.mountEngineering();
    }
  }
  userLanguage() {
    return String(this._hass?.language || "en")
      .toLowerCase()
      .replace(/_/g, "-");
  }
  tr(label) {
    const lang = this.userLanguage().split("-")[0];
    const index = ["nl", "fr", "de"].indexOf(lang);
    return index >= 0 ? this.labels[label]?.[index] || label : label;
  }
  qualityLabel(state) {
    return this.tr(quality(state));
  }
  observationLabel(state, includeCapture = false) {
    const q = quality(state);
    const stamp = Date.parse(state?.attributes?.vehicle_captured);
    return [
      ["Last known", "Current state unknown"].includes(q) ? this.tr(q) : "",
      includeCapture && Number.isFinite(stamp)
        ? new Date(stamp).toLocaleString(this._hass?.language)
        : "",
    ]
      .filter(Boolean)
      .join(" · ");
  }
  identityLabel(state) {
    const a = state?.attributes || {};
    if (!available(state)) return this.tr("Identity not confirmed");
    return this.tr(
      a.presentation_source === "ha_registry_last_known"
        ? "Last known registry identity"
        : a.identity_restored
          ? "Last known manufacturer identity"
          : "Manufacturer information when reported",
    );
  }
  formattedState(state) {
    const native = this._hass?.formatEntityState?.(state);
    const raw = String(state.state);
    // Keep native localized formatting. Use our existing dictionary only
    // when HA has left a known OEM token untranslated.
    if (
      Object.hasOwn(this.labels, raw) &&
      (!native || native.toLowerCase() === title(raw).toLowerCase())
    )
      return this.tr(raw);
    return (
      native ||
      valueText({
        ...state,
        attributes: { ...state.attributes, state_is_optimistic: false },
      })
    );
  }
  display(state) {
    if (!available(state)) return this.tr(valueText(state));
    return state.attributes?.state_is_optimistic
      ? this.tr("Requested")
      : this.formattedState(state);
  }
  modelLabel(state) {
    const label = this.display(state);
    if (state?.attributes?.presentation_source !== "manufacturer") return label;
    // Format only known duplicated OEM wording; preserve the entity value.
    return label
      .replace(/\bTFSI e (\d{2}) TFSI e\b/g, "$1 TFSI e")
      .replace(/\b(\d+)\((\d+)\) kW\(PS\)(?=\s|$)/g, "$1 kW ($2 PS)");
  }
  temperatureUnit(attributes) {
    return (
      attributes.temperature_unit ||
      this._hass?.config?.unit_system?.temperature ||
      "°C"
    );
  }
  entityLabel(row) {
    const key = row.translation_key;
    const domain = row.key.split(".")[0];
    return (
      (key &&
        this._hass?.localize?.(
          "component.audiconnect.entity." + domain + "." + key + ".name",
        )) ||
      row.name
    );
  }
  current() {
    return this.revalidating
      ? undefined
      : this.vehicles.find((v) => v.device_id === this.selected);
  }
  state(row) {
    return this._hass?.states?.[row.entity_id];
  }
  row(key) {
    return this.current()?.entities.find((r) => r.key === key);
  }
  async load() {
    if (!this._hass || this._hass.connected === false || this.loading) return;
    this.loading = true;
    this.render();
    try {
      const result = await this._hass.callWS({
        type: "audiconnect/vehicle/list",
      });
      if (this.reloadPending || this._hass.connected === false) return;
      const previous = this.vehicles.find((v) => v.device_id === this.selected);
      this.vehicles = result.vehicles || [];
      this.labels = result.labels || this.labels;
      this.revalidating = false;
      if (!this.current()) this.selected = this.vehicles[0]?.device_id || "";
      const current = this.current();
      if (
        previous?.device_id !== current?.device_id ||
        previous?.configuration_entry !== current?.configuration_entry
      )
        this.resetVehicleView();
      else if (
        JSON.stringify(previous?.entities) !== JSON.stringify(current?.entities)
      ) {
        // Keep only edits and views belonging to unchanged, authorized native entities.
        this.scopeVersion++;
        const same = (id, control = false) => {
          const old = previous?.entities.find((row) => row.entity_id === id);
          return (
            old &&
            current?.entities.some(
              (row) =>
                row.entity_id === id &&
                row.key === old.key &&
                (!control || row.control),
            )
          );
        };
        for (const id of this.drafts.keys())
          if (!same(id, true)) this.drafts.delete(id);
        const archive = previous?.entities.find(
          (row) => row.key === "sensor.trip_history",
        );
        if (!archive || !same(archive.entity_id)) this.archive = null;
        const dealer = previous?.entities.find(
          (row) => row.key === "sensor.local_dealer",
        );
        if (!dealer || !same(dealer.entity_id) || !this._hass?.user?.is_admin)
          this.serviceDraft = this.serviceOriginal = null;
        this.mapCard = null;
        this.mapKey = "";
      }
      this.message = "";
    } catch {
      this.vehicles = [];
      this.selected = "";
      this.resetVehicleView();
      this.message = "Vehicle list unavailable. Refresh to try again.";
    } finally {
      this.loaded = true;
      this.loading = false;
      if (!this.reloadPending && this._hass?.connected !== false)
        this.revalidating = false;
      this.render();
      if (this.reloadPending) {
        this.reloadPending = false;
        if (this.isConnected !== false && this._hass?.connected !== false)
          void this.load();
        else this.loaded = false;
      } else if (
        this.tab === "Trips & Consumption" &&
        !this.archive &&
        this.row("sensor.trip_history")
      )
        void this.trips();
    }
  }
  permittedControl(row) {
    return (
      row.control &&
      !this.loading &&
      this._hass?.connected !== false &&
      this.current()?.entities.some(
        (current) =>
          current.entity_id === row.entity_id &&
          current.key === row.key &&
          current.control,
      )
    );
  }
  // Presentation of native state, not a second command authority.
  actionSelection(row, service) {
    const state = this.state(row);
    const a = state?.attributes || {};
    const domain = row.key.split(".")[0];
    const expected =
      domain === "lock"
        ? { locked: "lock", unlocked: "unlock" }[state?.state]
        : domain === "switch"
          ? { on: "turn_on", off: "turn_off" }[state?.state]
          : domain === "climate"
            ? state?.state === "off"
              ? "turn_off"
              : [
                    "heat",
                    "cool",
                    "heat_cool",
                    "auto",
                    "dry",
                    "fan_only",
                  ].includes(state?.state)
                ? "turn_on"
                : null
            : null;
    if (!expected || expected !== service) return "";
    if (a.state_is_optimistic) return "requested";
    return a.state_source === "vehicle" && a.vehicle_freshness === "fresh"
      ? "active"
      : "";
  }
  routineAction(row, service) {
    if (
      service === "press" &&
      /^(button\.(start_charging_modern|stop_charging_modern|start_window_heating_modern|stop_window_heating_modern))$/.test(
        row.key,
      )
    )
      return true;
    return (
      ["turn_on", "turn_off"].includes(service) &&
      /^(climate\.climatisation|switch\.(charging|climate_quick_control|climatisation_\w+|window_heating|preheater))$/.test(
        row.key,
      )
    );
  }
  entityBusy(row) {
    return [...this.busy].some(
      (key) => key === row.entity_id || key.startsWith(row.entity_id + ":"),
    );
  }
  actionBusy(row, service) {
    const stop =
      service === "turn_off" ||
      (service === "press" && /^button\.stop_/.test(row.key));
    return stop
      ? this.busy.has(row.entity_id + ":" + service)
      : this.entityBusy(row);
  }
  async run(row, service) {
    const state = this.state(row);
    if (
      !this.permittedControl(row) ||
      !actionsFor(row, state).some((a) => a.service === service) ||
      this.actionBusy(row, service)
    )
      return;
    const action = actionsFor(row, state).find(
      (candidate) => candidate.service === service,
    );
    const confirmation = this.tr("Send {action} to {vehicle} ({control})?")
      .replace(
        "{action}",
        action?.label === row.name
          ? this.entityLabel(row)
          : this.tr(action?.label || title(service)),
      )
      .replace("{vehicle}", this.current().name)
      .replace("{control}", this.entityLabel(row));
    if (!this.routineAction(row, service) && !window.confirm(confirmation))
      return;
    const busyKey = row.entity_id + ":" + service;
    this.busy.add(busyKey);
    const selected = this.scopeVersion;
    this.message = "";
    this.render();
    try {
      await this._hass.callService(row.key.split(".")[0], service, {
        entity_id: row.entity_id,
      });
      // A service return is not physical confirmation.
    } catch {
      if (this.scopeVersion === selected)
        this.message = "Action failed or unconfirmed";
    } finally {
      this.busy.delete(busyKey);
      this.render();
    }
  }
  async save(row) {
    const s = this.state(row);
    if (
      !this.permittedControl(row) ||
      !s ||
      s.state === "unavailable" ||
      this.entityBusy(row) ||
      (!available(s) && !row.key.startsWith("climate."))
    )
      return;
    const raw = this.drafts.get(row.entity_id);
    const domain = row.key.split(".")[0];
    const attrs = s.attributes || {};
    let service, payload;
    if (domain === "number") {
      if (raw == null || raw === "" || !Number.isFinite(Number(raw))) return;
      const value = Number(raw);
      if (
        !Number.isFinite(attrs.min) ||
        !Number.isFinite(attrs.max) ||
        value < attrs.min ||
        value > attrs.max
      ) {
        this.message = "Choose a value within the available range.";
        this.render();
        return;
      }
      service = "set_value";
      payload = { value };
    } else if (
      domain === "climate" &&
      Number(attrs.supported_features) & 1 &&
      raw != null &&
      raw !== "" &&
      Number.isFinite(Number(raw)) &&
      Number.isFinite(attrs.min_temp) &&
      Number.isFinite(attrs.max_temp) &&
      Number(raw) >= attrs.min_temp &&
      Number(raw) <= attrs.max_temp
    ) {
      service = "set_temperature";
      payload = { temperature: Number(raw) };
    } else if (
      domain === "select" &&
      Array.isArray(attrs.options) &&
      attrs.options.includes(raw)
    ) {
      service = "select_option";
      payload = { option: raw };
    } else return;
    this.busy.add(row.entity_id);
    const selected = this.scopeVersion;
    this.render();
    try {
      await this._hass.callService(domain, service, {
        entity_id: row.entity_id,
        ...payload,
      });
      if (this.scopeVersion === selected) {
        this.drafts.delete(row.entity_id);
        this.message = "";
      }
    } catch {
      if (this.scopeVersion === selected)
        this.message = "Action failed or unconfirmed";
    } finally {
      this.busy.delete(row.entity_id);
      this.render();
    }
  }
  tripCSV(trips) {
    const columns = [
      ["timestamp", "timestamp_utc"],
      ["mileage", "distance_km"],
      ["totalElectricConsumption", "electric_kwh"],
      ["totalFuelConsumption", "fuel_l"],
      ["traveltime", "duration_min"],
      ["averageElectricEngineConsumption", "electric_kwh_per_100km"],
      ["averageFuelConsumption", "fuel_l_per_100km"],
    ];
    return [
      columns.map(([, label]) => label).join(","),
      ...trips.map((trip) =>
        columns
          .map(([key]) => {
            const value = trip[key];
            if (key === "timestamp")
              return typeof value === "string" &&
                /^\d{4}-\d{2}-\d{2}T[\d:.]+Z$/.test(value)
                ? value
                : "";
            return typeof value === "number" && Number.isFinite(value)
              ? String(value)
              : "";
          })
          .join(","),
      ),
    ].join("\r\n");
  }
  async trips(offset = 0, exportAll = false, csv = false, paginate = false) {
    const row = this.row("sensor.trip_history");
    if (!row || this.loading || this.archiveLoading) return;
    const selected = this.scopeVersion;
    // Pagination always belongs to the applied period, not unsaved date edits.
    const period =
      (paginate || exportAll) && this.archive ? this.archive : this.tripPeriod;
    const start = period.start_date || "";
    const end = period.end_date || "";
    if (start && end && start >= end) {
      this.message = "Start date must precede end date.";
      this.render();
      return;
    }
    this.archiveLoading = true;
    this.render();
    try {
      const result = await this._hass.callWS({
        type: "audiconnect/vehicle/trips",
        entity_id: row.entity_id,
        offset,
        limit: this.tripLimit,
        export: exportAll,
        ...(start ? { start_date: start } : {}),
        ...(end ? { end_date: end } : {}),
      });
      if (this.scopeVersion !== selected) return;
      if (exportAll) {
        const url = URL.createObjectURL(
          new Blob(
            [
              csv
                ? this.tripCSV(result.trips || [])
                : JSON.stringify(result, null, 2),
            ],
            {
              type: csv ? "text/csv;charset=utf-8" : "application/json",
            },
          ),
        );
        const link = document.createElement("a");
        link.href = url;
        link.download = csv
          ? "audi-trip-history.csv"
          : "audi-trip-history.json";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } else this.archive = result;
    } catch {
      if (this.scopeVersion === selected)
        this.message = "Trip archive unavailable.";
    } finally {
      this.archiveLoading = false;
      this.render();
      if (
        this.scopeVersion !== selected &&
        this.tab === "Trips & Consumption" &&
        !this.archive
      )
        void this.trips();
    }
  }
  click(event) {
    const button = event.target.closest?.("button");
    if (!button || button.disabled) return;
    const data = button.dataset;
    if (data.haMenu !== undefined) {
      this.dispatchEvent(
        new CustomEvent("hass-toggle-menu", {
          detail: {},
          bubbles: true,
          composed: true,
        }),
      );
      return;
    }
    if (data.expand !== undefined) {
      if (this.expanded.has(this.tab)) this.expanded.delete(this.tab);
      else this.expanded.add(this.tab);
      this.render();
      return;
    }
    if (data.tab && TABS.includes(data.tab) && this.hasTab(data.tab)) {
      this.tab = data.tab;
      this.message = "";
      this.render();
      if (
        this.tab === "Trips & Consumption" &&
        !this.archive &&
        this.row("sensor.trip_history")
      )
        void this.trips();
      return;
    }
    if (data.serviceEdit !== undefined) {
      void this.serviceDetails();
      return;
    }
    if (data.serviceSave !== undefined) {
      void this.serviceDetails(true);
      return;
    }
    if (data.serviceCancel !== undefined) {
      this.serviceDraft = this.serviceOriginal = null;
      this.render();
      return;
    }
    if (data.refresh !== undefined) {
      void this.load();
      return;
    }
    if (data.trips !== undefined) {
      void this.trips(
        Number(data.trips),
        false,
        false,
        data.page !== undefined,
      );
      return;
    }
    if (data.tripDays !== undefined) {
      const days = Number(data.tripDays);
      if ([7, 30, 90].includes(days)) {
        const end = new Date();
        end.setUTCHours(0, 0, 0, 0);
        end.setUTCDate(end.getUTCDate() + 1);
        const start = new Date(end);
        start.setUTCDate(start.getUTCDate() - days);
        this.tripPeriod = {
          start_date: start.toISOString().slice(0, 10),
          end_date: end.toISOString().slice(0, 10),
        };
        void this.trips();
      }
      return;
    }
    if (data.tripClear !== undefined) {
      this.tripPeriod = {};
      void this.trips();
      return;
    }
    if (data.export !== undefined) {
      void this.trips(0, true, data.export === "csv");
      return;
    }
    const row = this.current()?.entities.find(
      (r) => r.entity_id === data.entity,
    );
    if (!row) return;
    if (data.service) {
      void this.run(row, data.service);
      return;
    }
    if (data.save !== undefined) {
      void this.save(row);
      return;
    }
    if (data.details !== undefined)
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          detail: { entityId: row.entity_id },
          bubbles: true,
          composed: true,
        }),
      );
  }
  hasTab(tab) {
    if (tab === "Engineering") return Boolean(this.engineeringContext());
    if (tab === "Charging")
      return (this.current()?.entities || []).some(
        (row) =>
          GROUPS.Charging.test(row.key) &&
          ![
            "sensor.range",
            "sensor.hybrid_range",
            "sensor.primary_engine_range",
            "sensor.secondary_engine_range",
            "sensor.primary_engine_range_percent",
            "sensor.secondary_engine_range_percent",
          ].includes(row.key),
      );
    return (
      ["Overview", "Vehicle & Documents", "Settings"].includes(tab) ||
      (this.current()?.entities || []).some((row) => GROUPS[tab]?.test(row.key))
    );
  }
  ordered(rows, keys) {
    return keys.flatMap((key) => rows.filter((row) => row.key === key));
  }
  domainRow(row, controls = false) {
    const state = this.state(row);
    const evidence = this.observationLabel(state);
    const actions = controls ? actionsFor(row, state) : [];
    const value = row.key.startsWith("button.")
      ? this.tr(actions.length ? "Available" : "Unavailable")
      : ["sensor.door_status", "sensor.window_status"].includes(row.key) &&
          state?.state === "stale"
        ? this.tr("Current state unknown")
        : this.tab === "Trips & Consumption"
          ? this.tripEntityValue(row, state)
          : this.display(state);
    const detail =
      evidence && evidence !== value
        ? "<small>" + esc(evidence) + "</small>"
        : "";
    const edit = controls ? this.editor(row, state) : "";
    const feedback = controls && row.control ? this.commandFeedback([row]) : "";
    const hasControls = actions.length > 0 || Boolean(edit);
    const id = esc(row.entity_id);
    const localService =
      row.key === "sensor.service_overview" && !this.hasConfiguredDealer()
        ? ["next_appointment_local", "warranty_expiry_local"]
            .filter((key) => state?.attributes?.[key])
            .map(
              (key) =>
                "<small>" +
                esc(
                  this.tr(
                    key === "next_appointment_local"
                      ? "Next appointment (local)"
                      : "Warranty expiry (local)",
                  ),
                ) +
                ": " +
                esc(state.attributes[key]) +
                "</small>",
            )
            .join("")
        : "";
    if (!hasControls && !feedback)
      return (
        '<button class="status-row" data-entity="' +
        id +
        '" data-details><span>' +
        esc(this.entityLabel(row)) +
        '</span><span class="status-value">' +
        esc(value) +
        detail +
        localService +
        '</span><ha-icon icon="mdi:chevron-right"></ha-icon></button>'
      );
    const buttons = actions
      .map((action) => this.actionHTML(row, action))
      .join("");
    return (
      '<div class="domain-row"><div><strong>' +
      esc(this.entityLabel(row)) +
      "</strong><p>" +
      esc(value) +
      "</p>" +
      detail +
      "</div>" +
      (buttons || edit
        ? '<div class="actions">' + buttons + edit + "</div>"
        : "") +
      '<button data-entity="' +
      id +
      '" data-details>' +
      esc(this.tr(hasControls ? "Control / edit" : "Details")) +
      "</button>" +
      feedback +
      "</div>"
    );
  }
  domainRows(label, rows, controls = false, compact = false) {
    if (!rows.length) return "";
    const content = rows.map((row) => this.domainRow(row, controls));
    return (
      '<section class="status-card domain-section"><h2>' +
      esc(this.tr(label)) +
      "</h2>" +
      (compact
        ? '<div class="trip-summary trip-metrics">' +
          content.map((row) => "<div>" + row + "</div>").join("") +
          "</div>"
        : content.join("")) +
      "</section>"
    );
  }
  featureCoverageHTML() {
    // Use only the permission-scoped native diagnostic sensor. No extra
    // request, raw values, independent eligibility or secondary inventory.
    const row = this.row("sensor.discovery_coverage");
    if (!row) return "";
    const attrs = this.state(row)?.attributes || {};
    const coverage = attrs.feature_coverage;
    if (!coverage) return this.domainRows("Feature coverage", [row]);
    const line = (name, status) =>
      '<div class="status-row"><span>' +
      esc(name) +
      "</span><small>" +
      esc(this.tr(title(status || "unknown"))) +
      "</small></div>";
    const groups = new Map();
    for (const [name, evidence] of Object.entries(coverage.attributes || {})) {
      const group = evidence.capability || "other";
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(line(name, evidence.status));
    }
    const groupHTML = [...groups].map(
      ([name, lines]) =>
        '<details class="status-card" data-disclosure="features-' +
        esc(name) +
        '"><summary>' +
        esc(this.tr(title(name))) +
        " (" +
        lines.length +
        ")</summary>" +
        lines.join("") +
        "</details>",
    );
    const controls = (attrs.controls || []).map((control) =>
      line(
        control.label || control.capability + "." + control.action,
        (control.dispatch_ready
          ? "dispatch ready"
          : control.dispatch_reason || control.status) +
          " · " +
          (control.physical || "not_tested"),
      ),
    );
    const reads = Object.entries(coverage.read_operations || {}).map(
      ([name, evidence]) =>
        line(
          name,
          (evidence.reference_only ? "historical reference" : evidence.result) +
            (evidence.http_status == null
              ? ""
              : " · HTTP " + evidence.http_status),
        ),
    );
    const jobs = Object.entries(attrs.jobs || {}).map(([name, evidence]) =>
      line(
        name,
        evidence.status + " · " + (evidence.schema_inventory || "not_captured"),
      ),
    );
    return (
      '<details class="status-card feature-coverage" data-disclosure="feature-coverage"><summary>' +
      esc(this.tr("Feature coverage")) +
      "</summary><p>" +
      esc(
        this.tr(
          "Catalog evidence is not vehicle support or permission to operate.",
        ),
      ) +
      "</p>" +
      this.domainRow(row) +
      groupHTML.join("") +
      '<details data-disclosure="feature-controls"><summary>' +
      esc(this.tr("Control evidence")) +
      "</summary>" +
      controls.join("") +
      '</details><details data-disclosure="feature-jobs"><summary>' +
      esc(this.tr("Read job evidence")) +
      "</summary>" +
      jobs.join("") +
      '</details><details data-disclosure="feature-reads"><summary>' +
      esc(this.tr("Read operation evidence")) +
      "</summary>" +
      reads.join("") +
      "</details></details>"
    );
  }
  otherVehicleEntities(all) {
    // Any authorized native entity omitted by the existing function groups
    // remains reachable. Keep normal journeys and control paths unchanged.
    const other = all.filter(
      (row) =>
        row.key !== "sensor.discovery_coverage" &&
        !OVERVIEW.includes(row.key) &&
        !QUICK.includes(row.key) &&
        !Object.entries(GROUPS).some(
          ([tab, group]) => this.hasTab(tab) && group.test(row.key),
        ),
    );
    return other.length
      ? '<details class="status-card other-vehicle-entities" data-disclosure="other-vehicle-entities"><summary>' +
          esc(this.tr("Other vehicle entities")) +
          " (" +
          other.length +
          ")</summary>" +
          other.map((row) => this.domainRow(row, true)).join("") +
          "</details>"
      : "";
  }
  journeyGroups(rows, used) {
    return (JOURNEY_GROUPS[this.tab] || [])
      .map(([label, selection]) => {
        const remaining = rows.filter((row) => !used.has(row.entity_id));
        const members = Array.isArray(selection)
          ? this.ordered(remaining, selection)
          : remaining.filter((row) => selection.test(row.key));
        for (const row of members) used.add(row.entity_id);
        const compact = this.tab === "Trips & Consumption";
        return this.domainRows(label, members, !compact, compact);
      })
      .join("");
  }
  detailButton(row, content, className) {
    return row
      ? '<button class="' +
          className +
          '" data-entity="' +
          esc(row.entity_id) +
          '" data-details>' +
          content +
          "</button>"
      : content;
  }
  reading(key) {
    const row = this.row(key);
    return row ? this.state(row) : undefined;
  }
  roleRange(role) {
    const fuels = ["gasoline", "diesel", "petrol", "cng", "lpg"];
    const slots = ["primary", "secondary"].filter((slot) => {
      const type = this.reading("sensor." + slot + "_engine_type");
      return (
        available(type) &&
        (role === "electric"
          ? type.state === "electric"
          : fuels.includes(type.state))
      );
    });
    if (slots.length !== 1) return undefined;
    const row = this.row("sensor." + slots[0] + "_engine_range");
    return row && available(this.state(row)) ? row : undefined;
  }
  energyCards() {
    const cards = [
      ["sensor.state_of_charge", "Battery", "electric", "mdi:battery-charging"],
      ["sensor.tank_level", "Fuel", "fuel", "mdi:gas-station"],
    ];
    const html = cards
      .filter(([key]) => this.row(key))
      .map(([key, label, role, icon]) => {
        const state = this.reading(key);
        const rangeRow = this.roleRange(role);
        const range = rangeRow && this.state(rangeRow);
        const n = Number(state?.state);
        const pct =
          available(state) &&
          state.attributes?.unit_of_measurement === "%" &&
          Number.isFinite(n) &&
          n >= 0 &&
          n <= 100;
        return (
          '<article class="energy ' +
          role +
          '"><span class="label"><ha-icon icon="' +
          icon +
          '"></ha-icon> ' +
          esc(this.tr(label)) +
          "</span>" +
          this.detailButton(
            this.row(key),
            "<strong>" + esc(this.display(state)) + "</strong>",
            "entity-value",
          ) +
          (pct
            ? '<div class="meter"><span style="width:' + n + '%"></span></div>'
            : "") +
          (range
            ? this.detailButton(
                rangeRow,
                "<small>" +
                  esc(this.display(range)) +
                  " " +
                  esc(this.tr(role + " range")) +
                  (this.observationLabel(range)
                    ? " · " + esc(this.observationLabel(range))
                    : "") +
                  "</small>",
                "entity-value",
              )
            : "") +
          (this.observationLabel(state)
            ? "<small>" + esc(this.observationLabel(state)) + "</small>"
            : "") +
          "</article>"
        );
      })
      .join("");
    const range = this.reading("sensor.range");
    return (
      (html ? '<div class="energy-grid">' + html + "</div>" : "") +
      (available(range)
        ? this.detailButton(
            this.row("sensor.range"),
            esc(this.tr("Total range")) +
              " · " +
              esc(this.display(range)) +
              (this.observationLabel(range)
                ? " · " + esc(this.observationLabel(range))
                : ""),
            "entity-value total-range",
          )
        : "")
    );
  }
  actionHTML(row, action, icon = "") {
    if (!row || !action) return "";
    const selection = this.actionSelection(row, action.service);
    const pending = this.busy.has(row.entity_id + ":" + action.service);
    return (
      '<button class="action" data-entity="' +
      esc(row.entity_id) +
      '" data-service="' +
      esc(action.service) +
      '" data-selection="' +
      selection +
      '" aria-pressed="' +
      (selection === "active") +
      '" aria-busy="' +
      pending +
      '" ' +
      (this.loading || this.actionBusy(row, action.service) ? "disabled" : "") +
      ">" +
      (icon ? '<ha-icon icon="' + esc(icon) + '"></ha-icon>' : "") +
      esc(
        action.label === row.name
          ? this.entityLabel(row)
          : this.tr(action.label),
      ) +
      "</button>"
    );
  }
  homeActions() {
    const link = (tab, label, icon) =>
      this.hasTab(tab)
        ? '<button data-tab="' +
          esc(tab) +
          '"><ha-icon icon="' +
          icon +
          '"></ha-icon>' +
          esc(this.tr(label)) +
          "</button>"
        : "";
    const button = (row, action, icon, label) =>
      row && action ? this.actionHTML(row, { ...action, label }, icon) : "";
    const lock = this.row("lock.lock");
    const state = lock && this.state(lock);
    const lockAction =
      lock &&
      available(state) &&
      !state.attributes?.state_is_optimistic &&
      state.attributes?.state_source === "vehicle"
        ? actionsFor(lock, state).find(
            (action) =>
              action.service ===
              (state.state === "locked"
                ? "unlock"
                : state.state === "unlocked"
                  ? "lock"
                  : ""),
          )
        : undefined;
    const flash = this.row("button.flash_lights");
    const flashAction =
      flash &&
      actionsFor(flash, this.state(flash)).find(
        (action) => action.service === "press",
      );
    const content =
      link("Charging", "Charge", "mdi:ev-plug-type2") +
      link("Climate", "Climate", "mdi:fan") +
      (lockAction
        ? button(lock, lockAction, "mdi:lock-outline", lockAction.label)
        : link("Access & Security", "Access", "mdi:lock-outline")) +
      button(flash, flashAction, "mdi:lightbulb-outline", "Flash");
    return content
      ? "<section><h2>" +
          esc(this.tr("Quick actions")) +
          '</h2><div class="shortcuts">' +
          content +
          "</div></section>"
      : "";
  }
  refreshPanel() {
    const rows = [
      "button.v3_refresh_cloud",
      "button.refresh_vehicle_data",
      "button.wake_vehicle_modern",
    ]
      .map((key) => this.row(key))
      .filter(Boolean);
    if (!rows.length) return "";
    const descriptions = {
      "button.v3_refresh_cloud":
        "Refresh account data without waking the vehicle.",
      "button.refresh_vehicle_data":
        "Request newer vehicle data, if supported.",
      "button.wake_vehicle_modern": "Wake the vehicle only when needed.",
    };
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Update vehicle data")) +
      "</h2>" +
      rows
        .map((row) => {
          const actions = actionsFor(row, this.state(row));
          return (
            '<div class="status-row"><span>' +
            esc(this.tr(descriptions[row.key])) +
            '</span><span class="status-value">' +
            (actions.length
              ? this.actionHTML(row, actions[0])
              : esc(this.tr("Unavailable"))) +
            this.commandFeedback([row]) +
            "</span></div>"
          );
        })
        .join("") +
      "</section>"
    );
  }
  statusRows() {
    const entries = [
      [
        this.row("binary_sensor.any_door_open")
          ? "binary_sensor.any_door_open"
          : "sensor.door_status",
        "Doors",
        "mdi:car-door",
      ],
      [
        this.row("binary_sensor.any_window_open")
          ? "binary_sensor.any_window_open"
          : "sensor.window_status",
        "Windows",
        "mdi:car-door",
      ],
      ["lock.lock", "Lock", "mdi:lock-outline"],
      ["sensor.charging_state", "Charging", "mdi:ev-plug-type2"],
      ["sensor.climatisation_state", "Climate", "mdi:fan"],
      ["sensor.parked_in", "Location", "mdi:map-marker-outline"],
      ["sensor.mileage", "Odometer", "mdi:gauge"],
      [
        "binary_sensor.integration_problem",
        "Integration status",
        "mdi:cloud-alert",
      ],
    ];
    const rows = entries
      .filter(([key]) => this.row(key))
      .map(([key, label, icon]) => {
        const state = this.reading(key);
        return (
          '<button class="status-row" data-entity="' +
          esc(this.row(key).entity_id) +
          '" data-details><ha-icon icon="' +
          icon +
          '"></ha-icon><span>' +
          esc(this.tr(label)) +
          '</span><span class="status-value">' +
          esc(
            ["sensor.door_status", "sensor.window_status"].includes(key) &&
              state?.state === "stale"
              ? this.tr("Current state unknown")
              : this.display(state),
          ) +
          (this.observationLabel(state)
            ? "<small>" + esc(this.observationLabel(state)) + "</small>"
            : "") +
          '</span><ha-icon icon="mdi:chevron-right"></ha-icon></button>'
        );
      })
      .join("");
    const service = this.reading("sensor.service_overview");
    const serviceHtml = this.row("sensor.service_overview")
      ? '<section class="status-card"><h2>' +
        esc(this.tr("Service & maintenance")) +
        '</h2><button class="status-row" data-entity="' +
        esc(this.row("sensor.service_overview").entity_id) +
        '" data-details><ha-icon icon="mdi:wrench-outline"></ha-icon><span>' +
        esc(this.tr("Maintenance")) +
        '</span><span class="status-value">' +
        esc(this.display(service)) +
        (this.observationLabel(service)
          ? "<small>" + esc(this.observationLabel(service)) + "</small>"
          : "") +
        '</span><ha-icon icon="mdi:chevron-right"></ha-icon></button></section>'
      : "";
    return (
      (rows
        ? '<section class="status-card"><h2>' +
          esc(this.tr("Vehicle status")) +
          "</h2>" +
          rows +
          "</section>"
        : "") + serviceHtml
    );
  }
  accessStatus(rows) {
    const groups = [
      [
        "Doors",
        /^(sensor\.door|binary_sensor\.(any_door|(?:left|right)_(?:front|rear)_door))/,
      ],
      [
        "Windows",
        /^(sensor\.window|binary_sensor\.(any_window|(?:left|right)_(?:front|rear)_window))/,
      ],
      [
        "Other openings and security",
        /^binary_sensor\.(trunk|hood|sun_roof|roof_cover|safelock|parking_light)/,
      ],
    ];
    const used = new Set();
    const html = groups
      .map(([label, pattern]) => {
        const members = rows.filter((row) => pattern.test(row.key));
        if (!members.length) return "";
        for (const row of members) used.add(row.entity_id);
        const aggregate = members.filter((row) =>
          /^binary_sensor\.any_/.test(row.key),
        );
        const summary = members.find((row) =>
          /^sensor\.(door|window)_status$/.test(row.key),
        );
        const primary = summary
          ? [summary]
          : aggregate.length
            ? aggregate
            : members;
        const details = members.filter((row) => !primary.includes(row));
        // Reuse the native aggregate's already normalized component attributes.
        // Prefer a separately exposed native entity wherever one exists.
        const attrs = summary ? this.state(summary)?.attributes : null;
        const side = summary?.key === "sensor.door_status" ? "door" : "window";
        const components = [
          ["frontLeft", "Front left", "left_front_" + side + "_open"],
          ["frontRight", "Front right", "right_front_" + side + "_open"],
          ["rearLeft", "Rear left", "left_rear_" + side + "_open"],
          ["rearRight", "Rear right", "right_rear_" + side + "_open"],
          ["trunk", "Trunk", "trunk_open"],
          ["bonnet", "Bonnet", "hood_open"],
          ["sunRoof", "Sunroof", "sun_roof"],
          ["roofCover", "Roof cover", "roof_cover"],
        ];
        const reported = {
          ...attrs?.components,
          ...attrs?.roof_components,
        };
        const componentHTML = components
          .filter(
            ([key, , native]) =>
              typeof reported[key] === "string" &&
              !rows.some((row) => row.key === "binary_sensor." + native),
          )
          .map(
            ([key, label]) =>
              '<div class="status-row"><span>' +
              esc(this.tr(label)) +
              '</span><span class="status-value">' +
              esc(this.tr(reported[key])) +
              "</span></div>",
          )
          .join("");
        const evidence = attrs?.api_family
          ? '<p class="muted">' +
            esc(this.tr("Source")) +
            ": " +
            esc(attrs.api_family) +
            (this.observationLabel(this.state(summary))
              ? " · " + esc(this.observationLabel(this.state(summary)))
              : "") +
            "</p>"
          : "";
        return (
          '<section class="status-card"><h2>' +
          esc(this.tr(label)) +
          "</h2>" +
          primary.map((row) => this.domainRow(row)).join("") +
          (details.length || componentHTML || evidence
            ? '<details data-disclosure="' +
              esc(label) +
              '"><summary>' +
              esc(this.tr("Details")) +
              "</summary>" +
              evidence +
              componentHTML +
              details.map((row) => this.domainRow(row)).join("") +
              "</details>"
            : "") +
          "</section>"
        );
      })
      .join("");
    return { html, used };
  }
  editor(row, s) {
    if (
      !row.control ||
      !s ||
      s.state === "unavailable" ||
      (!available(s) && !row.key.startsWith("climate."))
    )
      return "";
    const attrs = s.attributes || {};
    const value =
      this.drafts.get(row.entity_id) ??
      (row.key.startsWith("climate.") ? (attrs.temperature ?? "") : s.state);
    const id = esc(row.entity_id);
    const disabled = this.entityBusy(row) ? "disabled" : "";
    let field = "";
    if (
      row.key.startsWith("number.") &&
      Number.isFinite(attrs.min) &&
      Number.isFinite(attrs.max)
    ) {
      field =
        '<input type="number" aria-label="' +
        esc(this.entityLabel(row)) +
        '" data-edit-entity="' +
        id +
        '" min="' +
        esc(attrs.min) +
        '" max="' +
        esc(attrs.max) +
        '" step="' +
        esc(attrs.step ?? "any") +
        '" value="' +
        esc(value) +
        '" ' +
        disabled +
        ">";
    } else if (
      row.key.startsWith("climate.") &&
      Number(attrs.supported_features) & 1 &&
      Number.isFinite(attrs.min_temp) &&
      Number.isFinite(attrs.max_temp)
    ) {
      field =
        '<span class="label">' +
        esc(this.tr("Target temperature")) +
        " (" +
        esc(this.temperatureUnit(attrs)) +
        ')</span><input type="number" aria-label="' +
        esc(this.tr("Target temperature")) +
        '" data-edit-entity="' +
        id +
        '" min="' +
        esc(attrs.min_temp) +
        '" max="' +
        esc(attrs.max_temp) +
        '" step="' +
        esc(attrs.target_temp_step ?? "any") +
        '" value="' +
        esc(value) +
        '" ' +
        disabled +
        ">";
    } else if (
      row.key.startsWith("select.") &&
      Array.isArray(attrs.options) &&
      attrs.options.length
    ) {
      field =
        '<select aria-label="' +
        esc(this.entityLabel(row)) +
        '" data-edit-entity="' +
        id +
        '" ' +
        disabled +
        ">" +
        attrs.options
          .map(
            (o) =>
              '<option value="' +
              esc(o) +
              '" ' +
              (o === value ? "selected" : "") +
              ">" +
              esc(this.formattedState({ ...s, state: o })) +
              "</option>",
          )
          .join("") +
        "</select>";
    }
    return field
      ? '<div class="editor">' +
          field +
          '<button data-entity="' +
          id +
          '" data-save ' +
          disabled +
          (">" + esc(this.tr("Apply")) + "</button></div>")
      : "";
  }
  commandFeedback(rows) {
    const records = rows
      .map((row) => this.state(row)?.attributes)
      .filter((a) => a?.command_status);
    const timed = records.filter((a) =>
      Number.isFinite(Date.parse(a.command_requested_at)),
    );
    const latest =
      timed.sort(
        (a, b) =>
          Date.parse(b.command_requested_at) -
          Date.parse(a.command_requested_at),
      )[0] || (records.length === 1 ? records[0] : null);
    if (!latest) return "";
    const message = {
      pending: "Requested",
      accepted_unconfirmed: "Unconfirmed",
      backend_completed: "Unconfirmed",
      rejected: "Request rejected",
      uncertain: "Unconfirmed",
      physical_failed: "Physical action failed",
      readback_mismatch: "Vehicle reported a different state",
    }[latest.command_status];
    if (!message) return "";
    if (
      ["Requested", "Unconfirmed"].includes(message) &&
      records.some((a) => a.state_is_optimistic)
    )
      return "";
    return (
      '<div class="command-feedback" role="status"><small>' +
      esc(this.tr(message)) +
      "</small></div>"
    );
  }
  async serviceDetails(save = false) {
    const row = this.row("sensor.local_dealer");
    if (
      !row ||
      !this._hass?.user?.is_admin ||
      this.loading ||
      this.serviceBusy ||
      (save && !this.serviceDraft)
    )
      return;
    const selected = this.scopeVersion;
    this.serviceBusy = true;
    this.render();
    try {
      const result = await this._hass.callWS({
        type: "audiconnect/vehicle/service_details",
        entity_id: row.entity_id,
        ...(save
          ? {
              updates: Object.fromEntries(
                Object.entries(this.serviceDraft).filter(
                  ([key, value]) =>
                    value !== (this.serviceOriginal?.[key] || ""),
                ),
              ),
            }
          : {}),
      });
      if (this.scopeVersion !== selected) return;
      this.serviceDraft = { ...result.settings };
      this.serviceOriginal = { ...result.settings };
      if (save) this.message = "Service details saved in Home Assistant.";
    } catch {
      if (this.scopeVersion === selected)
        this.message =
          "Service details could not be saved or loaded. Check the entries and access.";
    } finally {
      this.serviceBusy = false;
      this.render();
    }
  }
  vehicleVIN() {
    // The existing server-side vehicle list supplies VIN only to admins.
    if (!this._hass?.user?.is_admin || this._hass.connected === false)
      return "";
    const vin = String(this.current()?.vin || "").toUpperCase();
    return /^[A-HJ-NPR-Z0-9]{17}$/.test(vin) ? vin : "";
  }
  identityDetails(state, used) {
    const row = this.row("sensor.model");
    const a = state?.attributes || {};
    // The model sensor can have an unknown state and an observed model year.
    // Unavailable (e.g. inventory removed) is not independent year evidence.
    const vin = this.vehicleVIN();
    const hasModel =
      row && (available(state) || (state?.state === "unknown" && a.model_year));
    if (!hasModel && !vin) return "";
    if (hasModel) used.add(row.entity_id);
    const stamp = (value) => {
      const parsed = Date.parse(value);
      return Number.isFinite(parsed)
        ? new Date(parsed).toLocaleString(this._hass?.language)
        : this.tr("Capture time unknown");
    };
    const details = hasModel
      ? [
          [
            this.entityLabel(row),
            this.modelLabel(state),
            [
              this.identityLabel(state),
              a.presentation_source === "manufacturer"
                ? stamp(a.identity_observed_at)
                : "",
            ]
              .filter(Boolean)
              .join(" · "),
          ],
          [
            this.tr("Model year"),
            a.model_year || this.tr("Model year unknown"),
            a.model_year ? stamp(a.year_observed_at) : "",
          ],
        ]
      : [];
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Manufacturer identity")) +
      "</h2>" +
      details
        .map(([label, value, evidence]) =>
          this.detailButton(
            row,
            "<span>" +
              esc(label) +
              '</span><span class="status-value">' +
              esc(value) +
              (evidence ? "<small>" + esc(evidence) + "</small>" : "") +
              "</span>",
            "status-row",
          ),
        )
        .join("") +
      (vin
        ? '<div class="status-row"><span>VIN</span><span class="status-value vin-value">' +
          esc(vin) +
          "</span></div>"
        : "") +
      "</section>"
    );
  }
  publicModelReference() {
    const state = this.reading("sensor.model");
    if (
      this._hass?.connected === false ||
      !available(state) ||
      state.attributes?.presentation_source !== "manufacturer"
    )
      return undefined;
    const model = String(state.state)
      .trim()
      .replace(/\s+/g, " ")
      .replace(/\bTFSI e (\d{2}) TFSI e\b/gi, "$1 TFSI e");
    const year = String(state.attributes.model_year || "");
    const matches = PUBLIC_MODEL_REFERENCES.filter(
      (reference) =>
        reference.years.includes(year) && reference.model.test(model),
    );
    return matches.length === 1 ? matches[0] : undefined;
  }
  publicReferenceHTML() {
    const reference = this.publicModelReference();
    if (!reference) return "";
    const language = this.userLanguage().split("-")[0];
    const locale = ["nl", "fr", "de"].includes(language) ? language : "en";
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Manufacturer specifications")) +
      '</h2><p class="muted">' +
      esc(
        reference.title +
          " · " +
          this.reading("sensor.model").attributes.model_year,
      ) +
      " · " +
      esc(this.tr("Model reference, not measured vehicle data")) +
      "</p>" +
      reference.values
        .map(
          ([label, value, unit]) =>
            '<div class="status-row"><span>' +
            esc(this.tr(label)) +
            '</span><span class="status-value">' +
            esc(value.toLocaleString(locale) + " " + unit) +
            "</span></div>",
        )
        .join("") +
      (reference.assembly
        ? '<div class="status-row"><span>' +
          esc(this.tr("Model series assembly location")) +
          '</span><span class="status-value"><a href="' +
          esc(reference.assembly.source) +
          '" target="_blank" rel="noopener noreferrer">' +
          esc(this.tr(reference.assembly.location)) +
          " ↗</a></span></div>"
        : "") +
      '<div class="actions"><a href="' +
      esc(reference.source) +
      '" target="_blank" rel="noopener noreferrer">' +
      esc(this.tr("Audi source")) +
      " ↗</a></div></section>"
    );
  }
  officialDocuments(maintenance = false) {
    const links = maintenance
      ? [
          ["Owner's Manual", this.manualURL()],
          ["myAudi", "https://my.audi.com/"],
        ]
      : DOCS.map(([label, url]) => [
          label,
          label === "Owner's Manual" ? this.manualURL() : url,
        ]);
    const reference = this.publicModelReference();
    if (reference) {
      const language = this.userLanguage().split("-")[0];
      links.push([
        "Rescue sheet (PDF)",
        Object.hasOwn(reference.rescue, language)
          ? reference.rescue[language]
          : reference.rescue.en,
      ]);
      if (!maintenance)
        links.push(["Technical model information", reference.modelDocument]);
    }
    return (
      "<section><h2>" +
      esc(
        this.tr(
          maintenance
            ? "Manufacturer maintenance information"
            : "Official documents & information",
        ),
      ) +
      '</h2><p class="muted">' +
      esc(
        this.tr(
          maintenance
            ? "Use the official manual for maintenance instructions and myAudi for available service records. These are external services, not synchronized maintenance history."
            : "Open the official Audi services. Select your vehicle in the external service; availability depends on your market and account.",
        ),
      ) +
      '</p><div class="actions">' +
      links
        .map(
          ([label, url]) =>
            '<a href="' +
            esc(url) +
            '" target="_blank" rel="noopener noreferrer">' +
            esc(this.tr(label)) +
            " ↗</a>",
        )
        .join("") +
      "</div></section>"
    );
  }
  manualURL() {
    const language = this.userLanguage();
    const locale = {
      nl: "nl_NL",
      "nl-nl": "nl_NL",
      "nl-be": "nl_NL",
      fr: "fr_FR",
      "fr-fr": "fr_FR",
      "fr-be": "fr_FR",
      de: "de_DE",
      "de-de": "de_DE",
      "de-at": "de_DE",
      en: "en_GB",
      "en-gb": "en_GB",
    }[language];
    const vin = this.vehicleVIN();
    if (!vin || !locale)
      return (
        "https://ownersmanual.audi.com/" + (locale ? "home/" + locale : "")
      );
    const url = new URL("https://ownersmanual.audi.com/web/rdw/start");
    url.searchParams.set("cid", btoa(vin));
    url.searchParams.set("language", locale);
    url.searchParams.set("origin", "GPSR");
    return url.href;
  }
  hasConfiguredDealer() {
    const state = this.reading("sensor.local_dealer");
    return available(state) && state.attributes?.configured === true;
  }
  configurationURL() {
    const entry = this.current()?.configuration_entry;
    return (
      "/config/integrations/integration/audiconnect" +
      (typeof entry === "string" && entry
        ? "#config_entry=" + encodeURIComponent(entry)
        : "")
    );
  }
  serviceHTML() {
    const row = this.row("sensor.local_dealer");
    const admin = this._hass?.user?.is_admin;
    if (!row && !admin) return "";
    const state = row && this.state(row);
    const fields = [
      ["dealer_name", "Dealer"],
      ["dealer_city", "City"],
      ["dealer_address", "Address"],
      ["dealer_phone", "Phone"],
      ["dealer_website", "Website"],
      ["next_service_date", "Next appointment"],
      ["warranty_expiry", "Warranty expiry"],
    ];
    const editing = admin && row && this.serviceDraft;
    let content = "";
    if (editing) {
      content =
        '<div class="service-form">' +
        fields
          .map(
            ([key, label]) =>
              "<label>" +
              esc(this.tr(label)) +
              '<input maxlength="255" type="' +
              (key.endsWith("_date") || key === "warranty_expiry"
                ? "date"
                : "text") +
              '" data-service-field="' +
              key +
              '" value="' +
              esc(this.serviceDraft[key] || "") +
              '"></label>',
          )
          .join("") +
        '</div><div class="actions"><button class="action" data-service-save ' +
        (this.serviceBusy ? "disabled" : "") +
        (">" +
          esc(this.tr("Save details")) +
          "</button><button data-service-cancel ") +
        (this.serviceBusy ? "disabled" : "") +
        (">" + esc(this.tr("Close")) + "</button></div>");
    } else if (this.hasConfiguredDealer()) {
      content = fields
        .map(([key, label]) => [
          label,
          key === "dealer_name" ? state.state : state.attributes[key],
        ])
        .filter(([, value]) => typeof value === "string" && value)
        .map(
          ([label, value]) =>
            '<div class="status-row"><span>' +
            esc(this.tr(label)) +
            '</span><span class="status-value">' +
            esc(value) +
            "</span></div>",
        )
        .join("");
    } else if (row) {
      content = this.domainRow(row);
    }
    const actions = admin
      ? '<div class="actions">' +
        (row && !editing
          ? "<button data-service-edit " +
            (this.serviceBusy ? "disabled" : "") +
            (">" + esc(this.tr("Edit service details")) + "</button>")
          : "") +
        '<a href="' +
        esc(this.configurationURL()) +
        '">' +
        esc(this.tr("Open Audi Connect configuration")) +
        "</a></div>"
      : "";
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Service contact")) +
      '</h2><p class="muted">' +
      esc(this.tr("Your local information, not manufacturer records.")) +
      "</p>" +
      content +
      actions +
      "</section>"
    );
  }
  climateActions(row) {
    const alias = this.row("switch.climate_quick_control");
    const rows = [row, alias].filter(Boolean);
    return ["turn_on", "turn_off"].flatMap((service) => {
      for (const candidate of rows) {
        const action = actionsFor(candidate, this.state(candidate)).find(
          (a) => a.service === service,
        );
        if (action) return [{ row: candidate, action }];
      }
      return [];
    });
  }
  climatePanel(row, rows = [], used = new Set()) {
    const state = this.state(row);
    const a = state?.attributes || {};
    const temp =
      typeof a.temperature === "number" && Number.isFinite(a.temperature)
        ? a.temperature
        : null;
    const unit = this.temperatureUnit(a);
    const targetSource =
      a.target_temperature_source === "local_pending"
        ? "Applied on next start"
        : a.target_temperature_source === "last_known_vehicle"
          ? "Last reported target"
          : "";
    const source = this.observationLabel(state);
    const actions = this.climateActions(row);
    const related = rows.filter(
      (item) =>
        item.entity_id !== row.entity_id &&
        item.key !== "switch.climate_quick_control" &&
        (/^(button|switch)\./.test(item.key) ||
          [
            "sensor.outdoor_temperature",
            "sensor.remaining_climatisation_time",
            "sensor.next_climatisation_timer_local",
          ].includes(item.key)),
    );
    for (const item of related) used.add(item.entity_id);
    const id = esc(row.entity_id);
    const dial =
      temp !== null &&
      Number.isFinite(a.min_temp) &&
      Number.isFinite(a.max_temp) &&
      a.max_temp > a.min_temp
        ? '<svg viewBox="0 0 200 130" role="img" aria-label="' +
          esc(this.tr("Target temperature")) +
          '"><path d="M24 113 A80 80 0 1 1 176 113" fill="none" stroke="var(--divider-color)" stroke-width="10" stroke-linecap="round"/><path d="M24 113 A80 80 0 1 1 176 113" fill="none" stroke="var(--primary-color)" stroke-width="10" stroke-linecap="round" pathLength="100" stroke-dasharray="' +
          Math.max(
            0,
            Math.min(
              100,
              (100 * (temp - a.min_temp)) / (a.max_temp - a.min_temp),
            ),
          ) +
          ' 100"/><text x="100" y="82" text-anchor="middle" fill="currentColor" font-size="32" font-weight="600">' +
          esc(temp) +
          '°</text><text x="100" y="104" text-anchor="middle" fill="currentColor" font-size="11">' +
          esc(unit) +
          "</text></svg>"
        : '<strong class="climate-unknown">' +
          esc(this.tr("Target temperature unavailable")) +
          "</strong>";
    return (
      '<section class="status-card climate-panel"><h2>' +
      esc(this.tr("Cabin climate")) +
      "</h2>" +
      dial +
      (targetSource
        ? '<p class="muted">' + esc(this.tr(targetSource)) + "</p>"
        : "") +
      "<p>" +
      esc(this.display(state)) +
      (source ? " · " + esc(this.tr(source)) : "") +
      "</p>" +
      '<div class="actions">' +
      actions.map(({ row, action }) => this.actionHTML(row, action)).join("") +
      "</div>" +
      this.editor(row, state) +
      this.commandFeedback(
        [row, this.row("switch.climate_quick_control")].filter(Boolean),
      ) +
      '<button data-entity="' +
      id +
      ('" data-details>' + esc(this.tr("Climate details")) + "</button>") +
      (related.length
        ? '<div class="climate-related">' +
          related.map((item) => this.domainRow(item, true)).join("") +
          "</div>"
        : "") +
      "</section>"
    );
  }
  chargingPanel(rows = [], used = new Set()) {
    const battery = this.reading("sensor.state_of_charge");
    const control = this.row("switch.charging");
    const switchActions = control
      ? actionsFor(control, this.state(control))
      : [];
    const choices = [
      ["turn_on", "button.start_charging_modern", "Start charging"],
      ["turn_off", "button.stop_charging_modern", "Stop charging"],
    ].flatMap(([service, fallbackKey, label]) => {
      const direct = switchActions.find((action) => action.service === service);
      if (direct) return [{ row: control, service, label }];
      const row = this.row(fallbackKey);
      return row &&
        actionsFor(row, this.state(row)).some(
          (action) => action.service === "press",
        )
        ? [{ row, service: "press", label }]
        : [];
    });
    const actions = choices
      .map(({ row, service, label }) =>
        this.actionHTML(row, { service, label }),
      )
      .join("");
    const n = Number(battery?.state);
    const pct =
      available(battery) &&
      battery.attributes?.unit_of_measurement === "%" &&
      Number.isFinite(n) &&
      n >= 0 &&
      n <= 100;
    const reported = control ? this.state(control)?.attributes : null;
    const inactive =
      reported?.state_source === "vehicle" &&
      reported.last_reported_state === false &&
      reported.vehicle_freshness === "fresh";
    const fields = [
      ["Charging status", "sensor.charging_state"],
      ["Plug", "binary_sensor.plug_state"],
      ["Charging power", "sensor.charging_power"],
      ["Time remaining", "sensor.remaining_charging_time"],
      ["Estimated completion", "sensor.charging_complete_time"],
    ]
      .map(([label, key]) => [this.tr(label), this.row(key)])
      .filter(
        ([, row]) =>
          row &&
          this.state(row) &&
          !(
            inactive &&
            [
              "sensor.remaining_charging_time",
              "sensor.charging_complete_time",
            ].includes(row.key)
          ),
      );
    const details = this.ordered(rows, [
      "sensor.active_charging_profile_name",
      "sensor.charging_mode",
      "sensor.charging_current_limit_a",
      "sensor.charging_current_limit_mode",
      "sensor.max_charge_current",
      "sensor.actual_charge_rate",
      "sensor.charge_power_limitation_reason",
      "sensor.target_state_of_charge",
      "sensor.active_charging_profile_target_soc",
      "sensor.active_charging_profile_min_soc",
    ]);
    const settings = rows.filter((row) => /^(number|select)\./.test(row.key));
    for (const row of [...details, ...settings]) used.add(row.entity_id);
    const rangeRow = this.roleRange("electric");
    const range = rangeRow && this.state(rangeRow);
    return (
      '<section class="status-card charge-panel"><h2>' +
      esc(this.tr("Charging")) +
      "</h2>" +
      (battery
        ? '<div class="charge-level">' +
          this.detailButton(
            this.row("sensor.state_of_charge"),
            "<strong>" + esc(this.display(battery)) + "</strong>",
            "entity-value",
          ) +
          (this.observationLabel(battery)
            ? "<small>" + esc(this.observationLabel(battery)) + "</small>"
            : "") +
          (pct
            ? '<div class="meter"><span style="width:' + n + '%"></span></div>'
            : "") +
          "</div>"
        : "") +
      (range
        ? this.detailButton(
            rangeRow,
            esc(this.tr("electric range")) +
              " · " +
              esc(this.display(range)) +
              (this.observationLabel(range)
                ? " · " + esc(this.observationLabel(range))
                : ""),
            "entity-value total-range",
          )
        : "") +
      [...fields, ...details.map((row) => [this.entityLabel(row), row])]
        .map(([label, row]) => {
          const state = this.state(row);
          return this.detailButton(
            row,
            "<span>" +
              esc(label) +
              '</span><span class="status-value">' +
              esc(this.display(state)) +
              (this.observationLabel(state)
                ? "<small>" + esc(this.observationLabel(state)) + "</small>"
                : "") +
              "</span>",
            "status-row",
          );
        })
        .join("") +
      (typeof reported?.last_reported_state === "boolean" &&
      reported.state_source !== "vehicle"
        ? '<p class="muted">' +
          esc(this.tr("Last reported charging state")) +
          ": " +
          esc(this.tr(reported.last_reported_state ? "On" : "Off")) +
          (reported.last_known_captured
            ? " · " +
              esc(
                new Date(reported.last_known_captured).toLocaleString(
                  this._hass?.language,
                ),
              )
            : "") +
          "</p>"
        : "") +
      (actions ? '<div class="actions">' + actions + "</div>" : "") +
      this.commandFeedback(
        [
          control,
          this.row("button.start_charging_modern"),
          this.row("button.stop_charging_modern"),
        ].filter(Boolean),
      ) +
      (settings.length
        ? '<div class="charge-settings"><h3>' +
          esc(this.tr("Settings")) +
          "</h3>" +
          settings.map((row) => this.domainRow(row, true)).join("") +
          "</div>"
        : "") +
      "</section>"
    );
  }
  ownershipHTML() {
    const model = this.reading("sensor.model");
    const classification = this.reading("sensor.car_type");
    const envelope =
      model?.attributes?.connected_services ||
      classification?.attributes?.connected_services;
    const list = envelope?.data?.items;
    if (!Array.isArray(list)) return "";
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Connected services")) +
      '</h2><p class="muted">' +
      esc(this.tr("Reported by Audi")) +
      " · " +
      "" +
      esc(
        this.observationLabel(
          { state: "reported", attributes: envelope },
          true,
        ) || this.tr("Capture time unknown"),
      ) +
      '</p><details data-disclosure="connected-services"><summary>' +
      esc(this.tr("Details")) +
      " · " +
      list.length +
      "</summary>" +
      list
        .map(
          (service) =>
            '<div class="status-row"><span>' +
            esc(title(service.id)) +
            '</span><span class="status-value">' +
            (service.expiration_date
              ? esc(this.tr("Expires")) +
                " " +
                esc(service.expiration_date.slice(0, 10))
              : esc(this.tr("Expiry not reported"))) +
            "</span></div>",
        )
        .join("") +
      (list.length
        ? ""
        : "<p>" + esc(this.tr("No service records returned.")) + "</p>") +
      "</details></section>"
    );
  }
  healthHTML() {
    const envelope = this.reading("sensor.service_overview")?.attributes
      ?.health_warning_evidence;
    if (!envelope?.data) return "";
    const data = envelope.data;
    const warningRows = Array.isArray(data.warnings?.items)
      ? data.warnings.items
      : [];
    const campaigns = Array.isArray(data.campaigns?.items)
      ? data.campaigns.items
      : [];
    const rows = [...warningRows, ...campaigns]
      .map(
        (row) =>
          '<div class="status-row"><span>' +
          esc(
            row.text ||
              title(row.type || row.category || "Reported vehicle notice"),
          ) +
          '</span><span class="status-value">' +
          esc(row.occurred_at || "") +
          "</span></div>",
      )
      .join("");
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Vehicle health & notices")) +
      '</h2><p class="muted">' +
      esc(
        this.qualityLabel({ state: "reported", attributes: envelope }) ||
          this.tr("Capture time unknown"),
      ) +
      "</p>" +
      (data.tyre_warning_reported === true
        ? '<p class="attention">' +
          esc(this.tr("Tyre warning reported by Audi.")) +
          "</p>"
        : "") +
      (rows ||
        "<p>" +
          esc(
            this.tr(
              "No specific warning was returned. This does not establish that the vehicle has no faults or recalls.",
            ),
          ) +
          "</p>") +
      "</section>"
    );
  }
  timersHTML() {
    const groups =
      this.tab === "Charging"
        ? [
            [
              [
                "sensor.charging_timer_enabled_count",
                "sensor.charging_state",
                "sensor.charging_mode",
              ],
              "charging_timers",
              "Charging schedules",
            ],
            [
              [
                "sensor.charging_state",
                "sensor.charging_timer_enabled_count",
                "sensor.charging_mode",
              ],
              "departure_charging_timers",
              "Departure schedules",
            ],
          ]
        : [
            [
              [
                "climate.climatisation",
                "sensor.climatisation_timer_enabled_count",
              ],
              "climate_timers",
              "Climate schedules",
            ],
            [
              [
                "climate.climatisation",
                "sensor.climatisation_timer_enabled_count",
              ],
              "departure_climate_timers",
              "Departure schedules",
            ],
            [
              [
                "climate.climatisation",
                "sensor.climatisation_timer_enabled_count",
              ],
              "ventilation_timers",
              "Ventilation schedules",
            ],
          ];
    const enabled = (v) =>
      this.tr(v === true ? "Enabled" : v === false ? "Disabled" : "Unknown");
    return groups
      .map(([keys, detail, label]) => {
        // These native entities project the same canonical detail, not separate sources.
        const envelope = keys
          .map((key) => this.reading(key)?.attributes?.[detail])
          .find(
            (value) =>
              Array.isArray(value?.data?.items) ||
              value?.verification === "invalid_value",
          );
        if (!envelope) return "";
        const invalid = envelope.verification === "invalid_value";
        const data = envelope.data || {};
        const items = invalid ? [] : data.items || [];
        const content = items
          .map((timer) => {
            const time =
              timer.departure_datetime_local ||
              timer.target_datetime_local ||
              timer.start_datetime_local ||
              timer.departure_time_local ||
              timer.target_time_local ||
              timer.start_time_local ||
              timer.target_datetime ||
              timer.start_datetime;
            const days =
              timer.recurring_on &&
              Object.keys(timer.recurring_on).filter(
                (day) => timer.recurring_on[day] === true,
              );
            const recurrence = days?.length
              ? days
              : Array.isArray(timer.repetition_days)
                ? timer.repetition_days
                : [];
            const windowEnvelope = timer.preferred_charging_times;
            const windows = Array.isArray(windowEnvelope?.items)
              ? windowEnvelope.items
              : [];
            return (
              '<div class="status-row"><span>' +
              esc(time || this.tr("Time not reported")) +
              (recurrence.length
                ? "<small>" +
                  esc(this.tr("Reported recurrence")) +
                  ": " +
                  esc(
                    recurrence
                      .map((day) => {
                        const token = String(day);
                        const weekday = token.toLowerCase().replace(/s$/, "");
                        const label = [
                          "monday",
                          "tuesday",
                          "wednesday",
                          "thursday",
                          "friday",
                          "saturday",
                          "sunday",
                        ].includes(weekday)
                          ? weekday[0].toUpperCase() + weekday.slice(1)
                          : token;
                        return this.tr(label);
                      })
                      .join(", "),
                  ) +
                  "</small>"
                : "") +
              (typeof timer.climatisation === "boolean"
                ? "<small>" +
                  esc(this.tr("Climate on departure")) +
                  ": " +
                  esc(enabled(timer.climatisation)) +
                  "</small>"
                : "") +
              windows
                .map(
                  (window) =>
                    "<small>" +
                    esc(this.tr("Preferred charging window")) +
                    ": " +
                    esc(
                      window.start_time_local || this.tr("Time not reported"),
                    ) +
                    " – " +
                    esc(window.end_time_local || this.tr("Time not reported")) +
                    " · " +
                    esc(enabled(window.enabled)) +
                    "</small>",
                )
                .join("") +
              (windowEnvelope?.all_items_recognized === false
                ? "<small>" +
                  esc(
                    this.tr("Some schedule details could not be interpreted."),
                  ) +
                  "</small>"
                : "") +
              '</span><span class="status-value">' +
              esc(enabled(timer.enabled)) +
              "</span></div>"
            );
          })
          .join("");
        return (
          '<section class="status-card"><h2>' +
          esc(this.tr(label)) +
          '</h2><p class="muted">' +
          esc(
            this.observationLabel(
              { state: "reported", attributes: envelope },
              true,
            ) || this.tr("Reported schedule"),
          ) +
          " · " +
          esc(this.tr("Read-only vehicle schedule")) +
          "</p>" +
          (content ||
            "<p>" +
              esc(
                this.tr(
                  invalid ||
                    data.all_items_recognized === false ||
                    data.received_count > 0
                    ? "Schedules were returned but could not be interpreted."
                    : "No schedules reported in this response.",
                ),
              ) +
              "</p>") +
          (content && data.all_items_recognized === false
            ? '<p class="muted">' +
              esc(this.tr("Some schedule details could not be interpreted.")) +
              "</p>"
            : "") +
          "</section>"
        );
      })
      .join("");
  }
  dataActDetailsHTML() {
    // Presentation only: each field retains its own capture and validation.
    // Report slot numbers are not physical profile or timer identities.
    const state = this.reading("sensor.data_act_status");
    if (
      !state ||
      [
        "not_configured",
        "credentials_required",
        "authorization_required",
        "vehicle_access_denied",
        "subscription_unavailable",
      ].includes(state.state)
    )
      return "";
    const attrs = state.attributes || {};
    const renderValue = (sample, unit = "") => {
      if (
        sample?.status === "invalid_value" ||
        sample?.value == null ||
        !["string", "number", "boolean"].includes(typeof sample.value)
      )
        return this.tr("Unknown");
      if (typeof sample.value === "boolean")
        return this.tr(sample.value ? "Enabled" : "Disabled");
      return (
        (typeof sample.value === "number"
          ? this.formatMeasurement(sample.value)
          : sample.value.replace(/_/g, " ")) + unit
      );
    };
    const field = (label, sample, unit = "") => {
      const stamp = Date.parse(sample?.captured);
      return (
        '<div class="status-row"><span>' +
        esc(label) +
        "<small>" +
        esc(
          Number.isFinite(stamp)
            ? new Date(stamp).toLocaleString(this._hass?.language)
            : this.tr("Capture time unknown"),
        ) +
        '</small></span><span class="status-value">' +
        esc(renderValue(sample, unit)) +
        "</span></div>"
      );
    };
    let content = "";
    let heading = "";
    if (this.tab === "Charging") {
      heading = "Data Act charging observations";
      const fields = Object.entries(attrs.indexed_observations || {}).filter(
        ([key]) =>
          /^(profile_state_report\.profiles\.index_\d+\.|timers\.index_\d+\.)/.test(
            key,
          ),
      );
      content = fields
        .map(([key, sample]) => {
          const label = key
            .replace("profile_state_report.profiles.", "profile ")
            .replaceAll("preferred_charging_times.", "charging window ")
            .replaceAll("profile_options.", "options ")
            .replaceAll("timers.", "timer ")
            .replace(
              /index_(\d+)\./g,
              (_, id) => this.tr("Report slot") + " " + id + " · ",
            )
            .replaceAll(".", " ")
            .replaceAll("_", " ");
          const unit = /\.(minimum_soc|target_soc)$/.test(key) ? "%" : "";
          return field(label, sample, unit);
        })
        .join("");
    } else if (this.tab === "Trips & Consumption") {
      heading = "Data Act consumption bands";
      content = Object.entries(attrs.consumption_bands || {})
        .filter(([id]) => /^\d+$/.test(id))
        .map(([id, sample]) =>
          field(
            this.tr("Reported band") +
              " " +
              id +
              (sample?.value_type
                ? " · " +
                  String(sample.value_type).replace(
                    "CONSUMPTION_VALUE_TYPE_",
                    "",
                  )
                : ""),
            sample,
          ),
        )
        .join("");
    }
    if (!content) return "";
    return (
      '<section class="status-card"><details data-disclosure="data-act-details"><summary>' +
      esc(this.tr(heading)) +
      '</summary><p class="muted">' +
      esc(this.tr("Read-only Data Act observations")) +
      " · " +
      esc(
        this.tr(
          this.tab === "Charging"
            ? "Report slots are not profile or timer IDs."
            : "Consumption unit not reported.",
        ),
      ) +
      "</p>" +
      content +
      "</details></section>"
    );
  }
  locationHTML(rows = [], used = new Set()) {
    const row = this.row("device_tracker.position");
    if (!row) return "";
    const state = this.state(row);
    const coordinates = state?.attributes;
    const fields = this.ordered(rows, [
      "sensor.parked_in",
      "sensor.parking_address",
      "sensor.park_time",
      "sensor.position_last_updated",
    ]);
    for (const field of fields) used.add(field.entity_id);
    used.add(row.entity_id);
    const valid =
      available(state) &&
      typeof coordinates?.latitude === "number" &&
      Number.isFinite(coordinates.latitude) &&
      Math.abs(coordinates.latitude) <= 90 &&
      typeof coordinates.longitude === "number" &&
      Number.isFinite(coordinates.longitude) &&
      Math.abs(coordinates.longitude) <= 180;
    return (
      '<section class="status-card"><h2>' +
      esc(this.tr("Last reported parking position")) +
      "</h2>" +
      (this.observationLabel(state, true)
        ? '<p class="muted">' + esc(this.observationLabel(state, true)) + "</p>"
        : "") +
      fields.map((field) => this.domainRow(field)).join("") +
      (valid
        ? '<div id="parking-map"><p class="muted" role="status">' +
          esc(this.tr("Loading parking map…")) +
          '</p></div><button data-entity="' +
          esc(row.entity_id) +
          ('" data-details>' + esc(this.tr("Details")) + "</button>")
        : "<p>" + esc(this.tr("Parking position unavailable.")) + "</p>") +
      "</section>"
    );
  }
  async mountMap() {
    const host = this.shadowRoot.getElementById?.("parking-map");
    const row = this.row("device_tracker.position");
    if (!host || !row || this.tab !== "Location") return;
    const key = row.entity_id;
    const scope = this.scopeVersion;
    if (this.mapCard && this.mapKey === key) {
      this.mapCard.hass = this._hass;
      if (this.mapCard.parentNode !== host) host.replaceChildren(this.mapCard);
      return;
    }
    if (this.mapLoading) return;
    this.mapLoading = true;
    try {
      let helpers;
      try {
        if (
          typeof window.loadCardHelpers !== "function" &&
          !customElements.get("hui-map-card")
        ) {
          // Older HA frontends expose card helpers only when Lovelace loads.
          // Reuse the native router's existing Lovelace module loader without
          // navigating, creating a dashboard, or guessing bundle URLs.
          const resolver = this.closest("partial-panel-resolver");
          const routes = resolver?.routerOptions?.routes || {};
          const route = Object.values(routes).find(
            (candidate) =>
              candidate?.tag === "ha-panel-lovelace" &&
              typeof candidate.load === "function",
          );
          if (route) {
            let timeout;
            try {
              await Promise.race([
                route.load(),
                new Promise((resolve) => {
                  timeout = window.setTimeout(resolve, 5000);
                }),
              ]);
            } finally {
              window.clearTimeout(timeout);
            }
          }
        }
        helpers = await window.loadCardHelpers?.();
      } catch {
        // The native map may already be registered outside Lovelace.
      }
      if (
        this.scopeVersion !== scope ||
        this.tab !== "Location" ||
        this.row("device_tracker.position")?.entity_id !== key
      )
        return;
      const config = {
        type: "map",
        entities: [key],
        hours_to_show: 0,
        default_zoom: 15,
      };
      let card;
      try {
        card = helpers?.createCardElement?.(config);
        // Some HA frontends resolve a built-in card asynchronously.
        if (typeof card?.then === "function") card = await card;
      } catch {
        // Reuse the registered native card, if available.
      }
      if (card?.localName === "hui-error-card") card = undefined;
      if (
        (card?.localName === "hui-map-card" || (!card && helpers)) &&
        !customElements.get("hui-map-card")
      ) {
        // HA lazy-loads built-in cards. Assigning hass before the element is
        // upgraded can shadow its reactive property. Wait for the native class
        // and configure a fresh instance, with a bounded load timeout.
        let timeout;
        try {
          await Promise.race([
            customElements.whenDefined("hui-map-card"),
            new Promise((resolve) => {
              timeout = window.setTimeout(resolve, 5000);
            }),
          ]);
        } finally {
          window.clearTimeout(timeout);
        }
        card = undefined;
      }
      if (
        this.scopeVersion !== scope ||
        this.tab !== "Location" ||
        this.row("device_tracker.position")?.entity_id !== key
      )
        return;
      if (!card && customElements.get("hui-map-card")) {
        card = document.createElement("hui-map-card");
        card.setConfig(config);
      }
      if (!card) throw new Error("Native map unavailable");
      card.hass = this._hass;
      this.mapCard = card;
      this.mapKey = key;
      this.shadowRoot.getElementById?.("parking-map")?.replaceChildren(card);
    } catch {
      // Native more-info remains available; do not send coordinates to another provider.
      if (
        this.scopeVersion === scope &&
        this.tab === "Location" &&
        this.row("device_tracker.position")?.entity_id === key
      ) {
        const currentHost = this.shadowRoot.getElementById?.("parking-map");
        if (currentHost) {
          currentHost.textContent = this.tr(
            "Parking map unavailable. Use a Home Assistant map card.",
          );
        }
      }
    } finally {
      this.mapLoading = false;
      if (
        this.scopeVersion !== scope &&
        this.tab === "Location" &&
        this.current()
      )
        void this.mountMap();
    }
  }
  formatMeasurement(value) {
    return value.toLocaleString(this._hass?.language, {
      maximumFractionDigits: 3,
    });
  }
  tripUnits() {
    // Presentation preference only. No vehicle identifiers or records stored.
    const user = this._hass?.user?.id || "";
    const imperial = this._hass?.config?.unit_system?.length === "mi";
    const defaults = {
      fuel: imperial ? "mpg US" : "L/100 km",
      electric: imperial ? "mi/kWh" : "kWh/100 km",
    };
    if (this.tripPreference?.user !== user) {
      let saved;
      try {
        if (user)
          saved = JSON.parse(
            window.localStorage?.getItem("audiconnect.tripUnits." + user) ||
              "null",
          );
      } catch {
        // Browser storage is optional.
      }
      this.tripPreference = { user };
      for (const [kind, units] of Object.entries(TRIP_UNITS))
        if (units.includes(saved?.[kind]))
          this.tripPreference[kind] = saved[kind];
    }
    return { ...defaults, ...this.tripPreference };
  }
  setTripUnit(kind, unit) {
    if (!TRIP_UNITS[kind]?.includes(unit)) return;
    this.tripUnits();
    this.tripPreference[kind] = unit;
    try {
      if (this.tripPreference.user)
        window.localStorage?.setItem(
          "audiconnect.tripUnits." + this.tripPreference.user,
          JSON.stringify({
            fuel: this.tripPreference.fuel,
            electric: this.tripPreference.electric,
          }),
        );
    } catch {
      // Retain the in-memory preference when storage is disabled.
    }
    this.render();
  }
  tripUnitSelector() {
    const selected = this.tripUnits();
    return (
      '<div class="trip-unit-selector service-form">' +
      Object.entries(TRIP_UNITS)
        .map(
          ([kind, units]) =>
            "<label>" +
            esc(
              this.tr(
                kind === "fuel" ? "Fuel efficiency" : "Electric efficiency",
              ),
            ) +
            '<select data-trip-unit="' +
            kind +
            '">' +
            units
              .map(
                (unit) =>
                  '<option value="' +
                  esc(unit) +
                  '"' +
                  (selected[kind] === unit ? " selected" : "") +
                  ">" +
                  esc(unit) +
                  "</option>",
              )
              .join("") +
            "</select></label>",
        )
        .join("") +
      "</div>"
    );
  }
  tripValue(value, unit) {
    if (!nonnegative(value)) return "—";
    const { fuel, electric } = this.tripUnits();
    if (unit === "L/100 km" || unit === "kWh/100 km") {
      const selected = unit === "L/100 km" ? fuel : electric;
      if (selected !== unit) {
        if (value === 0)
          return this.tr(
            unit === "L/100 km"
              ? "No fuel consumed"
              : "No electricity consumed",
          );
        value = 100 / value;
        if (GALLON_LITERS[selected])
          value *= GALLON_LITERS[selected] / KM_PER_MILE;
        if (selected === "mi/kWh") value /= KM_PER_MILE;
        unit = selected;
      }
    } else if (unit === "L" && GALLON_LITERS[fuel]) {
      value /= GALLON_LITERS[fuel];
      unit = fuel === "mpg US" ? "gal US" : "gal UK";
    }
    return Number.isFinite(value)
      ? this.formatMeasurement(value) + " " + unit
      : "—";
  }
  tripEntityValue(row, state) {
    const unit = state?.attributes?.unit_of_measurement;
    return available(state) &&
      /^(sensor\.(last_trip|shortterm_trip|longterm_trip)_)/.test(row.key) &&
      ["L/100 km", "kWh/100 km", "L", "kWh", "km", "min", "km/h"].includes(
        unit,
      ) &&
      !state.attributes?.state_is_optimistic
      ? this.tripValue(Number(state.state), unit)
      : this.display(state);
  }
  lastTrip(rows, used) {
    const row = rows.find((item) => item.key === "sensor.last_trip");
    const metrics = [
      ["distance", "Distance"],
      ["duration", "Duration"],
      ["average_speed", "Average speed"],
      ["zero_emission_distance", "Zero-emission distance"],
      ["electric_consumption", "Electric"],
      ["average_electric_consumption", "Electric efficiency"],
      ["fuel_consumption", "Fuel"],
      ["average_fuel_consumption", "Fuel efficiency"],
    ];
    const renderMetric = ([key, label]) => {
      const item = rows.find((r) => r.key === "sensor.last_trip_" + key);
      if (!item) return "";
      used.add(item.entity_id);
      return (
        "<div><small>" +
        esc(this.tr(label)) +
        "</small><strong>" +
        this.detailButton(
          item,
          esc(this.tripEntityValue(item, this.state(item))),
          "entity-value",
        ) +
        "</strong></div>"
      );
    };
    if (row) used.add(row.entity_id);
    const state = row && this.state(row);
    const stamp = available(state) ? Date.parse(state.state) : NaN;
    const header = Number.isFinite(stamp)
      ? this.detailButton(
          row,
          esc(new Date(stamp).toLocaleString(this._hass?.language)),
          "entity-value",
        )
      : "";
    const journey = metrics.slice(0, 4).map(renderMetric).join("");
    const energy = metrics.slice(4).map(renderMetric).join("");
    if (!row && !journey && !energy) return "";
    return (
      '<section class="status-card last-trip"><h2>' +
      esc(this.tr("Last trip")) +
      "</h2>" +
      header +
      (journey ? '<div class="trip-summary">' + journey + "</div>" : "") +
      (energy
        ? '<div class="trip-summary trip-energy">' + energy + "</div>"
        : "") +
      (!header && !journey && !energy ? esc(this.tr("Unavailable")) : "") +
      "</section>"
    );
  }
  tripRows(trips) {
    const measure = (value, unit) => esc(this.tripValue(value, unit));
    const consumption = (trip, totalKey, averageKey, totalUnit, rateUnit) => {
      const total = trip[totalKey];
      const average = nonnegative(trip[averageKey])
        ? trip[averageKey]
        : nonnegative(total) && nonnegative(trip.mileage) && trip.mileage > 0
          ? (total / trip.mileage) * 100
          : null;
      const rate = measure(average, rateUnit);
      return (
        measure(total, totalUnit) +
        (rate !== "—" ? "<small>" + rate + "</small>" : "")
      );
    };
    return trips
      .map((trip) => {
        const stamp = new Date(trip.timestamp);
        const date = Number.isFinite(stamp.getTime())
          ? esc(stamp.toLocaleDateString(this._hass?.language)) +
            "<small>" +
            esc(
              stamp.toLocaleTimeString(this._hass?.language, {
                hour: "2-digit",
                minute: "2-digit",
              }),
            ) +
            (trip.traveltime == null
              ? ""
              : " · " + measure(trip.traveltime, "min")) +
            "</small>"
          : "—";
        const details = [
          ["Average speed", trip.averageSpeed, "km/h"],
          ["Start odometer", trip.startMileage, "km"],
          ["End odometer", trip.overallMileage, "km"],
          ["Zero-emission distance", trip.zeroEmissionDistance, "km"],
        ]
          .filter(([, value]) => nonnegative(value))
          .map(
            ([label, value, unit]) =>
              "<small>" +
              esc(this.tr(label)) +
              ": " +
              measure(value, unit) +
              "</small>",
          )
          .join("");
        return (
          "<tr><td>" +
          (details
            ? '<details data-disclosure="trip-' +
              esc(
                [trip.timestamp, trip.startMileage, trip.overallMileage].join(
                  ":",
                ),
              ) +
              '"><summary>' +
              date +
              "</summary>" +
              details +
              "</details>"
            : date) +
          "</td><td>" +
          measure(trip.mileage, "km") +
          "</td><td>" +
          consumption(
            trip,
            "totalElectricConsumption",
            "averageElectricEngineConsumption",
            "kWh",
            "kWh/100 km",
          ) +
          "</td><td>" +
          consumption(
            trip,
            "totalFuelConsumption",
            "averageFuelConsumption",
            "L",
            "L/100 km",
          ) +
          "</td></tr>"
        );
      })
      .join("");
  }
  tripPages(data, top = false) {
    const limit = data.limit || this.tripLimit;
    const offset = data.offset || 0;
    const pages = Math.ceil(data.total / limit);
    const page = data.total ? Math.floor(offset / limit) + 1 : 0;
    const disabled = this.archiveLoading ? " disabled" : "";
    const button = (label, target, blocked) =>
      '<button data-page data-trips="' +
      target +
      '"' +
      (blocked || this.archiveLoading ? " disabled" : "") +
      ">" +
      esc(this.tr(label)) +
      "</button>";
    return (
      '<div class="trip-pages"><small>' +
      esc(
        data.total
          ? offset +
              1 +
              "–" +
              Math.min(offset + limit, data.total) +
              " / " +
              data.total
          : "0 / 0",
      ) +
      " · " +
      esc(this.tr("Page")) +
      " " +
      page +
      "/" +
      pages +
      '</small><div class="actions">' +
      button("First", 0, offset === 0) +
      button("Previous", Math.max(0, offset - limit), offset === 0) +
      button("Next", offset + limit, offset + limit >= data.total) +
      button(
        "Last",
        Math.max(0, (pages - 1) * limit),
        offset + limit >= data.total,
      ) +
      "</div>" +
      (top
        ? "<label>" +
          esc(this.tr("Rows per page")) +
          ' <select data-trip-limit aria-label="' +
          esc(this.tr("Rows per page")) +
          '"' +
          disabled +
          ">" +
          [25, 50, 100]
            .map(
              (size) =>
                '<option value="' +
                size +
                '"' +
                (size === this.tripLimit ? " selected" : "") +
                ">" +
                size +
                "</option>",
            )
            .join("") +
          "</select></label>"
        : "") +
      "</div>"
    );
  }
  archiveTotals(data) {
    if (!data.metrics || !data.total) return "";
    const rows = [
      ["mileage", "Distance", "km"],
      ["traveltime", "Duration", "min"],
      ["totalElectricConsumption", "Electric", "kWh"],
      ["totalFuelConsumption", "Fuel", "L"],
    ];
    const averages = [
      ["totalElectricConsumption", "Electric efficiency", "kWh/100 km"],
      ["totalFuelConsumption", "Fuel efficiency", "L/100 km"],
    ];
    const format = (value) =>
      Number(value).toLocaleString(this._hass?.language, {
        maximumFractionDigits: 2,
      });
    return (
      "<section><h2>" +
      esc(this.tr("Observed period totals")) +
      '</h2><div class="trip-summary">' +
      rows
        .map(([key, label, unit]) => {
          const metric = data.metrics[key];
          if (!metric || metric.sum == null) return "";
          return (
            "<div><small>" +
            esc(this.tr(label)) +
            "</small><strong>" +
            esc(this.tripValue(metric.sum, unit)) +
            "</strong><small>" +
            esc(
              metric.reported_count +
                " / " +
                data.total +
                " " +
                this.tr("reported"),
            ) +
            "</small></div>"
          );
        })
        .join("") +
      averages
        .map(([key, label, unit]) => {
          const rate = data.efficiency?.[key];
          if (rate?.per_100_km == null) return "";
          return (
            "<div><small>" +
            esc(this.tr(label)) +
            "</small><strong>" +
            esc(this.tripValue(rate.per_100_km, unit)) +
            "</strong><small>" +
            esc(
              rate.reported_count +
                " / " +
                data.total +
                " " +
                this.tr("reported") +
                " · " +
                format(rate.distance_km) +
                " km",
            ) +
            "</small></div>"
          );
        })
        .join("") +
      "</div></section>"
    );
  }
  archiveHTML() {
    const row = this.row("sensor.trip_history");
    if (!row) return "";
    const data = this.archive;
    const disabled = this.archiveLoading ? " disabled" : "";
    let html =
      "<section><h2>" +
      esc(this.tr("Trip history")) +
      '</h2><div class="trip-filter"><div class="actions">' +
      [7, 30, 90]
        .map(
          (days) =>
            '<button data-trip-days="' +
            days +
            '"' +
            disabled +
            ">" +
            esc(this.tr("Last " + days + " days")) +
            "</button>",
        )
        .join("") +
      "<button data-trip-clear" +
      disabled +
      ">" +
      esc(this.tr("All trips")) +
      '</button></div><details data-disclosure="trip-custom-period"><summary>' +
      esc(this.tr("Custom period")) +
      '</summary><div class="service-form">' +
      [
        ["start_date", "From date (UTC)"],
        ["end_date", "Before date (UTC)"],
      ]
        .map(
          ([key, label]) =>
            "<label>" +
            esc(this.tr(label)) +
            '<input type="date" data-trip-date="' +
            key +
            '" value="' +
            esc(this.tripPeriod[key] || "") +
            '"' +
            disabled +
            "></label>",
        )
        .join("") +
      '</div><div class="actions">' +
      '<button data-trips="0"' +
      disabled +
      ">" +
      esc(this.tr("Apply period")) +
      '</button></div></details><div class="actions">' +
      "<button data-export" +
      disabled +
      ">" +
      esc(this.tr("Export JSON")) +
      "</button>" +
      '<button data-export="csv"' +
      disabled +
      ">" +
      esc(this.tr("Export CSV")) +
      "</button></div></div>";
    if (data) {
      html +=
        "<p>" +
        esc(data.total) +
        " " +
        esc(this.tr("archived records")) +
        "</p>" +
        (data.start_date || data.end_date
          ? '<p class="muted">' +
            esc(this.tr("Applied period (UTC)")) +
            ": " +
            esc(data.start_date || "—") +
            " / " +
            esc(data.end_date || "—") +
            "</p>"
          : "") +
        this.archiveTotals(data) +
        '<div class="trip-scroll" tabindex="0" aria-label="' +
        esc(this.tr("Observed trip archive")) +
        '"><table><thead><tr>' +
        ["Date", "Distance", "Electric", "Fuel"]
          .map((label) => '<th scope="col">' + esc(this.tr(label)) + "</th>")
          .join("") +
        "</tr></thead><tbody>" +
        (data.trips?.length
          ? this.tripRows(data.trips)
          : '<tr><td colspan="4">' +
            esc(this.tr("No trips in this period")) +
            "</td></tr>") +
        "</tbody></table></div>" +
        this.tripPages(data, true);
    }
    return html + "</section>";
  }
  render() {
    if (!this.shadowRoot) return;
    const vehicle = this.current();
    const all = vehicle?.entities || [];
    const model = this.row("sensor.model");
    const modelState = model && this.state(model);
    const attrs = modelState?.attributes || {};
    const image = available(modelState)
      ? imageURL(attrs.vehicle_image_url)
      : "";
    const freshness = this.row("sensor.vehicle_data_freshness");
    const age = this.row("sensor.vehicle_data_age");
    if (
      vehicle &&
      !["Overview", "Vehicle & Documents", "Settings"].includes(this.tab) &&
      !this.hasTab(this.tab)
    )
      this.tab = "Overview";
    const rows =
      this.tab === "Overview"
        ? all.filter((r) => OVERVIEW.includes(r.key) || QUICK.includes(r.key))
        : all.filter((r) => GROUPS[this.tab]?.test(r.key));
    const nav = TABS.filter((tab) => tab !== "Settings" && this.hasTab(tab))
      .map(
        (tab) =>
          '<button data-tab="' +
          esc(tab) +
          '" aria-pressed="' +
          (tab === this.tab) +
          '">' +
          esc(this.tr(TAB_LABEL[tab] || tab)) +
          "</button>",
      )
      .join("");
    const selector =
      '<select id="vehicle-select" aria-label="' +
      esc(this.tr("Vehicle")) +
      '">' +
      this.vehicles
        .map(
          (v) =>
            '<option value="' +
            esc(v.device_id) +
            '" ' +
            (v.device_id === this.selected ? "selected" : "") +
            ">" +
            esc(v.name) +
            "</option>",
        )
        .join("") +
      "</select>";
    let body = "";
    if (vehicle) {
      const lockState = this.reading("lock.lock");
      const moving = this.reading("binary_sensor.is_moving");
      const lockLabel = available(lockState) ? this.display(lockState) : "";
      const movingLabel =
        available(moving) &&
        moving.attributes?.vehicle_freshness === "fresh" &&
        moving.state === "off"
          ? this.tr("Parked")
          : "";
      const status = [movingLabel, lockLabel].filter(Boolean).join(" · ");
      body =
        '<section class="hero"><div class="hero-head"><div><h1>' +
        this.detailButton(
          model,
          esc(
            available(modelState) ? this.modelLabel(modelState) : vehicle.name,
          ),
          "entity-value",
        ) +
        "</h1><p>" +
        esc(
          [attrs.model_year, attrs.vehicle_type && title(attrs.vehicle_type)]
            .filter(Boolean)
            .join(" · "),
        ) +
        '</p><p class="muted">' +
        esc(this.identityLabel(modelState)) +
        "</p>" +
        (status
          ? '<p class="hero-status">' +
            esc(status) +
            (lockLabel && this.observationLabel(lockState)
              ? " · " + esc(this.observationLabel(lockState))
              : "") +
            "</p>"
          : "") +
        "</div>" +
        selector +
        "</div>" +
        (this.tab === "Overview" && image
          ? '<div class="vehicle-picture"><img referrerpolicy="no-referrer" alt="' +
            esc(this.tr("Manufacturer vehicle image")) +
            '" src="' +
            esc(image) +
            '"></div>'
          : "") +
        '<div class="hero-footer"><span>' +
        esc(this.tr("Newest vehicle measurement")) +
        " · " +
        esc(
          freshness
            ? this.display(this.state(freshness))
            : this.tr("Freshness unknown"),
        ) +
        (age && available(this.state(age))
          ? " · " + esc(this.display(this.state(age)))
          : "") +
        ('</span><button data-refresh aria-label="' +
          esc(this.tr("Refresh view")) +
          '" title="' +
          esc(this.tr("Refresh view")) +
          '" ') +
        (this.loading ? "disabled" : "") +
        '><ha-icon icon="mdi:refresh"></ha-icon></button></div></section>' +
        ('<nav aria-label="' + esc(this.tr("Vehicle functions")) + '">') +
        nav +
        "</nav>";
      const used = new Set();
      if (this.tab === "Engineering") {
        body +=
          '<section id="engineering-workspace" aria-label="' +
          esc(this.tr("Engineering")) +
          '"></section>';
      } else if (this.tab === "Overview") {
        body +=
          '<div class="overview-layout"><div>' +
          this.energyCards() +
          this.homeActions() +
          this.refreshPanel() +
          "</div><div>" +
          this.statusRows() +
          "</div></div>";
        used.clear();
        for (const row of rows)
          if (
            [
              "sensor.state_of_charge",
              "sensor.tank_level",
              "sensor.range",
              "sensor.door_status",
              "sensor.window_status",
              "sensor.charging_state",
              "sensor.climatisation_state",
              "sensor.parked_in",
              "sensor.mileage",
              "sensor.service_overview",
              "sensor.vehicle_data_freshness",
              "sensor.vehicle_data_age",
              "binary_sensor.integration_problem",
              "button.v3_refresh_cloud",
              "button.refresh_vehicle_data",
              "button.wake_vehicle_modern",
            ].includes(row.key)
          )
            used.add(row.entity_id);
      } else {
        if (this.tab === "Charging") {
          body += this.chargingPanel(rows, used);
          for (const row of rows)
            if (
              [
                "sensor.state_of_charge",
                "sensor.charging_state",
                "binary_sensor.plug_state",
                "sensor.charging_power",
                "sensor.remaining_charging_time",
                "sensor.charging_complete_time",
                "switch.charging",
                "button.start_charging_modern",
                "button.stop_charging_modern",
              ].includes(row.key)
            )
              used.add(row.entity_id);
        }
        if (this.tab === "Climate" && this.row("climate.climatisation")) {
          const climate = this.row("climate.climatisation");
          body += this.climatePanel(climate, rows, used);
          used.add(climate.entity_id);
          const alias = this.row("switch.climate_quick_control");
          if (alias) used.add(alias.entity_id);
        }
        const access =
          this.tab === "Access & Security" ? this.accessStatus(rows) : null;
        if (access) for (const id of access.used) used.add(id);
        if (this.tab === "Location" && this.row("device_tracker.position"))
          body += this.locationHTML(rows, used);
        if (this.tab === "Service & Health") {
          const dealer = this.row("sensor.local_dealer");
          if (dealer) used.add(dealer.entity_id);
        }
        if (this.tab === "Vehicle & Documents")
          body +=
            this.identityDetails(modelState, used) + this.publicReferenceHTML();
        if (this.tab === "Trips & Consumption") {
          const history = this.row("sensor.trip_history");
          if (history) used.add(history.entity_id);
          body += this.tripUnitSelector();
          body += this.lastTrip(rows, used);
        } else body += this.journeyGroups(rows, used);
        if (access) body += access.html;
        const controls = rows.filter(
          (row) =>
            !used.has(row.entity_id) &&
            /^(button|switch|lock|climate|number|select)\./.test(row.key),
        );
        const settings = controls.filter(
          (row) =>
            /^(number|select)\./.test(row.key) ||
            /^switch\.climatisation_/.test(row.key),
        );
        body += this.domainRows(
          "Actions",
          controls.filter((row) => !settings.includes(row)),
          true,
        );
        body += this.domainRows("Settings", settings, true);
        for (const row of controls) used.add(row.entity_id);
      }
      if (this.tab === "Trips & Consumption") body += this.archiveHTML();
      if (this.tab === "Charging" || this.tab === "Climate")
        body += this.timersHTML();
      if (this.tab === "Charging" || this.tab === "Trips & Consumption")
        body += this.dataActDetailsHTML();
      if (this.tab === "Service & Health")
        body +=
          this.healthHTML() + this.serviceHTML() + this.officialDocuments(true);
      if (this.tab === "Vehicle & Documents") body += this.ownershipHTML();
      const remaining = rows.filter((row) => !used.has(row.entity_id));
      let additional = "";
      if (remaining.length) {
        const expanded = this.expanded.has(this.tab);
        const tripDetails =
          expanded && this.tab === "Trips & Consumption"
            ? this.journeyGroups(remaining, used)
            : "";
        const otherDetails = remaining.filter(
          (row) => !used.has(row.entity_id),
        );
        additional =
          '<section><button class="disclosure" data-expand aria-expanded="' +
          expanded +
          '">' +
          esc(this.tr(expanded ? "Hide details" : "More details")) +
          "</button>" +
          (expanded
            ? tripDetails +
              this.domainRows("Additional information", otherDetails, true)
            : "") +
          "</section>";
      }
      if (this.tab === "Vehicle & Documents")
        body +=
          this.officialDocuments() +
          this.featureCoverageHTML() +
          this.otherVehicleEntities(all);
      if (this.tab === "Settings") {
        const shortcuts = [
          ["Charging", "Charging"],
          ["Climate", "Climate"],
          ["Access & Security", "Access"],
          ["Service & Health", "Service"],
        ].filter(([tab]) => this.hasTab(tab));
        body +=
          '<section class="status-card"><h2>' +
          esc(this.tr("Vehicle preferences")) +
          '</h2><div class="actions">' +
          shortcuts
            .map(
              ([tab, label]) =>
                '<button data-tab="' +
                esc(tab) +
                '">' +
                esc(this.tr(label)) +
                "</button>",
            )
            .join("") +
          "</div></section>";
        body += this.refreshPanel();
        body +=
          "<section><h2>" +
          esc(this.tr("Configuration")) +
          "</h2>" +
          (this._hass?.user?.is_admin
            ? "<p>" +
              esc(
                this.tr(
                  "Manage your account, vehicle preferences, service details and connected data sources.",
                ),
              ) +
              '</p><div class="actions"><a href="' +
              esc(this.configurationURL()) +
              ('">' +
                esc(this.tr("Manage account & preferences")) +
                '</a><a href="/config/devices/device/') +
              esc(vehicle.device_id) +
              ('">' + esc(this.tr("Vehicle device & entities")) + "</a></div>")
            : "<p>" +
              esc(
                this.tr(
                  "Account configuration requires a Home Assistant administrator. You can manage permitted vehicle controls on the function tabs.",
                ),
              ) +
              "</p>") +
          "</section>";
      }
      body += additional;
    } else
      body =
        "<section><h2>" +
        esc(
          this.tr(
            this._hass?.connected === false
              ? "Connection lost"
              : this.loading
                ? "Loading vehicles…"
                : "No accessible Audi vehicles",
          ),
        ) +
        ("</h2><p>" +
          esc(
            this.tr(
              "Check that your Audi account is connected and that you have access to a vehicle.",
            ),
          ) +
          "</p></section>");
    const html =
      '<main><header><button class="ha-menu-button" data-ha-menu aria-label="' +
      esc(this.tr("Home Assistant menu")) +
      '" title="' +
      esc(this.tr("Home Assistant menu")) +
      '"><ha-icon icon="mdi:chevron-left"></ha-icon></button><div class="header-title"><strong>Audi Connect</strong><div class="muted">' +
      esc(this.tr("My garage")) +
      "</div></div>" +
      (vehicle
        ? '<button class="settings-button" data-tab="Settings" aria-label="' +
          esc(this.tr("Settings")) +
          '" title="' +
          esc(this.tr("Settings")) +
          '"><ha-icon icon="mdi:cog-outline"></ha-icon></button>'
        : "<button data-refresh " +
          (this.loading ? "disabled" : "") +
          (">" + esc(this.tr("Refresh view")) + "</button>")) +
      "</header>" +
      (this.message
        ? '<p class="message" role="status">' +
          esc(this.tr(this.message)) +
          "</p>"
        : "") +
      body +
      "</main>";
    this.updateView(html);
  }
  updateParkingView(html) {
    // The parking card owns its native map. Updating adjacent labels must not
    // disconnect it (or reset its viewport) while the same tracker is visible.
    const host = this.shadowRoot.getElementById?.("parking-map");
    if (
      this.tab !== "Location" ||
      !host ||
      !this.mapCard ||
      this.mapCard.parentNode !== host ||
      this.mapKey !== this.row("device_tracker.position")?.entity_id
    )
      return false;
    const template = host.ownerDocument.createElement("template");
    template.innerHTML = html;
    const nextHost = template.content.querySelector("#parking-map");
    const section = host.parentElement;
    const nextSection = nextHost?.parentElement;
    const main = section?.parentElement;
    const nextMain = nextSection?.parentElement;
    // The Location markup has main > section > parking-map. On a structural
    // change, fall back to the ordinary full render and scoped native mount.
    if (
      !nextHost ||
      section?.tagName !== "SECTION" ||
      nextSection?.tagName !== "SECTION" ||
      main?.tagName !== "MAIN" ||
      nextMain?.tagName !== "MAIN"
    )
      return false;
    const replaceSiblings = (current, next) => {
      const siblings = [...next.parentNode.childNodes];
      const index = siblings.indexOf(next);
      while (current.previousSibling) current.previousSibling.remove();
      while (current.nextSibling) current.nextSibling.remove();
      current.before(...siblings.slice(0, index));
      current.after(...siblings.slice(index + 1));
    };
    replaceSiblings(section, nextSection);
    replaceSiblings(host, nextHost);
    return true;
  }
  updateView(html) {
    // Avoid replacing unchanged markup and preserve focus through actual state updates.
    const root = this.shadowRoot;
    if (html !== this._renderedHTML) {
      const active = root.activeElement;
      const key =
        active && this.current()
          ? [active.tagName, active.id, JSON.stringify(active.dataset)]
          : null;
      const selection =
        active?.selectionStart == null
          ? null
          : [active.selectionStart, active.selectionEnd];
      const navScroll = root.querySelector?.("nav")?.scrollLeft || 0;
      const context = this.current() ? this.selected + ":" + this.tab : "";
      const disclosures = new Map(
        this._disclosureContext === context
          ? [
              ...(root.querySelectorAll?.("details[data-disclosure]") || []),
            ].map((detail) => [detail.dataset.disclosure, detail.open])
          : [],
      );
      const tripScroll =
        this._disclosureContext === context &&
        this._renderedTripArchive === this.archive
          ? root.querySelector?.(".trip-scroll")?.scrollTop || 0
          : 0;
      this._disclosureContext = context;
      this._renderedTripArchive = this.archive;
      if (!this.updateParkingView(html))
        renderPanelContent(this, html, this._panel?.config?.presentation_url);
      const tripList = root.querySelector?.(".trip-scroll");
      if (tripList) tripList.scrollTop = tripScroll;
      for (const detail of root.querySelectorAll?.(
        "details[data-disclosure]",
      ) || [])
        if (disclosures.has(detail.dataset.disclosure))
          detail.open = disclosures.get(detail.dataset.disclosure);
      this._renderedHTML = html;
      const nav = root.querySelector?.("nav");
      if (nav) nav.scrollLeft = navScroll;
      if (key) {
        const next = [
          ...(root.querySelectorAll?.("button,input,select,a") || []),
        ].find(
          (el) =>
            el.tagName === key[0] &&
            el.id === key[1] &&
            JSON.stringify(el.dataset) === key[2] &&
            !el.disabled,
        );
        if (next && (key[1] || key[2] !== "{}")) {
          next.focus({ preventScroll: true });
          if (selection && next.setSelectionRange) {
            try {
              next.setSelectionRange(...selection);
            } catch {
              /* unsupported input type */
            }
          }
        }
      }
    }
    if (this.tab === "Location") void this.mountMap();
    void this.mountEngineering();
  }
}
customElements.define("audiconnect-vehicle-panel", AudiVehiclePanel);
