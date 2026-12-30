# -*- coding: utf-8 -*-
"""Affine image registration on a reference grid."""

from __future__ import annotations

import copy

import numpy as np

from angstrompro.core.data.uds_data import UdsDataStru
from angstrompro.core.processes import (
    InputSpec,
    OutputSpec,
    ParameterSpec,
    ProcessSchema,
    register_process,
)
from angstrompro.core.processes.param_schema import AnnotationSpec

from .pixel_interpolation import PixelInterpolation


def _fit_affine(
    source_points: np.ndarray,
    target_points: np.ndarray,
) -> tuple[np.ndarray, dict[str, object]]:
    """Fit a source-pixel to target-pixel affine transform.

    Point coordinates use AngstromPro's ``[row, column]`` convention. Three
    pairs determine the affine transform exactly; additional pairs are all
    included in a least-squares fit.
    """
    source = np.asarray(source_points, dtype=np.float64)
    target = np.asarray(target_points, dtype=np.float64)

    if source.ndim != 2 or source.shape[1:] != (2,):
        raise ValueError(
            "spatial.register_2d: 'register_points' must have shape (N, 2)."
        )
    if target.ndim != 2 or target.shape[1:] != (2,):
        raise ValueError(
            "spatial.register_2d: 'register_reference_points' must have "
            "shape (N, 2)."
        )
    if source.shape[0] != target.shape[0]:
        raise ValueError(
            "spatial.register_2d: source and reference landmark counts must "
            f"match; got {source.shape[0]} and {target.shape[0]}."
        )
    if source.shape[0] < 3:
        raise ValueError(
            "spatial.register_2d: at least 3 corresponding landmark pairs "
            f"are required; got {source.shape[0]}."
        )
    if not np.all(np.isfinite(source)) or not np.all(np.isfinite(target)):
        raise ValueError(
            "spatial.register_2d: all landmark coordinates must be finite."
        )

    # Affine calculations use x=column, y=row coordinates.
    source_design = np.column_stack(
        (source[:, 1], source[:, 0], np.ones(source.shape[0]))
    )
    if np.linalg.matrix_rank(source_design) < 3:
        raise ValueError(
            "spatial.register_2d: source landmarks are collinear or otherwise "
            "degenerate; choose points spread over the image."
        )

    target_x = target[:, 1]
    target_y = target[:, 0]
    coefficients_x = np.linalg.lstsq(source_design, target_x, rcond=None)[0]
    coefficients_y = np.linalg.lstsq(source_design, target_y, rcond=None)[0]
    matrix = np.array(
        [
            coefficients_x,
            coefficients_y,
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )

    linear = matrix[:2, :2]
    if np.linalg.matrix_rank(linear) < 2:
        raise ValueError(
            "spatial.register_2d: fitted affine transform is singular; "
            "the reference landmarks do not define a two-dimensional target."
        )

    predicted_xy = source_design @ matrix[:2, :].T
    target_xy = np.column_stack((target_x, target_y))
    residuals = np.linalg.norm(predicted_xy - target_xy, axis=1)
    principal_scales = np.linalg.svd(linear, compute_uv=False)
    diagnostics: dict[str, object] = {
        "landmark_count": int(source.shape[0]),
        "rms_error_pixels": float(np.sqrt(np.mean(residuals ** 2))),
        "max_error_pixels": float(np.max(residuals)),
        "principal_pixel_scales": [float(value) for value in principal_scales],
        "area_equivalent_pixel_scale": float(
            np.sqrt(abs(np.linalg.det(linear)))
        ),
    }
    return matrix, diagnostics


def fit_registration_matrix(
    source_points: np.ndarray,
    target_points: np.ndarray,
) -> np.ndarray:
    """Return Register 2D's source-to-reference pixel matrix for [row, col] pairs."""
    matrix, _ = _fit_affine(source_points, target_points)
    return matrix


def _warp_to_reference_grid(
    data3d: np.ndarray,
    matrix: np.ndarray,
    reference_shape: tuple[int, int],
    interpolate_method: str,
    pad_method: str,
) -> np.ndarray:
    """Inverse-map every source layer onto the requested reference grid."""
    source_data = np.asarray(data3d)
    if source_data.ndim != 3:
        raise ValueError(
            "spatial.register_2d: source data must be a 3-D image stack."
        )
    reference_height, reference_width = map(int, reference_shape)
    if reference_height < 1 or reference_width < 1:
        raise ValueError(
            "spatial.register_2d: reference spatial dimensions must be non-empty."
        )

    target_y, target_x = np.indices(
        (reference_height, reference_width), dtype=np.float64
    )
    inverse = np.linalg.inv(np.asarray(matrix, dtype=np.float64))
    source_x = (
        inverse[0, 0] * target_x
        + inverse[0, 1] * target_y
        + inverse[0, 2]
    )
    source_y = (
        inverse[1, 0] * target_x
        + inverse[1, 1] * target_y
        + inverse[1, 2]
    )

    output_dtype = np.result_type(source_data.dtype, np.float64)
    output = np.empty(
        (source_data.shape[0], reference_height, reference_width),
        dtype=output_dtype,
    )
    # NumPy's "mean" padding uses separate row and column statistics.
    # Register 2D fills every border with one value per original layer.
    mode = "constant" if pad_method == "mean" else pad_method
    for layer_index, layer in enumerate(source_data):
        fill = 0.0
        if pad_method == "mean":
            layer = layer.astype(output_dtype, copy=False)
            finite = np.isfinite(layer)
            if not finite.any():
                raise ValueError(
                    "Register 2D cannot compute mean padding for source layer "
                    f"{layer_index} because it has no finite pixels."
                )
            fill = np.mean(layer, where=finite)
        output[layer_index] = PixelInterpolation(
            layer,
            source_x,
            source_y,
            interpolate_method,
            mode,
            constant_value=fill,
        ).dataMapping()
    return output


_OUT_3D = [
    OutputSpec(
        type_id="uds",
        ndim=3,
        label="Registered Image Stack",
        description="Primary layers sampled on the Reference spatial grid.",
    )
]


@register_process(
    name="spatial.register_2d",
    label="Register 2D",
    category="Lattice & Registration",
    schema=ProcessSchema(
        outputs=_OUT_3D,
        inputs=[
            InputSpec(
                name="source",
                type_id="uds",
                label="Source stack (Primary)",
                description=(
                    "3-D stack to transform. It must carry the "
                    "'register_points' and 'register_reference_points' "
                    "annotations."
                ),
                ndim=3,
            ),
            InputSpec(
                name="reference",
                type_id="uds",
                label="Target geometry (Reference)",
                description=(
                    "3-D reference dataset whose row/column shape and spatial "
                    "axes define the output geometry."
                ),
                ndim=3,
            ),
        ],
        params=[
            ParameterSpec(
                name="interpolate_method",
                type=str,
                default="bilinear",
                label="Interpolation",
                description="Pixel interpolation method used during the affine remap.",
                choices=["bilinear"],
            ),
            ParameterSpec(
                name="pad_method",
                type=str,
                default="constant",
                label="Padding",
                description=(
                    "Use constant for zero padding or mean for the average of "
                    "all finite pixels in each original Primary layer."
                ),
                choices=["constant", "mean", "reflect", "edge", "wrap", "symmetric"],
            ),
        ],
        annotations=[
            AnnotationSpec(
                name="register_points",
                role="register_points",
                type_id="point_set",
                required=True,
            ),
            AnnotationSpec(
                name="register_reference_points",
                role="register_reference_points",
                type_id="point_set",
                required=True,
            ),
        ],
    ),
    description=(
        "Fit an affine transform from three or more corresponding landmark "
        "pairs, using all pairs in a least-squares fit, then sample every "
        "Primary layer on the Reference spatial grid."
    ),
)
def register(inputs: dict, params: dict, *, annotations=None) -> UdsDataStru:
    source = inputs["source"]
    reference = inputs["reference"]
    resolved_annotations = annotations or {}

    source_annotation = resolved_annotations.get("register_points")
    target_annotation = resolved_annotations.get("register_reference_points")
    if source_annotation is None or not hasattr(source_annotation, "coords"):
        raise ValueError(
            "spatial.register_2d: 'register_points' annotation is missing or invalid."
        )
    if target_annotation is None or not hasattr(target_annotation, "coords"):
        raise ValueError(
            "spatial.register_2d: 'register_reference_points' annotation is "
            "missing or invalid."
        )

    if np.asarray(source.data).ndim != 3:
        raise ValueError("spatial.register_2d: source data must be 3-D.")
    if np.asarray(reference.data).ndim != 3:
        raise ValueError("spatial.register_2d: reference data must be 3-D.")
    if len(source.axes) < 3 or len(source.axes[0].values) != source.data.shape[0]:
        raise ValueError(
            "spatial.register_2d: source layer axis does not match its data."
        )
    if (
        len(reference.axes) < 3
        or len(reference.axes[1].values) != reference.data.shape[1]
        or len(reference.axes[2].values) != reference.data.shape[2]
    ):
        raise ValueError(
            "spatial.register_2d: reference spatial axes do not match its data."
        )

    matrix, diagnostics = _fit_affine(
        source_annotation.coords,
        target_annotation.coords,
    )
    reference_shape = tuple(int(value) for value in reference.data.shape[-2:])
    output_data = _warp_to_reference_grid(
        source.data,
        matrix,
        reference_shape,
        params["interpolate_method"],
        params["pad_method"],
    )

    info = copy.deepcopy(source.info)
    info["registration"] = {
        "model": "affine",
        "source_name": str(source.name),
        "reference_name": str(reference.name),
        "matrix_source_to_reference_pixels": matrix.tolist(),
        "reference_shape": list(reference_shape),
        **diagnostics,
    }
    return UdsDataStru(
        name=source.name + "_rg",
        data=output_data,
        axes=[
            copy.deepcopy(source.axes[0]),
            copy.deepcopy(reference.axes[1]),
            copy.deepcopy(reference.axes[2]),
        ],
        info=info,
        proc_history=[copy.deepcopy(record) for record in source.proc_history],
    )
