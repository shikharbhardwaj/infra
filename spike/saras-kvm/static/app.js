import RFB from "/novnc/core/rfb.js";

const status = document.getElementById("status");
const session = document.getElementById("session");
const mouse = document.getElementById("mouse");
const pasteButton = document.getElementById("paste");
const pasteDialog = document.getElementById("paste-dialog");
const pasteText = document.getElementById("paste-text");
const labels = {
  connected: "Connected",
  connecting: "Connecting to the controller",
  offline: "Controller offline, trying again",
  released: "Released: ACCE can use the KVM",
  "login-rejected": "Login rejected: check the controller password before you connect again",
};
let rfb;

async function call(action) {
  const response = await fetch(`/api/${action}`, { method: "POST" });
  if (response.status === 401 || action === "logout") return location.assign("/login");
  if (!response.ok) alert(await response.text());
}

function open() {
  rfb = new RFB(document.getElementById("screen"), `${location.origin.replace(/^http/, "ws")}/ws`);
  rfb.scaleViewport = true;
  rfb.addEventListener("connect", () => rfb.focus());
  rfb.addEventListener("disconnect", () => setTimeout(open, 2000));
}

async function refresh() {
  try {
    const response = await fetch("/api/status");
    if (response.status === 401) return location.assign("/login");
    const { state, detail, viewers, mouse: mouseOn, paste_left: pasteLeft } = await response.json();
    status.className = state;
    status.textContent = labels[state] + (state === "offline" ? ` (${detail})` : "") + (viewers > 1 ? `, ${viewers} viewers` : "");
    pasteButton.textContent = pasteLeft ? `Cancel paste (${pasteLeft} left)` : "Paste";
    pasteButton.dataset.busy = pasteLeft ? "yes" : "";
    mouse.textContent = mouseOn ? "Mouse is on" : "Mouse is off";
    mouse.dataset.action = mouseOn ? "mouse-off" : "mouse-on";
    mouse.dataset.confirm = mouseOn ? "" : "Use the mouse only in the BIOS. On the Proxmox text console it blocks the keyboard. Turn it on?";
    const idle = state === "released" || state === "login-rejected";
    session.textContent = idle ? "Connect" : "Release KVM";
    session.dataset.action = idle ? "connect" : "release";
  } catch {
    status.className = "offline";
    status.textContent = "Console server does not answer";
  }
  setTimeout(refresh, 2000);
}

function askForText() {
  pasteText.value = "";
  pasteDialog.returnValue = "";
  pasteDialog.showModal();
  return new Promise((resolve) => {
    pasteDialog.addEventListener("close", () => resolve(pasteDialog.returnValue ? pasteText.value : ""), { once: true });
  });
}

async function paste() {
  const clipboard = await navigator.clipboard?.readText().catch(() => null);
  const text = (clipboard ?? (await askForText())).replace(/[\r\n]+$/, "");
  pasteText.value = "";
  const lines = text.split("\n").length;
  if (!text) return;
  if (lines > 1 && !confirm(`The text has ${lines} lines. Each line break presses Enter on saras. Paste it?`)) return;
  const response = await fetch("/api/paste", { method: "POST", body: text });
  if (response.status === 401) return location.assign("/login");
  if (!response.ok) alert(await response.text());
}

pasteButton.addEventListener("click", async () => {
  await (pasteButton.dataset.busy ? call("cancel-paste") : paste());
  rfb?.focus();
});

for (const button of document.querySelectorAll("header button:not(#paste)")) {
  button.addEventListener("click", async () => {
    if (!button.dataset.confirm || confirm(button.dataset.confirm)) await call(button.dataset.action);
    document.getElementById("power").open = false;
    rfb?.focus();
  });
}

open();
refresh();
