import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from summit_helpers import write_summit_parquet
from trip_marked_trails import cli
from trip_marked_trails.cli import BuildStep, main
from trip_marked_trails.pipeline import BuildArtifact
from trip_marked_trails.publish import read_pointer
from trip_object_store import LocalObjectStore


def build_of(
    size: int,
    trail_count: int = 100,
    summit_count: int = 100,
    summit_file: bytes | None = None,
) -> BuildStep:
    def step(region: str, work_dir: Path) -> BuildArtifact:
        work_dir.mkdir(parents=True, exist_ok=True)
        pmtiles = work_dir / "fake.pmtiles"
        with pmtiles.open("wb") as fh:
            fh.truncate(size)
        summits = work_dir / "fake-summits.parquet"
        if summit_file is None:
            write_summit_parquet(summits, list(range(summit_count)))
        else:
            summits.write_bytes(summit_file)
        return BuildArtifact(
            pmtiles_path=pmtiles,
            osm_data_date="2026-11-26T20:21:03Z",
            marked_trail_count=trail_count,
            summit_names_path=summits,
        )

    return step


def publish(tmp_path: Path, build_date: str, build_step: BuildStep, *extra_args: str) -> int:
    return main(
        [
            "build-publish",
            "--region",
            "europe/andorra",
            "--store-dir",
            str(tmp_path / "store"),
            "--work-dir",
            str(tmp_path / "work"),
            "--build-date",
            build_date,
            *extra_args,
        ],
        build_step=build_step,
    )


def pointer_of(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / "store" / "current.json").read_text(encoding="utf-8"))


def build_ids(tmp_path: Path) -> list[str]:
    store = LocalObjectStore(tmp_path / "store")
    return sorted({info.key.split("/")[1] for info in store.iter_objects("builds/")})


def test_first_build_is_checked_only_against_the_size_budget(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(500, trail_count=7)) == 0

    pointer = pointer_of(tmp_path)
    assert pointer["current_build_id"] == "2026-11-01"
    assert pointer["previous_build_id"] is None
    assert build_ids(tmp_path) == ["2026-11-01"]


def test_second_build_switches_the_pointer_and_keeps_both_builds(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0
    assert publish(tmp_path, "2026-11-02", build_of(1100, trail_count=110)) == 0

    pointer = pointer_of(tmp_path)
    assert pointer["current_build_id"] == "2026-11-02"
    assert pointer["previous_build_id"] == "2026-11-01"
    assert pointer["size_bytes"] == 1100
    assert pointer["marked_trail_count"] == 110
    assert build_ids(tmp_path) == ["2026-11-01", "2026-11-02"]


def test_third_build_deletes_the_oldest_before_building(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0
    assert publish(tmp_path, "2026-11-02", build_of(1000)) == 0
    seen_during_build: list[list[str]] = []
    inner = build_of(1000)

    def observing_build(region: str, work_dir: Path) -> BuildArtifact:
        seen_during_build.append(build_ids(tmp_path))
        return inner(region, work_dir)

    assert publish(tmp_path, "2026-11-03", observing_build) == 0

    assert seen_during_build == [["2026-11-02"]]
    pointer = pointer_of(tmp_path)
    assert pointer["current_build_id"] == "2026-11-03"
    assert pointer["previous_build_id"] == "2026-11-02"
    assert build_ids(tmp_path) == ["2026-11-02", "2026-11-03"]


@pytest.mark.parametrize(
    ("size", "trail_count"),
    [(1300, 100), (700, 100), (1000, 130), (1000, 70)],
    ids=["size-too-large", "size-too-small", "count-too-large", "count-too-small"],
)
def test_validation_failure_keeps_the_pointer_and_exits_non_zero(
    tmp_path: Path, size: int, trail_count: int
) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0
    pointer_before = (tmp_path / "store" / "current.json").read_bytes()

    assert publish(tmp_path, "2026-11-02", build_of(size, trail_count)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01"]


def test_builds_at_twenty_percent_from_the_current_build_are_accepted(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, trail_count=100)) == 0
    assert publish(tmp_path, "2026-11-02", build_of(800, trail_count=120)) == 0

    assert pointer_of(tmp_path)["current_build_id"] == "2026-11-02"


def test_pointer_records_the_summit_names_file_of_the_build(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_count=7)) == 0

    pointer = pointer_of(tmp_path)
    stored = (tmp_path / "store" / "builds/2026-11-01/summit_names.parquet").read_bytes()
    assert pointer["summit_names_key"] == "builds/2026-11-01/summit_names.parquet"
    assert pointer["summit_name_count"] == 7
    assert pointer["summit_names_size_bytes"] == len(stored)
    assert pointer["summit_names_sha256"] == hashlib.sha256(stored).hexdigest()
    assert pointer["pmtiles_key"] == "builds/2026-11-01/marked-trails.pmtiles"


def test_summit_names_file_is_deleted_from_the_work_directory_after_publishing(
    tmp_path: Path,
) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0

    assert list((tmp_path / "work").iterdir()) == []


def test_first_build_with_summit_names_but_no_rows_is_rejected(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_count=0)) == 1

    assert not (tmp_path / "store" / "current.json").exists()
    assert build_ids(tmp_path) == []


@pytest.mark.parametrize(
    "summit_file", [b"", b"not a parquet file"], ids=["zero-bytes", "not-parquet"]
)
def test_unreadable_summit_names_file_is_rejected(tmp_path: Path, summit_file: bytes) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_file=summit_file)) == 1

    assert not (tmp_path / "store" / "current.json").exists()
    assert build_ids(tmp_path) == []


@pytest.mark.parametrize(
    "summit_count", [79, 121, 0], ids=["twenty-one-percent-smaller", "larger", "empty"]
)
def test_summit_names_outside_twenty_percent_keep_the_pointer(
    tmp_path: Path, summit_count: int
) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_count=100)) == 0
    pointer_before = (tmp_path / "store" / "current.json").read_bytes()

    assert publish(tmp_path, "2026-11-02", build_of(1000, summit_count=summit_count)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01"]


@pytest.mark.parametrize("summit_count", [80, 120], ids=["exactly-minus-20", "exactly-plus-20"])
def test_summit_names_at_twenty_percent_are_accepted(tmp_path: Path, summit_count: int) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_count=100)) == 0

    assert publish(tmp_path, "2026-11-02", build_of(1000, summit_count=summit_count)) == 0

    assert pointer_of(tmp_path)["summit_name_count"] == summit_count


def test_current_build_without_summit_names_is_checked_only_for_non_empty(
    tmp_path: Path,
) -> None:
    seed_published(tmp_path)

    assert publish(tmp_path, "2026-11-03", build_of(1000, summit_count=3)) == 0

    assert pointer_of(tmp_path)["summit_name_count"] == 3


def test_current_build_without_summit_names_still_rejects_an_empty_file(tmp_path: Path) -> None:
    pointer_before = seed_published(tmp_path)

    assert publish(tmp_path, "2026-11-03", build_of(1000, summit_count=0)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-02"]


def test_pointer_without_summit_fields_parses_with_empty_defaults(tmp_path: Path) -> None:
    seed_published(tmp_path)

    pointer = read_pointer(LocalObjectStore(tmp_path / "store"))

    assert pointer is not None
    assert pointer.current_build_id == "2026-11-02"
    assert pointer.summit_name_count is None
    assert pointer.summit_names_key is None
    assert pointer.summit_names_size_bytes is None
    assert pointer.summit_names_sha256 is None


def test_pointer_with_summit_fields_and_unknown_keys_parses(tmp_path: Path) -> None:
    seed_published(
        tmp_path,
        summit_name_count=12,
        summit_names_key="builds/2026-11-02/summit_names.parquet",
        summit_names_size_bytes=345,
        summit_names_sha256="ab",
        added_by_a_newer_version="x",
    )

    pointer = read_pointer(LocalObjectStore(tmp_path / "store"))

    assert pointer is not None
    assert (pointer.summit_name_count, pointer.summit_names_size_bytes) == (12, 345)


def test_summit_names_that_fail_validation_upload_nothing_even_when_tiles_are_fine(
    tmp_path: Path,
) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_count=100)) == 0
    keys_before = sorted(i.key for i in LocalObjectStore(tmp_path / "store").iter_objects(""))

    assert publish(tmp_path, "2026-11-02", build_of(1000, summit_count=10)) == 1

    assert (
        sorted(i.key for i in LocalObjectStore(tmp_path / "store").iter_objects("")) == keys_before
    )


class FailingSummitUploadStore(LocalObjectStore):
    def put_file(self, key: str, source: Path, **kwargs: object) -> None:
        if key.endswith("summit_names.parquet"):
            raise OSError("summit upload failed")
        super().put_file(key, source, **kwargs)  # type: ignore[arg-type]


def test_failed_summit_names_upload_removes_the_tiles_and_keeps_the_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer_before = seed_published(tmp_path)
    monkeypatch.setattr(
        cli,
        "build_trail_store",
        lambda settings, **_: FailingSummitUploadStore(tmp_path / "store"),
    )

    assert publish(tmp_path, "2026-11-03", build_of(1000)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-02"]


def test_build_failure_keeps_the_pointer_and_exits_non_zero(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0
    pointer_before = (tmp_path / "store" / "current.json").read_bytes()

    def failing_build(region: str, work_dir: Path) -> BuildArtifact:
        raise RuntimeError("planetiler exited with status 1")

    assert publish(tmp_path, "2026-11-02", failing_build) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01"]


def test_build_over_the_size_budget_is_rejected_even_for_the_first_build(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(2001), "--size-budget-bytes", "2000") == 1

    assert not (tmp_path / "store" / "current.json").exists()
    assert build_ids(tmp_path) == []


def test_build_at_the_size_budget_is_accepted(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(2000), "--size-budget-bytes", "2000") == 0


def test_default_size_budget_is_one_gigabyte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MARKED_TRAILS_SIZE_BUDGET_BYTES", raising=False)

    assert publish(tmp_path, "2026-11-01", build_of(1024**3 + 1)) == 1
    assert publish(tmp_path, "2026-11-01", build_of(1024**3)) == 0


def test_size_budget_can_be_set_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARKED_TRAILS_SIZE_BUDGET_BYTES", "999")

    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 1


def test_budget_exceeded_on_a_later_build_keeps_the_pointer(tmp_path: Path) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0
    pointer_before = (tmp_path / "store" / "current.json").read_bytes()

    assert publish(tmp_path, "2026-11-02", build_of(1000), "--size-budget-bytes", "999") == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before


def test_current_build_without_a_trail_count_skips_the_count_check(tmp_path: Path) -> None:
    store_dir = tmp_path / "store"
    (store_dir / "builds/2026-11-01").mkdir(parents=True)
    (store_dir / "builds/2026-11-01/marked-trails.pmtiles").write_bytes(b"x" * 1000)
    (store_dir / "current.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "region": "europe/andorra",
                "current_build_id": "2026-11-01",
                "previous_build_id": None,
                "pmtiles_key": "builds/2026-11-01/marked-trails.pmtiles",
                "size_bytes": 1000,
                "sha256": "00",
                "osm_data_date": None,
                "built_at": "2026-11-01T10:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    assert publish(tmp_path, "2026-11-02", build_of(1000, trail_count=5)) == 0


def seed_published(tmp_path: Path, **pointer_overrides: object) -> bytes:
    store = LocalObjectStore(tmp_path / "store")
    for build_id in ("2026-11-01", "2026-11-02"):
        store.put_bytes(f"builds/{build_id}/marked-trails.pmtiles", b"x" * 1000)
    pointer = {
        "schema_version": 1,
        "region": "europe/andorra",
        "current_build_id": "2026-11-02",
        "previous_build_id": "2026-11-01",
        "pmtiles_key": "builds/2026-11-02/marked-trails.pmtiles",
        "size_bytes": 1000,
        "sha256": "00",
        "osm_data_date": None,
        "built_at": "2026-11-02T10:00:00+00:00",
        "marked_trail_count": 100,
    }
    pointer.update(pointer_overrides)
    payload = json.dumps(pointer).encode("utf-8")
    store.put_bytes("current.json", payload)
    return payload


def test_three_runs_on_one_date_never_reuse_a_build_id(tmp_path: Path) -> None:
    for _ in range(3):
        assert publish(tmp_path, "2026-11-27", build_of(1000)) == 0

    pointer = pointer_of(tmp_path)
    assert pointer["current_build_id"] == "2026-11-27-3"
    assert pointer["previous_build_id"] == "2026-11-27-2"
    assert build_ids(tmp_path) == ["2026-11-27-2", "2026-11-27-3"]


def test_new_build_id_is_above_the_ids_named_by_the_pointer(tmp_path: Path) -> None:
    seed_published(
        tmp_path,
        current_build_id="2026-11-27-4",
        previous_build_id="2026-11-27-3",
        pmtiles_key="builds/2026-11-27-4/marked-trails.pmtiles",
    )
    LocalObjectStore(tmp_path / "store").put_bytes(
        "builds/2026-11-27-4/marked-trails.pmtiles", b"x" * 1000
    )

    assert publish(tmp_path, "2026-11-27", build_of(1000)) == 0

    assert pointer_of(tmp_path)["current_build_id"] == "2026-11-27-5"


@pytest.mark.parametrize(
    "override",
    [
        {"current_build_id": "2026-11-2"},
        {"current_build_id": ""},
        {"current_build_id": "../2026-11-02"},
        {"pmtiles_key": "builds/2026-11-01/marked-trails.pmtiles"},
        {
            "current_build_id": "2026-11-03",
            "pmtiles_key": "builds/2026-11-03/marked-trails.pmtiles",
        },
    ],
    ids=["typo", "empty", "traversal", "mismatched-key", "missing-object"],
)
def test_invalid_pointer_deletes_nothing_and_fails(
    tmp_path: Path, override: dict[str, object]
) -> None:
    pointer_before = seed_published(tmp_path, **override)
    calls: list[str] = []

    def build(region: str, work_dir: Path) -> BuildArtifact:
        calls.append(region)
        return build_of(1000)(region, work_dir)

    assert publish(tmp_path, "2026-11-03", build) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01", "2026-11-02"]
    assert calls == []


def seed_published_with_summit_names(tmp_path: Path, **pointer_overrides: object) -> bytes:
    store = LocalObjectStore(tmp_path / "store")
    summit_file = write_summit_parquet(tmp_path / "seed.parquet", [1, 2, 3])
    store.put_bytes("builds/2026-11-02/summit_names.parquet", summit_file.read_bytes())
    fields: dict[str, object] = {
        "summit_names_key": "builds/2026-11-02/summit_names.parquet",
        "summit_name_count": 3,
        "summit_names_size_bytes": summit_file.stat().st_size,
        "summit_names_sha256": "00",
    }
    fields.update(pointer_overrides)
    return seed_published(tmp_path, **fields)


def test_pointer_with_matching_summit_names_is_accepted_and_pruned_around(
    tmp_path: Path,
) -> None:
    seed_published_with_summit_names(tmp_path)

    assert publish(tmp_path, "2026-11-03", build_of(1000, summit_count=3)) == 0

    assert build_ids(tmp_path) == ["2026-11-02", "2026-11-03"]


@pytest.mark.parametrize(
    "override",
    [
        {"summit_names_key": "builds/2026-11-01/summit_names.parquet"},
        {"summit_names_key": "builds/2026-11-02/other.parquet"},
        {"summit_names_size_bytes": None},
        {"summit_names_sha256": None},
        {"summit_names_key": None},
        {"summit_names_key": None, "summit_names_size_bytes": None, "summit_names_sha256": None},
    ],
    ids=[
        "key-of-another-build",
        "key-with-another-name",
        "size-missing",
        "sha-missing",
        "key-missing-but-others-set",
        "count-only",
    ],
)
def test_pointer_with_inconsistent_summit_fields_deletes_nothing_and_fails(
    tmp_path: Path, override: dict[str, object]
) -> None:
    pointer_before = seed_published_with_summit_names(tmp_path, **override)
    calls: list[str] = []

    def build(region: str, work_dir: Path) -> BuildArtifact:
        calls.append(region)
        return build_of(1000, summit_count=3)(region, work_dir)

    assert publish(tmp_path, "2026-11-03", build) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01", "2026-11-02"]
    assert calls == []


def test_pointer_without_summit_name_count_resets_the_baseline_to_non_empty(
    tmp_path: Path,
) -> None:
    seed_published_with_summit_names(tmp_path, summit_name_count=None)

    assert publish(tmp_path, "2026-11-03", build_of(1000, summit_count=40)) == 0

    assert pointer_of(tmp_path)["summit_name_count"] == 40
    assert build_ids(tmp_path) == ["2026-11-02", "2026-11-03"]


def test_pointer_naming_a_missing_summit_names_object_deletes_nothing_and_fails(
    tmp_path: Path,
) -> None:
    pointer_before = seed_published_with_summit_names(tmp_path)
    LocalObjectStore(tmp_path / "store").delete("builds/2026-11-02/summit_names.parquet")
    calls: list[str] = []

    def build(region: str, work_dir: Path) -> BuildArtifact:
        calls.append(region)
        return build_of(1000, summit_count=3)(region, work_dir)

    assert publish(tmp_path, "2026-11-03", build) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-01", "2026-11-02"]
    assert calls == []


def test_summit_names_file_with_a_wrong_column_is_rejected(tmp_path: Path) -> None:
    wrong = tmp_path / "wrong.parquet"
    pq.write_table(
        pa.table({"osm_id": pa.array([1], pa.int64()), "title": pa.array(["A"], pa.string())}),
        wrong,
    )

    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_file=wrong.read_bytes())) == 1

    assert not (tmp_path / "store" / "current.json").exists()
    assert build_ids(tmp_path) == []


def test_summit_names_file_with_a_wrong_column_type_is_rejected(tmp_path: Path) -> None:
    wrong = tmp_path / "wrong.parquet"
    pq.write_table(
        pa.table(
            {
                "osm_id": pa.array(["n1"], pa.string()),
                "name": pa.array(["A"], pa.string()),
                "kind": pa.array(["peak"], pa.string()),
                "lat": pa.array([42.5], pa.float64()),
                "lon": pa.array([1.5], pa.float64()),
                "ele_m": pa.array([None], pa.float64()),
            }
        ),
        wrong,
    )

    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_file=wrong.read_bytes())) == 1

    assert build_ids(tmp_path) == []


def test_corrupt_pointer_deletes_nothing_and_fails(tmp_path: Path) -> None:
    seed_published(tmp_path)
    (tmp_path / "store" / "current.json").write_text("{not json", encoding="utf-8")

    assert publish(tmp_path, "2026-11-03", build_of(1000)) == 1

    assert build_ids(tmp_path) == ["2026-11-01", "2026-11-02"]


@pytest.mark.parametrize(
    ("size", "trail_count"), [(0, 5), (500, 0)], ids=["zero-size", "zero-trail-count"]
)
def test_first_build_with_zero_size_or_count_is_rejected(
    tmp_path: Path, size: int, trail_count: int
) -> None:
    assert publish(tmp_path, "2026-11-01", build_of(size, trail_count)) == 1

    assert not (tmp_path / "store" / "current.json").exists()
    assert build_ids(tmp_path) == []


@pytest.mark.parametrize("budget", ["0", "-5"])
def test_size_budget_of_zero_or_below_is_rejected(tmp_path: Path, budget: str) -> None:
    with pytest.raises(SystemExit):
        publish(tmp_path, "2026-11-01", build_of(1000), "--size-budget-bytes", budget)


def test_empty_size_budget_environment_falls_back_to_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARKED_TRAILS_SIZE_BUDGET_BYTES", "")

    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 0


def test_zero_size_budget_in_the_environment_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARKED_TRAILS_SIZE_BUDGET_BYTES", "0")

    with pytest.raises(SystemExit):
        publish(tmp_path, "2026-11-01", build_of(1000))


class FailingPointerStore(LocalObjectStore):
    def put_bytes(self, key: str, data: bytes, **kwargs: object) -> None:
        if key == "current.json":
            raise OSError("pointer write failed")
        super().put_bytes(key, data, **kwargs)  # type: ignore[arg-type]


def test_failed_pointer_write_keeps_the_new_build_and_the_old_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer_before = seed_published(tmp_path)
    monkeypatch.setattr(
        cli, "build_trail_store", lambda settings, **_: FailingPointerStore(tmp_path / "store")
    )

    assert publish(tmp_path, "2026-11-03", build_of(1000)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-02", "2026-11-03"]


class FailingUploadStore(LocalObjectStore):
    def put_file(self, key: str, source: Path, **kwargs: object) -> None:
        super().put_file(key, source, **kwargs)  # type: ignore[arg-type]
        raise RuntimeError("upload boom")

    def delete(self, key: str) -> None:
        raise OSError("delete boom")


def test_failed_cleanup_delete_does_not_hide_the_upload_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(
        cli, "build_trail_store", lambda settings, **_: FailingUploadStore(tmp_path / "store")
    )

    assert publish(tmp_path, "2026-11-01", build_of(1000)) == 1

    assert "upload boom" in caplog.text
    assert not (tmp_path / "store" / "current.json").exists()


class ShortUploadStore(LocalObjectStore):
    def put_file(self, key: str, source: Path, **kwargs: object) -> None:
        super().put_bytes(key, b"truncated", **kwargs)  # type: ignore[arg-type]


def test_upload_with_a_different_size_is_removed_and_the_pointer_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer_before = seed_published(tmp_path)
    monkeypatch.setattr(
        cli, "build_trail_store", lambda settings, **_: ShortUploadStore(tmp_path / "store")
    )

    assert publish(tmp_path, "2026-11-03", build_of(1000)) == 1

    assert (tmp_path / "store" / "current.json").read_bytes() == pointer_before
    assert build_ids(tmp_path) == ["2026-11-02"]


def test_pointer_records_the_highest_build_id_allocated(tmp_path: Path) -> None:
    for _ in range(2):
        assert publish(tmp_path, "2026-11-27", build_of(1000)) == 0

    assert pointer_of(tmp_path)["last_build_id"] == "2026-11-27-2"


def test_rollback_to_the_first_build_with_last_build_id_kept_never_reuses_an_id(
    tmp_path: Path,
) -> None:
    for _ in range(2):
        assert publish(tmp_path, "2026-11-27", build_of(1000)) == 0
    rolled_back = {
        **pointer_of(tmp_path),
        "current_build_id": "2026-11-27",
        "previous_build_id": None,
        "pmtiles_key": "builds/2026-11-27/marked-trails.pmtiles",
        "summit_names_key": "builds/2026-11-27/summit_names.parquet",
    }
    LocalObjectStore(tmp_path / "store").put_bytes(
        "current.json", json.dumps(rolled_back).encode("utf-8")
    )

    assert publish(tmp_path, "2026-11-27", build_of(1000)) == 0

    pointer = pointer_of(tmp_path)
    assert pointer["current_build_id"] == "2026-11-27-3"
    assert pointer["last_build_id"] == "2026-11-27-3"


def test_failed_pointer_write_is_logged_as_possibly_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seed_published(tmp_path)
    monkeypatch.setattr(
        cli, "build_trail_store", lambda settings, **_: FailingPointerStore(tmp_path / "store")
    )

    assert publish(tmp_path, "2026-11-03", build_of(1000)) == 1

    assert "published pointer may have changed" in caplog.text


def test_summit_names_file_with_a_null_required_value_is_rejected(tmp_path: Path) -> None:
    from trip_marked_trails.summit_names import SUMMIT_SCHEMA

    nulled = tmp_path / "nulled.parquet"
    pq.write_table(
        pa.table(
            {
                "osm_id": [1, 2],
                "name": ["A", None],
                "kind": ["peak", "peak"],
                "lat": [1.0, 2.0],
                "lon": [1.0, 2.0],
                "ele_m": [None, None],
            },
            schema=SUMMIT_SCHEMA,
        ),
        nulled,
    )

    assert publish(tmp_path, "2026-11-01", build_of(1000, summit_file=nulled.read_bytes())) == 1
