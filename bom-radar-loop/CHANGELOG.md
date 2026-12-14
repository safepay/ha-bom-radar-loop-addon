# Changelog

All notable changes to this project will be documented in this file. Older releases are in [CHANGELOG-ARCHIVE.md](CHANGELOG-ARCHIVE.md).

## [Unreleased]

### ⚠️ Breaking Changes

- **Radar is now chosen by station + range, not a product ID.** The configuration replaces the free-text `radar_product_id`, `second_radar_product_id` and `third_radar_product_id` fields with dropdowns: pick a **station** (e.g. "VIC - Melbourne (Laverton)") and a single **range** (512/256/128/64 km) that applies to every selected radar. **Action required after updating:** open the add-on configuration and re-select your radar station(s) and range. Your previous product-ID settings are not carried over - the add-on falls back to its defaults (Melbourne) until you do. As a bonus, the second and third radars now always use the primary's range, so the old "radars must use the same range" error is no longer possible.

### Changed

- Radar selection is now validated dropdowns instead of free text, so an unknown or mistyped product ID can no longer be entered. Stations are listed by state and you can type to filter (e.g. "Melb"). `DOCS.md` updated to match.

## [1.1.6] - 2026-10-13

### Added

- **Recentre button on the card map:** a small crosshair control beneath the map's zoom buttons resets the view to the card's configured starting position - back to your home/coverage centre and `default_zoom` (or the fit-to-all-radars view when no default zoom is set) - so after panning and zooming around you can jump back to the default view in one tap.

### Changed

- **Clearer, regrouped add-on configuration screen:** the options are reordered into four logical groups - radar stations, general settings, the interactive map card, and the animated GIF - and each label now carries its group as a prefix (e.g. `GIF: background`, `Second radar: product ID`). Every option description now states up front whether it affects the GIF, the interactive card, or both, so the long-standing "does this change the GIF or the card?" confusion is resolved. No options were added, removed or renamed and no behaviour changed; your existing settings are unaffected. The documentation (`DOCS.md`) is regrouped to match and trimmed for clarity.

### Fixed

- **Sensible default second/third radar examples:** the placeholder product IDs for the second and third radar were `IDR022` (identical to the primary) and `IDR023` (the primary station at a different range), both of which the startup validator rejects. They now default to real neighbouring Melbourne stations at the same 256km range - Yarrawonga (`IDR492`) and Bairnsdale (`IDR682`) - so the example is a valid, working multi-radar setup out of the box.

## [1.1.5] - 2026-10-12

### Added

- **Automatic card cache-busting on update (storage-mode dashboards):** the add-on now registers and version-stamps the `bom-radar-card` Lovelace resource for you through Home Assistant's API, using a digest of the card's contents (`bom-radar-card.js?v=<hash>`). When the add-on updates, the card's bytes change, so the stamp changes and Home Assistant serves the fresh card after a single browser refresh - the same approach HACS uses, done from the add-on. If you already registered `bom-radar-loader.js`, it is left in place as the cache-busting path. YAML-managed resources are read-only, so those setups keep using the bundled loader (or a manual `?v=`). This needs the new `homeassistant_api` permission, which is why the add-on now requests access to the Home Assistant API.

### Fixed

- **Radar vanishing, reappearing or staying blocky as you zoom**: the card chose each radar range by whether its square merely *touched* the view, then drew only that one level. If your home sat off-centre from the radar, a fine range could clip the view and paint only a sliver (the rest of the screen went blank), and with two overlapping radars one could blank the other entirely at certain zooms - so radar disappeared at one zoom and came back at another, or stayed low-resolution however far you zoomed. The card now selects by **coverage**: it shows the single finest range whose square fully covers the viewport (climbing 512 → 256 → 128 → 64 km as you zoom in), and only falls back to showing every radar's widest range when no single range can cover the view (the zoomed-right-out national view). One radar, one range, one capture time on screen at a time - no mixed resolutions, no blank edges, no blink on/off between zoom levels.

## [1.1.4] - 2026-10-12

### Fixed

- **"Image not available" boxes on the radar**: a frame that failed to load showed the browser's broken-image icon. The card now shows a transparent image instead (nothing), so a missing frame is never visible.
- **Frames could briefly go missing after an update**: each run deleted every frame file and rewrote them, so a browser still showing the previous manifest's frames would 404 them. The add-on now keeps the last few generations of frames (retention window) instead of wiping them each run.

### Changed

- **Card tidy-up**: removed the broken Carto base maps (`voyager`/`light`/`dark`, which needed an API key) and deduplicated the map CSS. Base map options are now `esri`, `esri_topo`, `esri_gray`, `satellite`, and `osm` (YAML only).

