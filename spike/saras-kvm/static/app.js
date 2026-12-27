import RFB from "/novnc/core/rfb.js";

const status = document.getElementById("status");
const session = document.getElementById("session");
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
  if (response.status === 401 || action === "logout") location.assign("/login");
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
    const { state, detail, viewers } = await response.json();
    status.className = state;
    status.textContent = labels[state] + (state === "offline" ? ` (${detail})` : "") + (viewers > 1 ? `, ${viewers} viewers` : "");
    const idle = state === "released" || state === "login-rejected";
    session.textContent = idle ? "Connect" : "Release KVM";
    session.dataset.action = idle ? "connect" : "release";
  } catch {
    status.className = "offline";
    status.textContent = "Console server does not answer";
  }
  setTimeout(refresh, 2000);
}

for (const button of document.querySelectorAll("button")) {
  button.addEventListener("click", async () => {
    if (!button.dataset.confirm || confirm(button.dataset.confirm)) await call(button.dataset.action);
    rfb?.focus();
  });
}

open();
refresh();
