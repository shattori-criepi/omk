const rebootButton = document.querySelector("#system-reboot"), shutdownButton = document.querySelector("#system-shutdown"), message = document.querySelector("#system-message"), confirmDialog = document.querySelector("#system-confirm"), confirmMessage = document.querySelector("#system-confirm-message"), cancelButton = document.querySelector("#system-confirm-cancel"), executeButton = document.querySelector("#system-confirm-execute");
let requestedAction = null;

const actions = {
  reboot: {path: "/system/reboot", confirm: "OMKを再起動しますか？", progress: "OMKを再起動しています…"},
  shutdown: {path: "/system/shutdown", confirm: "OMKをシャットダウンします。\nシャットダウン後は電源を入れ直すまで利用できません。\n実行しますか？", progress: "OMKをシャットダウンしています…"},
};

async function bootMarker() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 4000);
  try {
    const response = await fetch("/health", {cache: "no-store", signal: controller.signal});
    return response.ok ? response.headers.get("X-OMK-Boot") : null;
  } catch (_) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function requestPower(action) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 60000);
  try {
    const response = await fetch(`/api/admin${action.path}`, {
      method: "POST", headers: {"Content-Type": "application/json"}, signal: controller.signal,
    });
    const data = await response.json().catch(() => null);
    if (response.ok && data?.accepted === true) return "accepted";
    if (data?.accepted === false || response.status === 503 || (response.status >= 400 && response.status < 500)
        || ["system_reboot_failed", "system_shutdown_failed"].includes(data?.detail?.code)) {
      message.textContent = response.status === 503 && typeof data?.detail === "string"
        ? data.detail : "操作を実行できませんでした。設定を確認してください。";
      return "rejected";
    }
  } catch (_) {
    // A shutdown or reboot may interrupt the response after acceptance.
  } finally {
    clearTimeout(timer);
  }
  return "unknown";
}

function setBusy(busy) { rebootButton.disabled = busy; shutdownButton.disabled = busy; executeButton.disabled = busy; }
function openConfirmation(action) { requestedAction = action; confirmMessage.textContent = actions[action].confirm; confirmDialog.showModal(); }

function waitForReboot(previous, deadline) {
  window.setTimeout(async () => {
    const current = await bootMarker();
    if (previous && current && current !== previous) {
      window.location.assign("/display");
    } else if (Date.now() >= deadline) {
      message.textContent = "再起動を確認できません。再操作の前にGatewayの状態を確認してください。";
      setBusy(false);
    } else {
      waitForReboot(previous, deadline);
    }
  }, 5000);
}

async function executeAction() {
  if (!requestedAction || executeButton.disabled) return;
  const name = requestedAction;
  requestedAction = null;
  const action = actions[name];
  confirmDialog.close();
  setBusy(true);
  message.textContent = "操作を要求しています…";
  const previous = name === "reboot" ? await bootMarker() : null;
  const result = await requestPower(action);
  if (result === "rejected") {
    setBusy(false);
    return;
  }
  message.textContent = result === "accepted" ? action.progress
    : "受付を確認できません。操作が進んでいる可能性があります。しばらくお待ちください。";
  if (name === "reboot") {
    waitForReboot(previous, Date.now() + 120000);
  } else {
    window.setTimeout(() => {
      message.textContent = result === "accepted"
        ? "シャットダウンを受け付けました。電源を切る前にGatewayの停止を確認してください。"
        : "停止を確認できません。再操作の前にGatewayの状態を確認してください。";
      setBusy(false);
    }, 120000);
  }
}

rebootButton.addEventListener("click", () => openConfirmation("reboot"));
shutdownButton.addEventListener("click", () => openConfirmation("shutdown"));
cancelButton.addEventListener("click", () => { requestedAction = null; confirmDialog.close(); });
executeButton.addEventListener("click", executeAction);
