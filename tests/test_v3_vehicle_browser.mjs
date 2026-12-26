import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import { createServer } from "node:http";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import test from "node:test";

const panelScript = pathToFileURL(
  path.resolve("custom_components/audiconnect/v3/frontend/vehicle.js"),
).href;

function browserJourney() {
  const panel = document.querySelector("audiconnect-vehicle-panel");
  const calls = [];
  const assert = (value, msg) => {
    if (!value) throw new Error(msg);
  };
  const tick = async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  };
  const read = (state, attributes = {}) => ({ state, attributes });
  const rows = [
    ["sensor.model", "sensor.model", "Model"],
    ["sensor.state_of_charge", "sensor.battery", "Battery"],
    ["sensor.tank_level", "sensor.fuel", "Fuel"],
    ["sensor.charging_state", "sensor.charge_state", "Charging state"],
    ["number.target_state_of_charge", "number.target", "Charge limit", true],
    ["climate.climatisation", "climate.cabin", "Cabin", true],
    ["lock.lock", "lock.car", "Lock", true],
    ["device_tracker.position", "device_tracker.car", "Parking position"],
    ["sensor.trip_history", "sensor.archive", "Trips"],
    ["sensor.last_trip", "sensor.last_trip", "Last trip"],
    ["sensor.last_trip_distance", "sensor.last_distance", "Last trip distance"],
    ["sensor.last_trip_duration", "sensor.last_duration", "Last trip duration"],
    [
      "sensor.last_trip_average_speed",
      "sensor.last_speed",
      "Last trip average speed",
    ],
    ["sensor.last_trip_fuel_consumption", "sensor.last_fuel", "Last trip fuel"],
    [
      "sensor.last_trip_average_fuel_consumption",
      "sensor.last_rate",
      "Last trip fuel efficiency",
    ],
    ["sensor.service_overview", "sensor.service", "Service"],
    ["sensor.local_dealer", "sensor.dealer", "Dealer"],
    ["sensor.vehicle_data_freshness", "sensor.freshness", "Freshness"],
    ["sensor.discovery_coverage", "sensor.coverage", "Discovery coverage"],
    ["sensor.custom_attribute", "sensor.local_voltage", "Local voltage"],
    [
      "binary_sensor.custom_attribute",
      "binary_sensor.local_flag",
      "Local flag",
    ],
  ].map(([key, entity_id, name, control = false]) => ({
    key,
    entity_id,
    name,
    control,
  }));
  const fixture = {
    device_id: "test-car",
    name: "Audi test vehicle",
    configuration_entry: "test-account",
    engineering_context: { entry_id: "test-account", vin: "TEST-PHEV" },
    entities: rows,
  };
  const restricted = {
    device_id: "test-car",
    name: "Audi test vehicle",
    entities: [rows[0], { ...rows[6], control: false }],
  };
  const ice = {
    device_id: "ice-car",
    name: "Other market ICE",
    configuration_entry: "other-account",
    entities: [
      { ...rows[0], entity_id: "sensor.ice_model" },
      { ...rows[2], entity_id: "sensor.ice_fuel" },
    ],
  };
  const bev = {
    device_id: "bev-car",
    name: "Other market BEV",
    configuration_entry: "other-account",
    engineering_context: { entry_id: "other-account", vin: "TEST-BEV" },
    entities: [
      { ...rows[0], entity_id: "sensor.bev_model" },
      { ...rows[1], entity_id: "sensor.bev_battery" },
      { ...rows[3], entity_id: "sensor.bev_charge" },
    ],
  };
  let isAdmin = true;
  let mapConfig;
  let mapMounts = 0;
  customElements.define(
    "test-audi-map",
    class extends HTMLElement {
      connectedCallback() {
        mapMounts++;
      }
    },
  );
  window.loadCardHelpers = async () => ({
    createCardElement: (config) => {
      mapConfig = config;
      return document.createElement("test-audi-map");
    },
  });
  const hass = {
    language: "en",
    user: { id: "admin", is_admin: true },
    states: {
      "sensor.ice_model": read("A4 test model", { vehicle_type: "ice" }),
      "sensor.ice_fuel": read("55", { unit_of_measurement: "%" }),
      "sensor.bev_model": read("Q4 test model", { vehicle_type: "bev" }),
      "sensor.bev_battery": read("62", { unit_of_measurement: "%" }),
      "sensor.bev_charge": read("ready"),
      "sensor.model": read("Audi Q8 SUV TFSI e 55 TFSI e quattro tiptronic", {
        model_year: 2025,
        presentation_source: "manufacturer",
        identity_restored: true,
        vehicle_type: "phev",
      }),
      "sensor.battery": read("78", {
        unit_of_measurement: "%",
        vehicle_freshness: "fresh",
      }),
      "sensor.fuel": read("64", {
        unit_of_measurement: "%",
        vehicle_freshness: "fresh",
      }),
      "sensor.charge_state": read("ready", { vehicle_freshness: "fresh" }),
      "number.target": read("80", {
        min: 50,
        max: 100,
        step: 5,
        unit_of_measurement: "%",
      }),
      "climate.cabin": read("off", {
        supported_features: 1,
        start_enabled: true,
        stop_enabled: true,
        temperature: 21,
        min_temp: 15,
        max_temp: 30,
      }),
      "lock.car": read("locked", {
        lock_enabled: false,
        unlock_enabled: true,
        state_source: "last_known_vehicle",
      }),
      "device_tracker.car": read("not_home", {
        latitude: 50,
        longitude: 4,
        vehicle_freshness: "stale_last_known",
      }),
      "sensor.archive": read("1"),
      "sensor.last_trip": read("2026-11-30T16:14:00Z"),
      "sensor.last_distance": read("49", { unit_of_measurement: "km" }),
      "sensor.last_duration": read("48", { unit_of_measurement: "min" }),
      "sensor.last_speed": read("61", { unit_of_measurement: "km/h" }),
      "sensor.last_fuel": read("0", { unit_of_measurement: "L" }),
      "sensor.last_rate": read("0", { unit_of_measurement: "L/100 km" }),
      "sensor.service": read("scheduled"),
      "sensor.dealer": read("Audi", {
        configured: true,
        dealer_city: "Test city",
      }),
      "sensor.freshness": read("fresh"),
      "sensor.coverage": read("60", {
        feature_coverage: {
          attributes: {
            stateOfCharge: { capability: "charging", status: "verified" },
            batteryHealth: { capability: "charging", status: "not_tested" },
          },
          read_operations: {
            "ownersmanual.session.entry": {
              result: "not_tested",
              http_status: null,
            },
          },
        },
        jobs: {
          batterySupport: {
            status: "inconclusive",
            schema_inventory: "error_only",
          },
        },
        controls: [
          {
            capability: "charging",
            action: "stop",
            dispatch_ready: false,
            dispatch_reason: "No eligible route",
            physical: "not_tested",
          },
        ],
      }),
      "sensor.local_voltage": read("12.6", { unit_of_measurement: "V" }),
      "binary_sensor.local_flag": read("unknown"),
    },
    callWS: async (msg) => {
      calls.push(msg);
      if (msg.type === "audiconnect/vehicle/list")
        return { vehicles: isAdmin ? [fixture, ice, bev] : [restricted] };
      if (msg.type === "audiconnect/v3/list")
        return {
          integrations: [
            {
              entry_id: "test-account",
              vehicles: [{ vin: "TEST-PHEV", name: "Pilot" }],
            },
            {
              entry_id: "other-account",
              vehicles: [{ vin: "TEST-BEV", name: "Electric" }],
            },
          ],
        };
      if (msg.type === "audiconnect/v3/status") {
        assert(
          ["TEST-PHEV", "TEST-BEV"].includes(msg.vin),
          "Engineering uses selected vehicle",
        );
        return { counts: {}, rows: [], entity_links: [] };
      }
      if (msg.type === "audiconnect/v3/api_results") return { records: [] };
      if (msg.type === "audiconnect/vehicle/service_details")
        return { settings: msg.updates || { dealer_name: "Audi" } };
      if (msg.type === "audiconnect/vehicle/trips")
        return {
          total: 1,
          offset: 0,
          limit: 25,
          trips: [
            {
              timestamp: "2026-11-27T10:00:00Z",
              mileage: 12,
              totalElectricConsumption: 0,
              totalFuelConsumption: 1.4,
            },
          ],
        };
      throw new Error("Unexpected websocket");
    },
    callService: async (domain, service, data) => {
      calls.push({ domain, service, data });
    },
  };
  window.confirm = () => true;
  async function verify() {
    panel.hass = hass;
    await tick();
    const root = panel.shadowRoot;
    const stylesheet = root.querySelector('link[rel="stylesheet"]');
    assert(stylesheet, "Shared stylesheet exists");
    if (root.querySelector("main").parentElement.hidden)
      await new Promise((resolve, reject) => {
        stylesheet.addEventListener("load", resolve, { once: true });
        stylesheet.addEventListener("error", reject, { once: true });
      });
    const main = root.querySelector("main");
    const shell = main.parentElement;
    assert(!shell.hidden, "Styled content is visible");
    assert(
      getComputedStyle(root.querySelector("button")).minHeight === "44px",
      "Shared stylesheet is actually applied",
    );
    assert(
      getComputedStyle(panel).fontFamily === "monospace",
      "Home Assistant font theme is actually applied",
    );
    const retainedStyle = () => {
      assert(
        root.querySelector('link[rel="stylesheet"]') === stylesheet,
        "Stylesheet survives render",
      );
      assert(
        root.querySelector("main").parentElement === shell,
        "Content shell survives render",
      );
      assert(!shell.hidden, "Content stays visible");
      assert(
        getComputedStyle(panel).fontFamily === "monospace",
        "Shared theme survives render",
      );
    };
    const overflow = () => {
      const main = root.querySelector("main");
      if (main.scrollWidth <= main.clientWidth + 1) return true;
      const bounds = main.getBoundingClientRect();
      const offenders = [...main.querySelectorAll("*")]
        .filter(
          (el) =>
            el.getBoundingClientRect().right > bounds.right + 1 ||
            el.scrollWidth > el.clientWidth + 1,
        )
        .slice(0, 12)
        .map(
          (el) =>
            `${el.tagName}.${el.className}: ${el.scrollWidth}/${el.clientWidth}`,
        );
      throw new Error(
        `Panel overflow ${main.scrollWidth}/${main.clientWidth}: ${offenders.join(", ")}`,
      );
    };
    const tab = (key) => {
      root.querySelector("nav button[data-tab='" + key + "']").click();
      assert(overflow(), key + " overflow");
      retainedStyle();
    };
    const menu = root.querySelector("header button[data-ha-menu]");
    let menuEvent;
    document.addEventListener("hass-toggle-menu", (event) => {
      menuEvent = event;
    });
    const beforeMenu = calls.length;
    menu.click();
    assert(menuEvent?.bubbles && menuEvent?.composed, "Native HA menu event");
    assert(calls.length === beforeMenu, "Menu must not invoke Audi");
    assert(menu.getBoundingClientRect().width >= 44, "Menu touch target");
    assert(overflow(), "Header fits viewport");
    assert(root.querySelector(".hero"), "Vehicle hero");
    assert(
      root.querySelectorAll(".energy-grid .energy").length === 2,
      "Battery and fuel",
    );
    assert(root.querySelector(".shortcuts"), "Quick actions");
    const layout = root.querySelector(".overview-layout");
    assert(
      layout && getComputedStyle(layout).display === "grid",
      "Responsive overview grid",
    );
    const columns =
      getComputedStyle(layout).gridTemplateColumns.split(" ").length;
    assert(
      columns === (panel.clientWidth >= 900 ? 2 : 1),
      "Responsive overview follows panel width, not viewport width",
    );
    assert(root.querySelector("button[data-tab='Settings']"), "Settings gear");
    assert(overflow(), "Overview overflow");
    assert(
      !root.querySelector(".shortcuts button[data-service='unlock']"),
      "Stale lock must not choose direct unlock",
    );
    const start = calls.length;
    let moreInfo;
    panel.addEventListener("hass-more-info", (event) => {
      moreInfo = event.detail.entityId;
    });
    root.querySelector(".hero h1 button[data-details]").click();
    assert(moreInfo === "sensor.model", "Native model popup");
    root.querySelector(".energy button[data-details]").click();
    assert(moreInfo === "sensor.battery", "Native battery popup");
    tab("Vehicle & Documents");
    const identity = root.querySelectorAll(
      ".status-row[data-entity='sensor.model'][data-details]",
    );
    assert(identity.length === 2, "Model and year link to the native entity");
    identity[1].click();
    assert(moreInfo === "sensor.model", "Native model-year popup");
    assert(
      root.textContent.includes("Manufacturer specifications") &&
        root.textContent.includes("25.9 kWh") &&
        root.textContent.includes("Model reference, not measured vehicle data"),
      "Reviewed reference values are separate from live data",
    );
    assert(
      root.textContent.includes("Model series assembly location") &&
        root.textContent.includes("Bratislava, Slovakia") &&
        root.querySelector("a[href$='profile-of-location-14530']"),
      "Assembly location is explicitly model-level with official source",
    );
    const rescue = root.querySelector("a[href$='Hybrid_EN.pdf']");
    assert(
      rescue?.target === "_blank" && rescue.rel.includes("noreferrer"),
      "Official rescue PDF is an explicit external link",
    );
    const coverage = root.querySelector(".feature-coverage");
    coverage.querySelector("summary").click();
    assert(coverage.open, "Native feature coverage is accessible");
    for (const detail of coverage.querySelectorAll("details"))
      detail.querySelector("summary").click();
    assert(
      coverage.textContent.includes("batteryHealth") &&
        coverage.textContent.includes("ownersmanual.session.entry") &&
        coverage.textContent.includes("No eligible route") &&
        coverage.textContent.includes("batterySupport") &&
        coverage.textContent.includes("error only"),
      "Missing reads and blocked controls remain discoverable",
    );
    const other = root.querySelector(".other-vehicle-entities");
    other.querySelector("summary").click();
    assert(other.open, "Unlisted native entities remain discoverable");
    other.querySelector("[data-entity='sensor.local_voltage']").click();
    assert(
      moreInfo === "sensor.local_voltage",
      "Local entity uses native more-info",
    );
    assert(
      other.textContent.includes("Local flag"),
      "Unlisted binary entity visible",
    );
    panel.hass = {
      ...hass,
      states: {
        ...hass.states,
        "sensor.local_voltage": read("12.7", { unit_of_measurement: "V" }),
      },
    };
    assert(
      root.querySelector(".feature-coverage").open &&
        root.querySelector(".other-vehicle-entities").open &&
        root.querySelector('[data-disclosure="feature-reads"]').open,
      "Expanded feature details survive native state changes",
    );
    assert(overflow(), "Expanded feature coverage fits panel");
    assert(calls.length === start, "Inspection must not dispatch");
    tab("Charging");
    assert(root.querySelector(".charge-panel"), "Specialized charging");
    assert(calls.length === start, "Navigation must not dispatch");
    const input = root.querySelector("input[data-edit-entity='number.target']");
    assert(input, "Charge limit editor");
    input.focus();
    input.value = "90";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    panel.hass = {
      ...hass,
      states: {
        ...hass.states,
        "sensor.charge_state": read("charging", { vehicle_freshness: "fresh" }),
      },
    };
    assert(
      root.activeElement?.dataset.editEntity === "number.target",
      "Focus survives relevant HA update",
    );
    assert(
      root.activeElement.value === "90",
      "Draft survives relevant HA update",
    );
    assert(
      root.textContent.includes("charging"),
      "New status visible while editing",
    );
    root
      .querySelector("button[data-entity='number.target'][data-save]")
      .click();
    await tick();
    assert(
      calls.length === start + 1 &&
        calls.at(-1).service === "set_value" &&
        calls.at(-1).data.value === 90,
      "Native configuration dispatch",
    );
    assert(
      hass.states["number.target"].state === "80",
      "No fabricated readback",
    );
    tab("Climate");
    assert(root.querySelector(".climate-panel svg"), "Climate gauge");
    root.querySelector(".climate-panel button[data-service='turn_on']").click();
    await tick();
    assert(
      calls.at(-1).service === "turn_on" &&
        calls.at(-1).data.entity_id === "climate.cabin",
      "Native climate action",
    );
    tab("Access & Security");
    assert(
      root.querySelector(
        "button[data-entity='lock.car'][data-service='unlock']",
      ),
      "Explicit access action",
    );
    assert(root.textContent.includes("Last known"), "Access freshness");
    tab("Location");
    await tick();
    assert(
      mapConfig?.type === "map" &&
        mapConfig.entities[0] === "device_tracker.car",
      "Native map uses only selected entity",
    );
    assert(
      root.textContent.includes("Last reported parking position"),
      "Parking position is historical, not live tracking",
    );
    const mounts = mapMounts;
    assert(mounts > 0, "Native map mounted");
    await panel.mountMap();
    assert(mapMounts === mounts, "Unchanged native map remains mounted");
    panel.message = "Parking refresh regression";
    panel.render();
    await tick();
    assert(root.textContent.includes(panel.message), "Updated view is visible");
    assert(mapMounts === mounts, "State updates keep the native map connected");
    panel.message = "";
    panel.render();
    await tick();
    assert(mapMounts === mounts, "Clearing a message does not remount the map");
    const helpers = window.loadCardHelpers;
    window.loadCardHelpers = undefined;
    panel.mapCard = null;
    panel.mapKey = "";
    await panel.mountMap();
    assert(
      root.textContent.includes("Parking map unavailable."),
      "Unavailable native map is explained instead of showing an empty panel",
    );
    // On HA 20261125.5 the initial app does not expose loadCardHelpers.
    // The existing partial-panel-resolver owns the lazy Lovelace module.
    // The Location view must render after loading that module, not accept
    // the unavailable fallback as a passing cold-start result.
    const resolver = panel.closest("partial-panel-resolver");
    let dashboardLoads = 0;
    let unrelatedLoads = 0;
    const savedLocation = location.href;
    resolver.routerOptions = {
      routes: {
        unrelated: {
          tag: "ha-panel-custom",
          load: async () => {
            unrelatedLoads++;
          },
        },
        dashboard: {
          tag: "ha-panel-lovelace",
          load: async () => {
            dashboardLoads++;
            window.loadCardHelpers = helpers;
          },
        },
      },
    };
    await panel.mountMap();
    assert(dashboardLoads === 1, "Cold native dashboard module loaded once");
    assert(unrelatedLoads === 0, "Only the Lovelace module is loaded");
    assert(location.href === savedLocation, "Cold map does not navigate");
    assert(root.querySelector("test-audi-map"), "Cold native map mounted");
    assert(
      mapConfig.entities[0] === "device_tracker.car",
      "Cold native map remains scoped",
    );
    await panel.mountMap();
    assert(dashboardLoads === 1, "Mounted map does not reload dashboard");
    delete resolver.routerOptions;
    panel.mapCard = null;
    panel.mapKey = "";

    // HA can return a lazy native element before its reactive properties
    // are defined. A fresh configured instance must receive hass after upgrade.
    let nativeMapHass;
    window.loadCardHelpers = async () => ({
      createCardElement: () => document.createElement("hui-map-card"),
    });
    const mountLazyMap = panel.mountMap();
    setTimeout(() => {
      customElements.define(
        "hui-map-card",
        class extends HTMLElement {
          setConfig(config) {
            mapConfig = config;
          }
          set hass(value) {
            nativeMapHass = value;
          }
        },
      );
    }, 20);
    await mountLazyMap;
    assert(root.querySelector("hui-map-card"), "Lazy native map mounted");
    assert(
      nativeMapHass === panel._hass,
      "Native map receives hass after upgrade",
    );
    assert(
      mapConfig.entities[0] === "device_tracker.car",
      "Lazy map remains scoped",
    );
    panel.mapCard = null;
    panel.mapKey = "";
    window.loadCardHelpers = async () => {
      throw new Error("Lovelace helpers unavailable");
    };
    await panel.mountMap();
    assert(
      root.querySelector("hui-map-card"),
      "Registered native map fallback",
    );
    assert(
      mapConfig.entities[0] === "device_tracker.car",
      "Native fallback is scoped",
    );
    panel.mapCard = null;
    panel.mapKey = "";
    window.loadCardHelpers = async () => ({
      createCardElement: async (config) => {
        mapConfig = config;
        return document.createElement("test-audi-map");
      },
    });
    await panel.mountMap();
    assert(root.querySelector("test-audi-map"), "Async native map recovers");
    assert(
      mapConfig.entities[0] === "device_tracker.car",
      "Async native map remains scoped",
    );
    window.loadCardHelpers = helpers;
    tab("Trips & Consumption");
    await tick();
    assert(
      root.querySelectorAll(".trip-scroll tbody tr").length === 1 &&
        root
          .querySelector(".trip-scroll tbody tr")
          .textContent.includes("12 km") &&
        root
          .querySelector(".trip-scroll tbody tr")
          .textContent.includes("1.4 L"),
      "One trip row with distance, electric and fuel",
    );
    assert(root.textContent.includes("0 kWh"), "Recorded zero preserved");
    const requestCount = calls.length;
    const fuelUnit = root.querySelector('select[data-trip-unit="fuel"]');
    fuelUnit.value = "km/L";
    fuelUnit.dispatchEvent(new Event("change", { bubbles: true }));
    assert(
      root.querySelector(".trip-scroll").textContent.includes("8.571 km/L"),
      "Trip row uses selected fuel unit",
    );
    assert(calls.length === requestCount, "Units do not request new data");
    assert(overflow(), "Trip presentation fits panel");
    assert(
      root.querySelectorAll(".last-trip").length === 1,
      "One last-trip summary",
    );
    assert(
      root.querySelector(".last-trip").textContent.includes("No fuel consumed"),
      "Zero rate remains readable",
    );
    for (const card of root.querySelectorAll(
      ".status-card, .trip-summary, .trip-summary>div, .trip-scroll, .trip-scroll td, .trip-metrics .status-value",
    )) {
      const style = getComputedStyle(card);
      assert(
        card.scrollWidth <= card.clientWidth + 1,
        "No clipped trip card: " + card.className,
      );
      assert(
        !["auto", "scroll"].includes(style.overflowX),
        "No internal horizontal scroll",
      );
      assert(
        !["auto", "scroll"].includes(style.overflowY),
        "No internal vertical scroll",
      );
    }
    const size = root.querySelector("select[data-trip-limit]");
    size.value = "50";
    size.dispatchEvent(new Event("change", { bubbles: true }));
    await tick();
    assert(calls.at(-1).limit === 50, "Page size applies to archive query");
    root.querySelector('[data-disclosure="trip-custom-period"]').open = true;
    const from = root.querySelector("input[data-trip-date='start_date']");
    from.value = "2026-11-01";
    from.dispatchEvent(new Event("input", { bubbles: true }));
    root.querySelector("button[data-trips='0']").click();
    await tick();
    assert(
      calls.at(-1).start_date === "2026-11-01",
      "Trip filter uses scoped archive",
    );
    assert(
      root.querySelector("button[data-export='csv']"),
      "CSV export available",
    );
    tab("Service & Health");
    assert(root.textContent.includes("Test city"), "Local service contact");
    assert(
      root.querySelector("a[href$='Hybrid_EN.pdf']"),
      "Service rescue PDF",
    );
    assert(
      [...root.querySelectorAll("h2")].filter(
        (heading) => heading.textContent === "Service contact",
      ).length === 1,
      "One local service card",
    );
    assert(
      !root.textContent.includes("Manage service details"),
      "No duplicate service management card",
    );
    root.querySelector("button[data-service-edit]").click();
    await tick();
    const dealer = root.querySelector(
      "input[data-service-field='dealer_name']",
    );
    assert(dealer && dealer.value === "Audi", "Service editor loaded");
    dealer.value = "New dealer";
    dealer.dispatchEvent(new Event("input", { bubbles: true }));
    root.querySelector("button[data-service-save]").click();
    await tick();
    assert(
      calls.at(-1).updates.dealer_name === "New dealer",
      "Scoped service save",
    );
    tab("Vehicle & Documents");
    assert(
      root.querySelector("a[href='https://ownersmanual.audi.com/home/en_GB']"),
      "Official manual",
    );
    root.querySelector("button[data-tab='Settings']").click();
    assert(
      root.querySelector("a[href$='#config_entry=test-account']"),
      "Correct account settings",
    );
    tab("Overview");
    assert(overflow(), "Overview overflow after actions");
    const select = (id) => {
      const picker = root.querySelector("#vehicle-select");
      picker.value = id;
      picker.dispatchEvent(new Event("change", { bubbles: true }));
    };
    select("ice-car");
    assert(
      !root.querySelector("nav button[data-tab='Charging']"),
      "ICE has no charging journey",
    );
    assert(
      !root.querySelector("nav button[data-tab='Engineering']"),
      "Account without engineering opt-in",
    );
    assert(
      root.querySelectorAll(".energy-grid .energy").length === 1,
      "ICE fuel only",
    );
    tab("Vehicle & Documents");
    assert(
      !root.textContent.includes("Manufacturer specifications") &&
        !root.querySelector("a[href$='Hybrid_EN.pdf']"),
      "No PHEV reference on another vehicle",
    );
    tab("Overview");
    select("bev-car");
    assert(
      root.querySelector("nav button[data-tab='Charging']"),
      "BEV charging available",
    );
    assert(
      root.querySelectorAll(".energy-grid .energy").length === 1,
      "BEV battery only",
    );
    tab("Engineering");
    await tick();
    await tick();
    const embedded = root.querySelector(
      "#engineering-workspace audiconnect-v3-panel",
    );
    assert(embedded, "Engineering is embedded in Audi Connect");
    assert(embedded.vin === "TEST-BEV", "Selected BEV context");
    assert(embedded.selected === "other-account", "Selected account context");
    assert(
      embedded.shadowRoot.querySelector("#entry").closest(".tool").hidden,
      "No separate account picker",
    );
    assert(
      embedded.shadowRoot.querySelector("#vehicle").closest(".tool").hidden,
      "No separate vehicle picker",
    );
    select("test-car");
    await tick();
    await tick();
    const pilot = root.querySelector(
      "#engineering-workspace audiconnect-v3-panel",
    );
    assert(
      pilot && pilot !== embedded,
      "Vehicle switch replaces old engineering context",
    );
    assert(pilot.vin === "TEST-PHEV", "Pilot vehicle context");
    assert(pilot.selected === "test-account", "Pilot account context");
    isAdmin = false;
    panel.hass = {
      ...hass,
      user: { id: "resident", is_admin: false },
      entities: {},
    };
    assert(!panel.current(), "Old account view cleared");
    await tick();
    assert(
      !root.querySelector("#engineering-workspace"),
      "Old admin workspace removed",
    );
    assert(
      !root.querySelector("nav button[data-tab='Engineering']"),
      "Resident cannot access engineering",
    );
    assert(
      !root.querySelector("nav button[data-tab='Trips & Consumption']"),
      "Archive denied",
    );
    assert(
      !root.querySelector("nav button[data-tab='Charging']"),
      "Charging denied",
    );
    tab("Access & Security");
    assert(
      !root.querySelector("button[data-service='unlock']"),
      "Read-only resident cannot dispatch lock",
    );
    tab("Vehicle & Documents");
    assert(
      !root.querySelector(".feature-coverage") &&
        !root.querySelector(".other-vehicle-entities") &&
        !root.textContent.includes("Local voltage"),
      "Denied diagnostic and local entities are not displayed",
    );
    root.querySelector("button[data-tab='Settings']").click();
    assert(
      !root.querySelector("a[href*='config_entry=']"),
      "Account admin link denied",
    );
    retainedStyle();
    const resident = { ...panel._hass, connected: true };
    panel.hass = { ...resident, connected: false };
    retainedStyle();
    panel.hass = resident;
    await tick();
    await tick();
    retainedStyle();
    assert(panel.current(), "Vehicle is restored after reconnect");
    assert(
      !root.querySelector("nav button[data-tab='Engineering']"),
      "Reconnect does not restore revoked admin access",
    );
    document.body.dataset.result = "PASS";
  }
  verify().catch((err) => {
    document.body.dataset.result = "FAIL";
    const out = document.createElement("pre");
    out.id = "browser-failure";
    out.textContent = String(err) + "\n" + err.stack;
    document.body.append(out);
  });
}

function workbenchJourney() {
  const panel = document.querySelector("audiconnect-v3-panel");
  const assert = (value, message) => {
    if (!value) throw new Error(message);
  };
  async function verify() {
    const calls = [];
    const integrations = [
      {
        entry_id: "entry",
        poll_success: "2026-11-27T10:00:00Z",
        vehicles: [{ vin: "TESTVIN", model: "Q8", api_family: "cariad" }],
      },
    ];
    const coverage = {
      counts: {},
      unresolved_commands: [
        {
          operation: "cariad.climate.window_heating_start",
          capability: "climate",
          command_id: "cmd1",
          state: "uncertain",
          started_at: 1794500000,
          review_required: false,
        },
      ],
      rows: [
        {
          capability: "charging",
          attribute: "stateOfCharge",
          entity_key: "state_of_charge",
          status: "readable_but_stale",
          api_family: "cariad",
          source: "v3_live_evidence",
        },
      ],
      control_actions: [
        {
          capability: "charging",
          action: "stop",
          api_family: "cariad",
          enabled: true,
          candidate_count: 1,
          physical_evidence: "not_verified",
        },
      ],
    };
    const operation = "cariad.selectivestatus.targeted";
    let tested = false;
    let active = "";
    const controlRoute = "cariad.charging.stop";
    let controlAllowed = false;
    const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
    panel.hass = {
      user: { is_admin: true },
      language: "en",
      states: {},
      callWS: async (message) => {
        calls.push(message);
        switch (message.type) {
          case "audiconnect/v3/list":
            return { integrations };
          case "audiconnect/v3/status":
            return coverage;
          case "audiconnect/v3/api_results":
            return {
              records: [
                {
                  operation,
                  family: "cariad",
                  method: "GET",
                  http_status: 200,
                  at: "2026-11-27T10:00:00Z",
                  preview: { value: 61 },
                },
              ],
            };
          case "audiconnect/v3/review_normal_command":
            coverage.unresolved_commands = [];
            return { reviewed: true };
          case "audiconnect/v3/control_routes":
            return {
              routes: [
                {
                  id: controlRoute,
                  family: "cariad",
                  method: "POST",
                  path: "/vehicle/v1/vehicles/{VIN}/charging/stop",
                  approval_group: "non_spin",
                  status: "worked",
                  runtime_ready: true,
                  activation_allowed: controlAllowed,
                  activation_reason: controlAllowed
                    ? null
                    : "Route is not applicable",
                },
              ],
              binding: { status: "local_verified" },
              active: "",
            };
          case "audiconnect/v3/select":
            return { active: controlRoute };
          case "audiconnect/v3/attribute_routes":
            return {
              routes: [
                {
                  id: operation,
                  family: "cariad",
                  method: "GET",
                  kind: "targeted_job",
                  path: "/vehicle/v1/vehicles/{VIN}/selectivestatus?jobs=charging",
                  result: tested ? "verified" : "not_tested",
                  activation_allowed: tested,
                },
              ],
              active,
            };
          case "audiconnect/v3/attribute_test":
            tested = true;
            return { result: "verified", value: 61 };
          case "audiconnect/v3/attribute_activate":
            active = operation;
            return { active };
          default:
            throw new Error("Unexpected request: " + message.type);
        }
      },
    };
    await tick();
    assert(
      calls.some((msg) => msg.type === "audiconnect/v3/status"),
      "Loaded status",
    );
    calls.length = 0;
    const root = panel.shadowRoot;
    const stylesheet = root.querySelector('link[rel="stylesheet"]');
    assert(stylesheet, "Shared stylesheet exists");
    if (root.querySelector("main").parentElement.hidden)
      await new Promise((resolve, reject) => {
        stylesheet.addEventListener("load", resolve, { once: true });
        stylesheet.addEventListener("error", reject, { once: true });
      });
    const main = root.querySelector("main");
    const shell = main.parentElement;
    assert(!shell.hidden, "Styled content is visible");
    assert(
      getComputedStyle(root.querySelector("button")).minHeight === "44px",
      "Shared stylesheet is actually applied",
    );
    assert(
      getComputedStyle(panel).fontFamily === "monospace",
      "Home Assistant font theme is actually applied",
    );
    const retainedStyle = () => {
      assert(
        root.querySelector('link[rel="stylesheet"]') === stylesheet,
        "Stylesheet survives render",
      );
      assert(
        root.querySelector("main").parentElement === shell,
        "Content shell survives render",
      );
      assert(!shell.hidden, "Content stays visible");
      assert(
        getComputedStyle(panel).fontFamily === "monospace",
        "Shared theme survives render",
      );
    };
    const overflow = () => {
      const main = root.querySelector("main");
      return main.scrollWidth <= main.clientWidth + 1;
    };
    assert(overflow(), "Workbench overview overflow");
    assert(
      root.querySelector("#entry").labels.length === 1 &&
        root.querySelector("#vehicle").labels.length === 1,
      "Vehicle selection has accessible labels",
    );
    assert(
      root.querySelector("main").getAttribute("aria-busy") === "false",
      "Loaded state is announced",
    );
    const metrics = root.querySelector(".metrics");
    assert(metrics, "Workbench metrics");
    assert(
      getComputedStyle(metrics).gridTemplateColumns.split(" ").length ===
        (panel.clientWidth <= 780 ? 2 : 4),
      "Workbench metrics follow panel width, not viewport width",
    );
    assert(
      root.textContent.includes("0 fresh · 1 last known"),
      "Freshness is independent",
    );
    assert(
      root.textContent.includes("0 locally verified"),
      "Physical evidence is independent",
    );
    assert(
      root.querySelector("a[href='/audiconnect-vehicles']"),
      "Consumer navigation",
    );
    const filter = root.querySelector(".context");
    assert(!filter.open, "Overview filters collapsed");
    filter.open = true;
    const search = root.querySelector("#global-search");
    search.focus();
    coverage.counts = { observed_jobs: 1 };
    root.querySelector("button[data-action='refresh']").click();
    await tick();
    assert(
      root.querySelector(".context").open,
      "Filter disclosure survives update",
    );
    assert(
      root.activeElement?.id === "global-search",
      "Filter focus survives update",
    );
    calls.length = 0;
    for (const step of [2, 4, 5, 1]) {
      const nav = root.querySelector("nav");
      const next = nav.querySelector("button[data-action='step-" + step + "']");
      next.focus();
      next.click();
      assert(overflow(), "Workbench step " + step + " overflow");
      if (step === 4) {
        const record = root.querySelector("details.record");
        assert(record && !record.open, "API log details initially folded");
        record.querySelector("summary").click();
        assert(record.open, "Full evidence available on demand");
        assert(
          record.querySelector("pre").textContent.includes("61"),
          "Evidence retained",
        );
        record.querySelector("summary").click();
      }
      assert(
        root.querySelector("nav [aria-current='page']")?.dataset.action ===
          "step-" + step,
        "Current task indication",
      );
      assert(
        root.activeElement?.dataset.action === "step-" + step,
        "Navigation focus",
      );
    }
    assert(calls.length === 0, "Navigation must not invoke OEM requests");
    root.querySelector("nav button[data-action='step-2']").click();
    root
      .querySelector(
        "button[data-action='select-attribute'][data-attribute='stateOfCharge']",
      )
      .click();
    await tick();
    const activate = () =>
      root.querySelector("button[data-action='read-activate']");
    assert(activate()?.disabled, "Untested route cannot activate");
    activate().click();
    assert(
      !calls.some((msg) => msg.type === "audiconnect/v3/attribute_activate"),
      "Disabled action sends nothing",
    );
    root.querySelector("button[data-action='read-test']").click();
    await tick();
    assert(!activate()?.disabled, "Backend verified route enables activation");
    assert(
      calls.filter((msg) => msg.type === "audiconnect/v3/attribute_test")
        .length === 1,
      "One explicit test",
    );
    activate().click();
    await tick();
    const activation = calls.filter(
      (msg) => msg.type === "audiconnect/v3/attribute_activate",
    );
    assert(
      activation.length === 1 &&
        activation[0].operation === operation &&
        activation[0].attribute === "stateOfCharge",
      "Activation targets selected attribute and route",
    );
    assert(overflow(), "Mapping editor fits panel");
    assert(
      root.textContent.includes("last command outcome uncertain") &&
        root.textContent.includes("No review required") &&
        root.textContent.includes("cariad.climate.window_heating_start"),
      "Backend warning does not block read-only mapping",
    );
    root.querySelector("button[data-action='review-normal']").click();
    await tick();
    const reviewed = calls.filter(
      (msg) => msg.type === "audiconnect/v3/review_normal_command",
    );
    assert(
      reviewed.length === 1 && reviewed[0].command_id === "cmd1",
      "Only the selected warning is acknowledged",
    );
    assert(
      !root.querySelector("button[data-action='review-normal']"),
      "Acknowledged warning disappears after backend refresh",
    );
    assert(
      !calls.some((msg) => msg.type === "audiconnect/v3/control_test"),
      "Acknowledgment does not dispatch a vehicle command",
    );
    root.querySelector("nav button[data-action='step-2']").click();
    root
      .querySelector(
        "button[data-action='select-control'][data-control='stop']",
      )
      .click();
    await tick();
    const select = () =>
      root.querySelector("button[data-action='control-select']");
    assert(select()?.disabled, "Backend blocks even previously verified route");
    assert(
      root.textContent.includes("Route is not applicable"),
      "Backend activation reason is visible",
    );
    select().click();
    assert(
      !calls.some((msg) => msg.type === "audiconnect/v3/select"),
      "Disabled route does not activate",
    );
    const testButton = root.querySelector("button[data-action='control-test']");
    assert(testButton.getBoundingClientRect().height >= 44, "Touch target");
    testButton.click();
    await tick();
    assert(
      root
        .querySelector('[role="alert"]')
        ?.textContent.includes("Approve this exact vehicle control"),
      "Missing approval is announced",
    );
    controlAllowed = true;
    root.querySelector("button[data-action='refresh']").click();
    await tick();
    assert(!select()?.disabled, "Eligible route can activate");
    select().click();
    await tick();
    const selection = calls.filter(
      (msg) => msg.type === "audiconnect/v3/select",
    );
    assert(
      selection.length === 1 &&
        selection[0].capability === "charging" &&
        selection[0].aspect === "stop" &&
        selection[0].operation === controlRoute,
      "Activation targets the chosen control",
    );
    assert(
      !calls.some((msg) => msg.type === "audiconnect/v3/control_test"),
      "Route selection and invalid approval never send a command",
    );
    assert(overflow(), "Control editor fits panel");
    retainedStyle();
    document.body.dataset.result = "PASS";
  }
  verify().catch((error) => {
    document.body.dataset.result = "FAIL";
    const out = document.createElement("pre");
    out.id = "browser-failure";
    out.textContent = String(error) + "\n" + error.stack;
    document.body.append(out);
  });
}

const browserScript = "(" + browserJourney.toString() + ")();";
const workbenchScript = "(" + workbenchJourney.toString() + ")();";
const workbenchPanelScript = pathToFileURL(
  path.resolve("custom_components/audiconnect/v3/frontend/panel.js"),
).href;

function fixture(width, theme, workspace, assetBase) {
  const workbench = workspace === "workbench";
  const vehicleURL = assetBase ? assetBase + "/vehicle.js" : panelScript;
  const workbenchURL = assetBase
    ? assetBase + "/panel.js"
    : workbenchPanelScript;
  return (
    '<!doctype html><html><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1">' +
    "<style>html,body{margin:0;font:16px sans-serif}body{width:" +
    width +
    "px;max-width:100vw;--ha-font-family-body:monospace;" +
    (theme === "light"
      ? "--primary-text-color:#13171b;--secondary-text-color:#4b5563;--primary-background-color:#f5f6f7;--secondary-background-color:#ffffff;--card-background-color:#ffffff;--divider-color:#d4d8de;--primary-color:#285b89;--text-primary-color:#ffffff;background:#f5f6f7"
      : "--primary-text-color:#f4f4f4;--secondary-text-color:#b9c2cc;--primary-background-color:#13171b;--secondary-background-color:#20262c;--card-background-color:#20262c;--divider-color:#3d4650;--primary-color:#729fcf;--text-primary-color:#10161c;background:#13171b") +
    "}</style></head>" +
    '<body data-result="PENDING">' +
    (workbench
      ? "<audiconnect-v3-panel></audiconnect-v3-panel>"
      : "<partial-panel-resolver><audiconnect-vehicle-panel></audiconnect-vehicle-panel></partial-panel-resolver>") +
    '<script type="module">import "' +
    (workbench ? workbenchURL : vehicleURL) +
    '";' +
    (workbench ? "" : 'import "' + workbenchURL + '";') +
    (workbench ? workbenchScript : browserScript) +
    "</script></body></html>"
  );
}

for (const workspace of ["consumer", "workbench"])
  for (const [width, viewport] of [
    [390, 390],
    [768, 768],
    [1280, 1280],
    [390, 1280],
    [768, 1280],
  ])
    for (const theme of ["dark", "light"]) {
      test(
        workspace +
          " panel in Chromium at " +
          width +
          "px in " +
          viewport +
          "px viewport (" +
          theme +
          ")",
        () => {
          const directory = fs.mkdtempSync(
            path.join(os.tmpdir(), "audi-browser-"),
          );
          try {
            const file = path.join(directory, "fixture.html");
            fs.writeFileSync(file, fixture(width, theme, workspace));
            const result = spawnSync(
              process.env.AUDICONNECT_BROWSER || "google-chrome",
              [
                "--headless",
                "--no-sandbox",
                "--allow-file-access-from-files",
                "--disable-dev-shm-usage",
                "--disable-background-networking",
                "--no-first-run",
                "--window-size=" + viewport + ",900",
                "--virtual-time-budget=3000",
                "--dump-dom",
                pathToFileURL(file).href,
              ],
              { encoding: "utf8", timeout: 30000 },
            );
            assert.ifError(result.error);
            assert.equal(result.status, 0, result.stderr);
            const body = result.stdout.match(/<body[^>]*data-result="([^"]+)"/);
            assert.equal(
              body?.[1],
              "PASS",
              result.stdout.match(
                /<pre id="browser-failure">[\s\S]*?<\/pre>/,
              )?.[0] || "Browser result unavailable",
            );
          } finally {
            fs.rmSync(directory, { recursive: true, force: true });
          }
        },
      );
    }

// Same functional journeys and panel widths in WebKit, using real same-origin assets.
if (process.env.AUDICONNECT_WEBKIT === "1") {
  const { webkit } = await import("playwright");
  const assets = path.resolve("custom_components/audiconnect/v3/frontend");
  for (const workspace of ["consumer", "workbench"])
    for (const [width, viewport] of [
      [390, 390],
      [768, 768],
      [1280, 1280],
      [390, 1280],
      [768, 1280],
    ])
      for (const theme of ["dark", "light"])
        test(
          workspace +
            " panel in WebKit at " +
            width +
            "px in " +
            viewport +
            "px viewport (" +
            theme +
            ")",
          async () => {
            const server = createServer((request, response) => {
              const route = new URL(request.url, "http://127.0.0.1").pathname;
              if (route === "/") {
                response.setHeader("Content-Type", "text/html; charset=utf-8");
                response.end(fixture(width, theme, workspace, "/assets"));
                return;
              }
              const filename = route.slice("/assets/".length);
              if (
                route.startsWith("/assets/") &&
                [
                  "vehicle.js",
                  "panel.js",
                  "presentation.js",
                  "presentation.css",
                ].includes(filename)
              ) {
                response.setHeader(
                  "Content-Type",
                  filename.endsWith(".css") ? "text/css" : "text/javascript",
                );
                response.end(fs.readFileSync(path.join(assets, filename)));
                return;
              }
              response.writeHead(404).end();
            });
            await new Promise((resolve) =>
              server.listen(0, "127.0.0.1", resolve),
            );
            let browser;
            try {
              browser = await webkit.launch();
              const page = await browser.newPage({
                viewport: { width: viewport, height: 900 },
              });
              await page.goto("http://127.0.0.1:" + server.address().port);
              await page.waitForFunction(
                () => document.body.dataset.result !== "PENDING",
                undefined,
                { timeout: 10000 },
              );
              const result = await page
                .locator("body")
                .getAttribute("data-result");
              assert.equal(
                result,
                "PASS",
                await page.evaluate(
                  () =>
                    document.querySelector("#browser-failure")?.textContent ||
                    "",
                ),
              );
            } finally {
              await browser?.close();
              await new Promise((resolve) => server.close(resolve));
            }
          },
        );
}
