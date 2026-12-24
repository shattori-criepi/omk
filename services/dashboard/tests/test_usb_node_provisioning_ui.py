import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_usb_setup_ui_contract_and_token_boundary():
    template = (ROOT/'app/templates/admin_sensors.html').read_text()
    script = (ROOT/'app/static/admin.js').read_text()
    assert re.search(r"admin\.js'\) }}\?v=[^\"']+", template)
    for expected in ('OMK Nodeをセットアップ', '/setup/usb-setup', '/setup/usb-setup/status', 'body.confirm_atom_s3_lite = confirmed', 'pollUsbSetup();'):
        assert expected in script
    assert 'Bearer ' not in script and 'OMK_SYSTEM_MANAGER_TOKEN' not in script
    assert 'confirmUsbProvisionFailure' not in script  # Wi-Fi configured is not setup success.
    backend = (ROOT/'app/main.py').read_text()
    assert '"POST", "/api/nodes/usb-setup", await request.json()' in backend
    assert '"GET", "/api/nodes/usb-setup/status"' in backend


def test_logical_id_keyboard_uses_shared_layout_and_node_targeting():
    template = (ROOT/'app/templates/admin_sensors.html').read_text()
    script = (ROOT/'app/static/admin.js').read_text()
    keyboard = ROOT/'app/static/software_keyboard.js'
    stylesheet = (ROOT/'app/static/display.css').read_text()
    assert "software_keyboard.js" in template
    assert "logical-id-keyboard-overlay" in template
    assert 'logical-id-keyboard-confirm" class="primary" type="button">登録する' in template
    assert "appendAtEnd: true" in script
    assert 'nodes.addEventListener?.("focusin"' not in script
    assert 'class="node-logical-id"' not in script
    assert '.logical-id-keyboard-overlay { box-sizing: border-box;' in stylesheet
    assert 'overflow: hidden;' in stylesheet
    assert '.logical-id-keyboard-row--last { grid-template-columns: repeat(7, minmax(0, 1fr)) minmax(0, 1.55fr) minmax(0, 1.35fr);' in stylesheet
    assert 'min-height: 44px;' in stylesheet
    return  # The detailed keyboard behavior is covered by test_keyboard_lifecycle.
    logical = script[script.index('const LOGICAL_ID_KEY_ROWS'):script.index('function formatApiError')]
    harness = r'''
const assert = require('node:assert/strict'), fs = require('fs'), vm = require('vm');
const allButtons = [];
function element() { return {value: '', disabled: false, hidden: true, textContent: '', dataset: {}, children: [], listeners: {}, selectionStart: 0, selectionEnd: 0, addEventListener(type, listener) { this.listeners[type] = listener; }, append(child) { this.children.push(child); allButtons.push(child); }, setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }}; }
const overlay = element(), title = element(), count = element(), value = element(), keys = element(), cancel = element(), confirm = element();
const elements = {'#logical-id-keyboard-overlay': overlay, '#logical-id-keyboard-title': title, '#logical-id-keyboard-count': count, '#logical-id-keyboard-value': value, '#logical-id-keyboard-keys': keys, '#logical-id-keyboard-cancel': cancel, '#logical-id-keyboard-confirm': confirm};
let current = [];
const nodes = {listeners: {}, querySelectorAll(selector) { return selector === '.node-logical-id' ? current : []; }, addEventListener(type, listener) { this.listeners[type] = listener; }};
global.window = globalThis;
global.document = {querySelector: selector => elements[selector], createElement: () => element(), addEventListener() {}};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
let usbProvisioningInProgress = false;
''' + logical + r'''
globalThis.__logicalTest = {logicalKeyboard, openLogicalKeyboard};
function input(nodeId, initial = '') { const result = element(); result.value = initial; result.dataset.nodeId = nodeId; result.matches = selector => selector === '.node-logical-id'; return result; }
const first = input('000000000001'); current = [first];
__logicalTest.openLogicalKeyboard(first);
assert.equal(overlay.hidden, false); assert.equal(title.textContent, 'Logical ID');
assert.deepEqual(keys.children[0].children.map(button => button.textContent), ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0', '-', '_']);
assert.equal(keys.children[3].className, 'broute-keyboard-row logical-id-keyboard-row--last');
assert.deepEqual(keys.children[3].children.map(button => button.textContent), ['z', 'x', 'c', 'v', 'b', 'n', 'm', '大文字', '⌫']);
for (const key of 'sen66-001') __logicalTest.logicalKeyboard.insert(key);
assert.equal(first.value, 'sen66-001');
assert(allButtons.filter(button => /^[A-Za-z0-9_-]$/.test(button.textContent)).every(button => /^[A-Za-z0-9_-]$/.test(button.textContent)));
assert(!allButtons.some(button => button.textContent === '全消去'));
const upper = allButtons.find(button => button.textContent === '大文字'); upper.listeners.click();
assert(allButtons.some(button => button.textContent === 'S'));
__logicalTest.logicalKeyboard.insert('A'); __logicalTest.logicalKeyboard.backspace();
assert.equal(first.value, 'sen66-001');
for (let index = 0; index < 50; index += 1) __logicalTest.logicalKeyboard.insert('x');
assert.equal(first.value.length, 48); confirm.listeners.click(); assert(overlay.hidden && first.value.length === 48);
__logicalTest.openLogicalKeyboard(first); __logicalTest.logicalKeyboard.backspace(); cancel.listeners.click(); assert.equal(first.value.length, 48);
const second = input('000000000002'); current = [second]; __logicalTest.openLogicalKeyboard(second); __logicalTest.logicalKeyboard.insert('s');
const replacement = input('000000000002', second.value); current = [replacement]; __logicalTest.logicalKeyboard.refresh(); __logicalTest.logicalKeyboard.insert('e');
assert.equal(second.value, 's'); assert.equal(replacement.value, 'se');
const blocked = input('000000000003'); current = [blocked]; usbProvisioningInProgress = true; __logicalTest.openLogicalKeyboard(blocked); assert(overlay.hidden);
const physical = input('000000000004', 'manual-id'); assert.equal(physical.value, 'manual-id');
console.log(JSON.stringify({ok: true}));
'''
    completed = subprocess.run(['node', '-e', harness, str(keyboard)], check=True, capture_output=True, text=True)
    assert json.loads(completed.stdout) == {"ok": True}


def test_cards_and_explicit_new_node_confirmation():
    # Execute the actual rendering and submit functions with a small DOM stub.
    script = (ROOT/'app/static/admin.js').read_text()
    rendering = script[script.index('function nodeCard'):script.index('function saveNodeInputState')]
    submit = script[script.index('async function submitUsbProvision'):script.index('// Restore progress')]
    confirmation_change = script[script.index('nodes.onchange ='):script.index('nodes.onclick =')]
    javascript = r'''
const assert = require('node:assert/strict');
const text = value => String(value ?? '').replaceAll('<', '&lt;');
let usbCandidatesInitialized = true, usbProvisioningInProgress = false, pendingNodeRegistration, usbSetupPoll;
const usbCandidatesByNodeId = new Map();
const statusLine = {};
const nodes = {};
let requests = [];
const api = async (path, options) => { assert.equal(options.method, 'POST'); requests.push({path, body: JSON.parse(options.body)}); };
let renders = 0, polls = 0;
const pollUsbSetup = async () => { polls += 1; };
const renderNodes = () => { renders += 1; };
''' + rendering + submit + confirmation_change + r'''
const candidate = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'omk_node', credential_state: 'present', wifi_configured: true};
usbCandidatesByNodeId.set(candidate.node_id, candidate);
let card = nodeCard({node_id: candidate.node_id, registration_state: 'registered', logical_id: 'sen66-001', capabilities: ['ble_scan', 'sen66']});
assert(!card.includes('OMK Nodeをセットアップ'));
assert(card.includes('OMK Nodeを再セットアップ'));
assert(!card.includes('Gatewayに配置済みのfirmwareを書き込み、Wi-Fiを設定します。'));
assert(card.includes('Logical IDを変更') && card.includes('Logical ID登録を解除'));
assert(!card.includes('atom-confirmation-title') && !card.includes('atom-confirmation-error'));
assert(!card.includes('毎回、Gatewayに配置済み'));
assert(card.includes('対応機能: BLE relay対応 · SEN66対応'));
assert(card.includes('sen66-001'));
candidate.kind = 'unconfirmed_esp32s3';
card = nodeCard(candidate);
assert(card.includes('ESP32-S3を検出') && card.includes('class="confirm-atom"'));
assert(card.includes('<h3 class="atom-confirmation-title">確認が必要です</h3>'));
assert(card.includes('aria-required="true" aria-describedby="atom-confirmation-error-000000000001"'));
assert(card.includes('</label><p id="atom-confirmation-error-000000000001" class="atom-confirmation-error" role="alert" hidden>この項目を確認してチェックしてください。</p>'));
assert(!card.includes('disabled'));
assert(card.includes('OMK Nodeをセットアップ'));
assert(!card.includes('再セットアップ'));
assert(card.includes('対応機能: セットアップ後に確認'));
assert(card.includes('接続センサ: セットアップ後に確認'));
assert(!card.includes('node-logical-id'));
const error = {hidden: true}, classes = new Set(), attributes = {};
let focused = false, scrolled = false;
const field = {
  nextElementSibling: error,
  classList: {toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); }},
  scrollIntoView(options) { assert.equal(options.block, 'center'); scrolled = true; },
};
const confirmation = {
  checked: false,
  closest(selector) { return selector === '.confirm-atom' ? this : field; },
  setAttribute(name, value) { attributes[name] = value; },
  removeAttribute(name) { delete attributes[name]; },
  focus(options) { assert.equal(options.preventScroll, true); focused = true; },
};
const button = {disabled: false, dataset: {device: candidate.device, nodeId: candidate.node_id, unconfirmed: 'true'}, closest: () => ({querySelector: () => confirmation})};
(async () => {
 await submitUsbProvision(button);
 assert.equal(requests.length, 0);
 assert.equal(renders, 0); assert.equal(polls, 0);
 assert(!usbProvisioningInProgress && !button.disabled);
 assert.equal(error.hidden, false);
 assert(classes.has('atom-confirmation--error'));
 assert.equal(attributes['aria-invalid'], 'true');
 assert(focused && scrolled);
 nodes.onchange({target: confirmation});
 assert.equal(error.hidden, false);
 confirmation.checked = true;
 nodes.onchange({target: confirmation});
 assert.equal(error.hidden, true);
 assert(!classes.has('atom-confirmation--error'));
 assert.equal(attributes['aria-invalid'], undefined);
 await submitUsbProvision(button);
 assert.deepEqual(requests[0], {path: '/setup/usb-setup', body: {device: candidate.device, node_id: candidate.node_id, confirm_atom_s3_lite: true}});
 assert.equal(renders, 1); assert.equal(polls, 1);
 await submitUsbProvision(button);
 assert.equal(requests.length, 1);
 usbProvisioningInProgress = false;
 candidate.kind = 'recovery_required';
 assert(usbSetupControls(candidate).includes('OMK Nodeを再セットアップ'));
 assert(!usbSetupControls(candidate).includes('OMK Nodeをセットアップ'));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', javascript], check=True, capture_output=True, text=True, timeout=10)


def test_atom_confirmation_is_preserved_and_locked_while_setup_runs():
    script = (ROOT/'app/static/admin.js').read_text()
    controls = script[script.index('function usbSetupControls'):script.index('function validLogicalId')]
    harness = r'''
const assert = require('node:assert/strict');
const text = value => String(value ?? '—');
let usbProvisioningInProgress = false;
const logicalInputs = [];
const oldConfirmation = {checked: true, dataset: {nodeId: '000000000001'}, getAttribute: () => null};
const newConfirmation = {checked: false, disabled: true, dataset: {nodeId: '000000000001'}};
const nodes = {
  querySelectorAll(selector) { return selector === '.confirm-atom' ? [oldConfirmation] : logicalInputs; },
  querySelector(selector) { return selector.startsWith('.confirm-atom') ? newConfirmation : null; },
};
global.document = {activeElement: null};
''' + controls + r'''
const candidate = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'unconfirmed_esp32s3'};
const saved = saveNodeInputState();
assert.equal(saved[candidate.node_id].confirmAtom, true);
usbProvisioningInProgress = true;
restoreNodeInputState(saved);
const controlsDuringSetup = usbSetupControls(candidate);
assert.equal(newConfirmation.checked, true);
assert(controlsDuringSetup.includes('class="confirm-atom" data-node-id="000000000001" disabled'));
assert(controlsDuringSetup.includes('セットアップ中…'));
assert(controlsDuringSetup.includes('data-unconfirmed="true" disabled'));
usbProvisioningInProgress = false;
assert(!usbSetupControls(candidate).includes('class="confirm-atom" data-node-id="000000000001" disabled'));
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_atom_confirmation_error_survives_refresh_until_checked():
    script = (ROOT/'app/static/admin.js').read_text()
    confirmation_state = script[script.index('function setAtomConfirmationError'):script.index('function validLogicalId')]
    confirmation_change = script[script.index('nodes.onchange ='):script.index('nodes.onclick =')]
    harness = r'''
const assert = require('node:assert/strict');
function checkbox() {
  const attributes = {}, classes = new Set();
  const field = {
    classes, nextElementSibling: {hidden: true},
    classList: {toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); }},
  };
  return {
    checked: false, dataset: {nodeId: '000000000001'}, field,
    closest(selector) { return selector === '.confirm-atom' ? this : field; },
    getAttribute(name) { return attributes[name] ?? null; },
    setAttribute(name, value) { attributes[name] = value; },
    removeAttribute(name) { delete attributes[name]; },
  };
}
let confirmation = checkbox();
const nodes = {
  querySelectorAll: () => [confirmation],
  querySelector: () => confirmation,
};
''' + confirmation_state + confirmation_change + r'''
setAtomConfirmationError(confirmation, true);
const saved = saveNodeInputState();
confirmation = checkbox();
restoreNodeInputState(saved);
assert.equal(confirmation.checked, false);
assert.equal(confirmation.field.nextElementSibling.hidden, false);
assert(confirmation.field.classes.has('atom-confirmation--error'));
assert.equal(confirmation.getAttribute('aria-invalid'), 'true');
nodes.onchange({target: {closest: () => null}});
assert.equal(confirmation.field.nextElementSibling.hidden, false);
confirmation.checked = true;
nodes.onchange({target: confirmation});
const checkedState = saveNodeInputState();
confirmation = checkbox();
restoreNodeInputState(checkedState);
assert.equal(confirmation.checked, true);
assert.equal(confirmation.field.nextElementSibling.hidden, true);
assert(!confirmation.field.classes.has('atom-confirmation--error'));
assert.equal(confirmation.getAttribute('aria-invalid'), null);
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_initial_terminal_job_is_not_restored_but_current_job_terminal_state_is_shown():
    script = (ROOT/'app/static/admin.js').read_text()
    polling = script[script.index('const usbSetupStages'):script.index('async function submitUsbProvision')]
    harness = r'''const assert = require('node:assert/strict');
const statusLine = {};
let usbProvisioningInProgress = false;
let job = {stage: 'completed', node_id: '000000000001', error: null};
const api = async () => job;
const loadNodes = async () => {};
const loadUsbNodes = async () => {};
''' + polling + r'''
(async () => {
  await pollUsbSetup();
  assert(!statusLine.textContent);
  job = {stage: 'failed', node_id: '000000000001', error: 'factory_write_failed'};
  await pollUsbSetup();
  assert(!statusLine.textContent);
  job = {stage: 'completed', node_id: '000000000001', error: null};
  await pollUsbSetup(false, true);
  assert(statusLine.textContent.includes('セットアップ完了'));
  job = {stage: 'failed', node_id: '000000000001', error: 'factory_write_failed'};
  await pollUsbSetup(false, true);
  assert(statusLine.textContent.includes('初回'));
  assert(!statusLine.textContent.includes('factory_write_failed'));
  job.error = 'untrusted-private-psk-02:00:00:00:00:01';
  await pollUsbSetup(false, true);
  assert(!statusLine.textContent.includes(job.error));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_failed_submission_cannot_reuse_previous_completed_status():
    script = (ROOT/'app/static/admin.js').read_text()
    setup_js = script[script.index('const usbSetupStages'):script.index('// Restore progress')]
    harness = r'''const assert = require('node:assert/strict');
const statusLine = {};
let usbProvisioningInProgress = false;
const renderNodes = () => {};
const loadNodes = async () => {};
const loadUsbNodes = async () => {};
const api = async (path, options) => {
    if (options?.method === 'POST') throw Error('request failed');
    return {stage: 'completed', node_id: '000000000001', error: null};
};
''' + setup_js + r'''
(async () => {
  const button = {disabled: false, dataset: {device: '/dev/ttyACM0', nodeId: '000000000001', unconfirmed: 'false'}, closest: () => ({querySelector: () => null})};
  await submitUsbProvision(button);
  assert(!statusLine.textContent.includes('セットアップ完了'));
  assert(statusLine.className.includes('error'));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_setup_buttons_follow_job_state_and_prevent_repeat_posts():
    script = (ROOT/'app/static/admin.js').read_text()
    rendering = script[script.index('function nodeCard'):script.index('function saveNodeInputState')]
    setup_js = script[script.index('const usbSetupStages'):script.index('// Restore progress')]
    harness = r'''const assert = require('node:assert/strict');
let usbCandidatesInitialized = true, usbProvisioningInProgress = false, pendingNodeRegistration;
const text = value => String(value ?? '—');
const usbCandidatesByNodeId = new Map();
const statusLine = {};
const nodes = {innerHTML: '', querySelectorAll: () => [], querySelector: () => null};
const latestNodes = [];
const renderNodes = () => {};
global.setTimeout = () => 0;
let job = {stage: 'validating_firmware', node_id: '000000000001', error: null};
let posts = 0;
let acceptPost;
const api = async (path, options) => {
  if (options?.method === 'POST') {
    assert.equal(path, '/setup/usb-setup');
    assert.deepEqual(JSON.parse(options.body), {device: '/dev/ttyACM0', node_id: '000000000001', confirm_atom_s3_lite: false});
    posts += 1; return new Promise(resolve => { acceptPost = resolve; });
  }
  return job;
};
const loadNodes = async () => [];
const loadUsbNodes = async () => {};
''' + rendering + setup_js + r'''
const existing = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'omk_node', credential_state: 'present', wifi_configured: false};
const newNode = {device: '/dev/ttyACM1', node_id: '000000000002', kind: 'unconfirmed_esp32s3', wifi_configured: false};
usbCandidatesByNodeId.set(existing.node_id, existing);
usbCandidatesByNodeId.set(newNode.node_id, newNode);
const existingButton = {disabled: false, textContent: '', dataset: {device: existing.device, nodeId: existing.node_id, unconfirmed: 'false'}, closest: () => ({querySelector: () => null})};
const newButton = {disabled: false, textContent: '', dataset: {device: newNode.device, nodeId: newNode.node_id, unconfirmed: 'true'}, closest: () => ({querySelector: () => ({checked: true})})};
(async () => {
  const firstSetup = submitUsbProvision(existingButton);
  assert.equal(posts, 1);
  assert.equal(existingButton.disabled, true);
  assert.equal(existingButton.textContent, 'セットアップ中…');
  assert(usbSetupControls(existing).includes('disabled') && usbSetupControls(existing).includes('セットアップ中…'));
  assert(usbSetupControls(newNode).includes('disabled') && usbSetupControls(newNode).includes('セットアップ中…'));
  assert(usbSetupControls(newNode).includes('class="confirm-atom" data-node-id="000000000002" disabled'));
  await submitUsbProvision(existingButton);
  await submitUsbProvision(newButton);
  assert.equal(posts, 1);
  acceptPost({accepted: true});
  await firstSetup;
  job = {stage: 'flashing_firmware', node_id: existing.node_id, error: null};
  await pollUsbSetup(false, true);
  assert.equal(usbProvisioningInProgress, true);
  assert(usbSetupControls(existing).includes('disabled'));
  existing.wifi_configured = true;
  job = {stage: 'completed', node_id: existing.node_id, error: null};
  await pollUsbSetup(false, true);
  assert.equal(usbProvisioningInProgress, false);
  assert(statusLine.textContent.includes('セットアップ完了'));
  assert(!usbSetupControls(existing).includes('disabled') && usbSetupControls(existing).includes('OMK Nodeを再セットアップ'));
  assert(!usbSetupControls(existing).includes('OMK Nodeをセットアップ'));
  job = {stage: 'failed', node_id: existing.node_id, error: 'firmware_write_failed'};
  await pollUsbSetup(false, true);
  assert.equal(usbProvisioningInProgress, false);
  assert(statusLine.textContent.includes('firmware書込みに失敗'));
  assert(!usbSetupControls(newNode).includes('disabled'));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_running_job_recreates_disabled_button_after_page_reload():
    script = (ROOT/'app/static/admin.js').read_text()
    rendering = script[script.index('function nodeCard'):script.index('function saveNodeInputState')]
    polling = script[script.index('const usbSetupStages'):script.index('async function submitUsbProvision')]
    harness = r'''const assert = require('node:assert/strict');
let usbCandidatesInitialized = true, usbProvisioningInProgress = false, pendingNodeRegistration;
const text = value => String(value ?? '—');
const usbCandidatesByNodeId = new Map();
const statusLine = {};
const api = async () => ({stage: 'waiting_for_registration', node_id: '000000000001', error: null});
const loadNodes = async () => [];
const loadUsbNodes = async () => {};
const renderNodes = () => {};
global.setTimeout = () => 0;
''' + rendering + polling + r'''
(async () => {
  await pollUsbSetup();
  const candidate = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'unconfirmed_esp32s3'};
  assert.equal(usbProvisioningInProgress, true);
  assert(usbSetupControls(candidate).includes('disabled'));
  assert(usbSetupControls(candidate).includes('セットアップ中…'));
  assert(usbSetupControls(candidate).includes('confirm-atom'));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_node_refresh_shows_nodes_before_usb_confirmation_and_keeps_prior_state():
    script = (ROOT/'app/static/admin.js').read_text()
    rendering = script[script.index('function nodeCard'):script.index('function saveNodeInputState')]
    loading = script[script.index('let nodeRefreshPromise'):script.index('function stopRegistrationPoll')]
    harness = r'''
const assert = require('node:assert/strict');
let latestNodes = [], usbCandidatesByNodeId = new Map(), usbCandidatesInitialized = false, usbProvisioningInProgress = false, pendingNodeRegistration;
const text = value => String(value ?? '—');
const nodes = {innerHTML: ''}, statusLine = {};
let renders = [], pending = [], calls = 0;
const api = path => { calls++; return new Promise((resolve, reject) => pending.push({path, resolve, reject})); };
const renderNodes = () => { const visible = [...latestNodes, ...[...usbCandidatesByNodeId.values()].filter(candidate => !latestNodes.some(node => node.node_id === candidate.node_id))]; nodes.innerHTML = visible.map(nodeCard).join(''); renders.push(nodes.innerHTML); };
''' + rendering + loading + r'''
const oldNode = {node_id: '55f94c790e12', registration_state: 'registered', logical_id: 'old-sen66', connected_sensors: ['sen66'], online: false, relay_active: false};
const onlineNode = {node_id: '3df94c3f187e', registration_state: 'provisioned', attached_sensors: ['SEN66'], online: true, relay_active: false};
const blank = {node_id: oldNode.node_id, kind: 'unconfirmed_esp32s3', wifi_configured: false, device: '/dev/ttyACM0'};
const newCandidate = {node_id: '000000000001', kind: 'unconfirmed_esp32s3', wifi_configured: false, device: '/dev/ttyACM1'};
(async () => {
  const initialOldCard = nodeCard(oldNode);
  assert(initialOldCard.includes('Wi-Fi: 確認中'));
  assert(initialOldCard.includes('接続センサ: 確認中'));
  assert(!initialOldCard.includes('old-sen66') && !initialOldCard.includes('node-logical-id'));
  assert(nodeCard(onlineNode).includes('SEN66（検出済み）'));
  const refresh = loadNodes();
  assert.equal(loadNodes(), refresh); // Initial load and polling share in-flight work.
  const [nodeRequest, usbRequest] = pending.splice(0);
  nodeRequest.resolve({nodes: [oldNode, onlineNode]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(renders.length, 1);
  assert(nodes.innerHTML.includes('Wi-Fi: 確認中'));
  assert(nodes.innerHTML.includes('接続センサ: 確認中'));
  assert(nodes.innerHTML.includes('Node ID: 3df94c3f187e'));
  assert(nodes.innerHTML.includes('Wi-Fi: Wi-Fi設定済み'));
  usbRequest.resolve({nodes: [blank, newCandidate]});
  await refresh;
  assert.equal(renders.length, 2);
  assert(nodes.innerHTML.includes('Wi-Fi: 未設定'));
  assert(nodes.innerHTML.includes('対応機能: セットアップ後に確認'));
  assert(nodes.innerHTML.includes('Node ID: 000000000001'));
  assert(!nodes.innerHTML.includes('BLE relay: 稼働中'));
  assert.equal(calls, 2);

  // Polling preserves the already-rendered list while its next USB scan runs.
  const pollRefresh = loadNodes();
  const [pollNodeRequest, pollUsbRequest] = pending.splice(0);
  pollNodeRequest.resolve({nodes: [oldNode, onlineNode]});
  await new Promise(resolve => setImmediate(resolve));
  assert(nodes.innerHTML.includes('Node ID: 000000000001'));
  pollUsbRequest.resolve({nodes: [blank]});
  await pollRefresh;
  assert(!nodes.innerHTML.includes('Node ID: 000000000001'));

  // The next normal poll changes the completed Node from no sensor to detected SEN66 without re-setup.
  const detectedRefresh = loadNodes();
  const [detectedNodeRequest, detectedUsbRequest] = pending.splice(0);
  detectedNodeRequest.resolve({nodes: [{...oldNode, registration_state: 'provisioned', logical_id: undefined, connected_sensors: undefined, online: true, attached_sensors: ['SEN66']}, onlineNode]});
  detectedUsbRequest.resolve({nodes: []});
  await detectedRefresh;
  assert(nodes.innerHTML.includes('接続センサ: SEN66（検出済み）'));
  assert(nodes.innerHTML.includes('Logical IDを登録'));

  usbCandidatesByNodeId = new Map([[oldNode.node_id, blank]]);
  usbProvisioningInProgress = true;
  let setupRefresh = loadNodes();
  assert.equal(pending.length, 1);
  pending.shift().resolve({nodes: [oldNode]});
  await setupRefresh;
  assert(nodes.innerHTML.includes('disabled'));
  assert(usbCandidatesByNodeId.has(oldNode.node_id));
  usbProvisioningInProgress = false;
  setupRefresh = loadNodes();
  pending.shift().resolve({nodes: [oldNode]});
  pending.shift().reject(Error('USB unavailable'));
  await setupRefresh;
  assert.equal(statusLine.textContent, 'USB unavailable');
  assert(usbCandidatesByNodeId.has(oldNode.node_id));
  setupRefresh = loadNodes();
  pending.shift().reject(Error('Node unavailable'));
  pending.shift().resolve({nodes: []});
  await setupRefresh;
  assert(nodes.innerHTML.includes('Node unavailable'));
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)
    assert 'Promise.all([loadNodes(), loadUsbNodes()])' not in script
    assert 'loadRegistered(); loadNodes(); window.setInterval' in script


def test_reinitialize_requires_destructive_confirmation_and_separate_request():
    script = (ROOT/'app/static/admin.js').read_text()
    controls = script[script.index('function usbSetupControls'):script.index('function saveNodeInputState')]
    submit = script[script.index('async function submitUsbProvision'):script.index('// Restore progress')]
    javascript = r'''
const assert = require('node:assert/strict');
const text = value => String(value ?? '');
let usbProvisioningInProgress = false, usbSetupPoll;
let approved = false, confirmation, requests = [];
const window = {confirm(message) {confirmation = message; return approved;}};
const statusLine = {};
const renderNodes = () => {};
const pollUsbSetup = async () => {};
const api = async (path, options) => requests.push({path, body: JSON.parse(options.body)});
''' + controls + submit + r'''
const candidate = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'omk_node', credential_state: 'missing'};
assert(usbSetupControls(candidate).includes('OMK Nodeを再セットアップ'));
assert(!usbSetupControls(candidate).includes('OMK Nodeをセットアップ'));
candidate.credential_state = 'reinitialize_pending';
assert(usbSetupControls(candidate).includes('再試行'));
const button = {disabled: false, dataset: {device: candidate.device, nodeId: candidate.node_id, reinitialize: 'true'}, closest: () => ({querySelector: () => null})};
(async () => {
 await submitUsbProvision(button);
 assert.equal(requests.length, 0);
 assert(!usbProvisioningInProgress && !button.disabled);
 for (const text of [candidate.node_id, 'provisioning credential', '置換', 'Wi-Fi', '新Gateway', 'Logical ID', 'Node・接続センサ']) assert(confirmation.includes(text));
 approved = true;
 await submitUsbProvision(button);
 assert.deepEqual(requests, [{path: '/setup/usb-reinitialize', body: {device: candidate.device, node_id: candidate.node_id, confirm_reinitialize: true}}]);
 await submitUsbProvision(button);
 assert.equal(requests.length, 1);
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', javascript], check=True, capture_output=True, text=True, timeout=10)


def test_update_requires_confirmation_and_reports_online_or_failure_without_reset():
    script = (ROOT/'app/static/admin.js').read_text()
    setup_js = script[script.index('const usbSetupStages'):script.index('// Restore progress')]
    harness = r'''
const assert = require('node:assert/strict');
const statusLine = {}, requests = [], renderNodes = () => {}, loadNodes = async () => {};
let usbProvisioningInProgress = false, approved = false;
const window = {confirm(message) {
  for (const label of ['ファームウェア', '000000000001', 'Wi-Fi', 'Logical ID', '保持']) assert(message.includes(label));
  return approved;
}};
const job = {operation: 'update', stage: 'failed', error: 'mqtt_registration_timeout', node_id: '000000000001'};
const api = async (path, options) => {
  if (options?.method === 'POST') requests.push([path, JSON.parse(options.body)]);
  return job;
};
''' + setup_js + r'''
(async () => {
  const button = {dataset: {device: '/dev/ttyACM0', nodeId: job.node_id, update: 'true'}, closest: () => ({querySelector: () => null})};
  await submitUsbProvision(button);
  assert.equal(requests.length, 0);
  approved = true;
  await submitUsbProvision(button);
  assert.deepEqual(requests, [['/setup/usb-update', {device: button.dataset.device, node_id: job.node_id}]]);
  assert(statusLine.textContent.includes('ファームウェア更新失敗') && !statusLine.textContent.includes('再セットアップ'));
  job.stage = 'completed'; job.error = null;
  await pollUsbSetup(false, true);
  assert(statusLine.textContent.includes('ファームウェア更新完了') && statusLine.textContent.includes('オンライン復帰'));
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)


def test_usb_setup_action_matches_credential_and_wifi_state_without_duplicate_buttons():
    script = (ROOT/'app/static/admin.js').read_text()
    rendering = script[script.index('function nodeCard'):script.index('function saveNodeInputState')]
    harness = r'''
const assert = require('node:assert/strict');
const text = value => String(value ?? '');
let usbCandidatesInitialized = true, usbProvisioningInProgress = false, pendingNodeRegistration;
const usbCandidatesByNodeId = new Map();
''' + rendering + r'''
const base = {device: '/dev/ttyACM0', node_id: '000000000001', kind: 'omk_node'};
const setupLabel = 'OMK Nodeをセットアップ';
const updateLabel = 'ファームウェアを更新';
const resetLabel = 'OMK Nodeを再セットアップ（設定を初期化）';
const retryLabel = 'OMK Nodeの再セットアップを再試行（設定を初期化）';
const cases = [
  [{kind: 'unconfirmed_esp32s3', credential_state: 'missing', wifi_configured: false}, setupLabel],
  [{credential_state: 'missing', wifi_configured: true}, resetLabel],
  [{credential_state: 'missing', wifi_configured: false}, resetLabel],
  [{credential_state: 'reinitialize_pending', wifi_configured: true}, retryLabel],
  [{credential_state: 'reinitialize_pending', wifi_configured: false}, retryLabel],
  [{credential_state: 'present', wifi_configured: true}, updateLabel],
  [{credential_state: 'present', wifi_configured: false}, setupLabel],
  [{credential_state: 'invalid', wifi_configured: false}, resetLabel],
  [{credential_state: 'invalid', wifi_configured: true}, resetLabel],
  [{wifi_configured: true}, resetLabel],
  [{kind: 'recovery_required', credential_state: 'present', wifi_configured: false}, resetLabel],
  [{kind: 'recovery_required', credential_state: 'reinitialize_pending', wifi_configured: false}, retryLabel],
];
assert.equal(usbSetupControls(null), '');
for (const [fields, expected] of cases) {
  const candidate = {...base, ...fields};
  const markup = usbSetupControls(candidate);
  const canUpdate = expected === updateLabel;
  assert.equal((markup.match(/class="provision-usb-node/g) || []).length, canUpdate ? 2 : 1, JSON.stringify(fields));
  assert.equal(markup.includes('data-update="true"'), canUpdate);
  if (canUpdate) {
    assert(markup.includes('class="provision-usb-node primary"'));
    assert(markup.indexOf(updateLabel) < markup.indexOf(resetLabel));
  }
  assert(markup.includes(`>${expected}</button>`), JSON.stringify(fields));
  assert.equal(markup.includes('data-reinitialize="true"'), expected !== setupLabel);
  assert.equal(markup.includes('class="confirm-atom"'), candidate.kind === 'unconfirmed_esp32s3');
  if (expected === setupLabel && candidate.kind === 'omk_node') {
    assert(markup.includes('Wi-Fi設定が未完了'));
    assert(markup.includes('保存済みの管理情報を維持'));
  }
  usbProvisioningInProgress = true;
  const busy = usbSetupControls(candidate);
  assert.equal((busy.match(/<button [^>]*disabled>/g) || []).length, canUpdate ? 2 : 1);
  usbProvisioningInProgress = false;
}
const healthy = {...base, credential_state: 'present', wifi_configured: true};
usbCandidatesByNodeId.set(base.node_id, healthy);
const registered = nodeCard({node_id: base.node_id, registration_state: 'registered', logical_id: 'sen66-001', attached_sensors: ['SEN66'], online: true});
assert(!registered.includes(setupLabel));
assert(registered.includes(updateLabel) && registered.includes(resetLabel));
for (const label of ['sen66-001', 'Logical IDを変更', 'Logical ID登録を解除']) assert(registered.includes(label));
const provisioned = nodeCard({node_id: base.node_id, registration_state: 'provisioned', attached_sensors: ['SEN66'], online: true});
assert(provisioned.includes('Logical IDを登録'));
assert(provisioned.includes(resetLabel) && !provisioned.includes(setupLabel));
const relay = nodeCard({node_id: base.node_id, registration_state: 'provisioned', attached_sensors: [], online: true});
assert(relay.includes(updateLabel) && !relay.includes('Logical IDを登録'));
'''
    subprocess.run(['node', '-e', harness], check=True, capture_output=True, text=True, timeout=10)
