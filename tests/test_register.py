from __future__ import annotations

import numpy as np
import pytest

from angstrompro.algorithms.register import _fit_affine
from angstrompro.core.data.annotation_data import PointSetData
from angstrompro.core.data.uds_data import Axis, AxisType, UdsDataStru
from angstrompro.core.processes.registry import ProcessRegistry


def _transform_points(points: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    source_xy1 = np.column_stack(
        (points[:, 1], points[:, 0], np.ones(points.shape[0]))
    )
    target_xy = source_xy1 @ matrix[:2, :].T
    return np.column_stack((target_xy[:, 1], target_xy[:, 0]))


def _uds(
    name: str,
    data: np.ndarray,
    *,
    layer_values: np.ndarray,
    y_values: np.ndarray,
    x_values: np.ndarray,
    source: str,
) -> UdsDataStru:
    return UdsDataStru(
        name=name,
        data=np.asarray(data),
        axes=[
            Axis(
                values=np.asarray(layer_values, dtype=float),
                label="Bias (V)",
                units="V",
                axis_type=AxisType.BIAS,
            ),
            Axis(
                values=np.asarray(y_values, dtype=float),
                label="Y (m)",
                units="m",
                axis_type=AxisType.SPATIAL_Y,
            ),
            Axis(
                values=np.asarray(x_values, dtype=float),
                label="X (m)",
                units="m",
                axis_type=AxisType.SPATIAL_X,
            ),
        ],
        info={"source": source},
    )


def test_register_schema_uses_explicit_source_and_reference_inputs() -> None:
    entry = ProcessRegistry().get("spatial.register_2d")

    assert [spec.name for spec in entry.schema.inputs] == ["source", "reference"]
    assert [spec.label for spec in entry.schema.inputs] == [
        "Source stack (Primary)",
        "Target geometry (Reference)",
    ]
    assert "ratio" not in {parameter.name for parameter in entry.schema.params}
    padding = entry.schema.get_param("pad_method")
    assert padding.default == "constant"
    assert "mean" in padding.choices


def _register_with_padding(data, params, offset=(2.0, 2.0)):
    source = _uds(
        "primary",
        data,
        layer_values=np.arange(len(data)),
        y_values=np.arange(data.shape[1]),
        x_values=np.arange(data.shape[2]),
        source="primary.3ds",
    )
    reference = _uds(
        "reference",
        np.full((1, 7, 8), 500.0),
        layer_values=np.array([0.0]),
        y_values=np.arange(7),
        x_values=np.arange(8),
        source="reference.sxm",
    )
    points = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    return ProcessRegistry().run(
        "spatial.register_2d",
        {"source": source, "reference": reference},
        params,
        {
            "register_points": PointSetData(points),
            "register_reference_points": PointSetData(points + offset),
        },
    )


def test_interest_region_uses_picks_after_switching_primary_to_reference():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from angstrompro.core.data.annotation_data import RegionData
    from angstrompro.core.workspaces.workspace_item import WorkspaceItem
    from angstrompro.gui.modules.image_stack_viewer import ImageStackViewer
    from angstrompro.gui.widgets.image_stack_viewer_widget import ImageStackViewerWidget
    from angstrompro.utils.qt_compat import QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    preview = WorkspaceItem(_register_with_padding(np.ones((1, 3, 4)), {}))
    reference = WorkspaceItem(_uds(
        "reference", np.arange(56.0).reshape(1, 7, 8), layer_values=np.array([0]),
        y_values=np.arange(7), x_values=np.arange(8), source="reference.sxm",
    ))
    panel = ImageStackViewerWidget()
    viewer = SimpleNamespace(
        _panel_main=panel, _check_ndim3=lambda item: item.payload.data.ndim == 3,
        _get_picked_coords=lambda p: ImageStackViewer._get_picked_coords(None, p),
        _refresh_workspace_panel=Mock(), _refresh_slots_panel=Mock(),
        _schedule_curve_preview_update=Mock(), _auto_fft=Mock(),
        notify_workspace_item_changed=Mock(), statusBar=Mock(),
    )
    try:
        ImageStackViewer.on_item_loaded(viewer, preview)
        panel._add_picked_point(5, 4)
        panel._add_picked_point(2, 2)
        ImageStackViewer.on_item_loaded(viewer, reference)
        app.processEvents()
        assert panel.img_picked_points_list == ["5,4", "2,2"]
        ImageStackViewer._set_interest_region_main(viewer)
        assert reference.annotations == {"interest_region": RegionData(2, 2, 4, 5)}
        assert not preview.annotations
        viewer.notify_workspace_item_changed.assert_called_once_with(reference)
    finally:
        panel.close()


def test_mean_padding_uses_one_fractional_value_per_original_layer():
    data = np.array([[[-95, -94], [-92, -93]], [[0, 3], [4, 7]]], dtype=np.int16)
    original = data.copy()
    result = _register_with_padding(data, {"pad_method": "mean"})
    expected = np.empty((2, 7, 8))
    expected[0] = -93.5
    expected[1] = 3.5
    expected[:, 2:4, 2:4] = original
    np.testing.assert_allclose(result.data, expected, atol=1e-12)
    np.testing.assert_array_equal(data, original)
    assert result.proc_history[-1].params["pad_method"] == "mean"


def test_mean_padding_blends_at_subpixel_edges_and_default_stays_zero():
    data = np.array([[[1.0, 2.0], [3.0, 4.0]]])
    mean = _register_with_padding(data, {"pad_method": "mean"}, (2.0, 2.5))
    assert mean.data[0, 2, 2] == pytest.approx((1.0 + 2.5) / 2)
    default = _register_with_padding(data, {})
    explicit = _register_with_padding(data, {"pad_method": "constant"})
    np.testing.assert_array_equal(default.data, explicit.data)
    assert default.data[0, 0, 0] == 0.0


def test_mean_padding_excludes_nonfinite_pixels_and_rejects_empty_layers():
    data = np.array([[[np.nan, 2.0], [4.0, np.inf]]])
    with np.errstate(invalid="ignore"):
        result = _register_with_padding(data, {"pad_method": "mean"})
    assert result.data[0, 0, 0] == pytest.approx(3.0)
    with pytest.raises(ValueError, match="source layer 0.*no finite pixels"):
        _register_with_padding(np.full((1, 2, 2), np.nan), {"pad_method": "mean"})


def test_affine_fit_recovers_rotation_scale_shear_and_offset() -> None:
    source = np.array(
        [[0.0, 0.0], [0.0, 5.0], [4.0, 0.0], [4.0, 5.0], [1.5, 3.0]]
    )
    expected = np.array(
        [[1.25, -0.30, 7.5], [0.45, 0.90, -2.25], [0.0, 0.0, 1.0]]
    )
    target = _transform_points(source, expected)

    actual, diagnostics = _fit_affine(source, target)

    np.testing.assert_allclose(actual, expected, rtol=0.0, atol=1.0e-12)
    assert diagnostics["landmark_count"] == 5
    assert diagnostics["rms_error_pixels"] < 1.0e-12
    assert diagnostics["max_error_pixels"] < 1.0e-12


def test_affine_fit_uses_all_landmarks_for_least_squares() -> None:
    source = np.array(
        [[0.0, 0.0], [0.0, 4.0], [4.0, 0.0], [4.0, 4.0], [1.0, 3.0]]
    )
    expected = np.array(
        [[1.1, -0.2, 2.0], [0.3, 0.95, -1.0], [0.0, 0.0, 1.0]]
    )
    target = _transform_points(source, expected)
    target[-1, 1] += 0.75

    all_pairs_matrix, diagnostics = _fit_affine(source, target)
    first_three_matrix, _ = _fit_affine(source[:3], target[:3])

    assert diagnostics["landmark_count"] == 5
    assert diagnostics["rms_error_pixels"] > 0.0
    assert not np.allclose(all_pairs_matrix, first_three_matrix)


def test_registered_stack_uses_reference_shape_axes_and_pixel_geometry() -> None:
    source_data = np.zeros((2, 5, 5), dtype=np.float64)
    source_data[0, 1, 1] = 4.0
    source_data[1, 2, 2] = 7.0
    source = _uds(
        "primary",
        source_data,
        layer_values=np.array([-0.1, 0.1]),
        y_values=np.arange(5) * 2.0,
        x_values=np.arange(5) * 3.0,
        source="primary.3ds",
    )
    reference = _uds(
        "reference",
        np.zeros((1, 8, 9), dtype=np.float64),
        layer_values=np.array([0.0]),
        y_values=20.0 + np.arange(8) * 0.25,
        x_values=-5.0 + np.arange(9) * 0.5,
        source="reference.sxm",
    )
    source_points = np.array(
        [[0.0, 0.0], [0.0, 3.0], [3.0, 0.0], [3.0, 3.0]]
    )
    target_points = source_points + np.array([1.0, 2.0])

    result = ProcessRegistry().run(
        "spatial.register_2d",
        {"source": source, "reference": reference},
        {},
        {
            "register_points": PointSetData(source_points),
            "register_reference_points": PointSetData(target_points),
        },
    )

    assert result.name == "primary_rg"
    assert result.data.shape == (2, 8, 9)
    assert result.data[0, 2, 3] == pytest.approx(4.0)
    assert result.data[1, 3, 4] == pytest.approx(7.0)
    np.testing.assert_array_equal(result.axes[0].values, source.axes[0].values)
    np.testing.assert_array_equal(result.axes[1].values, reference.axes[1].values)
    np.testing.assert_array_equal(result.axes[2].values, reference.axes[2].values)
    assert result.axes[1] is not reference.axes[1]
    assert result.info["source"] == ["primary.3ds", "reference.sxm"]

    registration = result.info["registration"]
    np.testing.assert_allclose(
        registration["matrix_source_to_reference_pixels"],
        [[1.0, 0.0, 2.0], [0.0, 1.0, 1.0], [0.0, 0.0, 1.0]],
        rtol=0.0,
        atol=1.0e-12,
    )
    assert registration["reference_shape"] == [8, 9]
    assert registration["landmark_count"] == 4
    assert registration["rms_error_pixels"] < 1.0e-12
    assert result.proc_history[-1].input_item_names == ["primary", "reference"]
    assert "ratio" not in result.proc_history[-1].params


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        (
            np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]]),
            np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]]),
            "counts must match",
        ),
        (
            np.array([[0.0, 0.0], [0.0, 1.0]]),
            np.array([[0.0, 0.0], [1.0, 1.0]]),
            "at least 3",
        ),
        (
            np.array([[0.0, 0.0], [1.0, 1.0], [2.0, 2.0]]),
            np.array([[0.0, 0.0], [1.0, 2.0], [2.0, 4.0]]),
            "collinear",
        ),
        (
            np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]]),
            np.array([[0.0, 0.0], [1.0, 1.0], [2.0, 2.0]]),
            "singular",
        ),
    ],
)
def test_affine_fit_rejects_invalid_landmarks(
    source: np.ndarray,
    target: np.ndarray,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _fit_affine(source, target)
