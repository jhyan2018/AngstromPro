from __future__ import annotations

import numpy as np
import pytest

from angstrompro.core.data.annotation_data import (
    LineData, PointSetData, RegionData, serialize_annotation,
)
from angstrompro.core.data.base import ProcRecord, WorkspaceData
from angstrompro.core.data.uds_data import UdsDataStru
from angstrompro.core.workspaces.workspace_item import WorkspaceItem
from angstrompro.gui.widgets.workspace_item_inspector import WorkspaceItemInspector
from angstrompro.io import uds_io
from angstrompro.utils.qt_compat import QtWidgets


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _ScalarInspectorPayload(WorkspaceData):
    type_id = "scalar_inspector_test"

    def __init__(self) -> None:
        self.name = "scalar values"

    def inspect_fields(self) -> list[dict]:
        return [
            {
                "kind": "group",
                "label": "counts",
                "summary": 2,
                "children": [
                    {"kind": "value", "label": 1, "value": 7},
                ],
            },
        ]


def test_inspector_stringifies_scalar_node_columns(qapp):
    inspector = WorkspaceItemInspector()

    inspector.set_item(WorkspaceItem(payload=_ScalarInspectorPayload()))

    group = inspector._tree.topLevelItem(0)
    assert group.text(0) == "counts"
    assert group.text(1) == "2"
    assert group.child(0).text(0) == "1"
    assert group.child(0).text(1) == "7"
    inspector.close()


def test_inspector_displays_recorded_annotations_after_reload(qapp, tmp_path):
    points = [[3.5, 6.25], [7.5703637159137855, 8.501413661146092]]
    annotations = {
        "register_points": serialize_annotation(PointSetData(np.array(points))),
        "register_reference_points": serialize_annotation(PointSetData(np.array([[4, 5], [7, 9]]))),
        "interest_region": serialize_annotation(RegionData(2, 1, 8, 9)),
        "line_cut": serialize_annotation(LineData((3, 5), (8, 7), 24)),
    }
    data = UdsDataStru(
        name="result", data=np.ones((1, 10, 10)),
        proc_history=[
            ProcRecord(step="first"),
            ProcRecord(step="second", params={"scale": 2}, input_item_names=["image"],
                       annotations=annotations),
        ],
    )
    path = tmp_path / "result.uds"
    uds_io.save(path, data)
    item = WorkspaceItem(uds_io.load(path))
    inspector = WorkspaceItemInspector()

    def children(parent):
        return {parent.child(i).text(0): parent.child(i) for i in range(parent.childCount())}

    try:
        inspector.set_item(item)
        history = children(inspector._tree.invisibleRootItem())["proc_history"]
        assert "annotations" not in children(history.child(0))
        step = children(history.child(1))
        assert step["scale"].text(1) == "2"
        assert step["inputs"].text(1) == "image"
        roles = children(step["annotations"])
        assert roles.keys() == annotations.keys()
        assert "[row, column]" in roles["register_points"].text(1)
        point = children(roles["register_points"])["[1]"]
        assert point.text(1) == point.toolTip(1) == str(points[1])
        assert roles["register_reference_points"].child(0).text(1) == "[4, 5]"
        region = children(roles["interest_region"])
        assert {k: v.text(1) for k, v in region.items()} == {
            "row_min": "2", "col_min": "1", "row_max": "8", "col_max": "9",
        }
        line = children(roles["line_cut"])
        assert line["p1"].text(1) == "[3.0, 5.0]"
        assert line["p2"].text(1) == "[8.0, 7.0]"
        assert line["n_points"].text(1) == "24"
        assert not item.annotations
        assert item.payload.proc_history[1].annotations == annotations
    finally:
        inspector.close()
