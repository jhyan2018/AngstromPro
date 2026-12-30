# -*- coding: utf-8 -*-
"""
N-fold rotational symmetrisation process for AngstromPro.

Registered processes
--------------------
    spatial.symmetrize
        Average a stack over all N rotations of 360/N degrees, enforcing
        N-fold rotational symmetry.  Typically applied to FFT magnitude maps
        to impose the crystal point-group symmetry.
        Name suffix: _{n_fold}fs  (inserted before _fft if present)

    spatial.mirror_symmetrize_2d
        Average each layer with its reflection about a user-defined mirror
        axis.  Fractional axis angles are supported.  Name suffix: _mirror
        (inserted before _fft if present).
"""

from __future__ import annotations

import copy

import numpy as np

from angstrompro.core.data.uds_data import UdsDataStru, is_fft_uds
from angstrompro.core.processes import (
    InputSpec,
    OutputSpec,
    ParameterSpec,
    ProcessSchema,
    register_process,
)


_ROTATE = None
_MAP_COORDINATES = None


def _rotate(*args, **kwargs):
    global _ROTATE
    if _ROTATE is None:
        from scipy.ndimage import rotate
        _ROTATE = rotate
    return _ROTATE(*args, **kwargs)


def _map_coordinates(*args, **kwargs):
    global _MAP_COORDINATES
    if _MAP_COORDINATES is None:
        from scipy.ndimage import map_coordinates
        _MAP_COORDINATES = map_coordinates
    return _MAP_COORDINATES(*args, **kwargs)


def _symmetrize_layer(layer: np.ndarray, n_fold: int) -> np.ndarray:
    acc = np.zeros_like(layer, dtype=np.float64)
    for i in range(n_fold):
        angle = i * (360.0 / n_fold)
        acc += _rotate(layer, angle=angle, reshape=False,
                       order=3, mode="constant", cval=0.0, prefilter=True)
    return acc / n_fold


def _build_name(src_name: str, n_fold: int) -> str:
    suffix = f"_{n_fold}fs"
    if src_name.endswith("_fft"):
        return src_name[:-4] + suffix + "_fft"
    return src_name + suffix


def _build_mirror_name(src_name: str) -> str:
    suffix = "_mirror"
    if src_name.endswith("_fft"):
        return src_name[:-4] + suffix + "_fft"
    return src_name + suffix


def _zero_axis_index(values: np.ndarray, size: int) -> float | None:
    """Return the fractional index of zero on a finite monotonic axis."""
    values = np.asarray(values, dtype=np.float64)
    if values.ndim != 1 or values.size != size or not np.all(np.isfinite(values)):
        return None

    nearest = int(np.argmin(np.abs(values)))
    scale = max(1.0, float(np.max(np.abs(values))))
    if abs(float(values[nearest])) <= np.finfo(np.float64).eps * scale * 32.0:
        return float(nearest)

    differences = np.diff(values)
    if np.all(differences > 0.0):
        if values[0] <= 0.0 <= values[-1]:
            return float(np.interp(0.0, values, np.arange(size, dtype=float)))
    elif np.all(differences < 0.0):
        if values[-1] <= 0.0 <= values[0]:
            return float(np.interp(
                0.0, values[::-1], np.arange(size, dtype=float)[::-1]))
    return None


def _mirror_center(src: UdsDataStru) -> tuple[float, float]:
    """Return the reflection centre as ``(row, column)`` pixel coordinates."""
    height, width = src.data.shape[-2:]
    if not is_fft_uds(src):
        return (height - 1.0) / 2.0, (width - 1.0) / 2.0

    # fftshift places q=0 at N//2 for even-sized arrays, rather than at the
    # geometric half-pixel centre used by scipy.ndimage.rotate.  Prefer the
    # stored reciprocal axes and fall back to the fftshift convention.
    row_center = None
    column_center = None
    if len(src.axes) >= 3:
        row_center = _zero_axis_index(src.axes[1].values, height)
        column_center = _zero_axis_index(src.axes[2].values, width)
    return (
        float(height // 2) if row_center is None else row_center,
        float(width // 2) if column_center is None else column_center,
    )


def _reflection_coordinates(
    shape: tuple[int, int],
    angle_degrees: float,
    center: tuple[float, float],
) -> tuple[np.ndarray, np.ndarray]:
    """Return reflected input coordinates and their valid-overlap mask.

    The angle is measured counter-clockwise from the displayed horizontal
    (+x) direction.  Array rows increase downwards, so the Cartesian-to-array
    sign conversion is included in the coordinate matrix below.
    """
    if not np.isfinite(angle_degrees):
        raise ValueError("Mirror-axis angle must be finite.")

    height, width = shape
    row_center, column_center = center
    angle = np.deg2rad(float(angle_degrees) % 180.0)
    cos_2a = float(np.cos(2.0 * angle))
    sin_2a = float(np.sin(2.0 * angle))

    rows, columns = np.indices(shape, dtype=np.float64)
    row_offset = rows - row_center
    column_offset = columns - column_center
    reflected_rows = (
        row_center - cos_2a * row_offset - sin_2a * column_offset)
    reflected_columns = (
        column_center - sin_2a * row_offset + cos_2a * column_offset)

    tolerance = 1.0e-9
    valid = (
        (reflected_rows >= -tolerance)
        & (reflected_rows <= height - 1.0 + tolerance)
        & (reflected_columns >= -tolerance)
        & (reflected_columns <= width - 1.0 + tolerance)
    )
    coordinates = np.stack((
        np.clip(reflected_rows, 0.0, height - 1.0),
        np.clip(reflected_columns, 0.0, width - 1.0),
    ))
    return coordinates, valid


def _mirror_symmetrize_layer(
    layer: np.ndarray,
    coordinates: np.ndarray,
    valid: np.ndarray,
    interpolation_order: int,
) -> np.ndarray:
    """Average a layer with its reflection where both samples are available."""
    reflected = _map_coordinates(
        layer,
        coordinates,
        order=interpolation_order,
        mode="nearest",
        prefilter=interpolation_order > 1,
    )
    result = np.array(layer, copy=True)
    result[valid] = 0.5 * (layer[valid] + reflected[valid])
    return result


_OUT_3D = [OutputSpec(type_id="uds", ndim=3, label="Image Stack", description="ndim=3 UDS (layers × rows × cols).")]


@register_process(
    name        = "spatial.symmetrize_2d",
    label       = "N-fold Symmetrize 2D",
    category    = "Fourier & Wavevector",
    schema      = ProcessSchema(
        outputs=_OUT_3D,
        inputs=[
            InputSpec(
                name        = "data",
                type_id     = "uds",
                label       = "3D Stack",
                description = "3-D stack to symmetrise. Each layer is rotated and averaged independently.",
                ndim        = 3,
            ),
        ],
        params=[
            ParameterSpec(
                name        = "n_fold",
                type        = int,
                default     = 6,
                label       = "N-fold",
                description = "Number of rotational symmetry folds (e.g. 6 for hexagonal).",
                min         = 2,
            ),
            ParameterSpec(
                name        = "apply_abs",
                type        = bool,
                default     = True,
                label       = "Apply |·| first",
                description = "Take the absolute value of each layer before symmetrising. "
                              "Required for complex FFT data; optional for real-valued maps.",
            ),
        ],
    ),
    description = (
        "Enforce N-fold rotational symmetry by averaging each layer over all "
        "N rotations of 360/N degrees. Typically used on FFT magnitude maps "
        "to impose crystal point-group symmetry."
    ),
)
def symmetrize(inputs: dict, params: dict, *, annotations=None) -> UdsDataStru:
    src    = inputs["data"]
    n_fold = params["n_fold"]
    do_abs = params["apply_abs"]

    L   = src.data.shape[0]
    out = np.zeros_like(src.data, dtype=np.float64)
    for i in range(L):
        layer  = np.abs(src.data[i]) if do_abs else src.data[i].astype(np.float64)
        out[i] = _symmetrize_layer(layer, n_fold)

    return UdsDataStru(
        name         = _build_name(src.name, n_fold),
        data         = out,
        axes         = [copy.deepcopy(ax) for ax in src.axes],
        info         = dict(src.info),
        proc_history = [copy.deepcopy(r) for r in src.proc_history],
    )


@register_process(
    name="spatial.mirror_symmetrize_2d",
    label="Mirror Symmetrize 2D",
    category="Fourier & Wavevector",
    schema=ProcessSchema(
        outputs=_OUT_3D,
        inputs=[
            InputSpec(
                name="data",
                type_id="uds",
                label="3D Stack",
                description=(
                    "3-D image stack to reflect and average layer by layer."
                ),
                ndim=3,
            ),
        ],
        params=[
            ParameterSpec(
                name="angle_degrees",
                type=float,
                default=0.0,
                label="Mirror-axis angle",
                units="°",
                description=(
                    "Counter-clockwise angle from the displayed horizontal "
                    "(+x) axis. Fractional angles are supported."
                ),
                min=0.0,
                max=180.0,
                step=0.1,
                decimals=4,
            ),
            ParameterSpec(
                name="apply_abs",
                type=bool,
                default=True,
                label="Apply |·| first",
                description=(
                    "Take the absolute value before mirror averaging. Required "
                    "for an FFT magnitude; disable to preserve signed or "
                    "complex input values."
                ),
            ),
            ParameterSpec(
                name="interpolation_order",
                type=int,
                default=1,
                label="Interpolation order",
                description=(
                    "Coordinate interpolation: 0 = nearest, 1 = linear, "
                    "2 = quadratic, 3 = cubic."
                ),
                min=0,
                max=3,
            ),
        ],
    ),
    description=(
        "Average each image layer with its reflection about a mirror axis. "
        "The axis may have a fractional angle. FFT data are reflected about "
        "their q=0 position; unsupported reflected corners retain their "
        "original values instead of being filled with zero."
    ),
)
def mirror_symmetrize(
    inputs: dict,
    params: dict,
    *,
    annotations=None,
) -> UdsDataStru:
    src: UdsDataStru = inputs["data"]
    angle_degrees = float(params["angle_degrees"])
    do_abs = bool(params["apply_abs"])
    interpolation_order = int(params["interpolation_order"])
    if interpolation_order < 0 or interpolation_order > 3:
        raise ValueError("Interpolation order must be between 0 and 3.")

    center = _mirror_center(src)
    coordinates, valid = _reflection_coordinates(
        src.data.shape[-2:], angle_degrees, center)
    output_dtype = (
        np.float64
        if do_abs or not np.iscomplexobj(src.data)
        else np.complex128
    )
    out = np.empty(src.data.shape, dtype=output_dtype)
    for index, source_layer in enumerate(src.data):
        layer = (
            np.asarray(np.abs(source_layer), dtype=np.float64)
            if do_abs
            else np.asarray(source_layer, dtype=output_dtype)
        )
        out[index] = _mirror_symmetrize_layer(
            layer, coordinates, valid, interpolation_order)

    return UdsDataStru(
        name=_build_mirror_name(src.name),
        data=out,
        axes=[copy.deepcopy(axis) for axis in src.axes],
        info=dict(src.info),
        proc_history=[copy.deepcopy(record) for record in src.proc_history],
    )
