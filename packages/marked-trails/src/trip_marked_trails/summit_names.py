"""Summit Names: named OpenStreetMap peaks, saddles and passes of a country extract, as Parquet."""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from trip_marked_trails.errors import BuildToolError

if TYPE_CHECKING:
    from trip_marked_trails.pipeline import BuildTools, ToolRunner

SUMMIT_NAMES_NAME = "summit_names.parquet"
SUMMIT_FILTERED_NAME = "summit-names-filtered.osm.pbf"
SUMMIT_EXPORT_NAME = "summit-names.geojsonseq"
SUMMIT_FILTER_EXPRESSIONS = ("n/natural=peak", "n/natural=saddle", "n/mountain_pass=yes")
SUMMIT_SCHEMA = pa.schema(
    [
        ("osm_id", pa.int64()),
        ("name", pa.string()),
        ("kind", pa.string()),
        ("lat", pa.float64()),
        ("lon", pa.float64()),
        ("ele_m", pa.float64()),
    ]
)
# A few hundred thousand rows fit in memory, but a batch keeps the writer streaming.
_BATCH_ROWS = 50_000
_ELEVATION_PATTERN = re.compile(r"-?\d+(\.\d+|,\d{1,2})?(\s*m)?", re.IGNORECASE)
# Typos such as 24990 would otherwise block every match that uses the elevation.
_ELEVATION_RANGE_M = (-500.0, 9000.0)
_RECORD_SEPARATOR = "\x1e"

logger = logging.getLogger(__name__)


def extract_summit_names(
    extract: Path, output: Path, scratch: Path, tools: BuildTools, runner: ToolRunner
) -> int:
    """Write the named summit nodes of `extract` to the Parquet file `output`; return the rows.

    A second `osmium tags-filter` keeps nodes tagged `natural=peak`, `natural=saddle` or
    `mountain_pass=yes`, `osmium export` turns them into a GeoJSON text sequence that is read
    line by line, and both intermediate files are deleted whether or not the step succeeds.
    `scratch` is a directory for those files. Nodes without a name are dropped. A failed run
    leaves no `output`.
    """
    scratch.mkdir(parents=True, exist_ok=True)
    filtered = scratch / SUMMIT_FILTERED_NAME
    exported = scratch / SUMMIT_EXPORT_NAME
    succeeded = False
    try:
        runner.run(
            [
                tools.osmium,
                "tags-filter",
                "--overwrite",
                "-o",
                str(filtered),
                str(extract),
                *SUMMIT_FILTER_EXPRESSIONS,
            ]
        )
        runner.run(
            [
                tools.osmium,
                "export",
                "-f",
                "geojsonseq",
                "--add-unique-id=type_id",
                "--geometry-types=point",
                "--overwrite",
                "-o",
                str(exported),
                str(filtered),
            ]
        )
        filtered.unlink()
        count = _write_rows(exported, output)
        succeeded = True
        return count
    finally:
        filtered.unlink(missing_ok=True)
        exported.unlink(missing_ok=True)
        if not succeeded:
            output.unlink(missing_ok=True)


def merge_summit_names(parts: Sequence[Path], output: Path) -> int:
    """Merge per-country files into `output`, one row per node id; return the rows.

    Border features are in two extracts, so the same node id repeats. The row of the earliest
    part wins and rows are sorted by node id, so the same inputs give the same file. Keeping
    the earliest part, not the newest object version as the trail merge does, is intended:
    the names of one node rarely differ between extracts a few days apart.
    The inputs are deleted once `output` is written.
    """
    tables = [pq.read_table(part, schema=SUMMIT_SCHEMA) for part in parts]
    table = pa.concat_tables(tables) if tables else SUMMIT_SCHEMA.empty_table()
    # Arrow's sort is stable, so equal ids keep the order of `parts`.
    table = table.take(pc.sort_indices(table, sort_keys=[("osm_id", "ascending")]))
    ids = table["osm_id"].combine_chunks()
    if len(ids) > 1:
        keep = pa.concat_arrays([pa.array([True]), pc.not_equal(ids[1:], ids[:-1])])
    else:
        keep = pa.array([True] * len(ids), pa.bool_())
    table = table.filter(keep)
    try:
        pq.write_table(table, output, compression="zstd")
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    for part in parts:
        part.unlink()
    logger.info("Merged %d Summit Name files into %d rows", len(parts), table.num_rows)
    return int(table.num_rows)


def _write_rows(exported: Path, output: Path) -> int:
    count = 0
    try:
        with pq.ParquetWriter(output, SUMMIT_SCHEMA, compression="zstd") as writer:
            for batch in _batches(_rows(exported)):
                writer.write_table(pa.Table.from_pylist(batch, schema=SUMMIT_SCHEMA))
                count += len(batch)
    except BuildToolError:
        raise
    except OSError as exc:
        raise BuildToolError(f"Could not write the Summit Names file {output}: {exc}") from exc
    return count


def _batches(rows: Iterator[dict[str, object]]) -> Iterator[list[dict[str, object]]]:
    batch: list[dict[str, object]] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= _BATCH_ROWS:
            yield batch
            batch = []
    if batch:
        yield batch


def _rows(exported: Path) -> Iterator[dict[str, object]]:
    with exported.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, start=1):
            text = line.strip().lstrip(_RECORD_SEPARATOR).strip()
            if not text:
                continue
            try:
                row = _row(json.loads(text))
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                raise BuildToolError(
                    f"osmium export line {number} is not a point feature: {exc}"
                ) from exc
            if row is not None:
                yield row


def _row(feature: dict[str, object]) -> dict[str, object] | None:
    identifier = str(feature["id"])
    if not identifier.startswith("n"):
        return None
    tags: dict[str, str] = feature["properties"]  # type: ignore[assignment]
    name = tags.get("name")
    if not name or not name.strip():
        return None
    lon, lat = feature["geometry"]["coordinates"]  # type: ignore[index]
    if tags.get("mountain_pass") == "yes":
        kind = "pass"
    elif tags.get("natural") == "saddle":
        kind = "saddle"
    else:
        kind = "peak"
    return {
        "osm_id": int(identifier[1:]),
        "name": name,
        "kind": kind,
        "lat": float(lat),
        "lon": float(lon),
        "ele_m": _elevation_m(tags.get("ele")),
    }


def _elevation_m(value: str | None) -> float | None:
    """Return `ele` in metres, or None when it is not a plausible plain number of metres."""
    if value is None:
        return None
    text = value.strip()
    if not _ELEVATION_PATTERN.fullmatch(text):
        return None
    number = text.lower().removesuffix("m").strip().replace(",", ".")
    elevation = float(number)
    low, high = _ELEVATION_RANGE_M
    return elevation if math.isfinite(elevation) and low <= elevation <= high else None
