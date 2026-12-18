import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
const panelLabels = JSON.parse(
  fs.readFileSync(
    "custom_components/audiconnect/v3/frontend/vehicle_labels.json",
    "utf8",
  ),
);
let Panel;
class FakeElement {
  attachShadow() {
    this.shadowRoot = fakePanelRoot();
    return this.shadowRoot;
  }
  dispatchEvent(event) {
    this.event = event;
  }
}
const presentationSource = fs
  .readFileSync(
    "custom_components/audiconnect/v3/frontend/presentation.js",
    "utf8",
  )
  .replace("import.meta.url", '"https://test.invalid/presentation.js"')
  .replace("export function", "function");
const panelSource = (file) =>
  presentationSource +
  "\n" +
  fs.readFileSync(file, "utf8").replace(/^import .*presentation\.js";\n/, "");
function fakePanelRoot() {
  const root = {
    addEventListener() {},
    getElementById() {
      return null;
    },
    ownerDocument: {
      createElement() {
        return { addEventListener() {}, setAttribute() {} };
      },
    },
    append(...children) {
      this.content = children.at(-1);
    },
    get innerHTML() {
      return this.content?.innerHTML || "";
    },
  };
  return root;
}
vm.runInNewContext(
  panelSource("custom_components/audiconnect/v3/frontend/vehicle.js"),
  {
    HTMLElement: FakeElement,
    URL,
    btoa,
    window: { confirm: () => true },
    CustomEvent: class {
      constructor(name, options) {
        this.type = name;
        this.detail = options.detail;
      }
    },
    customElements: {
      define(name, klass) {
        assert.equal(name, "audiconnect-vehicle-panel");
        Panel = klass;
      },
    },
  },
);
const lock = {
  key: "lock.lock",
  entity_id: "lock.audi",
  name: "Lock",
  control: true,
};
const target = {
  key: "number.target_state_of_charge",
  entity_id: "number.audi",
  name: "Charge target",
  control: true,
};
const model = {
  key: "sensor.model",
  entity_id: "sensor.model",
  name: "Model",
  control: false,
};
function fixture() {
  const panel = new Panel();
  panel.labels = panelLabels;
  const calls = [];
  panel.vehicles = [
    {
      device_id: "device",
      name: "Audi <script>",
      entities: [lock, target, model],
    },
  ];
  panel.selected = "device";
  panel.loaded = true;
  panel._hass = {
    user: { is_admin: false },
    states: {
      "lock.audi": {
        state: "locked",
        attributes: {
          unlock_enabled: true,
          lock_enabled: false,
          state_source: "last_known_vehicle",
        },
      },
      "number.audi": {
        state: "80",
        attributes: { min: 50, max: 100, step: 5, unit_of_measurement: "%" },
      },
      "sensor.model": { state: "Q8", attributes: { vehicle_type: "phev" } },
    },
    callService: async (...args) => calls.push(args),
    callWS: async (args) => {
      calls.push(args);
      return { vehicles: panel.vehicles };
    },
  };
  return { panel, calls };
}
test("consumer tabs are capability-adaptive and navigation never dispatches", () => {
  const { panel, calls } = fixture();
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /Audi &lt;script&gt;/);
  assert.doesNotMatch(panel.shadowRoot.innerHTML, /data-tab="Climate"/);
  assert.match(panel.shadowRoot.innerHTML, /data-tab="Charging"/);
  assert.match(
    panel.shadowRoot.innerHTML,
    /data-tab="Vehicle &amp; Documents"/,
  );
  assert.doesNotMatch(panel.shadowRoot.innerHTML, /data-page=/);
  assert.doesNotMatch(panel.shadowRoot.innerHTML, /Engineering Workbench/);
  panel.click({
    target: { closest: () => ({ dataset: { tab: "Charging" } }) },
  });
  assert.match(panel.shadowRoot.innerHTML, /data-save/);
  assert.equal(calls.length, 0);
});
test("native explicit lock operation checks availability and never reports physical success", async () => {
  const { panel, calls } = fixture();
  await panel.run(lock, "unlock");
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "lock");
  assert.equal(calls[0][1], "unlock");
  assert.equal(calls[0][2].entity_id, "lock.audi");
  assert.equal(panel.message, "");
  assert.equal(panel._hass.states[lock.entity_id].state, "locked");
  await panel.run(lock, "lock");
  await panel.run({ ...lock, control: false }, "unlock");
  assert.equal(calls.length, 1);
});
test("inline configuration sends actual native number service and rejects out-of-range values", async () => {
  const { panel, calls } = fixture();
  panel.drafts.set(target.entity_id, "90");
  await panel.save(target);
  assert.equal(calls[0][0], "number");
  assert.equal(calls[0][1], "set_value");
  assert.equal(calls[0][2].value, 90);
  assert.equal(panel._hass.states[target.entity_id].state, "80");
  panel.drafts.set(target.entity_id, "120");
  await panel.save(target);
  assert.equal(calls.length, 1);
});

test("direct vehicle tabs and overview actions reach settings without extra navigation or requests", () => {
  const { panel, calls } = fixture();
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /Quick actions/);
  panel.click({
    target: { closest: () => ({ dataset: { tab: "Charging" } }) },
  });
  assert.equal(panel.tab, "Charging");
  assert.match(panel.shadowRoot.innerHTML, /data-save/);
  panel.click({
    target: { closest: () => ({ dataset: { tab: "Vehicle & Documents" } }) },
  });
  assert.equal(panel.tab, "Vehicle & Documents");
  assert.match(panel.shadowRoot.innerHTML, /Owner&#39;s Manual/);
  assert.equal(calls.length, 0);
});
test("climate has direct supported actions and native temperature configuration", async () => {
  const { panel, calls } = fixture();
  const climate = {
    key: "climate.climatisation",
    entity_id: "climate.audi",
    name: "Climate",
    control: true,
  };
  panel.current().entities.push(climate);
  panel._hass.states[climate.entity_id] = {
    state: "off",
    attributes: {
      start_enabled: true,
      stop_enabled: true,
      supported_features: 1,
      temperature: 20,
      min_temp: 15,
      max_temp: 30,
    },
  };
  panel.click({ target: { closest: () => ({ dataset: { tab: "Climate" } }) } });
  assert.match(panel.shadowRoot.innerHTML, /Start climate/);
  assert.match(panel.shadowRoot.innerHTML, /Target temperature \(°C\)/);
  panel.drafts.set(climate.entity_id, "21");
  await panel.save(climate);
  assert.equal(calls[0][0], "climate");
  assert.equal(calls[0][1], "set_temperature");
  assert.equal(calls[0][2].temperature, 21);
  await panel.run(climate, "turn_on");
  assert.equal(calls[1][1], "turn_on");
  panel.drafts.set(climate.entity_id, "50");
  await panel.save(climate);
  assert.equal(calls.length, 2);
});

test("trip rows show nonnegative distance and preserve zero", () => {
  const { panel } = fixture();
  const result = panel.tripRows([
    { timestamp: "2026-11-27T10:00:00Z", mileage: 12 },
    { timestamp: "2026-11-26T10:00:00Z", mileage: 0 },
    { timestamp: "2026-11-25T10:00:00Z", mileage: null },
  ]);
  assert.match(result, /12 km/);
  assert.match(result, /0 km/);
  assert.doesNotMatch(result, /null km/);
});
test("service edits call the scoped local settings API only for admin", async () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.local_dealer",
    entity_id: "sensor.dealer",
    name: "Dealer",
    control: false,
  });
  await panel.serviceDetails();
  assert.equal(calls.length, 0);
  panel._hass.user.is_admin = true;
  panel._hass.callWS = async (msg) => {
    calls.push(msg);
    return { settings: { dealer_name: "Audi" } };
  };
  await panel.serviceDetails();
  assert.equal(calls[0].entity_id, "sensor.dealer");
  assert.equal(panel.serviceDraft.dealer_name, "Audi");
  panel.serviceDraft.dealer_name = "New dealer";
  await panel.serviceDetails(true);
  assert.equal(calls[1].updates.dealer_name, "New dealer");
  assert.match(panel.message, /saved in Home Assistant/);
});

test("charging and climate timers consume the native structured item envelope, not a guessed array", () => {
  const { panel } = fixture();
  panel.current().entities.push({
    key: "sensor.charging_timer_enabled_count",
    entity_id: "sensor.timers",
    name: "Timers",
    control: false,
  });
  panel._hass.states["sensor.timers"] = {
    state: "1",
    attributes: {
      charging_timers: {
        data: {
          items: [{ enabled: true, target_time_local: "07:30" }],
          received_count: 1,
          normalized_count: 1,
        },
        vehicle_freshness: "stale_last_known",
      },
    },
  };
  panel.tab = "Charging";
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /07:30/);
  assert.match(panel.shadowRoot.innerHTML, /Read-only vehicle schedule/);
  assert.match(panel.shadowRoot.innerHTML, /Last known/);
});
test("fuel-only car does not advertise charging from a generic range sensor", () => {
  const { panel } = fixture();
  panel.current().entities = [
    model,
    {
      key: "sensor.range",
      entity_id: "sensor.range",
      name: "Range",
      control: false,
    },
  ];
  panel._hass.states["sensor.range"] = {
    state: "500",
    attributes: { unit_of_measurement: "km" },
  };
  panel.render();
  assert.doesNotMatch(panel.shadowRoot.innerHTML, /data-tab="Charging"/);
  assert.match(panel.shadowRoot.innerHTML, /500 km/);
});
test("reported tyre evidence and connected service expiration are surfaced without false clearance", () => {
  const { panel } = fixture();
  panel.current().entities.push({
    key: "sensor.service_overview",
    entity_id: "sensor.service",
    name: "Service",
    control: false,
  });
  panel._hass.states["sensor.service"] = {
    state: "unknown",
    attributes: {
      health_warning_evidence: {
        data: {
          tyre_warning_reported: true,
          warnings: { items: [{ text: "Check tyre pressure" }] },
          campaigns: { items: [] },
        },
      },
    },
  };
  assert.match(panel.healthHTML(), /Tyre warning reported/);
  panel._hass.states["sensor.model"].attributes.connected_services = {
    data: { items: [{ id: "connect", expiration_date: "2027-11-01" }] },
  };
  assert.match(panel.ownershipHTML(), /2027-11-01/);
  panel._hass.states["sensor.service"].attributes.health_warning_evidence.data =
    {};
  assert.match(panel.healthHTML(), /does not establish/);
});

test("configuration opens the correct authorized Audi account and native translated entity names are reused", () => {
  const { panel } = fixture();
  panel.current().configuration_entry = "account-2";
  assert.match(panel.configurationURL(), /#config_entry=account-2$/);
  panel._hass.localize = (key) =>
    key.endsWith(".v3_model.name") ? "Voertuigmodel" : "";
  assert.equal(
    panel.entityLabel({ ...model, translation_key: "v3_model" }),
    "Voertuigmodel",
  );
  assert.equal(panel.entityLabel(model), "Model");
});
test("unknown HVAC mode still allows a supported native target preference without inventing HVAC state", async () => {
  const { panel, calls } = fixture();
  const climate = {
    key: "climate.climatisation",
    entity_id: "climate.audi",
    name: "Climate",
    control: true,
  };
  panel.current().entities.push(climate);
  panel._hass.states[climate.entity_id] = {
    state: "unknown",
    attributes: {
      supported_features: 1,
      min_temp: 15,
      max_temp: 30,
      temperature: 21,
      target_temperature_source: "local_pending",
    },
  };
  assert.match(panel.climatePanel(climate), /Applied on next start/);
  assert.match(panel.editor(climate, panel.state(climate)), /data-save/);
  panel.drafts.set(climate.entity_id, "22");
  await panel.save(climate);
  assert.equal(calls[0][1], "set_temperature");
  assert.equal(panel._hass.states[climate.entity_id].state, "unknown");
});

test("consumer navigation and native state labels follow the signed-in user's language", () => {
  const { panel } = fixture();
  for (const [language, overview, charge] of [
    ["nl", "Overzicht", "Laden"],
    ["fr", "Vue d’ensemble", "Recharge"],
    ["de", "Übersicht", "Laden"],
    ["es", "Overview", "Charging"],
  ]) {
    panel._hass.language = language;
    panel.render();
    assert.match(
      panel.shadowRoot.innerHTML,
      new RegExp(">" + overview + "</button>"),
    );
    assert.match(
      panel.shadowRoot.innerHTML,
      new RegExp(">" + charge + "</button>"),
    );
  }
  panel._hass.language = "nl";
  panel._hass.formatEntityState = () => "Vergrendeld";
  assert.equal(panel.display(panel._hass.states["lock.audi"]), "Vergrendeld");
});

test("stale UI rows cannot execute after native control permission changes", async () => {
  const { panel, calls } = fixture();
  panel.current().entities = [{ ...lock, control: false }, target, model];
  await panel.run(lock, "unlock");
  assert.equal(calls.length, 0);
  panel.current().entities = [lock, { ...target, control: false }, model];
  panel.drafts.set(target.entity_id, "90");
  await panel.save(target);
  assert.equal(calls.length, 0);
});

test("registry change conceals prior data until native scope is checked and clears denied data", async () => {
  const { panel, calls } = fixture();
  panel.archive = { total: 1, trips: [{ mileage: 12 }] };
  panel.serviceDraft = { dealer_name: "Private" };
  panel.drafts.set(target.entity_id, "90");
  let complete;
  panel._hass.callWS = (msg) => {
    calls.push(msg);
    return new Promise((resolve) => {
      complete = resolve;
    });
  };
  panel.hass = { ...panel._hass, entities: {} };
  assert.equal(panel.current(), undefined);
  assert.doesNotMatch(panel.shadowRoot.innerHTML, /Private/);
  await panel.run(lock, "unlock");
  assert.equal(calls.length, 1);
  complete({ vehicles: [], labels: panelLabels });
  // The panel executes in a separate VM realm; wait for its actual promise continuation.
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(panel.vehicles.length, 0);
  assert.equal(panel.archive, null);
  assert.equal(panel.serviceDraft, null);
  assert.equal(panel.drafts.size, 0);
});

test("specialized charging preserves independent native direction and actual command journal status", () => {
  const { panel } = fixture();
  const charging = {
    key: "switch.charging",
    entity_id: "switch.charge",
    name: "Charging",
    control: true,
  };
  const stop = {
    key: "button.stop_charging_modern",
    entity_id: "button.stop",
    name: "Stop",
    control: true,
  };
  panel.current().entities.push(charging, stop);
  panel._hass.states["switch.charge"] = {
    state: "off",
    attributes: {
      on_enabled: true,
      off_enabled: false,
      command_status: "verified",
      command_requested_at: "2026-11-27T08:00:00Z",
    },
  };
  panel._hass.states["button.stop"] = {
    state: "2026-11-27T09:00:00Z",
    attributes: {
      command_status: "readback_mismatch",
      command_requested_at: "2026-11-27T09:00:00Z",
    },
  };
  const html = panel.chargingPanel();
  assert.match(html, /data-entity="switch.charge" data-service="turn_on"/);
  assert.match(html, /data-entity="button.stop" data-service="press"/);
  assert.match(html, /Vehicle reported a different state/);
  assert.doesNotMatch(html, /Matching vehicle observation/);
});

test("manual language and dealer contact use official link and authorized local state only", () => {
  const { panel } = fixture();
  panel._hass.language = "nl-BE";
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/home/nl_NL");
  panel._hass.language = "fr-BE";
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/home/fr_FR");
  panel._hass.language = "en";
  panel.current().entities.push({
    key: "sensor.local_dealer",
    entity_id: "sensor.dealer",
    name: "Dealer",
    control: false,
  });
  panel._hass.states["sensor.dealer"] = {
    state: "Audi",
    attributes: {
      configured: true,
      dealer_city: "Brussels",
      dealer_address: "<address>",
      next_service_date: "2027-01-01",
    },
  };
  assert.match(panel.serviceHTML(), /Brussels/);
  assert.match(panel.serviceHTML(), /&lt;address&gt;/);
  assert.match(panel.serviceHTML(), /2027-01-01/);
  assert.doesNotMatch(panel.serviceHTML(), /data-service-edit/);
  panel._hass.user.is_admin = true;
  panel.tab = "Service & Health";
  panel.render();
  let html = panel.shadowRoot.innerHTML;
  assert.equal((html.match(/<h2>Service contact<\/h2>/g) || []).length, 1);
  assert.equal(
    (html.match(/Your local information, not manufacturer records\./g) || [])
      .length,
    1,
  );
  assert.match(html, /data-service-edit/);
  assert.match(html, /Open Audi Connect configuration/);
  assert.doesNotMatch(html, /<h2>Service preferences<\/h2>/);
  assert.doesNotMatch(html, /<h2>Manage service details<\/h2>/);
  panel.serviceDraft = { dealer_name: "Audi", dealer_city: "Brussels" };
  panel.render();
  html = panel.shadowRoot.innerHTML;
  assert.match(html, /data-service-field="dealer_city" value="Brussels"/);
  assert.doesNotMatch(html, /data-service-edit/);
  assert.doesNotMatch(html, /class="status-value">Brussels<\/span>/);
  panel._hass.user.is_admin = false;
  assert.doesNotMatch(panel.serviceHTML(), /data-service-field/);
  assert.match(panel.serviceHTML(), /Brussels/);
  panel.serviceDraft = null;
  panel._hass.states["sensor.dealer"].attributes.configured = false;
  assert.match(panel.serviceHTML(), /data-details/);
  panel._hass.user.is_admin = true;
  assert.match(panel.serviceHTML(), /data-service-edit/);
  panel._hass.user.is_admin = false;
  panel.current().entities = panel
    .current()
    .entities.filter((row) => row.key !== "sensor.local_dealer");
  assert.equal(panel.serviceHTML(), "");
  panel._hass.user.is_admin = true;
  assert.match(panel.serviceHTML(), /Open Audi Connect configuration/);
  assert.doesNotMatch(panel.serviceHTML(), /data-service-edit/);
});

test("trip row combines recorded distance, electricity and fuel", () => {
  const { panel } = fixture();
  const graph = panel.tripRows([
    {
      timestamp: "2026-11-27T10:00:00Z",
      mileage: 12,
      totalElectricConsumption: 0,
      totalFuelConsumption: 1.4,
    },
  ]);
  assert.match(graph, /12 km/);
  assert.match(graph, /0 kWh/);
  assert.match(graph, /1.4 L/);
  assert.equal((graph.match(/<tr>/g) || []).length, 1);
  assert.doesNotMatch(
    panel.tripRows([{ timestamp: "2026-11-27T10:00:00Z", mileage: 12 }]),
    /kWh/,
  );
});

test("unrelated registry update preserves authorized drafts and archive after revalidation", async () => {
  const { panel, calls } = fixture();
  panel.drafts.set(target.entity_id, "90");
  const archive = { total: 1, trips: [{ mileage: 12 }] };
  panel.archive = archive;
  panel.hass = { ...panel._hass, entities: {} };
  assert.equal(panel.current(), undefined);
  await panel.run(lock, "unlock");
  await Promise.resolve();
  assert.equal(calls.length, 1);
  assert.equal(panel.drafts.get(target.entity_id), "90");
  assert.equal(panel.archive, archive);
  assert.equal(panel.current().device_id, "device");
});

test("reported timer variants from native alternate entities are visible without writes", () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.charging_state",
    entity_id: "sensor.charge",
    name: "Charging",
    control: false,
  });
  panel._hass.states["sensor.charge"] = {
    state: "ready",
    attributes: {
      charging_timers: {
        data: {
          items: [
            {
              enabled: true,
              departure_time_local: "08:00",
              repetition_days: ["monday", "friday"],
              climatisation: true,
              preferred_charging_times: {
                items: [
                  {
                    start_time_local: "01:00",
                    end_time_local: "05:00",
                    enabled: false,
                  },
                ],
                received_count: 2,
                normalized_count: 1,
                truncated: false,
                all_items_recognized: false,
              },
            },
          ],
          received_count: 1,
        },
        vehicle_freshness: "stale_last_known",
      },
    },
  };
  panel.tab = "Charging";
  const html = panel.timersHTML();
  for (const value of [
    "08:00",
    "Monday, Friday",
    "Climate on departure",
    "Preferred charging window",
    "01:00",
    "05:00",
    "Disabled",
    "Last known",
    "Some schedule details could not be interpreted.",
  ])
    assert.ok(html.includes(value), value);
  assert.equal(calls.length, 0);
  panel.current().entities.push({
    key: "sensor.climatisation_timer_enabled_count",
    entity_id: "sensor.climate_timers",
    name: "Timers",
    control: false,
  });
  panel._hass.states["sensor.climate_timers"] = {
    state: "1",
    attributes: {
      climate_timers: {
        data: { items: [{ target_time_local: "06:30", enabled: true }] },
      },
    },
  };
  panel.tab = "Climate";
  assert.match(panel.timersHTML(), /06:30/);
});

test("overview keeps freshness concise and retains measurement capture for details", () => {
  const { panel } = fixture();
  panel._hass.states["sensor.model"].attributes.presentation_source =
    "ha_registry_last_known";
  panel._hass.states["sensor.model"].attributes.identity_restored = true;
  panel._hass.states["lock.audi"].attributes.vehicle_captured =
    "2026-11-27T08:00:00Z";
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /Last known registry identity/);
  assert.match(panel.shadowRoot.innerHTML, /Newest vehicle measurement/);
  assert.ok(
    panel
      .observationLabel(panel._hass.states["lock.audi"], true)
      .includes("2026"),
  );
  assert.ok(
    !panel.observationLabel(panel._hass.states["lock.audi"]).includes("2026"),
  );
});

test("maintenance and native integration health expose actual reported quality", () => {
  const { panel } = fixture();
  panel.current().entities.push(
    {
      key: "sensor.service_overview",
      entity_id: "sensor.service",
      name: "Service",
      control: false,
    },
    {
      key: "binary_sensor.integration_problem",
      entity_id: "binary_sensor.problem",
      name: "Integration problem",
      control: false,
    },
  );
  panel._hass.states["sensor.service"] = {
    state: "due_soon",
    attributes: { vehicle_freshness: "stale_last_known" },
  };
  panel._hass.states["binary_sensor.problem"] = { state: "on", attributes: {} };
  assert.match(panel.statusRows(), /Last known/);
  assert.match(panel.statusRows(), /Integration status/);
});

test("registry reconciliation keeps other authorized edits but discards revoked control", async () => {
  const { panel } = fixture();
  panel.drafts.set(target.entity_id, "90");
  panel.drafts.set(lock.entity_id, "locked");
  const changed = {
    ...panel.current(),
    entities: [{ ...lock, control: false }, target, model],
  };
  panel._hass.callWS = async () => ({
    vehicles: [changed],
    labels: panelLabels,
  });
  panel.hass = { ...panel._hass, entities: {} };
  assert.equal(panel.current(), undefined);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(panel.current().device_id, "device");
  assert.equal(panel.drafts.get(target.entity_id), "90");
  assert.equal(panel.drafts.has(lock.entity_id), false);
});

test("access groups native door and window status without duplicate generic cards", () => {
  const { panel } = fixture();
  for (const [key, id, name, state] of [
    [
      "binary_sensor.left_front_door_open",
      "binary_sensor.door",
      "Left front door",
      "on",
    ],
    [
      "binary_sensor.right_rear_window_open",
      "binary_sensor.window",
      "Right rear window",
      "unknown",
    ],
    ["binary_sensor.trunk_open", "binary_sensor.trunk", "Trunk", "off"],
  ]) {
    panel.current().entities.push({ key, entity_id: id, name, control: false });
    panel._hass.states[id] = {
      state,
      attributes: { vehicle_freshness: "stale_last_known" },
    };
  }
  panel.tab = "Access & Security";
  panel.render();
  const html = panel.shadowRoot.innerHTML;
  assert.match(html, /Left front door/);
  assert.match(html, /Right rear window/);
  assert.match(html, /Other openings and security/);
  assert.equal(
    (html.match(/data-entity="binary_sensor.door"/g) || []).length,
    1,
  );
  assert.match(html, /Last known/);
});

test("period query scopes archive and exports preserve zero, missing and fixed CSV columns", async () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.trip_history",
    entity_id: "sensor.archive",
    name: "Archive",
    control: false,
  });
  panel._hass.callWS = async (msg) => {
    calls.push(msg);
    return {
      total: 2,
      offset: msg.offset,
      trips: [],
      start_date: msg.start_date,
      end_date: msg.end_date,
      metrics: {
        mileage: { sum: 42, reported_count: 2 },
        totalFuelConsumption: { sum: 0, reported_count: 1 },
      },
      efficiency: {
        totalElectricConsumption: {
          per_100_km: null,
          distance_km: 0,
          reported_count: 0,
        },
        totalFuelConsumption: {
          per_100_km: 0,
          distance_km: 16,
          reported_count: 1,
        },
      },
    };
  };
  panel.tripPeriod = { start_date: "2026-11-01", end_date: "2026-12-01" };
  await panel.trips();
  assert.equal(calls[0].start_date, "2026-11-01");
  assert.equal(calls[0].end_date, "2026-12-01");
  assert.match(panel.archiveHTML(), /1 \/ 2 reported/);
  assert.match(panel.archiveHTML(), /0 L/);
  assert.match(panel.archiveHTML(), /0 L\/100 km/);
  assert.match(panel.archiveHTML(), /16 km/);
  assert.doesNotMatch(panel.archiveHTML(), /kWh\/100 km/);
  assert.match(panel.archiveHTML(), /Export CSV/);
  assert.match(
    panel.tripCSV([
      {
        timestamp: "2026-11-01T00:00:00Z",
        mileage: 0,
        totalFuelConsumption: 1.2,
      },
    ]),
    /2026-11-01T00:00:00Z,0,,1.2,,,/,
  );
  assert.doesNotMatch(
    panel.tripCSV([{ timestamp: "=malicious()", mileage: 1 }]),
    /malicious/,
  );
  panel.tripPeriod = { start_date: "2026-12-01", end_date: "2026-11-01" };
  await panel.trips();
  assert.equal(calls.length, 1);
});

test("offline scope immediately hides state and rejects command and restores only after revalidation", async () => {
  const { panel, calls } = fixture();
  panel.hass = { ...panel._hass, connected: false };
  assert.equal(panel.current(), undefined);
  assert.match(panel.shadowRoot.innerHTML, /Connection lost/);
  await panel.run(lock, "unlock");
  assert.equal(calls.length, 0);
  panel.hass = { ...panel._hass, connected: true };
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(panel.current());
  assert.equal(calls.length, 1);
});

test("refresh actions are distinct from view refresh and remain native", async () => {
  const { panel, calls } = fixture();
  for (const [key, id] of [
    ["button.v3_refresh_cloud", "button.cloud"],
    ["button.refresh_vehicle_data", "button.vehicle"],
    ["button.wake_vehicle_modern", "button.wake"],
  ]) {
    panel
      .current()
      .entities.push({ key, entity_id: id, name: key, control: true });
    panel._hass.states[id] = { state: "unknown", attributes: {} };
  }
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /Update vehicle data/);
  assert.doesNotMatch(
    panel.shadowRoot.innerHTML,
    /Refreshing this view does not contact Audi/,
  );
  for (const key of ["button.cloud", "button.vehicle", "button.wake"])
    assert.ok(panel.shadowRoot.innerHTML.includes('data-entity="' + key + '"'));
  assert.equal(calls.length, 0);
  await panel.run(panel.row("button.refresh_vehicle_data"), "press");
  assert.equal(calls.length, 1);
  assert.equal(calls[0][2].entity_id, "button.vehicle");
});

test("service settings save only changed fields, retaining native concurrent changes", async () => {
  const { panel, calls } = fixture();
  panel._hass.user.is_admin = true;
  panel.current().entities.push({
    key: "sensor.local_dealer",
    entity_id: "sensor.dealer",
    name: "Dealer",
    control: false,
  });
  panel._hass.callWS = async (msg) => {
    calls.push(msg);
    return {
      settings: {
        dealer_name: msg.updates?.dealer_name || "Old",
        dealer_city: "Updated elsewhere",
      },
    };
  };
  await panel.serviceDetails();
  panel.serviceDraft.dealer_name = "New";
  await panel.serviceDetails(true);
  assert.deepEqual(Object.keys(calls[1].updates), ["dealer_name"]);
  assert.equal(panel.serviceDraft.dealer_city, "Updated elsewhere");
});

test("climate alias fills only missing native direction", () => {
  const { panel } = fixture();
  const climate = {
    key: "climate.climatisation",
    entity_id: "climate.cabin",
    name: "Cabin",
    control: true,
  };
  const alias = {
    key: "switch.climate_quick_control",
    entity_id: "switch.quick",
    name: "Climate power",
    control: true,
  };
  panel.current().entities.push(climate, alias);
  panel._hass.states[climate.entity_id] = {
    state: "off",
    attributes: { start_enabled: true, stop_enabled: false },
  };
  panel._hass.states[alias.entity_id] = {
    state: "off",
    attributes: { control_actions: { start: true, stop: true } },
  };
  const choices = panel.climateActions(climate);
  assert.equal(choices.length, 2);
  assert.equal(choices[0].row.entity_id, climate.entity_id);
  assert.equal(choices[1].row.entity_id, alias.entity_id);
});

test("offline user switch cannot restore another user's private drafts", async () => {
  const { panel } = fixture();
  panel.drafts.set(target.entity_id, "95");
  panel.tripPeriod = { start_date: "2026-11-01" };
  panel.hass = { ...panel._hass, connected: false };
  panel.hass = { ...panel._hass, user: { id: "different", is_admin: false } };
  assert.equal(panel.drafts.size, 0);
  assert.equal(Object.keys(panel.tripPeriod).length, 0);
  assert.equal(panel.vehicles.length, 0);
});

test("archive pagination back to first page uses applied period not pending edits", async () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.trip_history",
    entity_id: "sensor.archive",
    name: "Archive",
    control: false,
  });
  panel.archive = {
    total: 60,
    offset: 25,
    start_date: "2026-11-01",
    end_date: "2026-12-01",
    trips: [],
  };
  panel.tripPeriod = { start_date: "2026-10-01" };
  panel._hass.callWS = async (msg) => {
    calls.push(msg);
    return {
      total: 60,
      offset: msg.offset,
      start_date: msg.start_date,
      end_date: msg.end_date,
      trips: [],
    };
  };
  await panel.trips(0, false, false, true);
  assert.equal(calls[0].start_date, "2026-11-01");
  assert.equal(calls[0].end_date, "2026-12-01");
  panel.tripLimit = 50;
  await panel.trips(0, false, false, true);
  assert.equal(calls[1].limit, 50);
  assert.equal(calls[1].start_date, "2026-11-01");
});

test("charging groups native profile and settings in the same domain without duplicate controls or requests", () => {
  const { panel, calls } = fixture();
  panel.current().entities.push(
    {
      key: "sensor.active_charging_profile_name",
      entity_id: "sensor.profile",
      name: "Active charging profile",
      control: false,
    },
    {
      key: "sensor.charging_current_limit_a",
      entity_id: "sensor.current",
      name: "Charging current",
      control: false,
    },
  );
  panel._hass.states["sensor.profile"] = {
    state: "Home",
    attributes: { vehicle_freshness: "stale_last_known" },
  };
  panel._hass.states["sensor.current"] = {
    state: "unknown",
    attributes: {},
  };
  panel.tab = "Charging";
  panel.render();
  const html = panel.shadowRoot.innerHTML;
  assert.match(html, /class="charge-settings"/);
  assert.match(html, /Active charging profile/);
  assert.match(html, /Home/);
  assert.match(html, /Last known/);
  assert.match(html, /Charging current/);
  assert.equal(
    (html.match(/data-entity="number.audi" data-save/g) || []).length,
    1,
  );
  assert.equal((html.match(/class="charge-settings"/g) || []).length, 1);
  assert.equal(calls.length, 0);
});

test("domain presentation formats recorded consumption without changing raw data", () => {
  const { panel } = fixture();
  panel._hass.language = "en";
  const trip = {
    timestamp: "2026-11-27T10:00:00Z",
    totalElectricConsumption: 4.469999999999995,
  };
  const html = panel.tripRows([trip]);
  assert.match(html, /4.47 kWh/);
  assert.doesNotMatch(html, /999999/);
  assert.equal(trip.totalElectricConsumption, 4.469999999999995);
});

test("historical request is not presented as a currently awaiting operation", () => {
  const { panel } = fixture();
  panel._hass.states["number.audi"].attributes.command_status =
    "accepted_unconfirmed";
  panel._hass.states["number.audi"].attributes.command_requested_at =
    "2026-11-19T18:00:00Z";
  const html = panel.domainRows("Settings", [target], true);
  assert.match(html, /Unconfirmed/);
  assert.doesNotMatch(html, /Last request|vehicle result unconfirmed/);
  assert.doesNotMatch(html, /awaiting vehicle/);
  assert.equal((html.match(/data-save/g) || []).length, 1);
});

test("journey groups place inspection and oil change in their own maintenance context", () => {
  const { panel, calls } = fixture();
  for (const [key, id, name] of [
    ["sensor.service_inspection_time", "sensor.inspection", "Inspection time"],
    ["sensor.oil_change_distance", "sensor.oil", "Oil distance"],
  ]) {
    panel.current().entities.push({ key, entity_id: id, name, control: false });
    panel._hass.states[id] = { state: "227", attributes: {} };
  }
  panel.tab = "Service & Health";
  panel.render();
  const html = panel.shadowRoot.innerHTML;
  assert.match(html, /<h2>Inspection<\/h2>/);
  assert.match(html, /<h2>Oil change<\/h2>/);
  assert.equal(
    (html.match(/data-entity="sensor.inspection"/g) || []).length,
    1,
  );
  assert.equal(calls.length, 0);
});

test("manufacturer identity presents independent model year capture without duplicated identity panels", () => {
  const { panel } = fixture();
  panel._hass.language = "en";
  Object.assign(panel._hass.states["sensor.model"].attributes, {
    presentation_source: "manufacturer",
    identity_observed_at: "2025-01-12T10:00:00Z",
    model_year: "2022",
    year_observed_at: "2026-01-12T10:00:00Z",
  });
  panel.tab = "Vehicle & Documents";
  panel.render();
  const html = panel.shadowRoot.innerHTML;
  assert.match(html, /Manufacturer identity/);
  assert.match(html, /2025/);
  assert.match(html, /2026/);
  assert.match(html, /2022/);
  assert.equal((html.match(/data-entity="sensor.model"/g) || []).length, 3);
  delete panel._hass.states["sensor.model"].attributes.year_observed_at;
  assert.match(
    panel.identityDetails(panel.reading("sensor.model"), new Set()),
    /Capture time unknown/,
  );
});

test("maintenance links distinguish external records from synchronized history across locales", () => {
  const { panel } = fixture();
  panel._hass.language = "en-US";
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/");
  const html = panel.officialDocuments(true);
  assert.match(html, /not synchronized maintenance history/);
  assert.match(html, /https:\/\/my.audi.com\//);
  assert.doesNotMatch(html, /eu-data-act/);
  assert.doesNotMatch(html, /vin=/i);
  assert.equal(panel.manualURL().includes("en_GB"), false);
});

test("independent model year stays visible without a confirmed model", () => {
  const { panel, calls } = fixture();
  panel._hass.states["sensor.model"] = {
    state: "unknown",
    attributes: {
      model_year: "2022",
      year_operation: "graphql.inventory.vehicleList",
      year_observed_at: "2026-01-12T10:00:00Z",
    },
  };
  panel.tab = "Vehicle & Documents";
  panel.render();
  const html = panel.shadowRoot.innerHTML;
  assert.match(html, /Manufacturer identity/);
  assert.match(html, /2022/);
  assert.match(html, /Identity not confirmed/);
  assert.equal((html.match(/data-entity="sensor.model"/g) || []).length, 3);
  const state = panel._hass.states["sensor.model"];
  state.state = "unavailable";
  assert.equal(panel.identityDetails(state, new Set()), "");
  assert.equal(calls.length, 0);
});

test("read-only rows remain details even with HA control permission", () => {
  const { panel, calls } = fixture();
  panel._hass.language = "en";
  const html = panel.domainRow({ ...model, control: true }, true);
  assert.match(html, /data-details/);
  assert.match(html, /class="status-row"/);
  assert.doesNotMatch(html, /Control \/ edit|data-save/);
  assert.match(panel.domainRow(target, true), /Control \/ edit/);
  assert.equal(calls.length, 0);
});

test("German OEM tokens use local fallback without overriding native translations", () => {
  const { panel } = fixture();
  panel._hass.language = "de";
  panel._hass.formatEntityState = (state) => state.state;
  assert.equal(
    panel.display({ state: "manual", attributes: {} }),
    panelLabels.manual[2],
  );
  assert.notEqual(panelLabels.manual[2], "manual");
  assert.equal(
    panel.display({ state: "notReadyForCharging", attributes: {} }),
    "Nicht ladebereit",
  );
  for (const [state, expected] of [
    ["hybrid", "Hybrid"],
    ["operational", "Betriebsbereit"],
    ["delayed", "Verzögert"],
    ["Ready", "Bereit"],
    ["green", "Grün"],
    ["closed", "Geschlossen"],
    ["Closed", "Geschlossen"],
    ["chargePurposeReachedAndNotConservationCharging", "Ladeziel erreicht"],
  ]) {
    assert.equal(panel.display({ state, attributes: {} }), expected);
  }
  panel._hass.formatEntityState = () => "Native Übersetzung";
  assert.equal(
    panel.display({ state: "manual", attributes: {} }),
    "Native Übersetzung",
  );
  panel._hass.formatEntityState = (state) => state.state;
  assert.equal(
    panel.display({ state: "Q5 TFSI e", attributes: {} }),
    "Q5 TFSI e",
  );
});

test("expanded native trip metrics are compact and remain read only", () => {
  const { panel, calls } = fixture();
  const row = {
    key: "sensor.shortterm_trip_distance",
    entity_id: "sensor.trip_distance",
    name: "Distance",
    control: true,
  };
  panel._hass.states[row.entity_id] = {
    state: "23",
    attributes: { unit_of_measurement: "km" },
  };
  const used = new Set();
  panel.tab = "Trips & Consumption";
  const html = panel.journeyGroups([row], used);
  assert.match(html, /trip-summary/);
  assert.match(html, /23 km/);
  assert.match(html, /data-details/);
  assert.doesNotMatch(html, /data-save|Control \/ edit/);
  assert.equal(used.has(row.entity_id), true);
  assert.equal(calls.length, 0);
});

test("manufacturer wording is cleaned only for presentation", () => {
  const { panel } = fixture();
  const raw = "Audi Q5 TFSI e 55 TFSI e quattro 270(367) kW(PS) S tronic";
  const state = {
    state: raw,
    attributes: { presentation_source: "manufacturer" },
  };
  assert.equal(
    panel.modelLabel(state),
    "Audi Q5 55 TFSI e quattro 270 kW (367 PS) S tronic",
  );
  assert.equal(state.state, raw);
  assert.equal(panel.modelLabel({ state: raw, attributes: {} }), raw);
});

test("clicking native entity values opens Home Assistant more-info only", () => {
  const { panel, calls } = fixture();
  panel.tab = "Vehicle & Documents";
  panel.render();
  assert.match(
    panel.identityDetails(panel.reading("sensor.model"), new Set()),
    /<button class="status-row" data-entity="sensor.model" data-details>/,
  );
  for (const row of [model, lock, target]) {
    panel.click({
      target: {
        closest: () => ({ dataset: { entity: row.entity_id, details: "" } }),
      },
    });
    assert.equal(panel.event.type, "hass-more-info");
    assert.equal(panel.event.detail.entityId, row.entity_id);
  }
  assert.equal(calls.length, 0);
  panel.event = null;
  panel.click({
    target: {
      closest: () => ({ dataset: { entity: "sensor.other", details: "" } }),
    },
  });
  assert.equal(panel.event, null);
});

test("selected authorized vehicle manual uses Base64 VIN and HA locale", () => {
  const { panel, calls } = fixture();
  const vin = "WAUZZZ4M0MD123456";
  panel.current().vin = vin.toLowerCase();
  panel._hass.user.is_admin = true;
  for (const [language, locale] of [
    ["nl-BE", "nl_NL"],
    ["en", "en_GB"],
    ["fr-BE", "fr_FR"],
    ["de-AT", "de_DE"],
  ]) {
    panel._hass.language = language;
    const url = new URL(panel.manualURL());
    assert.equal(url.origin, "https://ownersmanual.audi.com");
    assert.equal(url.pathname, "/web/rdw/start");
    assert.equal(atob(url.searchParams.get("cid")), vin);
    assert.equal(url.searchParams.get("language"), locale);
    assert.equal(url.searchParams.get("origin"), "GPSR");
    for (const maintenance of [true, false]) {
      assert.match(
        panel.officialDocuments(maintenance),
        /\/web\/rdw\/start\?cid=/,
      );
    }
  }
  const html = panel.identityDetails(panel.reading("sensor.model"), new Set());
  assert.match(html, new RegExp(vin));
  assert.match(panel.identityDetails(undefined, new Set()), new RegExp(vin));
  panel.current().vin = "invalid";
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/home/de_DE");
  panel.current().vin = vin;
  panel._hass.language = "en-US";
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/");
  panel._hass.language = "nl_BE";
  panel._hass.user.is_admin = false;
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/home/nl_NL");
  assert.doesNotMatch(
    panel.identityDetails(panel.reading("sensor.model"), new Set()),
    new RegExp(vin),
  );
  panel._hass.user.is_admin = true;
  panel.revalidating = true;
  assert.equal(panel.manualURL(), "https://ownersmanual.audi.com/home/nl_NL");
  assert.equal(calls.length, 0);
});

test("public model reference is scoped, localized and separate from live data", () => {
  const { panel, calls } = fixture();
  const state = panel._hass.states["sensor.model"];
  state.state = "Audi Q8 TFSI e 55 TFSI e quattro 290(394) kW(PS) tiptronic";
  state.attributes = {
    presentation_source: "manufacturer",
    model_year: "2025",
  };
  panel._hass.language = "nl_BE";
  panel.tab = "Vehicle & Documents";
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /Fabrikantspecificaties/);
  assert.match(panel.shadowRoot.innerHTML, /25,9 kWh/);
  assert.match(panel.shadowRoot.innerHTML, /22 kWh/);
  assert.match(panel.shadowRoot.innerHTML, /7,4 kW/);
  assert.match(panel.shadowRoot.innerHTML, /225 min/);
  assert.match(panel.shadowRoot.innerHTML, /geen gemeten voertuiggegevens/);
  assert.match(panel.shadowRoot.innerHTML, /Hybrid_NL\.pdf/);
  assert.match(panel.officialDocuments(true), /Hybrid_NL\.pdf/);
  for (const [language, code] of [
    ["fr-BE", "FR"],
    ["de-AT", "DE"],
    ["en-GB", "EN"],
    ["es", "EN"],
    ["constructor", "EN"],
  ]) {
    panel._hass.language = language;
    assert.ok(panel.officialDocuments().includes("Hybrid_" + code + ".pdf"));
  }
  state.state = "Audi Q8 SUV TFSI e 55 TFSI e quattro tiptronic";
  state.attributes.identity_restored = true;
  panel._hass.language = "nl_BE";
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /25,9 kWh/);
  assert.match(panel.shadowRoot.innerHTML, /Bratislava, Slowakije/);
  assert.match(panel.shadowRoot.innerHTML, /Assemblageplaats modelreeks/);
  assert.match(panel.shadowRoot.innerHTML, /profile-of-location-14530/);
  assert.match(panel.shadowRoot.innerHTML, /Hybrid_NL\.pdf/);
  state.state = "Audi Q8 SUV 55 TFSI e quattro tiptronic";
  assert.ok(panel.publicReferenceHTML());
  state.state = "Audi Q8 60 TFSI e quattro";
  assert.ok(panel.publicReferenceHTML());
  for (const name of [
    "Audi Q8",
    "Audi Q8 e-tron",
    "Audi Q8 SUV 55 TFSI quattro tiptronic",
    "Audi Q8 SUV 55 TFSI e quattro tiptronic unknown",
    "Audi Q7 55 TFSI e quattro",
    "unknown",
    "unavailable",
  ]) {
    state.state = name;
    assert.equal(panel.publicReferenceHTML(), "");
    assert.doesNotMatch(panel.officialDocuments(), /Hybrid_.*\.pdf/);
  }
  state.state = "Audi Q8 55 TFSI e quattro";
  for (const year of ["2024", "2022", "2026", ""]) {
    state.attributes.model_year = year;
    assert.equal(panel.publicReferenceHTML(), "");
  }
  state.attributes.model_year = "2025";
  state.attributes.presentation_source = "ha_registry_last_known";
  assert.equal(panel.publicReferenceHTML(), "");
  state.attributes.presentation_source = "manufacturer";
  panel.current().entities = [lock, target];
  assert.equal(panel.publicReferenceHTML(), "");
  panel.current().entities.push(model);
  panel._hass.connected = false;
  assert.equal(panel.publicReferenceHTML(), "");
  panel._hass.connected = true;
  panel.revalidating = true;
  assert.equal(panel.publicReferenceHTML(), "");
  assert.equal(calls.length, 0);
});

test("HA menu works independently of vehicle data and emits no API call", () => {
  const { panel, calls } = fixture();
  panel.vehicles = [];
  panel.render();
  assert.match(panel.shadowRoot.innerHTML, /data-ha-menu/);
  panel.click({ target: { closest: () => ({ dataset: { haMenu: "" } }) } });
  assert.equal(panel.event.type, "hass-toggle-menu");
  assert.equal(calls.length, 0);
});

test("trip preferences convert rates and totals without changing exports", () => {
  const { panel, calls } = fixture();
  panel._hass.language = "en";
  panel.tab = "Trips & Consumption";
  const trip = {
    timestamp: "2026-11-27T10:00:00Z",
    mileage: 100,
    totalFuelConsumption: 5,
    totalElectricConsumption: 20,
    averageFuelConsumption: 5,
    averageElectricEngineConsumption: 20,
    startMileage: 1000,
    overallMileage: 1100,
  };
  const csv = panel.tripCSV([trip]);
  assert.match(panel.tripRows([trip]), /5 L\/100 km/);
  panel.setTripUnit("fuel", "km/L");
  panel.setTripUnit("electric", "km/kWh");
  assert.match(panel.tripRows([trip]), /20 km\/L/);
  assert.match(panel.tripRows([trip]), /5 km\/kWh/);
  assert.match(panel.tripRows([trip]), /1,100 km/);
  const state = { state: "5", attributes: { unit_of_measurement: "L/100 km" } };
  assert.equal(
    panel.tripEntityValue(
      { key: "sensor.last_trip_average_fuel_consumption" },
      state,
    ),
    "20 km/L",
  );
  assert.equal(panel.tripValue(0, "L/100 km"), "No fuel consumed");
  assert.equal(panel.tripValue(0, "L"), "0 L");
  assert.equal(panel.tripValue(null, "L/100 km"), "—");
  panel.setTripUnit("fuel", "mpg US");
  assert.equal(panel.tripValue(5, "L/100 km"), "47.043 mpg US");
  assert.equal(panel.tripValue(3.785411784, "L"), "1 gal US");
  panel.setTripUnit("fuel", "mpg UK");
  assert.equal(panel.tripValue(5, "L/100 km"), "56.496 mpg UK");
  assert.equal(panel.tripValue(4.54609, "L"), "1 gal UK");
  panel.setTripUnit("electric", "mi/kWh");
  assert.equal(panel.tripValue(20, "kWh/100 km"), "3.107 mi/kWh");
  const totals = panel.archiveTotals({
    total: 1,
    metrics: {
      totalFuelConsumption: { sum: 5, reported_count: 1 },
      totalElectricConsumption: { sum: 20, reported_count: 1 },
    },
    efficiency: {
      totalFuelConsumption: {
        per_100_km: 5,
        distance_km: 100,
        reported_count: 1,
      },
      totalElectricConsumption: {
        per_100_km: 20,
        distance_km: 100,
        reported_count: 1,
      },
    },
  });
  assert.match(totals, /56.496 mpg UK/);
  assert.match(totals, /3.107 mi\/kWh/);
  assert.match(totals, /1.1 gal UK/);
  for (const scope of ["shortterm_trip", "longterm_trip"])
    assert.equal(
      panel.tripEntityValue(
        { key: "sensor." + scope + "_average_fuel_consumption" },
        state,
      ),
      "56.496 mpg UK",
    );
  assert.equal(panel.tripCSV([trip]), csv);
  assert.equal(calls.length, 0);
  panel._hass.user.id = "other-user";
  panel._hass.config = { unit_system: { length: "mi" } };
  assert.equal(panel.tripUnits().fuel, "mpg US");
  assert.equal(panel.tripUnits().electric, "mi/kWh");
});

test("native access details reuse summary attributes without duplicating entities", () => {
  const { panel, calls } = fixture();
  panel._hass.language = "de";
  const summary = {
    key: "sensor.door_status",
    entity_id: "sensor.doors",
    name: "Doors",
    control: false,
  };
  const door = {
    key: "binary_sensor.left_front_door_open",
    entity_id: "binary_sensor.door",
    name: "Left front door",
    control: false,
  };
  panel.current().entities.push(summary, door);
  panel._hass.states[summary.entity_id] = {
    state: "stale",
    attributes: {
      components: { frontLeft: "closed", frontRight: "open" },
      api_family: "cariad",
      vehicle_freshness: "stale",
      vehicle_captured: "2026-11-27T10:00:00Z",
    },
  };
  panel._hass.states[door.entity_id] = { state: "off", attributes: {} };
  const html = panel.accessStatus([summary, door]).html;
  assert.match(html, /Vorne rechts/);
  assert.notEqual(panelLabels.open[2], "Open");
  assert.ok(html.includes(panelLabels.open[2]));
  assert.match(html, /cariad/);
  assert.doesNotMatch(html, /Vorne links/);
  assert.equal(
    (html.match(/data-entity="binary_sensor.door"/g) || []).length,
    1,
  );
  assert.match(html, /data-entity="sensor.doors"/);
  assert.equal(calls.length, 0);
});

test("zero consumption remains distinct from missing data in every trip unit", () => {
  const { panel, calls } = fixture();
  panel._hass.language = "en";
  panel.tab = "Trips & Consumption";
  const trip = {
    timestamp: "2026-11-27T10:00:00Z",
    mileage: 100,
    totalFuelConsumption: 0,
    totalElectricConsumption: 0,
    averageFuelConsumption: 0,
    averageElectricEngineConsumption: 0,
  };
  const csv = panel.tripCSV([trip]);
  const totals = {
    total: 1,
    metrics: {
      totalFuelConsumption: { sum: 0, reported_count: 1 },
      totalElectricConsumption: { sum: 0, reported_count: 1 },
    },
    efficiency: {
      totalFuelConsumption: {
        per_100_km: 0,
        distance_km: 100,
        reported_count: 1,
      },
      totalElectricConsumption: {
        per_100_km: 0,
        distance_km: 100,
        reported_count: 1,
      },
    },
  };
  for (const [kind, rate, units, zero] of [
    [
      "fuel",
      "L/100 km",
      ["L/100 km", "km/L", "mpg US", "mpg UK"],
      "No fuel consumed",
    ],
    [
      "electric",
      "kWh/100 km",
      ["kWh/100 km", "km/kWh", "mi/kWh"],
      "No electricity consumed",
    ],
  ]) {
    for (const unit of units) {
      panel.setTripUnit(kind, unit);
      const expected = unit === rate ? "0 " + rate : zero;
      assert.equal(panel.tripValue(0, rate), expected);
      assert.equal(panel.tripValue(null, rate), "—");
      assert.equal(panel.tripValue(undefined, rate), "—");
      assert.ok(panel.tripRows([trip]).includes(expected));
      assert.ok(panel.archiveTotals(totals).includes(expected));
      for (const scope of ["last_trip", "shortterm_trip", "longterm_trip"])
        assert.equal(
          panel.tripEntityValue(
            { key: "sensor." + scope + "_average_" + kind + "_consumption" },
            { state: "0", attributes: { unit_of_measurement: rate } },
          ),
          expected,
        );
      assert.ok(
        !panel
          .tripRows([{ timestamp: trip.timestamp, mileage: 100 }])
          .includes(zero),
      );
    }
  }
  assert.equal(panel.tripCSV([trip]), csv);
  assert.equal(calls.length, 0);
});

test("daily controls use native selection and permit STOP during a pending START", async () => {
  const { panel, calls } = fixture();
  const row = {
    key: "switch.charging",
    entity_id: "switch.charging",
    name: "Charging",
    control: true,
  };
  panel.current().entities.push(row);
  const state = {
    state: "off",
    attributes: {
      on_enabled: true,
      off_enabled: true,
      state_source: "vehicle",
      vehicle_freshness: "fresh",
    },
  };
  panel._hass.states[row.entity_id] = state;
  assert.equal(panel.actionSelection(row, "turn_off"), "active");
  assert.equal(panel.actionSelection(row, "turn_on"), "");
  state.state = "on";
  state.attributes.state_is_optimistic = true;
  assert.equal(panel.actionSelection(row, "turn_on"), "requested");
  assert.equal(panel.display(state), "Requested");
  state.attributes.state_is_optimistic = false;
  state.attributes.vehicle_freshness = "stale";
  assert.equal(panel.actionSelection(row, "turn_on"), "");
  let finish;
  panel._hass.callService = async (...args) => {
    calls.push(args);
    if (args[1] === "turn_on")
      await new Promise((resolve) => (finish = resolve));
  };
  const start = panel.run(row, "turn_on");
  await panel.run(row, "turn_on");
  await panel.run(row, "turn_off");
  assert.deepEqual(
    calls.map((args) => args[1]),
    ["turn_on", "turn_off"],
  );
  finish();
  await start;
  assert.equal(panel.entityBusy(row), false);
  assert.equal(panel.routineAction(row, "turn_on"), true);
  assert.equal(panel.routineAction(lock, "unlock"), false);
  assert.equal(
    panel.routineAction({ key: "button.start_window_heating_modern" }, "press"),
    true,
  );
  assert.equal(
    panel.routineAction({ key: "button.stop_window_heating_modern" }, "press"),
    true,
  );
});

test("last trip uses one native summary in journey order with localized units", () => {
  const { panel, calls } = fixture();
  panel._hass.language = "en";
  const values = [
    ["fuel_consumption", "4", "L"],
    ["average_fuel_consumption", "8", "L/100 km"],
    ["average_speed", "61", "km/h"],
    ["distance", "49", "km"],
    ["duration", "48", "min"],
    ["electric_consumption", "4.36", "kWh"],
    ["average_electric_consumption", "8.9", "kWh/100 km"],
    ["", "2026-11-30T16:14:00Z", null],
  ];
  const rows = values.map(([suffix, state, unit]) => {
    const key = "sensor.last_trip" + (suffix ? "_" + suffix : "");
    panel._hass.states[key] = {
      state,
      attributes: { unit_of_measurement: unit },
    };
    return { key, entity_id: key, name: key, control: false };
  });
  const used = new Set();
  panel.setTripUnit("fuel", "km/L");
  const html = panel.lastTrip(rows, used);
  assert.equal((html.match(/<h2>Last trip<\/h2>/g) || []).length, 1);
  assert.ok(html.indexOf("49 km") < html.indexOf("48 min"));
  assert.ok(html.indexOf("48 min") < html.indexOf("61 km/h"));
  assert.ok(html.indexOf("4.36 kWh") < html.indexOf("4 L"));
  assert.match(html, /12.5 km\/L/);
  assert.equal(used.size, rows.length);
  assert.equal(calls.length, 0);
});

test("invalid or conflicting timer observations remain visible, never empty valid schedules", () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.charging_state",
    entity_id: "sensor.charge",
    name: "Charging",
    control: false,
  });
  const state = {
    state: "ready",
    attributes: {
      charging_timers: {
        data: null,
        verification: "invalid_value",
        vehicle_freshness: "unknown",
      },
    },
  };
  panel._hass.states["sensor.charge"] = state;
  panel.tab = "Charging";
  assert.match(panel.timersHTML(), /Charging schedules/);
  assert.match(
    panel.timersHTML(),
    /Schedules were returned but could not be interpreted/,
  );
  assert.doesNotMatch(panel.timersHTML(), /No schedules reported/);
  state.attributes.charging_timers = {
    data: { items: [], received_count: 0, all_items_recognized: false },
  };
  assert.doesNotMatch(panel.timersHTML(), /No schedules reported/);
  state.attributes.charging_timers.data.all_items_recognized = true;
  assert.match(panel.timersHTML(), /No schedules reported/);
  assert.equal(calls.length, 0);
});

test("Data Act charging and consumption details stay read-only and preserve capture identity", () => {
  const { panel, calls } = fixture();
  panel.current().entities.push({
    key: "sensor.data_act_status",
    entity_id: "sensor.data_act",
    name: "Data Act",
    control: false,
  });
  const capture = "2026-12-15T08:30:00Z";
  const attrs = {
    indexed_observations: {
      "profile_state_report.profiles.index_2.profile_id": {
        value: 17,
        captured: capture,
      },
      "profile_state_report.profiles.index_2.target_soc": {
        value: 80,
        captured: capture,
      },
      "profile_state_report.profiles.index_2.timers.index_0.activation_state": {
        value: false,
        captured: capture,
      },
      "timers.index_1.single.departure_date_time": {
        value: "2027-01-03T07:30:00+00:00",
        captured: null,
      },
      "doors.index_0.open": { value: true },
    },
    consumption_bands: {
      7: {
        value: 12.5,
        value_type: "CONSUMPTION_VALUE_TYPE_REAL",
        captured: capture,
      },
    },
  };
  panel._hass.states["sensor.data_act"] = {
    state: "connected",
    attributes: attrs,
  };
  panel.tab = "Charging";
  let html = panel.dataActDetailsHTML();
  assert.match(html, /Report slots are not profile or timer IDs/);
  assert.match(html, /profile Report slot 2/);
  assert.match(html, /80%/);
  assert.match(html, /Disabled/);
  assert.match(html, /Capture time unknown/);
  assert.doesNotMatch(html, /doors|data-service|data-action/);
  panel.tab = "Trips & Consumption";
  html = panel.dataActDetailsHTML();
  assert.match(html, /Reported band 7/);
  assert.match(html, /12.5/);
  assert.match(html, /Consumption unit not reported/);
  assert.doesNotMatch(html, /kWh|L\/100 km/);
  panel._hass.states["sensor.data_act"].state = "vehicle_access_denied";
  assert.equal(panel.dataActDetailsHTML(), "");
  assert.equal(calls.length, 0);
});
