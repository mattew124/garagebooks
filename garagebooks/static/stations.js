// Choosing petrol stations (the bank statement check): each row asks the server, one at a time, for the stations in
// its suburb and lists them to pick from; "Choose on map" opens one shared map to click the spot instead. The chosen
// point goes in the row's hidden `point_<n>` field.
(() => {
  const table = document.getElementById("station-groups");
  if (!table) return;
  const panel = document.getElementById("station-map-panel");
  let map = null, marker = null, mapRow = null;

  const text = (tag, value, attrs = {}) => {
    const el = document.createElement(tag);
    el.textContent = value;
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  };
  const choose = (row, point, how) => {
    row.querySelector("input[type=hidden]").value = point ? `${point[0]}, ${point[1]}` : "";
    row.querySelector(".chosen").textContent = point ? `Chosen ${how}: ${point[0].toFixed(6)}, ${point[1].toFixed(6)}` : "";
  };

  const showStations = (row, found) => {
    const box = row.querySelector(".choices");
    box.replaceChildren();
    const radio = (label, point, checked, link) => {
      const input = text("input", "", { type: "radio", name: `choice_${row.rowIndex}` });
      input.checked = checked;
      input.addEventListener("change", () => choose(row, point, "from the list"));
      const wrap = text("label", "");
      wrap.append(input, document.createTextNode(` ${label} `));
      if (link) wrap.append(text("a", "(on the map)", { href: link, target: "_blank", rel: "noopener noreferrer" }));
      wrap.append(document.createElement("br"));
      box.append(wrap);
    };
    const matching = found.stations.filter((s) => s.match);
    // Exactly one station by the retailer's name is the likely one: start with it chosen, to confirm.
    const start = matching.length === 1 && !row.querySelector("input[type=hidden]").value ? matching[0] : null;
    found.stations.slice(0, 8).forEach((s) => radio(`${s.name}${s.road ? `, ${s.road}` : ""}`, s.point, s === start, s.url));
    radio(found.stations.length ? "None of these" : "No petrol station found here", null, !start, null);
    if (start) choose(row, start.point, "from the list");
  };

  const lookup = async (row) => {
    const status = row.querySelector(".status");
    try {
      const url = `${table.dataset.lookup}?suburb=${encodeURIComponent(row.dataset.suburb)}&vendor=${encodeURIComponent(row.dataset.vendor)}`;
      const found = await (await fetch(url, { credentials: "same-origin" })).json();
      row.dataset.centre = JSON.stringify(found.centre);
      showStations(row, found);
    } catch (e) {
      status.textContent = "The stations couldn't be looked up. Choose on the map instead.";
    }
  };

  const openMap = (row) => {
    mapRow = row;
    row.querySelector("td:last-child").append(panel);
    panel.hidden = false;
    const centre = JSON.parse(row.dataset.centre || "null") || [-25, 134];
    if (!map) {
      map = L.map("station-map");
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19, attribution: "© OpenStreetMap contributors",
      }).addTo(map);
      map.on("click", (event) => {
        const point = [event.latlng.lat, event.latlng.lng];
        if (marker) marker.setLatLng(event.latlng);
        else marker = L.circleMarker(event.latlng, { radius: 9 }).addTo(map);
        mapRow.querySelectorAll("input[type=radio]").forEach((r) => { r.checked = false; });
        choose(mapRow, point, "on the map");
      });
    }
    map.setView(centre, row.dataset.centre ? 15 : 4);
    map.invalidateSize();
    if (marker) { marker.remove(); marker = null; }
  };

  const rows = [...table.tBodies[0].rows];
  rows.forEach((row) => row.querySelector(".pick-on-map").addEventListener("click", () => openMap(row)));
  (async () => { for (const row of rows) await lookup(row); })();
})();
