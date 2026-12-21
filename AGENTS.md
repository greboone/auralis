# AGENTS.md — Auralis

Technical guide and safety invariants for coding agents working on **Auralis** (Linux PipeWire audio mixer, virtual cable router, and LAN PCM streamer).

---

## Project Overview & Architecture

Auralis is a Python 3 + vanilla HTML/CSS/JS desktop audio mixer built on top of **PipeWire** (`pipewire-pulse`, `pactl`, `pw-link`, `pw-metadata`, `parec`).

### File Map

| File | Responsibility |
| --- | --- |
| `main.py` | CLI entrypoint (`--host`, `--port`, `--no-browser`, `--no-tray`, `--clean`, `--reset-and-exit`), signal handling, offline fallback on exit. |
| `audio_engine.py` | Core `AudioEngine`: virtual sinks/sources (`VM_*`), PipeWire clock/quantum control, direct `pw-link` + `module-loopback` routing, crash-safe `libpulse` peak meters, native XDG/`media.role` app auto-routing, persistent `config.json` state, and LAN streaming orchestration. |
| `net_streamer.py` | `LowLatencyTCPStreamer`: raw `s16le` PCM TCP server compatible with Android **Simple Protocol Player**, using on-demand `parec`, `TCP_NODELAY`, bounded `SO_SNDBUF`, WMM `IP_TOS`, and frame-aligned non-blocking writes. |
| `server.py` | `AuralisServer` (`aiohttp`): REST API (`/api/*`), WebSocket (`/ws`) broadcasting state/peaks/apps/network updates, and periodic background auto-routing for newly launched audio apps. |
| `tray.py` | `AuralisTray` (GTK3 + `AppIndicator3`): system tray indicator and quick controls. Runs on a separate daemon thread. |
| `static/index.html` | 4-quadrant studio mixer UI (`Q1` Hardware Inputs, `Q2` Master Outputs, `Q3` Virtual Cables, `Q4` System Defaults & App Router) + modals (App Router, DSP, Quality & Buffer, Network Stream). |
| `static/js/app.js` | Frontend state management, WebSocket client, 60 FPS `<canvas>` VU-meters, and REST handlers. |
| `static/css/style.css` | Obsidian dark studio theme and responsive full-viewport 2x2 grid. |
| `run.sh` | Bootstraps `.venv` with `--system-site-packages` (required for system GTK/AppIndicator bindings) and runs `main.py`. |
| `config.json` | Persisted user state (inputs, virtual strips, outputs `A1-A4`/`B1`/`NET`, `global_quality`, `network_stream`, `app_rules`). |

---

## Critical Audio & Concurrency Invariants

**Read these before modifying `audio_engine.py`, `net_streamer.py`, or `server.py`:**

1. **Never pass Python `None` to `libpulse` `stream_set_read_callback` or drop active `ctypes` callbacks (`SIGSEGV` hazard):**
   - In `_meter_loop()`, always use the typed null function pointer `NULL_STREAM_CB = c.PA_STREAM_REQUEST_CB_T(0)`.
   - Never tear down/recreate `pa_stream` handles on mute/unmute (zero the peak in Python instead).
   - Keep all created `PA_STREAM_REQUEST_CB_T` closures alive in `kept_cbs` until `meter_pulse.close()` has finished, or `libffi` will unmap a trampoline still referenced by `pa_mainloop_dispatch()`.
2. **Thread safety on `self.pulse` (`pulsectl`):**
   - `libpulse` `pa_mainloop` is **not** thread-safe. Because `AuralisServer` (asyncio), `AuralisTray` (GTK thread), and startup verification threads all call `AudioEngine`, **every** method touching `self.pulse` must hold `self.lock` (`threading.RLock`).
   - `_meter_loop()` uses its own dedicated `pulsectl.Pulse("auralis-meters")` connection and must never share `self.pulse`.
3. **Startup PipeWire port race:**
   - `pactl load-module module-null-sink` returns asynchronously before PipeWire exposes `:monitor_FL/FR` and `:playback_FL/FR` ports. Always call `_wait_for_virtual_ports()` before `apply_all_routes()`, and call `_sync_initial_audio_states()` so WirePlumber's cached mute/volume state cannot silently mute audio on startup.
4. **Anti-feedback guard & safe `pw-link` cleanup:**
   - Never allow routing into virtual input sinks (`VM_System`, `VM_Game`, `VM_Voice`, `VM_Music`, `VM_Aux`). Only `VM_Broadcast` (`B1`) and `VM_Network` (`NET`) are valid virtual routing destinations.
   - `_unlink_all_vm_pw_links()` must **only** disconnect links targeting `:playback_` ports on hardware sinks (`alsa_output.*`, `bluez_output.*`), `VM_Broadcast:`, or `VM_Network:`. Never unlink `input.VM_Mic_Out:`, `auralis-meters`, `Auralis-NetStream`, OBS, or Discord.
5. **PCM frame alignment in `LowLatencyTCPStreamer`:**
   - Simple Protocol Player expects raw headerless `s16le` PCM (`channels * 2` bytes per frame). Partial TCP writes must drain their frame-aligned remainder before sending a new chunk; dropping mid-frame bytes causes static or swapped L/R channels.
6. **PipeWire clock safety:**
   - Only set `clock.force-quantum` for ultra-low latency (`quantum <= 128`); at `256`+, leave `clock.force-quantum = 0` so USB headsets do not trigger repeated `spa.alsa: follower resync`. Always restore stock PipeWire clock metadata on teardown/reset.
7. **Internal sink IDs (`VM_*`) vs brand name (`Auralis`):**
   - User-facing labels, descriptions, UI text, API paths (`/api/defaults/set_auralis`), classes (`AuralisServer`, `AuralisTray`), and Pulse client names use **Auralis**.
   - Internal PipeWire node names (`VM_System`, `VM_Game`, `VM_Voice`, `VM_Music`, `VM_Aux`, `VM_Broadcast`, `VM_Mic_Out`, `VM_Network`) remain stable so saved `config.json` files and external app routing stay compatible.

---

## Development & Verification Guidelines

- **Python environment:** always use `.venv/bin/python` (created by `./run.sh`).
- **Frontend cache busting:** when editing `static/js/app.js` or `static/css/style.css`, bump the `?v=N` query parameter in `static/index.html`.
- **Language:** UI copy, toasts, tray labels, and `README.md` are in **Brazilian Portuguese (pt-BR)**; code identifiers, docstrings, and logs are in English.
- **Safe testing on a live desktop:**
  - Before running integration tests that create/destroy virtual sinks or call `teardown_virtual_topology()`, check whether a live Auralis instance is already running (`pactl list short sinks` / `ps aux | grep main.py`).
  - Use a temporary copy of `config.json` in `tempfile.mkdtemp()` so tests never overwrite the user's `config.json`.
  - When testing `pw-link` or `LowLatencyTCPStreamer` while Auralis is live, use temporary test sinks (e.g. `VM_Test*`) and unload only those test module IDs in a `finally` block.
- **Minimum verification before finishing edits:**
  ```bash
  .venv/bin/python -m py_compile audio_engine.py net_streamer.py server.py tray.py main.py
  ```
