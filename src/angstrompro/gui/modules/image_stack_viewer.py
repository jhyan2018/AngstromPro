# -*- coding: utf-8 -*-
"""
Created on Sun Jun 29 2026

@author: jiahaoYan

ImageStackViewer — module for visualizing and processing ndim=3 UDS data
as a stack of 2D images. The right-hand area keeps a Reference image and an
ephemeral Curve Preview in persistent tabs.

Each panel is an ImageStackViewerWidget which provides:
  - matplotlib canvas with pan / zoom / pick-points interactions
  - ScaleWidget (range slider + sigma auto-scale)
  - Layer spinbox + axis value readout
  - Data-type selector (Abs / Angle / Real / Imag)
  - Colormap selector + real-time ColorMapEditorWidget

Sync options (View menu):
  - Sync Layer      : Reference follows Primary layer
  - Sync Colormap   : not wired here — use individual panel controls

on_item_loaded strategy:
  - Double-click workspace item → loads into Primary, stages [item]
  - "Load selected → Reference" button → loads into Reference, stages [primary, reference]
  - Curve Preview → live point spectra, line cuts, or circle cuts; export on request
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from angstrompro.core.modules.a_gui_module import AGuiModule
from angstrompro.core.modules.a_module_manager import register_module
from angstrompro.core.workspaces.workspace_item import WorkspaceItem
from angstrompro.core.data.uds_data import is_fft_uds, fft_source_name
from angstrompro.utils.qt_compat import QtCore, QtGui, QtWidgets, Action
from angstrompro.gui.widgets.preferences import PrefSection, PrefItem
import angstrompro.gui.widgets.preferences.widgets  # registers custom widget types

if TYPE_CHECKING:
    from angstrompro.app.context import AppContext

log = logging.getLogger(__name__)

_CURVE_PREVIEW_DATASET = "Live preview"


def _compute_curve_preview(
    source,
    preview_kind: str,
    points: list[tuple[float, float]],
    orientation: str,
    method: str,
    interpolation_order: int,
    line_width: int,
    num_points: int,
    display_data=None,
    cancel_token=None,
):
    """Build one ephemeral preview UDS away from the GUI thread."""
    import copy

    from angstrompro.algorithms.line_circle_cut import (
        build_circle_cut_uds,
        build_line_cut_uds,
        build_point_spectra_uds,
    )

    if cancel_token is not None and cancel_token.is_cancelled():
        return None
    preview_source = source
    if display_data is not None:
        # Preserve axes and metadata while sampling exactly the real-valued
        # representation selected in the Primary panel (Abs/Angle/Real/Imag).
        preview_source = copy.copy(source)
        preview_source.data = display_data
    if preview_kind == "points":
        uds = build_point_spectra_uds(
            preview_source, points, name=_CURVE_PREVIEW_DATASET)
        summary = (
            "1 point spectrum" if len(points) == 1
            else f"{len(points)} point spectra"
        )
    elif preview_kind == "line":
        uds = build_line_cut_uds(
            preview_source,
            points[0],
            points[1],
            orientation=orientation,
            method=method,
            interpolation_order=interpolation_order,
            line_width=line_width,
            num_points=num_points,
            name=_CURVE_PREVIEW_DATASET,
            copy_process_history=False,
        )
        summary = f"Line preview: {uds.data.shape[0]} × {uds.data.shape[1]}"
    elif preview_kind == "circle":
        uds = build_circle_cut_uds(
            preview_source,
            points[0],
            points[1],
            orientation=orientation,
            interpolation_order=interpolation_order,
            line_width=line_width,
            num_points=num_points,
            name=_CURVE_PREVIEW_DATASET,
            copy_process_history=False,
        )
        summary = f"Circle preview: {uds.data.shape[0]} × {uds.data.shape[1]}"
    else:
        raise ValueError(f"Unknown curve preview type: {preview_kind!r}")
    if cancel_token is not None and cancel_token.is_cancelled():
        return None
    return uds, summary


class _VideoExportProgressDialog(QtWidgets.QDialog):
    """
    Progress dialog for video export that stays open after completion,
    showing a summary before the user dismisses it.
    """

    def __init__(self, n_frames: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Video")
        self.setModal(True)
        self.setMinimumWidth(420)
        self.cancelled = False
        self._n = n_frames
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        self._label = QtWidgets.QLabel("Preparing…")
        layout.addWidget(self._label)

        self._bar = QtWidgets.QProgressBar()
        self._bar.setRange(0, self._n)
        self._bar.setValue(0)
        layout.addWidget(self._bar)

        # Summary (hidden until done)
        self._summary = QtWidgets.QPlainTextEdit()
        self._summary.setReadOnly(True)
        self._summary.setVisible(False)
        self._summary.setFixedHeight(130)
        layout.addWidget(self._summary)

        # Buttons
        self._btn_box = QtWidgets.QDialogButtonBox()
        self._cancel_btn = self._btn_box.addButton(
            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self._cancel_btn.clicked.connect(self._on_cancel)
        self._ok_btn = self._btn_box.addButton(
            QtWidgets.QDialogButtonBox.StandardButton.Ok)
        self._ok_btn.setVisible(False)
        self._ok_btn.clicked.connect(self.accept)
        layout.addWidget(self._btn_box)

    def set_progress(self, value: int, label: str) -> None:
        self._bar.setValue(value)
        self._label.setText(label)

    def finish(self, *, success: bool, summary: str, path: str) -> None:
        self._bar.setValue(self._n)
        if success:
            self._label.setText(f"Done — saved to:\n{path}")
            self._summary.setPlainText(summary)
            self._summary.setVisible(True)
        else:
            self._label.setText("Export failed.")
            self._summary.setPlainText(
                f"Error:\n{summary}\n\n"
                "For MP4/AVI: pip install imageio[ffmpeg]\n"
                "For GIF:     pip install pillow")
            self._summary.setVisible(True)
        self._cancel_btn.setVisible(False)
        self._ok_btn.setVisible(True)
        self.adjustSize()

    def _on_cancel(self) -> None:
        self.cancelled = True
        self._cancel_btn.setEnabled(False)
        self._label.setText("Cancelling…")


@register_module
class ImageStackViewer(AGuiModule):
    module_id     = "image_stack_viewer"
    display_name  = "Image Stack Viewer"
    category      = "Basic"
    accepted_types = ['uds']
    accepted_ndim = 3

    staged_labels     = ["P", "R"]
    clearable_slots   = set()       # Reference is managed by the module, not user-clearable

    preferences_schema = [
        PrefSection("Color map", "palette", [
            PrefItem("colormap.cmap_palette_list", "", "colormap_picker", full_width=True),
        ]),
        PrefSection("Sync", "arrows-exchange", [
            PrefItem("sync.layer",            "Sync layer",       "checkbox", "Reference follows Primary layer"),
            PrefItem("sync.picked_points",    "Sync pick points", "checkbox", "Mirror pick-point coordinates"),
            PrefItem("sync.real_time_cursor", "Sync cursor",      "checkbox", "Show cursor position on both panels"),
            PrefItem("sync.canvas_view_zoom", "Sync FOV zoom",    "checkbox", "Pan and zoom together"),
        ]),
        PrefSection("Scale", "adjustments-horizontal", [
            PrefItem("factor.sigma",                    "Sigma",              "number", "σ window for histogram auto-scale"),
            PrefItem("factor.fft_auto_scale_factor",    "FFT auto scale",     "number", "Upper fraction of FFT max kept",  kwargs={"min": 0.001, "max": 1.0}),
            PrefItem("factor.slider_scale_zoom_factor", "Slider zoom factor", "number", "Step size for zoom in/out buttons", kwargs={"min": 0.001, "max": 0.999}),
            PrefItem("factor.canvas_wheel_zoom_sensitivity", "Wheel zoom sensitivity", "number",
                     "Canvas mouse-wheel and trackpad zoom multiplier",
                     kwargs={"min": 0.1, "max": 3.0}),
            PrefItem("lock.data_scale_fixed_main", "Lock Primary color scale", "checkbox",
                     "Keep both Primary color limits unchanged when switching layers"),
            PrefItem("lock.data_scale_fixed_slave", "Lock Reference color scale", "checkbox",
                     "Keep both Reference color limits unchanged when switching layers"),
        ]),
        PrefSection("Canvas", "layout-kanban", [
            PrefItem("canvas.max_canvas_size", "Maximum canvas size", "integer",
                     "Largest square canvas side in pixels",
                     kwargs={"min": 160, "max": 4096}),
            PrefItem("canvas.bias_text",       "Show bias value", "checkbox", "Overlay bias setpoint text on image"),
            PrefItem("canvas.bias_text_color", "Bias text color", "dropdown", "Color of the bias annotation",
                     kwargs={"choices": ["Red", "Green", "Blue", "Yellow", "Black", "White"]}),
        ]),
        PrefSection("Curve preview", "chart-line", [
            PrefItem(
                "curve_preview.default_template",
                "Default scene template",
                "template_picker",
                "Template created in Curve Stack Viewer and loaded once by "
                "this Image Stack Viewer instance. Choose '(none)' for "
                "default plotting behavior.",
            ),
        ]),
    ]

    def __init__(self, context: "AppContext", parent=None) -> None:
        self._curve_preview_template_name: str | None = None
        self._curve_preview_generation = 0
        self._curve_preview_uds = None
        self._curve_preview_dirty = True
        super().__init__(context, parent)
        self._main_item: WorkspaceItem | None = None
        self._aux_item:  WorkspaceItem | None = None
        self.resize(1200, 650)
        self.setWindowTitle(f"Image Stack Viewer — {self.instance_id}")

    # ------------------------------------------------------------------
    # AGuiModule contract
    # ------------------------------------------------------------------

    def _apply_config_to_panels(self, cfg: dict) -> None:
        panels = [p for p in (
            getattr(self, "_panel_main", None),
            getattr(self, "_panel_aux", None),
        ) if p is not None]

        # colormap
        cmap_list = cfg.get("colormap", {}).get("cmap_palette_list", ["gray"])
        for p in panels:
            p.setup_palette(cmap_list)

        # sync
        sync = cfg.get("sync", {})
        for p in panels:
            p.setSyncRtPoint(sync.get("real_time_cursor", False))

        # Apply locks before the scale factors.  This preserves a manually
        # selected current range when the user enables locking in Preferences.
        lock = cfg.get("lock", {})
        panel_main = getattr(self, "_panel_main", None)
        if panel_main is not None:
            panel_main.setScaleWidgetDataScaleFixed(
                lock.get("data_scale_fixed_main", False))
        panel_aux = getattr(self, "_panel_aux", None)
        if panel_aux is not None:
            panel_aux.setScaleWidgetDataScaleFixed(
                lock.get("data_scale_fixed_slave", False))

        # factor (scale widget)
        factor = cfg.get("factor", {})
        for p in panels:
            p.setScaleWidgetSigmaDefault(factor.get("sigma", 5))
            p.setScaleWidgetFFTAutoScaleFactor(factor.get("fft_auto_scale_factor", 0.5))
            p.setScaleWidgetZoomFactor(factor.get("slider_scale_zoom_factor", 0.6))
            p.setCanvasWheelZoomSensitivity(
                factor.get("canvas_wheel_zoom_sensitivity", 1.0))

        # canvas
        canvas = cfg.get("canvas", {})
        for p in panels:
            p.setCanvasMaximumSize(canvas.get("max_canvas_size", 600))
            p.setBiasTextColor(canvas.get("bias_text_color", "Red"))
            p.setBiasTextShown(canvas.get("bias_text", False))

        preview = getattr(self, "_curve_preview_viewer", None)
        if preview is not None:
            preview.set_cmap_palette(cmap_list)
            self._apply_curve_preview_template(cfg)

    def build_ui(self) -> None:
        from angstrompro.gui.widgets.image_stack_viewer_widget import ImageStackViewerWidget
        from angstrompro.gui.widgets.curve_stack import CurveStackViewerWidget
        from angstrompro.gui.widgets.curve_stack.runtime_scene import RuntimeScene
        from angstrompro.gui.appearance.colormap_catalog import register_all
        register_all()

        self._panel_main = ImageStackViewerWidget()
        self._panel_main.ui_lb_widget_name.setText("<b>— PRIMARY —</b>")
        self._panel_main.sendMsgSignal.connect(self._on_msg_from_main)

        self._panel_aux = ImageStackViewerWidget()
        self._panel_aux.ui_lb_widget_name.setText("<b>— REFERENCE —</b>")
        self._panel_aux.sendMsgSignal.connect(self._on_msg_from_aux)

        self._restore_clean_label_state()
        self._panel_main.ui_pb_img_clean_mode.toggled.connect(
            self._save_clean_label_state)
        self._panel_aux.ui_pb_img_clean_mode.toggled.connect(
            self._save_clean_label_state)

        self._curve_preview_scene = RuntimeScene()
        self._curve_preview_viewer = CurveStackViewerWidget(
            config={}, allow_extract=False)
        self._curve_preview_viewer.set_runtime_scene(
            self._curve_preview_scene)
        self._curve_preview_page = self._build_curve_preview_page()

        self._reference_tabs = QtWidgets.QTabWidget()
        self._reference_tabs.addTab(self._panel_aux, "Reference Image")
        self._reference_tabs.addTab(
            self._curve_preview_page, "Curve Preview")
        self._reference_tabs.currentChanged.connect(
            self._on_reference_mode_changed)

        self._curve_preview_timer = QtCore.QTimer(self)
        self._curve_preview_timer.setSingleShot(True)
        self._curve_preview_timer.setInterval(120)
        self._curve_preview_timer.timeout.connect(
            self._start_curve_preview_update)

        self._apply_config_to_panels(self._config)

        self._splitter = QtWidgets.QSplitter(
            QtCore.Qt.Orientation.Horizontal
            if hasattr(QtCore.Qt.Orientation, "Horizontal")
            else QtCore.Qt.Horizontal
        )
        self._splitter.addWidget(self._panel_main)
        self._splitter.addWidget(self._reference_tabs)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setSizes([600, 600])

        central = QtWidgets.QWidget()
        vlay = QtWidgets.QVBoxLayout(central)
        vlay.setContentsMargins(4, 4, 4, 4)
        vlay.addWidget(self._splitter, stretch=1)
        self.setCentralWidget(central)

        self._add_sync_actions()
        self._build_annotate_menu()

    def _build_curve_preview_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        controls = QtWidgets.QWidget()
        controls_layout = QtWidgets.QVBoxLayout(controls)
        controls_layout.setContentsMargins(6, 6, 6, 4)
        controls_layout.setSpacing(4)

        top_row = QtWidgets.QHBoxLayout()
        top_row.addWidget(QtWidgets.QLabel("Preview:"))
        self._curve_preview_kind = QtWidgets.QComboBox()
        self._curve_preview_kind.addItem("Point spectra", "points")
        self._curve_preview_kind.addItem("Line cut", "line")
        self._curve_preview_kind.addItem("Circle cut", "circle")
        top_row.addWidget(self._curve_preview_kind)
        self._curve_preview_status = QtWidgets.QLabel(
            "Pick one or more points in Primary.")
        self._curve_preview_status.setWordWrap(True)
        top_row.addWidget(self._curve_preview_status, 1)
        self._curve_preview_export = QtWidgets.QPushButton("Export to workspace")
        self._curve_preview_export.setToolTip(
            "Save the checked curves as one UDS curve stack in this viewer’s "
            "private workspace, without plot offsets or styling.")
        self._curve_preview_export.setEnabled(False)
        self._curve_preview_export.clicked.connect(self._export_curve_preview)
        self._curve_preview_viewer.curve_visibility_changed.connect(
            self._update_curve_preview_export)
        top_row.addWidget(self._curve_preview_export)
        controls_layout.addLayout(top_row)

        self._curve_line_controls = QtWidgets.QWidget()
        line_grid = QtWidgets.QGridLayout(self._curve_line_controls)
        line_grid.setContentsMargins(0, 0, 0, 0)
        line_grid.setHorizontalSpacing(4)
        line_grid.setVerticalSpacing(3)

        line_grid.addWidget(QtWidgets.QLabel("X axis:"), 0, 0)
        self._curve_preview_orientation = QtWidgets.QComboBox()
        self._curve_preview_orientation.addItem(
            "Distance", "layer_vs_distance")
        self._curve_preview_orientation.addItem(
            "Layer / energy", "distance_vs_layer")
        line_grid.addWidget(self._curve_preview_orientation, 0, 1)

        line_grid.addWidget(QtWidgets.QLabel("Sampling:"), 0, 2)
        self._curve_preview_method = QtWidgets.QComboBox()
        self._curve_preview_method.addItem("Interpolated", "interpolated")
        self._curve_preview_method.addItem("Bresenham", "bresenham")
        line_grid.addWidget(self._curve_preview_method, 0, 3)

        line_grid.addWidget(QtWidgets.QLabel("Order:"), 1, 0)
        self._curve_preview_order = QtWidgets.QSpinBox()
        self._curve_preview_order.setRange(0, 3)
        self._curve_preview_order.setValue(1)
        self._curve_preview_order.setToolTip(
            "Interpolation order; ignored for Bresenham sampling")
        line_grid.addWidget(self._curve_preview_order, 1, 1)

        line_grid.addWidget(QtWidgets.QLabel("Width:"), 1, 2)
        self._curve_preview_width = QtWidgets.QSpinBox()
        self._curve_preview_width.setRange(1, 999)
        self._curve_preview_width.setValue(1)
        self._curve_preview_width.setSuffix(" px")
        line_grid.addWidget(self._curve_preview_width, 1, 3)

        line_grid.addWidget(QtWidgets.QLabel("Samples:"), 2, 0)
        self._curve_preview_samples = QtWidgets.QSpinBox()
        self._curve_preview_samples.setRange(0, 1000000)
        self._curve_preview_samples.setValue(0)
        self._curve_preview_samples.setSpecialValueText("Auto")
        line_grid.addWidget(self._curve_preview_samples, 2, 1)
        line_grid.setColumnStretch(4, 1)
        controls_layout.addWidget(self._curve_line_controls)
        self._curve_line_controls.setVisible(False)

        self._curve_circle_controls = QtWidgets.QWidget()
        circle_grid = QtWidgets.QGridLayout(self._curve_circle_controls)
        circle_grid.setContentsMargins(0, 0, 0, 0)
        circle_grid.setHorizontalSpacing(4)
        circle_grid.setVerticalSpacing(3)

        circle_grid.addWidget(QtWidgets.QLabel("X axis:"), 0, 0)
        self._curve_circle_orientation = QtWidgets.QComboBox()
        self._curve_circle_orientation.addItem("Angle", "layer_vs_theta")
        self._curve_circle_orientation.addItem(
            "Layer / energy", "theta_vs_layer")
        circle_grid.addWidget(self._curve_circle_orientation, 0, 1)

        circle_grid.addWidget(QtWidgets.QLabel("Order:"), 0, 2)
        self._curve_circle_order = QtWidgets.QSpinBox()
        self._curve_circle_order.setRange(0, 3)
        self._curve_circle_order.setValue(1)
        self._curve_circle_order.setToolTip(
            "Interpolation order: 0=nearest, 1=bilinear, 3=bicubic")
        circle_grid.addWidget(self._curve_circle_order, 0, 3)

        circle_grid.addWidget(QtWidgets.QLabel("Radial width:"), 1, 0)
        self._curve_circle_width = QtWidgets.QSpinBox()
        self._curve_circle_width.setRange(1, 999)
        self._curve_circle_width.setValue(1)
        self._curve_circle_width.setSuffix(" px")
        circle_grid.addWidget(self._curve_circle_width, 1, 1)

        circle_grid.addWidget(QtWidgets.QLabel("Samples:"), 1, 2)
        self._curve_circle_samples = QtWidgets.QSpinBox()
        self._curve_circle_samples.setRange(0, 1000000)
        self._curve_circle_samples.setValue(0)
        self._curve_circle_samples.setSpecialValueText("Auto")
        circle_grid.addWidget(self._curve_circle_samples, 1, 3)
        circle_grid.setColumnStretch(4, 1)
        controls_layout.addWidget(self._curve_circle_controls)
        self._curve_circle_controls.setVisible(False)

        self._curve_preview_kind.currentIndexChanged.connect(
            self._on_curve_preview_controls_changed)
        self._curve_preview_orientation.currentIndexChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_preview_method.currentIndexChanged.connect(
            self._on_curve_preview_method_changed)
        self._curve_preview_order.valueChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_preview_width.valueChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_preview_samples.valueChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_circle_orientation.currentIndexChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_circle_order.valueChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_circle_width.valueChanged.connect(
            self._schedule_curve_preview_update)
        self._curve_circle_samples.valueChanged.connect(
            self._schedule_curve_preview_update)

        layout.addWidget(controls)
        layout.addWidget(self._curve_preview_viewer, 1)
        return page

    def _apply_curve_preview_template(self, cfg: dict) -> None:
        """Apply the selected template only when that preference changes."""
        name = str(
            cfg.get("curve_preview", {}).get("default_template", "") or "")
        if name == self._curve_preview_template_name:
            return
        if name:
            self._curve_preview_viewer.apply_preload_template(name)
        else:
            self._curve_preview_viewer.reset_template_style()
        self._curve_preview_template_name = name

    def _on_curve_preview_controls_changed(self, *_args) -> None:
        kind = self._curve_preview_kind.currentData()
        is_line = kind == "line"
        self._curve_line_controls.setVisible(is_line)
        self._curve_circle_controls.setVisible(kind == "circle")
        self._schedule_curve_preview_update()

    def _on_curve_preview_method_changed(self, *_args) -> None:
        interpolated = (
            self._curve_preview_method.currentData() == "interpolated")
        self._curve_preview_order.setEnabled(interpolated)
        self._curve_preview_width.setEnabled(interpolated)
        self._schedule_curve_preview_update()

    def _on_reference_mode_changed(self, _index: int) -> None:
        if (self._reference_tabs.currentWidget() is self._curve_preview_page
                and self._curve_preview_dirty):
            self._schedule_curve_preview_update()

    def _schedule_curve_preview_update(self, *_args) -> None:
        """Debounce point dragging and invalidate any older preview task."""
        self._curve_preview_uds = None
        self._curve_preview_export.setEnabled(False)
        self._curve_preview_dirty = True
        self._curve_preview_generation += 1
        group_id = f"{self.instance_id}:curve-preview"
        self._context.tasks.cancel_group(group_id)
        if (not hasattr(self, "_reference_tabs")
                or self._reference_tabs.currentWidget()
                is not self._curve_preview_page):
            return
        self._curve_preview_timer.start()

    def _clear_curve_preview(self, message: str) -> None:
        self._curve_preview_uds = None
        if self._curve_preview_viewer.curve_visibility(_CURVE_PREVIEW_DATASET):
            self._curve_preview_viewer.remove_dataset(
                _CURVE_PREVIEW_DATASET)
        self._curve_preview_dirty = False
        self._curve_preview_status.setText(message)

    def _start_curve_preview_update(self) -> None:
        source_item = self._main_item
        if source_item is None:
            self._clear_curve_preview("Load a Primary image stack.")
            return

        coords = self._get_picked_coords(self._panel_main)
        kind = self._curve_preview_kind.currentData()
        required = 2 if kind in {"line", "circle"} else 1
        if coords is None or len(coords) < required:
            if kind == "circle":
                message = "Pick centre point 0 and edge point 1 in Primary."
            elif kind == "line":
                message = "Pick points 0 and 1 in Primary."
            else:
                message = "Pick one or more points in Primary."
            self._clear_curve_preview(message)
            return

        points = [tuple(map(float, point)) for point in coords]
        if kind in {"line", "circle"}:
            points = points[:2]

        if kind == "circle":
            orientation = self._curve_circle_orientation.currentData()
            interpolation_order = self._curve_circle_order.value()
            line_width = self._curve_circle_width.value()
            num_points = self._curve_circle_samples.value()
        else:
            orientation = self._curve_preview_orientation.currentData()
            interpolation_order = self._curve_preview_order.value()
            line_width = self._curve_preview_width.value()
            num_points = self._curve_preview_samples.value()

        from angstrompro.core.tasks import TaskRequest
        generation = self._curve_preview_generation
        request = TaskRequest(
            task_func=_compute_curve_preview,
            source_id=self.instance_id,
            task_type="curve_preview",
            kwargs={
                "source": source_item.payload,
                "preview_kind": kind,
                "points": points,
                "orientation": orientation,
                "method": self._curve_preview_method.currentData(),
                "interpolation_order": interpolation_order,
                "line_width": line_width,
                "num_points": num_points,
                "display_data": self._panel_main.currentDataRepresentation(),
            },
            backend="compute",
            cancellable=True,
            priority="low",
            group_id=f"{self.instance_id}:curve-preview",
            silent=True,
        )
        handle = self._context.tasks.submit(request)
        handle.result.connect(
            lambda _task_id, result, expected=generation:
            self._on_curve_preview_result(expected, result))
        handle.error.connect(
            lambda _task_id, error, expected=generation:
            self._on_curve_preview_error(expected, error))
        self._curve_preview_dirty = False
        self._curve_preview_status.setText("Updating…")

    def _on_curve_preview_result(self, generation: int, result) -> None:
        if generation != self._curve_preview_generation or result is None:
            return
        uds, summary = result
        self._curve_preview_uds = uds
        self._curve_preview_viewer.add_dataset(
            _CURVE_PREVIEW_DATASET, uds)
        self._curve_preview_status.setText(summary)

    def _update_curve_preview_export(self) -> None:
        self._curve_preview_export.setEnabled(
            self._curve_preview_uds is not None and
            any(self._curve_preview_viewer.curve_visibility(_CURVE_PREVIEW_DATASET)))

    def _export_curve_preview(self) -> None:
        """Snapshot the displayed rows, retaining the preview's UDS axis order."""
        import copy
        import numpy as np

        from angstrompro.core.data.uds_data import UdsDataStru

        preview = self._curve_preview_uds
        visible = self._curve_preview_viewer.curve_visibility(_CURVE_PREVIEW_DATASET)
        if preview is None or self._main_item is None or not any(visible):
            return

        # Boolean indexing makes a copy and keeps even a single curve 2-D.
        # Leave the sweep axis and physical values in their original units.
        mask = np.asarray(visible, dtype=bool)
        rows, sweep = copy.deepcopy(preview.axes)
        rows.values = rows.values[mask]
        if rows.ticks and not mask.all():
            kept = set(rows.values)
            rows.ticks = {k: v for k, v in rows.ticks.items() if k in kept}
        stack = UdsDataStru(
            name=f"{self._main_item.name} — {self._curve_preview_kind.currentText()}",
            data=preview.data[mask],
            axes=[rows, sweep],
            info=copy.deepcopy(preview.info),
            proc_history=copy.deepcopy(self._main_item.payload.proc_history),
        )
        item = self.private_workspace.add_item(payload=stack)
        self.statusBar().showMessage(
            f"Exported {stack.data.shape[0]} curve(s) to private workspace: {item.name}",
            5000,
        )

    def _on_curve_preview_error(self, generation: int, error: str) -> None:
        if generation != self._curve_preview_generation:
            return
        details = [line.strip() for line in str(error).splitlines()
                   if line.strip()]
        message = details[-1] if details else "Preview calculation failed."
        self._clear_curve_preview(message)
        log.warning("Curve preview failed:\n%s", error)

    def _restore_clean_label_state(self) -> None:
        from angstrompro.app.user_data_folder import get_qsettings

        qs = get_qsettings()
        prefix = f"{self._window_layout_qsettings_prefix()}/view"
        self._panel_main.ui_pb_img_clean_mode.setChecked(
            qs.value(f"{prefix}/primary_clean_labels", False, type=bool))
        self._panel_aux.ui_pb_img_clean_mode.setChecked(
            qs.value(f"{prefix}/reference_clean_labels", False, type=bool))

    def _save_clean_label_state(self, *_args) -> None:
        from angstrompro.app.user_data_folder import get_qsettings

        qs = get_qsettings()
        prefix = f"{self._window_layout_qsettings_prefix()}/view"
        qs.setValue(
            f"{prefix}/primary_clean_labels",
            self._panel_main.ui_pb_img_clean_mode.isChecked())
        qs.setValue(
            f"{prefix}/reference_clean_labels",
            self._panel_aux.ui_pb_img_clean_mode.isChecked())
        qs.sync()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_splitter"):
            half = self._splitter.width() // 2
            self._splitter.setSizes([half, half])

    def _get_display_color(self, item_name: str) -> str | None:
        if self._main_item is not None and self._main_item.name == item_name:
            return "#2196F3"   # blue — Primary panel
        if self._aux_item is not None and self._aux_item.name == item_name:
            return "#FF9800"   # orange — Reference panel
        return None

    def on_item_loaded(self, item: WorkspaceItem) -> None:
        if not self._check_ndim3(item):
            return
        self._main_item  = item
        self._aux_item   = None
        self.process_inputs = [item]
        self._panel_main.setUdsData(item.payload)
        self._panel_main.setEnabled(True)
        self._refresh_workspace_panel()
        self._refresh_slots_panel()
        self.statusBar().showMessage(
            f"Primary: {item.name}  shape={item.payload.data.shape}", 4000)
        self._schedule_curve_preview_update()

        if not is_fft_uds(item.payload):
            self._auto_fft(item)

    def _auto_fft(self, src_item: WorkspaceItem) -> None:
        """Load or compute the FFT of src_item into the aux panel."""
        expected_fft_name = src_item.name + "_fft"
        existing = self.workspace.find_item(expected_fft_name)
        if existing is not None:
            self._load_fft_aux(existing)
            return

        if self._context.processes.get("spectral.fft_2d") is None:
            return
        def _on_result(_tid, result):
            if not result.name:
                result.name = expected_fft_name
            fft_item = self.workspace.add_item(payload=result)
            self._load_fft_aux(fft_item)

        self.submit_process(
            "spectral.fft_2d",
            input_items = [src_item],
            params      = None,
            on_result   = _on_result,
        )

    def _load_fft_aux(self, fft_item: WorkspaceItem) -> None:
        self._aux_item = fft_item
        self.process_inputs = ([self._main_item, fft_item]
                               if self._main_item else [fft_item])
        self._panel_aux.setUdsData(fft_item.payload)
        self._panel_aux.setEnabled(True)
        if self._config.get("sync", {}).get("layer", False):
            self._panel_aux.ui_sb_image_layers.setValue(
                self._panel_main.img_current_layer)
        self._refresh_workspace_panel()
        self._refresh_slots_panel()
        self.statusBar().showMessage(
            f"Reference (auto FFT): {fft_item.name}", 4000)

    # ------------------------------------------------------------------
    # Message routing between panels
    # ------------------------------------------------------------------

    def _on_msg_from_main(self, msg_idx: int) -> None:
        msg  = self._panel_main.msg_type[msg_idx]
        sync = self._config.get("sync", {})

        if msg in {
            "CANVAS_MOUSE_PRESSED",
            "REMOVE_SYNC_PICKED_POINTS",
            "IMAGE_DATA_TYPE_CHANGED",
        }:
            self._schedule_curve_preview_update()

        if msg == "SELECT_USD_VARIABLE":
            item = self._selected_workspace_item()
            if item is not None:
                self.load_item(item)

        elif msg == "SYNC_LAYER":
            if sync.get("layer", False):
                self._panel_aux.ui_sb_image_layers.setValue(
                    self._panel_main.img_current_layer)

        elif msg == "CANVAS_MOUSE_MOVED":
            if sync.get("real_time_cursor", False):
                self._panel_aux.selected_data_pt_x = self._panel_main.selected_data_pt_x
                self._panel_aux.selected_data_pt_y = self._panel_main.selected_data_pt_y
                self._panel_aux._update_rt_cursor()
            if sync.get("canvas_view_zoom", False):
                self._panel_aux._view.setTransform(
                    self._panel_main._view.transform())
                self._panel_aux._view.horizontalScrollBar().setValue(
                    self._panel_main._view.horizontalScrollBar().value())
                self._panel_aux._view.verticalScrollBar().setValue(
                    self._panel_main._view.verticalScrollBar().value())

        elif msg == "CANVAS_MOUSE_PRESSED":
            if sync.get("picked_points", False):
                e_b = self._panel_main.mouse_event_button
                if e_b == "RIGHT_BUTTON":
                    self._panel_aux.setImagePickedPoints(
                        self._panel_main.img_picked_points_list.copy())
            if sync.get("canvas_view_zoom", False):
                self._panel_aux._view.setTransform(
                    self._panel_main._view.transform())

        elif msg == "CANVAS_MOUSE_RELEASED":
            if sync.get("canvas_view_zoom", False):
                self._panel_aux._view.setTransform(
                    self._panel_main._view.transform())

        elif msg == "CANVAS_WHEALED":
            if sync.get("canvas_view_zoom", False):
                self._panel_aux._view.setTransform(
                    self._panel_main._view.transform())

        elif msg == "REMOVE_SYNC_PICKED_POINTS":
            if sync.get("picked_points", False):
                self._panel_aux.setImagePickedPoints(
                    self._panel_main.img_picked_points_list.copy())

    def _on_msg_from_aux(self, msg_idx: int) -> None:
        msg = self._panel_aux.msg_type[msg_idx]
        if msg == "SELECT_USD_VARIABLE":
            self._load_aux_from_workspace()

    def _load_aux_from_workspace(self) -> None:
        item = self._selected_workspace_item()
        if item is None:
            QtWidgets.QMessageBox.information(
                self, "No selection", "Select a workspace item first.")
            return
        if not self._check_ndim3(item):
            return
        self._aux_item = item
        self.process_inputs = [self._main_item, item] if self._main_item else [item]
        self._panel_aux.setUdsData(item.payload)
        self._panel_aux.setEnabled(True)
        if self._config.get("sync", {}).get("layer", False):
            self._panel_aux.ui_sb_image_layers.setValue(
                self._panel_main.img_current_layer)
        self._refresh_workspace_panel()
        self._refresh_slots_panel()
        self.statusBar().showMessage(
            f"Reference: {item.name}  shape={item.payload.data.shape}", 4000)

    # ------------------------------------------------------------------
    # RT-ColorMap actions in View menu
    # ------------------------------------------------------------------

    def _add_sync_actions(self) -> None:
        view_menu = None
        for action in self.menuBar().actions():
            if action.text() == "View":
                view_menu = action.menu()
                break
        if view_menu is None:
            return
        view_menu.addSeparator()
        view_menu.addAction("RT-ColorMap  (Primary)").triggered.connect(
            self._show_rt_cmp_main)
        view_menu.addAction("RT-ColorMap  (Reference)").triggered.connect(
            self._show_rt_cmp_aux)

    def _show_rt_cmp_main(self) -> None:
        w = self._panel_main.ui_rt_cmp
        w.setWidgetTitle("RT-CMP  Primary")
        w.show()
        w.raise_()
        w.activateWindow()

    def _show_rt_cmp_aux(self) -> None:
        w = self._panel_aux.ui_rt_cmp
        w.setWidgetTitle("RT-CMP  Reference")
        w.show()
        w.raise_()
        w.activateWindow()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Annotate menu
    # ------------------------------------------------------------------

    def _build_annotate_menu(self) -> None:
        menu = self.menuBar().addMenu("Points")

        general_menu = menu.addMenu("General Points")
        general_menu.addAction("Set from Primary").triggered.connect(
            self._set_general_points_main)
        general_menu.addAction("Set from Reference").triggered.connect(
            self._set_general_points_aux)

        menu.addSeparator()

        menu.addAction("Set Interest Region from Primary").triggered.connect(
            self._set_interest_region_main)
        menu.addAction("Set Mask Center from Primary").triggered.connect(
            self._set_mask_center_main)
        menu.addAction("Set Bragg Peaks from Reference").triggered.connect(
            self._set_bragg_peaks_aux)
        menu.addAction("Set Filter Points from Reference").triggered.connect(
            self._set_filter_points_from_aux)
        menu.addAction("Set Lock-in Peak from Reference").triggered.connect(
            self._set_lockin_peak_aux)
        cut_menu = menu.addMenu("Cut")
        cut_menu.addAction("Set Line Cut from Primary").triggered.connect(
            self._set_line_cut_main)
        cut_menu.addAction("Set Circle Cut from Primary").triggered.connect(
            self._set_circle_cut_points_main)
        register_menu = menu.addMenu("Register")
        register_menu.addAction("Set Src Points from Primary").triggered.connect(
            self._set_register_points_main)
        register_menu.addAction("Set Ref Points from Reference").triggered.connect(
            self._set_register_ref_points_aux)

        menu.addSeparator()

        clear_menu = menu.addMenu("Clear")
        clear_menu.addAction("Clear Primary Points").triggered.connect(
            lambda: self._clear_annotation("primary_points"))
        clear_menu.addAction("Clear Reference Points").triggered.connect(
            lambda: self._clear_annotation("reference_points"))
        clear_menu.addSeparator()
        clear_menu.addAction("Clear Interest Region").triggered.connect(
            lambda: self._clear_annotation("interest_region"))
        clear_menu.addAction("Clear Mask Center").triggered.connect(
            lambda: self._clear_annotation("mask_center"))
        clear_menu.addAction("Clear Bragg Peaks").triggered.connect(
            lambda: self._clear_annotation("bragg_peaks"))
        clear_menu.addAction("Clear Filter Points").triggered.connect(
            lambda: self._clear_annotation("filter_points"))
        clear_menu.addAction("Clear Lock-in Peak").triggered.connect(
            lambda: self._clear_annotation("lockin_peak"))
        clear_menu.addAction("Clear Line Cut").triggered.connect(
            lambda: self._clear_annotation("line_cut"))
        clear_menu.addAction("Clear Circle Cut").triggered.connect(
            lambda: self._clear_annotation("circle_cut_points"))
        clear_menu.addAction("Clear Register Src Points").triggered.connect(
            lambda: self._clear_annotation("register_points"))
        clear_menu.addAction("Clear Register Ref Points").triggered.connect(
            lambda: self._clear_annotation("register_reference_points"))

    # ------------------------------------------------------------------
    # File menu override — adds image import and viewer exports
    # ------------------------------------------------------------------

    def _build_file_menu(self) -> None:
        super()._build_file_menu()
        # Find the File menu that the base class just added
        file_menu = None
        for action in self.menuBar().actions():
            if action.text() == "File":
                file_menu = action.menu()
                break
        if file_menu is None:
            return

        prefs_action = next(
            (a for a in file_menu.actions() if a.text() == "Preferences…"), None)

        import_menu = QtWidgets.QMenu("Import", file_menu)
        import_image_action = Action("Image…", self)
        import_image_action.triggered.connect(self._on_import_image)
        import_menu.addAction(import_image_action)
        first_separator = next(
            (a for a in file_menu.actions() if a.isSeparator()), None)
        if first_separator is not None:
            file_menu.insertMenu(first_separator, import_menu)
        else:
            file_menu.addMenu(import_menu)

        export_img_action = Action("Export Image…", self)
        export_img_action.setShortcut("Ctrl+E")
        export_img_action.triggered.connect(self._on_export_image)

        export_vid_action = Action("Export Video…", self)
        export_vid_action.setShortcut("Ctrl+Shift+E")
        export_vid_action.triggered.connect(self._on_export_video)

        if prefs_action is not None:
            sep = file_menu.insertSeparator(prefs_action)
            file_menu.insertAction(sep, export_img_action)
            file_menu.insertAction(sep, export_vid_action)
        else:
            file_menu.addSeparator()
            file_menu.addAction(export_img_action)
            file_menu.addAction(export_vid_action)

    def _on_import_image(self) -> None:
        """Import an ordinary raster image as a one-layer grayscale UDS."""
        filters = (
            "Image files (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp *.gif);;"
            "PNG (*.png);;JPEG (*.jpg *.jpeg);;TIFF (*.tif *.tiff);;"
            "Bitmap (*.bmp);;WebP (*.webp);;GIF (*.gif);;All Files (*)"
        )
        start_dir = self._context.config.get("io", "default_open_dir") or ""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Import Image", start_dir, filters)
        if not path:
            return

        from pathlib import Path
        from angstrompro.io.image_import import load_image_as_uds

        image_path = Path(path)
        try:
            payload = load_image_as_uds(image_path)
            item = self.workspace.add_item(payload=payload)
            self.load_item(item)
            self.statusBar().showMessage(
                f"Imported {image_path.name} as {item.name}  "
                f"shape={item.payload.data.shape}",
                5000,
            )
        except Exception as exc:
            QtWidgets.QMessageBox.critical(
                self, "Image import failed", str(exc))

    # ------------------------------------------------------------------
    # Export helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _last_export_dir() -> str:
        """Return last-used export directory, falling back to Documents."""
        from pathlib import Path
        try:
            from angstrompro.app.user_data_folder import get_qsettings
            s = get_qsettings()
            saved = s.value("Export/last_dir", "")
            if saved and Path(saved).exists():
                return saved
        except Exception:
            pass
        docs = Path.home() / "Documents"
        return str(docs) if docs.exists() else str(Path.home())

    @staticmethod
    def _save_export_dir(file_path: str) -> None:
        """Persist the directory of the last saved export file."""
        from pathlib import Path
        try:
            from angstrompro.app.user_data_folder import get_qsettings
            s = get_qsettings()
            s.setValue("Export/last_dir", str(Path(file_path).parent))
            s.sync()
        except Exception:
            pass

    def _on_export_image(self) -> None:
        from angstrompro.gui.utils.image_export import export_image

        export_image(
            self,
            self._panel_main,
            self._panel_aux if self._aux_item is not None else None,
        )

    def _on_export_video(self) -> None:
        from angstrompro.gui.dialogs.export_video_dialog import ExportVideoDialog

        # Determine available layers from main item
        n_layers = (self._main_item.payload.data.shape[0]
                    if self._main_item is not None else 1)
        has_aux  = self._aux_item is not None

        dlg = ExportVideoDialog.run(self, has_aux=has_aux, n_layers=n_layers)
        if dlg is None:
            return

        panel = self._panel_main if dlg.panel == "Primary" else self._panel_aux
        if panel._pixmap_item.pixmap().isNull():
            QtWidgets.QMessageBox.information(
                self, "Nothing to export", "No image is loaded in this panel.")
            return

        fmt_ext = {"MP4": ".mp4", "GIF": ".gif", "AVI": ".avi"}
        ext = fmt_ext[dlg.file_format]
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Video", self._last_export_dir(),
            f"{dlg.file_format} (*{ext})")
        if not path:
            return
        if not path.lower().endswith(ext):
            path += ext
        self._save_export_dir(path)
        self._run_video_export(panel, dlg, path)

    def _run_video_export(self, panel, dlg, path: str) -> None:
        first = dlg.first_layer
        last  = dlg.last_layer
        layers = range(first, last + 1)
        n = len(layers)

        import numpy as np

        # Custom progress dialog that stays open after completion
        prog = _VideoExportProgressDialog(n, self)
        prog.show()
        QtWidgets.QApplication.processEvents()

        frames: list[np.ndarray] = []

        _fmt_rgba = (QtGui.QImage.Format.Format_RGBA8888
                     if hasattr(QtGui.QImage.Format, "Format_RGBA8888")
                     else QtGui.QImage.Format_RGBA8888)

        original_layer = panel.ui_sb_image_layers.value()
        for i, layer in enumerate(layers):
            if prog.cancelled:
                break
            prog.set_progress(i, f"Capturing layer {layer} / {last}…")
            QtWidgets.QApplication.processEvents()
            panel.ui_sb_image_layers.setValue(layer)
            QtWidgets.QApplication.processEvents()

            if dlg.with_overlay:
                px  = panel._view.viewport().grab()
                img = px.toImage()
            else:
                img = panel._pixmap_item.pixmap().toImage()

            img = img.convertToFormat(_fmt_rgba)
            ptr = img.bits()
            if hasattr(ptr, "setsize"):
                ptr.setsize(img.sizeInBytes()
                            if hasattr(img, "sizeInBytes") else img.byteCount())
            arr = np.frombuffer(ptr, dtype=np.uint8).reshape(
                img.height(), img.width(), 4).copy()
            frames.append(arr[..., :3])

        panel.ui_sb_image_layers.setValue(original_layer)
        QtWidgets.QApplication.processEvents()

        if prog.cancelled or not frames:
            prog.close()
            self.statusBar().showMessage("Export cancelled.", 3000)
            return

        prog.set_progress(n, "Writing file…")
        QtWidgets.QApplication.processEvents()

        try:
            summary = self._write_video(frames, path, dlg)
            prog.finish(success=True, summary=summary, path=path)
            self.statusBar().showMessage(f"Video saved to {path}", 5000)
        except Exception as exc:
            prog.finish(success=False, summary=str(exc), path=path)
            self.statusBar().showMessage("Export failed.", 4000)

    @staticmethod
    def _write_video(frames: list, path: str, dlg) -> str:
        """Write frames to file. Returns a human-readable summary string."""
        fmt = dlg.file_format
        fps = dlg.fps
        n   = len(frames)
        h, w = frames[0].shape[:2]

        if fmt == "GIF":
            from PIL import Image as PilImage
            import PIL
            duration_ms = int(1000 / fps)
            pil_frames  = [PilImage.fromarray(f) for f in frames]
            pil_frames[0].save(
                path, save_all=True, append_images=pil_frames[1:],
                loop=0, duration=duration_ms, optimize=False)
            return (f"Format:  GIF\n"
                    f"Backend: Pillow {PIL.__version__}\n"
                    f"Frames:  {n}  ({w} × {h} px)\n"
                    f"FPS:     {fps}\n"
                    f"Duration: {n / fps:.1f} s")
        else:
            import imageio
            import numpy as np
            quality = dlg.quality
            # Map 0-100 → bitrate string: 100→"50M", 50→"8M", 0→"500k"
            # Bitrate gives true full-range quality control across all codecs
            # without relying on codec-specific CRF/qscale parameters
            mbps = 0.5 + (quality / 100) ** 2 * 49.5   # quadratic: more headroom at top
            bitrate = f"{mbps:.1f}M"
            if fmt == "MP4":
                codec      = "libx264"
                codec_desc = f"libx264 via ffmpeg  ({bitrate})"
            else:  # AVI
                codec      = "mjpeg"
                codec_desc = f"mjpeg via ffmpeg  ({bitrate})"

            # Viewport captures (used when overlays/annotations are included)
            # can have odd dimensions. The yuv420p pixel format used by H.264,
            # and commonly by MJPEG, requires even width and height. Pad only
            # the bottom/right edge instead of resizing or dropping content.
            pad_h = h % 2
            pad_w = w % 2
            if pad_h or pad_w:
                frames = [
                    np.pad(frame, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
                    for frame in frames
                ]
                h += pad_h
                w += pad_w

            # Force the video backend. Without this, ImageIO may fall back to
            # another multi-image writer (notably TIFF) and then reject video
            # options such as ``fps`` with a misleading TiffWriter error.
            imageio.mimwrite(path, frames, format="FFMPEG", fps=fps, codec=codec,
                             bitrate=bitrate, macro_block_size=1)

            return (f"Format:  {fmt}\n"
                    f"Backend: imageio {imageio.__version__} + ffmpeg\n"
                    f"Codec:   {codec_desc}\n"
                    f"Frames:  {n}  ({w} × {h} px)\n"
                    f"FPS:     {fps}    Quality: {quality}/100  ({bitrate})\n"
                    f"Duration: {n / fps:.1f} s")

    def _get_picked_coords(self, panel) -> "np.ndarray | None":
        """Parse img_picked_points_list from a panel into an (N,2) [row, col] array."""
        import numpy as np
        pts = getattr(panel, 'img_picked_points_list', [])
        if not pts:
            return None
        coords = []
        for s in pts:
            parts = s.split(',')
            if len(parts) >= 2:
                col = int(parts[0])
                row = int(parts[1])
                coords.append((row, col))
        return np.array(coords) if coords else None

    def _set_bragg_peaks_main(self) -> None:
        import numpy as np
        from angstrompro.core.data.annotation_data import PointSetData
        if self._main_item is None:
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self, "No points",
                "No points picked in main panel. Right-click on canvas to pick points first.")
            return
        self._apply_annotation_output(
            self._main_item, "bragg_peaks", PointSetData(coords=coords))
        self.statusBar().showMessage(
            f"Bragg peaks set: {len(coords)} points on {self._main_item.name}", 3000)

    def _set_bragg_peaks_aux(self) -> None:
        """Store FFT-picked Bragg peaks on both FFT and real-space items."""
        from angstrompro.core.data.annotation_data import PointSetData
        if self._aux_item is None:
            QtWidgets.QMessageBox.information(self, "No reference item",
                                              "Load an item into the Reference panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self, "No points",
                "No points picked in aux panel. Right-click on canvas to pick points first.")
            return

        self._apply_annotation_output(
            self._aux_item, "bragg_peaks", PointSetData(coords=coords))
        target_names = [
            item.name for item in
            self._annotation_output_targets(self._aux_item, "bragg_peaks")
        ]
        self.statusBar().showMessage(
            f"Bragg peaks set: {len(coords)} points on "
            f"{', '.join(target_names)}", 3000)

    def _set_filter_points_from_aux(self) -> None:
        """Pick points from aux panel, store as filter_points on the real-space item."""
        from angstrompro.core.data.annotation_data import PointSetData
        if self._main_item is None:
            QtWidgets.QMessageBox.information(
                self, "No primary item", "Load an item into the Primary panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self, "No points",
                "No points picked in aux panel. Right-click on the FFT canvas to pick filter points first.")
            return
        # Always store on the real-space item (strip _fft if main item is FFT)
        real_name = fft_source_name(self._main_item.payload)
        target = (self.find_accessible_item(
                    real_name, preferred_item=self._main_item)
                  if real_name else self._main_item)
        if target is None:
            target = self._main_item
        target.annotations["filter_points"] = PointSetData(coords=coords)
        self.notify_workspace_item_changed(target)
        self.statusBar().showMessage(
            f"Filter points set: {len(coords)} points on '{target.name}'", 3000)

    def _set_register_points_main(self) -> None:
        """Pick points from main panel, store as register_points on main item."""
        from angstrompro.core.data.annotation_data import PointSetData
        if self._main_item is None:
            QtWidgets.QMessageBox.information(
                self, "No primary item", "Load an item into the Primary panel first.")
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self, "No points",
                "No points picked in main panel. Right-click on canvas to pick points first.")
            return
        self._main_item.annotations["register_points"] = PointSetData(coords=coords)
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Register src points set: {len(coords)} points on '{self._main_item.name}'", 3000)

    def _set_register_ref_points_aux(self) -> None:
        """Pick points from aux panel, store as register_reference_points on main item."""
        from angstrompro.core.data.annotation_data import PointSetData
        if self._main_item is None:
            QtWidgets.QMessageBox.information(
                self, "No primary item", "Load an item into the Primary panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self, "No points",
                "No points picked in aux panel. Right-click on canvas to pick points first.")
            return
        self._main_item.annotations["register_reference_points"] = PointSetData(coords=coords)
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Register ref points set: {len(coords)} points on '{self._main_item.name}'", 3000)

    def _set_general_points_main(self) -> None:
        """Store every point picked in Primary under the neutral primary role."""
        self._set_general_points(
            self._panel_main,
            source_item=self._main_item,
            source_label="Primary",
            role="primary_points",
        )

    def _set_general_points_aux(self) -> None:
        """Store every point picked in Reference on the primary workspace item."""
        self._set_general_points(
            self._panel_aux,
            source_item=self._aux_item,
            source_label="Reference",
            role="reference_points",
        )

    def _set_general_points(
        self,
        panel,
        *,
        source_item,
        source_label: str,
        role: str,
    ) -> None:
        """Copy a panel's complete picked-point list into a neutral annotation."""
        from angstrompro.core.data.annotation_data import PointSetData

        if self._main_item is None:
            QtWidgets.QMessageBox.information(
                self,
                "No primary item",
                "Load an item into the Primary panel first.",
            )
            return
        if source_item is None:
            QtWidgets.QMessageBox.information(
                self,
                f"No {source_label.lower()} item",
                f"Load an item into the {source_label} panel first.",
            )
            return

        coords = self._get_picked_coords(panel)
        if coords is None or len(coords) == 0:
            QtWidgets.QMessageBox.information(
                self,
                "No points",
                f"No points picked in the {source_label} panel. "
                "Right-click on its canvas to pick points first.",
            )
            return

        self._main_item.annotations[role] = PointSetData(coords=coords)
        notifier = getattr(self, "notify_workspace_item_changed", None)
        if callable(notifier):
            notifier(self._main_item)
        else:
            self.workspace.notify_changed(self._main_item.name)
        self.statusBar().showMessage(
            f"{source_label} points set: {len(coords)} points on "
            f"'{self._main_item.name}'",
            3000,
        )

    def _set_circle_cut_points_main(self) -> None:
        """Pick 2 points from main panel, store as circle_cut_points on main item."""
        from angstrompro.core.data.annotation_data import PointSetData
        if self._main_item is None:
            QtWidgets.QMessageBox.information(
                self, "No primary item", "Load an item into the Primary panel first.")
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) < 2:
            QtWidgets.QMessageBox.information(
                self, "Need 2 points",
                "Pick exactly 2 points on the main canvas first: [0] centre, [1] edge.")
            return
        self._main_item.annotations["circle_cut_points"] = PointSetData(coords=coords[:2])
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Circle cut points set on '{self._main_item.name}'", 3000)

    def _on_ws_context_menu(self, pos) -> None:
        from angstrompro.utils.qt_compat import IS_QT6
        _UserRole = QtCore.Qt.ItemDataRole.UserRole if IS_QT6 else QtCore.Qt.UserRole
        tree_item = self._ws_list.itemAt(pos)
        if tree_item is None:
            return
        data = tree_item.data(0, _UserRole)
        kind, workspace, ws_item, role = self._workspace_tree_context(data)
        if kind != "annotation" or workspace is None or ws_item is None:
            super()._on_ws_context_menu(pos)
            return

        menu = QtWidgets.QMenu(self)
        act_clear = menu.addAction(f"Clear '{role}'")

        act_restore = None
        if role == "bragg_peaks":
            act_restore = menu.addAction("Restore to Aux picked points")

        act = menu.exec(self._ws_list.viewport().mapToGlobal(pos))
        if act == act_clear:
            ws_item.annotations.pop(role, None)
            workspace.notify_changed(ws_item.name)
        elif act_restore is not None and act == act_restore:
            self._restore_bragg_peaks_to_aux(ws_item)

    def _restore_bragg_peaks_to_aux(self, ws_item: WorkspaceItem) -> None:
        ann = ws_item.annotations.get("bragg_peaks")
        if ann is None or not hasattr(ann, "coords") or len(ann.coords) == 0:
            return
        entries = [f"{int(c[1])},{int(c[0])}" for c in ann.coords]  # col,row
        self._panel_aux.img_picked_points_list = entries
        self._panel_aux.ui_lw_img_picked_points.clear()
        self._panel_aux.ui_lw_img_picked_points.addItems(entries)
        self._panel_aux.ui_lw_img_picked_points.setCurrentRow(len(entries) - 1)
        self._panel_aux.updateImage()
        self.statusBar().showMessage(
            f"Restored {len(entries)} Bragg peaks → Reference picked points", 3000)

    def _set_interest_region_main(self) -> None:
        from angstrompro.core.data.annotation_data import RegionData
        if self._main_item is None:
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) < 2:
            QtWidgets.QMessageBox.information(
                self, "Need 2 points",
                "Pick exactly 2 points in main panel to define the crop region corners.")
            return
        rows = [c[0] for c in coords]
        cols = [c[1] for c in coords]
        self._main_item.annotations["interest_region"] = RegionData(
            row_min=min(rows), col_min=min(cols),
            row_max=max(rows), col_max=max(cols),
        )
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Crop region set on {self._main_item.name}", 3000)

    def _set_mask_center_main(self) -> None:
        from angstrompro.core.data.annotation_data import PointSetData
        import numpy as np
        if self._main_item is None:
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) < 1:
            QtWidgets.QMessageBox.information(
                self, "Need 1 point",
                "Pick exactly 1 point in the main panel to define the mask centre.")
            return
        self._main_item.annotations["mask_center"] = PointSetData(
            coords=np.array([[coords[0][0], coords[0][1]]], dtype=float)
        )
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Mask center set on {self._main_item.name}", 3000)

    def _set_lockin_peak_aux(self) -> None:
        """Pick one point from the aux (FFT) panel, store as lockin_peak on the real-space item."""
        from angstrompro.core.data.annotation_data import PointSetData
        import numpy as np
        if self._main_item is None:
            QtWidgets.QMessageBox.information(self, "No primary item",
                                              "Load an item into the Primary panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) < 1:
            QtWidgets.QMessageBox.information(
                self, "Need 1 point",
                "Pick exactly 1 point in the Aux (FFT) panel to define the lock-in Q-vector.")
            return
        # Store on the real-space item (main panel), not on the FFT item
        self._main_item.annotations["lockin_peak"] = PointSetData(
            coords=np.array([[coords[0][0], coords[0][1]]], dtype=float))
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Lock-in peak set on {self._main_item.name} "
            f"(col={int(coords[0][1])}, row={int(coords[0][0])})", 3000)

    def _set_interest_region_aux(self) -> None:
        from angstrompro.core.data.annotation_data import RegionData
        if self._aux_item is None:
            QtWidgets.QMessageBox.information(self, "No reference item",
                                              "Load an item into the Reference panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) < 2:
            QtWidgets.QMessageBox.information(
                self, "Need 2 points",
                "Pick exactly 2 points in aux panel to define the crop region corners.")
            return
        rows = [c[0] for c in coords]
        cols = [c[1] for c in coords]
        self._aux_item.annotations["interest_region"] = RegionData(
            row_min=min(rows), col_min=min(cols),
            row_max=max(rows), col_max=max(cols),
        )
        self.notify_workspace_item_changed(self._aux_item)
        self.statusBar().showMessage(
            f"Crop region set on {self._aux_item.name}", 3000)

    def _set_line_cut_main(self) -> None:
        from angstrompro.core.data.annotation_data import LineData
        if self._main_item is None:
            return
        coords = self._get_picked_coords(self._panel_main)
        if coords is None or len(coords) < 2:
            QtWidgets.QMessageBox.information(
                self, "Need 2 points",
                "Pick exactly 2 points in main panel to define the line profile endpoints.")
            return
        p1 = (float(coords[0][0]), float(coords[0][1]))
        p2 = (float(coords[1][0]), float(coords[1][1]))
        self._main_item.annotations["line_cut"] = LineData(p1=p1, p2=p2)
        self.notify_workspace_item_changed(self._main_item)
        self.statusBar().showMessage(
            f"Line profile set on {self._main_item.name}", 3000)

    def _set_line_cut_aux(self) -> None:
        from angstrompro.core.data.annotation_data import LineData
        if self._aux_item is None:
            QtWidgets.QMessageBox.information(self, "No reference item",
                                              "Load an item into the Reference panel first.")
            return
        coords = self._get_picked_coords(self._panel_aux)
        if coords is None or len(coords) < 2:
            QtWidgets.QMessageBox.information(
                self, "Need 2 points",
                "Pick exactly 2 points in aux panel to define the line profile endpoints.")
            return
        p1 = (float(coords[0][0]), float(coords[0][1]))
        p2 = (float(coords[1][0]), float(coords[1][1]))
        self._aux_item.annotations["line_cut"] = LineData(p1=p1, p2=p2)
        self.notify_workspace_item_changed(self._aux_item)
        self.statusBar().showMessage(
            f"Line profile set on {self._aux_item.name}", 3000)

    def _clear_annotation(self, role: str) -> None:
        if self._main_item is None:
            return
        targets = (
            self._annotation_output_targets(self._main_item, role)
            if role == "bragg_peaks" else [self._main_item]
        )
        changed = []
        for target in targets:
            if role not in target.annotations:
                continue
            del target.annotations[role]
            self.notify_workspace_item_changed(target)
            changed.append(target.name)
        if changed:
            self.statusBar().showMessage(
                f"Cleared '{role}' on {', '.join(changed)}", 3000)

    # ------------------------------------------------------------------

    def _check_ndim3(self, item: WorkspaceItem) -> bool:
        data = getattr(item.payload, "data", None)
        if data is None or data.ndim != 3:
            QtWidgets.QMessageBox.warning(
                self, "Wrong ndim",
                f"'{item.name}' is not ndim=3 — cannot display in Image Stack Viewer.")
            return False
        return True
