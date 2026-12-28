"""Native Mesh control converges after loss/reordering without proxy MQTT sessions."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from omk_ble import main as ble_main
from omk_ble.models import DecodedAdvertisement
from omk_ble.node_registry import NodeRegistry
from omk_ble.registry import SensorRegistry
from omk_ble.service import BleManager

NODE = "020000000001"
OTHER = "020000000002"


class Publisher:
    def __init__(self):
        self.messages = []
        self.rc = 0
        self.before_publish = None
        self.connected = True
        self.published = True

    def is_connected(self):
        return self.connected

    def publish(self, topic, payload, **kwargs):
        if self.before_publish:
            self.before_publish(topic, payload)
        self.messages.append((topic, json.loads(payload) if payload else None, kwargs))
        return SimpleNamespace(rc=self.rc, is_published=lambda: self.published)


@pytest.fixture
def manager(tmp_path):
    clock = [datetime(2026, 11, 10, tzinfo=timezone.utc)]
    result = BleManager(SensorRegistry(tmp_path / "sensors.json"), Publisher(),
                        now_provider=lambda: clock[0], monotonic_provider=lambda: clock[0].timestamp(),
                        node_registry=NodeRegistry(tmp_path / "nodes.json"))
    result.clock = clock
    return result


def report(manager, *, node_id=NODE, kind="registration/status", revision=1, logical_id="sen66-001", retain=False, **fields):
    value = {"protocol_version": 2, "node_id": node_id, "revision": revision,
             "registration_state": "registered" if logical_id else "provisioned",
             "capabilities": 3, "connected_sensors": ["sen66"], "logical_id": logical_id,
             "boot_id": "0000000000000001", "seq": 1, "uptime_s": 30, **fields}
    manager.handle_node_mqtt(f"omk/node/{node_id}/{kind}", json.dumps(value).encode(), retain=retain)


def configs(manager):
    return [payload for topic, payload, _ in manager._mqtt.messages if topic.endswith("/config")]


def test_fresh_gateway_restores_node_owned_revision_without_retained_liveness(manager):
    report(manager, revision=17, retain=True)
    saved = manager.node_registry.list()[NODE]
    assert saved["revision"] == 17 and saved["logical_id"] == "sen66-001"
    assert not manager.node_list()[0]["online"]
    manager.request_node_registration(NODE, "sen66-002")
    assert configs(manager)[-1] == {"protocol_version": 2, "revision": 18, "logical_id": "sen66-002"}


def test_persist_before_publish_and_replay_after_gateway_broker_restart(manager):
    report(manager)
    def before(topic, payload):
        if topic.endswith("/config"):
            stored = manager.node_registry.list()[NODE]
            assert stored["desired_revision"] == 2
            assert stored["desired_logical_id"] == "sen66-002"
    manager._mqtt.before_publish = before
    manager._mqtt.rc = 4
    with pytest.raises(RuntimeError, match="pending"):
        manager.request_node_registration(NODE, "sen66-002")
    publisher = Publisher()
    restarted = BleManager(manager.registry, publisher, node_registry=NodeRegistry(manager.node_registry.path))
    restarted.mqtt_nodes_connected()
    assert configs(restarted)[-1]["revision"] == 2
    assert publisher.messages[0][2] == {"qos": 1, "retain": True}


def test_persistence_failure_sends_no_config(manager, monkeypatch):
    report(manager)
    before = list(manager._mqtt.messages)
    def fail(*args):
        raise RuntimeError("disk failure")
    monkeypatch.setattr(manager.node_registry, "_write", fail)
    with pytest.raises(RuntimeError, match="disk failure"):
        manager.request_node_registration(NODE, "sen66-002")
    assert manager._mqtt.messages == before


def test_corrupt_registry_is_not_silently_replaced(manager):
    manager.node_registry.path.write_text("{broken")
    with pytest.raises(RuntimeError, match="Cannot read"):
        manager.request_node_registration(NODE, "sen66-002")
    assert not manager._mqtt.messages
    assert manager.node_registry.path.read_text() == "{broken"


def test_root_change_replays_pending_then_matching_endpoint_snapshot_completes(manager):
    report(manager)
    manager.request_node_registration(NODE, "sen66-002")
    manager._mqtt.messages.clear()
    manager.clock[0] += timedelta(seconds=30)
    report(manager, kind="status", seq=4, uptime_s=120)  # New root forwards Node's old applied state.
    assert configs(manager)[-1]["revision"] == 2
    report(manager, kind="status", revision=2, logical_id="sen66-002", seq=5, uptime_s=150)
    saved = manager.node_registry.list()[NODE]
    assert saved["request_state"] == "registered" and saved["logical_id"] == "sen66-002"
    manager._mqtt.messages.clear()
    manager.mqtt_nodes_connected()
    assert not configs(manager)


def test_stale_ack_and_error_ack_cannot_complete_newer_request(manager):
    report(manager)
    manager.request_node_registration(NODE, "sen66-002")
    manager.request_node_registration(NODE, "sen66-003")
    report(manager, kind="registration/ack", revision=2, logical_id="sen66-002", result="applied")
    report(manager, kind="registration/ack", revision=3, logical_id="sen66-003", result="error")
    assert manager.node_registry.list()[NODE]["logical_id"] == "sen66-001"
    report(manager, kind="registration/ack", revision=3, logical_id="sen66-003", result="applied")
    before = manager.node_registry.list()[NODE]
    report(manager, kind="registration/ack", revision=2, logical_id="sen66-002", result="applied")
    assert manager.node_registry.list()[NODE] == before


def test_removal_is_persistent_tombstone_then_verified_cleanup(manager):
    report(manager, revision=4)
    manager.remove_node_registration(NODE)
    assert configs(manager)[-1] == {"protocol_version": 2, "revision": 5, "logical_id": None}
    report(manager, revision=4, retain=True)
    assert "logical_id" not in manager.node_registry.list()[NODE]
    assert configs(manager)[-1]["revision"] == 5
    report(manager, kind="registration/ack", revision=5, logical_id=None, result="applied")
    assert configs(manager)[-1] is None
    assert manager.node_registry.list()[NODE]["request_state"] == "removed"
    report(manager, revision=4, retain=True)
    assert "logical_id" not in manager.node_registry.list()[NODE]


def test_late_cleanup_cannot_erase_newer_desired_config(manager):
    report(manager)
    manager.remove_node_registration(NODE)
    report(manager, revision=2, logical_id=None)
    manager.request_node_registration(NODE, "new-name")
    manager._mqtt.messages.clear()
    report(manager, kind="registration/ack", revision=2, logical_id=None, result="applied")
    assert None not in configs(manager)
    assert manager.node_registry.list()[NODE]["desired_logical_id"] == "new-name"


@pytest.mark.parametrize("legacy", [{"registration_revoked": True}, {"requested_logical_id": "new-name"}])
def test_old_registry_intent_migrates_above_endpoint_revision(manager, legacy):
    manager.node_registry.update(NODE, logical_id="old-name", **legacy)
    report(manager, revision=9, logical_id="old-name")
    assert configs(manager)[-1]["revision"] == 10
    assert configs(manager)[-1]["logical_id"] == legacy.get("requested_logical_id")


def test_physical_clear_supersedes_completed_request_but_not_pending_request(manager):
    report(manager)
    manager.request_node_registration(NODE, "new-name")
    report(manager, revision=2, logical_id="new-name")
    report(manager, revision=3, logical_id=None)
    assert "logical_id" not in manager.node_registry.list()[NODE]
    manager.request_node_registration(NODE, "another-name")
    report(manager, revision=5, logical_id=None)
    assert configs(manager)[-1] == {"protocol_version": 2, "revision": 6, "logical_id": "another-name"}


def test_duplicate_logical_id_is_rejected(manager):
    report(manager)
    report(manager, node_id=OTHER, logical_id=None)
    with pytest.raises(ValueError, match="already assigned"):
        manager.request_node_registration(OTHER, "sen66-001")
    report(manager, node_id=OTHER, logical_id="sen66-001")
    assert "logical_id" not in manager.node_registry.list()[OTHER]


@pytest.mark.parametrize("fields", [{"protocol_version": 1}, {"revision": -1}, {"revision": True},
                                     {"revision": 2**32}, {"logical_id": "bad/id"}, {"node_id": OTHER}])
def test_invalid_state_does_not_change_registry(manager, fields):
    report(manager)
    before = manager.node_registry.list()
    if "node_id" in fields:
        value = {"protocol_version": 2, "node_id": OTHER, "revision": 1}
        manager.handle_node_mqtt(f"omk/node/{NODE}/status", json.dumps(value).encode())
    else:
        report(manager, **fields)
    assert manager.node_registry.list() == before


def test_heartbeat_expiry_retained_replay_duplicate_and_old_boot_are_not_liveness(manager):
    report(manager)
    report(manager, kind="status", retain=True)
    assert not manager.node_list()[0]["online"]
    report(manager, kind="status")
    assert manager.node_list()[0]["online"]
    manager.clock[0] += timedelta(seconds=119)
    assert manager.node_list()[0]["online"]
    report(manager, kind="status")  # duplicate must not extend deadline
    manager.clock[0] += timedelta(seconds=1)
    manager.refresh_node_availability()
    assert not manager.node_list()[0]["online"]
    assert manager._mqtt.messages[-1][1]["status"] == "offline"
    report(manager, kind="status", boot_id="0000000000000002", seq=0, uptime_s=1)
    assert manager.node_list()[0]["online"]
    manager.clock[0] += timedelta(seconds=120)
    report(manager, kind="status", seq=2, uptime_s=60)  # retired boot after root change
    assert not manager.node_list()[0]["online"]
    assert manager.node_registry.list()[NODE]["heartbeat_boot_id"] == "0000000000000002"


def test_root_lwt_never_fans_out_and_stream_sequences_are_independent(manager):
    report(manager, kind="status", seq=100)
    telemetry = {"protocol_version": 2, "node_id": NODE, "revision": 1, "boot_id": "0000000000000001",
                 "seq": 1, "device_id": "sen66-001", "meta": {"seq": 10}}
    manager.clock[0] += timedelta(seconds=100)
    manager.handle_sen66_mqtt(f"omk-relay/{NODE}/sen66/raw", json.dumps(telemetry).encode())
    manager.handle_node_mqtt("omk-mesh/root/status", b'{"status":"offline"}')
    manager.clock[0] += timedelta(seconds=100)
    assert manager.node_list()[0]["online"]
    manager.handle_sen66_mqtt(f"omk-relay/{NODE}/sen66/raw", json.dumps(telemetry).encode())
    manager.clock[0] += timedelta(seconds=20)
    assert not manager.node_list()[0]["online"]


def test_revision_exhaustion_fails_before_publish(manager):
    report(manager, revision=2**32-1)
    before = list(manager._mqtt.messages)
    with pytest.raises(RuntimeError, match="exhausted"):
        manager.request_node_registration(NODE, "next-name")
    assert manager._mqtt.messages == before


def test_rename_cleans_old_retained_availability_and_survives_cleanup_failure(manager):
    report(manager, kind="status")
    manager.request_node_registration(NODE, "sen66-002")
    manager._mqtt.rc = 4
    report(manager, kind="registration/ack", revision=2, logical_id="sen66-002", result="applied")
    assert manager.node_registry.list()[NODE]["retired_logical_ids"] == ["sen66-001"]
    manager._mqtt.rc = 0
    manager._mqtt.messages.clear()
    manager.refresh_node_availability()
    assert ("omk/sen66-001/status", None, {"qos": 0, "retain": True}) in manager._mqtt.messages
    assert manager.node_registry.list()[NODE]["retired_logical_ids"] == []
    assert manager._mqtt.messages[-1][1]["device_id"] == "sen66-002"


def test_retired_boot_rejected_across_streams_and_gateway_restart(manager):
    report(manager, kind="status", boot_id="0000000000000001")
    report(manager, kind="status", boot_id="0000000000000002")
    restarted = BleManager(manager.registry, manager._mqtt, now_provider=lambda: manager.clock[0],
                          node_registry=NodeRegistry(manager.node_registry.path))
    manager.clock[0] += timedelta(seconds=120)
    telemetry = {"protocol_version": 2, "node_id": NODE, "revision": 1,
                 "boot_id": "0000000000000001", "seq": 10, "device_id": "sen66-001"}
    restarted.handle_sen66_mqtt(f"omk-relay/{NODE}/sen66/raw", json.dumps(telemetry).encode())
    assert not restarted.node_list()[0]["online"]


def test_main_subscribes_heartbeat_and_propagates_retained_flag(manager, monkeypatch):
    monkeypatch.setattr(ble_main, "manager", manager)
    subscriptions = []
    client = SimpleNamespace(subscribe=lambda topic, **kw: subscriptions.append((topic, kw)))
    ble_main._on_mqtt_connect(client, None, None, 0, None)
    assert ("omk/node/+/status", {"qos": 0}) in subscriptions
    value = {"protocol_version": 2, "node_id": NODE, "revision": 1, "logical_id": "sen66-001",
             "registration_state": "registered", "capabilities": 3, "connected_sensors": [],
             "boot_id": "0000000000000001", "seq": 1, "uptime_s": 30}
    ble_main._on_mqtt_message(client, None, SimpleNamespace(topic=f"omk/node/{NODE}/status",
                               payload=json.dumps(value).encode(), retain=True))
    assert manager.node_list() == []
    ble_main._on_mqtt_message(client, None, SimpleNamespace(topic=f"omk/node/{NODE}/status",
                               payload=json.dumps(value).encode(), retain=False))
    assert manager.node_list()[0]["online"]


def test_pending_config_retries_without_new_heartbeat_or_broker_reconnect(manager):
    report(manager)
    manager.request_node_registration(NODE, "new-name")
    # Broker accepted, but Root-to-Node delivery was lost; there is no ACK.
    desired = configs(manager)[-1]
    manager._mqtt.messages.clear()
    manager.clock[0] += timedelta(seconds=5)
    manager.retry_pending_node_configs()
    assert configs(manager) == [desired]
    report(manager, revision=2, logical_id="new-name")
    manager._mqtt.messages.clear()
    manager.retry_pending_node_configs()
    assert configs(manager) == []


def test_revoked_owner_reserves_name_until_applied_then_rejects_delayed_state(manager):
    report(manager, kind="status")
    manager.remove_node_registration(NODE)
    report(manager, node_id=OTHER, logical_id=None)
    with pytest.raises(ValueError, match="already assigned"):
        manager.request_node_registration(OTHER, "sen66-001")
    manager.clock[0] += timedelta(seconds=5)
    report(manager, kind="status", seq=2, uptime_s=60)
    assert configs(manager)[-1] == {"protocol_version": 2, "revision": 2, "logical_id": None}
    report(manager, kind="registration/ack", revision=2, logical_id=None, result="applied")
    manager.request_node_registration(OTHER, "sen66-001")
    report(manager, node_id=OTHER, revision=2)
    manager._mqtt.messages.clear()
    # A delayed report from the old Root must never resurrect its old owner.
    report(manager, revision=1, retain=True)
    assert "logical_id" not in manager.node_registry.list()[NODE]
    assert manager.node_registry.list()[OTHER]["logical_id"] == "sen66-001"


def test_v1_discovery_and_v2_heartbeat_share_one_physical_node(manager):
    from omk_ble.omk_node import decode, OMK_NODE_SERVICE_UUID
    observation = decode(-42, {OMK_NODE_SERVICE_UUID: bytes([1, 1, 0, 3]) + bytes.fromhex(NODE)},
                         manager.clock[0].isoformat(), "02:00:00:00:00:aa")
    manager.record_advertisement(observation)
    assert len(manager.node_list()) == 1  # Discovery precedes the first versioned Node report.
    report(manager, kind="status")
    nodes = manager.node_list()
    assert len(nodes) == 1
    assert nodes[0]["node_id"] == NODE and nodes[0]["logical_id"] == "sen66-001"
    assert nodes[0]["ble_address"] == "02:00:00:00:00:aa" and nodes[0]["online"]


def test_relay_liveness_tracks_origin_node_not_forwarding_root(manager):
    report(manager, kind="registration/status")
    report(manager, node_id=OTHER, kind="registration/status", logical_id="root-node")
    raw = {"protocol_version": 2, "revision": 1, "node_id": NODE,
           "relay_node_id": NODE, "boot_id": "0000000000000001", "seq": 10,
           "ble_address": "020000000040", "rssi": -40,
           "manufacturer_data": [{"company_id": 0x0969, "data": "020000000040"}],
           "service_data": []}
    manager.handle_relay_mqtt(f"omk-relay/{NODE}/ble/raw", json.dumps(raw).encode())
    nodes = {node["node_id"]: node for node in manager.node_list()}
    assert nodes[NODE]["online"] and not nodes[OTHER]["online"]
    previous = manager.node_registry.list()
    raw["node_id"] = OTHER
    raw["seq"] = 11
    manager.handle_relay_mqtt(f"omk-relay/{NODE}/ble/raw", json.dumps(raw).encode())
    assert manager.node_registry.list() == previous


def sen66(manager, node_id=NODE, revision=1, logical_id="sen66-001", seq=1, **kwargs):
    value = {"protocol_version": 2, "node_id": node_id, "revision": revision,
             "device_id": logical_id, "boot_id": "0000000000000001", "seq": seq,
             "temperature_celsius": 23.5, "co2_ppm": 600}
    raw = json.dumps(value).encode()
    manager.handle_sen66_mqtt(f"omk-relay/{node_id}/sen66/raw", raw, **kwargs)
    return value


def measurements(manager):
    return [(topic, payload, flags) for topic, payload, flags in manager._mqtt.messages
            if topic.startswith("omk/") and topic.endswith("/sen66")]


@pytest.fixture
def meter(manager):
    candidate = DecodedAdvertisement("switchbot:020000000040", "switchbot", "temperature_humidity_sensor",
                                     "environment", -40, manager.clock[0].isoformat(),
                                     {"temperature_c": 30, "relative_humidity_percent": 50})
    manager.scanning = True
    manager.record_advertisement(candidate)
    return ble_main.RegisterRequest(device_key=candidate.device_key, sensor_id="th-001", display_name="温湿度計")


def test_sensor_id_checks_current_pending_and_reserved_node_names(manager, meter, monkeypatch):
    monkeypatch.setattr(ble_main, "manager", manager)
    report(manager, logical_id="th-001")
    manager.request_node_registration(NODE, "th-002")
    manager.request_node_registration(NODE, "th-003")
    assert manager.suggested_sensor_id(meter.device_key) == "th-004"
    for name in ("th-001", "th-002", "th-003"):
        with pytest.raises(HTTPException) as error:
            ble_main.register(meter.model_copy(update={"sensor_id": name}))
        assert error.value.status_code == 400 and "Logical ID" in error.value.detail
    assert not manager.registry.list()
    manager.remove_node_registration(NODE)
    assert manager.suggested_sensor_id(meter.device_key) == "th-004"
    report(manager, kind="registration/ack", revision=4, logical_id=None, result="applied")
    assert manager.suggested_sensor_id(meter.device_key) == "th-001"


def test_sensor_and_node_renames_reject_other_registry_but_allow_measurements(manager, meter, monkeypatch):
    monkeypatch.setattr(ble_main, "manager", manager)
    ble_main.register(meter)
    report(manager, logical_id=None)

    def reject_node_id():
        before = manager.node_registry.list(), configs(manager)
        with pytest.raises(HTTPException) as error:
            ble_main.register_node(NODE, ble_main.NodeRegistrationRequest(logical_id=meter.sensor_id))
        assert error.value.status_code == 400 and "BLEセンサ" in error.value.detail
        assert (manager.node_registry.list(), configs(manager)) == before

    reject_node_id()
    manager.request_node_registration(NODE, "sen66-001")
    report(manager, kind="registration/ack", logical_id="sen66-001", revision=2, result="applied")
    reject_node_id()
    update = ble_main.UpdateSensorRequest(sensor_id="sen66-001", display_name="寝室", enabled=True)
    with pytest.raises(HTTPException) as error:
        ble_main.update_sensor(meter.device_key, update)
    assert error.value.status_code == 400 and "Logical ID" in error.value.detail
    assert manager.registry.list()[0].sensor_id == meter.sensor_id
    manager.record_advertisement(manager.observations[meter.device_key])
    sen66(manager, revision=2)
    assert [(topic, payload["device_id"]) for topic, payload, _ in manager._mqtt.messages
            if topic.endswith(("/sen66", "/environment"))] == [
        ("omk/th-001/environment", "th-001"), ("omk/sen66-001/sen66", "sen66-001")]


@pytest.mark.parametrize("rename_node", [True, False])
def test_existing_duplicate_warns_and_can_be_resolved(manager, meter, rename_node):
    manager.register(meter.model_dump())
    manager.node_registry.update(NODE, protocol_version=2, revision=1, logical_id=meter.sensor_id,
                                 registration_state="registered")
    before = manager.registry.path.read_bytes(), manager.node_registry.path.read_bytes()
    restarted = BleManager(manager.registry, Publisher(), node_registry=manager.node_registry)
    restarted.mqtt_nodes_connected()
    assert restarted.registered_list()[0]["logical_id_conflict"]
    assert (manager.registry.path.read_bytes(), manager.node_registry.path.read_bytes()) == before
    report(restarted, kind="status", logical_id=meter.sensor_id)
    assert restarted.node_registry.list()[NODE]["heartbeat_seq"] == 1
    edit = {**meter.model_dump(), "display_name": "寝室"}
    assert restarted.update_registered_sensor(meter.device_key, edit).display_name == "寝室"
    if rename_node:
        restarted.request_node_registration(NODE, "sen66-002")
        report(restarted, revision=2, logical_id="sen66-002")
    else:
        restarted.update_registered_sensor(meter.device_key, {**edit, "sensor_id": "th-002"})
    assert not restarted.registered_list()[0].get("logical_id_conflict")


def test_restored_node_cannot_adopt_disabled_ble_sensor_id(manager, meter):
    manager.register({**meter.model_dump(), "enabled": False})
    report(manager, logical_id=meter.sensor_id, retain=True)
    assert NODE not in manager.node_registry.list()
    report(manager, logical_id=None)
    with pytest.raises(ValueError, match="BLEセンサ"):
        manager.request_node_registration(NODE, meter.sensor_id)


@pytest.mark.parametrize("field", ["requested_logical_id", "desired_logical_id", "reserved_logical_ids"])
def test_pending_node_id_blocks_ble_rename(manager, meter, field):
    manager.register(meter.model_dump())
    manager.node_registry.update(NODE, **{field: ["th-002"] if field == "reserved_logical_ids" else "th-002"})
    with pytest.raises(ValueError, match="予約中"):
        manager.update_registered_sensor(meter.device_key, {**meter.model_dump(), "sensor_id": "th-002"})
    assert manager.registry.list()[0].sensor_id == meter.sensor_id


def test_unreadable_node_registry_keeps_sensor_visible_but_blocks_rename(manager, meter):
    manager.register(meter.model_dump())
    manager.node_registry.path.write_text("{broken")
    assert manager.registered_list()[0]["sensor_id"] == meter.sensor_id
    with pytest.raises(RuntimeError, match="Cannot read"):
        manager.update_registered_sensor(meter.device_key, {**meter.model_dump(), "sensor_id": "th-002"})
    assert manager.registry.list()[0].sensor_id == meter.sensor_id


def test_simultaneous_node_and_sensor_requests_have_one_winner(manager, meter):
    report(manager, logical_id=None)
    barrier = Barrier(2)

    def attempt(register):
        barrier.wait(timeout=5)
        try:
            register()
        except ValueError as error:
            assert "使用中" in str(error)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        node = pool.submit(attempt, lambda: manager.request_node_registration(NODE, meter.sensor_id))
        sensor = pool.submit(attempt, lambda: manager.register(meter.model_dump()))
        assert node.result() != sensor.result()
    assert bool(manager.registry.list()) != bool(manager.node_registry.list()[NODE].get("requested_logical_id"))


def test_reassignment_filters_delayed_root_outbox_before_all_public_subscribers(manager):
    report(manager)
    expected = sen66(manager)
    assert measurements(manager) == [("omk/sen66-001/sen66", expected, {"qos": 0, "retain": False})]
    manager.remove_node_registration(NODE)  # Node absent; revocation is not applied.
    report(manager, node_id=OTHER, logical_id=None)
    with pytest.raises(ValueError, match="already assigned"):
        manager.request_node_registration(OTHER, "sen66-001")
    manager._mqtt.messages.clear()
    sen66(manager, seq=2)
    assert not measurements(manager)
    # Lost ACK is resolved by a matching state forwarded by a replacement Root.
    report(manager, kind="status", revision=2, logical_id=None, seq=3, uptime_s=60)
    manager.request_node_registration(OTHER, "sen66-001")
    report(manager, node_id=OTHER, revision=2)
    manager._mqtt.messages.clear()
    sen66(manager, seq=4)  # Old Root/SDK backlog, received after ID reuse.
    new = sen66(manager, node_id=OTHER, revision=2)
    assert measurements(manager) == [("omk/sen66-001/sen66", new, {"qos": 0, "retain": False})]
    # The gateway restarts with the same authoritative ownership/revisions.
    restarted = BleManager(manager.registry, Publisher(), node_registry=NodeRegistry(manager.node_registry.path))
    sen66(restarted, seq=5)
    sen66(restarted, node_id=OTHER, revision=1, seq=2)
    sen66(restarted, node_id=OTHER, revision=2, seq=2, retain=True)
    assert not measurements(restarted)
    sen66(restarted, node_id=OTHER, revision=2, seq=2)
    assert len(measurements(restarted)) == 1


def test_superseded_names_remain_reserved_across_restart_until_latest_apply(manager):
    report(manager)
    report(manager, node_id=OTHER, logical_id=None)
    manager.request_node_registration(NODE, "second")
    manager.request_node_registration(NODE, "third")
    manager.remove_node_registration(NODE)
    restarted = BleManager(manager.registry, Publisher(), node_registry=NodeRegistry(manager.node_registry.path))
    for name in ("sen66-001", "second", "third"):
        with pytest.raises(ValueError, match="already assigned"):
            restarted.request_node_registration(OTHER, name)
    report(restarted, kind="registration/ack", revision=2, logical_id="second", result="applied")
    assert set(restarted.node_registry.list()[NODE]["reserved_logical_ids"]) == {"sen66-001", "second", "third"}
    report(restarted, kind="registration/ack", revision=4, logical_id=None, result="applied")
    assert restarted.node_registry.list()[NODE]["reserved_logical_ids"] == []
    restarted.request_node_registration(OTHER, "second")


def test_reusing_name_on_same_node_rejects_earlier_registration_generation(manager):
    report(manager)
    manager.remove_node_registration(NODE)
    report(manager, revision=2, logical_id=None)
    manager.request_node_registration(NODE, "sen66-001")
    report(manager, revision=3)
    manager._mqtt.messages.clear()
    sen66(manager, revision=1, seq=100)
    assert not measurements(manager)
    sen66(manager, revision=3, seq=101)
    assert len(measurements(manager)) == 1


def test_raw_sen66_dispatch_and_public_topic_does_not_loop(manager, monkeypatch):
    report(manager)
    monkeypatch.setattr(ble_main, "manager", manager)
    subscriptions = []
    client = SimpleNamespace(subscribe=lambda topic, **kw: subscriptions.append(topic))
    ble_main._on_mqtt_connect(client, None, None, 0, None)
    assert {"omk-relay/+/sen66/raw", "omk/+/sen66", "omk-relay/+/ble/raw"} <= set(subscriptions)
    value = sen66(manager)
    manager._mqtt.messages.clear()
    value["seq"] += 1
    ble_main._on_mqtt_message(client, None, SimpleNamespace(topic=f"omk-relay/{NODE}/sen66/raw",
                              payload=json.dumps(value).encode(), retain=False))
    assert len(measurements(manager)) == 1
    before_echo = manager.node_registry.list()
    manager.clock[0] += timedelta(seconds=1)
    ble_main._on_mqtt_message(client, None, SimpleNamespace(topic="omk/sen66-001/sen66",
                              payload=json.dumps(value).encode(), retain=False))
    assert len(measurements(manager)) == 1
    assert manager.node_registry.list() == before_echo


def test_disconnected_periodic_retry_never_grows_real_paho_outbox(manager):
    import paho.mqtt.client as mqtt
    report(manager)
    manager._mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    manager._mqtt.max_queued_messages_set(64)
    manager.request_node_registration(NODE, "second")
    for _ in range(1000):
        manager.clock[0] += timedelta(seconds=5)
        manager.retry_pending_node_configs()
    manager.request_node_registration(NODE, "latest")
    assert len(manager._mqtt._out_messages) == 0
    manager._mqtt = Publisher()
    manager.mqtt_nodes_connected()
    assert configs(manager) == [{"protocol_version": 2, "revision": 3, "logical_id": "latest"}]
    assert ble_main.client.max_queued_messages == 64


def test_inflight_and_recent_same_revision_are_not_republished(manager):
    report(manager)
    manager._mqtt.published = False
    manager.request_node_registration(NODE, "new-name")
    manager._mqtt.messages.clear()
    for _ in range(20):
        manager.clock[0] += timedelta(seconds=5)
        manager.retry_pending_node_configs()
    assert not configs(manager)  # Paho already owns this unacknowledged publish.
    manager._mqtt.published = True
    manager.retry_pending_node_configs()
    assert len(configs(manager)) == 1
    manager.retry_pending_node_configs()
    report(manager, kind="status", seq=2, uptime_s=60)
    assert len(configs(manager)) == 1  # Heartbeat and timer share the same throttle.
    manager.clock[0] += timedelta(seconds=5)
    manager.retry_pending_node_configs()
    assert len(configs(manager)) == 2  # Broker ACK is not a Mesh endpoint ACK.


def test_queue_full_leaves_latest_intent_pending_until_retry(manager):
    import paho.mqtt.client as mqtt
    report(manager)
    manager._mqtt.rc = mqtt.MQTT_ERR_QUEUE_SIZE
    with pytest.raises(RuntimeError, match="pending"):
        manager.request_node_registration(NODE, "latest")
    assert manager.node_registry.list()[NODE]["desired_logical_id"] == "latest"
    manager._mqtt.rc = 0
    manager.retry_pending_node_configs()
    assert configs(manager)[-1]["logical_id"] == "latest"


def deployed_sample(**changes):
    return {
        "protocol_version": 2, "node_id": "9490b46aee0d", "device_id": "sen66-002",
        "boot_id": "e7bbbce23b60ee1e", "seq": 1329, "revision": 0,
        "uptime_ms": 13290000, "temperature_celsius": 22.5, "co2_ppm": 603,
        "nox_index": None, "meta": {"boot_id": "e7bbbce23b60ee1e", "seq": 1329},
        **changes,
    }


def test_revision_zero_requires_registration_and_preserves_deployed_bytes(manager, monkeypatch):
    sample = deployed_sample()
    raw = json.dumps(sample, indent=1).encode()
    node_id = sample["node_id"]
    topic = f"omk-relay/{node_id}/sen66/raw"
    manager.handle_sen66_mqtt(topic, raw)
    assert not measurements(manager)
    manager.node_registry.update(node_id, protocol_version=1, registration_state="registered",
                                 logical_id="sen66-002", operator_note="keep")
    manager.handle_sen66_mqtt(topic, raw)
    assert not measurements(manager)  # A matching legacy name supplies no revision.
    report(manager, node_id=node_id, kind="status", logical_id="sen66-002", revision=0, boot_id=sample["boot_id"])
    published = []
    monkeypatch.setattr(manager._mqtt, "publish", lambda *args, **flags: published.append((args, flags)))
    manager.handle_sen66_mqtt(topic, raw)
    manager.handle_sen66_mqtt(topic, raw)
    assert published == [(("omk/sen66-002/sen66", raw), {"qos": 0, "retain": False})]
    assert manager.node_registry.list()[node_id]["operator_note"] == "keep"
    manager = BleManager(manager.registry, Publisher(), node_registry=NodeRegistry(manager.node_registry.path))
    manager.handle_sen66_mqtt(topic, raw)
    manager.handle_sen66_mqtt(topic, json.dumps(deployed_sample(seq=1328)).encode())
    assert not measurements(manager)
    manager.handle_sen66_mqtt(topic, json.dumps(deployed_sample(seq=1330)).encode())
    assert [value["seq"] for _, value, _ in measurements(manager)] == [1330]


@pytest.mark.parametrize("changes", [
    {"node_id": NODE}, {"device_id": "sen66-001"}, {"device_id": "bad/id"},
    {"revision": 1}, {"revision": False}, {"revision": None},
    {"protocol_version": 1}, {"protocol_version": 2.0},
    {"boot_id": "short"}, {"boot_id": None}, {"boot_id": "g" * 16},
    {"seq": -1}, {"seq": 2**32}, {"seq": True}, {"seq": None},
])
def test_invalid_raw_does_not_publish_or_consume_sequence(manager, changes):
    node_id = deployed_sample()["node_id"]
    report(manager, node_id=node_id, revision=0, logical_id="sen66-002", retain=True)
    before = manager.node_registry.list()
    manager.handle_sen66_mqtt(f"omk-relay/{node_id}/sen66/raw", json.dumps(deployed_sample(**changes)).encode())
    assert not measurements(manager)
    assert manager.node_registry.list() == before


def test_legacy_control_cannot_overwrite_native_registration(manager):
    report(manager)
    before = manager.node_registry.list()
    for suffix, state in (("status", "provisioned"), ("ack", "registered")):
        legacy = {"protocol_version": 1, "node_id": NODE, "registration_state": state,
                  "logical_id": "another-id", "capabilities": 3, "connected_sensors": []}
        manager.handle_node_mqtt(f"omk/node/{NODE}/registration/{suffix}", json.dumps(legacy).encode(), retain=True)
    assert manager.node_registry.list() == before


def test_relay_new_boot_retires_sen66_boot_and_sequence_wraps(manager):
    report(manager)
    sen66(manager, seq=2**32-1)
    sen66(manager, seq=0)
    sen66(manager, seq=2**32-1)
    assert [value["seq"] for _, value, _ in measurements(manager)] == [2**32-1, 0]
    relay = {"protocol_version": 2, "node_id": NODE, "relay_node_id": NODE, "revision": 1,
             "boot_id": "0000000000000002", "seq": 1, "ble_address": "020000000004", "rssi": -42,
             "manufacturer_data": [{"company_id": 2409, "data": "020000000004f40304992c"}], "service_data": []}
    manager.handle_relay_mqtt(f"omk-relay/{NODE}/ble/raw", json.dumps(relay).encode())
    sen66(manager, seq=1)
    assert len(measurements(manager)) == 2


def test_ble_allowlist_reconciles_from_disk_on_live_heartbeat(manager):
    import zlib
    from omk_ble.models import RegisteredSensor
    key = "020000000042"
    sensor = RegisteredSensor("switchbot:" + key, "th-1", "environment", "switchbot",
                              "temperature_humidity_sensor", "", "", True)
    manager.registry.register(sensor)
    digest = zlib.crc32(key.encode("ascii"))
    report(manager, kind="status", is_root=False, ble_digest=None)
    assert configs(manager) == [{"boot_id": "0000000000000001", "ids": key}]
    report(manager, kind="status", is_root=False, ble_digest=digest, seq=2)
    assert len(configs(manager)) == 1
    manager.update_registered_sensor(sensor.device_key, {**sensor.as_dict(), "enabled": False})
    assert configs(manager)[-1]["ids"] == ""
    # Simulate a lost downlink and a new MQTT connection.
    manager.mqtt_nodes_connected()
    report(manager, kind="status", is_root=False, ble_digest=digest, seq=3)
    assert configs(manager)[-1]["ids"] == "" and len(configs(manager)) == 3
    restarted = BleManager(manager.registry, Publisher(), node_registry=manager.node_registry)
    report(restarted, kind="status", is_root=False, ble_digest=0, seq=4)
    assert not configs(restarted)
    report(restarted, kind="status", is_root=False, ble_digest=None, boot_id="0000000000000002")
    assert configs(restarted) == [{"boot_id": "0000000000000002", "ids": ""}]


@pytest.mark.parametrize("kind,model,md,sd", [
    ("motion", "motion_sensor", "376c0001", "734064000002"),
    ("contact", "contact_sensor", "705c00530051c1", "64006401068f053d81"),
])
def test_batch_state_order_duplicate_peers_age_and_revocation(manager, kind, model, md, sd):
    from omk_ble.models import RegisteredSensor
    manager.clock[0] = datetime.fromisoformat("2026-12-01T15:00:05.123+00:00")
    key = "020000000040"
    sensor = RegisteredSensor("switchbot:" + key, "test-1", kind, "switchbot", model, "", "", True)
    manager.registry.register(sensor)
    active = key + md
    idle = key + md[:2] + ("2c" if kind == "motion" else "4c") + md[4:]
    rows = [[key, -40, age, data, sd] for age, data in [(30_000, active), (10_050, idle), (1000, active)]]

    def send(peer, seq, observations=rows, size=None):
        value = {"protocol_version": 2, "node_id": peer, "relay_node_id": peer, "revision": 0,
                 "boot_id": "0123456789abcdef", "seq": seq, "batch_v": 1, "rows": observations}
        raw = json.dumps(value, separators=(",", ":")).encode()
        manager.handle_relay_mqtt(f"omk-relay/{peer}/ble/raw", raw.ljust(size or len(raw)))

    send(NODE, 1, [[key, -40, 30_001, active, sd]])
    assert not manager._mqtt.messages
    send(NODE, 1, size=1025)
    assert not manager._mqtt.messages
    send(NODE, 1, size=1024)
    published = manager._mqtt.messages
    assert [p[kind + "_state"] for _, p, _ in published] == [1, 0, 1]
    assert [p["measured_at"] for _, p, _ in published] == [
        "2026-12-01T23:59:35.123+09:00", "2026-12-01T23:59:55.073+09:00", "2026-12-02T00:00:04.123+09:00"]
    assert manager.registered_list()[0]["latest"]["received_at"] == "2026-12-02T00:00:05.123+09:00"
    send(NODE, 1)
    manager.clock[0] += timedelta(seconds=3)
    # Older transitions received later from another Node cannot roll back state.
    send(OTHER, 1, [[key, -40, 5000, idle, sd]])
    assert len(published) == 3

    send(NODE, 2, [[key, -40, 0, idle, sd]])
    assert published[-1][1]["measured_at"] == "2026-12-02T00:00:08.123+09:00"
    manager.clock[0] += timedelta(seconds=6)
    # Only B saw open/motion five seconds after A's closed/idle, then closed/idle.
    send(OTHER, 2, [[key, -40, 1000, active, sd], [key, -40, 0, idle, sd]])
    assert [p[kind + "_state"] for _, p, _ in published] == [1, 0, 1, 0, 1, 0]
    manager.update_registered_sensor(sensor.device_key, {**sensor.as_dict(), "enabled": False})
    send(NODE, 3)
    assert len(published) == 6
    manager.delete_registered_sensor(sensor.device_key)
    send(OTHER, 3)
    assert len(published) == 6


def test_batch_direct_freshness_uses_arrival_clock(manager):
    from omk_ble.models import RegisteredSensor
    from omk_ble.switchbot import decode
    key = "020000000040"
    sensor = RegisteredSensor("switchbot:" + key, "th-1", "environment", "switchbot",
                              "temperature_humidity_sensor", "", "", True)
    manager.registry.register(sensor)
    md = key + "3903069838"
    manager.record_advertisement(decode(key, -50, {0x0969: bytes.fromhex(md)}, {},
                                        manager.clock[0].isoformat(), sensor.model))
    value = {"protocol_version": 2, "node_id": NODE, "relay_node_id": NODE, "boot_id": "0000000000000001",
             "seq": 1, "revision": 0, "batch_v": 1, "rows": [[key,-50,9000,md,""]]}
    topic = f"omk-relay/{NODE}/ble/raw"
    manager.clock[0] += timedelta(milliseconds=29999)
    manager.handle_relay_mqtt(topic, json.dumps(value).encode())
    assert len(manager._mqtt.messages) == 1
    manager.clock[0] += timedelta(milliseconds=1)
    value["seq"] += 1
    manager.handle_relay_mqtt(topic, json.dumps(value).encode())
    assert [p["source"] for _, p, _ in manager._mqtt.messages] == ["direct", "relay"]


def test_incomplete_or_oversized_ble_list_does_not_interrupt_heartbeat(manager, caplog):
    from omk_ble.models import RegisteredSensor
    sensors = [RegisteredSensor(f"switchbot:{i:012x}", f"th-{i}", "environment", "switchbot",
                               "temperature_humidity_sensor", "", "", True).as_dict() for i in range(65)]
    for seq, contents in enumerate([json.dumps({"sensors": sensors}), "[]"], start=1):
        manager.registry.path.write_text(contents)
        report(manager, kind="status", is_root=False, ble_digest=None, seq=seq)
        assert not configs(manager)
        assert manager.node_registry.list()[NODE]["heartbeat_seq"] == seq
    assert "65 enabled SwitchBot devices (limit 64)" in caplog.text
    manager.registry.path.write_text(json.dumps({"sensors": sensors[:64]}))
    report(manager, kind="status", is_root=False, ble_digest=None, seq=3)
    [snapshot] = configs(manager)
    assert len(snapshot["ids"]) == 64 * 12 and len(json.dumps(snapshot)) < 1024


def test_switchbot_registration_and_activation_limit(manager, monkeypatch):
    from omk_ble.models import RegisteredSensor

    monkeypatch.setattr(ble_main, "manager", manager)
    sensors = [RegisteredSensor(f"switchbot:{i:012x}", f"th-{i}", "environment", "switchbot",
                                "temperature_humidity_sensor", "", "", True).as_dict() for i in range(63)]
    manager.registry.path.write_text(json.dumps({"sensors": sensors}))
    report(manager, kind="status", is_root=False, ble_digest=None)
    for i in (63, 64):
        key = f"switchbot:{i:012x}"
        manager.setup_candidates[key] = DecodedAdvertisement(key, "switchbot", "temperature_humidity_sensor",
                                                             "environment", -40, manager.clock[0].isoformat())
        manager._setup_candidate_order.append(key)
        request = ble_main.RegisterRequest(device_key=key, sensor_id=f"th-{i}", display_name=f"Sensor {i}")
        if i == 63:
            assert ble_main.register(request)["enabled"]
            assert len(configs(manager)[-1]["ids"]) == 64 * 12
        else:
            before = manager.registry.path.read_bytes()
            with pytest.raises(HTTPException) as error:
                ble_main.register(request)
            assert error.value.status_code == 400 and manager.registry.path.read_bytes() == before
            assert ble_main.register(request.model_copy(update={"enabled": False}))["enabled"] is False

    update = ble_main.UpdateSensorRequest(sensor_id="renamed", display_name="Renamed", enabled=True)
    before = manager.registry.path.read_bytes()
    with pytest.raises(HTTPException) as error:
        ble_main.update_sensor(key, update)
    assert error.value.status_code == 400 and manager.registry.path.read_bytes() == before
    ble_main.update_sensor(sensors[0]["device_key"], ble_main.UpdateSensorRequest(
        sensor_id="th-0", display_name="Disabled", enabled=False))
    assert ble_main.update_sensor(key, update)["enabled"]
    assert len(configs(manager)[-1]["ids"]) == 64 * 12
