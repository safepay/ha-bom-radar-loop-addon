# Changelog archive

Older releases, moved out of [CHANGELOG.md](CHANGELOG.md) so Home Assistant's add-on update dialog stays short. Newest first.

## [1.1.4] - 2026-10-12

### Fixed

- **"Image not available" boxes on the radar**: a frame that failed to load showed the browser's broken-image icon. The card now shows a transparent image instead (nothing), so a missing frame is never visible.
- **Frames could briefly go missing after an update**: each run deleted every frame file and rewrote them, so a browser still showing the previous manifest's frames would 404 them. The add-on now keeps the last few generations of frames (retention window) instead of wiping them each run.

### Changed

- **Card tidy-up**: removed the broken Carto base maps (`voyager`/`light`/`dark`, which needed an API key) and deduplicated the map CSS. Base map options are now `esri`, `esri_topo`, `esri_gray`, `satellite`, and `osm` (YAML only).


## [1.1.3] - 2026-10-12

### Added

- **Auto cache-busting loader**: the add-on now ships `bom-radar-loader.js`. Register it as your Lovelace resource (instead of the card directly) and you never have to add/bump a `?v=` by hand again - the loader reads the add-on version from the manifest and loads the matching card, so updates are picked up automatically (the HACS "stamp" trick, without HACS).

### Fixed

- **Mixed radar resolutions when zoomed in with multiple radars**: overlapping radars drew one radar's fine detail and another's coarse blocks in the same place. The card now shows a single resolution at a time - it finds the finest range in view and hides any coarser radar - so zooming into your home area shows just that radar's detail, while a zoomed-out view still shows all radars for coverage.
- **OpenStreetMap base map removed from the editor**: OSM blocks embedded use ("Access blocked"), so it is no longer offered in the visual editor (the Esri options and satellite work; OSM remains available via YAML for networks that allow it).


## [1.1.2] - 2026-10-12

### Added

- **Visual card editor**: the card now ships a config editor (title, base map, height, default zoom, opacity, autoplay, home marker, legend), so it is no longer YAML-only and the "Visual editor not supported" notice is gone.
- **Resizable in both dimensions**: the card fills its grid cell and reports grid options, so in a sections dashboard you can drag to resize its height and width; the `height` option remains the default/masonry height.

### Changed

- **Animation starts automatically** once the map is sized and has frames (no need to press play).
- **Title is optional**: removing `title:` from the card config now removes the header (it is no longer defaulted to "BoM Radar").
- **Legend tidied up**: the rainfall colour bar is now rounded with "Light"/"Heavy" captions and aligned with the controls.

### Fixed

- **Radar animation flickered and showed too few distinct frames**: ranges are captured at different minute offsets, but the add-on forced every range onto one shared 5-timestamp window (dropping most of each range's frames) and the card animated over the merged union (so frames blanked on/off and repeated). Now each range keeps its own most-recent 5 frames, and the card animates over the active range's own frames - five distinct images, no flicker.
- **Radar map tiles scattered / drifted when panning (and showed as a single tile)**: Home Assistant renders cards inside shadow DOM, so Leaflet's stylesheet (loaded into `document.head`) never reached the map - the tiles got no `position: absolute` or pane z-indexes and scattered when you panned. The card now inlines the critical Leaflet layout CSS in its own `<style>` block (scoped to the card), so it renders correctly regardless of shadow-DOM boundaries. Verified by rendering the card inside a shadow root.
- **"No changelog found" on add-on update**: Home Assistant reads the changelog from the add-on's own folder, but it lived at the repository root. Moved `CHANGELOG.md` into `bom-radar-loop/` so the Supervisor shows it in the update dialog (takes effect from the next release onward).
- **Map rendered as a single tile in the wrong place**: Home Assistant lays cards out after creating them (worst of all in the card-editor preview), so Leaflet initialised in a 0x0 container - loading one tile and fitting to nothing, leaving the view on the fallback (central Australia). The card now re-runs `invalidateSize()` and defers the fit-to-coverage until the container actually has a size (driven by a resize observer), so it fills with tiles and centres on your radar.
- **Duplicate card in the picker**: if Home Assistant evaluated `bom-radar-card.js` more than once in a session (e.g. after removing and re-adding the resource, or via a cache-busted URL), the card registered itself twice and appeared twice in the card list, with a possible "already declared/defined" error. The card now wraps itself in a run-once guard and only registers once.

### Changed

- **Dropped deprecated 32-bit architectures** (`armhf`, `armv7`, `i386`) from `config.json` and `build.json`. Home Assistant removed support for them in 2025.12, and the add-on linter flags them. Only `aarch64` and `amd64` remain.
- **Rewrote and simplified the documentation**: `DOCS.md` now leads with the interactive card, covers `map_detail` and the card options, and trims the outdated/verbose sections; the `README.md` is a concise landing page that points to `DOCS.md` (and its broken `DOCS.md`/`RADARS.md`/`DOCKER.md` links are fixed).


## [1.0.18] - 2026-10-12

### Fixed

- **Base map tiles blocked in dashboards**: OpenStreetMap's volunteer tile servers return HTTP 403 "Access blocked" for embedded/app use under their tile usage policy, so the radar card's base map failed to load. The card now defaults to keyless, embedding-permitted Esri ArcGIS tiles (`esri`/`esri_topo`/`esri_gray`/`satellite`); `osm` and Carto remain selectable via `base_map` but may be blocked or need a key. Retina double-requests are also disabled to keep tile volume down.

### Changed

- **Releases are now cut by a manual GitHub Action** (`.github/workflows/release.yml`) instead of bumping the version in each PR. Merge several PRs (none touching the version), then run the Release action once to bump `config.json` + the Python `VERSION`, tag `vX.Y.Z`, and publish a GitHub release. See `.github/RELEASING.md`.

## [1.0.17] - 2026-10-11

### Added

- **Interactive, pannable radar map** via a new custom Lovelace card (`bom-radar-card.js`). Instead of only a baked GIF loop, dashboards can now render a real slippy map (Leaflet) and pan/zoom freely across the whole area covered by the chosen radars, with a play/pause/scrub timeline. The card is built, tested and documented alongside the addon.
- **Transparent georeferenced frames + manifest**: each successful run now also writes un-composited transparent radar frames into `www/bom_radar/frames/` and a `radar_manifest.json` describing every radar level's geographic bounds (WGS84 south/west/north/east) and frame timestamps. This is the data the interactive card consumes; the existing GIF/PNG outputs are unchanged for backward compatibility.
- **Multi-range zoom pyramid (`map_detail` option)**: the addon can download several BOM ranges per station (512/256/128km on "standard", plus 64km on "high") and the card shows the finest range whose coverage still reaches the current view - so zooming in reveals more detail and rural homes outside the small radii fall back gracefully to a wider range. "minimal" keeps the old single-range behaviour.
- **Coverage-overlap validation**: `validate_config()` now rejects secondary/tertiary radars whose coverage does not overlap the primary even at the widest range (e.g. Melbourne + Perth), so the chosen radars always form one connected picture.
- **Card display options**: `default_zoom` (+ `default_center`) to open at a fixed zoom centred on home instead of fitting all coverage; `show_home` to toggle the home marker; `base_map` to choose the tile provider.
- **Home marker resolved by the card from Home Assistant**: the interactive card places the home marker from HA's own configured location (`hass.config.latitude/longitude`), falling back to the addon's `residential_*` options. The GIF marker behaviour is unchanged.
- **Automatic card install**: the addon copies `bom-radar-card.js` and the colour-bar legend into the served output directory, so enabling the map only requires registering one Lovelace resource (no HACS needed).
- **Friendlier config page**: added `translations/en.yaml` so every addon option shows a readable name and help text instead of the raw key.
- **`RadarProcessor.compute_radar_bounds()`**: derives a radar image's geographic bounding box from its centre and `km_per_pixel` (the inverse of the existing `latlon_to_pixel()` math), so frames can be placed as georeferenced overlays with no reprojection in the browser.

## [1.0.13] - 2026-02-22

### Fixed

- **Log level warning bug**: The invalid-log-level warning message previously logged `'INFO'` (the replacement value) instead of the original bad value, making it impossible to know what was configured incorrectly. The warning is now emitted before the value is overwritten.
- **Potential `UnboundLocalError` on `dummy_filename`**: If all three radars lacked an image for the latest timestamp, `dummy_filename` was referenced without ever being assigned, causing a crash. It is now initialised to `None` and guarded before use.

### Changed

- **User-Agent header now uses `VERSION` constant**: The OSM tile User-Agent string was previously hardcoded as `"1.0.12"` and would have drifted on every release. It is now built dynamically from the `VERSION` constant at instance creation time.
- **Refactored radar download loops**: The three near-identical FTP download blocks (primary, secondary, tertiary) have been extracted into a single `download_radar_frames()` helper method, reducing duplication by ~80 lines.
- **LRU eviction for OSM tile memory cache**: The `memory_cache` dict previously grew without bound for the lifetime of the process. It now uses a manual LRU strategy capped at 256 tiles (~64 MB), evicting the least-recently-used tile when the limit is reached.
- **Named constants for magic numbers**: Image dimensions, pixel offsets, and frame counts are now defined as module-level constants (`RADAR_IMAGE_SIZE`, `COPYRIGHT_STRIP_PX`, `TIMESTAMP_STRIP_PX`, `FRAME_COUNT`, `OSM_TILE_SIZE`, `OSM_SUPERSAMPLE_SIZE`) for clarity and single-point maintenance.
- **Graceful SIGTERM shutdown**: The main async loop now registers a `SIGTERM` handler via `loop.add_signal_handler()`. When the container is stopped by Docker or the HA supervisor, the current processing cycle is allowed to finish before the process exits cleanly.

### Added

- **Input validation on startup**: `RadarProcessor.validate_config()` is called at startup and logs warnings for unknown radar product IDs (not in `radar_metadata.py`) and errors for out-of-range coordinates or invalid timezone strings.
- **`PyYAML` in `requirements.txt`**: The standalone Docker mode has always required `PyYAML` for `config.yaml` support, but it was missing from the dependency list. It is now declared with a minimum version pin.
- **Version-pinned dependencies**: `Pillow` and `pytz` now have minimum version constraints to prevent silent breakage on major releases.
- **`ImportError` guard for `yaml`**: If `PyYAML` is somehow missing, the standalone config path now exits with a clear error message instead of an `ImportError` traceback.
- **`HEALTHCHECK` in Dockerfile**: The container now reports unhealthy to the Docker/HA supervisor if `radar_status.json` is absent from the output directory, giving operators visibility into a stuck or crashed addon.

## [1.0.11] - 2025-12-08

### Added

- **Timestamp Overlay on GIF Frames**: Animated GIFs now display local time in top-left corner
  - Format: "h:mm am/pm" (e.g., "4:23 pm", "12:05 am")
  - Uses primary radar's timestamp converted to local timezone
  - White text with black outline for visibility on any background
  - Positioned consistently (am/pm alignment doesn't shift)
  - Applied only to GIF frames (PNG frames remain clean)

### Changed

- Removed progress bar in favor of timestamp display
  - Timestamps provide more useful temporal context than progress indicator
  - Users can see exact time of each radar observation

### Technical

- Added `add_timestamp_overlay()` method for rendering timestamps
- Imported ImageFont for text rendering with DejaVu Sans Bold
- Added self.timestamps list to track timestamps alongside frames
- Timestamps parsed from UTC and converted to configured timezone
- Black text outline drawn for visibility on light/dark backgrounds

## [1.0.10] - 2025-12-07

### Added

- **Compact Legend Bar**: Replaced large 512x557 legend with compact 492x8 color scale bar
  - New radar-colour-bar.png provides cleaner, more space-efficient legend
  - Legend centered at bottom with white background
  - All images (PNG and GIF) now include the compact legend
  - Final image size: 512x520 (down from 512x557)

- **Frame Progress Indicator**: Animated GIFs show subtle progress bar to indicate frame transitions
  - 3-pixel tall grey progress bar positioned above legend
  - Fills from left to right as animation progresses
  - Applied only to GIF frames (PNG frames remain clean)
  - Helps users see which frame is displayed when radar conditions are similar

### Changed

- Refactored image composition pipeline for new legend system
  - Base images now created at 512x512 (no longer use legend as starting base)
  - New `add_legend_bar()` method extends frames to 512x520 with legend
  - Removed old legend extraction and re-pasting logic
  - Simplified both BoM and OpenStreetMap background creation

### Technical

- Added `add_frame_indicator()` method to draw progress bar on GIF frames
- Added `add_legend_bar()` method to append compact legend to all frames
- Imported ImageDraw from PIL for drawing operations
- Updated default legend_file path to /app/radar-colour-bar.png
- Progress bar uses medium grey (128,128,128) on white background for subtlety

## [1.0.8] - 2025-12-07

### Added

- **Radar Status File**: Automatically generates `radar_status.json` with detailed radar availability information
  - Overall status indicator: "online", "partial", or "offline"
  - Flattened JSON structure for easy Home Assistant sensor creation
  - Per-radar status: enabled state, product ID, online status, available timestamps
  - Latest timestamp and frame generation count
  - ISO 8601 timestamp of when status was generated
  - Perfect for creating Home Assistant sensors and automations to monitor radar health
  - Documented in DOCS.md with example JSON structure, Home Assistant sensor examples, and use cases

### Changed

- Updated documentation (README.md and DOCS.md) to include radar status file information
- Status file uses flattened structure (e.g., `primary_online`, `secondary_enabled`) instead of nested objects for simpler sensor configuration
- Status file provides real-time visibility into radar availability for all configured radars

## [1.0.7] - 2025-12-07

### Fixed

- **Offline Radar Handling**: Addon now gracefully handles situations where one or more radars are offline
  - Implements timestamp-based alignment across all radar sources (primary, secondary, tertiary)
  - Creates frames using available radar data even when primary radar is offline
  - Generates frames with only available radar overlays when some radars have missing timestamps
  - Base map background is always shown, even when radar data is missing
  - System continues to function as long as at least one radar source has data

### Changed

- Radar images are now downloaded into timestamp-keyed dictionaries for better alignment
- Frame generation uses unified timeline from all available radars
- Timestamp file now uses latest timestamp from any available radar (not just primary)
- Enhanced logging shows offline radar detection and timestamp alignment status
- Partial data availability is clearly logged with warnings for specific timestamps

### Technical

- Refactored radar download logic to support timestamp alignment
- Replaced array-based processing with dictionary-based approach keyed by timestamps
- Collects unique timestamps from all radars and processes most recent 5
- Each frame is created by checking which radars have data for that timestamp

## [1.0.6] - 2025-12-05

### Added

- **OpenStreetMap Background Support**: New option to use OpenStreetMap as radar background instead of BoM backgrounds
  - Higher resolution backgrounds (1024x1024 downsampled to 512x512 for improved clarity)
  - Automatic zoom level optimization based on radar range (512km/256km/128km/64km)
  - Persistent tile caching with 30-day expiry for fast subsequent runs
  - Automatic fallback to BoM backgrounds if tile download fails
- New `background_type` configuration option with choices: "bom" (default) or "openstreetmap"
- `MapTileProvider` class for efficient tile fetching and caching
- Tile cache directory created automatically in output path (`tile_cache/`)

### Changed

- Refactored base image creation into separate methods for better code organization
- Split `create_base_image()` into `create_bom_base_image()` and OpenStreetMap logic
- Both PNG frames and GIF now use the selected background type
- BoM layer options (catchments, topography, locations, range) only apply when using BoM backgrounds

### Technical

- Added `urllib.request` and `urllib.error` for tile downloads (no new dependencies, stdlib only)
- Implemented Web Mercator projection calculations for lat/lon to tile coordinate conversion
- Added automatic tile stitching and sub-tile precision centering
- Respects OpenStreetMap tile usage policy with proper User-Agent headers

## [1.0.5] - 2025-12-05

### Fixed

- Removed broken BOM radar URL references
- Fixed RADARS.md links to use full GitHub URLs for external access
- RADARS.md links now open in new browser tab/window (using target="\_blank")
- Documentation now correctly directs users to RADARS.md and Quick Reference table

### Changed

- Updated DOCS.md with comprehensive Home Assistant setup instructions
- Added detailed Local File camera integration setup steps
- Added Picture Entity card configuration examples for dashboard
- Updated README.md with improved radar setup instructions
- Improved guidance for finding radar product IDs

### Added

- GitHub issue templates for bug reports and feature requests
- Standardized issue reporting with configuration and log sections
- Feature request template for community enhancements

### Removed

- Cleaned up temporary **pycache** directory

## [1.0.4] - 2025-12-05

### Changed

- Replaced layers array with individual boolean toggles for better UI experience
- Background layer is now always included (not user-editable)
- Added support for up to 4 layers: background (always on), catchments, topography, locations, and range
- Each optional layer can now be toggled independently via checkboxes in the UI

### Fixed

- Layer configuration now provides a clearer, more intuitive interface
- Users can easily select which radar layers to display without editing arrays

## [1.0.3] - 2025-12-05

### Fixed

- Simplified layers schema to use ["str"] format for proper multi-select support
- Fixed "does not match regular expression" error when saving configuration

## [1.0.2] - 2025-12-05

### Fixed

- Fixed config.json schema to use correct Home Assistant format
- Layers configuration now properly supports multi-select checkboxes using match() patterns
- Default selections for "background" and "locations" layers maintained

## [1.0.1] - 2025-12-05

### Changed

- Fixed layers configuration to support multi-select checkboxes instead of radio buttons (incorrect format - fixed in 1.0.2)

## [1.0.0] - 2025-01-04

### Added

- Initial release as Home Assistant addon
- Support for Australian BoM radar downloads
- Animated GIF creation with configurable frame rates
- Individual frame export for LLM Vision analysis
- Multiple radar overlay support (up to 3 radars)
- Residential location marker with house icon
- Configurable radar layers (background, locations, catchments, topography)
- Timezone support for timestamps
- Automatic updates via configurable interval
- Direct integration with Home Assistant (no SMB required)
- Comprehensive radar reference guide (RADARS.md)
- Multi-architecture support (amd64, aarch64, armhf, armv7, i386)

### Features

- Downloads latest 5 radar frames from BoM FTP server
- Creates smooth animated radar loops
- Saves individual PNG images for AI analysis
- Geographic positioning of multiple radars
- Customizable GIF animation settings
- Local file storage in /config/www
- Backward compatibility with standalone Docker mode

### Documentation

- Complete installation guide
- Configuration examples
- Troubleshooting section
- Full radar location reference by state
- Dashboard integration examples
