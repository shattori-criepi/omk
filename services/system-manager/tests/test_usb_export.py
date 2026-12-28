from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import subprocess
import threading
from pathlib import Path

import pytest

from omk_system_manager.main import UsbExportRequest
from omk_system_manager import usb_export
from omk_system_manager.usb_export import UsbExportController, UsbExportJob

TOKEN = "token"
def headers(): return {"Authorization": f"Bearer {TOKEN}"}

class FakeUsb:
    def __init__(self): self.job = type("Job", (), {"public": lambda s: {"state":"idle"}})(); self.started=[]
    def status(self): return {"state":"available","filesystem":"vfat","mount_state":"unmounted", "identity":"a" * 64}
    def start(self, f, t, d, identity): self.started.append((f,t,d,identity)); return True

@pytest.mark.parametrize("payload", [
    {"from":"2026-08-02","to":"2026-08-01","datasets":["sen66"], "expected_identity":"a" * 64},
    {"from":"invalid","to":"2026-08-01","datasets":["sen66"], "expected_identity":"a" * 64},
    {"from":"2026-08-01","to":"2026-08-02","datasets":[], "expected_identity":"a" * 64},
    {"from":"2026-08-01","to":"2026-08-02","datasets":["unknown"], "expected_identity":"a" * 64},
])
def test_usb_request_validation(payload):
    body=UsbExportRequest.model_validate(payload)
    with pytest.raises(ValueError): UsbExportRequest.validate_request(body)


def test_usb_request_rejects_invalid_identity_token():
    with pytest.raises(ValueError):
        UsbExportRequest.model_validate({"from":"2026-08-01", "to":"2026-08-02", "datasets":["sen66"], "expected_identity":"bad"})

def test_controller_status_uses_fixed_command_without_shell(monkeypatch):
    calls=[]
    def run(args, **kwargs):
        calls.append((args,kwargs)); return subprocess.CompletedProcess(args,0,'{"state":"available"}','')
    monkeypatch.setattr('omk_system_manager.usb_export.subprocess.run',run)
    assert UsbExportController('/usr/local/bin/omk-export-usb').status()['state']=='available'
    assert calls[0][0]==['/usr/local/bin/omk-export-usb','--status'] and calls[0][1]['shell'] is False


def test_controller_rejects_changed_usb_before_starting(monkeypatch):
    def run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, '{"state":"available", "identity":"b' + 'b' * 63 + '"}', '')
    monkeypatch.setattr('omk_system_manager.usb_export.subprocess.run', run)
    controller = UsbExportController('/usr/local/bin/omk-export-usb')
    with pytest.raises(ValueError, match='usb_changed'):
        controller.start('2026-08-01', '2026-08-01', ['sen66'], 'a' * 64)
    assert controller.job.state == 'idle'


@pytest.mark.parametrize("stderr", [
    "unmount_failed /media/omkdev/private-volume",
    "ERROR: unmount_failed: usb_changed /media/omkdev/private-volume",
])
def test_controller_logs_only_safe_error_code(monkeypatch, caplog, stderr):
    def run(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, '', stderr)
    monkeypatch.setattr('omk_system_manager.usb_export.subprocess.run', run)
    controller = UsbExportController('/usr/local/bin/omk-export-usb')
    with caplog.at_level(logging.WARNING):
        controller._run('2026-08-01', '2026-08-01', ['sen66'], 'a' * 64)
    assert controller.job.error_code == 'unmount_failed'
    assert 'USB export failed: unmount_failed' in caplog.text
    assert 'private-volume' not in caplog.text


@pytest.mark.parametrize("next_usb", [
    {"state": "available", "identity": "b" * 64, "mount_state": "unmounted"},
    {"state": "mounted", "identity": "a" * 64, "mount_state": "mounted"},
    {"state": "available", "identity": "a" * 64},
    {"state": "not_present"}, {"state": "ambiguous"}, {"state": "identity_unavailable"},
    {"state": "error"},
])
def test_completed_job_does_not_reappear_after_device_or_mount_change(monkeypatch, next_usb):
    controller = UsbExportController("mock")
    ready = {"state": "available", "identity": "a" * 64, "mount_state": "unmounted"}
    probes = iter([ready, ready, next_usb, ready])
    monkeypatch.setattr(controller, "status", lambda: next(probes))
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "OMK/x.zip", ""))
    args = ("2026-08-01", "2026-08-01", ["sen66"], ready["identity"])
    assert controller.start(*args)
    assert controller.job.identity == ready["identity"]
    controller._run(*args)
    result = controller.snapshot()["export"]
    assert result["state"] == "succeeded" and result["identity"] == ready["identity"]
    assert controller.snapshot()["export"] == {"state": "idle"}
    assert controller.snapshot()["export"] == {"state": "idle"}


@pytest.mark.parametrize("result", [None, "[]", "invalid"])
def test_usb_status_failure_invalidates_removal_message(monkeypatch, result):
    def run(args, **kwargs):
        if result is None:
            raise subprocess.TimeoutExpired("mock", 10)
        return subprocess.CompletedProcess(args, 0, result, "")
    monkeypatch.setattr(subprocess, "run", run)
    controller = UsbExportController("mock")
    controller.job.state = "succeeded"
    controller.job.identity = "a" * 64
    status = controller.snapshot()
    assert status["usb"] == {"state": "error"} and status["export"] == {"state": "idle"}


READY = {"state": "available", "identity": "a" * 64, "mount_state": "unmounted"}
MOUNTED = {**READY, "state": "mounted", "mount_state": "mounted"}
EXPORT_ARGS = ("2026-08-01", "2026-08-01", ["sen66"], READY["identity"])


def test_failed_start_probe_discards_previous_success(monkeypatch):
    controller = UsbExportController("mock")
    controller.job = UsbExportJob("succeeded", identity=READY["identity"], request_id=1)
    probes = iter([READY, {"state": "error"}, READY])
    monkeypatch.setattr(controller, "status", lambda: next(probes))
    request_id = controller.snapshot()["request_id"]
    with pytest.raises(ValueError, match="usb_changed"):
        controller.start(*EXPORT_ARGS, request_id)
    restored = controller.snapshot()
    assert restored["export"] == {"state": "idle"}
    assert restored["closed_through"] >= request_id


def test_expired_new_request_discards_success_but_replay_keeps_newer_result(monkeypatch):
    controller = UsbExportController("mock")
    monkeypatch.setattr(controller, "status", lambda: READY)
    old = controller.snapshot()["request_id"]
    controller.job = UsbExportJob("succeeded", identity=READY["identity"], request_id=old - 1)
    now = old + usb_export.START_WINDOW_US
    monkeypatch.setattr(usb_export, "_request_time_us", lambda: now)
    with pytest.raises(ValueError, match="request_expired"):
        controller.start(*EXPORT_ARGS, old)
    assert controller.snapshot()["export"] == {"state": "idle"}
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    assert controller.start(*EXPORT_ARGS, now)
    controller.job.state = "succeeded"
    with pytest.raises(ValueError, match="request_expired"):
        controller.start(*EXPORT_ARGS, old)
    assert controller.job.state == "succeeded" and controller.job.request_id == now


@pytest.mark.parametrize("removed", [{"state": "not_present"}, {**READY, "identity": "b" * 64}])
def test_unmount_warning_survives_uncertain_probes_until_removal(monkeypatch, removed):
    controller = UsbExportController("mock")
    controller.job = UsbExportJob("failed", identity=READY["identity"], error_code="unmount_failed")
    probes = iter([MOUNTED, {"state": "error"}, {"state": "ambiguous"}, {"state": "identity_unavailable"},
                   MOUNTED, MOUNTED, removed, MOUNTED])
    monkeypatch.setattr(controller, "status", lambda: next(probes))
    for _ in range(5):
        assert controller.snapshot()["export"]["error_code"] == "unmount_failed"
    with pytest.raises(ValueError, match="unmount_failed"):
        controller.start(*EXPORT_ARGS)
    assert controller.snapshot()["export"] == {"state": "idle"}
    assert controller.snapshot()["export"] == {"state": "idle"}


@pytest.mark.parametrize("expired", [False, True])
def test_idle_poll_ahead_of_queued_start_cannot_release_a_live_request(monkeypatch, expired):
    controller = UsbExportController("mock")
    now = usb_export._request_time_us() + 1
    monkeypatch.setattr(usb_export, "_request_time_us", lambda: now)
    probing, release, submitted = threading.Event(), threading.Event(), threading.Event()

    def probe():
        if not probing.is_set():
            probing.set()
            assert release.wait(3)
        return READY

    def submit():
        submitted.set()
        return controller.start(*EXPORT_ARGS, request_id)

    monkeypatch.setattr(controller, "status", lambda: READY)
    monkeypatch.setattr(controller, "_run", lambda *_: None)
    request_id = controller.snapshot()["request_id"]
    monkeypatch.setattr(controller, "status", probe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        poll = pool.submit(controller.snapshot)
        assert probing.wait(3)
        post = pool.submit(submit)
        assert submitted.wait(3) and not post.done()
        now += usb_export.START_WINDOW_US if expired else 16_000_000
        release.set()
        idle = poll.result(timeout=3)
        assert idle["export"]["state"] == "idle"
        if expired:
            assert idle["closed_through"] >= request_id
            with pytest.raises(ValueError, match="request_expired"):
                post.result(timeout=3)
            assert controller.start(*EXPORT_ARGS, idle["request_id"])
        else:
            assert idle["closed_through"] < request_id
            assert post.result(timeout=3)
            assert controller.snapshot()["export"]["request_id"] == request_id
