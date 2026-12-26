"""Fixed values for the build: URLs, providers, licence, styles.

One home for each value. The build and the docs import it.
"""
from __future__ import annotations

SLUG = "noaa-digital-coast-lidar"
PUBLIC_BASE = f"https://data.source.coop/portolan-mirrors/{SLUG}"
SOURCE_COOP_PAGE = f"https://source.coop/portolan-mirrors/{SLUG}"
REPO_URL = f"https://github.com/portolan-mirrors/{SLUG}"
CONTACT_EMAIL = "nissim@radiant.earth"
BROWSER_PREFIX = "https://browser.portolan-sdi.org/#/external/"

CATALOG_ID = SLUG
CATALOG_TITLE = "NOAA Digital Coast coastal lidar point clouds (COPC)"
STAC_VERSION = "1.1.0"

BUCKET_HTTPS = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/"
UPSTREAM_STAC_ROOT = BUCKET_HTTPS + "laz/stac/catalog.json"
UPSTREAM_TABLE = BUCKET_HTTPS + "laz/index.html"
AWS_REGISTRY_PAGE = "https://registry.opendata.aws/noaa-coastal-lidar/"
DIGITAL_COAST_PAGE = "https://coast.noaa.gov/digitalcoast/data/coastallidar.html"
DAV_PAGE = "https://coast.noaa.gov/dataviewer/#/lidar/search/"
OCM_URL = "https://coast.noaa.gov/"

# No SPDX identifier fits NOAA's statement, so the licence is `other` and a
# `license` link points at the page that states it (PORTO-CORE, license rel).
LICENSE = "other"
LICENSE_TITLE = "NOAA Open Data Dissemination terms (Registry of Open Data on AWS)"
# Quoted from the License field of the dataset's entry in the Registry of
# Open Data on AWS (awslabs/open-data-registry, datasets/noaa-coastal-lidar.yaml).
LICENSE_TEXT = (
    "NOAA data disseminated through NODD are open to the public and can be used as desired. "
    "NOAA makes data openly available to ensure maximum use of our data, and to spur and "
    "encourage exploration and innovation throughout the industry. NOAA requests attribution "
    "for the use or dissemination of unaltered NOAA data. However, it is not permissible to "
    "state or imply endorsement by or affiliation with NOAA. If you modify NOAA data, you may "
    "not state or imply that it is original, unaltered NOAA data."
)

PC_EXT = "https://stac-extensions.github.io/pointcloud/v1.0.0/schema.json"
PROJ_EXT = "https://stac-extensions.github.io/projection/v2.0.0/schema.json"
FILE_EXT = "https://stac-extensions.github.io/file/v2.1.0/schema.json"
TABLE_EXT = "https://stac-extensions.github.io/table/v1.2.0/schema.json"
CLASS_EXT = "https://stac-extensions.github.io/classification/v2.0.0/schema.json"
WEB_MAP_LINKS_EXT = "https://stac-extensions.github.io/web-map-links/v1.3.0/schema.json"
PORTOLAN_SCHEMA = "https://schemas.portolan-sdi.org/portolan/v0.3.0/schema.json"

COPC_TYPE = "application/vnd.laszip+copc"
PARQUET_TYPE = "application/vnd.apache.parquet"
PMTILES_TYPE = "application/vnd.pmtiles"
STYLE_TYPE = "application/vnd.mapbox.style+json"

KEYWORDS = ["lidar", "point cloud", "COPC", "topobathymetric lidar", "elevation",
            "coastal", "NOAA", "Digital Coast"]

# NOAA OCM collects the datasets from its partners, processes them (the COPC
# conversion and the geoid folders) and distributes them under the NODD
# terms. Each dataset item names its own source agency as producer. One
# host, listed last (PORTO-CORE-046, PORTO-CORE-047).
OCM = {
    "name": "NOAA Office for Coastal Management",
    "roles": ["producer", "processor", "licensor"],
    "url": OCM_URL,
    "description": "Collects, processes and distributes the Digital Coast lidar datasets with "
                   "its partners. Each dataset item names the dataset's source agency.",
}
HOST = {
    "name": "Portolan Mirrors on Source Cooperative",
    "roles": ["host"],
    "url": SOURCE_COOP_PAGE,
    "email": CONTACT_EMAIL,
}
PROVIDERS = [OCM, HOST]

# Year collections with this many datasets or more group their items into
# one subcatalog per place (PORTO-CORE-078 asks for grouping at twenty).
GROUP_AT = 20

# Point density classes, points per square metre, for the step styles. The
# USGS 3D Elevation Program sets nominal pulse density per quality level:
# QL0 and QL1 8 or more, QL2 2 or more, QL3 0.5 or more points per square
# metre ("Topographic Data Quality Levels (QLs)", table 1, at QL_PAGE). The
# classes below break there, plus one at 20 for the densest topobathy work.
DENSITY_STEPS = ["#9ecae1", 0.5, "#6baed6", 2, "#3182bd", 8, "#08519c", 20, "#08306b"]
QL_PAGE = "https://www.usgs.gov/3d-elevation-program/topographic-data-quality-levels-qls"
DENSITY_LABELS = ["under 0.5", "0.5 to 2", "2 to 8", "8 to 20", "20 or more"]

# Start year of the dataset, in five-year bands.
YEAR_STEPS = ["#fde725", 2000, "#90d743", 2005, "#35b779", 2010, "#21918c", 2015,
              "#31688e", 2020, "#443983"]


def collection_id(year: str) -> str:
    return f"noaa-coastal-lidar-{year}"


def decade_of(year: str) -> str:
    return f"{year[:3]}0s"


def browser_url(rel_path: str) -> str:
    url = f"{PUBLIC_BASE}/{rel_path}"
    return BROWSER_PREFIX + url.removeprefix("https://")


def public_url(rel_path: str) -> str:
    return f"{PUBLIC_BASE}/{rel_path}"


# --------------------------------------------------------------------------
# Column documentation (table:columns). Every statement is about how this
# mirror builds the column, or quoted from NOAA's files.
# --------------------------------------------------------------------------

TILE_PARTITION_COLUMNS = [
    ("type", "string", "STAC object type, `Feature` in every row."),
    ("stac_version", "string", "STAC version of the row, `1.1.0`."),
    ("stac_extensions", "list<string>", "Extensions the row uses: pointcloud v1.0.0, projection v2.0.0, file v2.1.0."),
    ("id", "string", "Tile id: the file name without `.copc.laz` (with the subfolder when two subfolders hold the same name). Unique within the dataset."),
    ("collection", "string", "The year collection the dataset item belongs to."),
    ("geometry", "geometry", "Tile footprint in OGC:CRS84: the bounding box in the file's LAS header, reprojected from the file's own coordinate system with 4 points per edge. A tile of one point gets a box of 1 unit of that system around it. A footprint that crosses the antimeridian is a MultiPolygon split there."),
    ("bbox", "struct<xmin, ymin, xmax, ymax>", "Bounding box of `geometry`, the GeoParquet covering column. A footprint that crosses the antimeridian is split there, and its box runs from -180 to 180."),
    ("links", "list<struct<rel, href, type, title>>", "`parent`, the dataset item JSON; `collection`, the year collection; `alternate`, NOAA's STAC item for the tile where NOAA publishes one."),
    ("assets", "struct", "`data`: the COPC file in NOAA's bucket (`href`, `type` `application/vnd.laszip+copc`, `file:size`, and `file:checksum` where the S3 ETag is an MD5)."),
    ("datetime", "timestamp", "Always null: each row has a start and end time."),
    ("start_datetime", "timestamp", "First point time (UTC) from the COPC info record when the file uses adjusted standard GPS time and the time falls within a year of the dataset's years; else the dataset's start."),
    ("end_datetime", "timestamp", "Last point time, from the same source as `start_datetime`."),
    ("pc:count", "int64", "Number of point records, from the LAS 1.4 header."),
    ("pc:type", "string", "`lidar` in every row."),
    ("pc:encoding", "string", "`LASzip` in every row: COPC stores LAZ-compressed LAS 1.4."),
    ("pc:schemas", "list<struct<name, size, type>>", "The standard dimensions of the file's point data record format (6, 7 or 8), with the names and sizes NOAA's STAC items use. Extra-bytes dimensions are not listed."),
    ("proj:code", "string", "EPSG code of the horizontal coordinate system in the file's WKT, where PROJ finds one with confidence 70 or more; else null. The full compound system is `proj:wkt2` on the dataset item."),
    ("proj:bbox", "list<double>", "The LAS header's minimum x, y, z and maximum x, y, z, in the file's coordinate system and units."),
    ("dav:id", "int64", "NOAA's dataset ID (the `ID #` of NOAA's dataset table and the Data Access Viewer)."),
    ("copc:spacing", "double", "The root node spacing from the COPC info record, in the file's horizontal units."),
    ("las:point_format", "int64", "LAS point data record format: 6, 7 (adds RGB) or 8 (adds RGB and near-infrared)."),
    ("time_source", "string", "`gps` when the times come from the file, `dataset` when they are the dataset's times."),
]

ITEM_MIRROR_COLUMNS_NOTE = (
    "One row per dataset item, with the item's properties as columns. The columns are the item JSON's fields; "
    "see the dataset item properties in the collection's AGENTS.md."
)

DATASET_COLUMNS = [
    ("dataset_id", "int32", "NOAA's dataset ID."),
    ("name", "string", "Dataset name, from NOAA's dataset table (laz/index.html), else from the ISO metadata title."),
    ("year", "int32", "Start year: the first year in the table's Year column, else the year of the first point time."),
    ("start_datetime", "timestamp", "Dataset start, UTC: the first point time when every tile carries adjusted GPS time, else the ISO metadata time period, else 1 January of the start year."),
    ("end_datetime", "timestamp", "Dataset end, from the same source as `start_datetime`."),
    ("source", "string", "Source agency, as NOAA's dataset table names it. Null where the table leaves it empty."),
    ("geoid_folder", "string", "The folder NOAA files the dataset under in its bucket (`laz/<geoid_folder>/<id>/`), named after the geoid model or vertical datum."),
    ("tile_count", "int64", "Number of COPC tiles linked."),
    ("size_bytes", "int64", "Total size of those tiles, bytes."),
    ("point_count", "int64", "Sum of the point counts in the tiles' LAS headers."),
    ("points_per_m2", "double", "`point_count` divided by the footprint area (an equirectangular approximation at the footprint's latitude). All returns count, so it runs higher than pulse density."),
    ("horizontal_crs", "string", "Horizontal coordinate system of most tiles, from the files' WKT."),
    ("horizontal_epsg", "int32", "Its EPSG code where PROJ identifies one; else null."),
    ("vertical_datum", "string", "Vertical coordinate system of most tiles, from the files' WKT."),
    ("vertical_epsg", "int32", "Its EPSG code where PROJ identifies one; else null."),
    ("region", "string", "The Natural Earth 1:10m admin-1 division the footprint overlaps most (a US state by name, else the country or territory), or the nearest one when it overlaps none."),
    ("item_href", "string", "The dataset's STAC item in this mirror."),
    ("tiles_href", "string", "The dataset's tile index (STAC-GeoParquet) in this mirror."),
    ("dav_href", "string", "The dataset in NOAA's Data Access Viewer."),
    ("noaa_stac_href", "string", "NOAA's STAC collection for the dataset, where NOAA publishes one."),
    ("geometry", "geometry", "Dataset footprint, OGC:CRS84: the union of its tile footprints, simplified to 0.0003 degrees. Tiles whose header box is oversized and reaches well beyond the dataset's other tiles are left out of the union; the root agent guide lists them."),
    ("bbox", "struct<xmin, ymin, xmax, ymax>", "Bounding box of `geometry`, the GeoParquet covering column. A footprint that crosses the antimeridian is split there, and its box runs from -180 to 180, so a window query never misses it; test `geometry` for an exact answer."),
]

TILE_INDEX_COLUMNS = [
    ("dataset_id", "int32", "NOAA's dataset ID. Joins `datasets.parquet`."),
    ("tile_id", "string", "Tile id, unique within the dataset (see the partition `id`)."),
    ("year", "int32", "The dataset's start year."),
    ("href", "string", "HTTPS URL of the COPC file in NOAA's bucket."),
    ("size", "int64", "File size, bytes, from the bucket listing."),
    ("checksum", "string", "`file:checksum` multihash (MD5) where the S3 ETag is an MD5, else null."),
    ("point_count", "int64", "Number of point records, from the LAS header."),
    ("points_per_m2", "double", "`point_count` over the footprint area (equirectangular approximation)."),
    ("las_version", "string", "LAS version from the header, `1.4` in every row."),
    ("point_format", "int8", "LAS point data record format, 6, 7 or 8."),
    ("spacing", "double", "COPC root node spacing, in the file's horizontal units."),
    ("min_z", "double", "Minimum z from the LAS header, in the file's vertical units and datum."),
    ("max_z", "double", "Maximum z from the LAS header."),
    ("crs_name", "string", "Name of the file's coordinate system, from its WKT."),
    ("horizontal_epsg", "int32", "EPSG code of the horizontal part, where PROJ identifies one."),
    ("vertical_epsg", "int32", "EPSG code of the vertical part, where PROJ identifies one."),
    ("start_datetime", "timestamp", "First point time, UTC, when `time_source` is `gps`; else null."),
    ("end_datetime", "timestamp", "Last point time, UTC, when `time_source` is `gps`; else null."),
    ("time_source", "string", "`gps` when the file's GPS times gave a time, else null."),
    ("upstream_stac_item", "string", "NOAA's STAC item for the tile, where NOAA publishes one."),
    ("geometry", "geometry", "Tile footprint, OGC:CRS84 (see the partition `geometry`)."),
    ("bbox", "struct<xmin, ymin, xmax, ymax>", "Bounding box of `geometry`, the GeoParquet covering column. A footprint that crosses the antimeridian is split there, and its box runs from -180 to 180, so a window query never misses it; test `geometry` for an exact answer."),
]


def table_columns(spec) -> list[dict]:
    return [{"name": n, "type": t, "description": d} for n, t, d in spec]


HEADER_COLUMNS = [
    ("key", "string", "Object key of the COPC file in NOAA's bucket (`laz/<geoid_folder>/<id>/...`)."),
    ("size", "int64", "Object size, bytes, from the listing."),
    ("etag", "string", "S3 ETag at listing time. The sync re-reads a header only when the key or ETag is new."),
    ("ok", "bool", "True when the header parsed as COPC 1.0; false when the file is not COPC."),
    ("error", "string", "Why the header did not parse, or `no WKT coordinate system VLR`; else null."),
    ("las_version", "string", "LAS version, from the header."),
    ("point_format", "int8", "LAS point data record format."),
    ("point_count", "int64", "Number of point records (the LAS 1.4 64-bit count)."),
    ("minx", "double", "Header minimum x, in the file's coordinate system."),
    ("miny", "double", "Header minimum y."),
    ("minz", "double", "Header minimum z."),
    ("maxx", "double", "Header maximum x."),
    ("maxy", "double", "Header maximum y."),
    ("maxz", "double", "Header maximum z."),
    ("gpstime_min", "double", "Minimum GPS time, from the COPC info record, as stored."),
    ("gpstime_max", "double", "Maximum GPS time, as stored."),
    ("adjusted_gps_time", "bool", "The header's global encoding bit: GPS time is adjusted standard GPS time (seconds since 1980-01-06 minus 1e9)."),
    ("creation_year", "int16", "File creation year, from the header."),
    ("creation_doy", "int16", "File creation day of year, from the header."),
    ("spacing", "double", "COPC root node spacing."),
    ("wkt_sha1", "string", "SHA-1 of the file's coordinate system WKT; joins `tile-crs.parquet`."),
    ("vlrs", "string", "The variable length records, as `user_id/record_id`, space-separated."),
]

CRS_COLUMNS = [
    ("wkt_sha1", "string", "SHA-1 of the WKT, the join key of `tile-headers.parquet`."),
    ("wkt", "string", "The OGC WKT of the coordinate system, as stored in the files."),
]

# Thumbnails frame the 10th to 90th percentile of dataset centres when a
# collection has at least this many datasets, else every dataset.
THUMB_PERCENTILE_MIN = 5
