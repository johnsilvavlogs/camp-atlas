"""Open Camp Atlas on a paired browser on the same private IPv4 network."""

import argparse
from collections import OrderedDict
from contextlib import ExitStack
import hashlib
import hmac
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screen_control
from screen_access import ScreenAccess
from inventory_metadata import ITEM_GROUPS, RARITY_CATEGORIES, nonnegative
from server import (CompanionHandler, Feed, FRESH_SECONDS, LIVE, PORT as DESKTOP_PORT, ROOT, SAVED, bind_local_http,
                    WEB, WEB_FILES, actor_roster, campaign_feeds, installed_package_id, portrait_icon_query,
                    project_players, project_waypoints, public_item_effects)


PORT = screen_control.PORT
COOKIE = "camp_atlas_tablet"
SECURE_COOKIE = "__Host-camp_atlas_tablet"
CERTIFICATE_ROUTE = "/camp-atlas.cer"
CAMPAIGN_ROUTES = {"/", "/api/status", "/api/saved-map", "/api/saved-map-image"}
# Browsers cap persistent cookie storage. The reusable invitation itself has no deadline.
COOKIE_LIFETIME = 365 * 24 * 60 * 60
APP_ID = screen_control.APPLICATION
IDENTITY_VERSION = screen_control.VERSION
CURRENT_CAMPAIGN = "default"
PRIVATE_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
FRAME_FIELDS = ("schemaVersion", "sequence", "focusId", "region", "subregion", "savedAt")
MEMBER_FIELDS = ("id", "name", "level", "hp", "maxHp", "ac", "region", "subregion", "x", "y", "z",
                 "portraitIcon", "portraitIconKeys", "templateId", "originTemplateId", "inventoryTruncated",
                 "inventoryAvailable", "inventoryCoverage", "spellsTruncated", "statusesTruncated", "savedStatusIds", "ownerId")
ITEM_FIELDS = ("id", "entityId", "name", "slot", "icon", "rarity", "templateId", "count", "containerId",
               "statsId", "source")
ITEM_CATEGORIES = frozenset(ITEM_GROUPS) | frozenset(RARITY_CATEGORIES.values())
DETAIL_FIELDS = ("campaign", "id", "source", "updatedAt", "refreshing", "equipmentSource", "equipmentAt",
                 "inventorySource", "inventoryAt", "detailsSource", "detailsAt", "repertoireSource", "repertoireAt")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
NETWORK_QUERY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# A known address needs no gateway discovery. An automatic choice considers
# all active IPv4 addresses and their local default gateways together.
$target = $env:CAMP_ATLAS_QUERY_IPV4
$options = @{ AddressFamily = 'IPv4'; PolicyStore = 'ActiveStore' }
if ($target) { $options.IPAddress = $target }
try {
    $addresses = @(Get-NetIPAddress @options)
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') { throw }
    $addresses = @()
}
$adapters = @{}
$gateways = @{}
if (!$target) {
    foreach ($adapter in (Get-NetAdapter -IncludeHidden)) {
        if ($adapter.Status -eq 'Up' -and $adapter.HardwareInterface) {
            $adapters[[int]$adapter.InterfaceIndex] = $adapter
        }
    }
    try {
        foreach ($route in (Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -PolicyStore ActiveStore)) {
            $index = [int]$route.InterfaceIndex
            if ($adapters.ContainsKey($index)) { $gateways[$index] += @($route.NextHop) }
        }
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') { throw }
    }
}
$rows = @(foreach ($address in $addresses) {
    if ($address.AddressState -ne 'Preferred' -or $address.SkipAsSource) { continue }
    $index = [int]$address.InterfaceIndex
    if ($target) {
        try {
            $adapter = Get-NetAdapter -IncludeHidden -InterfaceIndex $index
        } catch {
            if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') { throw }
            continue
        }
    } else { $adapter = $adapters[$index] }
    if ($adapter -and $adapter.Status -eq 'Up') {
        [pscustomobject]@{
            bind = $address.IPAddress; prefix = $address.PrefixLength; adapter = $address.InterfaceAlias
            index = $index; physical = [bool]$adapter.HardwareInterface
            gateways = @($gateways[$index] | Where-Object { $_ })
        }
    }
})
ConvertTo-Json -InputObject $rows -Compress -Depth 4
"""


def private_scope(address, network):
    bind, subnet = IPv4Address(address), IPv4Network(network)
    if (not any(subnet.subnet_of(block) for block in PRIVATE_NETWORKS)
            or bind not in subnet or bind in (subnet.network_address, subnet.broadcast_address)):
        raise ValueError("Choose an assigned IPv4 address and its private subnet (10/8, 172.16/12, 192.168/16).")
    return bind, subnet


def adapter_candidates(rows):
    for row in rows:
        try:
            subnet = IPv4Network(f"{row['bind']}/{row['prefix']}", strict=False)
            address, subnet = private_scope(row["bind"], subnet)
        except ValueError:
            continue
        gateways = {IPv4Address(gateway) for gateway in row["gateways"]}
        local_gateways = {gateway for gateway in gateways if gateway in subnet
                          and gateway not in (address, subnet.network_address, subnet.broadcast_address)}
        yield (address, subnet), row["physical"], len(local_gateways) == 1, {
            "bind": str(address), "network": str(subnet),
            "adapter": row["adapter"], "index": row["index"],
        }


def select_adapter(rows, bind=None, network=None, *, require_physical=False):
    selected = private_scope(bind, network) if bind is not None else None
    choices = [choice for scope, physical, has_gateway, choice in adapter_candidates(rows)
               if (physical or not require_physical)
               and (scope == selected if selected is not None else physical and has_gateway)]
    if len(choices) != 1:
        if selected is not None:
            raise ValueError("That IPv4 address and subnet are not assigned to one active Windows adapter.")
        raise ValueError("Could not choose one physical IPv4 adapter with a local gateway. "
                         "Specify both --bind and --network for the adapter connected to your other screen.")
    return choices[0]


def read_windows_adapters(bind=None):
    if os.name != "nt":
        raise ValueError("This launcher verifies local IPv4 adapters on Windows.")
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = os.path.join(windows, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    try:
        target = str(IPv4Address(bind)) if bind is not None else ""
        completed = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", NETWORK_QUERY],
                                   env=dict(os.environ, CAMP_ATLAS_QUERY_IPV4=target),
                                   capture_output=True, encoding="utf-8", timeout=20, check=True,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        return json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Unable to read Windows network adapters. Run the launcher on the Windows desktop.") from exc


def discover_adapter(bind, network, *, require_physical=False):
    return select_adapter(read_windows_adapters(bind), bind, network, require_physical=require_physical)


def list_networks():
    return [{**choice, "hasGateway": has_gateway}
            for _, physical, has_gateway, choice in adapter_candidates(read_windows_adapters())
            if physical]


def selected_phone(peer, selection):
    address = IPv4Address(peer)
    subnet = IPv4Network(selection["network"])
    if address not in subnet or address in (subnet.network_address, subnet.broadcast_address,
                                            IPv4Address(selection["bind"])):
        raise ValueError("Use the iPhone’s IPv4 address on the selected subnet, distinct from the PC.")
    return str(address)


def validate_certificate(context, authority, address):
    # Validate the chain and the selected IP subjectAltName without binding a port.
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.minimum_version = ssl.TLSVersion.TLSv1_2
    client_context.load_verify_locations(cadata=authority)
    if client_context.get_ca_certs(binary_form=True) != [authority]:
        raise ValueError("camp-atlas.cer must contain one public DER CA certificate.")
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client = client_context.wrap_bio(client_in, client_out, server_hostname=address)
    server = context.wrap_bio(server_in, server_out, server_side=True)
    ready = set()
    for _ in range(12):
        for side, output, other_input in ((client, client_out, server_in), (server, server_out, client_in)):
            if side not in ready:
                try:
                    side.do_handshake()
                    ready.add(side)
                except ssl.SSLWantReadError:
                    pass
            if output.pending:
                other_input.write(output.read())
        if len(ready) == 2:
            return
    raise ValueError("The supplied server certificate could not complete local TLS validation.")


class PhoneTLS:
    def __init__(self, directory, peer, address):
        self.peer = peer
        directory = directory.resolve(strict=True)
        leaf, key, ca = (directory / name for name in ("server.pem", "server-key.pem", "camp-atlas.cer"))
        if any(path.is_symlink() or not path.is_file() or path.resolve().parent != directory for path in (leaf, key, ca)):
            raise ValueError("Use regular certificate and key files inside the protected TLS directory.")
        self.authority = ca.read_bytes()
        leaf_pem = leaf.read_text(encoding="ascii").strip()
        if leaf_pem.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError("server.pem must contain just the server certificate.")
        leaf_der = ssl.PEM_cert_to_DER_cert(leaf_pem)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(leaf, key, password=b"")
        validate_certificate(self.context, self.authority, address)
        self.summary = {"caSha256": hashlib.sha256(self.authority).hexdigest(),
                        "leafSha256": hashlib.sha256(leaf_der).hexdigest()}

    @property
    def fingerprint(self):
        return bytes.fromhex(self.summary["caSha256"]).hex(":").upper()


class Pairing(ScreenAccess):
    """Authorization belongs to the PC. Display pseudonyms are per serving session."""

    def __init__(self, clock=time.time, *, path=None, single_screen=False):
        super().__init__(path=path, clock=clock, single_screen=single_screen)
        self.frame_key = secrets.token_bytes(32)
        self.display_cache = MemberLists()
        self.stopping = False
        self.management_lock = threading.Lock()

    def display_id(self, value):
        return hmac.digest(self.frame_key, value.encode(), "sha256").hex()[:32]


def fields(source, keys):
    return {key: source[key] for key in keys if key in source}


def display_inventory_item(item):
    projected = fields(item, ITEM_FIELDS)
    categories = item.get("categories")
    if isinstance(categories, list):
        projected["categories"] = [key for key in categories if isinstance(key, str) and key in ITEM_CATEGORIES]
    for key in ("typeOrder", "pickupOrder", "value", "weight"):
        if nonnegative(item.get(key)) is not None:
            projected[key] = item[key]
    if type(item.get("isContainer")) is bool:
        projected["isContainer"] = item["isContainer"]
    if effects := public_item_effects(item.get("effects")):
        projected["effects"] = effects
    return projected


class MemberLists:
    """Reuse filtered lists only while their immutable feed inputs are identical."""
    def __init__(self):
        self.entries = OrderedDict()
        self.map_branches = OrderedDict()
        self.count = 0
        self.lock = threading.Lock()

    def project(self, key, source, convert):
        with self.lock:
            previous = self.entries.get(key)
            if previous is not None and previous[0] is source:
                self.entries.move_to_end(key)
                return previous[1]
        result = [convert(entry) for entry in source if isinstance(entry, dict)]
        if len(source) > 2048:
            return result
        with self.lock:
            previous = self.entries.pop(key, None)
            if previous is not None:
                self.count -= len(previous[0])
            self.entries[key] = (source, result)
            self.count += len(source)
            while self.count > 8192 or len(self.entries) > 96:
                _, old = self.entries.popitem(last=False)
                self.count -= len(old[0])
        return result

    def project_map(self, key, source, convert):
        with self.lock:
            previous = self.map_branches.get(key)
            if previous is not None and previous[0] is source:
                self.map_branches.move_to_end(key)
                return previous[1]
        result = convert(source)
        with self.lock:
            previous = self.map_branches.get(key)
            if previous is not None and previous[0] is source:
                self.map_branches.move_to_end(key)
                return previous[1]
            self.map_branches[key] = source, result
            self.map_branches.move_to_end(key)
            if len(self.map_branches) > 64:
                self.map_branches.popitem(last=False)
        return result


def display_member(member, *, inventory_metadata=False, cache=None):
    projected = fields(member, MEMBER_FIELDS)
    if isinstance(member.get("abilities"), dict):
        projected["abilities"] = fields(member["abilities"], ("STR", "DEX", "CON", "INT", "WIS", "CHA"))
    for group, keys in (("classes", ("name", "subclass", "level", "icon")),
                        ("equipment", ITEM_FIELDS), ("inventory", ITEM_FIELDS),
                        ("statuses", ("id", "name", "icon")), ("spells", ("id", "name", "icon", "level", "prepared"))):
        source = member.get(group)
        if not isinstance(source, list):
            continue
        rich = inventory_metadata and group in {"equipment", "inventory"}
        convert = display_inventory_item if rich else lambda entry: fields(entry, keys)
        if cache is not None:
            projected[group] = cache.project((member.get("id"), group, rich), source, convert)
        else:
            projected[group] = [convert(entry) for entry in source if isinstance(entry, dict)]
    return projected


def display_status(value, pairing):
    cache = getattr(pairing, "display_cache", None)

    def display_map_member(member):
        return display_member(member, cache=cache)

    def roster(rows):
        if cache is None:
            return [display_map_member(member) for member in rows]
        return [cache.project_map(("member", member["id"]), member, display_map_member) for member in rows]

    def map_frame(frame):
        projected = fields(frame, FRAME_FIELDS)
        projected.update(sessionId=pairing.display_id(frame["sessionId"]), party=roster(frame["party"]),
                         camp=roster(frame.get("camp", [])))
        if value["source"] == "live" and ("players" in frame or "waypoints" in frame):
            actors = actor_roster(frame["party"])
            if isinstance(rows := frame.get("players"), list) and (players := project_players(rows, actors)):
                projected["players"] = players
            if isinstance(rows := frame.get("waypoints"), list):
                projected["waypoints"] = project_waypoints(rows, actors)
        return projected

    def saved_camp(fallback):
        return {"members": roster(fallback["members"]), "savedAt": fallback["savedAt"],
                "sessionId": pairing.display_id(fallback["sessionId"])}

    result = {key: value[key] for key in ("source", "updatedAt", "campaign", "campaigns")}
    result.update(fields(value, ("artRevision", "mapRevision", "preparingRegions", "unavailableRegions")))
    if "viewerVersion" in value:
        result["viewerVersion"] = value["viewerVersion"]
    if isinstance(value.get("savedCheckpoint"), dict):
        result["savedCheckpoint"] = fields(value["savedCheckpoint"], ("sequence", "savedAt"))
    frame = value["snapshot"]
    result["snapshot"] = None
    if frame:
        result["snapshot"] = (cache.project_map(("frame", pairing.frame_key, value["source"]), frame, map_frame)
                              if cache else map_frame(frame))
    if fallback := value.get("savedCamp"):
        result["savedCamp"] = (cache.project_map(("camp", pairing.frame_key), fallback, saved_camp)
                               if cache else saved_camp(fallback))
    return result


class CurrentGameFeed(Feed):
    """Share a single live game when no registered campaign supplies its identity."""

    def __init__(self, live_path, saved_path):
        super().__init__(live_path, saved_path)
        self.exporter_session = None
        self.game_session = None

    def matches_save(self, frame):
        return False

    def matches_live(self, frame):
        session = frame["sessionId"]
        if not session:
            return False
        game = frame.get("gameSessionId")
        game = game.casefold() if isinstance(game, str) and game else None
        # Feed reads and matches the current frame while holding its lock.
        if self.exporter_session is None:
            if not 0 <= time.time() - self.live.stamp < FRESH_SECONDS:
                return False
        elif self.game_session and game:
            if game != self.game_session:
                return False
        elif session != self.exporter_session:
            return False
        self.exporter_session = session
        self.game_session = self.game_session or game
        return True


def tablet_campaigns(live_path, saved_path, registry):
    if registry is None and saved_path.resolve() == SAVED.resolve():
        if configured := os.environ.get("CAMP_ATLAS_PROFILES"):
            registry = Path(configured)
        else:
            candidate = SAVED.with_name("campaigns.json")
            try:
                candidate.stat()
            except FileNotFoundError:
                pass
            else:
                registry = candidate
    if registry is None:
        return {CURRENT_CAMPAIGN: CurrentGameFeed(live_path, saved_path)}, CURRENT_CAMPAIGN
    return campaign_feeds(live_path, saved_path, registry)


def campaign_name(feed):
    return feed.campaign["name"] if feed.campaign else "Current game"


def listener_identity(selection, slug, feed, scope=""):
    return {"application": APP_ID, "version": IDENTITY_VERSION, "selection": selection,
            "campaign": slug, "feed": screen_control.feed_key(feed), "scope": scope,
            "packageId": installed_package_id()}


def accepts_query(route, query, admin, campaign):
    if admin:
        return not query or (route == screen_control.QR_PATH and bool(re.fullmatch(r"v=[0-9a-f]{16}", query)))
    if route == "/assets/map-index.json":
        return portrait_icon_query(query) is not None
    character = route == "/api/character"
    if not character and route not in CAMPAIGN_ROUTES:
        return not query
    try:
        values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2 if character else 1,
                          errors="strict")
    except ValueError:
        return False
    if character:
        member = values.pop("id", [])
        if len(member) != 1 or not UUID.fullmatch(member[0]):
            return False
    return values in ({}, {"campaign": [campaign]})


class TabletListener(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, address, port, selection, pairing, feed, *, campaign, admin,
                 phone=None, certificate_only=False, network_scope=""):
        self.selection = selection
        self.network = IPv4Network(selection["network"])
        self.pairing = pairing
        self.admin = admin
        self.stop_sharing = None
        self.desktop_url = None
        self.phone = phone
        self.secure = phone is not None and not admin and not certificate_only
        if not certificate_only:
            self.feeds = {campaign: feed}
            self.default_campaign = campaign
            self.campaign_names = {campaign: campaign_name(feed)}
            if admin:
                self.identity = listener_identity(selection, campaign, feed, network_scope)
        super().__init__((address, port), CertificateHandler if certificate_only else TabletHandler)

    def status(self):
        pairing = self.pairing
        if pairing.stopping:
            return {"phase": "stopped"}
        protocol = "https" if self.phone else "http"
        ip = self.selection["bind"]
        address = f"{protocol}://{ip}:{self.server_port}/"
        secret = pairing.invitation
        state = {"phase": "ready", "name": self.campaign_names[self.default_campaign],
                 "campaign": self.default_campaign, "address": address,
                 "link": address + "#join=" + secret + "&view=atlas",
                 "qrVersion": hashlib.sha256(secret.encode()).hexdigest()[:16],
                 "devices": pairing.devices(), "pending": pairing.pending(), "direct": pairing.direct}
        if self.phone:
            state["phone"] = {"peer": self.phone.peer, "fingerprint": self.phone.fingerprint,
                              "certificateUrl": f"http://{ip}:{self.server_port + 1}{CERTIFICATE_ROUTE}"}
        if self.desktop_url:
            state["desktopUrl"] = self.desktop_url
        return state

    def action(self, form):
        screen_control.check_management_form(form)
        action = form["action"]
        pairing = self.pairing
        with pairing.management_lock:
            if pairing.stopping:
                return {"phase": "stopped"}
            if action == "stop":
                screen_control.forget_network(self.default_campaign, self.identity["scope"])
                pairing.stopping = True
                if self.stop_sharing:
                    threading.Thread(target=self.stop_sharing, daemon=True).start()
            elif action == "reset":
                pairing.reset()
            elif action in ("direct-on", "direct-off"):
                pairing.set_direct(action == "direct-on")
            elif action == "disconnect":
                pairing.disconnect(form["id"])
            else:
                pairing.decide(form["id"], action == "allow")
            return self.status()

    @property
    def authority(self):
        return f"{self.server_address[0]}:{self.server_port}"

    server_bind = bind_local_http

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5 if self.secure else 10)
        return connection, address

    def verify_request(self, request, address):
        return self.phone is None or self.admin or address[0] == self.phone.peer

    def process_request_thread(self, request, client_address):
        if self.secure:
            # The socket peer was checked before its TLS handshake. Each handshake has its own worker.
            try:
                request = self.phone.context.wrap_socket(request, server_side=True)
            except OSError:
                self.close_request(request)
                return
        super().process_request_thread(request, client_address)


class CertificateHandler(BaseHTTPRequestHandler):
    server_version = "CampAtlasCertificate/1"
    sys_version = ""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.serve_certificate(True)

    def do_HEAD(self):
        self.serve_certificate(False)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def serve_certificate(self, body):
        if self.headers.get_all("Host") != [self.server.authority]:
            self.send_error(HTTPStatus.FORBIDDEN)
        elif self.path != CERTIFICATE_ROUTE:
            self.send_error(HTTPStatus.NOT_FOUND)
        else:
            certificate = self.server.phone.authority
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-x509-ca-cert")
            self.send_header("Content-Disposition", 'attachment; filename="camp-atlas.cer"')
            self.send_header("Content-Length", str(len(certificate)))
            self.end_headers()
            if body:
                try:
                    self.wfile.write(certificate)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass


class TabletHandler(CompanionHandler):
    server_version = "CampAtlasTablet/1"
    sys_version = ""
    revalidate = False

    @property
    def origin(self):
        scheme = "https" if self.server.secure else "http"
        return f"{scheme}://{self.server.authority}"

    @property
    def cookie_name(self):
        return SECURE_COOKIE if self.server.secure else COOKIE

    def accepts_host(self):
        if self.headers.get_all("Host") != [self.server.authority]:
            return False
        peer = IPv4Address(self.client_address[0])
        if self.server.admin:
            return peer == IPv4Address("127.0.0.1")
        if self.server.secure:
            return self.client_address[0] == self.server.phone.peer
        pairing = self.server.pairing
        return (peer in self.server.network and not pairing.stopping
                and (not pairing.single_screen or pairing.allows(self.client_address[0])))

    def log_message(self, *_args):
        # Request targets, incoming headers and form submissions stay out of console logs.
        pass

    def send_header(self, keyword, value):
        if keyword.lower() == "cache-control":
            return
        super().send_header(keyword, value)

    def end_headers(self):
        super().send_header("Cache-Control", "private, no-cache, must-revalidate" if self.revalidate else "no-store")
        super().end_headers()

    def request_route(self):
        if not self.accepts_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return None
        try:
            request = urlsplit(self.path)
            route = unquote(request.path, errors="strict")
        except (UnicodeError, ValueError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return None
        if request.netloc or request.scheme or request.fragment or not self.path.startswith("/"):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return None
        if not accepts_query(route, request.query, self.server.admin, self.server.default_campaign):
            self.send_error(HTTPStatus.NOT_FOUND)
            return None
        return route

    def cookie(self, name):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        token = jar.get(name)
        return token.value if token else None

    def authorized(self):
        return self.server.pairing.authorized(self.client_address[0], self.cookie(self.cookie_name))

    def serve(self, body):
        self.revalidate = False
        self.live_scope = None
        try:
            self.serve_tablet(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def serve_tablet(self, body):
        route = self.request_route()
        if route is None:
            return
        if route == "/pair.css":
            self.revalidate = True
            self.send_file(ROOT, "tablet.css", body)
        elif route in ("/camp-atlas.png", "/filigree.svg", "/vellum.png"):
            self.revalidate = True
            self.send_file(WEB, route[1:], body)
        elif route == "/pair.js" and not self.server.admin:
            self.revalidate = True
            self.send_file(ROOT, "pair.js", body)
        elif self.server.admin:
            if route == "/":
                self.send_file(ROOT, "screens.html", body)
            elif route == "/screens.js":
                self.send_file(ROOT, "screens.js", body)
            elif route == screen_control.CONTROL_PATH:
                screen_control.serve_control(self, self.server, body=body)
            elif route == screen_control.QR_PATH:
                screen_control.serve_qr(self, self.server, urlsplit(self.path).query, body)
            elif route == "/identity":
                self.send_json(self.server.identity, body)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        elif (route in CAMPAIGN_ROUTES or route.removeprefix("/") in WEB_FILES or route in {
                "/api/character", "/favicon.ico", "/app.webmanifest", "/camp-atlas.png"}
              or route.startswith(("/atlas/", "/assets/"))):
            if self.authorized():
                # Revalidate native artwork and static code under the current session.
                # A revoked browser receives 401 even if it still has an old validator.
                self.revalidate = route.endswith((".png", ".webp", ".ttf", ".js", ".css"))
                super().serve(body)
            elif route in ("/", "/index.html"):
                markup = (ROOT / "connect.html").read_bytes()
                if self.server.pairing.direct:
                    markup = markup.replace(b'data-direct="false"', b'data-direct="true"')
                if self.server.pairing.waiting(self.client_address[0], self.cookie(self.cookie_name + "_request")):
                    markup = markup.replace(b'data-pending="false"', b'data-pending="true"')
                screen_control.send_bytes(self, HTTPStatus.OK, markup, "text/html; charset=utf-8", body=body)
            else:
                self.send_error(HTTPStatus.UNAUTHORIZED)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def send_json(self, value, body):
        if not self.server.admin:
            route = unquote(urlsplit(self.path).path)
            if route == "/api/status":
                value = display_status(value, self.server.pairing)
            elif route == "/api/character":
                member = value.get("member")
                cache = getattr(getattr(self.server, "pairing", None), "display_cache", None)
                value = dict(fields(value, DETAIL_FIELDS),
                             member=display_member(member, inventory_metadata=True, cache=cache) if member else None)
                if member and isinstance(member.get("repertoire"), dict):
                    # Feed.character has already projected display fields, and scoped them to this member and session.
                    value["member"]["repertoire"] = member["repertoire"]
            elif route == "/api/saved-map":
                overlay = value.get("overlay")
                if isinstance(overlay, dict) and isinstance(overlay.get("sessionId"), str) and overlay["sessionId"]:
                    session = self.server.pairing.display_id(overlay["sessionId"])
                    value = dict(value, overlay=dict(overlay, sessionId=session))
        super().send_json(value, body)

    def do_POST(self):
        self.revalidate = False
        self.live_scope = None
        self.close_connection = True
        try:
            route = self.request_route()
            if route is None:
                return
            if self.server.admin and route == screen_control.CONTROL_PATH:
                screen_control.serve_control(self, self.server)
            elif not self.server.admin and route == "/connect":
                self.connect_screen()
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def connect_screen(self):
        try:
            form = screen_control.read_form(self)
        except PermissionError:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        except (ValueError, UnicodeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        action = form.get("action")
        fields = {"action", "invitation"} if action == "invite" else {"action"}
        if action not in ("invite", "request", "claim", "cancel", "leave") or set(form) != fields:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        pairing = self.server.pairing
        peer, agent = self.client_address[0], self.headers.get("User-Agent", "")
        request_name = self.cookie_name + "_request"
        current, pending = self.cookie(self.cookie_name), self.cookie(request_name)
        try:
            with pairing.management_lock:
                if pairing.stopping:
                    status, token = HTTPStatus.SERVICE_UNAVAILABLE, None
                elif action == "leave":
                    pairing.forget(peer, current)
                    pairing.cancel(peer, pending)
                    status, token = HTTPStatus.NO_CONTENT, None
                elif action == "cancel":
                    pairing.cancel(peer, pending)
                    status, token = HTTPStatus.NO_CONTENT, None
                elif pairing.authorized(peer, current):
                    status, token = HTTPStatus.SEE_OTHER, current
                elif action == "invite":
                    status, token = pairing.connect(peer, form["invitation"], agent, current=current)
                elif action == "claim":
                    status, token = pairing.claim(peer, pending)
                elif pairing.direct:
                    status, token = pairing.connect(peer, pairing.invitation, agent, current=current)
                else:
                    status, token = pairing.request(peer, agent, current=pending)
                if status == HTTPStatus.SEE_OTHER and pending:
                    pairing.cancel(peer, pending)
        except OSError:
            status, token = HTTPStatus.SERVICE_UNAVAILABLE, None

        success = status == HTTPStatus.SEE_OTHER
        self.send_response(HTTPStatus.NO_CONTENT if success else status)
        if success:
            self.set_screen_cookie(self.cookie_name, token, COOKIE_LIFETIME)
        elif status == HTTPStatus.ACCEPTED and token:
            self.set_screen_cookie(request_name, token)
        elif status == HTTPStatus.NO_CONTENT and action == "leave":
            self.set_screen_cookie(self.cookie_name, "", 0)
        elif status == HTTPStatus.TOO_MANY_REQUESTS:
            self.send_header("Retry-After", "60")
        if pending and (success or action in ("cancel", "leave") or status == HTTPStatus.FORBIDDEN):
            self.set_screen_cookie(request_name, "", 0)
        if not success and status != HTTPStatus.NO_CONTENT:
            self.send_header("Content-Length", "0")
        self.end_headers()

    def set_screen_cookie(self, name, token, age=None):
        expiry = "" if age is None else f"; Max-Age={age}"
        secure = "; Secure" if self.server.secure else ""
        self.send_header("Set-Cookie", f"{name}={token}; Path=/; HttpOnly; SameSite=Strict{expiry}{secure}")


def running_listener(port, identity):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/identity")
        response = connection.getresponse()
        if response.status != HTTPStatus.OK:
            return False
        return json.loads(response.read(4096)) == identity
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true", help="open the PC-only pairing page")
    discovery = parser.add_mutually_exclusive_group()
    discovery.add_argument("--discover", action="store_true", help="show the selected Windows adapter without listening")
    discovery.add_argument("--list-campaigns", action="store_true", help="list shareable campaigns without listening")
    discovery.add_argument("--list-networks", action="store_true", help="list physical Windows network candidates without listening")
    parser.add_argument("--campaign", help="share one campaign from the local registry")
    parser.add_argument("--profiles", type=Path, help="local campaign registry JSON")
    live_path = os.environ.get("CAMP_ATLAS_SCREEN_STATE_FILE")
    parser.add_argument("--state-file", type=Path, default=Path(live_path) if live_path else LIVE, help="live exporter JSON")
    parser.add_argument("--saved-file", type=Path, default=SAVED, help="default saved-game JSON for the registry")
    parser.add_argument("--bind", help="IPv4 address of the Windows adapter on the second screen’s network")
    parser.add_argument("--network", help="that adapter's private IPv4 subnet in CIDR notation")
    parser.add_argument("--network-scope", default="", help=argparse.SUPPRESS)
    parser.add_argument("--peer", help="iPhone IPv4 address for phone-only HTTPS mode")
    parser.add_argument("--single-screen", action="store_true", help="lock this listener to the first device that successfully pairs")
    parser.add_argument("--tls-dir", type=Path, help="protected directory containing the server PEMs and public DER CA")
    parser.add_argument("--port", type=int, default=PORT, help=f"tablet and PC pairing port, default {PORT}")
    args = parser.parse_args()
    if args.list_networks:
        try:
            print(json.dumps(list_networks()))
        except ValueError as exc:
            parser.error(str(exc))
        return 0
    if not args.discover:
        try:
            feeds, default = tablet_campaigns(args.state_file, args.saved_file, args.profiles)
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
            parser.error(f"Cannot load the local campaign registry: {exc}")
        if args.list_campaigns:
            print(json.dumps({"default": default, "campaigns": {slug: campaign_name(feed)
                                                              for slug, feed in feeds.items()}}))
            return 0
        campaign = args.campaign or default
        if campaign not in feeds:
            parser.error(f"Campaign {campaign!r} is unavailable. Use --list-campaigns to find the local campaign key.")
        feed = feeds[campaign]
        expected = os.environ.get("CAMP_ATLAS_EXPECTED_FEED")
        if expected and screen_control.feed_key(feed) != expected:
            parser.error("The selected campaign changed. Reopen the map and choose Screens again.")
    if (args.bind is None) != (args.network is None):
        parser.error("Use --bind and --network together.")
    if args.network_scope and (not screen_control.SCOPE_ID.fullmatch(args.network_scope)
                               or not args.bind or args.peer or args.single_screen or args.port != PORT):
        parser.error("A remembered network requires the verified Windows sharing configuration.")
    if (args.peer is None) != (args.tls_dir is None):
        parser.error("Use --peer and --tls-dir together for phone-only HTTPS.")
    if not 1024 <= args.port <= 65535 or args.port == DESKTOP_PORT:
        parser.error(f"Use an available port from 1024 to 65535 other than desktop port {DESKTOP_PORT}.")
    if args.peer is not None and (args.port == 65535 or args.port + 1 == DESKTOP_PORT):
        parser.error("HTTPS also needs the next port for the phone-only certificate download.")
    try:
        selection = discover_adapter(args.bind, args.network, require_physical=args.peer is not None)
        peer = selected_phone(args.peer, selection) if args.peer is not None else None
    except ValueError as exc:
        parser.error(str(exc))
    if args.single_screen:
        selection["singleScreen"] = True
    phone = None
    if peer is not None:
        try:
            phone = PhoneTLS(args.tls_dir, peer, selection["bind"])
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot validate the supplied TLS certificate and key for the selected PC address ({exc}).")
        selection.update(peer=peer, tls=phone.summary)
    if args.discover:
        print(json.dumps(selection))
        return 0
    url = f"http://127.0.0.1:{args.port}/"
    try:
        admin = TabletListener("127.0.0.1", args.port, selection, None, feed, campaign=campaign,
                               admin=True, phone=phone, network_scope=args.network_scope)
    except OSError as exc:
        if running_listener(args.port, listener_identity(selection, campaign, feed, args.network_scope)):
            if args.open:
                webbrowser.open(url)
            else:
                print(f"Camp Atlas is already running. Manage screens on this PC at {url}", flush=True)
            return 0
        parser.error(f"Could not bind the PC-only pairing listener on port {args.port} ({exc}). "
                     "Close a running second screen before changing the campaign or network.")
    with admin, ExitStack() as listeners:
        try:
            tablet = listeners.enter_context(TabletListener(selection["bind"], args.port, selection, None, feed,
                                                            campaign=campaign, admin=False, phone=phone))
        except OSError as exc:
            parser.error(f"Could not bind the selected local address on port {args.port} ({exc}).")
        supporting = [admin]
        if phone:
            try:
                certificate = TabletListener(selection["bind"], args.port + 1, selection, None, None,
                                             campaign=None, admin=False, phone=phone, certificate_only=True)
            except OSError as exc:
                parser.error(f"Could not bind the phone-only certificate listener on port {args.port + 1} ({exc}).")
            supporting.append(listeners.enter_context(certificate))
        feed.enroll_power_saver()
        if isinstance(feed, CurrentGameFeed):
            feed.state()
        # An unregistered game may already have a stable identity from a fresh frame.
        # Pin it before opening the access file. With no such frame, stay in memory.
        if isinstance(feed, CurrentGameFeed):
            feed.state()
        # Take ownership of the local port before opening the persistent access file.
        try:
            path = screen_control.access_path(selection, campaign, feed, args.port, args.network_scope)
            tablet.pairing = admin.pairing = Pairing(single_screen=args.single_screen, path=path)
        except (OSError, ValueError) as exc:
            parser.error(f"Could not open the saved screens for this network. {exc}")
        admin.stop_sharing = tablet.shutdown
        desktop_port = os.environ.get("CAMP_ATLAS_DESKTOP_PORT", "")
        if re.fullmatch(r"[0-9]{1,5}", desktop_port) and 0 < int(desktop_port) <= 65535:
            admin.desktop_url = f"http://127.0.0.1:{desktop_port}/?{urlencode({'campaign':campaign})}#atlas"
        if args.network_scope:
            from screen_network import monitor_network

            def network_changed():
                tablet.pairing.stopping = True
                threading.Thread(target=tablet.shutdown, daemon=True).start()

            try:
                listeners.enter_context(monitor_network(selection, args.network_scope, network_changed))
                if feed.campaign:
                    screen_control.remember_network(campaign, selection, args.network_scope)
            except (OSError, ValueError, RuntimeError) as exc:
                parser.error(f"Unable to confirm the selected Windows network. {exc}")
        workers = [threading.Thread(target=listener.serve_forever, daemon=True) for listener in supporting]
        for worker in workers:
            worker.start()
        try:
            print(f"Manage screens on this PC at {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            tablet.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            for listener in supporting:
                listener.shutdown()
            for worker in workers:
                worker.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
