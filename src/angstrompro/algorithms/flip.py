# -*- coding: utf-8 -*-
"""Image-stack reflection processes."""

from __future__ import annotations

import copy

import numpy as np

from angstrompro.core.data.uds_data import UdsDataStru
from angstrompro.core.processes import (
    InputSpec,
    OutputSpec,
    ProcessSchema,
    register_process,
)


_OUT_3D = [
    OutputSpec(
        type_id="uds",
        ndim=3,
        label="Flipped Image Stack",
        description="Image stack reflected across its displayed horizontal axis.",
    )
]


@register_process(
    name="spatial.flip_rows_2d",
    label="Flip Rows 2D (Up/Down)",
    category="Geometry & Resampling",
    schema=ProcessSchema(
        outputs=_OUT_3D,
        inputs=[
            InputSpec(
                name="data",
                type_id="uds",
                label="3D Stack",
                description=(
                    "3-D image stack shaped as layers x rows x columns."
                ),
                ndim=3,
            ),
        ],
    ),
    description=(
        "Reverse the row dimension of every image layer. This flips the "
        "displayed image up/down, equivalent to reflection across the "
        "horizontal (+x) axis. The coordinate grids themselves are retained."
    ),
)
def flip_rows_2d(inputs: dict, params: dict, *, annotations=None) -> UdsDataStru:
    source = inputs["data"]
    flipped = np.flip(source.data, axis=1).copy()

    return UdsDataStru(
        name=source.name + "_flip_rows",
        data=flipped,
        axes=[copy.deepcopy(axis) for axis in source.axes],
        info=copy.deepcopy(source.info),
        proc_history=[copy.deepcopy(record) for record in source.proc_history],
    )
