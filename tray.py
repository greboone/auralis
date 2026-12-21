#!/usr/bin/env python3
"""
System Tray Indicator for Auralis.
Provides quick access to open the web console, restart audio, mute, and exit from the Cinnamon/Linux desktop tray.
"""

import os
import sys
import logging
import threading
import subprocess

try:
    import gi
    gi.require_version('AppIndicator3', '0.1')
    gi.require_version('Gtk', '3.0')
    from gi.repository import AppIndicator3, Gtk, GLib
    try:
        GLib.threads_init()
    except Exception:
        pass
    HAS_TRAY = True
except Exception as e:
    HAS_TRAY = False

logger = logging.getLogger("AuralisTray")


class AuralisTray:
    def __init__(self, engine, url="http://127.0.0.1:8765", on_quit=None):
        self.engine = engine
        self.url = url
        self.on_quit = on_quit
        self.indicator = None
        self.thread = None

    def start(self):
        if not HAS_TRAY:
            logger.warning("AppIndicator3 or Gtk not available; system tray disabled.")
            return False

        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def _run(self):
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "icon.png")
        if not os.path.exists(icon_path):
            icon_path = "audio-card"

        self.indicator = AppIndicator3.Indicator.new(
            "auralis",
            icon_path,
            AppIndicator3.IndicatorCategory.APPLICATION_STATUS
        )
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self.indicator.set_title("Auralis")

        menu = Gtk.Menu()

        # Title Item
        title_item = Gtk.MenuItem(label="🎛️ Auralis (Ativo)")
        title_item.set_sensitive(False)
        menu.append(title_item)

        menu.append(Gtk.SeparatorMenuItem())

        # 1. Definir como Padrão
        item_def = Gtk.MenuItem(label="⭐ Ativar Auralis como Padrão do Sistema")
        item_def.connect("activate", self._set_default)
        menu.append(item_def)

        # 2. Abrir Configurações
        item_open = Gtk.MenuItem(label="🌐 Abrir Painel / Configurações")
        item_open.connect("activate", self._open_browser)
        menu.append(item_open)

        # 2. Reiniciar Áudio
        item_restart = Gtk.MenuItem(label="🔄 Reiniciar Topologia de Áudio")
        item_restart.connect("activate", self._restart_audio)
        menu.append(item_restart)

        # 3. Transmitir na Rede (Simple Protocol Player)
        self.item_net_stream = Gtk.CheckMenuItem(label="📱 Transmitir na Rede (Simple Protocol)")
        net_active = bool(self.engine.get_network_stream_status().get("enabled", False))
        self.item_net_stream.set_active(net_active)
        self.item_net_stream.connect("toggled", self._toggle_network_stream)
        menu.append(self.item_net_stream)

        # 4. Silenciar Tudo
        self.item_mute = Gtk.CheckMenuItem(label="🔇 Silenciar Tudo (Mute Geral)")
        self.item_mute.connect("toggled", self._toggle_all_mute)
        menu.append(self.item_mute)

        menu.append(Gtk.SeparatorMenuItem())

        # 4. Sair
        item_exit = Gtk.MenuItem(label="❌ Sair do Auralis")
        item_exit.connect("activate", self._quit)
        menu.append(item_exit)

        # 5. Remover Configurações e Fechar
        item_reset = Gtk.MenuItem(label="🧹 Remover Configurações e Fechar")
        item_reset.connect("activate", self._reset_and_quit)
        menu.append(item_reset)

        menu.show_all()
        self.indicator.set_menu(menu)

        logger.info("System tray indicator active.")
        Gtk.main()


    def _set_default(self, _):
        try:
            self.engine.set_auralis_default(True, True)
            logger.info("Tray: Set Auralis as system default.")
        except Exception as e:
            logger.error(f"Tray set default error: {e}")

    def _open_browser(self, _):
        try:
            subprocess.Popen(["xdg-open", self.url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            logger.error(f"Failed to open browser: {e}")

    def _restart_audio(self, _):
        try:
            logger.info("Tray: restarting virtual audio topology...")
            self.engine.setup_virtual_topology()
        except Exception as e:
            logger.error(f"Tray restart audio error: {e}")

    def _toggle_network_stream(self, widget):
        active = widget.get_active()
        try:
            if active:
                status = self.engine.start_network_stream()
                logger.info(f"Tray: Network stream enabled on {status.get('primary_ip')}:{status.get('port')}")
            else:
                self.engine.stop_network_stream()
                logger.info("Tray: Network stream disabled.")
        except Exception as e:
            logger.error(f"Tray network stream toggle error: {e}")

    def _toggle_all_mute(self, widget):
        muted = widget.get_active()
        logger.info(f"Tray: Master mute toggled -> {muted}")
        for bus_id in ["A1", "A2", "A3", "A4", "B1", "NET"]:
            self.engine.set_strip_mute("output", bus_id, muted)

    def _quit(self, _):
        logger.info("Tray: Exiting Auralis...")
        if self.on_quit:
            self.on_quit()
        else:
            try:
                Gtk.main_quit()
            except Exception:
                pass
            os._exit(0)

    def _reset_and_quit(self, _):
        logger.info("Tray: Factory reset and exit requested...")
        try:
            self.engine.factory_reset_and_exit()
        except Exception as e:
            logger.error(f"Error in tray reset and quit: {e}")
        try:
            Gtk.main_quit()
        except Exception:
            pass
        os._exit(0)
