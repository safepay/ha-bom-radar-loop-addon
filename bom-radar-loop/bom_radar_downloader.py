#!/usr/bin/env python3
import io
import ftplib
import hashlib
import json
import os
import shutil
import sys
import asyncio
import logging
import signal
import time
import urllib.request
import urllib.error
from PIL import Image, ImageDraw, ImageFont, ImageChops
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
import pytz
import math
from radar_metadata import (
    RADAR_METADATA,
    STATION_LABEL_TO_PREFIX,
    RANGE_LABEL_TO_DIGIT,
)

VERSION = '2.0.0'

# --- Image pipeline constants ---
RADAR_IMAGE_SIZE = 512          # BOM radar PNGs are always 512x512
COPYRIGHT_STRIP_PX = 16         # Top pixels containing BOM copyright text
TIMESTAMP_STRIP_PX = 20         # Bottom pixels containing BOM timestamp text
FRAME_COUNT = 5                  # Number of most-recent radar frames to fetch
OSM_TILE_SIZE = 256              # OpenStreetMap tile dimensions (px)
OSM_SUPERSAMPLE_SIZE = 1024     # High-res OSM composite before downsampling

# BOM product IDs end in a range digit. Each range is a separate 512x512 image
# covering a different radius, so the smaller ranges carry finer detail. The
# interactive card treats these as a home-focused "resolution pyramid" and
# switches between them as the user zooms. native_zoom is the slippy-map zoom
# level at which that range's detail is best matched.
#   digit: (range_radius_km, native_map_zoom)
RANGE_INFO = {
    '1': (512, 7),
    '2': (256, 8),
    '3': (128, 9),
    '4': (64, 10),
}

# Check for Home Assistant addon options file or fallback to config.yaml
OPTIONS_FILE = Path('/data/options.json')
CONFIG_FILE = Path('/config/config.yaml')


class MapTileProvider:
    """Handles fetching and caching of OpenStreetMap tiles"""

    # OpenStreetMap tile server URL
    OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

    # Cache expiry: 30 days (map tiles rarely change)
    CACHE_EXPIRY_SECONDS = 30 * 24 * 3600

    def __init__(self, cache_dir):
        """
        Initialize the map tile provider

        Args:
            cache_dir: Directory path for persistent tile cache
        """
        self.cache_dir = Path(cache_dir)
        self._tile_cache_max = 256
        self._memory_cache = OrderedDict()  # LRU cache capped at 256 tiles (~64 MB)
        self.USER_AGENT = f"HomeAssistant-BoM-Radar-Addon/{VERSION} (https://github.com/safepay/ha-bom-radar-loop-addon)"

        # Create cache directory if it doesn't exist
        if not self.cache_dir.exists():
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            logging.info(f"Created tile cache directory: {self.cache_dir}")

    def _lru_insert(self, key, value):
        """Insert a tile into the LRU memory cache, evicting the oldest if full."""
        if key in self._memory_cache:
            self._memory_cache.move_to_end(key)
        elif len(self._memory_cache) >= self._tile_cache_max:
            oldest, _ = self._memory_cache.popitem(last=False)
            logging.debug(f"LRU evicted tile {oldest} from memory cache")
        self._memory_cache[key] = value

    @staticmethod
    def latlon_to_tile(lat, lon, zoom):
        """
        Convert latitude/longitude to tile coordinates at given zoom level

        Args:
            lat: Latitude in decimal degrees
            lon: Longitude in decimal degrees
            zoom: Zoom level (0-19)

        Returns:
            Tuple of (tile_x, tile_y)
        """
        lat_rad = math.radians(lat)
        n = 2.0 ** zoom
        tile_x = int((lon + 180.0) / 360.0 * n)
        tile_y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
        return (tile_x, tile_y)

    @staticmethod
    def tile_to_latlon(tile_x, tile_y, zoom):
        """
        Convert tile coordinates to latitude/longitude of tile's NW corner

        Args:
            tile_x: Tile X coordinate
            tile_y: Tile Y coordinate
            zoom: Zoom level

        Returns:
            Tuple of (lat, lon)
        """
        n = 2.0 ** zoom
        lon = tile_x / n * 360.0 - 180.0
        lat_rad = math.atan(math.sinh(math.pi * (1 - 2 * tile_y / n)))
        lat = math.degrees(lat_rad)
        return (lat, lon)

    def fetch_tile(self, z, x, y):
        """
        Fetch a single tile with caching

        Args:
            z: Zoom level
            x: Tile X coordinate
            y: Tile Y coordinate

        Returns:
            PIL Image object (256x256 pixels)
        """
        cache_key = f"{z}/{x}/{y}"
        if cache_key in self._memory_cache:  # LRU: move to end on hit
            logging.debug(f"Tile {cache_key} loaded from memory cache")
            self._memory_cache.move_to_end(cache_key)
            return self._memory_cache[cache_key]

        cache_path = self.cache_dir / str(z) / str(x) / f"{y}.png"

        if cache_path.exists():
            cache_age = time.time() - cache_path.stat().st_mtime
            if cache_age < self.CACHE_EXPIRY_SECONDS:
                logging.debug(f"Tile {cache_key} loaded from disk cache (age: {cache_age/86400:.1f} days)")
                tile = Image.open(cache_path).convert('RGBA')
                self._lru_insert(cache_key, tile)
                return tile
            else:
                logging.debug(f"Tile {cache_key} cache expired, re-downloading")

        url = self.OSM_TILE_URL.format(z=z, x=x, y=y)
        logging.info(f"Downloading tile: {cache_key}")

        try:
            req = urllib.request.Request(url, headers={'User-Agent': self.USER_AGENT})
            with urllib.request.urlopen(req, timeout=10) as response:
                tile_data = response.read()
                tile = Image.open(io.BytesIO(tile_data)).convert('RGBA')

            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tile.save(cache_path, 'PNG')
            logging.debug(f"Tile {cache_key} saved to disk cache")
            self._lru_insert(cache_key, tile)

            return tile

        except Exception as e:
            logging.error(f"Failed to download tile {cache_key}: {e}")
            return Image.new('RGBA', (256, 256), (200, 200, 200, 255))

    def create_background(self, lat, lon, zoom, size=1024):
        """
        Create a stitched map background centered on given coordinates

        Args:
            lat: Center latitude in decimal degrees
            lon: Center longitude in decimal degrees
            zoom: Zoom level
            size: Output size in pixels (default: 1024x1024)

        Returns:
            PIL Image object (size x size pixels)
        """
        logging.info(f"Creating OSM background: lat={lat}, lon={lon}, zoom={zoom}, size={size}x{size}")

        # Calculate exact tile coordinates (with fractional part for sub-tile precision)
        n = 2.0 ** zoom
        exact_x = (lon + 180.0) / 360.0 * n
        exact_y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n

        # Get integer tile coordinates
        center_tile_x = int(exact_x)
        center_tile_y = int(exact_y)

        # Fetch a larger grid to allow for sub-tile centering
        # e.g. for 1024x1024 output (4x4 tiles), fetch 6x6 tiles for margin
        tiles_per_side = (size // OSM_TILE_SIZE) + 2  # Add 2 for margin
        half_tiles = tiles_per_side // 2

        # Calculate tile range
        start_x = center_tile_x - half_tiles
        start_y = center_tile_y - half_tiles

        # Create the stitched image (larger than needed)
        stitched_size = tiles_per_side * OSM_TILE_SIZE
        stitched = Image.new('RGBA', (stitched_size, stitched_size))

        # Fetch and paste each tile
        for dy in range(tiles_per_side):
            for dx in range(tiles_per_side):
                tile_x = start_x + dx
                tile_y = start_y + dy

                tile = self.fetch_tile(zoom, tile_x, tile_y)

                paste_x = dx * OSM_TILE_SIZE
                paste_y = dy * OSM_TILE_SIZE
                stitched.paste(tile, (paste_x, paste_y))

        logging.debug(f"Stitched {tiles_per_side}x{tiles_per_side} tiles into {stitched.size} image")

        # Calculate exact pixel position in stitched image
        pixel_x = (exact_x - start_x) * OSM_TILE_SIZE
        pixel_y = (exact_y - start_y) * OSM_TILE_SIZE

        # Crop to center the image on exact coordinates
        crop_left = int(pixel_x - size / 2)
        crop_top = int(pixel_y - size / 2)
        crop_right = crop_left + size
        crop_bottom = crop_top + size

        # Ensure we're within bounds (should always be true with margin)
        if crop_left >= 0 and crop_top >= 0 and crop_right <= stitched.width and crop_bottom <= stitched.height:
            centered = stitched.crop((crop_left, crop_top, crop_right, crop_bottom))
            logging.debug(f"Cropped to {size}x{size} centered on exact coordinates ({pixel_x:.1f}, {pixel_y:.1f})")
        else:
            # Fallback - shouldn't happen with margin
            logging.warning(f"Crop bounds exceeded (margin insufficient), using rough centering")
            crop_left = max(0, crop_left)
            crop_top = max(0, crop_top)
            crop_right = min(stitched.width, crop_right)
            crop_bottom = min(stitched.height, crop_bottom)
            centered = stitched.crop((crop_left, crop_top, crop_right, crop_bottom))

        return centered


class Config:
    """Configuration management for Home Assistant addon"""

    @staticmethod
    def load():
        """Load configuration from Home Assistant addon options or config file"""

        # Try Home Assistant addon options first
        if OPTIONS_FILE.exists():
            logging.info(f'Loading configuration from Home Assistant addon: {OPTIONS_FILE}')

            with open(OPTIONS_FILE, 'r') as file:
                options = json.load(file)

            # Build output path - Home Assistant addons have access to /config
            output_path = options.get('output_path', 'www/bom_radar')
            output_directory = f'/config/{output_path}'

            # Build layers list from boolean options
            # Background is always included first (not editable)
            layers = ['background']

            # Add optional layers based on user selection (max 4 layers total including background)
            if options.get('layer_catchments', False):
                layers.append('catchments')
            if options.get('layer_topography', False):
                layers.append('topography')
            if options.get('layer_locations', False):
                layers.append('locations')
            if options.get('layer_range', False):
                layers.append('range')

            # Resolve the station picker + shared range into BOM product IDs.
            # The config stores a station label (e.g. "VIC - Melbourne
            # (Laverton)") and a single range label ("256 km"); the product ID
            # is the station's prefix + the range digit. Second/third radars use
            # the same range as the primary, so a range mismatch is impossible.
            #
            # The station/range path is taken whenever 'radar_station' is
            # present. Under HA that is always: config.json gives radar_station
            # a default, so the Supervisor injects it even for a user upgrading
            # from the old product-ID schema - their previous radar_product_id
            # is dropped and they fall back to the Melbourne default until they
            # re-select (see CHANGELOG). The legacy else-branch below therefore
            # only runs for an options dict that predates the split and has no
            # radar_station at all (e.g. a hand-trimmed options file), not for a
            # normal add-on upgrade.
            range_digit = RANGE_LABEL_TO_DIGIT.get(options.get('radar_range', '256 km'), '2')

            def _station_product_id(label, role):
                prefix = STATION_LABEL_TO_PREFIX.get(label)
                if prefix is None:
                    logging.warning(
                        f"{role} radar station '{label}' is not recognised; "
                        "falling back to Melbourne (IDR02)."
                    )
                    prefix = 'IDR02'
                return prefix + range_digit

            if 'radar_station' in options:
                product_id = _station_product_id(
                    options.get('radar_station', 'VIC - Melbourne (Laverton)'), 'Primary'
                )
                second_radar_product_id = (
                    _station_product_id(options['second_radar_station'], 'Second')
                    if options.get('second_radar_station') else None
                )
                third_radar_product_id = (
                    _station_product_id(options['third_radar_station'], 'Third')
                    if options.get('third_radar_station') else None
                )
            else:
                # Legacy fallback (see note above): an options dict with no
                # radar_station, so read raw product IDs as typed.
                product_id = options.get('radar_product_id', 'IDR022')
                second_radar_product_id = options.get('second_radar_product_id')
                third_radar_product_id = options.get('third_radar_product_id')

            return {
                # Radar settings
                'product_id': product_id,
                'timezone': options.get('timezone', 'Australia/Melbourne'),

                # Background type
                'background_type': options.get('background_type', 'bom'),

                # Interactive map: how many range levels to download per station
                # ('minimal' | 'standard' | 'high') for the card's zoom pyramid.
                'generate_map_assets': True,
                'map_detail': options.get('map_detail', 'standard'),

                # Scheduler settings (always enabled in addon mode)
                'scheduler_enabled': True,
                'update_interval': int(options.get('update_interval', 600)),
                'retry_on_error': True,
                'retry_interval': 60,

                # Layers
                'layers': layers,

                # Output settings
                'output_directory': output_directory,
                'animated_gif_filename': 'radar_animated.gif',
                'timestamp_filename': 'radar_last_update.txt',
                'legend_file': '/app/radar-colour-bar.png',

                # GIF settings
                'gif_duration': int(options.get('gif_duration', 500)),
                'gif_last_frame_duration': int(options.get('gif_last_frame_duration', 1000)),
                'gif_loop': 0,

                # Logging
                'log_level': 'INFO',

                # Residential location marker
                'residential_enabled': options.get('residential_location_enabled', False),
                'residential_lat': float(options.get('residential_latitude', -37.8136)),
                'residential_lon': float(options.get('residential_longitude', 144.9631)),

                # Second radar
                'second_radar_enabled': options.get('second_radar_enabled', False),
                'second_radar_product_id': second_radar_product_id,

                # Third radar
                'third_radar_enabled': options.get('third_radar_enabled', False),
                'third_radar_product_id': third_radar_product_id,

                # Home Assistant addon mode (no SMB needed)
                'addon_mode': True,
            }

        # Fallback to config.yaml for backward compatibility
        elif CONFIG_FILE.exists():
            logging.info(f'Loading configuration from config file: {CONFIG_FILE}')
            try:
                import yaml
            except ImportError:
                logging.error("YAML config support requires 'PyYAML'. Install with: pip install PyYAML")
                sys.exit(1)

            with open(CONFIG_FILE, 'r') as file:
                config = yaml.safe_load(file)

            radar = config.get('radar', {})
            scheduler = config.get('scheduler', {})
            smb = config.get('smb', {})
            output = config.get('output', {})
            gif = config.get('gif', {})
            log_config = config.get('logging', {})
            residential = config.get('residential_location', {})
            second_radar = config.get('second_radar', {})
            third_radar = config.get('third_radar', {})

            return {
                # Radar settings
                'product_id': os.getenv('PRODUCT_ID', radar.get('product_id', 'IDR022')),
                'timezone': os.getenv('TIMEZONE', radar.get('timezone', 'Australia/Melbourne')),

                # Background type
                'background_type': os.getenv('BACKGROUND_TYPE', radar.get('background_type', 'bom')),

                # Interactive map
                'generate_map_assets': str(os.getenv('GENERATE_MAP_ASSETS', radar.get('generate_map_assets', True))).lower() == 'true',
                'map_detail': os.getenv('MAP_DETAIL', radar.get('map_detail', 'standard')),

                # Scheduler settings
                'scheduler_enabled': os.getenv('SCHEDULER_ENABLED', str(scheduler.get('enabled', True))).lower() == 'true',
                'update_interval': int(os.getenv('UPDATE_INTERVAL', scheduler.get('update_interval', 600))),
                'retry_on_error': scheduler.get('retry_on_error', True),
                'retry_interval': int(os.getenv('RETRY_INTERVAL', scheduler.get('retry_interval', 60))),

                # SMB settings (for backward compatibility)
                'smb_server': os.getenv('SMB_SERVER', smb.get('server')),
                'smb_share': os.getenv('SMB_SHARE', smb.get('share')),
                'smb_username': os.getenv('SMB_USERNAME', smb.get('username')),
                'smb_password': os.getenv('SMB_PASSWORD', smb.get('password')),
                'smb_remote_path': os.getenv('SMB_REMOTE_PATH', smb.get('remote_path')),

                # Layers
                'layers': config.get('layers', ['background', 'catchments', 'topography', 'locations']),

                # Output settings
                'output_directory': os.getenv('OUTPUT_DIR', output.get('directory', '/images')),
                'animated_gif_filename': os.getenv('ANIMATED_GIF', output.get('animated_gif', 'radar_animated.gif')),
                'timestamp_filename': os.getenv('TIMESTAMP_FILE', output.get('timestamp_file', 'radar_last_update.txt')),
                'legend_file': os.getenv('LEGEND_FILE', output.get('legend_file', '/app/radar-colour-bar.png')),

                # GIF settings
                'gif_duration': int(os.getenv('GIF_DURATION', gif.get('duration', 500))),
                'gif_last_frame_duration': int(os.getenv('GIF_LAST_FRAME_DURATION', gif.get('last_frame_duration', 1000))),
                'gif_loop': int(os.getenv('GIF_LOOP', gif.get('loop', 0))),

                # Logging
                'log_level': os.getenv('LOG_LEVEL', log_config.get('level', 'INFO')).upper(),

                # Residential location marker
                'residential_enabled': residential.get('enabled', False),
                'residential_lat': residential.get('latitude'),
                'residential_lon': residential.get('longitude'),

                # Second radar
                'second_radar_enabled': second_radar.get('enabled', False),
                'second_radar_product_id': second_radar.get('product_id'),

                # Third radar
                'third_radar_enabled': third_radar.get('enabled', False),
                'third_radar_product_id': third_radar.get('product_id'),

                # Not in addon mode
                'addon_mode': False,
            }

        else:
            logging.error('No configuration file found!')
            logging.error(f'Checked: {OPTIONS_FILE}, {CONFIG_FILE}')
            sys.exit(1)


class RadarProcessor:
    """Processes radar images from BOM FTP"""

    def __init__(self, config):
        self.config = config
        self.frames = []
        self.timestamps = []
        self.saved_filenames = []

        # Create output directory if it doesn't exist
        os.makedirs(self.config['output_directory'], exist_ok=True)

        # Initialize map tile provider for OSM backgrounds
        tile_cache_dir = os.path.join(self.config['output_directory'], 'tile_cache')
        self.tile_provider = MapTileProvider(tile_cache_dir)
    
    def validate_config(self):
        """Validate configuration values and warn about potential issues.

        Checks product IDs against the known radar database and validates
        coordinate ranges. Logs warnings for unknown IDs (new radars added
        to BOM may not yet be in the local metadata) and errors for
        obviously-invalid coordinate values.

        Also validates secondary/tertiary radar compatibility:
        - Secondary and tertiary radars must use the same range as the primary
          (last digit of product ID must match).
        - Secondary and tertiary radars must be from a different physical station
          than the primary, and from each other (station prefix must differ).
        """
        issues = []

        # Validate primary product ID
        pid = self.config.get('product_id', '')
        if pid not in RADAR_METADATA:
            logging.warning(
                f"Primary radar product ID '{pid}' not found in radar_metadata.py. "
                "House marker positioning may be inaccurate."
            )

        # Validate optional secondary/tertiary product IDs
        primary_range = pid[-1]
        primary_prefix = pid[:-1]
        enabled_secondaries = []
        for label, key in [('Second', 'second_radar_product_id'), ('Third', 'third_radar_product_id')]:
            if self.config.get(f'{label.lower()}_radar_enabled') and self.config.get(key):
                sid = self.config[key]
                if sid not in RADAR_METADATA:
                    logging.warning(
                        f"{label} radar product ID '{sid}' not found in "
                        "radar_metadata.py. Radar offset calculation may be inaccurate."
                    )
                sid_range = sid[-1]
                sid_prefix = sid[:-1]
                if sid_range != primary_range:
                    issues.append(
                        f"{label} radar '{sid}' has range digit '{sid_range}' but primary "
                        f"radar '{pid}' has range digit '{primary_range}'. Secondary and "
                        f"tertiary radars must use the same range as the primary."
                    )
                if sid_prefix == primary_prefix:
                    issues.append(
                        f"{label} radar '{sid}' shares station prefix '{sid_prefix}' with "
                        f"primary radar '{pid}'. Secondary and tertiary radars must be "
                        f"different stations from the primary."
                    )
                enabled_secondaries.append((label, sid, sid_prefix))

        if len(enabled_secondaries) == 2:
            _, sid_a, prefix_a = enabled_secondaries[0]
            _, sid_b, prefix_b = enabled_secondaries[1]
            if prefix_a == prefix_b:
                issues.append(
                    f"Second radar '{sid_a}' and third radar '{sid_b}' share the same "
                    f"station prefix '{prefix_a}'. Secondary and tertiary radars must "
                    f"be different stations from each other."
                )

        # Validate that the chosen radars actually cover a connected area. At the
        # widest available range, every secondary/tertiary radar should overlap
        # the primary's coverage; otherwise the user has picked far-apart stations
        # (e.g. Melbourne + Canberra + Perth) that can never form one picture.
        primary_widest = self.widest_bounds(pid)
        if primary_widest is not None:
            for label, sid, _prefix in enabled_secondaries:
                sid_widest = self.widest_bounds(sid)
                if sid_widest is None:
                    continue  # Unknown metadata already warned about above.
                if not self._boxes_overlap(primary_widest, sid_widest):
                    issues.append(
                        f"{label} radar '{sid}' does not overlap the primary radar "
                        f"'{pid}' even at their widest range. Choose radars whose "
                        f"coverage areas are adjacent so they form one continuous map."
                    )

        # Validate residential coordinates
        if self.config.get('residential_enabled'):
            lat = self.config.get('residential_lat')
            lon = self.config.get('residential_lon')
            if lat is None or lon is None:
                issues.append("Residential location is enabled but lat/lon are not set")
            else:
                if not (-90.0 <= float(lat) <= 90.0):
                    issues.append(f"residential_latitude {lat} is out of valid range [-90, 90]")
                if not (-180.0 <= float(lon) <= 180.0):
                    issues.append(f"residential_longitude {lon} is out of valid range [-180, 180]")

        # Validate timezone
        tz_str = self.config.get('timezone', '')
        try:
            pytz.timezone(tz_str)
        except pytz.exceptions.UnknownTimeZoneError:
            issues.append(f"Unknown timezone '{tz_str}'. Check pytz timezone names.")

        for issue in issues:
            logging.error(f"Config validation error: {issue}")

        return len(issues) == 0

    def load_legend(self):
        """Load the legend image"""
        legend_path = self.config['legend_file']

        if os.path.exists(legend_path):
            legend_image = Image.open(legend_path).convert('RGBA')
            logging.info(f"Loaded legend image: {legend_path} - Size: {legend_image.size}")
            return legend_image
        else:
            logging.warning(f"Legend image not found at {legend_path}")
            return None

    def load_house_icon(self):
        """Load house icon from PNG file

        Returns:
            PIL Image object with RGBA mode, or None if not found
        """
        try:
            # Check multiple possible locations for the icon
            possible_paths = [
                '/app/home-circle-dark.png',
                'home-circle-dark.png',
                os.path.join(os.path.dirname(__file__), 'home-circle-dark.png')
            ]

            icon_path = None
            for path in possible_paths:
                if os.path.exists(path):
                    icon_path = path
                    break

            if icon_path is None:
                logging.error(f"House icon PNG file not found. Tried: {possible_paths}")
                return None

            # Load PNG directly with PIL
            icon = Image.open(icon_path).convert('RGBA')

            logging.debug(f"Loaded house icon from {icon_path}: {icon.size}")
            return icon

        except Exception as e:
            logging.error(f"Error loading house icon: {e}")
            return None

    def get_optimal_zoom(self, product_id):
        """
        Calculate optimal zoom level for OSM tiles based on radar range

        Args:
            product_id: BOM product ID (e.g., 'IDR632' for 256km)

        Returns:
            int: Optimal zoom level for map tiles
        """
        # Extract range indicator from product ID
        # The LAST digit indicates range: 1=512km, 2=256km, 3=128km, 4=64km
        # Examples: IDR631=512km, IDR632=256km, IDR633=128km, IDR634=64km
        # Note: Range refers to radius, so diameter is 2x (e.g., 256km range = 512km diameter)
        # Lower zoom for larger coverage areas provides better text readability
        if len(product_id) >= 4:
            range_digit = product_id[-1]  # Last digit indicates the range
            zoom_map = {
                '1': 7,   # 512km range (1024km diameter coverage)
                '2': 8,   # 256km range (512km diameter coverage)
                '3': 9,   # 128km range (256km diameter coverage)
                '4': 10   # 64km range (128km diameter coverage)
            }
            zoom = zoom_map.get(range_digit, 8)
            logging.info(f"Product {product_id} - range digit: {range_digit}, zoom level: {zoom}")
            return zoom
        else:
            # Default to zoom 8 (good for 256km range radars)
            logging.warning(f"Could not determine range from product ID {product_id}, using default zoom 8")
            return 8

    def create_base_image(self, product_id):
        """
        Create base image with selected background type (BoM or OSM)

        Args:
            product_id: BOM product ID

        Returns:
            PIL Image object (512x512 RGBA)
        """
        background_type = self.config['background_type']

        if background_type == 'openstreetmap':
            logging.info(f"Creating OpenStreetMap background for {product_id}")

            # Get radar coordinates from metadata
            if product_id not in RADAR_METADATA:
                logging.error(f"Product {product_id} not found in radar metadata, falling back to BoM background")
                return self.create_bom_base_image(product_id)

            lat, lon, km_per_pixel = RADAR_METADATA[product_id]
            logging.info(f"Radar center: lat={lat}, lon={lon}")

            # Calculate optimal zoom level
            zoom = self.get_optimal_zoom(product_id)

            # Create high-resolution OSM background then downsample for quality
            try:
                osm_background = self.tile_provider.create_background(
                    lat, lon, zoom, size=OSM_SUPERSAMPLE_SIZE
                )

                # Downsample to radar image size with high-quality antialiasing
                osm_resized = osm_background.resize(
                    (RADAR_IMAGE_SIZE, RADAR_IMAGE_SIZE),
                    Image.Resampling.LANCZOS
                )
                logging.info(f"Created OSM background: {osm_resized.size}")

                return osm_resized

            except Exception as e:
                logging.error(f"Failed to create OSM background: {e}")
                logging.info("Falling back to BoM background")
                return self.create_bom_base_image(product_id)

        else:
            # Use BoM background with layers
            return self.create_bom_base_image(product_id)

    def create_bom_base_image(self, product_id):
        """
        Create base image using BoM layers (original behavior)

        Args:
            product_id: BOM product ID

        Returns:
            PIL Image object (512x512 RGBA) with background and optional layers
        """
        logging.info(f"Creating BoM background for {product_id}")

        # Start with blank radar-sized image
        base_image = Image.new('RGBA', (RADAR_IMAGE_SIZE, RADAR_IMAGE_SIZE), (255, 255, 255, 0))

        # Connect to FTP and build composite layers
        try:
            ftp = ftplib.FTP('ftp.bom.gov.au', timeout=30)
            ftp.login()
            ftp.cwd('anon/gen/radar_transparencies/')

            for layer in self.config['layers']:
                filename = f"{product_id}.{layer}.png"
                logging.debug(f"Downloading layer: {layer}")
                file_obj = io.BytesIO()
                ftp.retrbinary('RETR ' + filename, file_obj.write)
                file_obj.seek(0)

                image = Image.open(file_obj).convert('RGBA')
                base_image.paste(image, (0, 0), image)
                logging.debug(f"Added layer: {layer}")

            ftp.quit()
            logging.info(f"BoM base image with all layers created: {base_image.size}")

        except Exception as e:
            logging.error(f"Error creating BoM base image: {e}")

        return base_image

    def get_radar_metadata(self, product_id):
        """Get radar center coordinates and scale from product ID

        Retrieves metadata from the radar_metadata module which contains
        information for all Australian BOM radars.

        Returns:
            tuple: (latitude, longitude, km_per_pixel)
        """
        metadata = RADAR_METADATA.get(product_id)
        if metadata is None:
            logging.warning(f"Radar metadata not found for {product_id}. Using defaults. "
                          f"House marker may not be accurately positioned.")
            return (0, 0, 1.0)
        return metadata

    def latlon_to_pixel(self, lat, lon, radar_lat, radar_lon, km_per_pixel, image_size):
        """Convert latitude/longitude to pixel coordinates on radar image

        This uses a simple approximation assuming the radar image is centered
        on the radar location and uses a linear projection.

        Note: BOM radar images are always 512x512 pixels. The composite image
        may be taller due to the legend at the bottom, but the radar center
        is always at (256, 256) in the radar portion of the image.
        """
        # Earth's radius in km
        R = 6371.0

        # Convert to radians
        lat1 = math.radians(radar_lat)
        lon1 = math.radians(radar_lon)
        lat2 = math.radians(lat)
        lon2 = math.radians(lon)

        # Calculate distance in km using Haversine formula
        dlat = lat2 - lat1
        dlon = lon2 - lon1

        # For small distances, we can use a simpler approximation
        # Distance in km (north is positive)
        dy = dlat * R
        # Distance in km (east is positive)
        dx = dlon * R * math.cos(lat1)

        # Convert km to pixels
        # BOM radar images are always RADAR_IMAGE_SIZE square; center is at the midpoint
        # regardless of the total composite image size (which includes legend)
        center_x = RADAR_IMAGE_SIZE // 2
        center_y = RADAR_IMAGE_SIZE // 2

        # Calculate pixel position
        # Note: y increases downward in images, so we subtract dy
        pixel_x = center_x + int(dx / km_per_pixel)
        pixel_y = center_y - int(dy / km_per_pixel)

        logging.debug(f"Converted ({lat}, {lon}) to pixel ({pixel_x}, {pixel_y})")
        logging.debug(f"Offset from radar: dx={dx:.2f}km, dy={dy:.2f}km")
        logging.debug(f"Radar center: ({center_x}, {center_y}), Image size: {image_size}")

        return (pixel_x, pixel_y)

    def add_house_marker(self, frame, house_icon):
        """Add house icon to a radar frame at the configured residential location"""
        if not self.config['residential_enabled']:
            return frame

        lat = self.config['residential_lat']
        lon = self.config['residential_lon']

        if lat is None or lon is None:
            logging.warning("Residential location enabled but coordinates not provided")
            return frame

        # Get radar metadata
        product_id = self.config['product_id']
        radar_lat, radar_lon, km_per_pixel = self.get_radar_metadata(product_id)

        # Convert lat/lon to pixel coordinates
        pixel_x, pixel_y = self.latlon_to_pixel(
            lat, lon, radar_lat, radar_lon, km_per_pixel, frame.size
        )

        # Check if coordinates are within image bounds
        icon_size = house_icon.size[0]
        if (0 <= pixel_x < frame.size[0] and 0 <= pixel_y < frame.size[1]):
            # Calculate position to center the icon on the coordinates
            paste_x = pixel_x - icon_size // 2
            paste_y = pixel_y - icon_size // 2

            # Paste the house icon onto the frame
            frame.paste(house_icon, (paste_x, paste_y), house_icon)
            logging.debug(f"Added house marker at pixel ({pixel_x}, {pixel_y})")
        else:
            logging.warning(f"Residential location ({lat}, {lon}) is outside radar image bounds")

        return frame

    def remove_copyright(self, image):
        """Remove top copyright strip from radar image by making it transparent"""
        img = image.copy()
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, img.width - 1, COPYRIGHT_STRIP_PX - 1], fill=(0, 0, 0, 0))
        logging.debug(f"Removed copyright (top {COPYRIGHT_STRIP_PX}px) from image {img.size}")
        return img

    def make_timestamp_transparent(self, image):
        """Make timestamp text at bottom of image transparent while preserving radar pixels

        BOM radar images have timestamp text in pure black (RGB 0,0,0) at the bottom.
        The background is already transparent. This function removes only the black text
        while preserving any colored radar data that may overlay the timestamp area.

        Args:
            image: PIL Image object in RGBA mode

        Returns:
            PIL Image with timestamp text made transparent
        """
        img = image.copy()
        width, height = img.size
        pixels = img.load()

        # The timestamp text is in the bottom pixels
        timestamp_region_height = TIMESTAMP_STRIP_PX
        start_y = max(0, height - timestamp_region_height)

        # Target pure black (RGB 0,0,0) timestamp text
        # Radar data is never this color, so we can safely remove it
        for y in range(start_y, height):
            for x in range(width):
                r, g, b, a = pixels[x, y]

                # Make black pixels transparent (timestamp text)
                # Allow slight tolerance (≤2) for compression artifacts
                if r <= 2 and g <= 2 and b <= 2:
                    pixels[x, y] = (0, 0, 0, 0)  # Make transparent

        logging.debug(f"Made timestamp text (RGB 0,0,0) transparent in bottom {timestamp_region_height}px of image {img.size}")
        return img

    def add_legend_bar(self, image):
        """Add the color scale legend bar at the bottom of the image

        Args:
            image: PIL Image object in RGBA mode (512x512)

        Returns:
            PIL Image with legend bar added at bottom (512x520)
        """
        # Load legend
        legend = self.load_legend()
        if legend is None:
            logging.warning("Could not load legend, returning image without legend")
            return image

        legend_width, legend_height = legend.size  # Should be 492x8
        img_width, img_height = image.size  # Should be 512x512

        # Stretch legend to match image width
        legend_stretched = legend.resize((img_width, legend_height), Image.Resampling.LANCZOS)

        # Create new image with extra height for legend
        new_height = img_height + legend_height
        extended = Image.new('RGBA', (img_width, new_height), (255, 255, 255, 255))

        # Paste original image at top
        extended.paste(image, (0, 0), image)

        # Paste stretched legend at bottom (full width)
        legend_y = img_height  # At the bottom
        extended.paste(legend_stretched, (0, legend_y), legend_stretched)

        logging.debug(f"Added legend bar at bottom: final size {extended.size}")
        return extended

    def add_timestamp_overlay(self, image, timestamp_str):
        """Add timestamp overlay in top-left corner with semi-transparent background

        Args:
            image: PIL Image object in RGBA mode (512x520 with legend)
            timestamp_str: Timestamp string in YYYYMMDDHHmm format

        Returns:
            PIL Image with timestamp overlay in top-left corner
        """
        img = image.copy()
        draw = ImageDraw.Draw(img)

        try:
            # Parse timestamp (UTC) and convert to local timezone
            dt_utc = datetime.strptime(timestamp_str, "%Y%m%d%H%M")
            dt_utc = pytz.utc.localize(dt_utc)
            local_tz = pytz.timezone(self.config['timezone'])
            dt_local = dt_utc.astimezone(local_tz)

            time_str = dt_local.strftime('%I:%M %p').lstrip('0').lower()

            # Try to use a nice font, fall back to default if not available
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 20)
            except:
                try:
                    font = ImageFont.truetype("arial.ttf", 20)
                except:
                    font = ImageFont.load_default()

            # Position in top-left with some padding
            text_x = 10
            text_y = 10
            padding = 5  # Padding around text inside the box

            # Get text bounding box
            bbox = draw.textbbox((text_x, text_y), time_str, font=font)

            # Draw opaque white background box
            box_coords = [
                bbox[0] - padding,  # left
                bbox[1] - padding,  # top
                bbox[2] + padding,  # right
                bbox[3] + padding   # bottom
            ]
            draw.rounded_rectangle(
                box_coords,
                radius=5,
                fill=(255, 255, 255, 255)  # Opaque white
            )

            # Draw dark grey text on top
            draw.text((text_x, text_y), time_str, font=font, fill=(64, 64, 64, 255))

            logging.debug(f"Added timestamp overlay: {time_str}")

        except Exception as e:
            logging.error(f"Error adding timestamp overlay: {e}")

        return img

    def calculate_radar_offset(self, primary_product_id, secondary_product_id):
        """Calculate pixel offset between two radars based on their geographic positions

        Args:
            primary_product_id: Product ID of primary radar
            secondary_product_id: Product ID of secondary radar

        Returns:
            tuple: (offset_x, offset_y) in pixels for positioning secondary radar relative to primary
        """
        # Get metadata for both radars
        primary_lat, primary_lon, primary_km_per_pixel = self.get_radar_metadata(primary_product_id)
        secondary_lat, secondary_lon, secondary_km_per_pixel = self.get_radar_metadata(secondary_product_id)

        logging.info(f"Primary radar ({primary_product_id}): lat={primary_lat}, lon={primary_lon}, scale={primary_km_per_pixel}")
        logging.info(f"Secondary radar ({secondary_product_id}): lat={secondary_lat}, lon={secondary_lon}, scale={secondary_km_per_pixel}")

        # Calculate the geographic distance between the two radar centers
        # Use the primary radar's scale for pixel conversion
        R = 6371.0  # Earth's radius in km

        # Convert to radians
        lat1 = math.radians(primary_lat)
        lon1 = math.radians(primary_lon)
        lat2 = math.radians(secondary_lat)
        lon2 = math.radians(secondary_lon)

        # Calculate distance in km
        dlat = lat2 - lat1
        dlon = lon2 - lon1

        # Distance in km (north is positive)
        dy = dlat * R
        # Distance in km (east is positive)
        dx = dlon * R * math.cos(lat1)

        # Convert km to pixels using primary radar's scale
        offset_x = int(dx / primary_km_per_pixel)
        offset_y = -int(dy / primary_km_per_pixel)  # Negative because y increases downward

        logging.info(f"Radar offset: dx={dx:.2f}km, dy={dy:.2f}km -> pixels=({offset_x}, {offset_y})")

        return (offset_x, offset_y)

    def download_radar_frames(self, ftp, ftp_files, product_id, label, images_out):
        """Download the most recent radar frames for a single radar product.

        Args:
            ftp: Active ftplib.FTP connection, already cwd'd to /anon/gen/radar/
            ftp_files: Pre-fetched directory listing from ftp.nlst()
            product_id: BOM product ID string (e.g. 'IDR022')
            label: Human-readable label for log messages ('primary', 'second', 'third')
            images_out: Dict to populate with {timestamp: PIL.Image} entries

        Returns:
            bool: True if any frames were downloaded, False if radar offline
        """
        all_files = [f for f in ftp_files
                     if f.startswith(product_id) and f.endswith('.png')]
        sorted_files = sorted(all_files, key=self.get_timestamp)
        files = sorted_files[-FRAME_COUNT:]

        logging.info(f"Found {len(all_files)} total radar files for {label} radar ({product_id})")
        if not files:
            logging.warning(f"{label.capitalize()} radar is offline - no files available")
            return False

        logging.info(f"Selected most recent {len(files)}: {[f.split('.')[2] for f in files]}")
        for file in files:
            timestamp = self.get_timestamp(file)
            file_obj = io.BytesIO()
            try:
                ftp.retrbinary('RETR ' + file, file_obj.write)
                file_obj.seek(0)
                image = Image.open(file_obj).convert('RGBA')
                image = self.remove_copyright(image)
                image = self.make_timestamp_transparent(image)
                images_out[timestamp] = image
                logging.debug(f"Successfully processed {label} radar {file}")
            except ftplib.all_errors as e:
                logging.error(f"Error downloading {label} radar {file}: {e}")

        return len(images_out) > 0

    def get_timestamp(self, filename):
        """Extract timestamp from filename for sorting"""
        try:
            parts = filename.split('.')
            if len(parts) >= 3:
                return parts[2]  # YYYYMMDDHHmm
            return filename
        except:
            return filename
    
    def parse_timestamp(self, filename):
        """Parse timestamp from BOM radar filename"""
        try:
            datetime_str = self.get_timestamp(filename)
            if datetime_str == filename:
                return f"Last file: {filename}\nError: could not extract timestamp\n"
            dt_utc = datetime.strptime(datetime_str, "%Y%m%d%H%M")
            dt_utc = pytz.utc.localize(dt_utc)
            local_tz = pytz.timezone(self.config['timezone'])
            dt_local = dt_utc.astimezone(local_tz)
            utc_time = dt_utc.strftime("%Y-%m-%d %H:%M UTC")
            local_time = dt_local.strftime("%Y-%m-%d %H:%M %Z")
            logging.info(f"Last radar image - UTC: {utc_time}, Local: {local_time}")
            return f"UTC Time: {utc_time}; Local Time ({self.config['timezone']}): {local_time}\n"
        except Exception as e:
            logging.error(f"Error parsing timestamp from {filename}: {e}")
            return f"Last file: {filename}\nError parsing timestamp: {e}\n"
    
    def compute_radar_bounds(self, product_id):
        """Compute the WGS84 geographic bounding box of a radar's 512x512 image.

        BOM radar PNGs are square, centred on the radar, with a fixed
        km-per-pixel scale (from radar_metadata.py). The half-width of the
        image in kilometres is therefore (RADAR_IMAGE_SIZE / 2) * km_per_pixel.
        Converting that to degrees gives the south/west/north/east corners that
        an interactive map needs to place the frame as a georeferenced overlay.

        This is the inverse of latlon_to_pixel() and uses the same flat-earth
        approximation, which is accurate to well under a pixel for the 64-256km
        ranges these radars cover.

        Returns:
            dict with 'south'/'west'/'north'/'east' in decimal degrees, or
            None if the radar is not in the metadata table.
        """
        metadata = RADAR_METADATA.get(product_id)
        if metadata is None:
            return None

        lat, lon, km_per_pixel = metadata
        half_km = (RADAR_IMAGE_SIZE / 2.0) * km_per_pixel

        # 1 degree of latitude is ~111.32 km everywhere; longitude shrinks by
        # cos(latitude) as you move away from the equator.
        km_per_degree = 111.32
        deg_lat = half_km / km_per_degree
        cos_lat = math.cos(math.radians(lat))
        deg_lon = half_km / (km_per_degree * cos_lat) if abs(cos_lat) > 1e-9 else deg_lat

        return {
            'south': lat - deg_lat,
            'north': lat + deg_lat,
            'west': lon - deg_lon,
            'east': lon + deg_lon,
        }

    def _local_time_strings(self, timestamp):
        """Return (utc_label, local_label) for a BOM YYYYMMDDHHmm timestamp."""
        dt_utc = pytz.utc.localize(datetime.strptime(timestamp, "%Y%m%d%H%M"))
        dt_local = dt_utc.astimezone(pytz.timezone(self.config['timezone']))
        utc_label = dt_utc.strftime('%Y-%m-%d %H:%M UTC')
        local_label = dt_local.strftime('%I:%M %p').lstrip('0').lower()
        return utc_label, local_label

    def available_ranges(self, station_product_id):
        """List the product IDs for every known BOM range of a radar station.

        A station is identified by the product ID minus its final range digit.
        Returns IDs ordered widest-range first (512 -> 64km), so the first entry
        is the best choice for a zoomed-out view. The configured ID is always
        included even if it is missing from the metadata table.
        """
        prefix = station_product_id[:-1]
        ids = [prefix + digit for digit in ('1', '2', '3', '4') if (prefix + digit) in RADAR_METADATA]
        if station_product_id not in ids:
            ids.append(station_product_id)
        return ids

    @staticmethod
    def _boxes_overlap(a, b):
        """True if two lat/lon bounding boxes intersect at all."""
        return not (
            a['east'] < b['west'] or a['west'] > b['east'] or
            a['north'] < b['south'] or a['south'] > b['north']
        )

    def widest_bounds(self, station_product_id):
        """Geographic bounds of a station's widest available range, or None."""
        ranges = self.available_ranges(station_product_id)
        for pid in ranges:
            bounds = self.compute_radar_bounds(pid)
            if bounds is not None:
                return bounds
        return None

    def download_station_ranges(self, ftp, ftp_files, station_product_id,
                                reuse_images=None, wanted_digits=None):
        """Download the wanted BOM ranges for one radar station.

        wanted_digits selects which range levels to fetch ('1'=512km ... '4'=64km);
        the station's own configured range is always included (and reused via
        reuse_images to avoid downloading it twice). Ranges with no frames
        (offline / not published) are skipped. Returns a list of level dicts
        ordered widest-range first:
            [{ 'product_id', 'range_km', 'native_zoom', 'images': {ts: Image} }]
        """
        if wanted_digits is None:
            wanted_digits = {'1', '2', '3'}
        # Always keep the configured range, whatever detail level was chosen.
        wanted = set(wanted_digits) | {station_product_id[-1]}

        levels = []
        for pid in self.available_ranges(station_product_id):
            if pid[-1] not in wanted:
                continue
            km, native_zoom = RANGE_INFO.get(pid[-1], (256, 8))
            if reuse_images is not None and pid == station_product_id:
                images = reuse_images
            else:
                images = {}
                self.download_radar_frames(ftp, ftp_files, pid, f"{pid} ({km}km)", images)
            if images:
                levels.append({
                    'product_id': pid,
                    'range_km': km,
                    'native_zoom': native_zoom,
                    'images': images,
                })
        return levels

    def write_map_assets(self, radar_sets):
        """Write transparent per-range frames plus a manifest for the interactive card.

        Unlike the GIF pipeline (which flattens radar + background into one
        opaque image and discards geography), this emits the *transparent*
        radar frames un-composited, together with each range's geographic
        bounds and timestamps. A browser-side Lovelace card (bom-radar-card.js)
        overlays them on a live slippy map so the user can pan, zoom and animate.

        Each radar station may carry several range levels (64-512km). The card
        shows the finest level whose bounds still cover what the user is looking
        at, giving home-area detail that falls back gracefully to a wider range
        for rural locations outside the smaller radii.

        Args:
            radar_sets: list of (role, station_product_id, levels) where each
                level is a dict {product_id, range_km, native_zoom, images}.
        """
        out = self.config['output_directory']
        frames_dir = os.path.join(out, 'frames')
        os.makedirs(frames_dir, exist_ok=True)

        # Remove only frames older than a retention window, keeping the last few
        # generations. A browser that has not yet re-fetched the manifest is still
        # showing the previous run's frames; deleting every frame each run made
        # those 404 ("image not available"). Filenames are timestamp-based, so the
        # current frames are rewritten with a fresh mtime below and kept.
        retention = max(3600, int(self.config.get('update_interval', 600)) * 4)
        cutoff = time.time() - retention
        for stale in Path(frames_dir).glob('*.png'):
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
            except OSError as e:
                logging.debug(f"Could not remove stale frame {stale}: {e}")

        radars_manifest = []
        total_frames = 0
        published_ts = set()
        for role, station_pid, levels in radar_sets:
            level_entries = []
            for level in levels:
                pid = level['product_id']
                bounds = self.compute_radar_bounds(pid)
                if bounds is None:
                    logging.warning(
                        f"No metadata for {pid}; omitting that range from the map "
                        "manifest (frames cannot be georeferenced without a centre)."
                    )
                    continue

                # Each range keeps its OWN most-recent FRAME_COUNT frames. Ranges
                # are captured at different minute offsets, so they must not be
                # forced onto one shared timeline (that would drop frames and make
                # the card's animation repeat/blank).
                level_ts = sorted(level['images'].keys())[-FRAME_COUNT:]
                frame_entries = []
                for ts in level_ts:
                    filename = f"{pid}_{ts}.png"
                    try:
                        level['images'][ts].save(os.path.join(frames_dir, filename))
                    except OSError as e:
                        logging.error(f"Failed to save map frame {filename}: {e}")
                        continue
                    utc_label, local_label = self._local_time_strings(ts)
                    frame_entries.append({
                        'timestamp': ts,
                        'url': f"frames/{filename}",
                        'time_utc': utc_label,
                        'time_local': local_label,
                    })
                    published_ts.add(ts)

                if frame_entries:
                    total_frames += len(frame_entries)
                    level_entries.append({
                        'product_id': pid,
                        'range_km': level['range_km'],
                        'native_zoom': level['native_zoom'],
                        'bounds': bounds,
                        'frames': frame_entries,
                    })

            if level_entries:
                radars_manifest.append({
                    'id': station_pid,
                    'role': role,
                    'levels': level_entries,
                })

        # Manifest-level timestamps are only a fallback for the card; each range
        # carries its own frame timestamps.
        timestamps = sorted(published_ts)

        manifest = {
            'version': VERSION,
            'generated': datetime.now(pytz.timezone(self.config['timezone'])).isoformat(),
            'timezone': self.config['timezone'],
            'update_interval': self.config['update_interval'],
            'timestamps': timestamps,
            'radars': radars_manifest,
            'home': {
                'enabled': bool(self.config['residential_enabled']),
                'lat': self.config['residential_lat'],
                'lon': self.config['residential_lon'],
            },
            'legend_url': 'radar-colour-bar.png',
        }

        manifest_path = os.path.join(out, 'radar_manifest.json')
        try:
            with open(manifest_path, 'w') as f:
                json.dump(manifest, f, indent=2)
            level_count = sum(len(r['levels']) for r in radars_manifest)
            logging.info(
                f"Wrote interactive map manifest: {manifest_path} "
                f"({len(radars_manifest)} station(s), {level_count} range level(s), "
                f"{total_frames} frame(s))"
            )
        except OSError as e:
            logging.error(f"Failed to write map manifest: {e}")

        self._install_card_assets(out)

    def _install_card_assets(self, out):
        """Copy the Lovelace card and legend into the HA-served output directory.

        Placing these next to the manifest means the files are reachable at
        /local/<output_path>/ with no extra web server, so the user only needs
        to register the card as a Lovelace resource once.
        """
        assets = [
            (self.config.get('legend_file', '/app/radar-colour-bar.png'), 'radar-colour-bar.png'),
            ('/app/bom-radar-card.js', 'bom-radar-card.js'),
            ('/app/bom-radar-loader.js', 'bom-radar-loader.js'),
        ]
        for src, dest_name in assets:
            try:
                if os.path.exists(src):
                    shutil.copyfile(src, os.path.join(out, dest_name))
                    logging.debug(f"Installed card asset: {dest_name}")
                else:
                    logging.debug(f"Card asset source not found (skipping): {src}")
            except OSError as e:
                logging.warning(f"Could not install card asset {dest_name}: {e}")

    def process_images(self):
        """Main processing function"""
        self.frames = []
        self.timestamps = []
        self.saved_filenames = []

        product_id = self.config['product_id']
        second_radar_enabled = self.config.get('second_radar_enabled', False)
        second_radar_product_id = self.config.get('second_radar_product_id')
        third_radar_enabled = self.config.get('third_radar_enabled', False)
        third_radar_product_id = self.config.get('third_radar_product_id')

        try:
            # Create base image (BoM or OSM background)
            base_image = self.create_base_image(product_id)

            if base_image is None:
                logging.error("Cannot proceed without base image")
                return False

            # Load house icon if residential location is enabled
            house_icon = None
            if self.config['residential_enabled']:
                house_icon = self.load_house_icon()
                if house_icon:
                    logging.info(f"Residential location marker enabled at "
                               f"({self.config['residential_lat']}, {self.config['residential_lon']})")
                else:
                    logging.warning("Could not load house icon, marker will be disabled")

            # Connect to FTP server for radar data
            logging.info("Connecting to BOM FTP server...")
            ftp = ftplib.FTP('ftp.bom.gov.au', timeout=30)
            ftp.login()
            ftp.cwd('/anon/gen/radar/')

            # Download radar images into dictionaries keyed by timestamp.
            # Using a helper avoids three near-identical download blocks.
            primary_radar_images = {}
            second_radar_images = {}
            third_radar_images = {}

            ftp_files = ftp.nlst()
            self.download_radar_frames(ftp, ftp_files, product_id, 'primary', primary_radar_images)

            # Download second radar images if enabled
            offset_x, offset_y = 0, 0
            if second_radar_enabled and second_radar_product_id:
                logging.info(f"Second radar enabled: {second_radar_product_id}")
                if self.download_radar_frames(ftp, ftp_files, second_radar_product_id, 'second', second_radar_images):
                    offset_x, offset_y = self.calculate_radar_offset(product_id, second_radar_product_id)
                    logging.info(f"Second radar will be offset by ({offset_x}, {offset_y}) pixels")

            # Download third radar images if enabled
            third_offset_x, third_offset_y = 0, 0
            if third_radar_enabled and third_radar_product_id:
                logging.info(f"Third radar enabled: {third_radar_product_id}")
                if self.download_radar_frames(ftp, ftp_files, third_radar_product_id, 'third', third_radar_images):
                    third_offset_x, third_offset_y = self.calculate_radar_offset(product_id, third_radar_product_id)
                    logging.info(f"Third radar will be offset by ({third_offset_x}, {third_offset_y}) pixels")

            # Build multi-range level sets for the interactive map, while the FTP
            # connection is still open. The GIF only needs the configured range,
            # but the map can use every available range (64-512km) of each station
            # as a home-focused resolution pyramid. We reuse the frames already
            # fetched for the configured range and only download the extra ranges.
            map_radar_sets = []
            if self.config.get('generate_map_assets', True):
                # map_detail picks how many zoom levels to fetch per station:
                #   minimal  -> only the configured range (no zoom pyramid)
                #   standard -> 512 + 256 + 128km (good balance; default)
                #   high     -> also 64km for close-in suburb detail
                detail = self.config.get('map_detail', 'standard')
                wanted_digits = {
                    'standard': {'1', '2', '3'},
                    'high': {'1', '2', '3', '4'},
                }.get(detail, set())  # 'minimal' -> empty (configured range only)

                station_inputs = [('primary', product_id, primary_radar_images)]
                if second_radar_enabled and second_radar_product_id:
                    station_inputs.append(('secondary', second_radar_product_id, second_radar_images))
                if third_radar_enabled and third_radar_product_id:
                    station_inputs.append(('tertiary', third_radar_product_id, third_radar_images))
                for role, station_pid, known in station_inputs:
                    levels = self.download_station_ranges(
                        ftp, ftp_files, station_pid,
                        reuse_images=known, wanted_digits=wanted_digits
                    )
                    if levels:
                        map_radar_sets.append((role, station_pid, levels))

            # Collect all unique timestamps from all radars
            all_timestamps = set()
            all_timestamps.update(primary_radar_images.keys())
            all_timestamps.update(second_radar_images.keys())
            all_timestamps.update(third_radar_images.keys())

            # Sort timestamps and take the most recent 5
            sorted_timestamps = sorted(all_timestamps)[-5:]

            if not sorted_timestamps:
                logging.error("No radar data available from any radar - all radars offline")
            else:
                logging.info(f"Processing {len(sorted_timestamps)} frames with timestamps: {sorted_timestamps}")

                # Log timestamp alignment status for each radar
                for timestamp in sorted_timestamps:
                    available_radars = []
                    if timestamp in primary_radar_images:
                        available_radars.append("primary")
                    if timestamp in second_radar_images:
                        available_radars.append("secondary")
                    if timestamp in third_radar_images:
                        available_radars.append("tertiary")

                    if len(available_radars) < (1 + int(second_radar_enabled) + int(third_radar_enabled)):
                        logging.warning(f"Timestamp {timestamp}: partial data - available from {', '.join(available_radars) if available_radars else 'none'}")
                    else:
                        logging.debug(f"Timestamp {timestamp}: complete data from all radars")

                # Create frames for each timestamp
                total_frames = len(sorted_timestamps)
                for frame_index, timestamp in enumerate(sorted_timestamps):
                    logging.debug(f"Creating frame for timestamp {timestamp}")

                    # Start with base image (maintains original size)
                    frame = base_image.copy()

                    # If third radar is enabled and has data for this timestamp, composite it
                    # Third radar goes first (bottom layer)
                    if third_radar_enabled and timestamp in third_radar_images:
                        third_image = third_radar_images[timestamp]

                        # Check if third radar overlaps with primary radar
                        overlaps = (
                            third_offset_x < RADAR_IMAGE_SIZE and (third_offset_x + RADAR_IMAGE_SIZE) > 0 and
                            third_offset_y < RADAR_IMAGE_SIZE and (third_offset_y + RADAR_IMAGE_SIZE) > 0
                        )

                        if overlaps:
                            # Paste third radar first (it should be at the bottom)
                            # PIL will automatically clip if it extends beyond canvas
                            frame.paste(third_image, (third_offset_x, third_offset_y), third_image)
                            logging.debug(f"Pasted third radar at ({third_offset_x}, {third_offset_y}) for timestamp {timestamp}")
                        else:
                            logging.warning(f"Third radar at offset ({third_offset_x}, {third_offset_y}) does not overlap with primary radar - skipping")

                    # If second radar is enabled and has data for this timestamp, composite it
                    # Second radar goes on top of third radar (middle layer)
                    if second_radar_enabled and timestamp in second_radar_images:
                        second_image = second_radar_images[timestamp]

                        # Check if second radar overlaps with primary radar
                        overlaps = (
                            offset_x < RADAR_IMAGE_SIZE and (offset_x + RADAR_IMAGE_SIZE) > 0 and
                            offset_y < RADAR_IMAGE_SIZE and (offset_y + RADAR_IMAGE_SIZE) > 0
                        )

                        if overlaps:
                            # Paste second radar (it should be below primary but above third)
                            # PIL will automatically clip if it extends beyond canvas
                            frame.paste(second_image, (offset_x, offset_y), second_image)
                            logging.debug(f"Pasted second radar at ({offset_x}, {offset_y}) for timestamp {timestamp}")
                        else:
                            logging.warning(f"Second radar at offset ({offset_x}, {offset_y}) does not overlap with primary radar - skipping")

                    # If primary radar has data for this timestamp, paste it on top (always at 0, 0)
                    if timestamp in primary_radar_images:
                        primary_image = primary_radar_images[timestamp]
                        frame.paste(primary_image, (0, 0), primary_image)
                        logging.debug(f"Pasted primary radar for timestamp {timestamp}")

                    # Add legend bar at bottom (all frames get the legend)
                    frame = self.add_legend_bar(frame)

                    # Add timestamp overlay (all frames get timestamps)
                    frame = self.add_timestamp_overlay(frame, timestamp)

                    self.frames.append(frame)
                    self.timestamps.append(timestamp)
                    logging.debug(f"Successfully created frame for timestamp {timestamp}")

            ftp.quit()
            logging.info("Disconnected from FTP server")

            if not self.frames:
                logging.error("No frames were processed")
                return False

            # Save individual PNG images (without house marker)
            for i, img in enumerate(self.frames):
                filename = f"image_{i+1}.png"
                filepath = os.path.join(self.config['output_directory'], filename)
                img.save(filepath)
                self.saved_filenames.append(filename)
                logging.debug(f"Saved {filepath}")

            logging.info(f"Saved {len(self.saved_filenames)} PNG images")

            # Create GIF frames with house marker (if enabled)
            # Timestamps are already on the frames from frame creation
            gif_frames = []

            if house_icon is not None:
                logging.info("Adding house markers to GIF frames only")
                for frame in self.frames:
                    gif_frame = frame.copy()
                    gif_frame = self.add_house_marker(gif_frame, house_icon)
                    gif_frames.append(gif_frame)
            else:
                # No modifications needed, just use frames directly
                gif_frames = self.frames

            # Save animated GIF
            gif_filepath = os.path.join(
                self.config['output_directory'],
                self.config['animated_gif_filename']
            )

            # Create duration list with longer pause on last frame
            num_frames = len(gif_frames)
            frame_durations = [self.config['gif_duration']] * num_frames
            if num_frames > 0:
                frame_durations[-1] = self.config['gif_last_frame_duration']
                logging.debug(f"GIF frame durations: {frame_durations}")

            gif_frames[0].save(
                gif_filepath,
                save_all=True,
                append_images=gif_frames[1:],
                duration=frame_durations,
                loop=self.config['gif_loop'],
                optimize=False
            )
            self.saved_filenames.append(self.config['animated_gif_filename'])
            logging.info(f"Saved animated GIF: {gif_filepath} ({num_frames} frames, last frame pauses for {self.config['gif_last_frame_duration']}ms)")

            # Extract timestamp from latest radar data
            # Use the most recent timestamp from any available radar
            timestamp_content = None
            if sorted_timestamps:
                # Create a dummy filename with the latest timestamp for parsing
                latest_timestamp = sorted_timestamps[-1]
                # Determine which radar has this timestamp to get the correct product ID
                dummy_filename = None
                if latest_timestamp in primary_radar_images:
                    dummy_filename = f"{product_id}.T.{latest_timestamp}.png"
                elif latest_timestamp in second_radar_images:
                    dummy_filename = f"{second_radar_product_id}.T.{latest_timestamp}.png"
                elif latest_timestamp in third_radar_images:
                    dummy_filename = f"{third_radar_product_id}.T.{latest_timestamp}.png"

                if dummy_filename:
                    timestamp_content = self.parse_timestamp(dummy_filename)
                else:
                    logging.warning(f"Latest timestamp {latest_timestamp} not found in any radar image dict")
                logging.info(f"Using latest timestamp from available radar data: {latest_timestamp}")

            # Write timestamp file locally
            if timestamp_content:
                timestamp_filepath = os.path.join(
                    self.config['output_directory'],
                    self.config['timestamp_filename']
                )
                try:
                    with open(timestamp_filepath, 'w') as f:
                        f.write(timestamp_content)
                    logging.info(f"Wrote timestamp file: {timestamp_filepath}")
                except Exception as e:
                    logging.error(f"Failed to write timestamp file: {e}")

            # Generate and write radar status file
            try:
                # Determine overall status
                radars_enabled = 1 + int(second_radar_enabled) + int(third_radar_enabled)
                radars_online = int(len(primary_radar_images) > 0) + int(len(second_radar_images) > 0) + int(len(third_radar_images) > 0)

                if radars_online == radars_enabled and radars_online > 0:
                    overall_status = "online"
                elif radars_online > 0:
                    overall_status = "partial"
                else:
                    overall_status = "offline"

                # Build status data structure (flattened for easy Home Assistant sensor creation)
                status_data = {
                    "overall_status": overall_status,
                    "primary_enabled": True,
                    "primary_product_id": product_id,
                    "primary_online": len(primary_radar_images) > 0,
                    "primary_timestamps": len(primary_radar_images),
                    "secondary_enabled": second_radar_enabled,
                    "secondary_product_id": second_radar_product_id if second_radar_enabled else None,
                    "secondary_online": len(second_radar_images) > 0 if second_radar_enabled else None,
                    "secondary_timestamps": len(second_radar_images) if second_radar_enabled else 0,
                    "tertiary_enabled": third_radar_enabled,
                    "tertiary_product_id": third_radar_product_id if third_radar_enabled else None,
                    "tertiary_online": len(third_radar_images) > 0 if third_radar_enabled else None,
                    "tertiary_timestamps": len(third_radar_images) if third_radar_enabled else 0,
                    "latest_timestamp": sorted_timestamps[-1] if sorted_timestamps else None,
                    "frames_generated": len(self.frames),
                    "last_updated": datetime.now(pytz.timezone(self.config['timezone'])).isoformat()
                }

                # Write status JSON file
                status_filepath = os.path.join(
                    self.config['output_directory'],
                    'radar_status.json'
                )
                with open(status_filepath, 'w') as f:
                    json.dump(status_data, f, indent=2)
                logging.info(f"Wrote status file: {status_filepath} (overall_status: {overall_status})")
            except Exception as e:
                logging.error(f"Failed to write status file: {e}")

            # Write interactive map assets: transparent georeferenced frames +
            # manifest + the Lovelace card. These power bom-radar-card.js, which
            # lets a HA dashboard pan/zoom/animate over the radar coverage area
            # instead of only showing the baked GIF loop.
            try:
                if map_radar_sets:
                    self.write_map_assets(map_radar_sets)
            except Exception as e:
                logging.error(f"Failed to write interactive map assets: {e}")

            # Transfer to SMB share (only in non-addon mode)
            if not self.config.get('addon_mode', False):
                self.transfer_to_smb(timestamp_content)
            else:
                logging.info(f"Files saved to {self.config['output_directory']}")

            return True
            
        except ftplib.all_errors as e:
            logging.error(f"FTP Error: {e}")
            return False
        except Exception as e:
            logging.error(f"Unexpected error: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def transfer_to_smb(self, timestamp_content):
        """Transfer files to SMB share (deprecated - only for backward compatibility)"""
        if not self.saved_filenames:
            logging.warning("No files to transfer")
            return

        try:
            # Import smbclient only when needed (for backward compatibility)
            try:
                import smbclient
            except ImportError:
                logging.error("SMB transfer requires 'smbprotocol' package. Install with: pip install smbprotocol")
                return

            # Configure SMB client
            smbclient.ClientConfig(
                username=self.config['smb_username'],
                password=self.config['smb_password']
            )

            # Build SMB destination path
            smb_destination_path = (
                f"//{self.config['smb_server']}/{self.config['smb_share']}"
                f"{self.config['smb_remote_path']}"
            )

            # Create destination directory
            try:
                smbclient.makedirs(smb_destination_path, exist_ok=True)
            except Exception as e:
                logging.warning(f"Could not create directory: {e}")

            # Transfer each saved file
            for file_name in self.saved_filenames:
                local_file_path = os.path.join(self.config['output_directory'], file_name)
                smb_file_path = f"{smb_destination_path}/{file_name}"

                logging.debug(f"Transferring {file_name}...")
                try:
                    with open(local_file_path, 'rb') as local_file:
                        with smbclient.open_file(smb_file_path, mode="wb") as smb_file:
                            smb_file.write(local_file.read())
                    logging.debug(f"Successfully transferred {file_name}")
                except Exception as e:
                    logging.error(f"Failed to transfer {file_name}: {e}")

            logging.info(f"Transferred {len(self.saved_filenames)} files to SMB share")

            # Write timestamp file
            if timestamp_content:
                timestamp_file_path = f"{smb_destination_path}/{self.config['timestamp_filename']}"
                try:
                    with smbclient.open_file(timestamp_file_path, mode="w") as timestamp_file:
                        timestamp_file.write(timestamp_content)
                    logging.info(f"Successfully wrote timestamp file")
                except Exception as e:
                    logging.error(f"Failed to write timestamp file: {e}")

        except Exception as e:
            logging.error(f"Transfer error: {e}")
            try:
                import smbclient
                smbclient.reset_connection_cache()
            except Exception:
                pass


def _card_local_url(output_directory):
    """Map the on-disk output dir to the URL Home Assistant serves it at.

    HA exposes /config/www/<x> as /local/<x>. Returns the path to the card
    (no query), or None if the output isn't under /config/www (then HA can't
    serve it at /local and auto-registration doesn't apply).
    """
    marker = '/config/www/'
    if marker not in output_directory:
        return None
    rel = output_directory.split(marker, 1)[1].strip('/')
    return f"/local/{rel}/bom-radar-card.js"


async def register_card_resource(output_directory):
    """Register (or version-stamp) the bom-radar-card Lovelace resource via HA's API.

    This is the HACS "stamp" trick done from the add-on: when the add-on updates,
    the card's bytes change, so we point the Lovelace resource at
    bom-radar-card.js?v=<content-digest>. HA serves /local/ with a long max-age and
    no revalidation, so changing the URL is the only reliable way to dislodge the
    cached card. Busting on the file digest (not VERSION) means it fires exactly
    when the card actually changes.

    Only works when Lovelace resources are UI/storage-managed; in YAML mode the API
    is read-only, so we skip and leave the bundled loader as the fallback. Any
    failure is logged and swallowed - this must never take the add-on down.

    Returns True when the resource is resolved (stamped, already current, or there
    is nothing to do) or the situation is permanent so a retry wouldn't help;
    returns False for a transient failure (e.g. Core not reachable yet) that a
    later retry might fix. Any failure is logged and swallowed - this must never
    take the add-on down.

    Note: a browser refresh is still required once after an update to pick up the
    new resource URL (the same as HACS).
    """
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        logging.info("No SUPERVISOR_TOKEN in environment; skipping Lovelace resource auto-registration.")
        return True

    card_src = '/app/bom-radar-card.js'
    if not os.path.exists(card_src):
        logging.debug(f"Card source {card_src} not found; skipping resource auto-registration.")
        return True

    card_path = _card_local_url(output_directory)
    if card_path is None:
        logging.info("Output path is not under /config/www; HA can't serve the card at /local, skipping auto-registration.")
        return True

    with open(card_src, 'rb') as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:8]
    desired_url = f"{card_path}?v={digest}"

    try:
        import aiohttp
    except ImportError:
        logging.warning("aiohttp is not installed; cannot auto-register the Lovelace resource.")
        return True

    async def recv(ws):
        return await asyncio.wait_for(ws.receive_json(), timeout=10)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect('http://supervisor/core/websocket') as ws:
                hello = await recv(ws)
                if hello.get('type') == 'auth_required':
                    await ws.send_json({'type': 'auth', 'access_token': token})
                    ack = await recv(ws)
                    if ack.get('type') != 'auth_ok':
                        logging.warning(f"HA WebSocket auth failed ({ack.get('type')}); skipping resource auto-registration.")
                        return False

                msg_id = 0

                async def call(payload):
                    nonlocal msg_id
                    msg_id += 1
                    await ws.send_json(dict(payload, id=msg_id))
                    while True:
                        msg = await recv(ws)
                        if msg.get('id') == msg_id:
                            return msg

                listed = await call({'type': 'lovelace/resources'})
                if not listed.get('success', False):
                    err = listed.get('error', {}) or {}
                    logging.info(
                        "Lovelace resources aren't writable "
                        f"({err.get('message') or err.get('code') or 'unknown'}); "
                        "likely YAML mode - using the bundled loader as the cache-busting fallback."
                    )
                    return True

                card_res = None
                loader_present = False
                for r in (listed.get('result') or []):
                    path = str(r.get('url', '')).split('?', 1)[0]
                    if path.endswith('/bom-radar-card.js'):
                        card_res = r
                    elif path.endswith('/bom-radar-loader.js'):
                        loader_present = True

                if card_res is not None:
                    if card_res.get('url') == desired_url:
                        logging.info(f"Lovelace card resource already up to date ({desired_url}).")
                        return True
                    res = await call({
                        'type': 'lovelace/resources/update',
                        'resource_id': card_res.get('id'),
                        'res_type': 'module',
                        'url': desired_url,
                    })
                    if res.get('success'):
                        logging.info(f"Updated Lovelace card resource -> {desired_url}")
                        return True
                    logging.warning(f"Failed to update Lovelace card resource: {res.get('error')}")
                    return False
                elif loader_present:
                    logging.info("Loader resource already registered; leaving it as the cache-busting path.")
                    return True
                else:
                    res = await call({
                        'type': 'lovelace/resources/create',
                        'res_type': 'module',
                        'url': desired_url,
                    })
                    if res.get('success'):
                        logging.info(f"Registered Lovelace card resource -> {desired_url}")
                        return True
                    logging.warning(f"Failed to register Lovelace card resource: {res.get('error')}")
                    return False
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        logging.warning(f"Could not reach the HA WebSocket API for resource auto-registration: {e}")
    return False


async def main():
    """Main application entry point with continuous scheduling"""

    # Graceful shutdown flag — set by SIGTERM handler
    shutdown_requested = False

    def _request_shutdown():
        nonlocal shutdown_requested
        logging.info('Shutdown signal received, finishing current cycle then exiting...')
        shutdown_requested = True

    # Register SIGTERM handler so Docker/HA supervisor can stop us cleanly.
    # loop.add_signal_handler() fires inside the event loop (safe for async code).
    loop = asyncio.get_event_loop()
    loop.add_signal_handler(signal.SIGTERM, _request_shutdown)

    # Load configuration
    config = Config.load()
    
    # Setup logging
    log_level = config['log_level']
    if log_level not in ['DEBUG', 'INFO', 'WARNING', 'ERROR']:
        log_level = 'INFO'

    logging.basicConfig(
        level=log_level,
        format='%(asctime)s %(levelname)s: %(message)s',
        stream=sys.stdout,
        force=True
    )

    if config['log_level'] not in ['DEBUG', 'INFO', 'WARNING', 'ERROR']:
        logging.warning(f"Invalid log level '{config['log_level']}'; using INFO")
    
    # Make stdout unbuffered
    sys.stdout.reconfigure(line_buffering=True)
    
    logging.info(f'=== Radar Downloader version {VERSION} started ===')
    if config.get('addon_mode', False):
        logging.info('Running in Home Assistant addon mode')
    logging.info(f'Product ID: {config["product_id"]}')
    logging.info(f'Timezone: {config["timezone"]}')
    logging.info(f'Output directory: {config["output_directory"]}')
    
    if config['scheduler_enabled']:
        logging.info(f'Scheduler enabled: Update interval = {config["update_interval"]} seconds')
    else:
        logging.info('Scheduler disabled: Running once and exiting')
    
    # Initialize processor
    processor = RadarProcessor(config)
    processor.validate_config()

    # Get the bundled card/loader onto disk and version-stamp the Lovelace
    # resource up front, so an updated add-on serves the fresh card immediately -
    # independent of whether the first radar cycle has succeeded yet. Both steps
    # are best-effort and must never block radar processing.
    card_resource_done = True
    if config.get('addon_mode', False):
        try:
            os.makedirs(config['output_directory'], exist_ok=True)
            processor._install_card_assets(config['output_directory'])
        except OSError as e:
            logging.warning(f"Could not install card assets at startup: {e}")
        try:
            card_resource_done = await register_card_resource(config['output_directory'])
        except Exception as e:
            logging.warning(f"Lovelace resource auto-registration failed: {e}")
            card_resource_done = False

    # Run continuously or once
    if config['scheduler_enabled']:
        run_count = 0
        while not shutdown_requested:
            run_count += 1
            logging.info(f'=== Starting radar image processing (run #{run_count}) ===')

            try:
                success = processor.process_images()

                if success:
                    logging.info('Radar processing completed successfully')
                    sleep_time = config['update_interval']

                    # Core may not have been reachable when we tried at startup
                    # (e.g. a cold boot where the add-on came up before Core). Now
                    # that a cycle has succeeded, make one more best-effort attempt.
                    if config.get('addon_mode', False) and not card_resource_done:
                        card_resource_done = True  # one retry only, success or not
                        try:
                            await register_card_resource(config['output_directory'])
                        except Exception as e:
                            logging.warning(f"Lovelace resource auto-registration retry failed: {e}")
                else:
                    logging.error('Radar processing failed')
                    if config['retry_on_error']:
                        sleep_time = config['retry_interval']
                        logging.info(f'Will retry in {sleep_time} seconds')
                    else:
                        sleep_time = config['update_interval']

                if shutdown_requested:
                    break

                logging.info(f'Next update in {sleep_time} seconds ({sleep_time/60:.1f} minutes)')
                await asyncio.sleep(sleep_time)

            except KeyboardInterrupt:
                logging.info('Shutdown requested via keyboard interrupt')
                break
            except Exception as e:
                logging.error(f'Unexpected error in main loop: {e}')
                import traceback
                traceback.print_exc()

                if config['retry_on_error']:
                    sleep_time = config['retry_interval']
                    logging.info(f'Retrying in {sleep_time} seconds')
                    await asyncio.sleep(sleep_time)
                else:
                    break

        logging.info('Main loop exited cleanly')
    else:
        # Run once and exit
        logging.info('Running single processing cycle')
        processor.process_images()
        logging.info('Processing complete, exiting')


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info('Application stopped by user')
    except Exception as e:
        logging.error(f'Fatal error: {e}')
        sys.exit(1)