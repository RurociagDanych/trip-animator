import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

RECORD_SEPARATOR = "\x1e"


def node_feature(
    node_id: int,
    name: str | None,
    *,
    natural: str = "peak",
    mountain_pass: str | None = None,
    ele: str | None = None,
    lon: float = 1.5,
    lat: float = 42.5,
    prefix: str = "n",
) -> dict[str, object]:
    tags: dict[str, str] = {"natural": natural}
    if name is not None:
        tags["name"] = name
    if mountain_pass is not None:
        tags["mountain_pass"] = mountain_pass
    if ele is not None:
        tags["ele"] = ele
    return {
        "type": "Feature",
        "id": f"{prefix}{node_id}",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": tags,
    }


def geojsonseq(features: list[dict[str, object]], *, separators: bool = True) -> str:
    lead = RECORD_SEPARATOR if separators else ""
    return "".join(f"{lead}{json.dumps(feature)}\n" for feature in features)


def write_summit_parquet(
    path: Path, node_ids: list[int], names: dict[int, str] | None = None
) -> Path:
    table = pa.table(
        {
            "osm_id": pa.array(node_ids, pa.int64()),
            "name": pa.array(
                [(names or {}).get(node_id, f"Summit {node_id}") for node_id in node_ids],
                pa.string(),
            ),
            "kind": pa.array(["peak"] * len(node_ids), pa.string()),
            "lat": pa.array([42.5] * len(node_ids), pa.float64()),
            "lon": pa.array([1.5] * len(node_ids), pa.float64()),
            "ele_m": pa.array([None] * len(node_ids), pa.float64()),
        }
    )
    pq.write_table(table, path)
    return path


def summit_rows(path: Path) -> list[dict[str, object]]:
    return pq.read_table(path).to_pylist()
