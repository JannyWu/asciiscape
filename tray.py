#!/usr/bin/env python3
"""Persistent KDE/Freedesktop StatusNotifierItem system tray for AsciiScape.

Uses pure GLib/Gio D-Bus (org.kde.StatusNotifierItem + com.canonical.dbusmenu)
with zero extra dependencies beyond AsciiScape's existing PyGObject stack.
"""
import os
import signal
import subprocess
import sys

import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALL_DIR = "/usr/share/asciiscape"


def _resource(local, installed):
    return local if os.path.exists(local) else installed


GUI_PATH = _resource(os.path.join(SCRIPT_DIR, "gui.py"),
                     os.path.join(INSTALL_DIR, "gui.py"))
ENGINE_PATH = _resource(os.path.join(SCRIPT_DIR, "native", "asciiscape-engine"),
                        "/usr/bin/asciiscape-engine")
LIB_PATH = _resource(os.path.join(SCRIPT_DIR, "wallpapers", "specs"),
                     os.path.join(INSTALL_DIR, "wallpapers", "specs"))
SPEC_PATH = os.path.expanduser("~/.config/asciiscape/my_image.json")
SERVICE_FILE = os.path.expanduser("~/.config/systemd/user/asciiscape.service")
SVG_PATH = _resource(
    os.path.join(SCRIPT_DIR, "asciiscape.svg"),
    "/usr/share/icons/hicolor/scalable/apps/asciiscape.svg",
)

TRAY_BUS_NAME = "com.asciiscape.tray"
SNI_OBJECT_PATH = "/StatusNotifierItem"
MENU_OBJECT_PATH = "/MenuBar"
WATCHER_BUS_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_OBJECT_PATH = "/StatusNotifierWatcher"
WATCHER_IFACE = "org.kde.StatusNotifierWatcher"

SNI_INTROSPECTION_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
  </interface>
</node>
"""

DBUSMENU_INTROSPECTION_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
  </interface>
</node>
"""

MENU_OPEN_UI = 1
MENU_SEP_1 = 2
MENU_TOGGLE_ENGINE = 3
MENU_KILL_ALL = 4
MENU_SEP_2 = 5
MENU_QUIT_TRAY = 6


def _render_icon_pixmaps(svg_path, sizes=(32, 64)):
    """Render SVG to a list of (w, h, ARGB32-big-endian bytes) for SNI IconPixmap."""
    pixmaps = []
    if not svg_path or not os.path.exists(svg_path):
        return pixmaps
    for size in sizes:
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(svg_path, size, size, True)
            if not pb.get_has_alpha():
                pb = pb.add_alpha(False, 0, 0, 0)
            w = pb.get_width()
            h = pb.get_height()
            rowstride = pb.get_rowstride()
            pixels = pb.get_pixels()
            argb = bytearray(w * h * 4)
            out_idx = 0
            for y in range(h):
                row_start = y * rowstride
                for x in range(w):
                    p = row_start + x * 4
                    # GdkPixbuf is RGBA; SNI IconPixmap expects network byte order ARGB32.
                    argb[out_idx] = pixels[p + 3]
                    argb[out_idx + 1] = pixels[p]
                    argb[out_idx + 2] = pixels[p + 1]
                    argb[out_idx + 3] = pixels[p + 2]
                    out_idx += 4
            pixmaps.append((w, h, bytes(argb)))
        except Exception as e:
            print(f"tray: icon render ({size}px) failed: {e}", file=sys.stderr)
    return pixmaps


def _run_systemctl(*args, timeout=5):
    try:
        return subprocess.run(
            ["systemctl", "--user", *args],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:
        return None


def _user_pids_matching(predicate):
    """Return PIDs owned by the current UID whose /proc/<pid>/cmdline matches predicate."""
    my_uid = os.getuid()
    my_pid = os.getpid()
    matches = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return matches
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == my_pid:
            continue
        try:
            uid = None
            with open(f"/proc/{pid}/status", "r", errors="replace") as f:
                for line in f:
                    if line.startswith("Uid:"):
                        uid = int(line.split()[1])
                        break
            if uid != my_uid:
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            if not raw:
                continue
            argv = [a.decode("utf-8", errors="replace") for a in raw.split(b"\x00") if a]
            if argv and predicate(argv):
                matches.append(pid)
        except (OSError, ValueError):
            continue
    return matches


def _is_engine_argv(argv):
    return os.path.basename(argv[0]) == "asciiscape-engine"


def _is_gui_argv(argv):
    exe = os.path.basename(argv[0])
    if not (exe.startswith("python") or exe in ("gui.py", "asciiscape")):
        return False
    gui_abs = os.path.abspath(GUI_PATH)
    for arg in argv:
        if os.path.basename(arg) == "gui.py":
            if os.path.abspath(arg) == gui_abs or "asciiscape" in arg:
                return True
    return False


def _is_service_active():
    r = _run_systemctl("is-active", "asciiscape.service", timeout=3)
    return r is not None and r.returncode == 0 and r.stdout.strip() == "active"


def is_engine_running():
    return _is_service_active() or bool(_user_pids_matching(_is_engine_argv))


def _terminate_pids(pids):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def launch_gui():
    if not os.path.exists(GUI_PATH):
        print(f"tray: gui.py not found at {GUI_PATH}", file=sys.stderr)
        return
    try:
        subprocess.Popen(
            [sys.executable, GUI_PATH],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        print(f"tray: failed to launch gui.py: {e}", file=sys.stderr)


def start_engine():
    if os.path.exists(SERVICE_FILE):
        r = _run_systemctl("start", "asciiscape.service", timeout=10)
        if r is not None and r.returncode == 0:
            return
    if os.path.exists(ENGINE_PATH) and os.path.exists(SPEC_PATH):
        try:
            subprocess.Popen(
                [ENGINE_PATH, "--spec", SPEC_PATH, "--lib", LIB_PATH],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except OSError as e:
            print(f"tray: failed to start engine: {e}", file=sys.stderr)
    launch_gui()


def stop_engine():
    _run_systemctl("stop", "asciiscape.service", timeout=10)
    _terminate_pids(_user_pids_matching(_is_engine_argv))


def kill_everything():
    stop_engine()
    _terminate_pids(_user_pids_matching(_is_gui_argv))


class AsciiScapeTray:
    def __init__(self, loop):
        self.loop = loop
        self.conn = None
        self.own_id = 0
        self.watch_id = 0
        self.sni_reg_id = 0
        self.menu_reg_id = 0
        self.poll_id = 0
        self.acquired = False
        self.revision = 1
        self.engine_running = is_engine_running()
        self.icon_pixmaps = _render_icon_pixmaps(SVG_PATH, sizes=(32, 64))

        self.sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_INTROSPECTION_XML)
        self.menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_INTROSPECTION_XML)

    def start(self):
        self.own_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            TRAY_BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            self._on_name_acquired,
            self._on_name_lost,
        )

    def stop(self):
        if self.poll_id:
            GLib.source_remove(self.poll_id)
            self.poll_id = 0
        if self.watch_id:
            Gio.bus_unwatch_name(self.watch_id)
            self.watch_id = 0
        if self.conn is not None:
            if self.sni_reg_id:
                self.conn.unregister_object(self.sni_reg_id)
                self.sni_reg_id = 0
            if self.menu_reg_id:
                self.conn.unregister_object(self.menu_reg_id)
                self.menu_reg_id = 0
        if self.own_id:
            Gio.bus_unown_name(self.own_id)
            self.own_id = 0
        self.loop.quit()

    def _on_bus_acquired(self, conn, name):
        self.conn = conn
        self.sni_reg_id = conn.register_object(
            SNI_OBJECT_PATH,
            self.sni_info.interfaces[0],
            self._on_sni_method_call,
            self._on_sni_get_property,
            None,
        )
        self.menu_reg_id = conn.register_object(
            MENU_OBJECT_PATH,
            self.menu_info.interfaces[0],
            self._on_menu_method_call,
            self._on_menu_get_property,
            None,
        )

    def _on_name_acquired(self, conn, name):
        self.acquired = True
        self.watch_id = Gio.bus_watch_name_on_connection(
            conn,
            WATCHER_BUS_NAME,
            Gio.BusNameWatcherFlags.NONE,
            self._on_watcher_appeared,
            self._on_watcher_vanished,
        )
        if not self.poll_id:
            self.poll_id = GLib.timeout_add_seconds(5, self._poll_status)

    def _on_name_lost(self, conn, name):
        # Single-instance: another tray already owns com.asciiscape.tray or bus died.
        self.stop()

    def _on_watcher_appeared(self, conn, name, name_owner):
        self._register_with_watcher()

    def _on_watcher_vanished(self, conn, name):
        pass

    def _register_with_watcher(self):
        if self.conn is None:
            return
        self.conn.call(
            WATCHER_BUS_NAME,
            WATCHER_OBJECT_PATH,
            WATCHER_IFACE,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (SNI_OBJECT_PATH,)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
            self._on_register_done,
        )

    def _on_register_done(self, conn, res):
        try:
            conn.call_finish(res)
        except GLib.Error as e:
            print(f"tray: StatusNotifierWatcher registration failed: {e.message}", file=sys.stderr)

    # ---- status updates -------------------------------------------------------------

    def _refresh_status(self):
        running = is_engine_running()
        if running != self.engine_running:
            self.engine_running = running
            self.revision += 1
            self._emit_signal(SNI_OBJECT_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
            self._emit_signal(
                MENU_OBJECT_PATH,
                "com.canonical.dbusmenu",
                "LayoutUpdated",
                GLib.Variant("(ui)", (self.revision, 0)),
            )
            return True
        return False

    def _poll_status(self):
        self._refresh_status()
        return True

    def _emit_signal(self, path, iface, name, params):
        if self.conn is None:
            return
        try:
            self.conn.emit_signal(None, path, iface, name, params)
        except GLib.Error:
            pass

    # ---- org.kde.StatusNotifierItem -------------------------------------------------

    def _on_sni_method_call(self, conn, sender, path, iface, method, params, invocation):
        if method == "Activate":
            launch_gui()
            invocation.return_value(None)
        elif method in ("ContextMenu", "SecondaryActivate", "Scroll"):
            invocation.return_value(None)
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", f"Unknown method: {method}"
            )

    def _on_sni_get_property(self, conn, sender, path, iface, prop):
        if prop == "Category":
            return GLib.Variant("s", "ApplicationStatus")
        if prop == "Id":
            return GLib.Variant("s", "asciiscape")
        if prop == "Title":
            return GLib.Variant("s", "AsciiScape")
        if prop == "Status":
            return GLib.Variant("s", "Active")
        if prop == "WindowId":
            return GLib.Variant("i", 0)
        if prop == "IconName":
            return GLib.Variant("s", "asciiscape")
        if prop == "IconPixmap":
            return GLib.Variant("a(iiay)", self.icon_pixmaps)
        if prop in ("OverlayIconName", "AttentionIconName", "AttentionMovieName"):
            return GLib.Variant("s", "")
        if prop in ("OverlayIconPixmap", "AttentionIconPixmap"):
            return GLib.Variant("a(iiay)", [])
        if prop == "ToolTip":
            desc = "Wallpaper engine: Running" if self.engine_running else "Wallpaper engine: Stopped"
            return GLib.Variant("(sa(iiay)ss)", ("asciiscape", [], "AsciiScape", desc))
        if prop == "ItemIsMenu":
            return GLib.Variant("b", False)
        if prop == "Menu":
            return GLib.Variant("o", MENU_OBJECT_PATH)
        return None

    # ---- com.canonical.dbusmenu -----------------------------------------------------

    def _menu_items(self):
        toggle_label = "Stop Wallpaper Engine" if self.engine_running else "Start Wallpaper Engine"
        return [
            (MENU_OPEN_UI, {"label": GLib.Variant("s", "Open AsciiScape UI"),
                            "enabled": GLib.Variant("b", True),
                            "visible": GLib.Variant("b", True)}),
            (MENU_SEP_1, {"type": GLib.Variant("s", "separator"),
                          "visible": GLib.Variant("b", True)}),
            (MENU_TOGGLE_ENGINE, {"label": GLib.Variant("s", toggle_label),
                                  "enabled": GLib.Variant("b", True),
                                  "visible": GLib.Variant("b", True)}),
            (MENU_KILL_ALL, {"label": GLib.Variant("s", "Kill Everything (Engine + UI + Tray)"),
                             "enabled": GLib.Variant("b", True),
                             "visible": GLib.Variant("b", True)}),
            (MENU_SEP_2, {"type": GLib.Variant("s", "separator"),
                          "visible": GLib.Variant("b", True)}),
            (MENU_QUIT_TRAY, {"label": GLib.Variant("s", "Quit Tray"),
                              "enabled": GLib.Variant("b", True),
                              "visible": GLib.Variant("b", True)}),
        ]

    @staticmethod
    def _filter_props(props, names):
        if not names:
            return props
        want = set(names)
        return {k: v for k, v in props.items() if k in want}

    def _build_layout(self, parent_id, depth, prop_names):
        items = self._menu_items()
        if parent_id == 0:
            root_props = self._filter_props(
                {"children-display": GLib.Variant("s", "submenu")}, prop_names
            )
            children = []
            if depth != 0:
                for item_id, props in items:
                    fp = self._filter_props(props, prop_names)
                    children.append(GLib.Variant("(ia{sv}av)", (item_id, fp, [])))
            return (0, root_props, children)
        for item_id, props in items:
            if item_id == parent_id:
                return (item_id, self._filter_props(props, prop_names), [])
        return (parent_id, {}, [])

    def _handle_menu_click(self, item_id):
        if item_id == MENU_OPEN_UI:
            launch_gui()
        elif item_id == MENU_TOGGLE_ENGINE:
            if is_engine_running():
                stop_engine()
            else:
                start_engine()
            GLib.timeout_add(400, lambda: (self._refresh_status(), False)[1])
        elif item_id == MENU_KILL_ALL:
            kill_everything()
            self.stop()
        elif item_id == MENU_QUIT_TRAY:
            self.stop()

    def _on_menu_method_call(self, conn, sender, path, iface, method, params, invocation):
        if method == "GetLayout":
            parent_id, depth, prop_names = params.unpack()
            layout = self._build_layout(parent_id, depth, prop_names)
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (self.revision, layout)))
        elif method == "GetGroupProperties":
            ids, prop_names = params.unpack()
            by_id = dict(self._menu_items())
            out = []
            for item_id in ids:
                if item_id in by_id:
                    out.append((item_id, self._filter_props(by_id[item_id], prop_names)))
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
        elif method == "GetProperty":
            item_id, name = params.unpack()
            by_id = dict(self._menu_items())
            val = by_id.get(item_id, {}).get(name)
            if val is None:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.InvalidArgs",
                    f"Unknown property {name} on item {item_id}",
                )
            else:
                invocation.return_value(GLib.Variant("(v)", (val,)))
        elif method == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._handle_menu_click(item_id)
            invocation.return_value(None)
        elif method == "EventGroup":
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self._handle_menu_click(item_id)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            changed = self._refresh_status()
            invocation.return_value(GLib.Variant("(b)", (changed,)))
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", f"Unknown method: {method}"
            )

    def _on_menu_get_property(self, conn, sender, path, iface, prop):
        if prop == "Version":
            return GLib.Variant("u", 3)
        if prop == "TextDirection":
            return GLib.Variant("s", "ltr")
        if prop == "Status":
            return GLib.Variant("s", "normal")
        if prop == "IconThemePath":
            return GLib.Variant("as", [])
        return None


def main():
    loop = GLib.MainLoop()
    tray = AsciiScapeTray(loop)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (tray.stop(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (tray.stop(), False)[1])
    tray.start()
    try:
        loop.run()
    except KeyboardInterrupt:
        tray.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
