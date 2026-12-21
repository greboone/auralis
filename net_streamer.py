#!/usr/bin/env python3
"""
Ultra-Low-Latency TCP Raw PCM Audio Streamer for Simple Protocol Player.

Captures audio directly from a PipeWire/PulseAudio source via `parec` with tight
latency parameters (`--latency-msec` / `--process-time-msec`) and streams raw
s16le PCM frames over TCP with `TCP_NODELAY`, bounded `SO_SNDBUF`, and real-time
frame dropping so Wi-Fi jitter never causes cumulative audio drift.
"""

import errno
import logging
import os
import select
import socket
import subprocess
import threading
import time
from typing import Dict, List, Optional

logger = logging.getLogger("LowLatencyTCPStreamer")


class LowLatencyTCPStreamer:
    def __init__(self):
        self._lock = threading.RLock()
        self._running = False
        self._server_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._capture_thread: Optional[threading.Thread] = None
        self._parec_proc: Optional[subprocess.Popen] = None
        self._clients: Dict[socket.socket, str] = {}

        self.port: int = 4711
        self.rate: int = 48000
        self.channels: int = 2
        self.source: str = "VM_Network.monitor"
        self.latency_msec: int = 10
        self.last_error: str = ""

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running and self._server_sock is not None

    def get_clients(self) -> List[str]:
        with self._lock:
            return list(self._clients.values())

    def start(
        self,
        port: int,
        rate: int,
        channels: int,
        source: str,
        latency_msec: int = 10
    ) -> bool:
        self.stop()

        with self._lock:
            self.port = int(port)
            self.rate = int(rate)
            self.channels = int(channels)
            self.source = str(source)
            self.latency_msec = max(5, min(100, int(latency_msec)))
            self.last_error = ""

            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                srv.bind(("0.0.0.0", self.port))
                srv.listen(8)
                srv.settimeout(0.5)
                self._server_sock = srv
                self._running = True
            except OSError as e:
                self.last_error = f"Não foi possível abrir porta TCP {self.port}: {e}"
                logger.error(self.last_error)
                self._server_sock = None
                self._running = False
                return False

            self._accept_thread = threading.Thread(
                target=self._accept_loop,
                name="vm-net-accept",
                daemon=True
            )
            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                name="vm-net-capture",
                daemon=True
            )
            self._accept_thread.start()
            self._capture_thread.start()
            logger.info(
                f"LowLatencyTCPStreamer listening on 0.0.0.0:{self.port} "
                f"({self.rate}Hz, {self.channels}ch, s16le, latency={self.latency_msec}ms, source={self.source})"
            )
            return True

    def stop(self):
        with self._lock:
            self._running = False
            srv = self._server_sock
            self._server_sock = None
            clients = list(self._clients.keys())
            self._clients.clear()
            proc = self._parec_proc
            self._parec_proc = None

        if srv:
            try:
                srv.close()
            except Exception:
                pass
        for c in clients:
            try:
                c.close()
            except Exception:
                pass
        if proc:
            self._terminate_proc(proc)

        for t in (self._accept_thread, self._capture_thread):
            if t and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.5)
        self._accept_thread = None
        self._capture_thread = None

    def _terminate_proc(self, proc: subprocess.Popen):
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _configure_client_socket(self, conn: socket.socket):
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            # Keep TCP send buffer tight (~80-120ms max) to prevent stale audio queuing on Wi-Fi jitter
            bytes_per_sec = self.rate * self.channels * 2
            sndbuf = max(8192, min(32768, int(bytes_per_sec * 0.08)))
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, sndbuf)
        except OSError:
            pass
        try:
            # Mark packets as Expedited Forwarding / Low Delay for Wi-Fi WMM priority
            conn.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0xB8)
        except OSError:
            pass
        conn.setblocking(False)

    def _accept_loop(self):
        while self._running:
            srv = self._server_sock
            if not srv:
                break
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            client_ip = addr[0]
            try:
                self._configure_client_socket(conn)
                with self._lock:
                    if not self._running:
                        conn.close()
                        break
                    self._clients[conn] = client_ip
                logger.info(f"Simple Protocol Player client connected: {client_ip}:{addr[1]}")
            except Exception as e:
                logger.debug(f"Failed to register client {client_ip}: {e}")
                try:
                    conn.close()
                except Exception:
                    pass

    def _drop_client(self, conn: socket.socket):
        with self._lock:
            ip = self._clients.pop(conn, None)
        try:
            conn.close()
        except Exception:
            pass
        if ip:
            logger.info(f"Simple Protocol Player client disconnected: {ip}")

    def _prune_disconnected_clients(self):
        """Detects closed client sockets even while idle."""
        with self._lock:
            conns = list(self._clients.keys())
        if not conns:
            return
        try:
            readable, _, errored = select.select(conns, [], conns, 0.0)
        except Exception:
            return
        for c in set(readable) | set(errored):
            try:
                peek = c.recv(1, socket.MSG_PEEK)
                if peek == b"":
                    self._drop_client(c)
            except BlockingIOError:
                pass
            except OSError:
                self._drop_client(c)

    def _spawn_parec(self) -> Optional[subprocess.Popen]:
        proc_time = max(4, min(self.latency_msec // 2, 10))
        cmd = [
            "parec",
            "--raw",
            "--format=s16le",
            f"--rate={self.rate}",
            f"--channels={self.channels}",
            f"--device={self.source}",
            f"--latency-msec={self.latency_msec}",
            f"--process-time-msec={proc_time}",
            "--client-name=Auralis-NetStream",
            "--stream-name=SimpleProtocol-LowLatency"
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0
            )
            with self._lock:
                self._parec_proc = proc
            return proc
        except Exception as e:
            self.last_error = f"Falha ao iniciar captura parec: {e}"
            logger.error(self.last_error)
            return None

    def _capture_loop(self):
        # Chunk size aligned to frame boundary (channels * 2 bytes per sample)
        frame_bytes = self.channels * 2
        target_ms = max(5, min(self.latency_msec, 20))
        chunk_bytes = int((self.rate * frame_bytes * target_ms) / 1000)
        chunk_bytes = max(frame_bytes * 64, (chunk_bytes // frame_bytes) * frame_bytes)

        while self._running:
            with self._lock:
                has_clients = len(self._clients) > 0

            if not has_clients:
                time.sleep(0.05)
                continue

            proc = self._spawn_parec()
            if not proc or not proc.stdout:
                time.sleep(0.3)
                continue

            stdout_fd = proc.stdout.fileno()
            # Per-client pending remainder to guarantee 100% PCM frame alignment on partial TCP writes
            pending: Dict[socket.socket, memoryview] = {}
            pcm_tail = b""
            try:
                while self._running:
                    with self._lock:
                        conns = list(self._clients.keys())
                    if not conns:
                        break

                    # Clean stale entries in pending
                    for c in list(pending.keys()):
                        if c not in conns:
                            pending.pop(c, None)

                    rlist, _, _ = select.select([stdout_fd], [], [], 0.2)
                    if not rlist:
                        self._prune_disconnected_clients()
                        if proc.poll() is not None:
                            break
                        continue

                    try:
                        raw = os.read(stdout_fd, chunk_bytes)
                    except OSError:
                        break

                    if not raw:
                        break

                    # Ensure every outgoing chunk is strictly frame-aligned (channels * 2 bytes)
                    buf = pcm_tail + raw
                    rem = len(buf) % frame_bytes
                    if rem:
                        pcm_tail = buf[-rem:]
                        data = buf[:-rem]
                    else:
                        pcm_tail = b""
                        data = buf

                    if not data:
                        continue

                    # Broadcast PCM chunk to all connected phones without blocking
                    for conn in conns:
                        try:
                            # If a previous partial send is still draining, finish it first
                            # and skip this new frame (preserves PCM alignment & prevents lag buildup)
                            if conn in pending:
                                view = pending[conn]
                                sent = conn.send(view)
                                if sent == 0:
                                    pending.pop(conn, None)
                                    self._drop_client(conn)
                                elif sent < len(view):
                                    pending[conn] = view[sent:]
                                else:
                                    pending.pop(conn, None)
                                continue

                            sent = conn.send(data)
                            if sent == 0:
                                self._drop_client(conn)
                            elif sent < len(data):
                                pending[conn] = memoryview(data)[sent:]
                        except BlockingIOError:
                            # Client's Wi-Fi buffer is momentarily full -> drop this frame to keep real-time sync
                            pass
                        except OSError as e:
                            if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                                pending.pop(conn, None)
                                self._drop_client(conn)
            finally:
                with self._lock:
                    if self._parec_proc is proc:
                        self._parec_proc = None
                self._terminate_proc(proc)
