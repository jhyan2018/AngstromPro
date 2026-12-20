# -*- coding: utf-8 -*-
"""Cancellation classification at the shared task-executor boundary."""

from angstrompro.core.tasks.cancel_token import CancelToken
from angstrompro.core.tasks.persistent_worker_executor import _PersistentWorker
from angstrompro.core.tasks.pool_executor import _Runnable
from angstrompro.utils.qt_compat import QtCore


def _application():
    return QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])


def test_pool_exception_after_cancel_request_emits_cancelled_not_error():
    _app = _application()
    token = CancelToken()

    def calculation(*, cancel_token):
        cancel_token.cancel()
        raise RuntimeError("cooperative calculation stopped")

    runnable = _Runnable(
        calculation,
        {"cancel_token": token},
        cancel_token=token,
    )
    events = []
    runnable.signals.cancelled.connect(lambda: events.append("cancelled"))
    runnable.signals.error.connect(lambda _error: events.append("error"))
    runnable.signals.result.connect(lambda _result: events.append("result"))

    runnable.run()

    assert events == ["cancelled"]


def test_persistent_exception_after_cancel_request_emits_cancelled_not_error():
    _app = _application()
    token = CancelToken()

    def calculation(*, cancel_token):
        cancel_token.cancel()
        raise RuntimeError("persistent calculation stopped")

    worker = _PersistentWorker(
        calculation,
        {"cancel_token": token},
        cancel_token=token,
    )
    events = []
    worker.cancelled.connect(lambda: events.append("cancelled"))
    worker.error.connect(lambda _error: events.append("error"))
    worker.result.connect(lambda _result: events.append("result"))

    worker.run()

    assert events == ["cancelled"]


def test_executor_still_reports_genuine_exception_without_cancel_request():
    _app = _application()
    token = CancelToken()

    def calculation():
        raise ValueError("genuine failure")

    runnable = _Runnable(calculation, {}, cancel_token=token)
    errors = []
    cancelled = []
    runnable.signals.error.connect(errors.append)
    runnable.signals.cancelled.connect(lambda: cancelled.append(True))

    runnable.run()

    assert not cancelled
    assert len(errors) == 1
    assert "ValueError: genuine failure" in errors[0]

