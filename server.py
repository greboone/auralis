#!/usr/bin/env python3
"""
Auralis Web Server.
Exposes REST endpoints and high-speed WebSockets for real-time mixer control and VU-meter streaming.
"""

import os
import json
import asyncio
import logging
from typing import Set
from aiohttp import web, WSMsgType

from audio_engine import AudioEngine, VIRTUAL_STRIPS

logger = logging.getLogger("WebServer")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class AuralisServer:
    def __init__(self, engine: AudioEngine, host: str = "127.0.0.1", port: int = 8765):
        self.engine = engine
        self.host = host
        self.port = port
        self.app = web.Application()
        self.ws_clients: Set[web.WebSocketResponse] = set()
        self.meter_task = None
        self._setup_routes()

    def _setup_routes(self):
        # REST API
        self.app.router.add_get("/api/state", self.handle_get_state)
        self.app.router.add_post("/api/route", self.handle_post_route)
        self.app.router.add_post("/api/volume", self.handle_post_volume)
        self.app.router.add_post("/api/mute", self.handle_post_mute)
        self.app.router.add_post("/api/device", self.handle_post_device)
        self.app.router.add_post("/api/devices/refresh", self.handle_post_refresh_devices)
        self.app.router.add_get("/api/devices/refresh", self.handle_post_refresh_devices)
        self.app.router.add_get("/api/devices", self.handle_post_refresh_devices)
        self.app.router.add_post("/api/dsp", self.handle_post_dsp)
        self.app.router.add_get("/api/apps", self.handle_get_apps)
        self.app.router.add_post("/api/app/move", self.handle_post_move_app)
        self.app.router.add_post("/api/save", self.handle_post_save)
        self.app.router.add_post("/api/reset", self.handle_post_reset)
        self.app.router.add_post("/api/reset_and_exit", self.handle_post_reset_and_exit)

        # Audio Quality & Buffer Settings API
        self.app.router.add_get("/api/quality", self.handle_get_quality)
        self.app.router.add_post("/api/quality/device", self.handle_post_quality_device)
        self.app.router.add_post("/api/quality/global", self.handle_post_quality_global)
        self.app.router.add_post("/api/quality/card_profile", self.handle_post_card_profile)
        self.app.router.add_get("/api/defaults", self.handle_get_defaults)
        self.app.router.add_post("/api/defaults/set", self.handle_post_set_default)
        self.app.router.add_post("/api/defaults/set_auralis", self.handle_post_set_auralis_default)

        # LAN Audio Streaming (Simple Protocol Player) API
        self.app.router.add_get("/api/network_stream", self.handle_get_network_stream)
        self.app.router.add_post("/api/network_stream", self.handle_post_network_stream)
        self.app.router.add_post("/api/network_stream/toggle", self.handle_post_toggle_network_stream)

        # WebSocket
        self.app.router.add_get("/ws", self.handle_websocket)

        # Static assets
        self.app.router.add_static("/static", STATIC_DIR, show_index=True)
        self.app.router.add_get("/", self.handle_index)
        self.app.router.add_get("/favicon.ico", self.handle_favicon)

    async def handle_index(self, request):
        return web.FileResponse(os.path.join(STATIC_DIR, "index.html"))

    async def handle_favicon(self, request):
        return web.FileResponse(os.path.join(STATIC_DIR, "favicon.svg"))

    async def handle_get_state(self, request):
        try:
            state = self.engine.get_full_state()
            state["apps"] = self.engine.get_running_apps()
            return web.json_response(state)
        except Exception as e:
            logger.error(f"Error in handle_get_state: {e}")
            return web.json_response({
                "state": self.engine.state,
                "hardware": self.engine.cached_hardware,
                "peaks": self.engine.peaks,
                "virtual_strips_def": VIRTUAL_STRIPS,
                "apps": self.engine.cached_apps
            })

    async def handle_get_apps(self, request):
        apps = self.engine.get_running_apps()
        return web.json_response({"apps": apps})

    async def handle_post_route(self, request):
        data = await request.json()
        strip_type = data.get("strip_type")
        strip_id = data.get("strip_id")
        bus_id = data.get("bus_id")
        enabled = bool(data.get("enabled"))
        success = self.engine.set_route(strip_type, strip_id, bus_id, enabled)
        await self.broadcast({"type": "state_update", "state": self.engine.state})
        return web.json_response({"success": success, "state": self.engine.state})

    async def handle_post_volume(self, request):
        data = await request.json()
        strip_type = data.get("strip_type")
        strip_id = data.get("strip_id")
        volume = float(data.get("volume", 1.0))
        self.engine.set_strip_volume(strip_type, strip_id, volume)
        return web.json_response({"success": True})

    async def handle_post_mute(self, request):
        data = await request.json()
        strip_type = data.get("strip_type")
        strip_id = data.get("strip_id")
        mute = bool(data.get("mute"))
        self.engine.set_strip_mute(strip_type, strip_id, mute)
        await self.broadcast({"type": "state_update", "state": self.engine.state})
        return web.json_response({"success": True, "state": self.engine.state})

    async def handle_post_device(self, request):
        data = await request.json()
        kind = data.get("kind")
        target_id = data.get("target_id")
        device_name = data.get("device_name")
        self.engine.set_device(kind, target_id, device_name)
        await self.broadcast({"type": "state_update", "state": self.engine.state})
        return web.json_response({"success": True, "state": self.engine.state})

    async def handle_post_dsp(self, request):
        data = await request.json()
        strip_id = data.get("strip_id")
        key = data.get("key")
        value = data.get("value")
        self.engine.set_dsp(strip_id, key, value)
        return web.json_response({"success": True})

    async def handle_post_move_app(self, request):
        data = await request.json()
        app_id = int(data.get("app_id"))
        strip_id = data.get("strip_id")
        success = self.engine.move_app_to_strip(app_id, strip_id)
        return web.json_response({"success": success})

    async def handle_post_save(self, request):
        success = self.engine.save_config()
        return web.json_response({"success": success})

    async def handle_post_refresh_devices(self, request):
        try:
            hw = self.engine.refresh_hardware_devices()
            defaults = self.engine.get_system_defaults()
            payload = {
                "success": True,
                "hardware": hw,
                "system_defaults": defaults
            }
            await self.broadcast({
                "type": "hardware_update",
                "hardware": hw,
                "system_defaults": defaults
            })
            return web.json_response(payload)
        except Exception as e:
            logger.error(f"Error refreshing devices: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_reset(self, request):
        try:
            full_state = self.engine.soft_restart_audio()
            await self.broadcast({"type": "state_update", "state": self.engine.state})
            return web.json_response({"success": True, "state": full_state})
        except Exception as e:
            logger.error(f"Error restarting audio: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_reset_and_exit(self, request):
        try:
            logger.info("API request: Factory reset and exit Auralis")
            loop = asyncio.get_event_loop()
            loop.call_later(0.5, self.engine.factory_reset_and_exit)
            return web.json_response({
                "success": True,
                "message": "Configurações removidas e Auralis encerrado com sucesso."
            })
        except Exception as e:
            logger.error(f"Error in handle_post_reset_and_exit: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)


    async def handle_get_quality(self, request):
        try:
            return web.json_response({
                "success": True,
                "global_quality": self.engine.state.get("global_quality", {}),
                "outputs": {
                    k: v.get("quality", {}) for k, v in self.engine.state.get("outputs", {}).items()
                },
                "inputs": {
                    k: v.get("quality", {}) for k, v in self.engine.state.get("inputs", {}).items()
                },
                "hardware": self.engine.get_hardware_devices()
            })
        except Exception as e:
            logger.error(f"Error in handle_get_quality: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_quality_device(self, request):
        try:
            data = await request.json()
            target_id = data.get("target_id")
            quality = data.get("quality", {})
            success = self.engine.set_device_quality(target_id, quality)
            await self.broadcast({
                "type": "quality_update",
                "target_id": target_id,
                "quality": quality,
                "state": self.engine.state
            })
            return web.json_response({
                "success": success,
                "state": self.engine.state,
                "hardware": self.engine.get_hardware_devices()
            })
        except Exception as e:
            logger.error(f"Error in handle_post_quality_device: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_quality_global(self, request):
        try:
            data = await request.json()
            success = self.engine.set_global_quality(data)
            await self.broadcast({
                "type": "global_quality_update",
                "global_quality": self.engine.state.get("global_quality", {}),
                "state": self.engine.state
            })
            return web.json_response({
                "success": success,
                "state": self.engine.state,
                "global_quality": self.engine.state.get("global_quality", {}),
                "hardware": self.engine.get_hardware_devices()
            })
        except Exception as e:
            logger.error(f"Error in handle_post_quality_global: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_card_profile(self, request):
        try:
            data = await request.json()
            card = data.get("card")
            profile = data.get("profile")
            success = self.engine.set_card_profile(card, profile)
            hw = self.engine.get_hardware_devices()
            await self.broadcast({"type": "hardware_update", "hardware": hw})
            return web.json_response({"success": success, "hardware": hw})
        except Exception as e:
            logger.error(f"Error in handle_post_card_profile: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_get_defaults(self, request):
        return web.json_response(self.engine.get_system_defaults())

    async def handle_post_set_default(self, request):
        data = await request.json()
        kind = data.get("kind")
        device = data.get("device")
        success = self.engine.set_system_default(kind, device)
        defaults = self.engine.get_system_defaults()
        await self.broadcast({"type": "defaults_update", "defaults": defaults})
        return web.json_response({"success": success, "defaults": defaults})

    async def handle_post_set_auralis_default(self, request):
        data = await request.json() if request.can_read_body else {}
        set_out = data.get("output", True)
        set_inp = data.get("input", True)
        success = self.engine.set_auralis_default(set_out, set_inp)
        defaults = self.engine.get_system_defaults()
        await self.broadcast({"type": "defaults_update", "defaults": defaults})
        return web.json_response({"success": success, "defaults": defaults})

    async def handle_get_network_stream(self, request):
        try:
            status = self.engine.get_network_stream_status()
            return web.json_response({"success": True, "network_stream": status})
        except Exception as e:
            logger.error(f"Error in handle_get_network_stream: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_network_stream(self, request):
        try:
            data = await request.json() if request.can_read_body else {}
            status = self.engine.update_network_stream(data)
            await self.broadcast({
                "type": "network_stream_update",
                "network_stream": status,
                "state": self.engine.state
            })
            return web.json_response({
                "success": not bool(status.get("error")),
                "network_stream": status,
                "state": self.engine.state,
                "error": status.get("error", "")
            })
        except Exception as e:
            logger.error(f"Error in handle_post_network_stream: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_post_toggle_network_stream(self, request):
        try:
            cur_enabled = bool(self.engine.get_network_stream_status().get("enabled", False))
            if cur_enabled:
                status = self.engine.stop_network_stream()
            else:
                status = self.engine.start_network_stream()
            await self.broadcast({
                "type": "network_stream_update",
                "network_stream": status,
                "state": self.engine.state
            })
            return web.json_response({
                "success": not bool(status.get("error")),
                "network_stream": status,
                "state": self.engine.state,
                "error": status.get("error", "")
            })
        except Exception as e:
            logger.error(f"Error in handle_post_toggle_network_stream: {e}")
            return web.json_response({"success": False, "error": str(e)}, status=500)

    async def handle_websocket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.ws_clients.add(ws)

        # Send initial state (with fallback so UI is NEVER empty)
        try:
            full = self.engine.get_full_state()
            full["apps"] = self.engine.get_running_apps()
            await ws.send_json({"type": "init", "data": full})
        except Exception as e:
            logger.error(f"WS init exception: {e}")
            await ws.send_json({
                "type": "init",
                "data": {
                    "state": self.engine.state,
                    "hardware": self.engine.cached_hardware,
                    "peaks": self.engine.peaks,
                    "virtual_strips_def": VIRTUAL_STRIPS,
                    "apps": self.engine.cached_apps
                }
            })

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        action = data.get("action")
                        if action == "set_volume":
                            self.engine.set_strip_volume(
                                data["strip_type"], data["strip_id"], data["volume"]
                            )
                        elif action == "set_route":
                            self.engine.set_route(
                                data["strip_type"], data["strip_id"], data["bus_id"], data["enabled"]
                            )
                            await self.broadcast({"type": "state_update", "state": self.engine.state})
                        elif action == "set_mute":
                            self.engine.set_strip_mute(
                                data["strip_type"], data["strip_id"], data["mute"]
                            )
                            await self.broadcast({"type": "state_update", "state": self.engine.state})
                        elif action == "save_config":
                            self.engine.save_config()
                    except Exception as e:
                        logger.error(f"WS action error: {e}")
                elif msg.type == WSMsgType.ERROR:
                    logger.debug(f"WS closed with exception: {ws.exception()}")
        finally:
            self.ws_clients.remove(ws)

        return ws

    async def broadcast(self, message: dict):
        if not self.ws_clients:
            return
        coros = [ws.send_json(message) for ws in self.ws_clients]
        await asyncio.gather(*coros, return_exceptions=True)

    async def start_peak_broadcast_loop(self):
        counter = 0
        while True:
            try:
                counter += 1
                # Auto-route newly opened audio apps every ~1.5s even when no browser tab is open
                if counter % 30 == 0:
                    moved = self.engine.auto_route_apps()
                    if moved > 0 and self.ws_clients:
                        apps = self.engine.get_running_apps()
                        await self.broadcast({"type": "apps_update", "apps": apps})

                if self.ws_clients:
                    peaks_payload = {"type": "peaks", "peaks": dict(self.engine.peaks)}
                    await self.broadcast(peaks_payload)

                    if counter % 50 == 0:
                        apps = self.engine.get_running_apps()
                        await self.broadcast({"type": "apps_update", "apps": apps})
                        if self.engine.state.get("network_stream", {}).get("enabled"):
                            net_status = self.engine.get_network_stream_status()
                            await self.broadcast({"type": "network_stream_update", "network_stream": net_status})
            except Exception:
                pass
            await asyncio.sleep(0.05)

    async def start(self):
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        await site.start()
        logger.info(f"Auralis server running at http://{self.host}:{self.port}")
        self.meter_task = asyncio.create_task(self.start_peak_broadcast_loop())
