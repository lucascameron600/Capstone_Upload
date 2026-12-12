
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from pre_stan import one_osrm_route

import VARIABLES

#posterior means from the stan fit (written by stan/run_stan.py), keep matched with stan/station_params.csv
G = json.loads(Path('stan/global_params.json').read_text())
SIGMA = G['sigma']
NU = G['nu']
parameters = pd.read_csv('stan/station_params.csv', index_col=0)

A = parameters['alpha']
B = parameters['beta']

## calls in these boxes are left out (lat_min, lat_max, lon_min, lon_max)
EXCLUDE_BOXES = {
    'treasure island': (37.815, 37.834, -122.382, -122.357),
}

THRESHOLD = 300                                  #seconds
K_STATIONS = 6                                   #each call location keeps its 6 nearest stations as backups
ROUTE_CACHE = Path('out/prototype3_routes.parquet')
OUT_HTML = Path('out/prototype3.html')


def haversine(lat1, lon1, lat2, lon2):
    R = 6372800.0
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * R * np.arcsin(np.sqrt(a))


def build_nodes(table):
    ## one row per call location, with the station that usually covers it and its routed distance
    table = table.assign(lat=table['call_latitude'].round(5), lon=table['call_longitude'].round(5))
    nodes = table.groupby(['lat', 'lon']).agg(
        home=('home_station', lambda s: s.mode()[0]),
        meters=('osrm_meters', 'median'),
        calls=('osrm_meters', 'size'),
    ).reset_index()
    return nodes


def build_stations(table):
    stations = table.groupby('home_station')[['station_latitude', 'station_longitude']].first()
    return stations[stations.index.isin(A.index)]


def backup_pairs(nodes, stations):
    ## the K nearest stations (straight line) to each node, always including its home station
    d = haversine(nodes['lat'].to_numpy()[:, None], nodes['lon'].to_numpy()[:, None],
                  stations['station_latitude'].to_numpy()[None, :], stations['station_longitude'].to_numpy()[None, :])
    nearest = np.argsort(d, axis=1)[:, :K_STATIONS]
    ids = stations.index.to_numpy()
    pairs = []
    for i, home in enumerate(nodes['home']):
        for s in ids[nearest[i]]:
            if s != home:
                pairs.append((nodes.at[i, 'lat'], nodes.at[i, 'lon'], int(s)))
    return pd.DataFrame(pairs, columns=['lat', 'lon', 'station'])


def route_backups(pairs, stations):
    ## route station -> call location for every backup pair, reusing the cache from earlier runs
    keys = ['lat', 'lon', 'station']
    cache = pd.read_parquet(ROUTE_CACHE) if ROUTE_CACHE.exists() else pd.DataFrame(columns=keys + ['meters'])
    todo = pairs.merge(cache[keys], on=keys, how='left', indicator=True)
    todo = todo[todo['_merge'] == 'left_only'].drop(columns='_merge')
    print(f"{len(pairs):,} backup routes needed, {len(pairs) - len(todo):,} cached, routing {len(todo):,}")

    if len(todo):
        try:
            one_osrm_route(37.78, -122.42, 37.77, -122.41)
        except Exception as error:
            raise SystemExit(f"could not reach OSRM on localhost:5000, start it first ({error})")
        start = time.perf_counter()
        meters = []
        for n, row in enumerate(todo.itertuples(index=False)):
            st = stations.loc[row.station]
            try:
                meters.append(one_osrm_route(st['station_latitude'], st['station_longitude'], row.lat, row.lon)[0])
            except Exception:
                meters.append(np.nan)                 #one bad route shouldn't kill a long run
            if (n + 1) % 5000 == 0:
                print(f"  {n + 1:,} routed ({time.perf_counter() - start:.0f}s)")
        todo = todo.assign(meters=meters)
        cache = todo if cache.empty else pd.concat([cache, todo], ignore_index=True)
        ROUTE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        cache.to_parquet(ROUTE_CACHE)
    return pairs.merge(cache, on=keys, how='left')


def main():
    table = pd.read_parquet(VARIABLES.STAN_TABLE_PARQ)

    ## same rows as the calibration script: drop calls whose station isn't in the fit
    keep = table['home_station'].isin(A.index) & table['osrm_meters'].notna()
    if (~keep).any():
        print(f"dropping {(~keep).sum():,} calls with a station not in the fit or no routed distance")
    for name, (lat0, lat1, lon0, lon1) in EXCLUDE_BOXES.items():
        inside = table['call_latitude'].between(lat0, lat1) & table['call_longitude'].between(lon0, lon1)
        print(f"dropping {(inside & keep).sum():,} calls on {name}")
        keep &= ~inside
    table = table[keep].copy()
    table['lat'] = table['call_latitude'].round(5)
    table['lon'] = table['call_longitude'].round(5)

    actual = float((table['total_response_seconds'] <= THRESHOLD).mean())
    print(f"actual share within {THRESHOLD / 60:g} min: {actual:.1%}")

    ## every call at each location as [station, meters, count], grouped so repeats share one entry
    table['m'] = table['osrm_meters'].round().astype(int)
    trips = table.groupby(['lat', 'lon', 'home_station', 'm']).size().reset_index(name='n')
    trip_map = trips.groupby(['lat', 'lon'])[['home_station', 'm', 'n']].apply(
        lambda g: [[int(s), int(m), int(n)] for s, m, n in zip(g['home_station'], g['m'], g['n'])]).to_dict()

    nodes = build_nodes(table)
    stations = build_stations(table)
    backups = route_backups(backup_pairs(nodes, stations), stations)
    backups = backups[backups['meters'].gt(0)]

    ## new stations can't be routed in the browser, so their distance is straight line times
    ## the typical detour (routed meters / straight line meters) from the real trips
    detour = (table['osrm_meters'] / table['gcd_meters']).median()

    ## a new station gets the average alpha (its beta comes from the area it covers)
    mean_alpha = float(A[stations.index].mean())
    print(f"sigma {SIGMA:.6f}  nu {NU:g}")
    print(f"new station: alpha {mean_alpha:.2f}  detour {detour:.3f}")

    ## each node: [lat, lon, calls, home station, [[station, meters], ...], [[station, meters, count], ...]]
    ##   5th item: routes from nearby stations, used when a call's station is out (home station first)
    ##   6th item: the actual calls here, scored one by one
    options = backups.groupby(['lat', 'lon'])[['station', 'meters']].apply(
        lambda g: [[int(s), int(round(m))] for s, m in zip(g['station'], g['meters'])]).to_dict()
    node_list = []
    for row in nodes.itertuples(index=False):
        choices = [[int(row.home), int(round(row.meters))]] + options.get((row.lat, row.lon), [])
        node_list.append([row.lat, row.lon, int(row.calls), int(row.home), choices, trip_map[(row.lat, row.lon)]])

    data = {
        'nodes': node_list,
        'stations': {int(s): [r.station_latitude, r.station_longitude, round(float(A[s]), 4), round(float(B[s]), 6)]
                     for s, r in stations.iterrows()},
        'sigma': SIGMA, 'nu': NU, 'threshold': THRESHOLD, 'actual': round(actual, 4),
        'mean_alpha': round(mean_alpha, 4), 'detour': round(float(detour), 4),
    }
    OUT_HTML.parent.mkdir(parents=True, exist_ok=True)
    OUT_HTML.write_text(PAGE.replace('__DATA__', json.dumps(data)), encoding='utf-8')
    print(f"wrote {OUT_HTML} ({len(node_list):,} call locations, {len(stations)} stations)")


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Station Coverage Map</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<script src="https://unpkg.com/@maplibre/maplibre-gl-leaflet@0.0.22/leaflet-maplibre-gl.js"></script>
<style>
  html, body { margin: 0; height: 100%; font-family: system-ui, -apple-system, Segoe UI, sans-serif; }
  #map { position: absolute; inset: 0; }
  .st { width: 26px; height: 26px; border-radius: 50%; background: #1d3557; color: #fff; border: 2px solid #fff;
        box-shadow: 0 1px 4px rgba(0,0,0,.5); font: 600 11px/26px system-ui, sans-serif; text-align: center;
        cursor: pointer; box-sizing: content-box; }
  .st.new { background: #e76f51; }
  .st.out { background: #9e9e9e; color: #333; border-color: #d62728; text-decoration: line-through; }
  #panel { position: absolute; top: 12px; right: 12px; z-index: 1000; width: 290px; background: #111;
           border-radius: 8px; box-shadow: 0 2px 12px rgba(0,0,0,.45); padding: 12px 14px; font-size: 13px; color: #eee; }
  #panel h1 { font-size: 15px; margin: 0 0 6px; }
  #panel .hint { color: #aaa; margin: 0 0 10px; }
  #panel .big { font-size: 22px; font-weight: 700; }
  #panel .delta { font-weight: 600; }
  .neg { color: #ff6b6b; } .pos { color: #5fd068; }
  .row { display: flex; gap: 6px; margin: 8px 0; }
  button { flex: 1; padding: 5px 8px; border: 1px solid #444; background: #222; color: #eee; border-radius: 5px; cursor: pointer; font: inherit; }
  button:hover { background: #2e2e2e; }
  button.on, button.on:hover { background: #f1f1f1; color: #111; border-color: #f1f1f1; }
  #outlist { margin: 6px 0 0; padding: 0; list-style: none; }
  #outlist li { padding: 3px 0; border-top: 1px solid #333; }
  .bar { height: 10px; border-radius: 3px; margin-top: 6px; }
  .ticks { display: flex; justify-content: space-between; color: #aaa; font-size: 11px; }
  #panel h2 { font-size: 11px; text-transform: uppercase; letter-spacing: .05em; color: #999; margin: 12px 0 2px;
              padding-top: 10px; border-top: 1px solid #333; }
  .lbl { color: #bbb; margin-top: 8px; }
  .seg { gap: 0; margin: 4px 0; }
  .seg button { border-radius: 0; font-size: 12px; padding: 4px 4px; }
  .seg button + button { border-left: none; }
  .seg button:first-child { border-radius: 5px 0 0 5px; }
  .seg button:last-child { border-radius: 0 5px 5px 0; }
  .note { color: #999; font-size: 11px; margin-top: 3px; }
  label.chk input { accent-color: #f1f1f1; }
  label.chk { display: flex; align-items: center; gap: 6px; margin-top: 10px; cursor: pointer; }
  .heat-canvas { position: absolute; pointer-events: none; }
</style>
</head>
<body>
<div id="map"></div>
<div id="panel">
  <h1>Chance first engine arrives in <span id="thr"></span> min</h1>
  <p class="hint">Click a station to send it out on a call. Click again to bring it back.</p>
  <div>Share of calls reached in time</div>
  <div><span class="big" id="share"></span> <span class="delta" id="delta"></span></div>
  <div class="hint">Actual (historical): <b id="actual"></b></div>
  <ul id="outlist"></ul>
  <div class="row"><button id="add">Add new station</button><button id="clearnew">Remove new</button></div>
  <div class="row"><button id="reset">Bring all stations back</button></div>
  <h2>Map layers</h2>
  <div class="lbl">Color call dots by</div>
  <div class="row seg" id="dotmode">
    <button data-v="p" class="on">Chance</button><button data-v="station">Station</button>
  </div>
  <div id="dotlegend"></div>
  <div class="lbl">Heat layer</div>
  <div class="row seg" id="heatmode">
    <button data-v="none" class="on">Off</button><button data-v="calls">Call density</button>
  </div>
  <div id="heatlegend"></div>
  <label class="chk"><input type="checkbox" id="showdots" checked> Show call dots</label>
</div>
<script>
const D = __DATA__;
const rgb = hexes => hexes.map(h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16)));
// position t (0 to 1) along a list of colors, returned as [r, g, b]
function rampRGB(stops, t) {
  const x = Math.min(Math.max(t, 0), 1) * (stops.length - 1), i = Math.min(Math.floor(x), stops.length - 2), f = x - i;
  return stops[i].map((c, k) => Math.round(c + f * (stops[i + 1][k] - c)));
}
const css = c => 'rgb(' + c.join(',') + ')';
const gradientCSS = hexes => 'linear-gradient(to right, ' + hexes.join(', ') + ')';

// chance of arriving in time: light yellow to dark green
const P_HEX = ['#ffffcc', '#d9f0a3', '#addd8e', '#78c679', '#41ab5d', '#238443', '#005a32'];
const stops = rgb(P_HEX);
function color(p) {
  if (p === null) return '#9e9e9e';
  return css(rampRGB(stops, p));
}

// heat layer: purple for where calls come from
const HEAT_HEX = {
  calls: ['#bfd3e6', '#9ebcda', '#8c96c6', '#8c6bb1', '#88419d', '#6e016b'],
};

// one color per station, picked so that no station shares a color with its 5 closest neighbors.
// in "station" mode the call dots then read as a patchwork of first-due areas
const STATION_HEX = ['#4e79a7', '#59a14f', '#b07aa1', '#edc948', '#76b7b2', '#ff9da7', '#9c755f', '#a0cbe8', '#bab0ac', '#8cd17d'];
const NEW_STATION_HEX = '#e76f51';
const stationColor = {};
(function () {
  const ids = Object.keys(D.stations).map(Number);
  const dist = (a, b) => hav(D.stations[a][0], D.stations[a][1], D.stations[b][0], D.stations[b][1]);
  const nbrs = Object.fromEntries(ids.map(a => [a, new Set()]));
  for (const a of ids) {
    for (const b of ids.filter(b => b !== a).sort((b, c) => dist(a, b) - dist(a, c)).slice(0, 5)) {
      nbrs[a].add(b); nbrs[b].add(a);
    }
  }
  // most connected stations first, each takes the first color none of its neighbors has
  for (const a of ids.sort((a, b) => nbrs[b].size - nbrs[a].size)) {
    const used = new Set([...nbrs[a]].map(b => stationColor[b]));
    stationColor[a] = STATION_HEX.find(c => !used.has(c)) || STATION_HEX[a % STATION_HEX.length];
  }
})();

// student t cdf, same thing as scipy t.cdf. uses the regularized incomplete beta function
function lgamma(x) {
  const c = [0.99999999999980993, 676.5203681218851, -1259.1392167224028, 771.32342877765313, -176.61502916214059,
             12.507343278686905, -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7];
  if (x < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * x)) - lgamma(1 - x);
  x -= 1;
  let a = c[0];
  const t = x + 7.5;
  for (let i = 1; i < 9; i++) a += c[i] / (x + i);
  return 0.5 * Math.log(2 * Math.PI) + (x + 0.5) * Math.log(t) - t + Math.log(a);
}
function betacf(a, b, x) {
  const TINY = 1e-300, qab = a + b, qap = a + 1, qam = a - 1;
  let c = 1, d = 1 - qab * x / qap;
  if (Math.abs(d) < TINY) d = TINY;
  d = 1 / d;
  let h = d;
  for (let m = 1; m <= 300; m++) {
    const m2 = 2 * m;
    let aa = m * (b - m) * x / ((qam + m2) * (a + m2));
    d = 1 + aa * d; if (Math.abs(d) < TINY) d = TINY;
    c = 1 + aa / c; if (Math.abs(c) < TINY) c = TINY;
    d = 1 / d; h *= d * c;
    aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2));
    d = 1 + aa * d; if (Math.abs(d) < TINY) d = TINY;
    c = 1 + aa / c; if (Math.abs(c) < TINY) c = TINY;
    d = 1 / d;
    const del = d * c;
    h *= del;
    if (Math.abs(del - 1) < 1e-12) break;
  }
  return h;
}
function ibeta(a, b, x) {
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const bt = Math.exp(lgamma(a + b) - lgamma(a) - lgamma(b) + a * Math.log(x) + b * Math.log(1 - x));
  return x < (a + 1) / (a + b + 2) ? bt * betacf(a, b, x) / a : 1 - bt * betacf(b, a, 1 - x) / b;
}
function tcdf(z, nu) {
  const tail = 0.5 * ibeta(nu / 2, 0.5, nu / (nu + z * z));
  return z > 0 ? 1 - tail : tail;
}

function hav(lat1, lon1, lat2, lon2) {
  const R = 6372800, r = Math.PI / 180;
  const a = Math.sin((lat2 - lat1) * r / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}

const out = new Set();
let newStations = [];      // {id: 'N1', meters: [estimated meters to every node]}
let useNew = true;         // off while computing the baseline so deltas compare against the real stations


function replacement(node, skip, meters) {
  let far = null, farM = Infinity, near = null, nearM = Infinity;
  for (const [s, mm] of node[4]) {
    if (s === skip || out.has(s) || !(s in D.stations)) continue;
    if (mm >= meters && mm < farM) { far = s; farM = mm; }
    if (mm < nearM) { near = s; nearM = mm; }
  }
  if (far !== null) return [far, farM];
  if (near !== null) return [near, meters];
  return [null, Infinity];
}


// alpha comes from whoever responds, beta from the call's home station (the area's streets).
function evaluate(node, i) {
  let w = 0, pSum = 0, muSum = 0;
  const byCalls = new Map();
  for (const [s, meters, n] of node[5]) {
    const b = D.stations[s][3];                   // area's seconds per meter
    let pick = null, m = Infinity, a = 0;
    if (!out.has(s)) { pick = s; m = meters; }
    else [pick, m] = replacement(node, s, meters);
    if (pick !== null) a = D.stations[pick][2];   // responder's fixed time
    if (useNew) {
      for (const ns of newStations) {
        if (out.has(ns.id) || ns.meters[i] >= m) continue;
        pick = ns.id; m = ns.meters[i]; a = D.mean_alpha;
      }
    }
    if (pick === null) continue;
    const mu = Math.log(a + b * m);
    pSum += n * tcdf((Math.log(D.threshold) - mu) / D.sigma, D.nu);
    muSum += n * mu;
    w += n;
    byCalls.set(pick, (byCalls.get(pick) || 0) + n);
  }
  if (!w) return { p: null, by: null, median: null };
  let by = null, best = -1;
  for (const [s, n] of byCalls) if (n > best) { best = n; by = s; }
  return { p: pSum / w, by, median: Math.exp(muSum / w) };
}

const map = L.map('map', { preferCanvas: true }).setView([37.76, -122.44], 13);
// openfreemap only serves vector tiles, so maplibre draws them as a leaflet layer.
// other styles: liberty, bright (swap the last part of the url)
L.maplibreGL({
  style: 'https://tiles.openfreemap.org/styles/positron',
  attribution: '<a href="https://openfreemap.org" target="_blank">OpenFreeMap</a> ' +
               '<a href="https://www.openmaptiles.org/" target="_blank">&copy; OpenMapTiles</a> ' +
               'Data from <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a>'
}).addTo(map);

const state = D.nodes.map(() => ({ p: null, by: null, median: null }));
const dotLayer = L.layerGroup().addTo(map);
const dots = D.nodes.map((n, i) => L.circleMarker([n[0], n[1]], { radius: 4, weight: 0.5, color: '#555', fillOpacity: 0.9 })
  .bindTooltip(() => {
    const s = state[i];
    if (s.p === null) return 'no station within reach';
    let cover;
    if (typeof s.by === 'string') cover = 'new station ' + s.by;
    else if (s.by === n[3]) cover = 'station ' + s.by;
    else cover = 'station ' + s.by + ' (home station ' + n[3] + ' is out)';
    return '<b>' + Math.round(100 * s.p) + '%</b> within ' + D.threshold / 60 + ' min<br>covered by ' + cover +
           '<br>typical time ' + Math.round(s.median) + ' s<br>' + n[2] + ' calls here';
  }).addTo(dotLayer));

const markers = {};
const newMarkers = {};
const iconFor = id => L.divIcon({ className: '', html: '<div class="st' + (typeof id === 'string' ? ' new' : '') + (out.has(id) ? ' out' : '') + '">' + id + '</div>',
                                  iconSize: [30, 30], iconAnchor: [15, 15] });
function toggleOut(id, marker) { out.has(id) ? out.delete(id) : out.add(id); marker.setIcon(iconFor(id)); update(); }
for (const [s, [lat, lon]] of Object.entries(D.stations)) {
  const id = Number(s);
  markers[id] = L.marker([lat, lon], { icon: iconFor(id), zIndexOffset: 1000, title: 'Station ' + id })
    .on('click', () => toggleOut(id, markers[id]))
    .addTo(map);
}

// add new station: click the button, then click the map
let adding = false, newCount = 0;
function setAdding(v) {
  adding = v;
  document.getElementById('add').classList.toggle('on', v);
  document.getElementById('add').textContent = v ? 'Click the map...' : 'Add new station';
  map.getContainer().style.cursor = v ? 'crosshair' : '';
}
map.on('click', e => {
  if (!adding) return;
  const id = 'N' + (++newCount);
  const meters = D.nodes.map(n => hav(e.latlng.lat, e.latlng.lng, n[0], n[1]) * D.detour);
  newStations.push({ id, meters });
  newMarkers[id] = L.marker(e.latlng, { icon: iconFor(id), zIndexOffset: 1000, title: 'New station ' + id })
    .on('click', () => toggleOut(id, newMarkers[id]))
    .addTo(map);
  setAdding(false);
  update();
});

// ---------------- extra layers: dot coloring and heat ----------------
let dotMode = 'p';         // 'p' chance in time, 'station' who gets there first
let heatMode = 'none';     // 'none', or 'calls' where calls come from

function dotColor(i) {
  const s = state[i];
  if (s.p === null) return '#9e9e9e';
  if (dotMode === 'station') return typeof s.by === 'string' ? NEW_STATION_HEX : stationColor[s.by];
  return color(s.p);
}

// how much each call location adds to the heat
const heatWeight = {
  calls: i => D.nodes[i][2],
};

// each call is spread over a circle of HEAT_RADIUS_M on the ground with a smooth (quartic) falloff,
// so a cell's value means "calls within about 300 m" at every zoom level
const HEAT_RADIUS_M = 300;
function splat(grid, gw, gh, x, y, w, rc) {
  const r2 = rc * rc;
  const x0 = Math.max(0, Math.floor(x - rc)), x1 = Math.min(gw - 1, Math.ceil(x + rc));
  const y0 = Math.max(0, Math.floor(y - rc)), y1 = Math.min(gh - 1, Math.ceil(y + rc));
  for (let cy = y0; cy <= y1; cy++) {
    const dy = cy + 0.5 - y, row = cy * gw;
    for (let cx = x0; cx <= x1; cx++) {
      const dx = cx + 0.5 - x, d2 = dx * dx + dy * dy;
      if (d2 < r2) { const t = 1 - d2 / r2; grid[row + cx] += w * t * t; }
    }
  }
}

// the top of the color scale, fixed once over the whole city so it doesn't jump when panning
const heatMax = {};
function referenceMax(mode) {
  const lat0 = D.nodes.reduce((s, n) => s + n[0], 0) / D.nodes.length;
  const kx = 111320 * Math.cos(lat0 * Math.PI / 180), ky = 110540, cell = 40, rc = HEAT_RADIUS_M / cell;
  const xs = D.nodes.map(n => n[1] * kx / cell), ys = D.nodes.map(n => -n[0] * ky / cell);
  const lo = a => a.reduce((m, v) => Math.min(m, v), Infinity), hi = a => a.reduce((m, v) => Math.max(m, v), -Infinity);
  const minX = lo(xs) - rc - 1, minY = lo(ys) - rc - 1;
  const gw = Math.ceil(hi(xs) - minX + rc + 2), gh = Math.ceil(hi(ys) - minY + rc + 2);
  const grid = new Float32Array(gw * gh);
  D.nodes.forEach((n, i) => splat(grid, gw, gh, xs[i] - minX, ys[i] - minY, heatWeight[mode](i), rc));
  const vals = grid.filter(v => v > 0).sort();
  return vals.length ? vals[Math.floor(0.995 * (vals.length - 1))] : 1;
}

// value (0 to 1 of the max) -> rgba, as a 256 entry lookup per layer. a square-root-ish curve
// keeps the medium areas visible next to the busiest blocks, and the faint edge fades out
const heatLUT = {};
for (const mode in HEAT_HEX) {
  const lut = new Uint8ClampedArray(256 * 4), st = rgb(HEAT_HEX[mode]);
  for (let k = 0; k < 256; k++) {
    const t = Math.pow(k / 255, 0.6), [r, g, b] = rampRGB(st, t);
    const fade = Math.min(1, t / 0.45);
    lut.set([r, g, b, Math.round(255 * 0.85 * fade * fade * (3 - 2 * fade))], k * 4);
  }
  heatLUT[mode] = lut;
}

map.createPane('heat');
map.getPane('heat').style.zIndex = 350;          // above the basemap, below the call dots and stations
map.getPane('heat').style.pointerEvents = 'none';

const HeatLayer = L.Layer.extend({
  onAdd(map) {
    this._canvas = L.DomUtil.create('canvas', 'heat-canvas', map.getPane('heat'));
    this._small = document.createElement('canvas');
    map.on('moveend resize', this.redraw, this);
    map.on('zoomstart', this._hide, this);
    this.redraw();
  },
  onRemove(map) {
    this._canvas.remove();
    map.off('moveend resize', this.redraw, this);
    map.off('zoomstart', this._hide, this);
  },
  _hide() { this._canvas.style.visibility = 'hidden'; },
  redraw() {
    if (this._frame) return;
    this._frame = requestAnimationFrame(() => { this._frame = null; this._draw(); });
  },
  _draw() {
    const map = this._map;
    if (!map || heatMode === 'none') return;
    const size = map.getSize(), zoom = map.getZoom(), lat = map.getCenter().lat;
    const mpp = 40075016.686 * Math.cos(lat * Math.PI / 180) / Math.pow(2, zoom + 8);   // meters per pixel
    const rPx = Math.max(6, HEAT_RADIUS_M / mpp);
    const cell = Math.max(3, rPx / 8);              // coarse grid, smoothed when it is scaled up
    const rc = rPx / cell, gw = Math.ceil(size.x / cell), gh = Math.ceil(size.y / cell);
    const grid = new Float32Array(gw * gh), weight = heatWeight[heatMode];
    D.nodes.forEach((n, i) => {
      const p = map.latLngToContainerPoint([n[0], n[1]]);
      if (p.x < -rPx || p.y < -rPx || p.x > size.x + rPx || p.y > size.y + rPx) return;
      const w = weight(i);
      if (w > 0) splat(grid, gw, gh, p.x / cell, p.y / cell, w, rc);
    });
    const img = new ImageData(gw, gh), lut = heatLUT[heatMode], top = heatMax[heatMode] || 1;
    for (let k = 0; k < grid.length; k++) {
      const j = Math.min(255, Math.round(255 * grid[k] / top)) * 4;
      img.data[k * 4] = lut[j]; img.data[k * 4 + 1] = lut[j + 1]; img.data[k * 4 + 2] = lut[j + 2]; img.data[k * 4 + 3] = lut[j + 3];
    }
    this._small.width = gw; this._small.height = gh;
    this._small.getContext('2d').putImageData(img, 0, 0);
    const c = this._canvas;
    c.width = size.x; c.height = size.y;
    c.style.width = size.x + 'px'; c.style.height = size.y + 'px';
    L.DomUtil.setPosition(c, map.containerPointToLayerPoint([0, 0]));
    const ctx = c.getContext('2d');
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this._small, 0, 0, gw, gh, 0, 0, gw * cell, gh * cell);
    c.style.visibility = 'visible';
  },
});
const heat = new HeatLayer();

function setSeg(id, value) {
  document.querySelectorAll('#' + id + ' button').forEach(b => b.classList.toggle('on', b.dataset.v === value));
}
const thrMin = D.threshold / 60;
function drawLegends() {
  const dl = document.getElementById('dotlegend');
  if (dotMode === 'p') {
    dl.innerHTML = '<div class="bar" style="background:' + gradientCSS(P_HEX) + '"></div>' +
      '<div class="ticks"><span>0%</span><span>50%</span><span>100%</span></div>';
  } else {
    dl.innerHTML = '<div class="note">First arriving engine.';
  }
  const hl = document.getElementById('heatlegend');
  if (heatMode === 'none') { hl.innerHTML = ''; return; }
  const text = ['fewer calls', 'more calls', ' '];
  hl.innerHTML = '<div class="bar" style="background:' + gradientCSS(HEAT_HEX[heatMode]) + '"></div>' +
    '<div class="ticks"><span>' + text[0] + '</span><span>' + text[1] + '</span></div><div class="note">' + text[2] + '</div>';
}
document.getElementById('dotmode').onclick = e => {
  const v = e.target.dataset && e.target.dataset.v;
  if (!v) return;
  dotMode = v; setSeg('dotmode', v); drawLegends();
  dots.forEach((d, i) => d.setStyle({ fillColor: dotColor(i) }));
};
document.getElementById('heatmode').onclick = e => {
  const v = e.target.dataset && e.target.dataset.v;
  if (!v) return;
  heatMode = v; setSeg('heatmode', v); drawLegends();
  dots.forEach(d => d.setStyle({ radius: v === 'none' ? 4 : 2.5 }));   // smaller dots so the heat shows through
  if (v === 'none') map.removeLayer(heat);
  else if (!map.hasLayer(heat)) map.addLayer(heat);
  else heat.redraw();
};
document.getElementById('showdots').onchange = e => {
  e.target.checked ? map.addLayer(dotLayer) : map.removeLayer(dotLayer);
};

function callShare(filter) {
  let w = 0, hit = 0;
  D.nodes.forEach((n, i) => { if (filter(n, i) && state[i].p !== null) { w += n[2]; hit += n[2] * state[i].p; } });
  return w ? hit / w : NaN;
}
let baseline = {};
function computeAll() { D.nodes.forEach((n, i) => { state[i] = evaluate(n, i); }); }
function computeBaseline() {
  // all real stations in quarters, no new stations
  const saved = new Set(out); out.clear(); useNew = false; computeAll();
  baseline = { city: callShare(() => true) };
  for (const s of Object.keys(D.stations)) baseline[s] = callShare(n => n[3] === Number(s));
  for (const mode in heatWeight) heatMax[mode] = referenceMax(mode);
  saved.forEach(s => out.add(s)); useNew = true;
}
const pct = x => (100 * x).toFixed(1) + '%';
const pts = x => '<span class="' + (x < -0.0005 ? 'neg' : 'pos') + '">' + (x >= 0 ? '+' : '') + (100 * x).toFixed(1) + ' pts</span>';
function update() {
  computeAll();
  dots.forEach((d, i) => d.setStyle({ fillColor: dotColor(i) }));
  const city = callShare(() => true);
  document.getElementById('share').textContent = pct(city);
  document.getElementById('delta').innerHTML = (out.size || newStations.length) ? pts(city - baseline.city) : '';
  const outRows = [...out].filter(s => typeof s === 'number').sort((a, b) => a - b).map(s => {
    const now = callShare(n => n[3] === s);
    return '<li>Station ' + s + ' out: its area ' + pct(baseline[s]) + ' &rarr; ' + pct(now) + ' ' + pts(now - baseline[s]) + '</li>';
  });
  const newRows = newStations.map(ns => {
    let calls = 0;
    D.nodes.forEach((n, i) => { if (state[i].by === ns.id) calls += n[2]; });
    return '<li>New station ' + ns.id + (out.has(ns.id) ? ' (out)' : '') + ': first engine for ' + calls.toLocaleString() + ' calls</li>';
  });
  document.getElementById('outlist').innerHTML = outRows.concat(newRows).join('');
}
document.getElementById('thr').textContent = D.threshold / 60;
document.getElementById('actual').textContent = pct(D.actual);
document.getElementById('add').onclick = () => setAdding(!adding);
document.getElementById('clearnew').onclick = () => {
  for (const id in newMarkers) { map.removeLayer(newMarkers[id]); out.delete(id); delete newMarkers[id]; }
  newStations = [];
  setAdding(false);
  update();
};
document.getElementById('reset').onclick = () => {
  out.clear();
  for (const s in markers) markers[s].setIcon(iconFor(Number(s)));
  for (const id in newMarkers) newMarkers[id].setIcon(iconFor(id));
  update();
};
computeBaseline();
drawLegends();
update();
</script>
</body>
</html>
"""


if __name__ == '__main__':
    main()
