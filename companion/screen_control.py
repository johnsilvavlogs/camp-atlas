"""PC-only management for the optional Camp Atlas second-screen listener."""

from functools import lru_cache
from hashlib import sha256
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode
from uuid import uuid4


APPLICATION = "bg3-camp-atlas-tablet"
VERSION = 3
PORT = 48744
ROOT = Path(__file__).resolve().parent
CONTROL_HEADER = "X-Camp-Atlas"
CONTROL_PATH = "/api/screens"
QR_PATH = "/screens/qr.png"
POWER_SAVER_ACTION = "power-saver"
DEVICE_ID = re.compile(r"[0-9a-f]{24}")
SCOPE_ID = re.compile(r"[0-9a-f]{64}")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43}")
CONTROL_ACTIONS = {"reset", "stop", "direct-on", "direct-off"}
DEVICE_ACTIONS = {"allow", "deny", "disconnect"}


def send_bytes(handler, status, data, kind, *, body=True):
    handler.send_response(status)
    handler.send_header("Content-Type", kind)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if body:
        handler.wfile.write(data)


def send_state(handler, value, status=HTTPStatus.OK, *, body=True):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    send_bytes(handler, status, data, "application/json; charset=utf-8", body=body)


def read_form(handler, *, limit=512):
    """Only same-origin submissions with a small, unambiguous, length-delimited body."""
    handler.close_connection = True
    origin = "https://" if getattr(handler.server, "secure", False) else "http://"
    origin += handler.headers["Host"]
    origins = handler.headers.get_all("Origin")
    if origins is None:
        refs = handler.headers.get_all("Referer", [])
        trusted = len(refs) == 1 and refs[0].startswith(origin + "/")
    else:
        trusted = origins == [origin]
    if (not trusted or handler.headers.get_all("Transfer-Encoding")
            or handler.headers.get_content_type() != "application/x-www-form-urlencoded"
            or len(handler.headers.get_all("Content-Type", [])) != 1):
        raise PermissionError
    length = handler.headers.get_all("Content-Length", [])
    if len(length) != 1 or not re.fullmatch(r"[0-9]{1,4}", length[0]) or not 0 < int(length[0]) <= limit:
        raise ValueError
    data = handler.rfile.read(int(length[0]))
    if len(data) != int(length[0]):
        raise ValueError
    form = parse_qs(data.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                    max_num_fields=4, errors="strict")
    if any(len(values) != 1 for values in form.values()):
        raise ValueError
    return {key: values[0] for key, values in form.items()}


def feed_key(feed, *, snapshot=None):
    campaign = feed.campaign
    if campaign:
        campaign = {
            "name": campaign["name"], "sessionId": campaign["sessionId"],
            "avatars": sorted(campaign["avatars"]),
            "legacyAvatars": sorted(campaign.get("legacyAvatars", campaign["avatars"])),
            "otherLegacyAvatars": sorted(campaign.get("_otherLegacyAvatars", ())),
        }
    saved = feed.saved.path if snapshot is None else snapshot
    scope = {"live": str(feed.live.path.resolve()), "saved": str(saved.resolve()), "profile": campaign}
    return sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()


def _earlier_import(feed, slug, fingerprint):
    """Match an installed sibling's previous import without relaxing the live or player identity."""
    profile = feed.campaign
    current = feed.saved.path
    if (not profile or slug != "campaign-" + profile["sessionId"].casefold()
            or not isinstance(fingerprint, str) or not SCOPE_ID.fullmatch(fingerprint)):
        return False
    generated = re.compile(re.escape(slug) + r"-[0-9a-f]{12}\.json")
    if not generated.fullmatch(current.name):
        return False
    try:
        # A mod change produces a new cache filename. Only try actual sibling
        # imports in this install's saved directory, never a listener-provided path.
        if not current.parent.samefile(connection_directory().parent / "saved"):
            return False
        with os.scandir(current.parent) as files:
            for entry in files:
                if (entry.name != current.name and generated.fullmatch(entry.name)
                        and entry.is_file(follow_symlinks=False)):
                    previous = current.with_name(entry.name)
                    if (previous.resolve().parent == current.parent.resolve()
                            and feed_key(feed, snapshot=previous) == fingerprint):
                        return True
    except (OSError, RuntimeError, ValueError):
        pass
    return False


def connection_directory():
    configured = os.environ.get("CAMP_ATLAS_CONFIG_DIR") or os.environ.get("CAMP_ATLAS_DATA_DIR")
    root = Path(configured) if configured else Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CampAtlas"
    return root / "screens"


def access_path(selection, campaign, feed, port, network_scope):
    # The import directory and version change on upgrade. The campaign identity does not.
    profile = feed.campaign or {}
    session = profile.get("sessionId") or getattr(feed, "game_session", None)
    if not session:
        # A new, unregistered game can be shared while it is open. It must never
        # inherit a stranger's access from an earlier anonymous game.
        return None
    binding = [campaign, session.casefold(), port, network_scope or selection,
               selection.get("peer"), selection.get("singleScreen", False)]
    tag = sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return connection_directory() / (tag + ".json")


def _resume_file():
    return connection_directory() / "sharing.json"


def remember_network(campaign, selection, scope):
    if not scope:
        return
    data = {"campaign": campaign, "bind": selection["bind"], "network": selection["network"], "scope": scope}
    target = _resume_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(f".sharing-{uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(data), encoding="utf-8")
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def forget_network(campaign, scope):
    if not scope:
        return
    target = _resume_file()
    try:
        data = json.loads(target.read_bytes())
    except (FileNotFoundError, ValueError):
        return
    if isinstance(data, dict) and data.get("scope") == scope and data.get("campaign") == campaign:
        target.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def invitation_png(address, secret):
    # Avoid importing the decoder and QR renderer on the game/status paths.
    if __package__:
        from .screen_qr import qr_png
    else:
        from screen_qr import qr_png
    return qr_png(address + "#connect=" + secret + "&view=atlas")


def check_management_form(form):
    action = form.get("action")
    if action in DEVICE_ACTIONS and set(form) == {"action", "id"} and DEVICE_ID.fullmatch(form["id"]):
        return
    if action not in CONTROL_ACTIONS or set(form) != {"action"}:
        raise ValueError


def serve_control(handler, controller, *, body=True):
    """The desktop and the loopback sharing page use the same UI and action protocol."""
    if (handler.client_address[0] != "127.0.0.1" or not handler.accepts_host()
            or len(handler.headers.get_all("Host", [])) != 1
            or handler.headers.get_all(CONTROL_HEADER) != ["screens"]
            or handler.headers.get("Sec-Fetch-Site", "same-origin") not in {"same-origin", "none"}):
        handler.close_connection = True
        handler.send_error(HTTPStatus.FORBIDDEN)
        return
    try:
        if handler.command == "POST":
            form = read_form(handler)
            action = form.get("action")
            if action == POWER_SAVER_ACTION:
                if not isinstance(controller, DesktopScreens):
                    raise PermissionError
                try:
                    state = controller.action(form)
                except OSError:
                    send_state(handler, {"message": "Camp Atlas couldn’t save Power Saver. Check the PC and try again."},
                               HTTPStatus.SERVICE_UNAVAILABLE, body=body)
                    return
            else:
                if action != "start":
                    check_management_form(form)
                state = controller.action(form)
        else:
            state = controller.status()
    except PermissionError:
        handler.send_error(HTTPStatus.FORBIDDEN)
    except (ValueError, UnicodeError):
        send_state(handler, {"message": "This request was incomplete. Reopen Screens and try again."},
                   HTTPStatus.BAD_REQUEST, body=body)
    except (OSError, HTTPException):
        send_state(handler, {"message": "Camp Atlas couldn’t update sharing. Check the PC and try again."},
                   HTTPStatus.SERVICE_UNAVAILABLE, body=body)
    else:
        send_state(handler, state, body=body)


def serve_qr(handler, controller, query, body):
    if (handler.client_address[0] != "127.0.0.1" or not handler.accepts_host()
            or handler.headers.get("Sec-Fetch-Site", "same-origin") not in {"same-origin", "none"}):
        handler.send_error(HTTPStatus.FORBIDDEN)
        return
    state = controller.status()
    if state.get("phase") != "ready" or query != "v=" + state["qrVersion"]:
        handler.send_error(HTTPStatus.NOT_FOUND)
        return
    address, delimiter, payload = state["link"].partition("#join=")
    secret = payload.partition("&")[0]
    if not delimiter or not CREDENTIAL.fullmatch(secret):
        handler.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
        return
    send_bytes(handler, HTTPStatus.OK, invitation_png(address, secret), "image/png", body=body)


def _network(form):
    bind, network = form.get("bind"), form.get("network")
    if bind is None and network is None:
        return {}
    if not isinstance(bind, str) or not isinstance(network, str):
        raise ValueError
    address, subnet = IPv4Address(bind), IPv4Network(network)
    if address not in subnet or str(address) != bind or str(subnet) != network:
        raise ValueError
    return {"bind": bind, "network": network}


def _port_free(port):
    # On Windows an unanswered local connect can take seconds even with no listener.
    # Check the bind synchronously, then verify application identity on occupied ports.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def installed_update(current, previous):
    """Only the active Windows installation can replace an older sibling package."""
    versions = ROOT.parent.parent
    if (versions.name != "versions" or current == previous or not isinstance(previous, str)
            or not SCOPE_ID.fullmatch(previous)):
        return False
    try:
        descriptor = json.loads((versions.parent / "current-map.json").read_bytes())
        if (descriptor.get("versionDirectory") != ROOT.parent.name or descriptor.get("packageId") != current
                or Path(descriptor["configRoot"]).resolve() != connection_directory().parent.resolve()):
            return False
        for folder in versions.iterdir():
            if (folder == ROOT.parent or not folder.name[:1].isdecimal() or not folder.is_dir()
                    or folder.resolve().parent != versions):
                continue
            manifest = folder / "SHA256SUMS.txt"
            if (manifest.is_file() and manifest.stat().st_size <= 128 * 1024
                    and sha256(manifest.read_bytes()).hexdigest() == previous):
                return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return False


class DesktopScreens:
    """Start a scoped listener on demand. Keep discovery and UAC off the map's request path."""

    def __init__(self, desktop, *, port=PORT):
        self.desktop = desktop
        self.port = port
        self.lock = threading.Lock()
        self.state = {"phase": "off"}
        self.keys = {name: feed_key(feed) for name, feed in desktop.feeds.items()}
        self.previous = None

    def _request(self, route, form=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=1.25)
        headers = {CONTROL_HEADER: "screens"}
        if form:
            headers.update({"Content-Type": "application/x-www-form-urlencoded",
                            "Origin": f"http://127.0.0.1:{self.port}"})
        try:
            connection.request("POST" if form else "GET", route, urlencode(form) if form else None, headers)
            response = connection.getresponse()
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                raise ConnectionError
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError
            return message
        finally:
            connection.close()

    def _identity(self, *, check_version=True):
        if _port_free(self.port):
            return None
        try:
            identity = self._request("/identity")
        except ConnectionRefusedError:
            return None
        except (OSError, ValueError, HTTPException):
            return {}
        slug = identity.get("campaign")
        if (identity.get("application") != APPLICATION or identity.get("version") != VERSION
                or (check_version and identity.get("packageId") != self.desktop.package_id and identity != self.previous)
                or not isinstance(slug, str) or slug not in self.keys):
            return {}
        if self.keys[slug] != identity.get("feed") and identity != self.previous:
            # Only resume can inspect a predecessor. _resume_update still verifies
            # the installation, network, campaign and active viewers before use.
            if (check_version or identity.get("packageId") == self.desktop.package_id
                    or not _earlier_import(self.desktop.feeds[slug], slug, identity.get("feed"))):
                return {}
        return identity

    def _desktop_info(self, info):
        current = self.desktop.selected_campaign
        slug = info.get("campaign") or current
        result = dict(info, campaign=slug, name=self.desktop.campaign_names.get(slug, "Current game"),
                      desktopUrl=f"http://127.0.0.1:{self.desktop.server_port}/?{urlencode({'campaign':slug})}#atlas")
        try:
            with self.lock:
                enabled = self._power_saver(self.desktop.feeds[current])
        except OSError:
            # An inaccessible preference must not disable managing an existing screen.
            enabled = None
        if type(enabled) is bool:
            result["powerSaver"] = enabled
        else:
            result.pop("powerSaver", None)
        return result

    @staticmethod
    def _power_saver(feed):
        read = getattr(feed, "power_saver", None)
        if callable(read) and callable(getattr(feed, "set_power_saver", None)):
            return read()
        return None

    def status(self):
        with self.lock:
            state = self.state
        if state["phase"] == "starting":
            return self._desktop_info(state)
        identity = self._identity()
        if identity is None:
            return self._desktop_info(state)
        if not identity:
            return self._desktop_info({"phase": "error", "message": "Another app or a previous Camp Atlas session is using the sharing port. Close that session and retry."})
        try:
            state = self._request(CONTROL_PATH)
            if identity == self.previous:
                state["previousVersion"] = True
            return self._desktop_info(state)
        except (OSError, ValueError, HTTPException):
            return self._desktop_info({"phase": "error", "message": "The sharing window closed. Start sharing again."})

    def action(self, form):
        if form.get("action") == POWER_SAVER_ACTION:
            if set(form) != {"action", "enabled"} or form["enabled"] not in {"true", "false"}:
                raise ValueError
            feed = self.desktop.feeds[self.desktop.selected_campaign]
            with self.lock:
                if type(self._power_saver(feed)) is not bool:
                    raise ValueError
                feed.set_power_saver(form["enabled"] == "true")
                return {"powerSaver": feed.power_saver()}
        if form.get("action") == "start":
            if set(form) - {"action", "campaign", "bind", "network"}:
                raise ValueError
            campaign = form.get("campaign") or self.desktop.selected_campaign
            if campaign not in self.keys:
                raise ValueError
            self.start(campaign, _network(form))
            return self.status()
        if not self._identity():
            return self.status()
        result = self._request(CONTROL_PATH, form)
        return self._desktop_info(result)

    def resume(self):
        if not self.desktop.feeds[self.desktop.selected_campaign].campaign:
            return
        try:
            data = json.loads(_resume_file().read_bytes())
            if (isinstance(data, dict) and data.get("campaign") == self.desktop.selected_campaign
                    and isinstance(data.get("scope"), str) and SCOPE_ID.fullmatch(data["scope"])):
                network = _network(data)
                if network:
                    self.start(data["campaign"], network, data["scope"])
        except (ValueError, OSError):
            pass

    def start(self, campaign, network, scope=None):
        with self.lock:
            if self.state["phase"] == "starting":
                return
            self.state = {"phase": "starting", "campaign": campaign}
        threading.Thread(target=self._start, args=(campaign, network, scope), daemon=True).start()

    def _start(self, campaign, network, scope):
        try:
            identity = self._identity(check_version=not scope)
            if scope and identity and identity.get("packageId") != self.desktop.package_id:
                self._resume_update(identity, campaign, network, scope)
                identity = self._identity()
            state = self._launch(campaign, network, scope) if identity is None else {"phase": "off"}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, HTTPException):
            state = {"phase": "error", "message": "Sharing couldn’t start. Check the Windows network and try again."}
        with self.lock:
            self.state = {"phase": "off"} if scope else state

    def _resume_update(self, identity, campaign, network, scope):
        # A previous version can still be sharing when the installer activates this one.
        # Never replace another app, network, campaign, or unsupported protocol.
        if (identity.get("campaign") != campaign or identity.get("scope") != scope
                or not isinstance(identity.get("selection"), dict) or _network(identity["selection"]) != network
                or not installed_update(self.desktop.package_id, identity.get("packageId"))):
            return
        status = self._request(CONTROL_PATH)
        devices = status.get("devices")
        if (status.get("phase") != "ready" or status.get("campaign") != campaign
                or not isinstance(devices, list) or not all(isinstance(device, dict) for device in devices)):
            return
        self.previous = identity
        if status.get("pending") != [] or type(status.get("direct")) is not bool or any(
                device.get("active") is not False for device in devices):
            # Keep playing screens connected and manageable until the owner stops sharing.
            return
        if self._identity() != identity:
            return
        # Use the old app's graceful shutdown. Its reusable invitation and devices survive.
        if self._request(CONTROL_PATH, {"action": "stop"}).get("phase") != "stopped":
            return
        remember_network(campaign, network, scope)
        deadline = time.monotonic() + 4
        while not _port_free(self.port) and time.monotonic() < deadline:
            time.sleep(.08)

    def _launch(self, campaign, network, scope):
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                   "-File", str(ROOT / "Start-Tablet.ps1"), "-Mode", "Launch", "-PythonPath", sys.executable,
                   "-Campaign", campaign, "-Background"]
        if network:
            command += ["-Bind", network["bind"], "-Network", network["network"]]
        if scope:
            command += ["-Resume", "-ExpectedScope", scope]
        env = dict(os.environ, CAMP_ATLAS_DESKTOP_PORT=str(self.desktop.server_port),
                   CAMP_ATLAS_EXPECTED_FEED=self.keys[campaign])
        env.update(getattr(self.desktop, "shared_inputs", {}))
        result = subprocess.run(command, env=env, capture_output=True, encoding="utf-8-sig", errors="replace",
                                timeout=150, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode == 3:
            return {"phase": "declined", "message": "Sharing was cancelled. You can still use this PC’s second monitor."}
        if result.returncode not in (0, 2):
            return {"phase": "error", "message": "Windows couldn’t enable sharing. Check your Wi-Fi or Ethernet connection and allow the Camp Atlas network prompt."}
        report = json.loads(result.stdout)
        if report.get("status") == "choose-network" and isinstance(report.get("networks"), list):
            return {"phase": "choose-network", "networks": report["networks"], "campaign": campaign}
        if report["status"] != "started":
            raise ValueError
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            identity = self._identity()
            if identity and identity["campaign"] == campaign and identity.get("scope") == report["scope"]:
                return {"phase": "off"}
            time.sleep(.15)
        return {"phase": "error", "message": "The sharing service didn’t respond. Reopen Screens to retry."}
