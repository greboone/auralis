#!/usr/bin/env python3
"""
Main application launcher for Auralis.
Coordinates the audio engine, web server, and system tray indicator.
"""

import os
import sys
import signal
import asyncio
import logging
import argparse
import subprocess

from audio_engine import AudioEngine
from server import AuralisServer
from tray import AuralisTray

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("Auralis")


def main():
    parser = argparse.ArgumentParser(description="Auralis - Audio Mixer & Router for PipeWire")
    parser.add_argument("--host", default="127.0.0.1", help="Server host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Server port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--no-tray", action="store_true", help="Do not show system tray icon")
    parser.add_argument("--clean", action="store_true", help="Unload virtual sinks and exit")
    parser.add_argument("--reset-and-exit", action="store_true", help="Remove all configurations, restore physical audio devices, and exit")
    args = parser.parse_args()

    engine = AudioEngine()

    if args.reset_and_exit:
        logger.info("Removing all Auralis configurations and restoring system audio...")
        engine.factory_reset_and_exit()
        return

    if args.clean:
        logger.info("Cleaning up Auralis virtual audio devices...")
        engine.cleanup_leftover_modules()
        print("Auralis virtual sinks cleaned up successfully.")
        return

    logger.info("Starting Auralis Engine...")
    engine.setup_virtual_topology()
    engine.start_meter_thread()

    server = AuralisServer(engine, host=args.host, port=args.port)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    url = f"http://{args.host}:{args.port}"

    def shutdown(signum=None, frame=None):
        logger.info("Shutting down Auralis (setting up offline fallback)...")
        try:
            engine.teardown_virtual_topology()
            engine.setup_offline_fallback()
            engine.close()
        except Exception as e:
            logger.warning(f"Error during shutdown fallback: {e}")
        os._exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # Initialize System Tray Indicator
    if not args.no_tray:
        tray = AuralisTray(engine, url=url, on_quit=shutdown)
        tray.start()

    # Start web server
    loop.run_until_complete(server.start())

    print("\n" + "=" * 60)
    print(" 🎛️       AURALIS (PIPEWIRE AUDIO ENGINE)       🎛️")
    print("=" * 60)
    print(f" -> Painel Web: {url}")
    print(" -> Ícone na bandeja do sistema (System Tray) ativo!")
    print(" -> Pressione Ctrl+C ou use o menu da bandeja para sair")
    print("=" * 60 + "\n")

    if not args.no_browser:
        try:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    try:
        loop.run_forever()
    except (KeyboardInterrupt, SystemExit):
        shutdown()


if __name__ == "__main__":
    main()
