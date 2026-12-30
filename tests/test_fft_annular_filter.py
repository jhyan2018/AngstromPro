from __future__ import annotations

import numpy as np
import pytest

from angstrompro.algorithms.fft_filter import _radial_coordinates
from angstrompro.core.data.annotation_data import PointSetData
from angstrompro.core.data.uds_data import Axis, AxisType, UdsDataStru
from angstrompro.core.processes import ProcessRegistry


PROCESS = "spectral.fft_annular_filter_2d"


def _source(
    shape: tuple[int, int, int] = (2, 16, 16),
    *,
    row_spacing: float = 1.0,
    column_spacing: float = 1.0,
) -> UdsDataStru:
    rng = np.random.default_rng(42)
    return UdsDataStru(
        name="topography",
        data=rng.normal(size=shape),
        axes=[
            Axis(
                values=np.arange(shape[0], dtype=float),
                label="Layer",
                axis_type=AxisType.INDEX,
            ),
            Axis(
                values=np.arange(shape[1], dtype=float) * row_spacing,
                label="Y (nm)",
                units="nm",
                axis_type=AxisType.SPATIAL_Y,
            ),
            Axis(
                values=np.arange(shape[2], dtype=float) * column_spacing,
                label="X (nm)",
                units="nm",
                axis_type=AxisType.SPATIAL_X,
            ),
        ],
        info={"source": "measurement.sxm"},
    )


def _annotations(points: list[list[float]]) -> dict:
    return {"filter_points": PointSetData(np.asarray(points, dtype=float))}


def _run(
    source: UdsDataStru,
    points: list[list[float]],
    *,
    action: str,
    edge_softness: float = 0.0,
) -> UdsDataStru:
    return ProcessRegistry().run(
        PROCESS,
        {"data": source},
        {"action": action, "edge_softness": edge_softness},
        _annotations(points),
    )


def test_annular_filter_schema_reuses_filter_points() -> None:
    entry = ProcessRegistry().get(PROCESS)

    assert entry.label == "FFT Annular Filter 2D"
    assert entry.schema.annotations[0].role == "filter_points"
    assert [parameter.name for parameter in entry.schema.params] == [
        "action",
        "edge_softness",
    ]
    assert entry.schema.params[0].choices == ["Isolate", "Notch out"]


def test_isolate_and_notch_are_complementary_real_space_outputs() -> None:
    source = _source()
    points = [[8.0, 10.0], [8.0, 13.0]]

    isolated = _run(source, points, action="Isolate")
    notched = _run(source, points, action="Notch out")

    np.testing.assert_allclose(
        isolated.data + notched.data,
        source.data,
        rtol=0.0,
        atol=1.0e-12,
    )
    assert isolated.name == "topography_afi"
    assert notched.name == "topography_afo"
    assert isolated.data.dtype == notched.data.dtype == np.float64
    assert isolated.proc_history[-1].step == PROCESS
    assert isolated.info["source"] == "measurement.sxm"
    assert isolated.info["fft_annular_filter"]["action"] == "Isolate"
    assert isolated.info["fft_annular_filter"]["radius_metric"] == (
        "reciprocal_axes"
    )
    assert isolated.info["fft_annular_filter"]["filter_point_count_used"] == 2


def test_only_first_two_filter_points_define_the_annulus() -> None:
    source = _source()
    first_two = [[8.0, 10.0], [8.0, 13.0]]

    expected = _run(source, first_two, action="Isolate", edge_softness=1.5)
    with_extra = _run(
        source,
        [*first_two, [0.0, 0.0], [15.0, 15.0]],
        action="Isolate",
        edge_softness=1.5,
    )

    np.testing.assert_array_equal(with_extra.data, expected.data)


def test_reciprocal_metric_is_physically_circular_for_anisotropic_sampling() -> None:
    source = _source((1, 8, 8), row_spacing=1.0, column_spacing=2.0)

    radius, _point_radius, _step, units, metric = _radial_coordinates(source)

    # One row pixel and two column pixels both represent 0.125 1/nm.
    assert radius[5, 4] == pytest.approx(radius[4, 6])
    assert units == "1/nm"
    assert metric == "reciprocal_axes"


@pytest.mark.parametrize(
    ("points", "message"),
    [
        ([[8.0, 10.0]], "at least two"),
        ([[8.0, 10.0], [10.0, 8.0]], "same Gamma radius"),
        ([[8.0, 10.0], [8.0, 20.0]], "inside the FFT image"),
    ],
)
def test_annular_filter_rejects_invalid_boundary_points(
    points: list[list[float]],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _run(_source(), points, action="Isolate")
