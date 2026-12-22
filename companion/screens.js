const endpoint = "/api/screens";
const headers = {"X-Camp-Atlas": "screens"};
const refreshDelay = 2000;

const markup = `
  <header class="ca-screens-heading">
    <img class="ca-screens-mark" src="/camp-atlas.png" width="36" height="36" alt="">
    <div>
      <h1 id="screens-title" tabindex="-1">Camp Atlas</h1>
    </div>
    <button class="ca-screen-close" data-role="close" type="button" aria-label="Close screens" hidden>×</button>
  </header>
  <div class="ca-view-choices" role="group" aria-label="Camp Atlas preferences">
    <button type="button" data-role="show-screens" aria-pressed="true" aria-controls="sharing-pane">Screens</button>
    <button type="button" data-role="show-settings" aria-pressed="false" aria-controls="settings-pane">Settings</button>
  </div>
  <div class="ca-screens-content">
    <div id="sharing-pane">
    <section class="ca-screen-monitor ca-screen-section" data-role="monitor" aria-labelledby="screens-monitor-title" hidden>
      <div>
        <h2 id="screens-monitor-title">Second monitor</h2>
        <p>Move the map to your other display, then choose Fullscreen.</p>
      </div>
      <a class="ca-screen-button" data-role="window" target="_blank" rel="noopener noreferrer">Open another window</a>
      <div class="ca-screen-window-fallback" data-role="window-fallback" hidden>
        <p>The browser blocked the new window. Open the map in a tab and drag that tab to your other display.</p>
        <a class="ca-screen-button" data-role="window-tab" target="_blank" rel="noopener noreferrer">Open map in a new tab</a>
      </div>
    </section>

    <section class="ca-screen-sharing" aria-labelledby="screens-sharing-title">
      <div class="ca-screen-share-copy">
        <h2 id="screens-sharing-title">Phone, tablet or computer</h2>
        <p class="ca-screen-lead" data-role="lead" role="status">Checking screen sharing…</p>
        <p class="ca-screen-campaign" data-role="campaign" hidden></p>
        <button class="ca-screen-button ca-screen-primary" data-action="start" type="button" hidden>Start sharing</button>
        <button class="ca-screen-button ca-screen-primary" data-action="copy" type="button" hidden>Copy link</button>
        <div class="ca-screen-networks" data-role="networks" hidden></div>
      </div>
      <figure class="ca-screen-invitation" data-role="invitation" hidden>
        <img data-role="qr" width="172" height="172" alt="Camp Atlas connection QR code">
        <figcaption data-role="scan">Scan with your camera</figcaption>
      </figure>
      <div class="ca-screen-address" data-role="network-address" hidden>
        <div>
          <strong>Open in a browser</strong>
          <p data-role="address-help"></p>
        </div>
        <code data-role="local-url"></code>
      </div>
    </section>


    <section class="ca-screen-section ca-screen-approvals" data-role="approvals" aria-labelledby="screens-approval-title" hidden>
      <h2 id="screens-approval-title" tabindex="-1">Waiting for approval</h2>
      <ul class="ca-screen-list" data-role="pending"></ul>
    </section>

    <section class="ca-screen-section" data-role="connected" aria-labelledby="screens-connected-title" hidden>
      <h2 id="screens-connected-title">Devices</h2>
      <ul class="ca-screen-list" data-role="devices"></ul>
    </section>

    <details class="ca-screen-section ca-screen-details" data-role="certificate" hidden>
      <summary>Set up the iPhone certificate</summary>
      <ol>
        <li>On the iPhone at <strong data-role="phone"></strong>, join the same Wi-Fi as the PC. Open this address to download the Camp Atlas certificate. <code data-role="certificate-url"></code></li>
        <li>Compare the downloaded certificate’s SHA-256 fingerprint with this value from the PC before installing it. <code data-role="fingerprint"></code>
          <p>If you can’t verify the fingerprint on the iPhone, transfer the certificate through a channel you already trust.</p>
        </li>
        <li>Install the verified profile in <strong>Settings → General → VPN &amp; Device Management</strong>.</li>
        <li>In <strong>Settings → General → About → Certificate Trust Settings</strong>, enable trust for the verified Camp Atlas CA. Then scan the QR code or open <code data-role="address"></code> in Safari.</li>
      </ol>
    </details>

    </div>
    <div id="settings-pane" hidden>
      <section class="ca-screen-section" data-role="map-options" hidden>
        <h2>Map</h2>
        <label class="ca-screen-toggle">
          <input data-role="fog" type="checkbox" checked>
          <span>Fog of war<small>Use saved exploration and reveal ground near the live party on this screen.</small></span>
        </label>
      </section>
      <section class="ca-screen-section ca-power" data-role="power-saver-option" hidden>
        <h2>Game updates</h2>
        <label class="ca-screen-toggle">
          <input data-role="power-saver" type="checkbox" aria-labelledby="screens-power-saver-label" aria-describedby="screens-power-saver-help">
          <span><span id="screens-power-saver-label">Automatic Power Saving</span>
            <small id="screens-power-saver-help">When all maps and character sheets have been hidden or closed for 30 seconds, gear and spell updates pause. They resume when you return. Your devices stay signed in.</small></span>
        </label>
      </section>
      <p class="ca-power-message" data-role="power-message" role="status">Checking game updates…</p>
      <section class="ca-screen-section ca-sharing-options" data-role="manage" hidden>
        <h2>Screen sharing</h2>
        <label class="ca-screen-toggle" data-role="direct-option">
          <input data-role="direct" type="checkbox" aria-describedby="screens-direct-help">
          <span>Let devices join without approval <small id="screens-direct-help">Turn this off to approve new visitors at the browser address. The QR and private invitation will still work.</small></span>
        </label>
        <div class="ca-screen-actions">
          <button class="ca-screen-button ca-screen-quiet" data-action="confirm-reset" type="button">Reset link</button>
          <button class="ca-screen-button ca-screen-quiet" data-action="confirm-stop" type="button">Stop sharing</button>
        </div>
        <div class="ca-screen-confirm" data-role="confirm" hidden>
          <p data-role="confirm-message"></p>
          <div class="ca-screen-actions">
            <button class="ca-screen-button ca-screen-primary" data-role="confirm-button" type="button"></button>
            <button class="ca-screen-button ca-screen-quiet" data-action="cancel" type="button">Cancel</button>
          </div>
        </div>
      </section>
      <section class="ca-screen-section ca-keys">
        <h2>Map shortcuts</h2>
        <dl><div><dt>Party</dt><dd><kbd>P</kbd></dd></div><div><dt>Legend</dt><dd><kbd>J</kbd></dd></div>
          <div><dt>Inventory</dt><dd><kbd>I</kbd></dd></div><div><dt>Spellbook</dt><dd><kbd>K</kbd></dd></div>
          <div><dt>Recenter</dt><dd><kbd>Home</kbd></dd></div><div><dt>Close panel</dt><dd><kbd>Esc</kbd></dd></div></dl>
      </section>
    </div>
    <p class="ca-screen-notice" data-role="notice" role="status" hidden></p>
    <p class="ca-screen-error" data-role="error" role="alert" tabindex="-1" hidden></p>
    <p class="ca-screen-visually-hidden" data-role="announcement" role="status"></p>
  </div>`;

const confirmations = {
  reset: {label: "Reset and sign out", message: "This signs out every device and replaces the QR code and link. Use the new link to reconnect."},
  stop: {label: "Stop sharing", message: "Phones and tablets will disconnect until you start sharing again."},
};

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function windowAddress(raw, currentIsDesktop, campaign, character) {
  for (const candidate of [raw, currentIsDesktop && `${location.origin}/`].filter(Boolean)) {
    try {
      const url = new URL(candidate);
      if (!/^https?:$/.test(url.protocol) || url.username || url.password ||
          !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) continue;
      if (campaign && (currentIsDesktop || !url.searchParams.has("campaign"))) url.searchParams.set("campaign", campaign);
      url.hash = character ? "atlas?" + new URLSearchParams({character}) : "atlas";
      return url.href;
    } catch {
      // The standalone admin has no known desktop window until it receives a loopback URL.
    }
  }
  return "";
}

async function screenStatus(signal, fields) {
  const options = {headers, signal, cache: "no-store"};
  if (fields) {
    options.method = "POST";
    options.body = new URLSearchParams(fields);
    options.headers = {...headers, "Content-Type": "application/x-www-form-urlencoded"};
  }
  let response;
  try {
    response = await fetch(endpoint, options);
  } catch (error) {
    if (signal.aborted) throw error;
    throw new Error("Can’t reach Camp Atlas. Reopen Screens on the PC and try again.", {cause: error});
  }
  const value = await response.json().catch(() => null);
  const valid = fields?.action === "power-saver" ? typeof value?.powerSaver === "boolean" : value?.phase;
  if (!response.ok || !valid) {
    throw new Error(value?.message || "Screen sharing is unavailable. Reopen Screens on the PC and try again.");
  }
  return value;
}

async function copyLink(link, root) {
  try {
    await navigator.clipboard.writeText(link);
    return;
  } catch {
    // Loopback normally has Clipboard access. Some embedded windows only support the selection fallback.
  }
  const selection = window.getSelection();
  if (!selection) throw new Error("Clipboard unavailable");
  const original = [...Array(selection.rangeCount)].map((_, index) => selection.getRangeAt(index).cloneRange());
  const scratch = document.createElement("span");
  scratch.className = "ca-screen-copy-buffer";
  scratch.setAttribute("aria-hidden", "true");
  scratch.textContent = link;
  root.append(scratch);
  const range = document.createRange();
  range.selectNodeContents(scratch);
  selection.removeAllRanges();
  selection.addRange(range);
  try {
    if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
  } finally {
    selection.removeAllRanges();
    for (const previous of original) selection.addRange(previous);
    scratch.remove();
  }
}

function deviceRow(request) {
  const item = document.createElement("li");
  item.innerHTML = `<div><strong></strong><p></p></div><div class="ca-screen-actions"></div>`;
  const actions = request ? [["allow", "Approve"], ["deny", "Decline"]] : [["disconnect", "Sign out"]];
  for (const [action, label] of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.action = action;
    button.className = `ca-screen-button ${action === "allow" ? "ca-screen-primary" : "ca-screen-quiet"}`;
    button.textContent = label;
    item.lastElementChild.append(button);
  }
  return item;
}

function updateDevices(list, records, nodes, request = false) {
  const remaining = new Set(nodes.keys());
  for (const {id, label, peer, active} of records) {
    let item = nodes.get(id);
    if (!item) {
      item = deviceRow(request);
      nodes.set(id, item);
      list.append(item);
    }
    remaining.delete(id);
    setText(item.querySelector("strong"), label);
    setText(item.querySelector("p"), request ? peer : `${active ? "Recently active" : "Saved device"} · ${peer}`);
    for (const button of item.querySelectorAll("button")) {
      button.dataset.id = id;
      const accessibleName = `${button.textContent} ${label} (${peer})`;
      if (button.getAttribute("aria-label") !== accessibleName) button.setAttribute("aria-label", accessibleName);
    }
  }
  for (const id of remaining) {
    nodes.get(id).remove();
    nodes.delete(id);
  }
}

function mount(root, {campaign, character, settings = false, embedded = false, fog} = {}) {
  root.innerHTML = markup;
  const role = name => root.querySelector(`[data-role="${name}"]`);
  const action = name => root.querySelector(`[data-action="${name}"]`);
  const title = root.querySelector("#screens-title");
  const close = role("close");
  const direct = role("direct");
  const powerSaver = role("power-saver");
  const qr = role("qr");
  const lifetime = new AbortController();
  const requests = new Map();
  const devices = new Map();
  let state = {};
  let timer;
  let copyTimer;
  let read;
  let busy = false;
  let networkSignature;
  let previousQr;
  let pendingCount = 0;
  let confirmationSource;

  close.hidden = !embedded;
  if (fog || location.pathname === "/screens") {
    role("map-options").hidden = false;
    const checkbox = role("fog");
    const preference = "camp-atlas-fog";
    const syncFog = () => {
      try { checkbox.checked = localStorage.getItem(preference) !== "off"; }
      catch { checkbox.checked = true; }
    };
    if (fog) checkbox.checked = fog.value;
    else syncFog();
    checkbox.onchange = () => {
      if (fog) fog.set(checkbox.checked);
      else try { localStorage.setItem(preference, checkbox.checked ? "on" : "off"); }
      catch { notice("This browser couldn’t store the setting. Change it in the map legend.", true); }
    };
    window.addEventListener("storage", event => {
      if (event.key === preference || event.key === null) syncFog();
    }, {signal: lifetime.signal});
  }
  close.addEventListener("click", () => root.close());

  function notice(text, error = false) {
    const message = role(error ? "error" : "notice");
    if (message.hidden && !text) return;
    message.hidden = !text;
    setText(message, text);
  }

  function clearConfirmation(restoreFocus = false) {
    if (role("confirm").hidden) return;
    role("confirm").hidden = true;
    if (restoreFocus) confirmationSource?.focus();
    confirmationSource = null;
  }

  const sharingPane = root.querySelector("#sharing-pane");
  const settingsPane = root.querySelector("#settings-pane");
  const panes = [role("show-screens"), role("show-settings")];
  function choosePane(showSettings) {
    clearConfirmation();
    settingsPane.hidden = !showSettings;
    sharingPane.hidden = showSettings;
    panes[0].setAttribute("aria-pressed", String(!showSettings));
    panes[1].setAttribute("aria-pressed", String(showSettings));
    close.setAttribute("aria-label", showSettings ? "Close settings" : "Close screens");
    if (embedded) {
      root.scrollTop = 0;
    } else {
      history.replaceState(null, "", location.pathname + location.search + (showSettings ? "#settings" : ""));
    }
  }
  panes.forEach((pane, index) => pane.addEventListener("click", () => choosePane(index === 1)));
  choosePane(settings);
  if (!embedded) window.addEventListener("hashchange", () => choosePane(location.hash === "#settings"),
    {signal: lifetime.signal});

  function renderNetworks(networks) {
    const signature = JSON.stringify(networks);
    if (signature === networkSignature) return;
    networkSignature = signature;
    role("networks").replaceChildren(...networks.map(({bind, network, networkName, adapter}) => {
      const button = document.createElement("button");
      button.className = "ca-screen-button ca-screen-network";
      button.type = "button";
      button.dataset.action = "network";
      button.dataset.bind = bind;
      button.dataset.network = network;
      const name = document.createElement("strong");
      name.textContent = networkName || adapter || bind;
      button.append(name);
      const detail = document.createElement("small");
      detail.textContent = [adapter !== name.textContent && adapter, bind !== name.textContent && bind].filter(Boolean).join(" · ");
      if (detail.textContent) button.append(detail);
      return button;
    }));
  }

  function render(value) {
    const focused = root.contains(document.activeElement) ? document.activeElement : null;
    state = value;
    const {phase, message, name, address, link, qrVersion, phone, desktopUrl} = value;
    const ready = phase === "ready";
    const choose = phase === "choose-network";
    const startable = ["off", "stopped", "error", "declined"].includes(phase);
    const canStart = startable && (embedded || location.pathname === "/screens" || phase !== "stopped");
    const pending = ready ? (value.pending || []) : [];
    const connected = ready ? (value.devices || []) : [];

    root.dataset.phase = phase;
    const offLead = "Use a trusted network. Anyone on it can view your campaign while sharing is on.";
    const descriptions = {
      loading: "Checking screen sharing…",
      ready: value.direct ? "Scan the QR code or open the address below on the same network. Anyone on that network can join." :
        "Scan the QR or use the private link to connect. Other visitors need your approval.",
      starting: "Checking Windows network access… You can keep using the map.",
      "choose-network": "Choose the network your phone or tablet is using.",
      stopped: canStart ? "Sharing is stopped. Start it again when you need another screen." : "Sharing is stopped. Reopen Screens in Camp Atlas on the PC to start again.",
    };
    const lead = choose ? message || descriptions[phase] : descriptions[phase] || offLead;
    setText(role("lead"), lead);
    role("campaign").hidden = !ready || !name;
    if (ready && name) setText(role("campaign"), value.previousVersion
      ? `Sharing ${name} from the previous version. Stop and start sharing to update connected devices.`
      : `Sharing ${name}`);
    action("start").hidden = !canStart;
    setText(action("start"), ["error", "declined"].includes(phase) ? "Try again" : "Start sharing");
    action("copy").hidden = !ready || !link;
    if (!copyTimer) setText(action("copy"), value.direct ? "Copy address" : "Copy private link");
    setText(action("confirm-reset"), value.direct ? "Sign out all devices" : "Reset link");
    role("networks").hidden = !choose;
    if (choose) renderNetworks(value.networks || []);

    const key = ready && qrVersion != null ? String(qrVersion) : null;
    role("invitation").hidden = key === null;
    if (previousQr !== key) {
      previousQr = key;
      if (key !== null) {
        qr.hidden = false;
        qr.src = `/screens/qr.png?v=${encodeURIComponent(key)}`;
        setText(role("scan"), "Scan with your camera");
      } else qr.removeAttribute("src");
    }

    const target = windowAddress(desktopUrl, embedded || location.pathname === "/screens", campaign || value.campaign, character);
    role("monitor").hidden = !target;
    if (target && role("window").href !== target) {
      role("window").href = role("window-tab").href = target;
    }
    role("window").classList.toggle("ca-screen-primary", !ready);
    role("approvals").hidden = !pending.length;
    role("connected").hidden = !connected.length;
    const approvalTitle = pending.length > 1 ? `${pending.length} devices waiting for approval` : "Waiting for approval";
    setText(root.querySelector("#screens-approval-title"), approvalTitle);
    if (pending.length !== pendingCount) {
      pendingCount = pending.length;
      setText(role("announcement"), pendingCount ? approvalTitle : "");
    }
    updateDevices(role("pending"), pending, requests, true);
    updateDevices(role("devices"), connected, devices);

    role("manage").hidden = !ready;
    role("direct-option").hidden = !ready || typeof value.direct !== "boolean";
    direct.checked = Boolean(value.direct);
    role("power-saver-option").hidden = typeof value.powerSaver !== "boolean";
    powerSaver.checked = value.powerSaver === true;
    const unavailable = role("power-message");
    unavailable.hidden = !role("power-saver-option").hidden;
    if (unavailable.hidden === false && phase !== "loading") {
      setText(unavailable, embedded || location.pathname === "/screens"
        ? "The game’s update setting is unavailable. Check that Camp Atlas can read and write the local export folder."
        : "Open Settings in Camp Atlas on the game PC to change Automatic Power Saving.");
    }
    setText(panes[0], pending.length ? "Screens (" + pending.length + ")" : "Screens");
    role("network-address").hidden = !ready || !address;
    setText(role("local-url"), ready && address ? address : "");
    setText(role("address-help"), value.direct ? "Choose Connect. No code or approval needed." :
      "Choose Connect, then Approve on this PC.");
    if (!ready) clearConfirmation();

    role("certificate").hidden = !ready || !phone;
    if (ready && phone) {
      setText(role("phone"), phone.peer || "");
      setText(role("certificate-url"), phone.certificateUrl || "");
      setText(role("fingerprint"), phone.fingerprint || "");
      setText(role("address"), address || "");
    }

    notice(["error", "declined"].includes(phase) ? message || "Couldn’t start sharing. Try again when you’re ready." : "", true);
    if (focused && (!root.contains(focused) || focused.closest("[hidden]"))) {
      if (!settingsPane.hidden) {
        panes[1].focus();
        return;
      }
      (root.querySelector("[data-role=networks]:not([hidden]) button, [data-action=copy]:not([hidden]), [data-action=start]:not([hidden])") || title).focus();
    }
  }

  qr.addEventListener("error", () => {
    qr.hidden = true;
    setText(role("scan"), "Can’t load the QR code. Use the browser address.");
  });

  function schedule() {
    clearTimeout(timer);
    if (!lifetime.signal.aborted && !document.hidden && !busy && !read) {
      timer = setTimeout(refresh, state.phase === "starting" ? 400 : refreshDelay);
    }
  }

  async function refresh() {
    if (busy || read || lifetime.signal.aborted || document.hidden) return;
    read = new AbortController();
    const current = read;
    try {
      const value = await screenStatus(current.signal);
      if (!current.signal.aborted) render(value);
    } catch (error) {
      if (!current.signal.aborted) {
        if (!state.phase) render({phase: "error", message: error.message});
        else notice(error.message, true);
      }
    } finally {
      if (read === current) read = null;
      schedule();
    }
  }

  async function mutate(fields) {
    if (busy) return;
    busy = true;
    root.setAttribute("data-busy", "");
    read?.abort();
    clearTimeout(timer);
    notice("");
    notice("", true);
    if (fields.action === "start") setText(role("lead"), "Starting screen sharing…");
    try {
      const result = await screenStatus(lifetime.signal, fields);
      if (fields.action === "power-saver") {
        render({...state, powerSaver: result.powerSaver});
        setText(role("announcement"), result.powerSaver ? "Automatic Power Saving on." : "Automatic Power Saving off.");
        return;
      }
      render(result);
      clearConfirmation(true);
      if (fields.action === "stop" && state.phase === "stopped") {
        choosePane(false);
        (action("start").hidden ? panes[0] : action("start")).focus();
      }
      if (fields.action === "reset" && state.phase === "ready") {
        notice(state.direct ? "All devices signed out. They can choose Connect to rejoin." :
          "Link replaced. Use the new QR code or private link to reconnect.");
      }
      if (fields.action === "allow" && state.phase === "ready") notice("Device approved.");
    } catch (error) {
      if (!lifetime.signal.aborted) {
        render(state);
        direct.checked = Boolean(state.direct);
        notice(error.message, true);
        role("error").focus();
      }
    } finally {
      busy = false;
      root.removeAttribute("data-busy");
      schedule();
    }
  }

  root.addEventListener("click", async event => {
    const button = event.target.closest("button[data-action]");
    if (!button || busy) return;
    const {action: name, id, bind, network} = button.dataset;
    if (name === "start" || name === "network") {
      const fields = {action: "start", campaign: campaign || state.campaign || ""};
      if (name === "network") Object.assign(fields, {bind, network});
      await mutate(fields);
    } else if (name === "copy") {
      try {
        const publicAddress = state.direct;
        await copyLink(publicAddress ? state.address : state.link, root);
        const copied = publicAddress ? "Address copied" : "Link copied";
        setText(button, copied);
        setText(role("announcement"), copied + ".");
        clearTimeout(copyTimer);
        copyTimer = setTimeout(() => {
          copyTimer = null;
          setText(button, state.direct ? "Copy address" : "Copy private link");
        }, 2500);
      } catch {
        notice("Clipboard unavailable. Open the browser address below and choose Connect.", true);
      }
    } else if (name.startsWith("confirm-")) {
      const change = name.slice("confirm-".length);
      confirmationSource = button;
      role("confirm").hidden = false;
      const signOut = change === "reset" && state.direct;
      setText(role("confirm-message"), signOut ?
        "This signs out all devices and replaces the invitation. Anyone on this network can still choose Connect to rejoin." :
        confirmations[change].message);
      const confirm = role("confirm-button");
      confirm.dataset.action = change;
      setText(confirm, signOut ? "Sign out everyone" : confirmations[change].label);
      action("cancel").focus();
    } else if (name === "cancel") {
      clearConfirmation(true);
    } else {
      await mutate(id ? {action: name, id} : {action: name});
    }
  });

  direct.addEventListener("change", () => {
    if (busy) direct.checked = Boolean(state.direct);
    else mutate({action: direct.checked ? "direct-on" : "direct-off"});
  });

  powerSaver.addEventListener("change", () => {
    if (busy) powerSaver.checked = state.powerSaver === true;
    else mutate({action: "power-saver", enabled: String(powerSaver.checked)});
  });

  role("window").addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const map = window.open("about:blank", "_blank", "popup,width=1200,height=850");
    if (map) {
      map.opener = null;
      map.location.replace(event.currentTarget.href);
      role("window-fallback").hidden = true;
    } else {
      role("window-fallback").hidden = false;
      role("window-tab").focus();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(timer);
      read?.abort();
    } else refresh();
  }, {signal: lifetime.signal});

  function unmount() {
    lifetime.abort();
    read?.abort();
    clearTimeout(timer);
    clearTimeout(copyTimer);
  }

  render({phase: "loading"});
  refresh();
  return unmount;
}

function loadStylesheet() {
  return new Promise(resolve => {
    let link = document.querySelector('link[rel="stylesheet"][href="/pair.css"]');
    if (link?.sheet) return resolve();
    const existing = Boolean(link);
    if (!link) {
      link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = "/pair.css";
    }
    link.addEventListener("load", resolve, {once: true});
    link.addEventListener("error", () => {
      link.remove();
      resolve();
    }, {once: true});
    if (!existing) document.head.append(link);
  });
}

export async function openScreens({campaign, character, settings = false, fog, returnFocus = document.activeElement} = {}) {
  await loadStylesheet();
  if (document.querySelector("dialog.ca-screens")) return;
  const dialog = document.createElement("dialog");
  dialog.className = "ca-screens";
  dialog.setAttribute("aria-labelledby", "screens-title");
  document.body.append(dialog);
  const unmount = mount(dialog, {campaign, character, settings, fog, embedded: true});
  dialog.addEventListener("close", () => {
    unmount();
    dialog.remove();
    if (returnFocus?.isConnected) returnFocus.focus();
  }, {once: true});
  dialog.showModal();
  dialog.querySelector("#screens-title").focus();
}

const standalone = document.getElementById("screens-root");
if (standalone) mount(standalone, {settings: location.hash === "#settings", campaign: new URLSearchParams(location.search).get("campaign")});
