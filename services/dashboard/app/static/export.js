const DATASETS = {
  broute_power: "Bルート 瞬時電力",
  broute_cumulative_energy: "Bルート 積算電力量",
  broute_interval_energy: "Bルート 30分電力量",
  sen66: "SEN66",
  ichijo_power_flow: "パワコン",
  ble_environment: "BLE 環境",
  ble_motion: "BLE 人感",
  ble_contact: "BLE 開閉",
  ble_power: "BLE 電力",
};

const USB_MESSAGES = {
  error: "USBメモリの状態を確認できません。取り外さないでください",
  in_use: "USBメモリの別の領域が使用中です。取り外さないでください",
  not_present: "USBメモリが見つかりません",
  ambiguous: "USBメモリを1つだけ接続してください",
  unsupported_filesystem: "FAT32 または exFAT のUSBメモリを接続してください",
  identity_unavailable: "USBメモリを確認できません。別のUSBメモリを接続してください",
  usb_changed: "USBメモリが変更されました。接続を確認してもう一度実行してください",
  request_expired: "USBメモリの状態を再確認してから、もう一度実行してください",
  mount_not_writable: "USBメモリへ書き込めません",
  busy: "USBメモリを使用できません",
  export_failed: "書き出しに失敗しました",
  sync_failed: "USBメモリへの保存確認に失敗しました",
  unmount_failed: "USBメモリを安全に取り外せません",
};

const $ = (selector) => document.querySelector(selector);
const form = $("#export-form");
const actionButton = $("#export-button");
const statusPanel = $("#export-status-panel");
const statusTitle = $("#export-status-title");
const usbStatus = $("#usb-status");
const statusDetail = $("#export-status-detail");
const datasets = $("#datasets");
const calendarDialog = $("#calendar-dialog");
const calendarGrid = $("#calendar-grid");

let selectedFrom;
let selectedTo;
let calendarTarget;
let calendarMonth;
let lastUsb = { state: "not_present" };
let lastExport = { state: "idle" };
let refreshing = false;
let submitting = false;
let refreshVersion = 0;
let nextRequestId = null;
let submittedId = null;

function jstParts(date = new Date()) {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  return Object.fromEntries(formatter.formatToParts(date)
    .filter((part) => part.type !== "literal")
    .map((part) => [part.type, part.value]));
}

function jstDate(parts = jstParts(), offset = 0) {
  const date = new Date(Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day) + offset));
  return date.toISOString().slice(0, 10);
}

function formatJapaneseDate(value) {
  const [year, month, day] = value.split("-").map(Number);
  return `${year}年${month}月${day}日`;
}

function renderDates() {
  $("#from-display").textContent = formatJapaneseDate(selectedFrom);
  $("#to-display").textContent = formatJapaneseDate(selectedTo);
}

function selectedDatasetNames() {
  return [...datasets.querySelectorAll("input:checked")].map((input) => input.value);
}

function renderDatasets() {
  datasets.replaceChildren(...Object.entries(DATASETS).map(([value, label]) => {
    const option = document.createElement("label");
    option.className = "export-dataset-option";
    option.innerHTML = `<input type="checkbox" value="${value}" checked><span>${label}</span>`;
    return option;
  }));
}

function renderUsbStatus(usb) {
  const state = usb?.state || "error";
  statusPanel.className = "export-panel export-status";
  statusTitle.textContent = "USBメモリ:";
  usbStatus.hidden = false;
  statusDetail.hidden = true;
  statusDetail.textContent = "";
  if (state === "available" || state === "mounted") {
    if (!usb.identity) {
      usbStatus.textContent = USB_MESSAGES.identity_unavailable;
      return;
    }
    const filesystem = usb.filesystem === "vfat" ? "FAT32" : usb.filesystem === "exfat" ? "exFAT" : "利用可能";
    usbStatus.textContent = `利用可能 / ${filesystem}`;
    return;
  }
  usbStatus.textContent = USB_MESSAGES[state] || "対応するUSBメモリを挿入してください";
}

function isUnmountBlocked(exportState, usb) {
  return exportState?.error_code === "unmount_failed" && usb?.identity === exportState.identity
    && !(usb?.state === "available" && usb.mount_state === "unmounted");
}

function renderExportState(exportState, usb) {
  const state = exportState?.state || "idle";
  const sameDevice = usb?.identity && usb.identity === exportState?.identity;
  const safe = sameDevice && usb.state === "available" && usb.mount_state === "unmounted";
  actionButton.textContent = state === "pending" ? "受付確認中…" : state === "running" ? "書き出し中…" : "USBへ書き出す";

  if (state === "idle" || (state === "succeeded" && !safe)
      || (state === "failed" && exportState.identity && !sameDevice)) {
    renderUsbStatus(usb);
    return;
  }

  statusPanel.className = `export-panel export-status export-status--${state === "pending" ? "running" : state}`;
  usbStatus.hidden = true;
  statusDetail.hidden = false;
  if (state === "running" || state === "pending") {
    statusTitle.textContent = state === "pending" ? "書き出しの受付を確認しています…" : "データを書き出しています…";
    statusDetail.textContent = "USBメモリを取り外さないでください";
  } else if (state === "succeeded") {
    statusTitle.textContent = "書き出しが完了しました";
    statusDetail.textContent = "USBメモリを取り外せます";
  } else if (exportState?.error_code === "unmount_failed") {
    statusTitle.textContent = "USBメモリを安全に取り外せません";
    statusDetail.textContent = "書き出しは完了しました。まだ取り外さないでください";
  } else {
    statusTitle.textContent = USB_MESSAGES[exportState?.error_code] || "書き出しに失敗しました";
    statusDetail.textContent = "必要に応じてもう一度お試しください";
  }
}

function updateControls() {
  const running = ["running", "pending"].includes(lastExport.state);
  const usbAvailable = nextRequestId !== null && ["available", "mounted"].includes(lastUsb?.state) && Boolean(lastUsb?.identity);
  const unsafeToRemove = isUnmountBlocked(lastExport, lastUsb);
  actionButton.disabled = running || !usbAvailable || unsafeToRemove || selectedDatasetNames().length === 0;

  document.querySelectorAll("[data-preset], [data-date-target], #select-all, #select-none, #datasets input")
    .forEach((element) => { element.disabled = running; });
}

function renderCalendar() {
  const year = calendarMonth.getUTCFullYear();
  const month = calendarMonth.getUTCMonth();
  $("#calendar-title").textContent = `${year}年${month + 1}月`;
  calendarGrid.replaceChildren();
  const weekdays = ["日", "月", "火", "水", "木", "金", "土"];
  weekdays.forEach((weekday) => {
    const heading = document.createElement("span");
    heading.className = "calendar-weekday";
    heading.textContent = weekday;
    calendarGrid.append(heading);
  });

  const first = new Date(Date.UTC(year, month, 1));
  const firstDay = first.getUTCDay();
  const days = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  for (let i = 0; i < firstDay; i += 1) calendarGrid.append(document.createElement("span"));
  for (let day = 1; day <= days; day += 1) {
    const value = `${year}-${String(month + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.day = value;
    button.textContent = String(day);
    if (value === (calendarTarget === "from" ? selectedFrom : selectedTo)) button.classList.add("selected");
    if (value === jstDate()) button.classList.add("today");
    calendarGrid.append(button);
  }
}

function openCalendar(target) {
  calendarTarget = target;
  const current = target === "from" ? selectedFrom : selectedTo;
  const [year, month] = current.split("-").map(Number);
  calendarMonth = new Date(Date.UTC(year, month - 1, 1));
  renderCalendar();
  calendarDialog.showModal();
}

function applyPreset(preset) {
  const parts = jstParts();
  const today = jstDate(parts);
  selectedTo = today;
  if (preset === "today") selectedFrom = today;
  // Both endpoints are included in the export.
  if (preset === "week") selectedFrom = jstDate(parts, -6);
  if (preset === "month30") selectedFrom = jstDate(parts, -29);
  if (preset === "month") selectedFrom = `${today.slice(0, 7)}-01`;
  renderDates();
}

async function refresh() {
  if (refreshing || submitting) return;
  refreshing = true;
  const version = refreshVersion;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch("/api/export/usb/status", {cache: "no-store", signal: controller.signal});
    if (!response.ok) throw new Error("status request failed");
    const status = await response.json();
    if (version !== refreshVersion) return;
    if (!Number.isSafeInteger(status.request_id) || !Number.isSafeInteger(status.closed_through)
        || status.request_id <= status.closed_through || !status.export?.state) {
      throw new Error("missing USB request window");
    }
    // An idle snapshot may have overtaken the POST while it waited for the lock.
    if (lastExport.state === "pending" && status.closed_through < submittedId) return;
    nextRequestId = status.request_id;
    lastUsb = status.usb || { state: "error" };
    lastExport = status.export;
    if (lastExport.state === "succeeded" && submittedId !== null && lastExport.request_id !== submittedId) {
      lastExport = { state: "idle" };
    }
  } catch (_) {
    if (version !== refreshVersion) return;
    nextRequestId = null;
    lastUsb = { state: "error" };
    if (lastExport.state !== "pending") lastExport = { state: "idle" };
  } finally {
    clearTimeout(timer);
    refreshing = false;
  }
  renderExportState(lastExport, lastUsb);
  updateControls();
}

document.querySelectorAll("[data-date-target]").forEach((button) => {
  button.addEventListener("click", () => openCalendar(button.dataset.dateTarget));
});
document.querySelectorAll("[data-preset]").forEach((button) => {
  button.addEventListener("click", () => applyPreset(button.dataset.preset));
});
$("#select-all").addEventListener("click", () => {
  datasets.querySelectorAll("input").forEach((input) => { input.checked = true; });
  updateControls();
});
$("#select-none").addEventListener("click", () => {
  datasets.querySelectorAll("input").forEach((input) => { input.checked = false; });
  updateControls();
});
datasets.addEventListener("change", updateControls);
$("#calendar-prev").addEventListener("click", () => {
  calendarMonth.setUTCMonth(calendarMonth.getUTCMonth() - 1);
  renderCalendar();
});
$("#calendar-next").addEventListener("click", () => {
  calendarMonth.setUTCMonth(calendarMonth.getUTCMonth() + 1);
  renderCalendar();
});
$("#calendar-cancel").addEventListener("click", () => calendarDialog.close());
calendarGrid.addEventListener("click", (event) => {
  const value = event.target.dataset.day;
  if (!value) return;
  if (calendarTarget === "from") {
    selectedFrom = value;
    if (selectedFrom > selectedTo) selectedTo = selectedFrom;
  } else {
    selectedTo = value;
    if (selectedTo < selectedFrom) selectedFrom = selectedTo;
  }
  renderDates();
  calendarDialog.close();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const selected = selectedDatasetNames();
  if (!selected.length || actionButton.disabled || nextRequestId === null) return;
  submitting = true;
  refreshVersion += 1;
  submittedId = nextRequestId;
  nextRequestId = null;
  lastExport = { state: "running" };
  renderExportState(lastExport, lastUsb);
  updateControls();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch("/api/export/usb", {
      method: "POST",
      signal: controller.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ from: selectedFrom, to: selectedTo, datasets: selected,
        expected_identity: lastUsb.identity, request_id: submittedId }),
    });
    if (response.status >= 400 && response.status < 500 && response.status !== 408) {
      const detail = await response.json().catch(() => null);
      const code = response.status === 409 && ["usb_changed", "request_expired", "unmount_failed"].includes(detail?.detail)
        ? detail.detail : "export_failed";
      lastExport = { state: "failed", error_code: code, identity: lastUsb.identity };
      return;
    }
    if (!response.ok) lastExport = { state: "pending" };
  } catch (_) {
    lastExport = { state: "pending" };
  } finally {
    clearTimeout(timer);
    submitting = false;
    renderExportState(lastExport, lastUsb);
    updateControls();
  }
  await refresh();
});

renderDatasets();
applyPreset("week");
refresh();
window.setInterval(refresh, 3000);
