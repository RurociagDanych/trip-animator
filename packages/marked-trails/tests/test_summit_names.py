from collections.abc import Sequence
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from summit_helpers import geojsonseq, node_feature, summit_rows, write_summit_parquet
from trip_marked_trails.pipeline import BuildToolError, BuildTools
from trip_marked_trails.summit_names import (
    SUMMIT_FILTER_EXPRESSIONS,
    SUMMIT_SCHEMA,
    extract_summit_names,
    merge_summit_names,
)


class SummitRunner:
    def __init__(self, exported: str, *, fail_export: bool = False) -> None:
        self.exported = exported
        self.fail_export = fail_export
        self.calls: list[list[str]] = []
        self.files_during_export: list[Path] = []

    def capture(self, args: Sequence[str]) -> str:
        raise AssertionError("summit extraction needs no captured output")

    def run(self, args: Sequence[str]) -> None:
        self.calls.append(list(args))
        output = Path(args[args.index("-o") + 1])
        if args[1] == "tags-filter":
            output.write_bytes(b"filtered-summits")
        elif args[1] == "export":
            if self.fail_export:
                raise BuildToolError("osmium exited with status 2")
            assert Path(args[-1]).read_bytes() == b"filtered-summits"
            output.write_text(self.exported, encoding="utf-8")
        else:
            raise AssertionError(f"unexpected osmium command {args[1]}")


def extract_rows(tmp_path: Path, features: list[dict[str, object]], **options: bool) -> Path:
    extract = tmp_path / "extract.osm.pbf"
    extract.write_bytes(b"extract")
    output = tmp_path / "part.parquet"
    runner = SummitRunner(geojsonseq(features, **options))
    count = extract_summit_names(extract, output, tmp_path / "scratch", BuildTools(), runner)
    assert count == pq.read_metadata(output).num_rows
    return output


def test_kind_is_pass_for_mountain_pass_even_when_also_a_saddle(tmp_path: Path) -> None:
    output = extract_rows(
        tmp_path,
        [
            node_feature(1, "Col A", natural="saddle", mountain_pass="yes"),
            node_feature(2, "Col B", natural="saddle"),
            node_feature(3, "Peak C", natural="peak"),
            node_feature(4, "Pass D", natural="peak", mountain_pass="yes"),
        ],
    )

    assert {row["osm_id"]: row["kind"] for row in summit_rows(output)} == {
        1: "pass",
        2: "saddle",
        3: "peak",
        4: "pass",
    }


def test_row_has_node_id_name_as_is_and_coordinates(tmp_path: Path) -> None:
    output = extract_rows(
        tmp_path, [node_feature(42, " Rysy ", lon=20.088, lat=49.179, ele="2499")]
    )

    assert summit_rows(output) == [
        {
            "osm_id": 42,
            "name": " Rysy ",
            "kind": "peak",
            "lat": 49.179,
            "lon": 20.088,
            "ele_m": 2499.0,
        }
    ]


def test_unnamed_nodes_and_non_nodes_are_dropped(tmp_path: Path) -> None:
    output = extract_rows(
        tmp_path,
        [
            node_feature(1, None),
            node_feature(2, ""),
            node_feature(3, "   "),
            node_feature(4, "Way peak", prefix="w"),
            node_feature(5, "Kept"),
        ],
    )

    assert [row["osm_id"] for row in summit_rows(output)] == [5]


@pytest.mark.parametrize(
    ("ele", "expected"),
    [
        ("1980", 1980.0),
        ("1980.5", 1980.5),
        (" 2100 ", 2100.0),
        ("1980 m", 1980.0),
        ("-12", -12.0),
        ("6000 ft", None),
        ("6000'", None),
        ("1,980", None),
        ("2499,5", 2499.5),
        ("2499,55", 2499.55),
        ("2,499,5", None),
        ("1980 M", 1980.0),
        ("1980M", 1980.0),
        ("-500", -500.0),
        ("-501", None),
        ("9000", 9000.0),
        ("9000.5", None),
        ("24990", None),
        ("about 2000", None),
        ("nan", None),
        ("inf", None),
        ("", None),
        (None, None),
    ],
)
def test_elevation_is_a_float_only_when_it_parses_as_metres(
    tmp_path: Path, ele: str | None, expected: float | None
) -> None:
    output = extract_rows(tmp_path, [node_feature(1, "Peak", ele=ele)])

    assert summit_rows(output)[0]["ele_m"] == expected


def test_export_without_record_separators_is_read_too(tmp_path: Path) -> None:
    output = extract_rows(
        tmp_path, [node_feature(1, "One"), node_feature(2, "Two")], separators=False
    )

    assert [row["osm_id"] for row in summit_rows(output)] == [1, 2]


def test_filter_keeps_only_nodes_of_the_three_tags_and_works_on_the_extract(
    tmp_path: Path,
) -> None:
    extract = tmp_path / "extract.osm.pbf"
    extract.write_bytes(b"extract")
    runner = SummitRunner(geojsonseq([node_feature(1, "One")]))

    extract_summit_names(
        extract, tmp_path / "part.parquet", tmp_path / "scratch", BuildTools(), runner
    )

    filter_call = runner.calls[0]
    assert filter_call[:2] == ["osmium", "tags-filter"]
    assert str(extract) in filter_call
    assert filter_call[-3:] == ["n/natural=peak", "n/natural=saddle", "n/mountain_pass=yes"]
    assert tuple(filter_call[-3:]) == SUMMIT_FILTER_EXPRESSIONS
    assert runner.calls[1][:2] == ["osmium", "export"]
    assert "geojsonseq" in runner.calls[1]


def test_intermediate_files_are_deleted(tmp_path: Path) -> None:
    extract_rows(tmp_path, [node_feature(1, "One")])

    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == [
        "extract.osm.pbf",
        "part.parquet",
    ]


def test_failed_export_leaves_no_files_and_no_output(tmp_path: Path) -> None:
    extract = tmp_path / "extract.osm.pbf"
    extract.write_bytes(b"extract")
    output = tmp_path / "part.parquet"

    with pytest.raises(BuildToolError, match="status 2"):
        extract_summit_names(
            extract,
            output,
            tmp_path / "scratch",
            BuildTools(),
            SummitRunner("", fail_export=True),
        )

    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == [
        "extract.osm.pbf"
    ]


def test_malformed_export_line_fails_the_build(tmp_path: Path) -> None:
    extract = tmp_path / "extract.osm.pbf"
    extract.write_bytes(b"extract")

    with pytest.raises(BuildToolError, match="export"):
        extract_summit_names(
            extract,
            tmp_path / "part.parquet",
            tmp_path / "scratch",
            BuildTools(),
            SummitRunner("\x1e{not json\n"),
        )

    assert not (tmp_path / "part.parquet").exists()


def test_extract_without_summits_writes_an_empty_file_with_the_schema(tmp_path: Path) -> None:
    output = extract_rows(tmp_path, [])

    assert pq.read_table(output).column_names == [
        "osm_id",
        "name",
        "kind",
        "lat",
        "lon",
        "ele_m",
    ]
    assert pq.read_metadata(output).num_rows == 0


def test_merge_collapses_a_node_found_in_two_countries(tmp_path: Path) -> None:
    first = write_summit_parquet(tmp_path / "a.parquet", [3, 1, 2])
    second = write_summit_parquet(tmp_path / "b.parquet", [2, 4])
    output = tmp_path / "merged.parquet"

    count = merge_summit_names([first, second], output)

    assert count == 4
    assert sorted(row["osm_id"] for row in summit_rows(output)) == [1, 2, 3, 4]


def test_merge_keeps_the_row_of_the_first_part_for_a_duplicate(tmp_path: Path) -> None:
    first = write_summit_parquet(tmp_path / "a.parquet", [7], names={7: "Rysy"})
    second = write_summit_parquet(tmp_path / "b.parquet", [7], names={7: "Rysy edited"})
    output = tmp_path / "merged.parquet"

    merge_summit_names([first, second], output)

    assert [row["name"] for row in summit_rows(output)] == ["Rysy"]


def test_merge_deletes_its_inputs(tmp_path: Path) -> None:
    parts = [
        write_summit_parquet(tmp_path / "a.parquet", [1]),
        write_summit_parquet(tmp_path / "b.parquet", [2]),
    ]

    merge_summit_names(parts, tmp_path / "merged.parquet")

    assert not any(part.exists() for part in parts)


def test_merge_of_empty_parts_gives_an_empty_file(tmp_path: Path) -> None:
    part = write_summit_parquet(tmp_path / "a.parquet", [])

    assert merge_summit_names([part], tmp_path / "merged.parquet") == 0
    assert pq.read_metadata(tmp_path / "merged.parquet").num_rows == 0


def test_row_groups_are_never_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("trip_marked_trails.summit_names._BATCH_ROWS", 2)

    output = extract_rows(tmp_path, [node_feature(i, f"Peak {i}") for i in range(1, 5)])

    metadata = pq.read_metadata(output)
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [2, 2]


def test_file_without_rows_has_no_row_groups(tmp_path: Path) -> None:
    output = extract_rows(tmp_path, [])

    assert pq.read_metadata(output).num_row_groups == 0
    assert pq.read_schema(output).equals(SUMMIT_SCHEMA)
