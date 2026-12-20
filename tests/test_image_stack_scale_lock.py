from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from angstrompro.core.configs.defaults.modules.image_stack_viewer import DEFAULTS
from angstrompro.core.data.uds_data import Axis, UdsDataStru
from angstrompro.gui.modules.image_stack_viewer import ImageStackViewer
from angstrompro.gui.widgets.image_stack_viewer_widget import ImageStackViewerWidget
from angstrompro.utils.qt_compat import QtWidgets


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _stack(name: str, data: np.ndarray) -> UdsDataStru:
    layers, height, width = data.shape
    return UdsDataStru(
        name=name,
        data=np.asarray(data),
        axes=[
            Axis(values=np.arange(layers, dtype=float), label="Layer"),
            Axis(values=np.arange(height, dtype=float), label="Y"),
            Axis(values=np.arange(width, dtype=float), label="X"),
        ],
    )


def _set_layer(panel: ImageStackViewerWidget, layer: int) -> None:
    blocked = panel.ui_sb_image_layers.blockSignals(True)
    panel.ui_sb_image_layers.setValue(layer)
    panel.ui_sb_image_layers.blockSignals(blocked)
    panel.imageLayerChanged()


def _limits(panel: ImageStackViewerWidget) -> tuple[float, float]:
    scale = panel.ui_scale_widget
    return scale.lowerValue(), scale.upperValue()


def test_preferences_expose_exactly_two_panel_scale_locks() -> None:
    scale_section = next(
        section for section in ImageStackViewer.preferences_schema
        if section.title == "Scale"
    )
    lock_items = [item for item in scale_section.items
                  if item.key.startswith("lock.")]

    assert [(item.key, item.label) for item in lock_items] == [
        ("lock.data_scale_fixed_main", "Lock Primary color scale"),
        ("lock.data_scale_fixed_slave", "Lock Reference color scale"),
    ]
    assert DEFAULTS["lock"] == {
        "data_scale_fixed_main": False,
        "data_scale_fixed_slave": False,
    }


def test_module_applies_primary_and_reference_locks_independently() -> None:
    primary = Mock()
    reference = Mock()
    module = SimpleNamespace(
        _panel_main=primary,
        _panel_aux=reference,
        _curve_preview_viewer=None,
    )

    ImageStackViewer._apply_config_to_panels(module, {
        "lock": {
            "data_scale_fixed_main": True,
            "data_scale_fixed_slave": False,
        },
    })

    primary.setScaleWidgetDataScaleFixed.assert_called_once_with(True)
    reference.setScaleWidgetDataScaleFixed.assert_called_once_with(False)


def test_locked_scale_survives_layer_changes_and_unlock_rescales(qapp) -> None:
    data = np.stack((
        np.arange(16, dtype=float).reshape(4, 4),
        np.arange(16, dtype=float).reshape(4, 4) + 100.0,
    ))
    panel = ImageStackViewerWidget()
    try:
        panel.setUdsData(_stack("layers", data))
        initial = _limits(panel)
        panel.setScaleWidgetDataScaleFixed(True)

        _set_layer(panel, 1)
        assert _limits(panel) == pytest.approx(initial)

        panel.setScaleWidgetDataScaleFixed(False)
        assert _limits(panel) != pytest.approx(initial)
    finally:
        panel.close()


def test_locked_panel_initializes_a_fresh_range_for_new_payload(qapp) -> None:
    first = np.arange(16, dtype=float).reshape(1, 4, 4)
    second = first + 1000.0
    panel = ImageStackViewerWidget()
    try:
        panel.setUdsData(_stack("first", first))
        panel.setScaleWidgetDataScaleFixed(True)
        first_limits = _limits(panel)

        panel.setUdsData(_stack("second", second))

        assert _limits(panel) != pytest.approx(first_limits)
        assert panel.ui_scale_widget.data_scale_fixed is True
    finally:
        panel.close()


def test_locked_panel_initializes_a_fresh_range_for_data_type(qapp) -> None:
    real = np.arange(16, dtype=float).reshape(1, 4, 4)
    source = _stack("complex", real + 1j * (real + 100.0))
    panel = ImageStackViewerWidget()
    try:
        panel.setUdsData(source)
        panel.setScaleWidgetDataScaleFixed(True)
        real_limits = _limits(panel)

        panel.ui_cb_image_data_type.setCurrentText("Imag")

        assert _limits(panel) != pytest.approx(real_limits)
        assert panel.ui_scale_widget.data_scale_fixed is True
    finally:
        panel.close()
