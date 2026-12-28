import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for export UI tests")
def test_export_presets_include_today_in_jst() -> None:
    harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const script = require("node:fs").readFileSync(process.argv[1], "utf8");
const element = { addEventListener() {}, replaceChildren() {}, querySelectorAll: () => [] };
for (const [instant, today, week, month30] of [
  ["2024-03-01T15:00:00Z", "2024-03-02", "2024-02-25", "2024-02-02"],
  ["2025-12-31T15:00:00Z", "2026-01-01", "2025-12-26", "2025-12-03"],
]) {
  const context = vm.createContext({
    AbortController, setTimeout, clearTimeout,
    Date: class extends Date {
      constructor(...args) { super(...(args.length ? args : [instant])); }
    },
    document: { querySelector: () => element, querySelectorAll: () => [], createElement: () => ({}) },
    window: { setInterval() {} },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
  });
  vm.runInContext(script, context);
  assert.equal(vm.runInContext("selectedFrom", context), week, "initial range");
  for (const [preset, start] of Object.entries({ today, week, month30, month: today.slice(0, 8) + "01" })) {
    context.applyPreset(preset);
    assert.equal(vm.runInContext("selectedFrom", context), start, preset);
    assert.equal(vm.runInContext("selectedTo", context), today, preset);
  }
}
"""
    subprocess.run(["node", "-e", harness, str(ROOT / "app/static/export.js")], check=True, timeout=10)


def test_usb_export_ui_static_contract() -> None:
    template = (ROOT / "app/templates/admin_export.html").read_text(encoding="utf-8")
    script = (ROOT / "app/static/export.js").read_text(encoding="utf-8")
    menu = (ROOT / "app/templates/admin.html").read_text(encoding="utf-8")
    assert 'href="/admin/export"' in menu and "データ書き出し" in menu
    assert '<html lang="ja" class="admin-document">' in template
    for element in (
        "id=\"from-display\"",
        "id=\"to-display\"",
        "id=\"datasets\"",
        "id=\"export-button\"",
        "id=\"export-status-panel\"",
        "id=\"export-status-title\"",
        "id=\"usb-status\"",
        "id=\"export-status-detail\"",
    ):
        assert element in template
    assert 'type="date"' not in template and 'type="text"' not in template
    assert 'id="calendar-dialog"' in template and 'id="calendar-prev"' in template and 'id="calendar-next"' in template
    assert "OMK_SYSTEM_MANAGER_TOKEN" not in template + script and "Bearer " not in template + script
    assert 'timeZone: "Asia/Tokyo"' in script and "calendar-grid" in script
    assert "new Date().toISOString().slice(0, 10)" not in script
    assert "function renderUsbStatus" in script and "function renderExportState" in script
    assert 'id="export-message"' not in template and 'id="export-job-status"' not in template
    assert "データを書き出しています…" in script and "書き出し中…" in script
    assert "書き出しが完了しました" in script and "USBメモリを取り外せます" in script
    assert "USBメモリを安全に取り外せません" in script and "まだ取り外さないでください" in script
    assert "function isUnmountBlocked" in script
    assert 'usb.mount_state === "unmounted"' in script
    assert 'exportState?.error_code === "unmount_failed"' in script
    assert 'lastExport = { state: "running" }' in script
    assert "expected_identity: lastUsb.identity" in script
    assert "USBメモリが変更されました。接続を確認してもう一度実行してください" in script
    assert 'response.status === 409' in script and 'request_id: submittedId' in script
    assert '書き出しの受付を確認しています' in script
    assert "await refresh();" in script and "window.setInterval(refresh, 3000)" in script
    assert "過去7日" in template and "過去30日" in template and "今月" in template
    assert "export-datasets" in template
    assert "grid-template-columns: repeat(3, minmax(0, 1fr));" in (ROOT / "app/static/display.css").read_text(encoding="utf-8")
    css = (ROOT / "app/static/display.css").read_text(encoding="utf-8")
    assert "overflow-y: auto;" in css and "max-height: 202px;" in css
    assert ".export-management-page .export-datasets::-webkit-scrollbar" in css
    assert "min-height: 58px;" in css and ".export-status--running" in css
    assert "min-height: 82px;" in css
    assert ".export-management-page {\n  height: auto;" in css
    assert "overflow: visible;" in css and "grid-auto-rows: max-content;" in css
    export_scroll_css = css[css.index("/* The export page is a scrollable admin document"):]
    assert "\n  height: 100dvh;" not in export_scroll_css
    assert "<details class=\"export-help\">" in template
    assert "/static/display.css?v=20260902-export-touch-6" in template
    assert "/static/export.js?v=20261228-usb-removal-2" in template


def _run_export_ui(scenario: str):
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for export UI tests")
    harness = r"""
const assert = require("node:assert/strict");
const elements = {};
global.document = {
  querySelector: id => elements[id] ??= {
    addEventListener(name, callback){this[name] = callback;}, replaceChildren(){},
    querySelectorAll: () => [{value: "sen66"}],
  },
  querySelectorAll: () => [], createElement: () => ({}),
};
global.window = {setInterval(){}};
const ok = {state: "succeeded", identity: "a", request_id: 1};
const ready = {state: "available", identity: "a", mount_state: "unmounted"};
const snapshot = (id, closed, job, usb=ready) => ({ok:true, json:async () => ({
  usb, export:job, request_id:id, closed_through:closed,
})});
const completed = snapshot(2, 1, ok);
global.fetch = async () => completed;
require("node:vm").runInThisContext(require("node:fs").readFileSync(process.argv[1], "utf8"));
const mounted = {...ready, state: "mounted", mount_state: "mounted"};
const detail = elements["#export-status-detail"];
const failed = {state:"failed", identity:"a", error_code:"unmount_failed"};
const idle = {state:"idle"};
const button = elements["#export-button"], title = elements["#export-status-title"];
const poll = async response => {global.fetch = async () => response; await refresh();};
const submit = () => elements["#export-form"].submit({preventDefault(){}});
"""
    subprocess.run(["node", "-e", harness + scenario, str(ROOT / "app/static/export.js")], check=True, timeout=10)


def test_removal_message_requires_current_unmounted_export_target():
    _run_export_ui(r"""
for (const usb of [{...ready, identity: "b"}, mounted, {state:"ambiguous"}, {state:"error"},
                   {state:"not_present"}, {state:"identity_unavailable"}, {...ready, mount_state: null}]) {
  renderExportState(ok, ready);
  assert.equal(detail.textContent, "USBメモリを取り外せます");
  renderExportState(ok, usb);
  assert.equal(detail.textContent, "");
  assert.equal(elements["#usb-status"].hidden, false);
}
renderExportState({state:"succeeded"}, ready);
assert.equal(detail.textContent, "");
renderExportState(failed, mounted);
assert.match(detail.textContent, /書き出しは完了.*取り外さない/);
assert.equal(isUnmountBlocked(failed, mounted), true);
assert.equal(isUnmountBlocked(failed, {...mounted, identity:"b"}), false);

setImmediate(async () => {
  assert.equal(detail.textContent, "USBメモリを取り外せます");
  let finishOldPoll;
  global.fetch = () => new Promise(resolve => {finishOldPoll = resolve;});
  const oldPoll = refresh();
  global.fetch = async () => ({ok:true});
  await submit();
  finishOldPoll(completed);
  await oldPoll;
  assert.match(detail.textContent, /取り外さないでください/);
  assert.equal(elements["#export-button"].disabled, true);
  global.fetch = async () => snapshot(3, 2, {...ok, request_id:2});
  await refresh();
  assert.equal(detail.textContent, "USBメモリを取り外せます");
  global.fetch = async () => {throw new Error("offline");};
  await refresh();
  assert.equal(detail.textContent, "");
  assert.match(elements["#usb-status"].textContent, /状態を確認できません/);
  assert.equal(elements["#export-button"].disabled, true);
});
""")


def test_unmount_warning_and_block_return_after_probe_error():
    _run_export_ui(r"""
setImmediate(async () => {
  await poll(snapshot(4, 2, failed, mounted));
  await poll(snapshot(5, 2, failed, {state:"error"}));
  assert.equal(button.disabled, true);
  await poll(snapshot(6, 2, failed, mounted));
  assert.match(detail.textContent, /取り外さない/);
  assert.equal(button.disabled, true);
  await poll(snapshot(7, 2, idle, {...ready, identity:"b"}));
  assert.equal(detail.textContent, "");
  assert.equal(button.disabled, false);
});
""")


def test_rejected_second_export_does_not_restore_previous_success():
    _run_export_ui(r"""
setImmediate(async () => {
  await poll(snapshot(7, 2, {...ok, request_id:2}));
  global.fetch = async () => ({ok:false, status:409, json:async()=>({detail:"usb_changed"})});
  await submit();
  assert.match(title.textContent, /USBメモリが変更/);
  await poll(snapshot(8, 7, {...ok, request_id:2}));
  assert.equal(detail.textContent, "");
  assert.equal(button.disabled, false);
});
""")


def test_disconnected_export_waits_for_queued_start_and_does_not_resend():
    _run_export_ui(r"""
setImmediate(async () => {
  await poll(snapshot(8, 7, idle));
  const posts = [];
  global.fetch = async (url, options) => {
    if (options.method !== "POST") return snapshot(9, 7, idle);
    posts.push(JSON.parse(options.body).request_id);
    throw new TypeError("offline");
  };
  await submit();
  assert.match(title.textContent, /受付を確認/);
  assert.equal(button.disabled, true);
  await submit();
  assert.deepEqual(posts, [8]);
  await poll({ok:false, status:503});
  await poll(snapshot(10, 7, ok));
  assert.match(detail.textContent, /取り外さない/);
  assert.equal(button.disabled, true);
  await poll(snapshot(11, 8, {state:"running", request_id:8}, mounted));
  assert.equal(button.disabled, true);
  await poll(snapshot(12, 8, {...ok, request_id:8}));
  assert.equal(detail.textContent, "USBメモリを取り外せます");
  assert.equal(button.disabled, false);
  assert.deepEqual(posts, [8]);
});
""")


def test_timed_out_export_releases_only_after_admission_closes():
    _run_export_ui(r"""
setImmediate(async () => {
  await poll(snapshot(12, 8, {...ok, request_id:8}));
  let posts = 0;
  const schedule = global.setTimeout;
  global.setTimeout = (fn, ms) => schedule(fn, ms === 15000 ? 0 : ms);
  global.fetch = async (url, options) => {
    if (options.method !== "POST") return snapshot(13, 8, idle);
    posts++;
    return new Promise((_, reject) => options.signal.addEventListener("abort", () => reject(options.signal.reason)));
  };
  await submit();
  global.setTimeout = schedule;
  assert.match(title.textContent, /受付を確認/);
  assert.equal(button.disabled, true);
  await poll(snapshot(14, 11, idle));
  assert.equal(button.disabled, true);
  await poll(snapshot(15, 12, {...ok, request_id:8}));
  assert.equal(detail.textContent, "");
  assert.equal(button.disabled, false);
  assert.equal(posts, 1);
});
""")
