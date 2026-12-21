#!/usr/bin/env python3
"""
Audio Engine for Auralis.
Supports 4 Hardware Inputs, 5 Virtual Cables, and 6 Master Outputs (A1, A2, A3, A4, B1, NET).
"""

import os
import sys
import json
import time
import socket
import logging
import threading
import subprocess
from typing import Dict, List, Any, Optional, Tuple

try:
    import pulsectl
except ImportError:
    print("Error: pulsectl is required. Please install it with pip install pulsectl.")
    sys.exit(1)

from net_streamer import LowLatencyTCPStreamer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("AudioEngine")

CONFIG_FILE = os.path.expanduser("~/.config/auralis/config.json")
LOCAL_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# Virtual sink definitions
VIRTUAL_STRIPS = [
    {"id": "system", "name": "VM_System", "label": "Desktop / Geral", "desc": "Auralis - Desktop (Geral)"},
    {"id": "game", "name": "VM_Game", "label": "Jogos / Games", "desc": "Auralis - Jogos"},
    {"id": "voice", "name": "VM_Voice", "label": "Voz / Discord / Chat", "desc": "Auralis - Discord / Chat"},
    {"id": "music", "name": "VM_Music", "label": "Música / Media", "desc": "Auralis - Música"},
    {"id": "aux", "name": "VM_Aux", "label": "Sons / Aux / SFX", "desc": "Auralis - Sons / Aux"},
]

BROADCAST_SINK = {"name": "VM_Broadcast", "desc": "[Interno] Auralis - Broadcast (B1)"}
BROADCAST_SOURCE = {"name": "VM_Mic_Out", "desc": "Auralis - Microfone Virtual (B1)"}
NETWORK_SINK = {"name": "VM_Network", "desc": "[Interno] Auralis - Rede Local (NET)"}


def get_alsa_supported_rates(card_idx: Any) -> List[int]:
    """Detects physically supported sample rates from ALSA streams and codecs."""
    if card_idx is None:
        return [44100, 48000]
    rate_set = set()
    import glob, re
    # 1. Check ALSA Streams (USB Audio Headsets, DACs, Mics)
    for p in glob.glob(f"/proc/asound/card{card_idx}/stream*"):
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            for r in re.findall(r"Rates:\s*([0-9,\s]+)", content):
                for val in r.split(","):
                    v = val.strip()
                    if v.isdigit():
                        rate_set.add(int(v))
        except Exception:
            pass
    # 2. Check ALSA Codecs (Motherboard Realtek, Intel HDA, HDMI)
    for p in glob.glob(f"/proc/asound/card{card_idx}/codec*"):
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            for r in re.findall(r"rates\s*\[.*?\]:\s*([0-9\s]+)", content):
                for v in r.split():
                    if v.isdigit():
                        rate_set.add(int(v))
        except Exception:
            pass
    rates = sorted(list(rate_set))
    return rates if rates else [44100, 48000]


class AudioEngine:
    def __init__(self, config_path: Optional[str] = None):
        self.config_path = config_path or LOCAL_CONFIG_FILE
        self.pulse = None
        self.loaded_modules: List[str] = []
        self.lock = threading.RLock()
        self.cached_hardware = {"sinks": [], "sources": []}
        self.cached_apps = []
        self.route_modules: Dict[Tuple[str, str], int] = {}
        self.route_links: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
        self.network_stream_module: Optional[str] = None
        self.network_stream_error: str = ""
        self.tcp_streamer = LowLatencyTCPStreamer()
        self._seen_sink_inputs: set = set()
        self._desktop_categories_cache: Optional[Dict[str, set]] = None

        # 4 Hardware Inputs, 5 Virtual Strips, 4 Hardware Outputs (A1-A4) + Broadcast (B1) + Network Stream (NET)
        self.state: Dict[str, Any] = {
            "app_rules": {},
            "global_quality": {
                "sample_rate": 48000,
                "resample_quality": 7,
                "latency_msec": 20,
                "quantum": 256,
                "min_quantum": 128,
                "routing_mode": "direct",
                "preset": "balanced"
            },
            "network_stream": {
                "enabled": False,
                "port": 4711,
                "rate": 48000,
                "channels": 2,
                "format": "s16le",
                "source_mode": "bus_net",
                "engine": "low_latency",
                "latency_msec": 10,
                "auto_start": False
            },
            "inputs": {
                "mic1": {
                    "device": "",
                    "label": "MICROFONE 1",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "gain": 0.0,
                    "mono": True,
                    "routes": {"A1": False, "A2": False, "A3": False, "A4": False, "B1": True, "NET": False},
                    "dsp": {"eq_low": 0, "eq_mid": 0, "eq_high": 0, "gate": -45, "gate_enabled": False},
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4}
                },
                "mic2": {
                    "device": "",
                    "label": "MICROFONE 2 (FONE 1)",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "gain": 0.0,
                    "mono": True,
                    "routes": {"A1": False, "A2": False, "A3": False, "A4": False, "B1": False, "NET": False},
                    "dsp": {"eq_low": 0, "eq_mid": 0, "eq_high": 0, "gate": -45, "gate_enabled": False},
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4}
                },
                "mic3": {
                    "device": "",
                    "label": "MICROFONE 3 (FONE 2)",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "gain": 0.0,
                    "mono": True,
                    "routes": {"A1": False, "A2": False, "A3": False, "A4": False, "B1": False, "NET": False},
                    "dsp": {"eq_low": 0, "eq_mid": 0, "eq_high": 0, "gate": -45, "gate_enabled": False},
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4}
                },
                "mic4": {
                    "device": "",
                    "label": "ENTRADA 4 / ÁUDIO DO SISTEMA",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "gain": 0.0,
                    "mono": False,
                    "routes": {"A1": False, "A2": False, "A3": False, "A4": False, "B1": False, "NET": False},
                    "dsp": {"eq_low": 0, "eq_mid": 0, "eq_high": 0, "gate": -45, "gate_enabled": False},
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4}
                }
            },
            "virtual_strips": {
                "system": {
                    "sink_name": "VM_System",
                    "label": "DESKTOP / GERAL",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "routes": {"A1": True, "A2": False, "A3": False, "A4": False, "B1": False, "NET": True}
                },
                "game": {
                    "sink_name": "VM_Game",
                    "label": "JOGOS / GAMES",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "routes": {"A1": True, "A2": False, "A3": False, "A4": False, "B1": False, "NET": True}
                },
                "voice": {
                    "sink_name": "VM_Voice",
                    "label": "VOZ / DISCORD",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "routes": {"A1": True, "A2": False, "A3": False, "A4": False, "B1": False, "NET": True}
                },
                "music": {
                    "sink_name": "VM_Music",
                    "label": "MÚSICA / MEDIA",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "routes": {"A1": True, "A2": False, "A3": False, "A4": False, "B1": False, "NET": True}
                },
                "aux": {
                    "sink_name": "VM_Aux",
                    "label": "SONS / AUX / SFX",
                    "volume": 1.0,
                    "mute": False,
                    "solo": False,
                    "routes": {"A1": True, "A2": False, "A3": False, "A4": False, "B1": True, "NET": True}
                }
            },
            "outputs": {
                "A1": {
                    "device": "",
                    "label": "A1 - FONE WIRELESS 1",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                },
                "A2": {
                    "device": "",
                    "label": "A2 - FONE WIRELESS 2",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                },
                "A3": {
                    "device": "",
                    "label": "A3 - FONE SAÍDA P2",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                },
                "A4": {
                    "device": "",
                    "label": "A4 - FONE BLUETOOTH / AUX",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 60, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                },
                "B1": {
                    "device": "VM_Broadcast",
                    "label": "B1 - BROADCAST / VIRTUAL MIC",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 20, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                },
                "NET": {
                    "device": "VM_Network",
                    "label": "NET - REDE LOCAL / CELULAR",
                    "volume": 1.0,
                    "mute": False,
                    "quality": {"latency_msec": 40, "sample_rate": 0, "resample_quality": 4, "bluetooth_codec": "auto"}
                }
            }
        }

        self.peaks: Dict[str, float] = {}
        self.running = False
        self.meter_thread: Optional[threading.Thread] = None

        self._load_saved_config()

    def _load_saved_config(self):
        """Loads state from config.json if available with safe deep-merge."""
        target_path = self.config_path if os.path.exists(self.config_path) else (
            CONFIG_FILE if os.path.exists(CONFIG_FILE) else None
        )
        if target_path:
            try:
                with open(target_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    if "app_rules" in saved and isinstance(saved["app_rules"], dict):
                        valid_strips = {s["id"] for s in VIRTUAL_STRIPS}
                        for ak, sid in saved["app_rules"].items():
                            if isinstance(ak, str) and sid in valid_strips:
                                self.state["app_rules"][ak.lower()] = sid
                    if "global_quality" in saved and isinstance(saved["global_quality"], dict):
                        self.state["global_quality"].update(saved["global_quality"])
                    if "network_stream" in saved and isinstance(saved["network_stream"], dict):
                        self.state["network_stream"].update(saved["network_stream"])
                    for k, v in saved.get("inputs", {}).items():
                        if k in self.state["inputs"]:
                            if "routes" in v and isinstance(v["routes"], dict):
                                self.state["inputs"][k]["routes"].update(v.pop("routes"))
                            if "dsp" in v and isinstance(v["dsp"], dict):
                                self.state["inputs"][k]["dsp"].update(v.pop("dsp"))
                            if "quality" in v and isinstance(v["quality"], dict):
                                self.state["inputs"][k].setdefault("quality", {}).update(v.pop("quality"))
                            self.state["inputs"][k].update(v)
                    for k, v in saved.get("virtual_strips", {}).items():
                        if k in self.state["virtual_strips"]:
                            if "routes" in v and isinstance(v["routes"], dict):
                                self.state["virtual_strips"][k]["routes"].update(v.pop("routes"))
                            self.state["virtual_strips"][k].update(v)
                    for k, v in saved.get("outputs", {}).items():
                        if k in self.state["outputs"]:
                            if "quality" in v and isinstance(v["quality"], dict):
                                self.state["outputs"][k].setdefault("quality", {}).update(v.pop("quality"))
                            self.state["outputs"][k].update(v)
                logger.info(f"Loaded configuration from {target_path}")
            except Exception as e:
                logger.warning(f"Could not load config: {e}")

        # Ensure all route keys exist in state
        all_buses = ["A1", "A2", "A3", "A4", "B1", "NET"]
        for s in self.state["inputs"].values():
            if "routes" in s:
                for b in all_buses:
                    if b not in s["routes"]:
                        s["routes"][b] = False
        for s in self.state["virtual_strips"].values():
            if "routes" in s:
                for b in all_buses:
                    if b not in s["routes"]:
                        s["routes"][b] = (b == "NET")

        # Ensure new low-latency fields exist even when migrating older config.json
        gq = self.state.setdefault("global_quality", {})
        if "quantum" not in gq:
            gq["quantum"] = 256
        if "routing_mode" not in gq:
            gq["routing_mode"] = "direct"
        if gq.get("min_quantum", 512) > gq["quantum"]:
            gq["min_quantum"] = max(64, gq["quantum"] // 2)

        ns = self.state.setdefault("network_stream", {})
        if "engine" not in ns:
            ns["engine"] = "low_latency"
        if "latency_msec" not in ns:
            ns["latency_msec"] = 10

        # Network stream starts inactive unless auto_start is enabled
        if not ns.get("auto_start", False):
            ns["enabled"] = False

    def save_config(self):
        """Saves current state to config file."""
        try:
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
            logger.info("Configuration saved successfully.")
            return True
        except Exception as e:
            logger.error(f"Failed to save config: {e}")
            return False

    def get_pulse(self):
        """Returns active, verified pulsectl connection or reconnects."""
        with self.lock:
            if self.pulse is not None:
                try:
                    if self.pulse.connected:
                        return self.pulse
                    self.pulse.close()
                except Exception:
                    pass
                self.pulse = None

            try:
                self.pulse = pulsectl.Pulse("auralis-engine")
                return self.pulse
            except Exception as e:
                logger.warning(f"pulsectl connection failed: {e}")
                self.pulse = None
                return None

    def close(self):
        """Stops threads and cleans up."""
        self.running = False
        try:
            self.tcp_streamer.stop()
        except Exception:
            pass
        if self.meter_thread and self.meter_thread.is_alive():
            self.meter_thread.join(timeout=1.0)
        with self.lock:
            if self.pulse:
                try:
                    self.pulse.close()
                except Exception:
                    pass
                self.pulse = None

    def get_hardware_devices(self) -> Dict[str, Any]:
        """Returns detected physical sinks (outputs) and sources (inputs) with rich audio specs."""
        with self.lock:
            p = self.get_pulse()
            if not p:
                return self.cached_hardware

            try:
                sinks = []
                sources = []

                card_map = {}
                try:
                    for c in p.card_list():
                        is_bluez = ("bluez" in c.name.lower()) or any("a2dp" in prof.name for prof in c.profile_list)
                        profs = []
                        for prof in c.profile_list:
                            if prof.name == "off":
                                continue
                            profs.append({
                                "name": prof.name,
                                "desc": prof.description or prof.name,
                                "available": prof.available
                            })
                        card_map[c.index] = {
                            "name": c.name,
                            "is_bluetooth": is_bluez,
                            "active_profile": c.profile_active.name if c.profile_active else "",
                            "profiles": profs
                        }
                except Exception as e:
                    logger.debug(f"Error querying cards: {e}")

                for s in p.sink_list():
                    if s.name.startswith("VM_"):
                        continue
                    card_info = card_map.get(s.card, {})
                    is_bt = card_info.get("is_bluetooth", False) or (s.proplist.get("device.bus") == "bluetooth") or ("bluez" in s.name.lower())
                    
                    bt_codecs = []
                    if is_bt:
                        for prof in card_info.get("profiles", []):
                            pname = prof["name"].lower()
                            if "a2dp" in pname or "headset" in pname or "hsp" in pname or "hfp" in pname:
                                bt_codecs.append(prof)

                    res_bits = s.proplist.get("alsa.resolution_bits")
                    format_label = f"{res_bits}-bit" if res_bits else "32-bit float"

                    sinks.append({
                        "name": s.name,
                        "desc": s.description or s.name,
                        "index": s.index,
                        "volume": round(s.volume.value_flat, 2),
                        "mute": bool(s.mute),
                        "sample_rate": s.sample_spec.rate,
                        "channels": s.sample_spec.channels,
                        "format": format_label,
                        "bus": "bluetooth" if is_bt else (s.proplist.get("device.bus") or "audio"),
                        "is_bluetooth": is_bt,
                        "card_index": s.card,
                        "card_name": card_info.get("name", ""),
                        "active_profile": card_info.get("active_profile", ""),
                        "bluetooth_codecs": bt_codecs,
                        "supported_rates": get_alsa_supported_rates(s.proplist.get("alsa.card"))
                    })

                for src in p.source_list():
                    if "VM_" in src.name or src.name.endswith(".monitor"):
                        continue
                    card_info = card_map.get(src.card, {})
                    is_bt = card_info.get("is_bluetooth", False) or (src.proplist.get("device.bus") == "bluetooth") or ("bluez" in src.name.lower())
                    res_bits = src.proplist.get("alsa.resolution_bits")
                    format_label = f"{res_bits}-bit" if res_bits else "32-bit float"

                    sources.append({
                        "name": src.name,
                        "desc": src.description or src.name,
                        "index": src.index,
                        "volume": round(src.volume.value_flat, 2),
                        "mute": bool(src.mute),
                        "sample_rate": src.sample_spec.rate,
                        "channels": src.sample_spec.channels,
                        "format": format_label,
                        "bus": "bluetooth" if is_bt else (src.proplist.get("device.bus") or "audio"),
                        "is_bluetooth": is_bt,
                        "card_index": src.card,
                        "card_name": card_info.get("name", ""),
                        "supported_rates": get_alsa_supported_rates(src.proplist.get("alsa.card"))
                    })

                self.cached_hardware = {"sinks": sinks, "sources": sources}
                return self.cached_hardware
            except Exception as e:
                logger.warning(f"Error querying hardware devices: {e}")
                self.pulse = None
                return self.cached_hardware

    def refresh_hardware_devices(self) -> Dict[str, Any]:
        """Refreshes hardware sinks and sources without altering routes or virtual topology."""
        return self.get_hardware_devices()

    def _cleanup_route_modules_only(self):
        """Unloads Auralis route loopbacks and disconnects direct PipeWire links, leaving virtual sinks intact."""
        for rk, pairs in list(self.route_links.items()):
            for src_p, dst_p in pairs:
                try:
                    subprocess.run(["pw-link", "-d", src_p, dst_p], capture_output=True)
                except Exception:
                    pass
        self.route_links.clear()

        for rk, mid in list(self.route_modules.items()):
            try:
                subprocess.run(["pactl", "unload-module", str(mid)], capture_output=True)
            except Exception:
                pass
        self.route_modules.clear()

        try:
            res = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.strip().split("\n"):
                    if not line:
                        continue
                    parts = line.split("\t")
                    mod_id = parts[0]
                    mod_type = parts[1] if len(parts) > 1 else ""
                    mod_args = parts[2] if len(parts) > 2 else ""
                    if mod_type == "module-loopback" and ("VM_Route_" in mod_args or "Auralis" in mod_args):
                        subprocess.run(["pactl", "unload-module", mod_id], capture_output=True)
        except Exception as e:
            logger.warning(f"Error cleaning route modules: {e}")

        # Also clean any lingering direct pw-links between VM_ nodes and sinks/sources
        self._unlink_all_vm_pw_links()

    def _unlink_all_vm_pw_links(self):
        """Disconnects ONLY Auralis routing pw-links (VM_ monitors/hardware inputs -> output sinks/VM_Broadcast/VM_Network).
        Never disconnects monitoring clients (auralis-meters, parec, OBS, Discord) or input.VM_Mic_Out."""
        try:
            res_links = subprocess.run(["pw-link", "-l"], capture_output=True, text=True)
            if res_links.returncode == 0:
                cur_out = None
                for line in res_links.stdout.splitlines():
                    sline = line.strip()
                    if not sline:
                        continue
                    if not sline.startswith("|"):
                        cur_out = sline
                    elif sline.startswith("|->"):
                        target = sline[3:].strip()
                        if not cur_out or not target:
                            continue
                        # Never touch remap-source internal link or monitoring/recording clients
                        if target.startswith("input.VM_Mic_Out:") or ":playback_" not in target:
                            continue
                        is_hw_sink_dst = target.startswith(("alsa_output.", "bluez_output."))
                        is_vm_bus_dst = target.startswith(("VM_Broadcast:", "VM_Network:"))
                        is_vm_strip_src = cur_out.startswith("VM_") and ":monitor_" in cur_out
                        is_hw_input_src = cur_out.startswith(("alsa_input.", "bluez_input.")) and ":capture_" in cur_out

                        if (is_vm_strip_src and (is_hw_sink_dst or is_vm_bus_dst)) or (is_hw_input_src and (is_hw_sink_dst or is_vm_bus_dst)):
                            subprocess.run(["pw-link", "-d", cur_out, target], capture_output=True)
        except Exception as e:
            logger.debug(f"Error unlinking pw-links: {e}")

    def _apply_pipewire_clock_settings(self):
        """Applies PipeWire master clock rate, quantum, min-quantum, and force-quantum for low latency."""
        gq = self.state.get("global_quality", {})
        s_rate = int(gq.get("sample_rate", 48000))
        quantum = int(gq.get("quantum", 256))
        min_q = int(gq.get("min_quantum", min(128, quantum)))
        if min_q > quantum:
            min_q = quantum
        max_q = max(quantum, 512)
        # Only force-quantum in extreme/esports mode (<= 128); at 256 keep force=0 so USB headsets avoid follower resyncs
        force_q = quantum if quantum <= 128 else 0

        try:
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.rate", str(s_rate)], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.allowed-rates", "[ 44100 48000 96000 192000 ]"], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.min-quantum", str(min_q)], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.quantum", str(quantum)], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.max-quantum", str(max_q)], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", str(force_q)], capture_output=True)
            logger.info(
                f"Applied PipeWire clock: rate={s_rate}Hz, quantum={quantum} "
                f"({round(quantum * 1000.0 / s_rate, 2)}ms), min={min_q}, force={force_q}"
            )
        except Exception as e:
            logger.warning(f"Error applying PipeWire clock settings: {e}")

    def _reset_pipewire_clock_defaults(self):
        """Restores PipeWire clock metadata to safe stock defaults on shutdown/factory reset."""
        try:
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.quantum", "1024"], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.min-quantum", "32"], capture_output=True)
            subprocess.run(["pw-metadata", "-n", "settings", "0", "clock.max-quantum", "2048"], capture_output=True)
        except Exception:
            pass

    def _ensure_virtual_devices_exist(self):
        """Ensures all Auralis virtual sinks and remap sources are loaded without recreating existing ones."""
        existing_sinks = set()
        existing_sources = set()
        try:
            res_sinks = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True)
            if res_sinks.returncode == 0:
                for line in res_sinks.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) > 1:
                        existing_sinks.add(parts[1])
            res_sources = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True)
            if res_sources.returncode == 0:
                for line in res_sources.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) > 1:
                        existing_sources.add(parts[1])
        except Exception as e:
            logger.warning(f"Error querying existing sinks/sources: {e}")

        # 1. Create Virtual Input Sinks if missing
        for strip in VIRTUAL_STRIPS:
            if strip['name'] not in existing_sinks:
                escaped_desc = strip['desc'].replace(' ', r'\ ')
                prop = 'device.description="' + escaped_desc + '"'
                cmd = [
                    "pactl", "load-module", "module-null-sink",
                    f"sink_name={strip['name']}",
                    f"sink_properties={prop}"
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode == 0:
                    mid = res.stdout.strip()
                    if mid not in self.loaded_modules:
                        self.loaded_modules.append(mid)
                    logger.info(f"Loaded virtual sink {strip['name']} (Module {mid})")

        # 2. Create Broadcast Sink (Bus B1) if missing
        if BROADCAST_SINK['name'] not in existing_sinks:
            escaped_bdesc = BROADCAST_SINK['desc'].replace(' ', r'\ ')
            bprop = 'device.description="' + escaped_bdesc + '"'
            cmd = [
                "pactl", "load-module", "module-null-sink",
                f"sink_name={BROADCAST_SINK['name']}",
                f"sink_properties={bprop}"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                mid = res.stdout.strip()
                if mid not in self.loaded_modules:
                    self.loaded_modules.append(mid)
                logger.info(f"Loaded broadcast sink {BROADCAST_SINK['name']} (Module {mid})")

        # 3. Create Virtual Microphone if missing
        if BROADCAST_SOURCE['name'] not in existing_sources:
            escaped_sdesc = BROADCAST_SOURCE['desc'].replace(' ', r'\ ')
            sprop = 'device.description="' + escaped_sdesc + '"'
            cmd = [
                "pactl", "load-module", "module-remap-source",
                f"master={BROADCAST_SINK['name']}.monitor",
                f"source_name={BROADCAST_SOURCE['name']}",
                f"source_properties={sprop}"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                mid = res.stdout.strip()
                if mid not in self.loaded_modules:
                    self.loaded_modules.append(mid)
                logger.info(f"Loaded virtual microphone {BROADCAST_SOURCE['name']} (Module {mid})")

        # 4. Create Network Stream Sink (Bus NET - Simple Protocol Player) if missing
        if NETWORK_SINK['name'] not in existing_sinks:
            escaped_ndesc = NETWORK_SINK['desc'].replace(' ', r'\ ')
            nprop = 'device.description="' + escaped_ndesc + '"'
            cmd = [
                "pactl", "load-module", "module-null-sink",
                f"sink_name={NETWORK_SINK['name']}",
                f"sink_properties={nprop}"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                mid = res.stdout.strip()
                if mid not in self.loaded_modules:
                    self.loaded_modules.append(mid)
                logger.info(f"Loaded network stream sink {NETWORK_SINK['name']} (Module {mid})")

    def _wait_for_virtual_ports(self, timeout: float = 2.5):
        """Waits until PipeWire registers monitor & playback ports for all virtual Auralis nodes.
        Fixes the startup race where pactl load-module returns before PipeWire exposes node ports."""
        expected_out_nodes = [s["name"] for s in VIRTUAL_STRIPS] + [BROADCAST_SINK["name"], NETWORK_SINK["name"]]
        expected_in_nodes = [BROADCAST_SINK["name"], NETWORK_SINK["name"]]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            out_map = self._list_pw_ports("out")
            in_map = self._list_pw_ports("in")
            out_ready = all(
                any(":monitor_" in p for p in out_map.get(node, []))
                for node in expected_out_nodes
            )
            in_ready = all(
                any(":playback_" in p for p in in_map.get(node, []))
                for node in expected_in_nodes
            )
            if out_ready and in_ready:
                return True
            time.sleep(0.06)
        logger.warning("Timed out waiting for all virtual PipeWire ports; proceeding with available ports.")
        return False

    def _sync_initial_audio_states(self):
        """Explicitly syncs saved mute and volume states onto virtual sinks, inputs, and master outputs.
        Prevents WirePlumber's cached mute/volume database from silently muting audio on startup."""
        # 1. Virtual strips (VM_System, VM_Game, VM_Voice, VM_Music, VM_Aux)
        for strip in self.state.get("virtual_strips", {}).values():
            sink = strip.get("sink_name")
            if sink:
                vol = max(0.0, min(1.5, float(strip.get("volume", 1.0))))
                mute = "1" if strip.get("mute", False) else "0"
                subprocess.run(["pactl", "set-sink-mute", sink, mute], capture_output=True)
                subprocess.run(["pactl", "set-sink-volume", sink, f"{int(vol * 100)}%"], capture_output=True)

        # 2. Master Outputs (A1-A4, B1/VM_Broadcast, NET/VM_Network)
        for b_id, out in self.state.get("outputs", {}).items():
            dev = out.get("device")
            if dev:
                vol = max(0.0, min(1.5, float(out.get("volume", 1.0))))
                mute = "1" if out.get("mute", False) else "0"
                subprocess.run(["pactl", "set-sink-mute", dev, mute], capture_output=True)
                subprocess.run(["pactl", "set-sink-volume", dev, f"{int(vol * 100)}%"], capture_output=True)

        # Ensure Virtual Microphone source (VM_Mic_Out) is unmuted if B1 is not muted
        b1_mute = "1" if self.state.get("outputs", {}).get("B1", {}).get("mute", False) else "0"
        subprocess.run(["pactl", "set-source-mute", BROADCAST_SOURCE["name"], b1_mute], capture_output=True)

        # 3. Hardware Inputs (mic1..mic4)
        for inp in self.state.get("inputs", {}).values():
            dev = inp.get("device")
            if dev:
                vol = max(0.0, min(1.5, float(inp.get("volume", 1.0))))
                mute = "1" if inp.get("mute", False) else "0"
                subprocess.run(["pactl", "set-source-mute", dev, mute], capture_output=True)
                subprocess.run(["pactl", "set-source-volume", dev, f"{int(vol * 100)}%"], capture_output=True)

    def _verify_and_repair_routes(self):
        """Verifies all active direct pw-links actually exist in PipeWire and repairs any missing links."""
        with self.lock:
            if self.state.get("global_quality", {}).get("routing_mode", "direct") != "direct":
                return
            try:
                res = subprocess.run(["pw-link", "-l"], capture_output=True, text=True, timeout=2.0)
                if res.returncode != 0:
                    return
                active_pairs = set()
                cur_out = None
                for line in res.stdout.splitlines():
                    sline = line.strip()
                    if not sline:
                        continue
                    if not sline.startswith("|"):
                        cur_out = sline
                    elif sline.startswith("|->") and cur_out:
                        active_pairs.add((cur_out, sline[3:].strip()))

                repaired = 0
                for strip_type, group_key in (("input", "inputs"), ("virtual", "virtual_strips")):
                    for strip_id, strip in self.state.get(group_key, {}).items():
                        if strip.get("mute", False):
                            continue
                        for bus_id, enabled in strip.get("routes", {}).items():
                            if not enabled:
                                continue
                            if bus_id == "NET" and not self.state.get("network_stream", {}).get("enabled", False):
                                continue
                            rk = (strip_id, bus_id)
                            expected_links = self.route_links.get(rk, [])
                            has_loopback = rk in self.route_modules
                            if has_loopback:
                                continue
                            if not expected_links or any(pair not in active_pairs for pair in expected_links):
                                self._apply_single_route(strip_type, strip_id, bus_id, True)
                                repaired += 1
                if repaired:
                    logger.info(f"Auto-repaired {repaired} PipeWire route(s) after startup stabilization.")
            except Exception as e:
                logger.debug(f"Route verification error: {e}")

    def setup_virtual_topology(self, force_clean: bool = False):
        """Creates virtual sinks and remap sources for Auralis."""
        with self.lock:
            # Unload offline combined sink if previously loaded
            try:
                res = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        if "module-combine-sink" in line and "VM_Multi_Output" in line:
                            mid = line.split("\t")[0]
                            subprocess.run(["pactl", "unload-module", mid], capture_output=True)
            except Exception:
                pass
            # Apply configured PipeWire clock & low-latency quantum settings
            self._apply_pipewire_clock_settings()
            logger.info("Initializing virtual audio sinks and sources...")
            if force_clean:
                self.cleanup_leftover_modules()
            else:
                self._cleanup_route_modules_only()

            self._ensure_virtual_devices_exist()
            self._wait_for_virtual_ports(timeout=2.5)
            self._auto_assign_devices()
            self._sync_initial_audio_states()
            self.apply_all_routes()
            self.auto_route_apps(force_all=True)

            if self.state.get("network_stream", {}).get("auto_start", False):
                logger.info("Auto-starting LAN Simple Protocol TCP audio stream...")
                self.start_network_stream()

        # Schedule a single post-startup route verification in case USB hardware wakes up slightly late
        def _delayed_verify():
            time.sleep(0.9)
            if self.running:
                self._verify_and_repair_routes()
                with self.lock:
                    self._sync_initial_audio_states()
                self.auto_route_apps()

        threading.Thread(target=_delayed_verify, name="vm-startup-verify", daemon=True).start()

    def soft_restart_audio(self) -> Dict[str, Any]:
        """Softly restarts audio routing without destroying virtual sinks or dropping app streams.
        Eliminates pops, clicks, and micro-delays in headphones and microphone."""
        logger.info("Performing soft audio restart (zero-pop routing refresh)...")
        with self.lock:
            was_net_enabled = bool(self.state.get("network_stream", {}).get("enabled", False))
            self._cleanup_route_modules_only()
            self._ensure_virtual_devices_exist()
            self._wait_for_virtual_ports(timeout=1.5)
            self.get_hardware_devices()
            self._sync_initial_audio_states()
            self.apply_all_routes()
            self.auto_route_apps()
            if was_net_enabled:
                self.start_network_stream()
            logger.info("Soft audio restart completed successfully with no pops.")
            return self.get_full_state()

    def _auto_assign_devices(self):
        """Auto assigns hardware inputs and outputs intelligently."""
        hw = self.get_hardware_devices()
        sinks = hw.get("sinks", [])
        sources = hw.get("sources", [])

        # Assign Outputs A1, A2, A3, A4
        # A1: Fone Wireless 1 (Jieli ou USB)
        if not self.state["outputs"]["A1"]["device"] and sinks:
            preferred = next((s["name"] for s in sinks if "jieli" in s["name"].lower() or "usb" in s["name"].lower()), sinks[0]["name"])
            self.state["outputs"]["A1"]["device"] = preferred

        # A2: Fone Wireless 2 (Fuxi-H3)
        if not self.state["outputs"]["A2"]["device"] and len(sinks) > 1:
            second = next((s["name"] for s in sinks if "fuxi" in s["name"].lower() and s["name"] != self.state["outputs"]["A1"]["device"]), "")
            if not second:
                second = next((s["name"] for s in sinks if s["name"] != self.state["outputs"]["A1"]["device"]), "")
            self.state["outputs"]["A2"]["device"] = second

        # A3: Saída P2 Analógica da placa mãe
        if not self.state["outputs"]["A3"]["device"] and len(sinks) > 2:
            third = next((s["name"] for s in sinks if "analog" in s["name"].lower() and s["name"] not in [self.state["outputs"]["A1"]["device"], self.state["outputs"]["A2"]["device"]]), "")
            self.state["outputs"]["A3"]["device"] = third

        # A4: Fone Bluetooth ou HDMI
        if not self.state["outputs"]["A4"]["device"] and len(sinks) > 3:
            fourth = next((s["name"] for s in sinks if ("bluez" in s["name"].lower() or "bluetooth" in s["name"].lower() or "hdmi" in s["name"].lower()) and s["name"] not in [self.state["outputs"]["A1"]["device"], self.state["outputs"]["A2"]["device"], self.state["outputs"]["A3"]["device"]]), "")
            self.state["outputs"]["A4"]["device"] = fourth

        # Assign Inputs:
        # Mic 1: Blue Snowball
        if not self.state["inputs"]["mic1"]["device"] and sources:
            preferred_mic = next((src["name"] for src in sources if "snowball" in src["name"].lower() or "blue" in src["name"].lower()), sources[0]["name"])
            self.state["inputs"]["mic1"]["device"] = preferred_mic

        # Mic 2: Jieli Wireless Mic
        if not self.state["inputs"]["mic2"]["device"] and len(sources) > 1:
            m2 = next((src["name"] for src in sources if "jieli" in src["name"].lower() and src["name"] != self.state["inputs"]["mic1"]["device"]), "")
            self.state["inputs"]["mic2"]["device"] = m2

        # Mic 3: Fuxi-H3 Wireless Mic
        if not self.state["inputs"]["mic3"]["device"] and len(sources) > 2:
            m3 = next((src["name"] for src in sources if "fuxi" in src["name"].lower() and src["name"] not in [self.state["inputs"]["mic1"]["device"], self.state["inputs"]["mic2"]["device"]]), "")
            self.state["inputs"]["mic3"]["device"] = m3

        # Mic 4: Entrada Analógica da Placa Mãe (Line In / Áudio do Sistema)
        if not self.state["inputs"]["mic4"]["device"] and len(sources) > 3:
            m4 = next((src["name"] for src in sources if "analog" in src["name"].lower() and src["name"] not in [self.state["inputs"]["mic1"]["device"], self.state["inputs"]["mic2"]["device"], self.state["inputs"]["mic3"]["device"]]), "")
            self.state["inputs"]["mic4"]["device"] = m4

    def cleanup_leftover_modules(self):
        """Unloads any active modules belonging to Auralis."""
        self._unload_network_stream_module()
        res = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
        if res.returncode == 0:
            mods = []
            for line in res.stdout.strip().split("\n"):
                if not line:
                    continue
                parts = line.split("\t")
                mod_id = parts[0]
                if any(x in line for x in ["VM_", "Auralis"]):
                    mods.append(mod_id)
            for mod_id in reversed(mods):
                subprocess.run(["pactl", "unload-module", mod_id], capture_output=True)

        # Unlink any lingering raw pw-links between VM_ and hardware devices
        try:
            res_links = subprocess.run(["pw-link", "-l"], capture_output=True, text=True)
            if res_links.returncode == 0:
                cur_out = None
                for line in res_links.stdout.splitlines():
                    line = line.strip()
                    if not line.startswith("|"):
                        cur_out = line
                    elif line.startswith("|->") or line.startswith("|<-"):
                        target = line[4:].strip()
                        if cur_out:
                            if ("VM_" in cur_out and "alsa_" in target) or ("alsa_" in cur_out and "VM_" in target):
                                subprocess.run(["pw-link", "-d", cur_out, target], capture_output=True)
                                subprocess.run(["pw-link", "-d", target, cur_out], capture_output=True)
        except Exception:
            pass
        self.route_modules.clear()

    def teardown_virtual_topology(self):
        """Cleans up loaded virtual modules on exit."""
        logger.info("Cleaning up virtual audio topology...")
        self._unload_network_stream_module()
        self._cleanup_route_modules_only()
        for mid in reversed(self.loaded_modules):
            subprocess.run(["pactl", "unload-module", mid], capture_output=True)
        self.loaded_modules.clear()
        self._reset_pipewire_clock_defaults()

    def _match_active_sink_name(self, configured_device: Optional[str], online_sinks: Any) -> Optional[str]:
        if not configured_device:
            return None
        if configured_device in online_sinks:
            return configured_device
        # Check if sibling profile of the same physical card exists (e.g. analog-stereo vs iec958-stereo)
        prefix = configured_device.rsplit(".", 1)[0]
        for s_name in online_sinks:
            if s_name.startswith(prefix):
                return s_name
        return None

    def _match_active_source_name(self, configured_device: Optional[str], online_sources: Any) -> Optional[str]:
        if not configured_device:
            return None
        if configured_device in online_sources:
            return configured_device
        prefix = configured_device.rsplit(".", 1)[0]
        for s_name in online_sources:
            if s_name.startswith(prefix):
                return s_name
        return None

    def _move_all_sink_inputs_to(self, target_sink_name: str):
        with self.lock:
            try:
                p = self.get_pulse()
                if not p:
                    return
                target = None
                for s in p.sink_list():
                    if s.name == target_sink_name:
                        target = s
                        break
                if target:
                    for si in p.sink_input_list():
                        try:
                            p.sink_input_move(si.index, target.index)
                        except Exception:
                            pass
            except Exception as e:
                logger.debug(f"Error moving sink inputs: {e}")

    def factory_reset_and_exit(self):
        """
        Removes all Auralis virtual configurations and devices,
        restores physical hardware devices as system defaults,
        moves all playing/recording streams to physical hardware,
        resets saved config files, and closes the application.
        """
        logger.info("Performing full factory reset and shutdown...")

        # 1. Discover physical hardware devices
        hw = self.get_hardware_devices()
        real_sinks = [s for s in hw.get("sinks", []) if not s["name"].startswith("VM_")]
        real_sources = [src for src in hw.get("sources", []) if not src["name"].startswith("VM_") and not src["name"].endswith(".monitor")]

        # Determine best physical sink
        target_sink = None
        for b_id in ["A1", "A2", "A3", "A4"]:
            dev = self.state.get("outputs", {}).get(b_id, {}).get("device")
            if dev and not dev.startswith("VM_"):
                for s in real_sinks:
                    if s["name"] == dev or s["name"].startswith(dev.rsplit(".", 1)[0]):
                        target_sink = s["name"]
                        break
            if target_sink:
                break
        if not target_sink and real_sinks:
            target_sink = real_sinks[0]["name"]

        # Determine best physical source
        target_source = None
        dev_src = self.state.get("inputs", {}).get("mic1", {}).get("device")
        if dev_src and not dev_src.startswith("VM_"):
            for src in real_sources:
                if src["name"] == dev_src or src["name"].startswith(dev_src.rsplit(".", 1)[0]):
                    target_source = src["name"]
                    break
        if not target_source and real_sources:
            target_source = real_sources[0]["name"]

        # 2. Set default sink and source to real hardware
        if target_sink:
            logger.info(f"Restoring system default sink to physical hardware: {target_sink}")
            subprocess.run(["pactl", "set-default-sink", target_sink], capture_output=True)
            self._move_all_sink_inputs_to(target_sink)
            try:
                res_inputs = subprocess.run(["pactl", "list", "short", "sink-inputs"], capture_output=True, text=True)
                for line in res_inputs.stdout.splitlines():
                    if line.strip():
                        si_id = line.split()[0]
                        subprocess.run(["pactl", "move-sink-input", si_id, target_sink], capture_output=True)
            except Exception:
                pass

        if target_source:
            logger.info(f"Restoring system default source to physical hardware: {target_source}")
            subprocess.run(["pactl", "set-default-source", target_source], capture_output=True)
            try:
                res_outputs = subprocess.run(["pactl", "list", "short", "source-outputs"], capture_output=True, text=True)
                for line in res_outputs.stdout.splitlines():
                    if line.strip():
                        so_id = line.split()[0]
                        subprocess.run(["pactl", "move-source-output", so_id, target_source], capture_output=True)
            except Exception:
                pass

        # 3. Teardown all Auralis virtual topology & leftover modules
        try:
            self.teardown_virtual_topology()
        except Exception as e:
            logger.warning(f"Error in teardown_virtual_topology: {e}")

        try:
            self.cleanup_leftover_modules()
        except Exception as e:
            logger.warning(f"Error in cleanup_leftover_modules: {e}")

        # Extra safety: ensure all null-sinks and loopbacks with VM_ are unloaded
        res_mods = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
        if res_mods.returncode == 0:
            for line in res_mods.stdout.splitlines():
                if "VM_" in line or "Auralis" in line:
                    m_id = line.split()[0]
                    subprocess.run(["pactl", "unload-module", m_id], capture_output=True)

        self._reset_pipewire_clock_defaults()

        # 4. Remove / reset saved config files
        for p in [self.config_path, LOCAL_CONFIG_FILE, CONFIG_FILE]:
            try:
                if p and os.path.exists(p):
                    os.remove(p)
                    logger.info(f"Removed configuration file: {p}")
            except Exception as e:
                logger.warning(f"Error removing config file {p}: {e}")

        # 5. Close engine and terminate process
        try:
            self.close()
        except Exception:
            pass

        logger.info("Factory reset complete. Exiting process.")
        os._exit(0)

    def setup_offline_fallback(self):
        """
        Ensures the user NEVER loses audio when Auralis is closed!
        Creates a persistent combined sink for all active headphones,
        or sets the primary online headphone as the system default sink.
        """
        logger.info("Setting up persistent offline audio fallback...")
        hw = self.get_hardware_devices()
        online_sinks = {s["name"] for s in hw.get("sinks", [])}

        target_sinks = []
        for b_id in ["A1", "A2", "A3", "A4"]:
            dev = self.state.get("outputs", {}).get(b_id, {}).get("device")
            matched = self._match_active_sink_name(dev, online_sinks)
            if matched and matched not in target_sinks and not matched.startswith("VM_"):
                target_sinks.append(matched)

        if len(target_sinks) >= 2:
            slaves_str = ",".join(target_sinks)
            cmd = [
                "pactl", "load-module", "module-combine-sink",
                "sink_name=VM_Multi_Output",
                "sink_properties=device.description='Fones_Combinados_Multi_Output'",
                f"slaves={slaves_str}"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                subprocess.run(["pactl", "set-default-sink", "VM_Multi_Output"], capture_output=True)
                self._move_all_sink_inputs_to("VM_Multi_Output")
                logger.info(f"Persistent offline combined sink created with: {slaves_str}")
                return
        elif len(target_sinks) == 1:
            subprocess.run(["pactl", "set-default-sink", target_sinks[0]], capture_output=True)
            self._move_all_sink_inputs_to(target_sinks[0])
            logger.info(f"Persistent offline fallback set to single sink: {target_sinks[0]}")
        else:
            for s in hw.get("sinks", []):
                if not s["name"].startswith("VM_"):
                    subprocess.run(["pactl", "set-default-sink", s["name"]], capture_output=True)
                    self._move_all_sink_inputs_to(s["name"])
                    break

    # -------------------------------------------------------------
    # ROUTING MATRIX ENGINE (PIPEWIRE ZERO-LATENCY DIRECT LINKS + LOOPBACK)
    # -------------------------------------------------------------

    def _get_bus_sink(self, bus_id: str) -> Optional[str]:
        if bus_id in ["A1", "A2", "A3", "A4"]:
            return self.state["outputs"][bus_id].get("device")
        elif bus_id == "B1":
            return "VM_Broadcast"
        elif bus_id == "NET":
            return "VM_Network"
        return None

    def _list_pw_ports(self, direction: str) -> Dict[str, List[str]]:
        """Lists PipeWire ports grouped by node name ('out' for -o, 'in' for -i)."""
        flag = "-o" if direction == "out" else "-i"
        ports_by_node: Dict[str, List[str]] = {}
        try:
            res = subprocess.run(["pw-link", flag], capture_output=True, text=True, timeout=2.0)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    p = line.strip()
                    if ":" in p:
                        node = p.split(":", 1)[0]
                        ports_by_node.setdefault(node, []).append(p)
        except Exception as e:
            logger.debug(f"Error listing pw-link {flag}: {e}")
        return ports_by_node

    def _pair_pw_ports(self, src_ports: List[str], dst_ports: List[str]) -> List[Tuple[str, str]]:
        """Pairs source and destination PipeWire audio ports (including mono -> stereo centering)."""
        if not src_ports or not dst_ports:
            return []

        # Mono source -> connect to all stereo destination channels (FL + FR)
        if len(src_ports) == 1:
            return [(src_ports[0], d) for d in dst_ports[:2]]

        pairs: List[Tuple[str, str]] = []
        src_fl = next((p for p in src_ports if p.endswith("_FL")), None)
        src_fr = next((p for p in src_ports if p.endswith("_FR")), None)
        dst_fl = next((p for p in dst_ports if p.endswith("_FL")), None)
        dst_fr = next((p for p in dst_ports if p.endswith("_FR")), None)

        if src_fl and dst_fl:
            pairs.append((src_fl, dst_fl))
        if src_fr and dst_fr:
            pairs.append((src_fr, dst_fr))

        if pairs:
            return pairs

        # Positional fallback (e.g., AUX0/AUX1 or capture_1/capture_2)
        for s_p, d_p in zip(src_ports[:2], dst_ports[:2]):
            pairs.append((s_p, d_p))
        return pairs

    def _try_apply_direct_pw_link(self, route_key: Tuple[str, str], strip_type: str, source_node: str, dst_node: str) -> bool:
        """Creates zero-latency native PipeWire graph links between source_node and dst_node."""
        out_ports_map = self._list_pw_ports("out")
        in_ports_map = self._list_pw_ports("in")

        raw_src = out_ports_map.get(source_node, [])
        if strip_type == "virtual":
            src_ports = [p for p in raw_src if ":monitor_" in p] or raw_src
        else:
            src_ports = [p for p in raw_src if ":capture_" in p] or raw_src

        raw_dst = in_ports_map.get(dst_node, [])
        dst_ports = [p for p in raw_dst if ":playback_" in p] or raw_dst

        pairs = self._pair_pw_ports(src_ports, dst_ports)
        if not pairs:
            return False

        created: List[Tuple[str, str]] = []
        for s_p, d_p in pairs:
            res = subprocess.run(["pw-link", s_p, d_p], capture_output=True, text=True)
            # rc == 0 (created) or 'File exists' (already linked)
            if res.returncode == 0 or "File exists" in (res.stderr or ""):
                created.append((s_p, d_p))
            else:
                logger.debug(f"pw-link failed ({s_p} -> {d_p}): {res.stderr.strip()}")

        if created:
            self.route_links[route_key] = created
            return True
        return False

    def _apply_single_route(self, strip_type: str, strip_id: str, bus_id: str, enabled: bool):
        route_key = (strip_id, bus_id)

        # Clean previous direct links
        old_links = self.route_links.pop(route_key, None)
        if old_links:
            for src_p, dst_p in old_links:
                subprocess.run(["pw-link", "-d", src_p, dst_p], capture_output=True)

        # Clean previous loopback module
        old_mid = self.route_modules.pop(route_key, None)
        if old_mid:
            subprocess.run(["pactl", "unload-module", str(old_mid)], capture_output=True)

        if strip_type == "input":
            strip = self.state["inputs"].get(strip_id)
            source = strip.get("device") if strip else None
            pw_source_node = source
        else:
            strip = self.state["virtual_strips"].get(strip_id)
            sink_name = strip.get("sink_name") if strip else None
            source = f"{sink_name}.monitor" if sink_name else None
            pw_source_node = sink_name

        dst_sink = self._get_bus_sink(bus_id)

        if not enabled or not strip or strip.get("mute", False) or not source or not dst_sink:
            return

        # Lazy NET routing: don't consume audio graph resources while LAN streaming is disabled
        if bus_id == "NET" and not self.state.get("network_stream", {}).get("enabled", False):
            return

        # ------------------------------------------------------------------
        # CRITICAL SAFETY CHECKS: Anti-Feedback & Disconnected Device Guard
        # ------------------------------------------------------------------
        # 1. Never allow routing into virtual input sinks (VM_System, VM_Game, etc.)
        if dst_sink.startswith("VM_") and dst_sink not in ("VM_Broadcast", "VM_Network"):
            logger.error(f"Anti-Feedback Guard: Cannot route to virtual mixer input '{dst_sink}'. Aborting.")
            return

        # 2. Check if dst_sink is actually online (auto-resolving sibling profiles if needed)
        p = self.get_pulse()
        if p:
            try:
                online_sinks = {s.name for s in p.sink_list()}
                matched_sink = self._match_active_sink_name(dst_sink, online_sinks)
                if not matched_sink:
                    logger.info(f"Bus '{bus_id}' destination '{dst_sink}' is offline/disconnected. Route paused.")
                    return
                dst_sink = matched_sink

                # 3. If strip is input, verify source is online too
                if strip_type == "input":
                    online_sources = {src.name for src in p.source_list()}
                    matched_source = self._match_active_source_name(source, online_sources)
                    if not matched_source:
                        logger.info(f"Input '{strip_id}' source '{source}' is offline/disconnected. Route paused.")
                        return
                    source = matched_source
                    pw_source_node = matched_source
            except Exception as e:
                logger.debug(f"Error checking device online status: {e}")

        glob_q = self.state.get("global_quality", {})
        routing_mode = glob_q.get("routing_mode", "direct")

        # ------------------------------------------------------------------
        # MODE 1: ZERO-LATENCY NATIVE PIPEWIRE DIRECT LINKS (pw-link)
        # ------------------------------------------------------------------
        if routing_mode == "direct" and pw_source_node:
            if self._try_apply_direct_pw_link(route_key, strip_type, pw_source_node, dst_sink):
                vol = strip.get("volume", 1.0)
                if strip_type == "virtual":
                    subprocess.run(["pactl", "set-sink-volume", pw_source_node, f"{int(vol * 100)}%"], capture_output=True)
                else:
                    subprocess.run(["pactl", "set-source-volume", pw_source_node, f"{int(vol * 100)}%"], capture_output=True)
                return
            logger.debug(f"Direct pw-link unavailable for {strip_id} -> {bus_id}, falling back to module-loopback")

        # ------------------------------------------------------------------
        # MODE 2: PULSEAUDIO LOOPBACK FALLBACK
        # ------------------------------------------------------------------
        bus_q = self.state["outputs"].get(bus_id, {}).get("quality", {})
        strip_q = strip.get("quality", {}) if strip else {}

        latency_msec = bus_q.get("latency_msec") or strip_q.get("latency_msec") or glob_q.get("latency_msec", 20)
        resample_quality = bus_q.get("resample_quality") or strip_q.get("resample_quality") or glob_q.get("resample_quality", 4)

        cmd = [
            "pactl", "load-module", "module-loopback",
            f"source={source}",
            f"sink={dst_sink}",
            f"latency_msec={latency_msec}",
            "adjust_time=1",
            f"sink_input_properties=media.name='VM_Route_{strip_id}_{bus_id}' application.name='Auralis' resample.quality={resample_quality}",
            f"source_output_properties=media.name='VM_Route_{strip_id}_{bus_id}' application.name='Auralis' resample.quality={resample_quality}"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            try:
                mid = int(res.stdout.strip())
                self.route_modules[route_key] = mid
                if str(mid) not in self.loaded_modules:
                    self.loaded_modules.append(str(mid))
                vol = strip.get("volume", 1.0)
                self._sync_single_route_volume(strip_id, bus_id, vol)
            except ValueError:
                pass
        else:
            logger.warning(f"Failed to load loopback for {strip_id} -> {bus_id}: {res.stderr}")

    def _sync_single_route_volume(self, strip_id: str, bus_id: str, volume: float):
        target_name = f"VM_Route_{strip_id}_{bus_id}"
        with self.lock:
            try:
                p = self.get_pulse()
                if p:
                    for si in p.sink_input_list():
                        if si.proplist.get("media.name") == target_name:
                            p.volume_set_all_chans(si, max(0.0, min(1.5, volume)))
                            break
            except Exception as e:
                logger.debug(f"Error setting route volume for {target_name}: {e}")

    def set_route(self, strip_type: str, strip_id: str, bus_id: str, enabled: bool):
        with self.lock:
            if strip_type == "input":
                strip = self.state["inputs"].get(strip_id)
            else:
                strip = self.state["virtual_strips"].get(strip_id)

            if not strip:
                return False

            strip["routes"][bus_id] = enabled
            self.save_config()
            self._apply_single_route(strip_type, strip_id, bus_id, enabled)
            return True

    def apply_all_routes(self):
        with self.lock:
            self._cleanup_route_modules_only()

            for strip_id, strip in self.state["inputs"].items():
                for bus_id, active in strip.get("routes", {}).items():
                    if active:
                        self._apply_single_route("input", strip_id, bus_id, True)

            for strip_id, strip in self.state["virtual_strips"].items():
                for bus_id, active in strip.get("routes", {}).items():
                    if active:
                        self._apply_single_route("virtual", strip_id, bus_id, True)

    def set_strip_volume(self, strip_type: str, strip_id: str, volume: float):
        volume = max(0.0, min(1.5, float(volume)))
        with self.lock:
            if strip_type == "input":
                strip = self.state["inputs"].get(strip_id)
                if strip:
                    strip["volume"] = volume
                    dev = strip.get("device")
                    if dev:
                        subprocess.run(["pactl", "set-source-volume", dev, f"{int(volume * 100)}%"], capture_output=True)
                    for bus_id, active in strip.get("routes", {}).items():
                        if active:
                            self._sync_single_route_volume(strip_id, bus_id, volume)
            elif strip_type == "virtual":
                strip = self.state["virtual_strips"].get(strip_id)
                if strip:
                    strip["volume"] = volume
                    sink = strip.get("sink_name")
                    if sink:
                        subprocess.run(["pactl", "set-sink-volume", sink, f"{int(volume * 100)}%"], capture_output=True)
                    for bus_id, active in strip.get("routes", {}).items():
                        if active:
                            self._sync_single_route_volume(strip_id, bus_id, volume)
            elif strip_type == "output":
                out = self.state["outputs"].get(strip_id)
                if out:
                    out["volume"] = volume
                    dev = out.get("device")
                    if dev:
                        subprocess.run(["pactl", "set-sink-volume", dev, f"{int(volume * 100)}%"], capture_output=True)
            self.save_config()

    def set_strip_mute(self, strip_type: str, strip_id: str, mute: bool):
        with self.lock:
            if strip_type == "input":
                strip = self.state["inputs"].get(strip_id)
                if strip:
                    strip["mute"] = mute
                    dev = strip.get("device")
                    if dev:
                        subprocess.run(["pactl", "set-source-mute", dev, "1" if mute else "0"], capture_output=True)
                    self._update_single_strip_routes("input", strip_id)
            elif strip_type == "virtual":
                strip = self.state["virtual_strips"].get(strip_id)
                if strip:
                    strip["mute"] = mute
                    sink = strip.get("sink_name")
                    if sink:
                        subprocess.run(["pactl", "set-sink-mute", sink, "1" if mute else "0"], capture_output=True)
                    self._update_single_strip_routes("virtual", strip_id)
            elif strip_type == "output":
                out = self.state["outputs"].get(strip_id)
                if out:
                    out["mute"] = mute
                    dev = out.get("device")
                    if dev:
                        subprocess.run(["pactl", "set-sink-mute", dev, "1" if mute else "0"], capture_output=True)
            self.save_config()

    def _update_bus_routes(self, bus_id: str):
        """Re-applies all active routes targeted at a given master bus (A1-A4, B1) with new quality parameters."""
        for strip_id, strip in self.state["inputs"].items():
            if strip.get("routes", {}).get(bus_id):
                self._apply_single_route("input", strip_id, bus_id, not strip.get("mute", False))
        for strip_id, strip in self.state["virtual_strips"].items():
            if strip.get("routes", {}).get(bus_id):
                self._apply_single_route("virtual", strip_id, bus_id, not strip.get("mute", False))

    def set_device_quality(self, target_id: str, quality_data: Dict[str, Any]) -> bool:
        """Sets quality settings (latency, sample rate, resample quality, bluetooth codec) for a device."""
        with self.lock:
            if target_id in self.state["outputs"]:
                current_q = self.state["outputs"][target_id].setdefault("quality", {})
                current_q.update(quality_data)
                dev_name = self.state["outputs"][target_id].get("device")
                bt_codec = quality_data.get("bluetooth_codec")
                if bt_codec and bt_codec != "auto" and dev_name:
                    p = self.get_pulse()
                    if p:
                        for s in p.sink_list():
                            if s.name == dev_name and s.card is not None:
                                self.set_card_profile(s.card, bt_codec)
                                break
                self._update_bus_routes(target_id)
                self.save_config()
                return True
            elif target_id in self.state["inputs"]:
                current_q = self.state["inputs"][target_id].setdefault("quality", {})
                current_q.update(quality_data)
                self._update_single_strip_routes("input", target_id)
                self.save_config()
                return True
            return False

    def set_global_quality(self, params: Dict[str, Any]) -> bool:
        """Sets global engine quality presets and PipeWire master clock settings."""
        with self.lock:
            glob_q = self.state.setdefault("global_quality", {})
            preset = params.get("preset")
            if preset == "esports":
                glob_q.update({
                    "latency_msec": 10,
                    "sample_rate": 48000,
                    "resample_quality": 4,
                    "quantum": 128,
                    "min_quantum": 64,
                    "routing_mode": "direct",
                    "preset": "esports"
                })
            elif preset == "balanced":
                glob_q.update({
                    "latency_msec": 20,
                    "sample_rate": 48000,
                    "resample_quality": 7,
                    "quantum": 256,
                    "min_quantum": 128,
                    "routing_mode": "direct",
                    "preset": "balanced"
                })
            elif preset == "gaming_stable":
                glob_q.update({
                    "latency_msec": 40,
                    "sample_rate": 48000,
                    "resample_quality": 7,
                    "quantum": 512,
                    "min_quantum": 256,
                    "routing_mode": "direct",
                    "preset": "gaming_stable"
                })
            elif preset == "audiophile":
                glob_q.update({
                    "latency_msec": 50,
                    "sample_rate": 48000,
                    "resample_quality": 10,
                    "quantum": 512,
                    "min_quantum": 256,
                    "routing_mode": "direct",
                    "preset": "audiophile"
                })
            else:
                glob_q.update(params)

            self._apply_pipewire_clock_settings()

            if preset:
                for b_id in ["A1", "A2", "A3", "A4"]:
                    out_q = self.state["outputs"][b_id].setdefault("quality", {})
                    out_q["latency_msec"] = glob_q["latency_msec"]
                    out_q["resample_quality"] = glob_q["resample_quality"]
                    out_q["sample_rate"] = glob_q["sample_rate"]

            self.apply_all_routes()
            self.save_config()
            return True

    def set_card_profile(self, card_ident: Any, profile_name: str) -> bool:
        """Switches audio card profile (e.g. Bluetooth A2DP LDAC, AAC, aptX, etc.)."""
        try:
            cmd = ["pactl", "set-card-profile", str(card_ident), str(profile_name)]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                logger.info(f"Successfully set card {card_ident} profile to {profile_name}")
                return True
            else:
                logger.warning(f"Failed to set card profile: {res.stderr}")
                return False
        except Exception as e:
            logger.error(f"Error in set_card_profile: {e}")
            return False

    def _update_single_strip_routes(self, strip_type: str, strip_id: str):
        strip = self.state["inputs" if strip_type == "input" else "virtual_strips"].get(strip_id)
        if not strip:
            return
        mute = strip.get("mute", False)
        for bus_id, active in strip.get("routes", {}).items():
            self._apply_single_route(strip_type, strip_id, bus_id, active and not mute)

    def set_device(self, kind: str, target_id: str, device_name: str):
        with self.lock:
            if kind == "input":
                self.state["inputs"][target_id]["device"] = device_name
            elif kind == "output":
                self.state["outputs"][target_id]["device"] = device_name
            self.save_config()
            self.apply_all_routes()
            net = self.state.get("network_stream", {})
            if kind == "output" and target_id == "A1" and net.get("enabled") and net.get("source_mode") == "mirror_a1":
                self.start_network_stream()

    def set_dsp(self, strip_id: str, dsp_key: str, value: Any):
        with self.lock:
            if strip_id in self.state["inputs"]:
                self.state["inputs"][strip_id]["dsp"][dsp_key] = value

    # -------------------------------------------------------------
    # APPLICATION AUDIO ROUTER (NATIVE CATEGORY DETECTION & PERSISTENT RULES)
    # -------------------------------------------------------------

    def _load_desktop_categories_index(self) -> Dict[str, set]:
        """Builds an index of native FreeDesktop (.desktop) Categories across system and Flatpak dirs."""
        if self._desktop_categories_cache is not None:
            return self._desktop_categories_cache

        index: Dict[str, set] = {}
        search_dirs = [
            "/usr/share/applications",
            "/usr/local/share/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/applications"),
            os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
        ]
        xdg_dirs = os.environ.get("XDG_DATA_DIRS", "")
        for base in xdg_dirs.split(":"):
            if base:
                app_dir = os.path.join(base, "applications")
                if app_dir not in search_dirs:
                    search_dirs.append(app_dir)

        for d in search_dirs:
            if not os.path.isdir(d):
                continue
            try:
                for fname in os.listdir(d):
                    if not fname.endswith(".desktop"):
                        continue
                    fpath = os.path.join(d, fname)
                    if not os.path.isfile(fpath):
                        continue
                    try:
                        cats = set()
                        keys = {fname[:-8].lower()}
                        in_entry = False
                        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                            for raw_line in f:
                                line = raw_line.strip()
                                if not line or line.startswith("#"):
                                    continue
                                if line.startswith("["):
                                    in_entry = (line == "[Desktop Entry]")
                                    continue
                                if not in_entry or "=" not in line:
                                    continue
                                k, v = line.split("=", 1)
                                k = k.strip()
                                v = v.strip()
                                if k == "Categories":
                                    for c in v.split(";"):
                                        c = c.strip()
                                        if c:
                                            cats.add(c)
                                elif k in ("Name", "StartupWMClass", "Icon"):
                                    if v:
                                        keys.add(v.lower())
                                elif k == "Exec" and v:
                                    tok = v.split()[0].strip("\"'")
                                    base_bin = os.path.basename(tok).lower()
                                    if base_bin and base_bin not in ("env", "flatpak", "sh", "bash", "python", "python3"):
                                        keys.add(base_bin)
                        if cats:
                            for k_norm in keys:
                                index.setdefault(k_norm, set()).update(cats)
                    except Exception:
                        continue
            except Exception:
                continue

        self._desktop_categories_cache = index
        return index

    def _get_app_rule_key(self, proplist: Dict[str, Any], fallback_name: str = "") -> str:
        """Computes a stable, human-readable persistent key for an audio-emitting application."""
        app_id = (proplist.get("application.id") or "").strip().lower()
        icon_name = (proplist.get("application.icon_name") or "").strip().lower()
        app_name = (proplist.get("application.name") or fallback_name or "").strip().lower()
        binary = (proplist.get("application.process.binary") or "").strip().lower()

        if app_id:
            return app_id
        # Reverse-DNS Flatpak/desktop icon ID (e.g., dev.vencord.vesktop)
        if icon_name and "." in icon_name and not icon_name.endswith((".png", ".svg", ".ico")):
            return icon_name

        generic_names = {"", "playback", "audio", "alsa plug-in", "audioipc", "chromium", "electron"}
        if app_name and app_name not in generic_names:
            return app_name
        if binary:
            return binary
        return app_name or "unknown"

    def _detect_app_strip(self, proplist: Dict[str, Any], fallback_name: str = "") -> str:
        """
        Determines target virtual strip using native Linux/PipeWire metadata:
          1. Native PipeWire/PulseAudio `media.role` property (`phone` -> voice, `game` -> game)
          2. Native FreeDesktop `.desktop` `Categories=` (`Chat/InstantMessaging/Telephony/VideoConference` -> voice, `Game` -> game)
          3. Wine/Proton/Steam/emulator runtime binary detection -> game
          4. Known VoIP/communication app fallback (for apps whose .desktop only sets `Network`) -> voice
          5. Default fallback for everything else -> `system` (Desktop / Geral)
        """
        media_role = (proplist.get("media.role") or "").strip().lower()
        if media_role in ("phone", "communication", "voice", "call"):
            return "voice"
        if media_role == "game":
            return "game"

        app_id = (proplist.get("application.id") or "").strip().lower()
        icon_name = (proplist.get("application.icon_name") or "").strip().lower()
        app_name = (proplist.get("application.name") or fallback_name or "").strip().lower()
        binary = (proplist.get("application.process.binary") or "").strip().lower()

        # Check native FreeDesktop .desktop Categories
        desktop_index = self._load_desktop_categories_index()
        candidates = []
        for raw_c in (app_id, icon_name, app_name, binary):
            if raw_c:
                candidates.append(raw_c)
                if raw_c.endswith(".bin"):
                    candidates.append(raw_c[:-4])
                if raw_c.endswith("-bin"):
                    candidates.append(raw_c[:-4])

        voice_xdg_cats = {"InstantMessaging", "Chat", "Telephony", "VideoConference", "IRCClient", "Dialup"}
        found_cats = set()
        for cand in candidates:
            if cand in desktop_index:
                found_cats.update(desktop_index[cand])

        if found_cats & voice_xdg_cats:
            return "voice"
        if "Game" in found_cats:
            return "game"

        # Native Linux game runtimes (Wine/Proton/Steam/Gamescope/Emulators)
        game_binaries = {
            "wine-preloader", "wine64-preloader", "wine", "wine64",
            "gamescope", "reaper", "steam", "retroarch", "pcsx2", "pcsx2-qt",
            "rpcs3", "dolphin-emu", "yuzu", "ryujinx", "cemu", "duckstation",
            "ppsspp", "ppssppsdl", "lutris", "heroic"
        }
        if binary in game_binaries or binary.endswith(".exe") or app_name.endswith(".exe"):
            return "game"

        # Communication apps whose .desktop file only lists generic `Network;` (e.g. Vesktop/Discord Flatpak)
        comm_tokens = (
            "vesktop", "discord", "armcord", "webcord", "dorion",
            "teamspeak", "ts3client", "mumble", "zoom", "telegram",
            "skype", "element", "slack", "teams", "whatsapp",
            "signal", "viber", "jitsi", "guilded", "revolt", "chatterino"
        )
        combined = " ".join(c for c in (app_id, icon_name, app_name, binary) if c)
        if any(tok in combined for tok in comm_tokens):
            return "voice"

        return "system"

    def auto_route_apps(self, force_all: bool = False) -> int:
        """
        Automatically assigns active audio-emitting apps to their persisted or natively detected
        Auralis group (voice / game / system default) and persists learned rules to config.json.
        Returns number of streams moved.
        """
        moved = 0
        rules_changed = False
        vm_sink_map = {s["id"]: s["name"] for s in VIRTUAL_STRIPS}
        vm_sink_names = set(vm_sink_map.values())

        with self.lock:
            p = self.get_pulse()
            if not p:
                return 0
            try:
                sinks_by_idx = {s.index: s for s in p.sink_list()}
                sinks_by_name = {s.name: s for s in sinks_by_idx.values()}
                inputs = p.sink_input_list()
                live_ids = set()
                app_rules = self.state.setdefault("app_rules", {})

                for inp in inputs:
                    app_name = inp.proplist.get("application.name") or inp.name or ""
                    media_name = inp.proplist.get("media.name") or ""
                    if "VM_Route_" in app_name or "VM_Route_" in media_name or app_name in ("Auralis", "Auralis Linux"):
                        continue

                    live_ids.add(inp.index)
                    cur_sink = sinks_by_idx.get(inp.sink)
                    cur_sink_name = cur_sink.name if cur_sink else ""
                    is_unassigned = cur_sink_name not in vm_sink_names
                    is_new = inp.index not in self._seen_sink_inputs

                    if not force_all and not is_new and not is_unassigned:
                        continue

                    app_key = self._get_app_rule_key(inp.proplist, app_name)
                    strip_id = app_rules.get(app_key)
                    if strip_id not in vm_sink_map:
                        strip_id = self._detect_app_strip(inp.proplist, app_name)
                        app_rules[app_key] = strip_id
                        rules_changed = True

                    target_sink_name = vm_sink_map.get(strip_id, "VM_System")
                    target_sink = sinks_by_name.get(target_sink_name)
                    if target_sink and inp.sink != target_sink.index:
                        try:
                            p.sink_input_move(inp.index, target_sink.index)
                            moved += 1
                            logger.info(f"Auto-routed '{app_name}' (key={app_key}) -> {target_sink_name} [{strip_id}]")
                        except Exception as e:
                            logger.debug(f"Could not auto-route '{app_name}' ({inp.index}): {e}")

                    self._seen_sink_inputs.add(inp.index)

                # Prune closed stream IDs
                self._seen_sink_inputs.intersection_update(live_ids)

                if rules_changed:
                    self.save_config()
            except Exception as e:
                logger.warning(f"Error in auto_route_apps: {e}")
                self.pulse = None
        return moved

    def get_running_apps(self) -> List[Dict[str, Any]]:
        with self.lock:
            p = self.get_pulse()
            if not p:
                return self.cached_apps

            try:
                apps = []
                app_rules = self.state.get("app_rules", {})
                for inp in p.sink_input_list():
                    app_name = inp.proplist.get("application.name") or inp.name
                    media_name = inp.proplist.get("media.name") or ""
                    binary = inp.proplist.get("application.process.binary") or ""
                    icon_name = inp.proplist.get("application.icon_name") or ""

                    # Filter out Auralis's internal loopback routes so only real user apps are displayed
                    if "VM_Route_" in app_name or "VM_Route_" in media_name or app_name in ["Auralis", "Auralis Linux"]:
                        continue
                    try:
                        sink_info = p.sink_info(inp.sink)
                        sink_name = sink_info.name if sink_info else ""
                    except Exception:
                        sink_name = ""

                    current_strip = "default"
                    for strip in VIRTUAL_STRIPS:
                        if sink_name == strip["name"]:
                            current_strip = strip["id"]
                            break

                    app_key = self._get_app_rule_key(inp.proplist, app_name)
                    apps.append({
                        "id": inp.index,
                        "name": app_name,
                        "title": media_name,
                        "binary": binary,
                        "icon": icon_name,
                        "app_key": app_key,
                        "saved_strip": app_rules.get(app_key, ""),
                        "volume": round(inp.volume.value_flat, 2),
                        "mute": bool(inp.mute),
                        "current_strip": current_strip,
                        "sink_name": sink_name
                    })
                self.cached_apps = apps
                return apps
            except Exception as e:
                logger.warning(f"Error fetching sink inputs: {e}")
                self.pulse = None
                return self.cached_apps

    def move_app_to_strip(self, sink_input_id: int, strip_id: str) -> bool:
        with self.lock:
            p = self.get_pulse()
            if not p:
                return False

            target_sink_name = None
            for s in VIRTUAL_STRIPS:
                if s["id"] == strip_id:
                    target_sink_name = s["name"]
                    break
            if not target_sink_name:
                target_sink_name = self.state["outputs"]["A1"]["device"]

            if not target_sink_name:
                return False

            try:
                app_key = None
                try:
                    si_info = p.sink_input_info(sink_input_id)
                    if si_info:
                        app_name = si_info.proplist.get("application.name") or si_info.name or ""
                        app_key = self._get_app_rule_key(si_info.proplist, app_name)
                except Exception:
                    pass

                target_sink = p.get_sink_by_name(target_sink_name)
                if target_sink:
                    p.sink_input_move(sink_input_id, target_sink.index)
                    self._seen_sink_inputs.add(sink_input_id)
                    if app_key and any(s["id"] == strip_id for s in VIRTUAL_STRIPS):
                        self.state.setdefault("app_rules", {})[app_key] = strip_id
                        self.save_config()
                    logger.info(f"Moved app input {sink_input_id} (key={app_key}) to sink {target_sink_name} (persisted)")
                    return True
            except Exception as e:
                logger.error(f"Failed to move app {sink_input_id}: {e}")
            return False

    # -------------------------------------------------------------
    # LIGHTWEIGHT PEAK METERS
    # -------------------------------------------------------------

    def start_meter_thread(self):
        if self.running:
            return
        self.running = True
        self.meter_thread = threading.Thread(target=self._meter_loop, daemon=True)
        self.meter_thread.start()

    def _meter_loop(self):
        """
        Crash-safe, leak-free persistent peak meter loop.
        - Never tears down C pa_stream handles on mute/unmute (zeroes peak in Python instead).
        - Uses typed NULL callback PA_STREAM_REQUEST_CB_T(0) when unregistering callbacks.
        - Retains ctypes callback closures until meter_pulse is closed, preventing libffi
          use-after-free SIGSEGV crashes inside pa_mainloop_dispatch().
        """
        c = pulsectl.pulsectl.c
        NULL_STREAM_CB = c.PA_STREAM_REQUEST_CB_T(0)

        meter_pulse = None
        active_streams = {}  # channel_key -> (pa_stream_ptr, source_name)
        kept_cbs = []        # keep ALL ctypes closures alive for the lifetime of meter_pulse
        proplist = None
        sample_spec = None

        def _is_channel_muted(ch_key: str) -> bool:
            if ch_key in self.state["inputs"]:
                return bool(self.state["inputs"][ch_key].get("mute", False))
            if ch_key in self.state["virtual_strips"]:
                return bool(self.state["virtual_strips"][ch_key].get("mute", False))
            if ch_key in self.state["outputs"]:
                return bool(self.state["outputs"][ch_key].get("mute", False))
            return False

        def _safe_disconnect_stream(s_ptr):
            try:
                c.pa.stream_set_read_callback(s_ptr, NULL_STREAM_CB, None)
            except Exception:
                pass
            try:
                c.pa.stream_disconnect(s_ptr)
            except Exception:
                pass
            try:
                c.pa.stream_unref(s_ptr)
            except Exception:
                pass

        while self.running:
            try:
                if not meter_pulse or not meter_pulse.connected:
                    try:
                        meter_pulse = pulsectl.Pulse("auralis-meters")
                        active_streams.clear()
                        kept_cbs.clear()
                        if proplist is not None:
                            try:
                                c.pa.proplist_free(proplist)
                            except Exception:
                                pass
                        proplist = c.pa.proplist_from_string("application.id=org.PulseAudio.pavucontrol")
                        sample_spec = c.PA_SAMPLE_SPEC(
                            format=c.PA_SAMPLE_FLOAT32NE,
                            rate=25,
                            channels=1
                        )
                    except Exception:
                        time.sleep(1.0)
                        continue

                # Collect desired channel targets (keep streams alive across mute/unmute!)
                desired_targets = {}

                # 1. Inputs (mic1, mic2, mic3, mic4)
                for k in ["mic1", "mic2", "mic3", "mic4"]:
                    dev = self.state["inputs"][k].get("device")
                    if dev:
                        desired_targets[k] = dev

                # 2. Virtual Strips
                for s_id, s_data in self.state["virtual_strips"].items():
                    sink = s_data.get("sink_name")
                    if sink:
                        desired_targets[s_id] = f"{sink}.monitor"

                # 3. Outputs (A1, A2, A3, A4, B1, NET)
                for b_id in ["A1", "A2", "A3", "A4", "B1", "NET"]:
                    out_dev = self.state["outputs"][b_id].get("device")
                    if out_dev:
                        desired_targets[b_id] = f"{out_dev}.monitor"

                # Check available sources in PipeWire
                try:
                    avail_sources = {s.name for s in meter_pulse.source_list()}
                except Exception:
                    for s_ptr, _ in list(active_streams.values()):
                        _safe_disconnect_stream(s_ptr)
                    active_streams.clear()
                    try:
                        meter_pulse.close()
                    except Exception:
                        pass
                    meter_pulse = None
                    kept_cbs.clear()
                    time.sleep(0.5)
                    continue

                # Reconcile streams ONLY if device changed or source disappeared
                for k in list(active_streams.keys()):
                    s_ptr, cur_dev = active_streams[k]
                    if k not in desired_targets or desired_targets[k] != cur_dev or cur_dev not in avail_sources:
                        _safe_disconnect_stream(s_ptr)
                        del active_streams[k]
                        self.peaks[k] = 0.0

                # Open persistent streams for new/missing targets
                for k, dev in desired_targets.items():
                    if k not in active_streams and dev in avail_sources:
                        s = None
                        try:
                            s = c.pa.stream_new_with_proplist(
                                meter_pulse._ctx,
                                f"vm-{k}".encode("utf-8"),
                                c.byref(sample_spec),
                                None,
                                proplist
                            )

                            def make_cb(channel_key):
                                @c.PA_STREAM_REQUEST_CB_T
                                def read_cb(stream, bs, userdata):
                                    buff, bs_val = c.c_void_p(), c.c_int(bs)
                                    try:
                                        c.pa.stream_peek(stream, buff, c.byref(bs_val))
                                        if buff.value is None or bs_val.value < 4:
                                            return
                                        if _is_channel_muted(channel_key):
                                            self.peaks[channel_key] = 0.0
                                            return
                                        val = c.cast(buff, c.POINTER(c.c_float))[0]
                                        vol = 1.0
                                        if channel_key in self.state["inputs"]:
                                            vol = self.state["inputs"][channel_key].get("volume", 1.0)
                                        elif channel_key in self.state["virtual_strips"]:
                                            vol = self.state["virtual_strips"][channel_key].get("volume", 1.0)
                                        elif channel_key in self.state["outputs"]:
                                            vol = self.state["outputs"][channel_key].get("volume", 1.0)
                                        self.peaks[channel_key] = max(self.peaks.get(channel_key, 0.0), round(float(val) * vol, 3))
                                    except Exception:
                                        pass
                                    finally:
                                        if bs_val.value > 0:
                                            try:
                                                c.pa.stream_drop(stream)
                                            except Exception:
                                                pass
                                return read_cb

                            cb = make_cb(k)
                            kept_cbs.append(cb)
                            c.pa.stream_set_read_callback(s, cb, None)
                            c.pa.stream_connect_record(
                                s,
                                dev.encode("utf-8"),
                                c.PA_BUFFER_ATTR(fragsize=4, maxlength=2**32 - 1),
                                c.PA_STREAM_DONT_MOVE |
                                c.PA_STREAM_PEAK_DETECT |
                                c.PA_STREAM_ADJUST_LATENCY |
                                c.PA_STREAM_DONT_INHIBIT_AUTO_SUSPEND
                            )
                            active_streams[k] = (s, dev)
                        except Exception as e:
                            if s is not None:
                                _safe_disconnect_stream(s)
                            logger.debug(f"Stream connect error for {k}: {e}")

                # Decay previous peaks slightly so if sound stops (or channel is muted), it falls back to 0
                for k in list(self.peaks.keys()):
                    if k not in desired_targets or _is_channel_muted(k):
                        self.peaks[k] = 0.0
                    else:
                        cur = self.peaks.get(k, 0.0)
                        self.peaks[k] = round(cur * 0.75, 3) if cur > 0.005 else 0.0

                # Poll libpulse event loop for 40ms
                meter_pulse._pulse_poll(0.04)

            except Exception:
                for s_ptr, _ in list(active_streams.values()):
                    _safe_disconnect_stream(s_ptr)
                active_streams.clear()
                if meter_pulse:
                    try:
                        meter_pulse.close()
                    except Exception:
                        pass
                    meter_pulse = None
                kept_cbs.clear()
                time.sleep(0.5)

        # Cleanup on shutdown (close meter_pulse BEFORE dropping kept_cbs!)
        for s_ptr, _ in list(active_streams.values()):
            _safe_disconnect_stream(s_ptr)
        active_streams.clear()
        if meter_pulse:
            try:
                meter_pulse.close()
            except Exception:
                pass
        if proplist is not None:
            try:
                c.pa.proplist_free(proplist)
            except Exception:
                pass
        kept_cbs.clear()

    # -------------------------------------------------------------
    # SYSTEM DEFAULT DEVICES (LINUX MINT INTEGRATION)
    # -------------------------------------------------------------

    def get_system_defaults(self) -> Dict[str, Any]:
        """Queries active default sink and source in PipeWire / PulseAudio."""
        def_sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip()
        def_src = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True).stdout.strip()

        hw = self.get_hardware_devices()
        all_sinks = []
        for vs in VIRTUAL_STRIPS:
            all_sinks.append({"name": vs["name"], "desc": vs["desc"], "is_vm": True})
        for s in hw.get("sinks", []):
            all_sinks.append({"name": s["name"], "desc": s["desc"], "is_vm": False})

        all_sources = []
        all_sources.append({"name": BROADCAST_SOURCE["name"], "desc": BROADCAST_SOURCE["desc"], "is_vm": True})
        for src in hw.get("sources", []):
            all_sources.append({"name": src["name"], "desc": src["desc"], "is_vm": False})

        return {
            "default_sink": def_sink,
            "default_source": def_src,
            "is_vm_sink": def_sink == "VM_System",
            "is_vm_source": def_src == BROADCAST_SOURCE["name"],
            "sinks": all_sinks,
            "sources": all_sources
        }

    def set_system_default(self, kind: str, device_name: str) -> bool:
        """Sets default sink or source in Linux Mint."""
        cmd = ["pactl", f"set-default-{kind}", device_name]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if kind == "sink" and device_name.startswith("VM_"):
            with self.lock:
                p = self.get_pulse()
                if p:
                    try:
                        target_sink = p.get_sink_by_name(device_name)
                        if target_sink:
                            for inp in p.sink_input_list():
                                p.sink_input_move(inp.index, target_sink.index)
                    except Exception:
                        pass
        return res.returncode == 0

    def set_auralis_default(self, set_output: bool = True, set_input: bool = True) -> bool:
        """Sets Auralis as default sink and source, preserving categorized/saved app groups."""
        success = True
        if set_output:
            if not self.set_system_default("sink", "VM_System"):
                success = False
            else:
                self.auto_route_apps(force_all=True)
        if set_input:
            if not self.set_system_default("source", BROADCAST_SOURCE["name"]):
                success = False
        return success

    # -------------------------------------------------------------
    # LAN AUDIO STREAMING (SIMPLE PROTOCOL PLAYER / TCP PCM)
    # -------------------------------------------------------------

    def get_local_ips(self) -> Dict[str, Any]:
        """Detects primary LAN IPv4 address and all available local network interfaces."""
        primary_ip = ""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect(("8.8.8.8", 80))
                primary_ip = sock.getsockname()[0]
            finally:
                sock.close()
        except Exception:
            pass

        interfaces = []
        try:
            res = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 4:
                        iface = parts[1]
                        ip_cidr = parts[3]
                        ip_addr = ip_cidr.split("/")[0]
                        if ip_addr.startswith("127."):
                            continue
                        is_virtual = iface.startswith(("docker", "br-", "virbr", "veth", "tun", "wg"))
                        interfaces.append({
                            "iface": iface,
                            "ip": ip_addr,
                            "is_primary": ip_addr == primary_ip,
                            "is_virtual": is_virtual
                        })
        except Exception:
            pass

        if not primary_ip:
            for item in interfaces:
                if not item["is_virtual"]:
                    primary_ip = item["ip"]
                    item["is_primary"] = True
                    break
        if not primary_ip and interfaces:
            primary_ip = interfaces[0]["ip"]
            interfaces[0]["is_primary"] = True

        # Sort: primary first, then physical interfaces, then virtual interfaces
        interfaces.sort(key=lambda x: (not x["is_primary"], x["is_virtual"], x["iface"]))
        return {
            "primary_ip": primary_ip or "127.0.0.1",
            "interfaces": interfaces
        }

    def _resolve_network_source(self, source_mode: str) -> Tuple[str, str]:
        """Resolves PipeWire/PulseAudio monitor source name and label for Simple Protocol TCP."""
        if source_mode == "mirror_a1":
            a1_dev = self.state.get("outputs", {}).get("A1", {}).get("device")
            if a1_dev:
                p = self.get_pulse()
                if p:
                    try:
                        online_sinks = {s.name for s in p.sink_list()}
                        matched = self._match_active_sink_name(a1_dev, online_sinks)
                        if matched:
                            return f"{matched}.monitor", "Espelho da Saída A1"
                    except Exception:
                        pass
                return f"{a1_dev}.monitor", "Espelho da Saída A1"
        elif source_mode == "vm_system":
            return "VM_System.monitor", "Canal Desktop / Geral (VM_System)"
        elif source_mode == "bus_b1":
            return f"{BROADCAST_SINK['name']}.monitor", "Barramento Broadcast (B1)"

        return f"{NETWORK_SINK['name']}.monitor", "Barramento Dedicado NET (Mixagem Personalizada)"

    def _is_network_module_active(self) -> bool:
        """Checks whether the loaded module-simple-protocol-tcp is still active in PipeWire."""
        if not self.network_stream_module:
            return False
        try:
            res = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split("\t")
                    if parts and parts[0] == str(self.network_stream_module) and "module-simple-protocol-tcp" in line:
                        return True
        except Exception:
            pass
        return False

    def _unload_network_stream_module(self):
        """Stops LowLatencyTCPStreamer and unloads any Auralis-managed module-simple-protocol-tcp instance."""
        try:
            self.tcp_streamer.stop()
        except Exception:
            pass

        if self.network_stream_module:
            try:
                subprocess.run(["pactl", "unload-module", str(self.network_stream_module)], capture_output=True)
            except Exception:
                pass
            if str(self.network_stream_module) in self.loaded_modules:
                self.loaded_modules.remove(str(self.network_stream_module))
            self.network_stream_module = None

        # Also clean up any orphan simple-protocol-tcp bound to our port or VM_ source
        cfg_port = self.state.get("network_stream", {}).get("port", 4711)
        try:
            res = subprocess.run(["pactl", "list", "short", "modules"], capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2 and parts[1] == "module-simple-protocol-tcp":
                        args = parts[2] if len(parts) > 2 else ""
                        if "VM_" in args or f"port={cfg_port}" in args:
                            subprocess.run(["pactl", "unload-module", parts[0]], capture_output=True)
        except Exception:
            pass

    def get_network_clients(self, port: int) -> List[str]:
        """Returns list of remote client IP addresses currently connected to the TCP audio stream."""
        clients = []
        try:
            res = subprocess.run(
                ["ss", "-Htn", "state", "established", f"sport = :{int(port)}"],
                capture_output=True,
                text=True,
                timeout=1.5
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 4:
                        peer = parts[3]
                        if peer.startswith("["):
                            ip_part = peer.split("]")[0].lstrip("[")
                        else:
                            ip_part = peer.rsplit(":", 1)[0]
                        if ip_part.startswith("::ffff:"):
                            ip_part = ip_part[7:]
                        clients.append(ip_part)
        except Exception:
            pass
        return clients

    def _apply_network_params(self, cfg: Dict[str, Any], params: Optional[Dict[str, Any]]):
        if not params:
            return
        if "port" in params:
            try:
                p_val = int(params["port"])
                if 1024 <= p_val <= 65535:
                    cfg["port"] = p_val
            except (ValueError, TypeError):
                pass
        if "rate" in params:
            try:
                r_val = int(params["rate"])
                if r_val in (22050, 24000, 44100, 48000):
                    cfg["rate"] = r_val
            except (ValueError, TypeError):
                pass
        if "channels" in params:
            try:
                c_val = int(params["channels"])
                if c_val in (1, 2):
                    cfg["channels"] = c_val
            except (ValueError, TypeError):
                pass
        if "source_mode" in params and params["source_mode"] in ("bus_net", "mirror_a1", "vm_system", "bus_b1"):
            cfg["source_mode"] = params["source_mode"]
        if "engine" in params and params["engine"] in ("low_latency", "pulse_module"):
            cfg["engine"] = params["engine"]
        if "latency_msec" in params:
            try:
                l_val = int(params["latency_msec"])
                if 5 <= l_val <= 100:
                    cfg["latency_msec"] = l_val
            except (ValueError, TypeError):
                pass
        if "auto_start" in params:
            cfg["auto_start"] = bool(params["auto_start"])

    def start_network_stream(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Starts or restarts TCP audio streaming for Simple Protocol Player."""
        with self.lock:
            cfg = self.state.setdefault("network_stream", {
                "enabled": False,
                "port": 4711,
                "rate": 48000,
                "channels": 2,
                "format": "s16le",
                "source_mode": "bus_net",
                "engine": "low_latency",
                "latency_msec": 10,
                "auto_start": False
            })

            self._apply_network_params(cfg, params)
            cfg["format"] = "s16le"
            self._ensure_virtual_devices_exist()
            self._unload_network_stream_module()

            source_name, _ = self._resolve_network_source(cfg.get("source_mode", "bus_net"))
            port = int(cfg.get("port", 4711))
            rate = int(cfg.get("rate", 48000))
            channels = int(cfg.get("channels", 2))
            engine_mode = cfg.get("engine", "low_latency")
            latency_msec = int(cfg.get("latency_msec", 10))

            if engine_mode == "low_latency":
                ok = self.tcp_streamer.start(
                    port=port,
                    rate=rate,
                    channels=channels,
                    source=source_name,
                    latency_msec=latency_msec
                )
                if ok:
                    cfg["enabled"] = True
                    self.network_stream_error = ""
                    # Activate lazy NET routes now that streaming is live
                    self._update_bus_routes("NET")
                else:
                    cfg["enabled"] = False
                    self.network_stream_error = self.tcp_streamer.last_error or "Falha ao iniciar servidor TCP"
            else:
                cmd = [
                    "pactl", "load-module", "module-simple-protocol-tcp",
                    f"rate={rate}",
                    "format=s16le",
                    f"channels={channels}",
                    "record=true",
                    f"port={port}",
                    f"source={source_name}"
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode == 0:
                    mid = res.stdout.strip()
                    self.network_stream_module = mid
                    if mid not in self.loaded_modules:
                        self.loaded_modules.append(mid)
                    cfg["enabled"] = True
                    self.network_stream_error = ""
                    self._update_bus_routes("NET")
                    logger.info(
                        f"Started Simple Protocol TCP module on 0.0.0.0:{port} "
                        f"({rate}Hz, {channels}ch, s16le, source={source_name}, module={mid})"
                    )
                else:
                    cfg["enabled"] = False
                    self.network_stream_module = None
                    err = (res.stderr or res.stdout or "Falha ao carregar module-simple-protocol-tcp").strip()
                    self.network_stream_error = err
                    logger.error(f"Failed to start Simple Protocol TCP module on port {port}: {err}")

            self.save_config()
            return self.get_network_stream_status()

    def stop_network_stream(self) -> Dict[str, Any]:
        """Stops TCP audio streaming and releases lazy NET routes."""
        with self.lock:
            self._unload_network_stream_module()
            self.state.setdefault("network_stream", {})["enabled"] = False
            self.network_stream_error = ""
            # Release lazy NET routes to keep PipeWire graph clean
            self._update_bus_routes("NET")
            self.save_config()
            logger.info("Stopped Simple Protocol TCP stream.")
            return self.get_network_stream_status()

    def update_network_stream(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Updates network stream configuration and starts/restarts/stops it as requested."""
        with self.lock:
            cfg = self.state.setdefault("network_stream", {
                "enabled": False,
                "port": 4711,
                "rate": 48000,
                "channels": 2,
                "format": "s16le",
                "source_mode": "bus_net",
                "engine": "low_latency",
                "latency_msec": 10,
                "auto_start": False
            })

            desired_enabled = params.get("enabled", cfg.get("enabled", False))
            if desired_enabled:
                return self.start_network_stream(params)
            else:
                self._apply_network_params(cfg, params)
                return self.stop_network_stream()

    def get_network_stream_status(self) -> Dict[str, Any]:
        """Returns complete live status and connection details for Simple Protocol Player."""
        cfg = self.state.get("network_stream", {})
        engine_mode = cfg.get("engine", "low_latency")

        if engine_mode == "low_latency":
            active = self.tcp_streamer.is_running
            clients = self.tcp_streamer.get_clients() if active else []
        else:
            active = self._is_network_module_active()
            port = int(cfg.get("port", 4711))
            clients = self.get_network_clients(port) if active else []

        if cfg.get("enabled") and not active:
            cfg["enabled"] = False
            self.network_stream_module = None

        port = int(cfg.get("port", 4711))
        ip_info = self.get_local_ips()
        source_name, source_label = self._resolve_network_source(cfg.get("source_mode", "bus_net"))

        return {
            "enabled": active,
            "port": port,
            "rate": int(cfg.get("rate", 48000)),
            "channels": int(cfg.get("channels", 2)),
            "format": "s16le",
            "source_mode": cfg.get("source_mode", "bus_net"),
            "source_name": source_name,
            "source_label": source_label,
            "engine": engine_mode,
            "latency_msec": int(cfg.get("latency_msec", 10)),
            "auto_start": bool(cfg.get("auto_start", False)),
            "primary_ip": ip_info["primary_ip"],
            "interfaces": ip_info["interfaces"],
            "clients": clients,
            "client_count": len(clients),
            "module_id": self.network_stream_module,
            "error": self.network_stream_error
        }

    def get_full_state(self) -> Dict[str, Any]:
        """Returns the full mixer state along with hardware options and peaks."""
        hw = self.get_hardware_devices()
        active_sinks = {s["name"] for s in hw.get("sinks", [])}
        active_sources = {src["name"] for src in hw.get("sources", [])}

        # Annotate outputs with is_online flag and auto-resolve sibling profiles
        for b_id, out_data in self.state.get("outputs", {}).items():
            if b_id in ["A1", "A2", "A3", "A4"]:
                dev = out_data.get("device")
                matched = self._match_active_sink_name(dev, active_sinks)
                out_data["is_online"] = bool(matched)
                if matched and matched != dev:
                    out_data["device"] = matched
            else:
                out_data["is_online"] = True

        # Annotate inputs with is_online flag and auto-resolve sibling profiles
        for s_id, inp_data in self.state.get("inputs", {}).items():
            dev = inp_data.get("device")
            matched = self._match_active_source_name(dev, active_sources)
            inp_data["is_online"] = bool(matched)
            if matched and matched != dev:
                inp_data["device"] = matched

        return {
            "state": self.state,
            "hardware": hw,
            "peaks": self.peaks,
            "virtual_strips_def": VIRTUAL_STRIPS,
            "system_defaults": self.get_system_defaults(),
            "network_stream": self.get_network_stream_status()
        }
