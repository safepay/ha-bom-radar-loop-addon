# Australian BoM Radar Loop

Turns Australian Bureau of Meteorology (BoM) radar into two things for your Home Assistant dashboard:

- an **interactive, pannable radar map** (the included Lovelace card), and
- a classic **animated GIF loop**.

It also saves the individual radar frames, so you can feed them to LLM Vision for storm detection.

## Quick start

1. Install the add-on and set at least:
   - `radar_product_id` — your radar (see [Finding your radar](#finding-your-radar-product-id))
   - `timezone` — e.g. `Australia/Melbourne`
2. **Start** the add-on (and enable "Start on boot"). It writes to `/config/www/bom_radar/`, served by Home Assistant at `/local/bom_radar/`.
3. Add the interactive card (below) or the GIF to a dashboard.

Files are only written after a successful run, so give it a minute after the first start before the card or GIF has data.

## Interactive radar card (recommended)

The add-on ships the card and copies it into the output folder, so you register it once.

1. **Settings → Dashboards → ⋮ → Resources → Add Resource**
   - URL: `/local/bom_radar/bom-radar-loader.js`
   - Type: **JavaScript Module**
2. Add it to a dashboard (Add Card → Manual), then hard-refresh once:

```yaml
type: custom:bom-radar-card
title: BoM Radar
```

Zoom in and the card switches to finer radar ranges around your home; zoom out for the wider picture. The home marker comes from your Home Assistant location automatically. Play/pause and a timeline scrub the frames, and the crosshair button recentres the map.

**Card options** (all optional):

| Option | Default | Notes |
|--------|---------|-------|
| `height` | `420px` | Map height |
| `base_map` | `esri` | `esri`, `esri_topo`, `esri_gray`, `satellite`, `osm` |
| `default_zoom` | *(fit)* | A number opens at that zoom; omit to fit all coverage |
| `default_center` | `home` | `home` or `radars` |
| `show_home` | `true` | Show the home marker |
| `opacity` | `0.85` | Radar overlay opacity |
| `frame_delay` | `500` | Milliseconds per frame |

> **Base map:** Esri is the default because OpenStreetMap blocks embedded use (`osm` may fail to load). Which radars and ranges are available is set in the **add-on** configuration (`map_detail` and the radar options), not on the card.
>
> **Updates:** on UI-managed (storage-mode) dashboards the add-on cache-busts the card for you via Home Assistant's API, so an update appears after one browser refresh. If you manage resources in YAML, register `bom-radar-loader.js` as above — it imports the matching card version automatically.

## Configuration

The **Configuration** tab is grouped — radar stations, general settings, the interactive map, then the animated GIF — and labels carry that group as a prefix (e.g. `GIF: background`).

### Radar stations

```yaml
radar_product_id: IDR022      # Melbourne 256km (primary; map centres here)
second_radar_enabled: false
second_radar_product_id: IDR492 # Yarrawonga 256km (NE neighbour)
third_radar_enabled: false
third_radar_product_id: IDR682  # Bairnsdale 256km (E neighbour)
```

The last digit of a product ID is the range: `1`=512km, `2`=256km, `3`=128km, `4`=64km.

Extra radars extend coverage (rules checked at startup — see the log): each must be a **different, neighbouring** station whose coverage **overlaps** the primary (Melbourne + Perth is rejected). For the **GIF overlay only** they must also use the **same range** as the primary — note all three IDs above end in `2` (256km); the card has no such limit.

### General

```yaml
timezone: Australia/Melbourne # timestamps on the loop and card
update_interval: 600          # seconds between updates (min 60)
output_path: www/bom_radar    # folder under /config
```

### Interactive map (the card)

```yaml
map_detail: standard
```

How many ranges the card can zoom through: `minimal` (your range only), `standard` (512 + 256 + 128km, default), or `high` (also 64km, for suburb detail — more data each update).

### Animated GIF

These affect the **GIF only** — the card uses its own live map.

```yaml
background_type: bom          # bom or openstreetmap
layer_locations: true         # bom-background layers: town names,
layer_catchments: false       #   catchments, terrain shading,
layer_topography: false       #   and range rings
layer_range: false
gif_duration: 500             # milliseconds per frame
gif_last_frame_duration: 1000 # extra pause on the latest frame
residential_location_enabled: false # draw a home marker on the GIF
residential_latitude: -37.8136
residential_longitude: 144.9631
```

The four `layer_*` options apply only with the `bom` background. The home marker is GIF-only — the card uses your Home Assistant location instead.

## Using the GIF in Home Assistant

The GIF updates in place, so a plain picture card would cache it. Use a **Local File camera + Picture Entity**:

1. **Settings → Devices & Services → Add Integration → Local File**, path `/config/www/bom_radar/radar_animated.gif`.
2. Add a **Picture Entity** card:

```yaml
type: picture-entity
entity: camera.bom_radar_loop
camera_entity: camera.bom_radar_loop
camera_view: live
```

## Output files

In `/config/www/bom_radar/` (served at `/local/bom_radar/`):

- `radar_animated.gif` — the animated loop
- `image_1.png` … `image_5.png` — individual frames (oldest → newest), for LLM Vision
- `frames/` + `radar_manifest.json` — data for the interactive card
- `bom-radar-card.js` / `bom-radar-loader.js` — the card and the resource you register
- `radar_last_update.txt` — UTC + local timestamp
- `radar_status.json` — per-radar availability

### Status file (`radar_status.json`)

Reports whether each radar is online, for monitoring and automations. Key fields: `overall_status` (`online` / `partial` / `offline`), `*_online`, `*_timestamps`, `latest_timestamp`, `last_updated`. Example REST sensor:

```yaml
sensor:
  - platform: rest
    resource: http://homeassistant.local:8123/local/bom_radar/radar_status.json
    name: Radar Status
    value_template: "{{ value_json.overall_status }}"
    scan_interval: 600
```

## Finding your radar product ID

| City | 128km | 256km |
|------|-------|-------|
| Sydney | IDR713 | IDR712 |
| Melbourne | IDR023 | IDR022 |
| Brisbane | IDR663 | IDR662 |
| Perth | IDR703 | IDR702 |
| Adelaide | IDR643 | IDR642 |
| Canberra | IDR403 | IDR402 |
| Hobart | IDR763 | IDR762 |
| Darwin | IDR633 | IDR632 |

Full list by state: [RADARS.md](https://github.com/safepay/ha-bom-radar-loop-addon/blob/main/bom-radar-loop/RADARS.md).

## Troubleshooting

- **"Custom element doesn't exist: bom-radar-card"** — the resource isn't registered, or the page is cached. Check the resource URL and type (JavaScript Module), then hard-refresh.
- **"Could not load radar manifest"** — the add-on hasn't written files yet (restart it and wait a cycle), or your `output_path` isn't the default (then set `manifest: /local/<your_path>/radar_manifest.json` on the card).
- **Base map blank / "Access blocked"** — you're on `base_map: osm`, which OpenStreetMap blocks for embedding. Switch to an Esri style.
- **No images** — check the add-on log, and that `/local/bom_radar/…` is reachable. The BoM FTP server is occasionally unavailable.
- **Home marker missing on the GIF** — needs `residential_location_enabled: true` and coordinates inside the radar's coverage.

## Support

Issues and requests: [GitHub Issues](https://github.com/safepay/ha-bom-radar-loop-addon/issues)

Radar data provided by the Australian Bureau of Meteorology (BoM).
