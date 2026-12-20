from __future__ import annotations

import numpy as np

from angstrompro.core.data.uds_data import Axis, AxisType, UdsDataStru
from angstrompro.core.processes import ProcessRegistry


def _image() -> UdsDataStru:
    data = (
        np.arange(2 * 3 * 4, dtype=np.float64).reshape(2, 3, 4)
        + 1.0j
    )
    return UdsDataStru(
        name="image",
        data=data,
        axes=[
            Axis(
                values=np.array([-1.0, 1.0]),
                label="Bias (V)",
                units="V",
                axis_type=AxisType.BIAS,
            ),
            Axis(
                values=np.array([10.0, 20.0, 30.0]),
                label="Y (m)",
                units="m",
                axis_type=AxisType.SPATIAL_Y,
            ),
            Axis(
                values=np.array([1.0, 2.0, 3.0, 4.0]),
                label="X (m)",
                units="m",
                axis_type=AxisType.SPATIAL_X,
            ),
        ],
        info={"source": "measurement.3ds", "nested": {"value": 3}},
    )


def test_flip_rows_schema_is_registered_for_image_stacks() -> None:
    entry = ProcessRegistry().get("spatial.flip_rows_2d")

    assert entry.label == "Flip Rows 2D (Up/Down)"
    assert entry.category == "Geometry & Resampling"
    assert len(entry.schema.inputs) == 1
    assert entry.schema.inputs[0].ndim == 3
    assert entry.schema.params == []


def test_flip_rows_reverses_only_second_axis_for_every_layer() -> None:
    source = _image()

    result = ProcessRegistry().run(
        "spatial.flip_rows_2d",
        {"data": source},
        {},
    )

    np.testing.assert_array_equal(result.data, source.data[:, ::-1, :])
    np.testing.assert_array_equal(result.data[:, 0, :], source.data[:, -1, :])
    np.testing.assert_array_equal(result.data[:, -1, :], source.data[:, 0, :])
    assert result.data.dtype == source.data.dtype
    assert not np.shares_memory(result.data, source.data)
    assert result.name == "image_flip_rows"

    # The output remains on the same coordinate grid; only image values move.
    for result_axis, source_axis in zip(result.axes, source.axes):
        np.testing.assert_array_equal(result_axis.values, source_axis.values)
        assert result_axis is not source_axis
    assert result.info["nested"] == {"value": 3}
    assert result.info["nested"] is not source.info["nested"]
    assert result.proc_history[-1].step == "spatial.flip_rows_2d"
    np.testing.assert_array_equal(source.data, _image().data)


def test_flipping_rows_twice_restores_original_values() -> None:
    source = _image()
    first = ProcessRegistry().run("spatial.flip_rows_2d", {"data": source}, {})
    second = ProcessRegistry().run("spatial.flip_rows_2d", {"data": first}, {})

    np.testing.assert_array_equal(second.data, source.data)
