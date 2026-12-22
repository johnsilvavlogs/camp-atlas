// The reusable credential travels only in a fragment and a same-origin POST body.
const fragment = location.hash.slice(1);
const invite = new URLSearchParams(fragment);
const scanning = invite.has("connect");
const inviting = scanning || invite.has("join");
let invitation = invite.get(scanning ? "connect" : "join");
const valid = /^[A-Za-z0-9_-]{43}$/;
const heading = document.getElementById("connect-title");
const message = document.getElementById("connect-message");
const connect = document.getElementById("connect-action");
const cancel = document.getElementById("connect-cancel");
const direct = document.body.dataset.direct === "true";
let waiting = false;
let timer;
let pending;
let failures = 0;

function destination() {
  const [name, query] = fragment.split("?");
  const params = inviting || invite.has("pair") ? invite : new URLSearchParams(query);
  const requested = params === invite ? params.get("view") : name;
  const member = params.get("character") || params.get("sheet");
  const view = ["map", "terrain", "compare"].includes(requested) ? "map" :
    requested === "sheet" || (!requested && member) ? "sheet" : "atlas";
  const result = new URLSearchParams();
  const player = params.get("player");
  if (/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(player || "")) {
    result.set("player", player.toLowerCase());
  }
  if (/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(member || "")) {
    result.set("character", member.toLowerCase());
  }
  if (view === "sheet" && ["equipment", "backpack", "conditions", "spellbook"].includes(params.get("section"))) {
    result.set("section", params.get("section"));
  }
  return "#" + view + (result.size ? "?" + result : "");
}

const target = location.pathname + location.search + destination();
history.replaceState(null, "", target);

function ready(text) {
  waiting = false;
  clearTimeout(timer);
  heading.textContent = "Connect this screen";
  message.textContent = text || (invitation || direct
    ? "Open the shared map and party on this device."
    : "Tap Connect, then approve this screen on the game PC. You can also scan the QR code on the PC.");
  connect.disabled = false;
  connect.hidden = false;
  connect.textContent = "Connect";
  cancel.hidden = true;
}

function retryClaim() {
  clearTimeout(timer);
  if (!document.hidden && waiting) timer = setTimeout(() => submit("claim"), Math.min(5000, 1500 * (1 + failures)));
}

async function submit(action) {
  if (pending) return;
  clearTimeout(timer);
  const controller = new AbortController();
  pending = controller;
  const timeout = setTimeout(() => controller.abort(), 7000);
  const body = new URLSearchParams({action});
  if (action === "invite") body.set("invitation", invitation);
  if (action !== "claim") {
    connect.disabled = true;
    cancel.disabled = true;
    if (action !== "cancel") connect.textContent = "Connecting…";
  }
  try {
    const response = await fetch("/connect", {method:"POST", body, signal:controller.signal, cache:"no-store"});
    if (pending !== controller) return;
    failures = 0;
    if (action === "cancel") {
      ready("Request cancelled. Connect again when you’re ready.");
      connect.focus();
    } else if (response.status === 204) {
      waiting = false;
      invitation = null;
      heading.textContent = "Connected";
      message.textContent = "Opening Camp Atlas…";
      connect.hidden = cancel.hidden = true;
      location.reload();
    } else if (response.status === 202) {
      message.textContent = "Open Screens in Camp Atlas on the game PC and choose Approve.";
      if (!waiting) {
        waiting = true;
        heading.textContent = "Waiting for the PC";
        connect.hidden = true;
        cancel.hidden = false;
        cancel.disabled = false;
        cancel.focus();
      }
      retryClaim();
    } else if (response.status === 429) {
      ready("This PC has received too many requests. Wait a minute or remove an unused device from Screens.");
    } else if (response.status === 403) {
      invitation = null;
      ready(action === "invite" ? "This link was replaced. Scan the current QR code or choose Connect."
        : "The PC didn’t approve this request. You can try again or scan the QR code on the PC.");
      connect.focus();
    } else {
      ready("Sharing is unavailable. Open Screens on the game PC, then try again.");
    }
  } catch {
    if (pending !== controller) return;
    if (waiting && action === "claim") {
      failures++;
      message.textContent = failures < 3 ? "Reconnecting to your game PC…" :
        "Waiting for the PC to reconnect. Check that both devices are on the same Wi-Fi.";
      retryClaim();
    } else {
      ready("Can’t reach the PC. Check that both devices are on the same Wi-Fi and sharing is on.");
    }
  } finally {
    clearTimeout(timeout);
    if (pending === controller) {
      pending = null;
      cancel.disabled = false;
    }
  }
}

connect.addEventListener("click", () => {
  failures = 0;
  submit(invitation ? "invite" : "request");
});
cancel.addEventListener("click", () => {
  pending?.abort();
  pending = null;
  submit("cancel");
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(timer);
  else if (waiting && !pending) submit("claim");
});
window.addEventListener("online", () => {
  if (waiting && !pending) submit("claim");
});
// Pasting a link over the plain address can navigate within this document.
// Run the normal entry path so the replacement link is used and scrubbed.
window.addEventListener("hashchange", () => {
  const next = new URLSearchParams(location.hash.slice(1));
  if (next.has("connect") || next.has("join") || next.has("pair")) location.reload();
});

if (inviting && !valid.test(invitation || "")) {
  invitation = null;
  ready("This link is incomplete. Scan the QR code on the PC or tap Connect to request access.");
} else if (invite.has("pair")) {
  ready("Your PC now uses one reusable link. Scan the QR code in Screens or tap Connect to request access.");
} else {
  ready();
  if (scanning) submit("invite");
  else if (!inviting && document.body.dataset.pending === "true") submit("claim");
}
