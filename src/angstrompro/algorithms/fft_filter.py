# -*- coding: utf-8 -*-
"""
FFT filter processes for AngstromPro.

Both processes operate on a real-space 3-D UdsDataStru and require
filter_points annotations stored on that item (picked on the FFT/aux panel
via Points → "Set Filter Points from Aux").

The FFT is computed internally — callers do not need to pass the FFT item.

Registered processes
--------------------
    spectral.fft_filter_isolate
        Isolate the real-space signal at picked k-points:
        FFT → Gaussian window around each point → IFFT → sum.
        Name suffix: _fi.

    spectral.fft_filter_out
        Remove picked periodicities (notch filter):
        original real-space data minus the isolated signal.
        Name suffix: _fo.

    spectral.fft_annular_filter_2d
        Isolate or notch out a complete Gamma-centred annulus.  The first two
        filter_points define its inner and outer radii.  Name suffix: _afi or
        _afo.

Window types
------------
    GAUSSIAN   exp(-(dx²+dy²) / (2·kSigma²))
"""

from __future__ import annotations

import copy

import numpy as np

from angstrompro.core.data.uds_data import Axis, UdsDataStru
from angstrompro.core.processes import (
    DATA_DOMAIN_REAL_SPACE,
    InputSpec,
    OutputSpec,
    ParameterSpec,
    ProcessSchema,
    register_process,
)
from angstrompro.core.processes.param_schema import AnnotationSpec

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WINDOW_CHOICES = ["GAUSSIAN"]
_ANNULAR_ACTIONS = ["Isolate", "Notch out"]


def _gaussian_window(shape: tuple[int, int], cx: float, cy: float,
                     sigma: float) -> np.ndarray:
    y = np.arange(shape[0])
    x = np.arange(shape[1])
    X, Y = np.meshgrid(x, y)
    return np.exp(-((X - cx) ** 2 + (Y - cy) ** 2) / (2 * sigma ** 2))


def _filter_window(shape, cx, cy, sigma, window_type) -> np.ndarray:
    if window_type == "GAUSSIAN":
        return _gaussian_window(shape, cx, cy, sigma)
    raise ValueError(f"Unknown window type: {window_type!r}")


def _isolate_one_layer(layer_real: np.ndarray, filter_points: np.ndarray,
                       window_type: str, k_sigma: float) -> np.ndarray:
    """
    Isolate signal at picked k-points for a single real-space 2-D layer.

    Sequential approach: each peak is isolated from a working copy of the
    data that already has all previously isolated peaks subtracted.  This
    means peak N sees no residual from peak N-1, so overlapping Gaussian
    windows never cause double-counting — works correctly at any kSigma.

    Parameters
    ----------
    layer_real    : (H, W) real array — one real-space layer.
    filter_points : (N, 2) [col, row] pixel coordinates in the FFT image.
    window_type   : window function name.
    k_sigma       : half-width of the filter window in FFT pixels.

    Returns
    -------
    (H, W) float64 real-space image containing only the picked periodicities.
    """
    H, W = layer_real.shape
    origin_x = (W - W % 2) / 2
    origin_y = (H - H % 2) / 2

    accumulated = np.zeros((H, W), dtype=np.float64)
    working     = layer_real.astype(np.float64, copy=True)

    for pt in filter_points:
        px, py = float(pt[0]), float(pt[1])   # col, row

        layer_fft = np.fft.fftshift(np.fft.fft2(working))
        win = _filter_window((H, W), px, py, k_sigma, window_type)
        contribution = np.fft.ifft2(np.fft.ifftshift(layer_fft * win))

        if px == origin_x and py == origin_y:
            isolated = np.real(contribution)
        else:
            isolated = 2.0 * np.real(contribution)

        accumulated += isolated
        # working copy = original minus everything isolated so far
        working = layer_real - accumulated

    return accumulated


def _get_filter_points(annotations: dict) -> np.ndarray:
    """Extract (N, 2) [col, row] array from the filter_points annotation."""
    ann = annotations.get("filter_points")
    if ann is None or not hasattr(ann, "coords") or len(ann.coords) == 0:
        raise ValueError(
            "No filter points found. Pick points on the FFT in the aux panel "
            "and run Points → 'Set Filter Points from Aux' before running this process."
        )
    coords = np.asarray(ann.coords)   # stored as [row, col]
    return coords[:, ::-1]            # → [col, row]


def _get_annulus_points(annotations: dict) -> np.ndarray:
    """Return the first two filter points in stored ``[row, col]`` order."""
    ann = annotations.get("filter_points")
    if ann is None or not hasattr(ann, "coords"):
        raise ValueError(
            "FFT Annular Filter 2D requires at least two filter points. Pick "
            "the two annulus boundaries on the Reference FFT and run Points "
            "→ 'Set Filter Points from Reference' first."
        )
    coords = np.asarray(ann.coords, dtype=np.float64)
    if coords.ndim != 2 or coords.shape[1:] != (2,) or len(coords) < 2:
        raise ValueError(
            "FFT Annular Filter 2D requires at least two filter points; "
            f"got {len(coords) if coords.ndim else 0}."
        )
    points = coords[:2]
    if not np.all(np.isfinite(points)):
        raise ValueError("The first two filter points must be finite.")
    return points


def _reciprocal_values(axis: Axis, size: int) -> np.ndarray | None:
    """Return shifted reciprocal coordinates for a uniform spatial axis."""
    values = np.asarray(axis.values, dtype=np.float64)
    if values.ndim != 1 or len(values) != size or size < 2:
        return None
    if not np.all(np.isfinite(values)):
        return None
    differences = np.diff(values)
    spacing = float(np.mean(differences))
    if spacing == 0.0 or not np.isfinite(spacing):
        return None
    if not np.allclose(differences, spacing, rtol=1.0e-7, atol=1.0e-12):
        return None
    return np.fft.fftshift(np.fft.fftfreq(size, d=spacing))


def _radial_coordinates(
    source: UdsDataStru,
) -> tuple[np.ndarray, object, float, str, str]:
    """Build the radial FFT metric and a point-to-radius converter.

    Compatible, uniformly sampled row/column axes produce a true radial
    reciprocal-space metric.  Invalid or differently unit-labelled axes fall
    back to FFT-pixel distance.
    """
    height, width = source.data.shape[-2:]
    reciprocal_row = reciprocal_column = None
    same_units = False
    if len(source.axes) >= 3:
        same_units = str(source.axes[1].units) == str(source.axes[2].units)
        if same_units:
            reciprocal_row = _reciprocal_values(source.axes[1], height)
            reciprocal_column = _reciprocal_values(source.axes[2], width)

    if reciprocal_row is not None and reciprocal_column is not None:
        row_grid, column_grid = np.meshgrid(
            reciprocal_row, reciprocal_column, indexing="ij"
        )
        radius = np.hypot(row_grid, column_grid)
        row_indices = np.arange(height, dtype=np.float64)
        column_indices = np.arange(width, dtype=np.float64)

        def point_radius(point: np.ndarray) -> float:
            row, column = map(float, point)
            q_row = float(np.interp(row, row_indices, reciprocal_row))
            q_column = float(np.interp(
                column, column_indices, reciprocal_column))
            return float(np.hypot(q_row, q_column))

        row_step = abs(float(reciprocal_row[1] - reciprocal_row[0]))
        column_step = abs(float(
            reciprocal_column[1] - reciprocal_column[0]))
        metric_per_pixel = float(np.sqrt(row_step * column_step))
        spatial_units = str(source.axes[1].units or "axis-unit")
        return (
            radius,
            point_radius,
            metric_per_pixel,
            f"1/{spatial_units}",
            "reciprocal_axes",
        )

    gamma_row = float(height // 2)
    gamma_column = float(width // 2)
    rows, columns = np.indices((height, width), dtype=np.float64)
    radius = np.hypot(rows - gamma_row, columns - gamma_column)

    def point_radius(point: np.ndarray) -> float:
        row, column = map(float, point)
        return float(np.hypot(row - gamma_row, column - gamma_column))

    return radius, point_radius, 1.0, "FFT pixels", "fft_pixels"


def _raised_cosine_step(
    values: np.ndarray,
    center: float,
    width: float,
) -> np.ndarray:
    """Smoothly rise from zero to one across a finite transition width."""
    lower = center - width / 2.0
    scaled = np.clip((values - lower) / width, 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * scaled)


def _annular_mask(
    source: UdsDataStru,
    points: np.ndarray,
    edge_softness_pixels: float,
) -> tuple[np.ndarray, dict]:
    """Construct a complete Gamma-centred annular mask."""
    height, width = source.data.shape[-2:]
    if np.any(points[:, 0] < 0.0) or np.any(points[:, 0] > height - 1.0):
        raise ValueError("The first two filter points must lie inside the FFT image.")
    if np.any(points[:, 1] < 0.0) or np.any(points[:, 1] > width - 1.0):
        raise ValueError("The first two filter points must lie inside the FFT image.")
    if not np.isfinite(edge_softness_pixels) or edge_softness_pixels < 0.0:
        raise ValueError("Edge softness must be a finite non-negative value.")

    radius, point_radius, metric_per_pixel, units, metric = (
        _radial_coordinates(source)
    )
    inner_radius, outer_radius = sorted(
        point_radius(point) for point in points[:2]
    )
    scale = max(1.0, abs(inner_radius), abs(outer_radius))
    tolerance = np.finfo(np.float64).eps * scale * 64.0
    if outer_radius - inner_radius <= tolerance:
        raise ValueError(
            "The first two filter points define the same Gamma radius; "
            "choose distinct inner and outer annulus boundaries."
        )

    requested_width = float(edge_softness_pixels) * metric_per_pixel
    transition_width = min(requested_width, outer_radius - inner_radius)
    if transition_width <= tolerance:
        mask = (
            (radius >= inner_radius - tolerance)
            & (radius <= outer_radius + tolerance)
        ).astype(np.float64)
    else:
        if inner_radius <= tolerance:
            inner_weight = np.ones_like(radius)
        else:
            inner_weight = _raised_cosine_step(
                radius, inner_radius, transition_width)
        outer_weight = 1.0 - _raised_cosine_step(
            radius, outer_radius, transition_width)
        mask = np.clip(inner_weight * outer_weight, 0.0, 1.0)

    metadata = {
        "inner_radius": float(inner_radius),
        "outer_radius": float(outer_radius),
        "radius_units": units,
        "radius_metric": metric,
        "edge_softness_pixels": float(edge_softness_pixels),
        "effective_edge_softness_pixels": float(
            transition_width / metric_per_pixel
        ),
        "filter_point_count_used": 2,
    }
    return mask, metadata


def _copy_axes(src: UdsDataStru) -> list[Axis]:
    return [copy.deepcopy(ax) for ax in src.axes]


# ---------------------------------------------------------------------------
# Shared schema pieces
# ---------------------------------------------------------------------------

_SHARED_PARAMS = [
    ParameterSpec(
        name        = "window_type",
        type        = str,
        default     = "GAUSSIAN",
        label       = "Window type",
        description = "Shape of the filter window applied around each k-point.",
        choices     = _WINDOW_CHOICES,
    ),
    ParameterSpec(
        name        = "k_sigma",
        type        = float,
        default     = 3.0,
        label       = "k σ (pixels)",
        description = "Half-width of the Gaussian filter window in FFT pixels.",
        min         = 0.5,
        max         = 200.0,
        step        = 0.5,
    ),
]

_FILTER_ANNOTATION = AnnotationSpec(
    name     = "filter_points",
    role     = "filter_points",
    type_id  = "point_set",
    required = True,
)

_OUT_3D = [OutputSpec(type_id="uds", ndim=3, label="Image Stack", description="ndim=3 UDS (layers × rows × cols).")]

_INPUT_SPEC = InputSpec(
    name        = "data",
    type_id     = "uds",
    label       = "Real-space Stack",
    description = "3-D real-space UdsDataStru with filter_points annotation.",
    ndim        = 3,
)

_ANNULAR_INPUT_SPEC = InputSpec(
    name="data",
    type_id="uds",
    label="Real-space Stack",
    description=(
        "3-D real-space UDS carrying at least two filter_points selected "
        "from its Reference FFT."
    ),
    ndim=3,
    data_domain=DATA_DOMAIN_REAL_SPACE,
)

# ---------------------------------------------------------------------------
# spectral.fft_filter_isolate
# ---------------------------------------------------------------------------

@register_process(
    name        = "spectral.fft_filter_isolate_2d",
    label       = "FFT Filter — Isolate 2D",
    category    = "Fourier & Wavevector",
    schema      = ProcessSchema(
        outputs=_OUT_3D,
        inputs      = [_INPUT_SPEC],
        params      = _SHARED_PARAMS,
        annotations = [_FILTER_ANNOTATION],
    ),
    description = "Isolate the real-space signal at picked FFT k-points "
                  "(Gaussian window around each point, IFFT, summed).",
)
def fft_filter_isolate(inputs: dict, params: dict,
                       *, annotations: dict | None = None) -> UdsDataStru:
    src: UdsDataStru = inputs["data"]
    if src.data.ndim != 3:
        raise ValueError(
            f"spectral.fft_filter_isolate_2d requires ndim=3; got {src.data.shape}.")

    filter_points = _get_filter_points(annotations or {})
    window_type   = params["window_type"]
    k_sigma       = float(params["k_sigma"])
    n_layers      = src.data.shape[0]

    out = np.empty_like(src.data, dtype=np.float64)
    for i in range(n_layers):
        out[i] = _isolate_one_layer(src.data[i], filter_points,
                                    window_type, k_sigma)

    return UdsDataStru(
        name         = src.name + "_fi",
        data         = out,
        axes         = _copy_axes(src),
        info         = dict(src.info),
        proc_history = [copy.deepcopy(r) for r in src.proc_history],
    )


# ---------------------------------------------------------------------------
# spectral.fft_filter_out
# ---------------------------------------------------------------------------

@register_process(
    name        = "spectral.fft_filter_out_2d",
    label       = "FFT Filter — Notch Out 2D",
    category    = "Fourier & Wavevector",
    schema      = ProcessSchema(
        outputs=_OUT_3D,
        inputs      = [_INPUT_SPEC],
        params      = _SHARED_PARAMS,
        annotations = [_FILTER_ANNOTATION],
    ),
    description = "Remove picked FFT periodicities from the real-space data "
                  "(original minus isolated signal — notch filter).",
)
def fft_filter_out(inputs: dict, params: dict,
                   *, annotations: dict | None = None) -> UdsDataStru:
    src: UdsDataStru = inputs["data"]
    if src.data.ndim != 3:
        raise ValueError(
            f"spectral.fft_filter_out_2d requires ndim=3; got {src.data.shape}.")

    filter_points = _get_filter_points(annotations or {})
    window_type   = params["window_type"]
    k_sigma       = float(params["k_sigma"])
    n_layers      = src.data.shape[0]

    isolated = np.empty_like(src.data, dtype=np.float64)
    for i in range(n_layers):
        isolated[i] = _isolate_one_layer(src.data[i], filter_points,
                                         window_type, k_sigma)

    return UdsDataStru(
        name         = src.name + "_fo",
        data         = src.data - isolated,
        axes         = _copy_axes(src),
        info         = dict(src.info),
        proc_history = [copy.deepcopy(r) for r in src.proc_history],
    )


# ---------------------------------------------------------------------------
# spectral.fft_annular_filter_2d
# ---------------------------------------------------------------------------

@register_process(
    name="spectral.fft_annular_filter_2d",
    label="FFT Annular Filter 2D",
    category="Fourier & Wavevector",
    schema=ProcessSchema(
        outputs=_OUT_3D,
        inputs=[_ANNULAR_INPUT_SPEC],
        params=[
            ParameterSpec(
                name="action",
                type=str,
                default="Isolate",
                label="Action",
                description=(
                    "Keep the selected annulus or remove it from the FFT."
                ),
                choices=_ANNULAR_ACTIONS,
            ),
            ParameterSpec(
                name="edge_softness",
                type=float,
                default=1.0,
                label="Edge softness",
                units="FFT pixels",
                description=(
                    "Full width of the raised-cosine transition at each "
                    "annulus boundary. Use zero for hard edges."
                ),
                min=0.0,
                max=50.0,
                step=0.25,
                decimals=3,
            ),
        ],
        annotations=[_FILTER_ANNOTATION],
    ),
    description=(
        "Isolate or notch out a complete Gamma-centred FFT annulus. The first "
        "two filter points selected on the Reference FFT define the inner and "
        "outer radii; additional filter points are ignored."
    ),
)
def fft_annular_filter_2d(
    inputs: dict,
    params: dict,
    *,
    annotations: dict | None = None,
) -> UdsDataStru:
    source: UdsDataStru = inputs["data"]
    if source.data.ndim != 3:
        raise ValueError(
            "spectral.fft_annular_filter_2d requires ndim=3; "
            f"got {source.data.shape}."
        )

    action = str(params["action"])
    if action not in _ANNULAR_ACTIONS:
        raise ValueError(f"Unknown annular-filter action: {action!r}.")
    points = _get_annulus_points(annotations or {})
    mask, filter_metadata = _annular_mask(
        source,
        points,
        float(params["edge_softness"]),
    )
    multiplier = mask if action == "Isolate" else 1.0 - mask

    output_dtype = (
        np.complex128 if np.iscomplexobj(source.data) else np.float64
    )
    output = np.empty(source.data.shape, dtype=output_dtype)
    for layer_index, layer in enumerate(source.data):
        shifted_fft = np.fft.fftshift(np.fft.fft2(layer))
        transformed = np.fft.ifft2(
            np.fft.ifftshift(shifted_fft * multiplier)
        )
        output[layer_index] = (
            transformed if np.iscomplexobj(source.data)
            else np.real(transformed)
        )

    info = copy.deepcopy(source.info)
    info["fft_annular_filter"] = {
        "action": action,
        **filter_metadata,
    }
    suffix = "_afi" if action == "Isolate" else "_afo"
    return UdsDataStru(
        name=source.name + suffix,
        data=output,
        axes=_copy_axes(source),
        info=info,
        proc_history=[copy.deepcopy(record) for record in source.proc_history],
    )
