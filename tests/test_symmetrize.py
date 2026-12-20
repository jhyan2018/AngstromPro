from __future__ import annotations

import numpy as np

from angstrompro.algorithms.symmetrize import (
    _mirror_center,
    _reflection_coordinates,
)
from angstrompro.core.data.uds_data import (
    Axis,
    FFT_DOMAIN_KEY,
    FFT_TRANSFORM_KEY,
    UdsDataStru,
)
from angstrompro.core.processes.registry import ProcessRegistry


def _uds(
    layer: np.ndarray,
    *,
    name: str = "image",
    fft: bool = False,
) -> UdsDataStru:
    height, width = layer.shape
    if fft:
        row_values = np.fft.fftshift(np.fft.fftfreq(height))
        column_values = np.fft.fftshift(np.fft.fftfreq(width))
        info = {
            FFT_DOMAIN_KEY: "reciprocal",
            FFT_TRANSFORM_KEY: "fft_2d",
        }
    else:
        row_values = np.arange(height, dtype=float)
        column_values = np.arange(width, dtype=float)
        info = {}
    return UdsDataStru(
        name=name,
        data=np.asarray(layer)[np.newaxis],
        axes=[
            Axis(values=np.array([0.0]), label="Layer"),
            Axis(values=row_values, label="Y"),
            Axis(values=column_values, label="X"),
        ],
        info=info,
    )


def _run(source: UdsDataStru, angle: float, *, apply_abs: bool = False):
    return ProcessRegistry().run(
        "spatial.mirror_symmetrize_2d",
        {"data": source},
        {
            "angle_degrees": angle,
            "apply_abs": apply_abs,
            "interpolation_order": 1,
        },
    )


def test_mirror_schema_accepts_fractional_angles() -> None:
    entry = ProcessRegistry().get("spatial.mirror_symmetrize_2d")
    angle = next(param for param in entry.schema.params
                 if param.name == "angle_degrees")

    assert entry.label == "Mirror Symmetrize 2D"
    assert angle.type is float
    assert angle.step == 0.1
    assert angle.decimals == 4


def test_even_fft_reflects_about_zero_frequency_pixel() -> None:
    layer = np.zeros((6, 6), dtype=float)
    layer[2, 4] = 2.0
    source = _uds(layer, name="map_fft", fft=True)

    assert _mirror_center(source) == (3.0, 3.0)
    result = _run(source, 0.0)

    assert result.name == "map_mirror_fft"
    assert result.data[0, 2, 4] == 1.0
    assert result.data[0, 4, 4] == 1.0
    assert np.count_nonzero(result.data) == 2
    assert result.info[FFT_DOMAIN_KEY] == "reciprocal"
    assert result.proc_history[-1].step == "spatial.mirror_symmetrize_2d"


def test_fractional_angle_preserves_a_function_symmetric_about_that_axis() -> None:
    angle = 23.75
    radians = np.deg2rad(angle)
    rows, columns = np.indices((11, 11), dtype=float)
    # Projection along the requested mirror axis is unchanged by reflection.
    layer = ((columns - 5.0) * np.cos(radians)
             - (rows - 5.0) * np.sin(radians))

    result = _run(_uds(layer), angle)

    np.testing.assert_allclose(result.data[0], layer, rtol=0.0, atol=1.0e-12)


def test_unsupported_reflected_corners_keep_original_values() -> None:
    layer = np.ones((9, 9), dtype=float)

    coordinates, valid = _reflection_coordinates(
        layer.shape, 17.25, (4.0, 4.0))
    assert coordinates.shape == (2, 9, 9)
    assert np.any(~valid)

    result = _run(_uds(layer), 17.25)
    np.testing.assert_array_equal(result.data[0], layer)


def test_apply_abs_generates_fft_magnitude_before_averaging() -> None:
    layer = np.zeros((5, 5), dtype=np.complex128)
    layer[1, 3] = 3.0 + 4.0j

    result = _run(_uds(layer, fft=True), 0.0, apply_abs=True)

    assert result.data.dtype == np.float64
    assert result.data[0, 1, 3] == 2.5
    assert result.data[0, 3, 3] == 2.5
