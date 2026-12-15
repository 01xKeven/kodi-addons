# -*- coding: utf-8 -*-
import json
import os
import re
import time
from threading import Thread
import xml.etree.ElementTree as ET
import xbmc
import xbmcgui
import xbmcvfs

PROP_PREFIX = "fentastic.widget_path."
PROP_KICK_PREFIX = "fentastic.widget_kick."
PROP_EMPTY_PREFIX = "fentastic.widget_empty."
PROP_DIRTY = "fentastic.widgets_manifest_dirty"
PROP_ALIVE = "fentastic.home_widgets_service_alive"

_MENU_PROP_RE = re.compile(
    r"(?:Container\(9000\)\.ListItem\.Property\(id\)|Window\(Home\)\.Property\(fentastic\.cinema_section\))\s*,\s*([A-Za-z0-9_.-]+)"
)
_STACKED_PATH_RE = re.compile(
    r"^\$INFO\[Window\(Home\)\.Property\(fentastic\.(\d+)\.path\)\]$"
)
_LAZY_PROP_RE = re.compile(
    r"^\$INFO\[Window\(Home\)\.Property\(fentastic\.widget_path\.([^\)]+)\)\]$"
)


def get_skin_xml_dir():
    return xbmcvfs.translatePath("special://skin/xml/")


def _load_xml_root(path):
    try:
        return ET.parse(path).getroot()
    except Exception:
        return None


def _indent_xml(elem, level=0):
    indent = "\n" + level * "    "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = indent + "    "
        for child in elem:
            _indent_xml(child, level + 1)
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = indent
    elif level and (not elem.tail or not elem.tail.strip()):
        elem.tail = indent


def _upsert_param(include_elem, name, value, after_name=None):
    for child in include_elem.findall("param"):
        if child.get("name") == name:
            if child.get("value") == value:
                return False
            child.set("value", value)
            return True
    new_elem = ET.Element("param", {"name": name, "value": value})
    children = list(include_elem)
    insert_idx = len(children)
    if after_name:
        for idx, child in enumerate(children):
            if child.tag == "param" and child.get("name") == after_name:
                insert_idx = idx + 1
                break
    include_elem.insert(insert_idx, new_elem)
    return True


def patch_widget_xml_file(xml_path):
    """Ensure a script-fentastic-widget_*.xml file uses lazy content_url and empty_ready params."""
    root = _load_xml_root(xml_path)
    if root is None:
        return False
    changed = False
    for inc in root.iter("include"):
        content_name = inc.get("content", "")
        if not content_name.startswith("WidgetList"):
            continue
        params = {p.get("name"): p.get("value", "") for p in inc.findall("param")}
        list_id = params.get("list_id", "").strip()
        content_path = params.get("content_path", "").strip()
        if not list_id or not content_path:
            continue
        stacked_match = _STACKED_PATH_RE.match(content_path)
        if stacked_match:
            parent_id = stacked_match.group(1)
            expected_ready = f"!String.IsEmpty(Window(Home).Property(fentastic.{parent_id}.path))"
            if _upsert_param(inc, "empty_ready", expected_ready, after_name="content_path"):
                changed = True
            continue
        if _LAZY_PROP_RE.match(content_path):
            continue
        lazy_url = f"$INFO[Window(Home).Property({PROP_PREFIX}{list_id})]"
        lazy_ready = f"!String.IsEmpty(Window(Home).Property({PROP_PREFIX}{list_id}))"
        if _upsert_param(inc, "content_url", lazy_url, after_name="content_path"):
            changed = True
        if _upsert_param(inc, "empty_ready", lazy_ready, after_name="content_url"):
            changed = True
    if not changed:
        return False
    _indent_xml(root)
    xml_bytes = ET.tostring(root, encoding="utf-8")
    payload = b'<?xml version="1.0" encoding="UTF-8"?>\n' + xml_bytes
    with open(xml_path, "wb") as f:
        f.write(payload)
    return True


def ensure_lazy_widget_xmls(skin_xml_dir=None):
    """Upgrade any existing or newly generated script-fentastic-widget_*.xml files."""
    xml_dir = skin_xml_dir or get_skin_xml_dir()
    if not xml_dir or not os.path.isdir(xml_dir):
        return False
    any_changed = False
    for fname in sorted(os.listdir(xml_dir)):
        if fname.startswith("script-fentastic-widget_") and fname.endswith(".xml"):
            if patch_widget_xml_file(os.path.join(xml_dir, fname)):
                any_changed = True
    return any_changed


def _collect_includes_from_dir(xml_dir):
    """Load named <include name='...'> definitions across Home.xml widget include files."""
    include_defs = {}
    if not os.path.isdir(xml_dir):
        return include_defs
    candidate_files = ["Home.xml", "Includes.xml", "Includes_Home.xml"]
    for fname in sorted(os.listdir(xml_dir)):
        if fname.startswith("script-fentastic-widget_") and fname.endswith(".xml"):
            candidate_files.append(fname)
    inc_root = _load_xml_root(os.path.join(xml_dir, "Includes.xml"))
    if inc_root is not None:
        for inc_ref in inc_root.findall("include"):
            ref_file = inc_ref.get("file")
            if ref_file and ref_file not in candidate_files:
                candidate_files.append(ref_file)
    for fname in candidate_files:
        fpath = os.path.join(xml_dir, fname)
        if not os.path.isfile(fpath):
            continue
        root = _load_xml_root(fpath)
        if root is None:
            continue
        for inc_def in root.findall("include"):
            inc_name = inc_def.get("name")
            if inc_name:
                include_defs[inc_name] = inc_def
    return include_defs


def _extract_widgets_from_node(node, include_defs, menu_id="", visited=None):
    """Extract ordered (list_id, content_path, is_stacked_parent) tuples from a Home menu node."""
    if visited is None:
        visited = frozenset()
    widgets = []
    for child in node:
        tag = child.tag
        if tag == "include":
            content_name = (child.get("content") or "").strip()
            if content_name and content_name.startswith("WidgetList"):
                params = {p.get("name"): p.get("value", "") for p in child.findall("param")}
                list_id = params.get("list_id", "").strip()
                content_path = params.get("content_path", "").strip()
                if (
                    list_id
                    and content_path
                    and not _STACKED_PATH_RE.match(content_path)
                    and not _LAZY_PROP_RE.match(content_path)
                ):
                    widgets.append((list_id, content_path, content_name == "WidgetListCategoryStacked"))
                continue
            ref_name = content_name or (child.text or "").strip()
            if ref_name and ref_name in include_defs and ref_name not in visited:
                widgets.extend(
                    _extract_widgets_from_node(
                        include_defs[ref_name],
                        include_defs,
                        menu_id,
                        visited | {ref_name},
                    )
                )
        else:
            if tag == "control" and child.get("id") == "14100":
                content_elem = child.find("content")
                if content_elem is not None and (content_elem.text or "").strip().endswith("14100)]"):
                    widgets.append(("14100", "favourites://", False))
            widgets.extend(_extract_widgets_from_node(child, include_defs, menu_id, visited))
    return widgets


def scan_home_widget_manifest(skin_xml_dir=None):
    """Discover all menus in Home.xml group 2000 and map each menu_id to its widgets."""
    xml_dir = skin_xml_dir or get_skin_xml_dir()
    if not xml_dir or not os.path.isdir(xml_dir):
        return {}
    home_path = os.path.join(xml_dir, "Home.xml")
    home_root = _load_xml_root(home_path)
    if home_root is None:
        return {}
    container_2000 = None
    for ctrl in home_root.iter("control"):
        if ctrl.get("type") == "group" and ctrl.get("id") == "2000":
            container_2000 = ctrl
            break
    if container_2000 is None:
        return {}
    include_defs = _collect_includes_from_dir(xml_dir)
    manifest = {}
    for group in container_2000.findall("control"):
        if group.get("type") != "group":
            continue
        vis_texts = [v.text or "" for v in group.findall("visible")]
        menu_ids = []
        for vtxt in vis_texts:
            for mid in _MENU_PROP_RE.findall(vtxt):
                if mid not in menu_ids:
                    menu_ids.append(mid)
        if not menu_ids:
            continue
        raw_widgets = _extract_widgets_from_node(group, include_defs, menu_ids[0])
        deduped = []
        seen = {}
        for lid, cpath, is_stacked in raw_widgets:
            if lid in seen:
                continue
            seen[lid] = cpath
            deduped.append((lid, cpath, is_stacked))
        if not deduped and any(m in ("favorites", "favourites") for m in menu_ids):
            deduped.append(("14100", "favourites://", False))
        for mid in menu_ids:
            manifest[mid] = deduped
    return manifest


def get_manifest_mtime_sig(skin_xml_dir=None):
    xml_dir = skin_xml_dir or get_skin_xml_dir()
    if not xml_dir or not os.path.isdir(xml_dir):
        return ()
    sig = []
    for fname in sorted(os.listdir(xml_dir)):
        if fname in ("Home.xml", "Includes.xml", "Includes_Home.xml") or (
            fname.startswith("script-fentastic-widget_") and fname.endswith(".xml")
        ):
            fpath = os.path.join(xml_dir, fname)
            try:
                sig.append((fname, os.path.getmtime(fpath)))
            except OSError:
                pass
    return tuple(sig)


def get_focused_menu_id(get_infolabel=None, get_visibility=None):
    get_label = get_infolabel or xbmc.getInfoLabel
    get_vis = get_visibility or xbmc.getCondVisibility
    if get_vis("Skin.HasSetting(CinemaLookFeel)"):
        return (get_label("Window(Home).Property(fentastic.cinema_section)") or "").strip()
    return (get_label("Container(9000).ListItem.Property(id)") or "").strip()


def _fetch_first_directory_item(directory):
    try:
        rpc_cmd = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "Files.GetDirectory",
            "params": {"directory": directory, "media": "files"},
        }
        raw = xbmc.executeJSONRPC(json.dumps(rpc_cmd))
        data = json.loads(raw)
        files = data.get("result", {}).get("files", [])
        if files:
            first = files[0]
            return first.get("label", ""), first.get("file", "")
    except Exception:
        pass
    return "", ""


def _resolve_stacked_widgets(stacked_items, win):
    for list_id, content_path in stacked_items:
        if win.getProperty(f"fentastic.{list_id}.path"):
            continue
        label, path = _fetch_first_directory_item(content_path)
        if path:
            win.setProperty(f"fentastic.{list_id}.label", label)
            win.setProperty(f"{PROP_KICK_PREFIX}{list_id}1", "1")
            win.setProperty(f"fentastic.{list_id}.path", path)


class HomeWidgetsController:
    """Keeps non-focused Home menu widgets unloaded until the user focuses each menu."""

    def __init__(
        self,
        skin_xml_dir=None,
        win=None,
        get_infolabel=None,
        get_visibility=None,
        settle_seconds=0.18,
        scan_interval=15.0,
        stacked_resolver=None,
        kick_timeout=0.6,
        wave_size=2,
        wave_delay=0.14,
    ):
        self.skin_xml_dir = skin_xml_dir or get_skin_xml_dir()
        self.win = win or xbmcgui.Window(10000)
        self.get_infolabel = get_infolabel or xbmc.getInfoLabel
        self.get_visibility = get_visibility or xbmc.getCondVisibility
        self.settle_seconds = settle_seconds
        self.scan_interval = scan_interval
        self.kick_timeout = kick_timeout
        self.wave_size = max(1, wave_size)
        self.wave_delay = wave_delay
        self.stacked_resolver = stacked_resolver or _default_async_stacked_resolver
        self.manifest = {}
        self.mtime_sig = None
        self.last_scan_ts = 0.0
        self.unlocked_menus = set()
        self.active_props = {}
        self.kicked = {}
        self.pending_settle = set()
        self.empty_widgets = set()
        self.stacked_paths = {}
        self.last_empty_check_ts = 0.0
        self.staged_menu = None
        self.staged_queue = []
        self.last_wave_ts = 0.0
        self._cinema_cached = None
        self._cinema_ts = -10.0
        self.pending_menu = None
        self.pending_since = 0.0
        self.initialized = False

    def _current_menu(self, now):
        if (now - self._cinema_ts) >= 3.0 or self._cinema_cached is None:
            self._cinema_cached = bool(self.get_visibility("Skin.HasSetting(CinemaLookFeel)"))
            self._cinema_ts = now
        if self._cinema_cached:
            return (self.get_infolabel("Window(Home).Property(fentastic.cinema_section)") or "").strip()
        return (self.get_infolabel("Container(9000).ListItem.Property(id)") or "").strip()

    def _apply_widget_batch(self, batch, now):
        stacked_items = []
        for lid, cpath, is_stacked in batch:
            if self.active_props.get(lid) != cpath:
                self.win.clearProperty(PROP_EMPTY_PREFIX + lid)
                self.empty_widgets.discard(lid)
                self.pending_settle.add(lid)
                self._kick_widget(lid, now=now)
                self.win.setProperty(PROP_PREFIX + lid, cpath)
                self.active_props[lid] = cpath
            if is_stacked:
                stack_lid = f"{lid}1"
                self.win.clearProperty(PROP_EMPTY_PREFIX + stack_lid)
                self.empty_widgets.discard(stack_lid)
                self.pending_settle.add(stack_lid)
                self._kick_widget(stack_lid, now=now)
                stacked_items.append((lid, cpath))
        if stacked_items and self.stacked_resolver:
            self.stacked_resolver(stacked_items, self.win)

    def _kick_widget(self, list_id, now=None):
        ts = time.monotonic() if now is None else now
        self.win.setProperty(PROP_KICK_PREFIX + list_id, "1")
        self.kicked[list_id] = ts

    def _process_kicks(self, now):
        for lid in list(self.kicked.keys()):
            started_ts = self.kicked[lid]
            is_busy_or_loaded = self.get_visibility(
                f"Integer.IsGreater(Container({lid}).NumItems,0) | Container({lid}).IsUpdating"
            )
            if is_busy_or_loaded or (now - started_ts) >= self.kick_timeout:
                self.win.clearProperty(PROP_KICK_PREFIX + lid)
                del self.kicked[lid]

    def _current_menu_widget_ids(self, menu_id):
        ids = set()
        for lid, _cpath, is_stacked in self.manifest.get(menu_id, ()):
            ids.add(lid)
            if is_stacked:
                ids.add(f"{lid}1")
        return ids

    def _sync_stacked_paths(self, menu_id):
        for lid, _cpath, is_stacked in self.manifest.get(menu_id, ()):
            if not is_stacked:
                continue
            current_path = self.win.getProperty(f"fentastic.{lid}.path")
            if current_path and self.stacked_paths.get(lid) != current_path:
                self.stacked_paths[lid] = current_path
                stack_lid = f"{lid}1"
                self.win.clearProperty(PROP_EMPTY_PREFIX + stack_lid)
                self.empty_widgets.discard(stack_lid)
                self.pending_settle.add(stack_lid)

    def _process_empty_state(self, now, menu_id):
        current_ids = self._current_menu_widget_ids(menu_id)
        for lid in list(self.pending_settle):
            if lid in self.kicked:
                continue
            if lid not in current_ids:
                continue
            if self.get_visibility(f"Integer.IsGreater(Container({lid}).NumItems,0)"):
                self.pending_settle.discard(lid)
                self.win.clearProperty(PROP_EMPTY_PREFIX + lid)
                self.empty_widgets.discard(lid)
            elif not self.get_visibility(f"Container({lid}).IsUpdating"):
                self.win.setProperty(PROP_EMPTY_PREFIX + lid, "1")
                self.empty_widgets.add(lid)
                self.pending_settle.discard(lid)
        if self.empty_widgets and (now - self.last_empty_check_ts) >= 1.0:
            self.last_empty_check_ts = now
            for lid in list(self.empty_widgets):
                if lid not in current_ids:
                    continue
                if self.get_visibility(f"Integer.IsGreater(Container({lid}).NumItems,0)"):
                    self.win.clearProperty(PROP_EMPTY_PREFIX + lid)
                    self.empty_widgets.discard(lid)

    def refresh_manifest(self, force=False):
        new_sig = get_manifest_mtime_sig(self.skin_xml_dir)
        if force or new_sig != self.mtime_sig:
            if ensure_lazy_widget_xmls(self.skin_xml_dir):
                new_sig = get_manifest_mtime_sig(self.skin_xml_dir)
            self.mtime_sig = new_sig
            self.manifest = scan_home_widget_manifest(self.skin_xml_dir)
            self._reconcile_unlocked_properties()
            return True
        return False

    def _reconcile_unlocked_properties(self, now=None):
        desired = {}
        desired_stacked = set()
        for mid in self.unlocked_menus:
            for item in self.manifest.get(mid, ()):
                desired[item[0]] = (item[1], item[2])
                if item[2]:
                    desired_stacked.add(f"{item[0]}1")
        for lid in list(self.active_props.keys()):
            if lid not in desired:
                self.win.clearProperty(PROP_PREFIX + lid)
                self.win.clearProperty(PROP_KICK_PREFIX + lid)
                self.win.clearProperty(PROP_EMPTY_PREFIX + lid)
                self.kicked.pop(lid, None)
                self.pending_settle.discard(lid)
                self.empty_widgets.discard(lid)
                self.stacked_paths.pop(lid, None)
                stack_lid = f"{lid}1"
                if stack_lid not in desired_stacked:
                    self.win.clearProperty(PROP_KICK_PREFIX + stack_lid)
                    self.win.clearProperty(PROP_EMPTY_PREFIX + stack_lid)
                    self.kicked.pop(stack_lid, None)
                    self.pending_settle.discard(stack_lid)
                    self.empty_widgets.discard(stack_lid)
                del self.active_props[lid]
        stacked_to_resolve = []
        for lid, (cpath, is_stacked) in desired.items():
            if self.active_props.get(lid) != cpath:
                self.win.clearProperty(PROP_EMPTY_PREFIX + lid)
                self.empty_widgets.discard(lid)
                self.pending_settle.add(lid)
                self._kick_widget(lid, now=now)
                self.win.setProperty(PROP_PREFIX + lid, cpath)
                self.active_props[lid] = cpath
                if is_stacked:
                    stack_lid = f"{lid}1"
                    self.win.clearProperty(f"fentastic.{lid}.path")
                    self.win.clearProperty(f"fentastic.{lid}.label")
                    self.win.clearProperty(PROP_EMPTY_PREFIX + stack_lid)
                    self.empty_widgets.discard(stack_lid)
                    self.pending_settle.add(stack_lid)
                    self.stacked_paths.pop(lid, None)
                    self._kick_widget(stack_lid, now=now)
                    stacked_to_resolve.append((lid, cpath))
        if stacked_to_resolve and self.stacked_resolver:
            self.stacked_resolver(stacked_to_resolve, self.win)

    def unlock_menu(self, menu_id, now=None):
        if not menu_id:
            return False
        ts = time.monotonic() if now is None else now
        if menu_id not in self.manifest:
            self.refresh_manifest(force=True)
        newly_unlocked = menu_id not in self.unlocked_menus
        self.unlocked_menus.add(menu_id)
        pending_items = [
            item
            for item in self.manifest.get(menu_id, ())
            if self.active_props.get(item[0]) != item[1]
        ]
        if not pending_items:
            return newly_unlocked
        first_wave = pending_items[: self.wave_size]
        rest = pending_items[self.wave_size :]
        self._apply_widget_batch(first_wave, ts)
        if rest and self.wave_delay > 0:
            self.staged_menu = menu_id
            self.staged_queue = rest
            self.last_wave_ts = ts
        else:
            if rest:
                self._apply_widget_batch(rest, ts)
            if self.staged_menu == menu_id:
                self.staged_menu = None
                self.staged_queue = []
        return newly_unlocked

    def step(self, now=None, home_visible=None):
        ts = time.monotonic() if now is None else now
        if self.kicked:
            self._process_kicks(ts)
        if self.win.getProperty(PROP_DIRTY) == "true":
            self.win.clearProperty(PROP_DIRTY)
            self.refresh_manifest(force=True)
            self.last_scan_ts = ts
        elif self.mtime_sig is None or (ts - self.last_scan_ts) >= self.scan_interval:
            self.refresh_manifest(force=False)
            self.last_scan_ts = ts

        if home_visible is None:
            home_visible = bool(self.get_visibility("Window.IsVisible(home)"))
        if not home_visible:
            self.pending_menu = None
            return False

        menu_id = self._current_menu(ts)
        if not menu_id:
            return False

        self._sync_stacked_paths(menu_id)

        if (
            self.staged_queue
            and self.staged_menu == menu_id
            and (ts - self.last_wave_ts) >= self.wave_delay
        ):
            batch = self.staged_queue[: self.wave_size]
            self.staged_queue = self.staged_queue[self.wave_size :]
            self.last_wave_ts = ts
            self._apply_widget_batch(batch, ts)
            if not self.staged_queue:
                self.staged_menu = None

        unlocked_now = False
        if not self.initialized:
            self.initialized = True
            self.pending_menu = None
            self.unlock_menu(menu_id, now=ts)
            unlocked_now = True
        elif menu_id in self.unlocked_menus:
            self.pending_menu = None
            if (
                self.staged_menu != menu_id
                and any(
                    self.active_props.get(w[0]) != w[1]
                    for w in self.manifest.get(menu_id, ())
                )
            ):
                self.unlock_menu(menu_id, now=ts)
                unlocked_now = True
        elif menu_id != self.pending_menu:
            self.pending_menu = menu_id
            self.pending_since = ts
        elif (ts - self.pending_since) >= self.settle_seconds:
            self.pending_menu = None
            self.unlock_menu(menu_id, now=ts)
            unlocked_now = True

        self._process_empty_state(ts, menu_id)
        return unlocked_now


def _default_async_stacked_resolver(stacked_items, win):
    Thread(target=_resolve_stacked_widgets, args=(stacked_items, win), daemon=True).start()


def mark_manifest_dirty(win=None):
    target_win = win or xbmcgui.Window(10000)
    target_win.setProperty(PROP_DIRTY, "true")


def home_widgets_monitor(monitor):
    home = xbmcgui.Window(10000)
    home.setProperty(PROP_ALIVE, "true")
    controller = HomeWidgetsController(
        win=home,
        get_infolabel=monitor.get_infolabel,
        get_visibility=monitor.get_visibility,
    )
    try:
        controller.refresh_manifest(force=True)
        while not monitor.abortRequested():
            if home.getProperty("pause_services") == "true" or xbmc.getSkinDir() != "skin.fentastic":
                monitor.waitForAbort(2)
                continue
            home_visible = monitor.get_visibility("Window.IsVisible(home)")
            controller.step(home_visible=home_visible)
            if not home_visible:
                delay = 0.75
            elif controller.kicked or controller.pending_menu or controller.staged_queue:
                delay = 0.08
            else:
                delay = 0.25
            monitor.waitForAbort(delay)
    finally:
        try:
            home.clearProperty(PROP_ALIVE)
        except Exception:
            pass
