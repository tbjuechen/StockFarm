"""Small offline correctness checks for the standalone storage experiment."""

from argparse import Namespace

import numpy as np
import pytest

from benchmarks.storage_layouts import (
    Codec,
    assert_signature,
    build,
    kernel,
    mapped_pipeline,
    opened,
    pipeline,
    preloaded_pipeline,
    probe_memory,
    probe_mmap,
    probe_pages,
    run,
    signature,
    synthetic,
)


@pytest.mark.parametrize("backend", ["raw", "zstd", "sqlite"])
@pytest.mark.parametrize("period,width", [(1, 5), (4, 17), (8, 5)])
def test_reads_and_cache(tmp_path, backend, period, width):
    values = synthetic(3, 35, 17)
    codec = Codec()
    build(tmp_path, values, period, width, backend, codec)
    with opened(tmp_path, codec, 1024) as reader:
        for fields, start, end, symbols in [
            ([0, 1, 2], 0, 35, None),
            ([2, 0], 3, 23, np.array([16, 0, 8, 8, 3])),
            ([1], 34, 35, np.array([16])),
            ([0], 0, 1, np.array([0])),
        ]:
            expected = values[fields, start:end]
            if symbols is not None:
                expected = expected[:, :, symbols]
            for _ in range(2):
                np.testing.assert_array_equal(
                    reader.read(fields, start, end, symbols), expected
                )
                assert reader.cache_size <= reader.cache_limit


@pytest.mark.parametrize("backend", ["raw", "zstd", "sqlite"])
@pytest.mark.parametrize("batch", [1, 4, 21])
@pytest.mark.parametrize("prefetch", [False, True])
@pytest.mark.parametrize("kind", ["light", "rank"])
def test_stream_matches_full_history(tmp_path, backend, batch, prefetch, kind):
    values = synthetic(3, 35, 17)
    codec = Codec()
    build(tmp_path, values, 7, 5, backend, codec)
    expected = signature(kernel(values, 25, 10, kind))
    with opened(tmp_path, codec, 4096) as reader:
        result = pipeline(reader, batch, 10, kind, prefetch)
        assert_signature(result["signature"], expected)
        assert reader.cache_size <= reader.cache_limit
    with opened(tmp_path, codec) as reader:
        result = preloaded_pipeline(reader, batch, 10, kind)
        assert_signature(result["signature"], expected)


def test_cold_run_with_one_field(tmp_path):
    report = run(
        Namespace(
            root=tmp_path / "data",
            output=tmp_path / "results.json",
            fields=1,
            days=20,
            stocks=11,
            lag=5,
            repeats=1,
            pipeline_repeats=1,
            reserve_gib=0,
            cpus="",
            quick=True,
            cold_pipelines=True,
            batches=[3],
            kernels=["light"],
        )
    )
    assert report["parameters"]["pipeline_page_cache"] == "cold_advised"
    assert len(report["layouts"]) == 3
    assert all(len(layout["pipelines"]) == 3 for layout in report["layouts"])
    assert not list((tmp_path / "data").iterdir())


def test_fresh_process_memory_probe(tmp_path):
    report = probe_memory(
        Namespace(
            root=tmp_path / "data",
            output=tmp_path / "results.json",
            cpus="",
            fields=2,
            days=20,
            stocks=11,
            lag=5,
            reserve_gib=0,
        )
    )
    assert [row["days"] for row in report["measurements"]] == [20, 20, 20, 80, 80, 80]
    assert all(row["seconds"] > 0 for row in report["measurements"])
    assert not list((tmp_path / "data").iterdir())


@pytest.mark.parametrize("kind", ["light", "rank"])
@pytest.mark.parametrize("batch", [1, 8, 63])
def test_mapped_window_and_page_release(tmp_path, kind, batch):
    values = synthetic(4, 35, 173)
    path = tmp_path / "values.bin"
    values.tofile(path)
    result = mapped_pipeline(path, values.shape, batch, 10, kind)
    assert_signature(result["signature"], signature(kernel(values, 25, 10, kind)))


def test_mapped_probe(tmp_path):
    report = probe_mmap(
        Namespace(
            root=tmp_path / "data",
            output=tmp_path / "mapped.json",
            cpus="",
            fields=2,
            days=35,
            stocks=173,
            lag=10,
            reserve_gib=0,
            batches=[3],
            kernels=["light"],
            pipeline_repeats=1,
        )
    )
    assert {row["cold_advised"] for row in report["measurements"]} == {True, False}
    assert report["parameters"]["fields"] == 2
    assert not list((tmp_path / "data").iterdir())


def test_page_layout_probe(tmp_path):
    report = probe_pages(
        Namespace(
            root=tmp_path / "data",
            output=tmp_path / "pages.json",
            cpus="",
            fields=2,
            days=35,
            stocks=173,
            reserve_gib=0,
        )
    )
    assert len(report["measurements"]) == 8
    for width in (128, 173):
        assert (
            len(
                {
                    row["payload_bytes"]
                    for row in report["measurements"]
                    if row["width"] == width
                }
            )
            == 1
        )
    assert not list((tmp_path / "data").iterdir())
