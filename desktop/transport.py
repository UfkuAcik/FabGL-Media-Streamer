"""
Dual Transport Layer: Wi-Fi TCP + Bluetooth Classic SPP + USB Serial Control
============================================================================
Supports:
  - Wi-Fi TCP (Port 5555, TCP_NODELAY) with background telemetry & capture RX
  - UDP Auto-Discovery (Port 5556)
  - Bluetooth Classic SPP via BOTH native AF_BLUETOOTH RFCOMM AND virtual COM port
  - USB Serial Control Interface (INFO, MODE WIFI/BT, SET_WIFI, SET_RES, SNAP, REBOOT)
"""

import json
import queue
import select
import socket
import struct
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import serial
import serial.tools.list_ports

from desktop.protocol import (
    CTRL_MOVE_SCREEN,
    CTRL_SET_MODE,
    CTRL_SET_OSD,
    CTRL_SET_RES,
    CTRL_SET_VOLUME,
    HEADER_SIZE,
    MODE_BT,
    MODE_WIFI,
    PKT_CAPTURE_RESP,
    PKT_TELEMETRY,
    PROTOCOL_MAGIC,
    TCP_STREAM_PORT,
    TelemetryData,
    UDP_AUDIO_PORT,
    UDP_DISCOVER_PORT,
    pack_capture_req,
    pack_control_packet,
    pack_reset_packet,
    parse_telemetry,
    unpack_header,
)


def _read_exact_sock(sock: socket.socket, count: int, stop_event: threading.Event) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < count and not stop_event.is_set():
        try:
            rlist, _, _ = select.select([sock], [], [], 0.25)
            if not rlist:
                continue
            chunk = sock.recv(count - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        except socket.timeout:
            continue
        except OSError:
            return None
        except Exception:
            return None
    return bytes(buf) if len(buf) == count else None


def discover_wifi_devices(timeout: float = 1.2) -> List[Dict]:
    """Broadcast UDP discovery probe on port 5556 and collect ESP32 responses."""
    found: Dict[str, Dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        targets = {"255.255.255.255", "192.168.1.255"}
        try:
            hostname = socket.gethostname()
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                ip = info[4][0]
                if "." in ip and not ip.startswith("127."):
                    parts = ip.split(".")
                    targets.add(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
        except Exception:
            pass

        for t in targets:
            try:
                sock.sendto(b"FGL_DISCOVER", (t, UDP_DISCOVER_PORT))
            except Exception:
                pass

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(1024)
                txt = data.decode("utf-8", errors="ignore").strip()
                obj = json.loads(txt)
                ip = obj.get("ip", addr[0])
                found[ip] = obj
            except socket.timeout:
                continue
            except Exception:
                continue
    finally:
        sock.close()
    return list(found.values())


def list_serial_ports() -> List[Dict]:
    """List USB-Serial COM ports, marking likely ESP32 adapters first."""
    out = []
    for p in serial.tools.list_ports.comports():
        desc = p.description or ""
        hwid = p.hwid or ""
        is_bt = "BTHENUM" in hwid.upper() or "BLUETOOTH" in desc.upper()
        is_esp = any(k in desc.upper() or k in hwid.upper() for k in ("CH340", "CP210", "FTDI", "1A86:7523", "10C4:EA60", "303A:"))
        out.append({
            "device": p.device,
            "description": desc,
            "hwid": hwid,
            "is_bt": is_bt,
            "is_esp_usb": is_esp and not is_bt,
        })
    out.sort(key=lambda x: (not x["is_esp_usb"], x["is_bt"], x["device"]))
    return out


def list_bt_targets() -> List[Dict]:
    """List Bluetooth Classic SPP targets: virtual COM ports + Windows paired devices (MAC)."""
    targets: List[Dict] = []
    # 1. Windows BT paired devices via PowerShell/CIM (best for direct AF_BLUETOOTH RFCOMM!)
    try:
        import subprocess
        ps_cmd = (
            "Get-PnpDevice -Class Bluetooth -Status OK -ErrorAction SilentlyContinue | "
            "Where-Object { $_.InstanceId -match 'DEV_([0-9A-F]{12})' } | "
            "Select-Object FriendlyName, InstanceId | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=4.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.stdout.strip():
            raw = json.loads(res.stdout)
            if isinstance(raw, dict):
                raw = [raw]
            for item in raw:
                inst = item.get("InstanceId", "")
                name = item.get("FriendlyName", "BT Device")
                import re
                m = re.search(r"DEV_([0-9A-F]{12})", inst.upper())
                if m:
                    hx = m.group(1)
                    mac = ":".join(hx[i:i + 2] for i in range(0, 12, 2))
                    targets.append({
                        "kind": "rfcomm",
                        "target": mac,
                        "label": f"{name} ({mac})",
                        "is_fabgl": "FABGL" in name.upper(),
                    })
    except Exception:
        pass

    # 2. Outgoing Bluetooth virtual COM ports
    for p in list_serial_ports():
        if p["is_bt"] and "000000000000" not in p["hwid"]:
            targets.append({
                "kind": "com",
                "target": p["device"],
                "label": f"BT Serial {p['device']} ({p['description'][:28]})",
                "is_fabgl": False,
            })

    targets.sort(key=lambda x: (not x["is_fabgl"], x["kind"] != "rfcomm", x["label"]))
    return targets


class SerialDeviceHelper:
    """USB Serial control helper (INFO, MODE WIFI/BT, SET_WIFI, SET_RES, SNAP, REBOOT)."""

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 2.0):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout

    def _open(self) -> serial.Serial:
        s = serial.Serial()
        s.port = self.port
        s.baudrate = self.baudrate
        s.timeout = self.timeout
        s.dtr = False
        s.rts = False
        s.open()
        return s

    def send_command(self, cmd: str, wait_prefix: str = "", timeout: float = 3.0) -> str:
        with self._open() as s:
            s.reset_input_buffer()
            s.write((cmd.strip() + "\n").encode("utf-8"))
            s.flush()
            deadline = time.time() + timeout
            lines = []
            while time.time() < deadline:
                line = s.readline().decode("utf-8", errors="replace").strip()
                if not line:
                    if lines and not wait_prefix:
                        break
                    continue
                lines.append(line)
                if wait_prefix and line.startswith(wait_prefix):
                    return line
            return "\n".join(lines)

    def get_info(self) -> Optional[Dict]:
        try:
            resp = self.send_command("INFO", wait_prefix="{", timeout=2.5)
            if resp.startswith("{"):
                return json.loads(resp)
        except Exception:
            pass
        return None

    def set_mode(self, mode: int) -> bool:
        try:
            cmd = "MODE BT" if mode == MODE_BT else "MODE WIFI"
            self.send_command(cmd, wait_prefix="OK", timeout=2.0)
            return True
        except Exception:
            return False

    def set_wifi(self, ssid: str, password: str) -> bool:
        try:
            cmd = f"SET_WIFI {ssid}\t{password}"
            resp = self.send_command(cmd, wait_prefix="OK", timeout=2.5)
            return "OK" in resp
        except Exception:
            return False

    def set_resolution(self, width: int, height: int) -> bool:
        try:
            resp = self.send_command(f"SET_RES {width} {height}", wait_prefix="OK", timeout=3.0)
            return "OK" in resp
        except Exception:
            return False

    def capture_snapshot(self, timeout: float = 6.0) -> Optional[Tuple[int, int, bytes]]:
        """Capture live VGA framebuffer over USB Serial via SNAP command."""
        try:
            with self._open() as s:
                s.reset_input_buffer()
                s.write(b"SNAP\n")
                s.flush()
                deadline = time.time() + timeout
                w = h = length = 0
                while time.time() < deadline:
                    line = s.readline().decode("utf-8", errors="replace").strip()
                    if line.startswith("SNAP_BEGIN "):
                        parts = line.split()
                        if len(parts) == 4:
                            w, h, length = int(parts[1]), int(parts[2]), int(parts[3])
                            break
                if length <= 0:
                    return None
                buf = bytearray()
                while len(buf) < length and time.time() < deadline:
                    chunk = s.read(min(4096, length - len(buf)))
                    if chunk:
                        buf.extend(chunk)
                if len(buf) == length:
                    return w, h, bytes(buf)
        except Exception:
            pass
        return None


class StreamTransport:
    """Unified thread-safe transport for Wi-Fi TCP and Bluetooth Classic SPP."""

    def __init__(self):
        self.mode: int = MODE_WIFI
        self.is_connected: bool = False
        self.endpoint_label: str = ""

        self._sock: Optional[socket.socket] = None
        self._audio_udp_sock: Optional[socket.socket] = None
        self._target_ip: str = ""
        self._ser: Optional[serial.Serial] = None
        self._tx_lock = threading.Lock()
        self._rx_thread: Optional[threading.Thread] = None
        self._stop_rx = threading.Event()

        # Stats
        self.bytes_sent = 0
        self.raw_equiv_bytes = 0
        self.frames_sent = 0
        self.tx_fps = 0.0
        self.bitrate_kbps = 0.0
        self.compression_ratio = 1.0
        self.last_codec = "-"
        self._stat_t0 = time.time()
        self._stat_bytes = 0
        self._stat_raw = 0
        self._stat_frames = 0

        # Received telemetry & captures
        self.telemetry = TelemetryData()
        self._capture_queue: queue.Queue = queue.Queue(maxsize=4)
        self.on_disconnect: Optional[Callable[[str], None]] = None

    def connect_wifi(self, ip: str, port: int = TCP_STREAM_PORT, timeout: float = 3.5) -> bool:
        self.disconnect()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 * 1024)
            s.settimeout(timeout)
            s.connect((ip, port))
            # Keep a generous sendall() timeout so Wi-Fi jitter spikes never drop the stream!
            # The RX loop uses select.select() with 0.25s timeout for clean shutdown.
            s.settimeout(10.0)
            self._sock = s
            self._target_ip = ip
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            except Exception:
                pass
            self._audio_udp_sock = udp
            self.mode = MODE_WIFI
            self.is_connected = True
            self.endpoint_label = f"Wi-Fi {ip}:{port}"
            self._reset_stats()
            self._start_rx_thread()
            return True
        except Exception:
            self._sock = None
            self.is_connected = False
            return False

    def connect_bluetooth_rfcomm(self, mac: str, channel: int = 1, timeout: float = 6.0) -> Tuple[bool, str]:
        self.disconnect()
        if not hasattr(socket, "AF_BLUETOOTH"):
            return False, "Python socket.AF_BLUETOOTH not available on this OS"
        try:
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            s.settimeout(timeout)
            s.connect((mac, channel))
            s.settimeout(10.0)
            self._sock = s
            self.mode = MODE_BT
            self.is_connected = True
            self.endpoint_label = f"BT RFCOMM {mac}"
            self._reset_stats()
            self._start_rx_thread()
            return True, f"Connected via Bluetooth RFCOMM to {mac}"
        except Exception as e:
            self._sock = None
            self.is_connected = False
            return False, f"BT RFCOMM failed: {e}"

    def connect_bluetooth_com(self, com_port: str, baudrate: int = 921600, timeout: float = 3.0) -> Tuple[bool, str]:
        self.disconnect()
        try:
            ser = serial.Serial(com_port, baudrate=baudrate, timeout=0.25, write_timeout=4.0)
            self._ser = ser
            self.mode = MODE_BT
            self.is_connected = True
            self.endpoint_label = f"BT SPP {com_port}"
            self._reset_stats()
            self._start_rx_thread()
            return True, f"Connected via Bluetooth Serial {com_port}"
        except Exception as e:
            self._ser = None
            self.is_connected = False
            return False, f"BT COM failed: {e}"

    def _reset_stats(self):
        self.bytes_sent = 0
        self.raw_equiv_bytes = 0
        self.frames_sent = 0
        self._stat_t0 = time.time()
        self._stat_bytes = 0
        self._stat_raw = 0
        self._stat_frames = 0
        self.telemetry = TelemetryData(transport_mode=self.mode)
        while not self._capture_queue.empty():
            try:
                self._capture_queue.get_nowait()
            except Exception:
                break

    def _start_rx_thread(self):
        self._stop_rx.clear()
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx_thread.start()

    def _rx_read_exact(self, n: int) -> Optional[bytes]:
        if self._sock is not None:
            return _read_exact_sock(self._sock, n, self._stop_rx)
        if self._ser is not None:
            buf = bytearray()
            while len(buf) < n and not self._stop_rx.is_set():
                try:
                    c = self._ser.read(n - len(buf))
                    if c:
                        buf.extend(c)
                except Exception:
                    return None
            return bytes(buf) if len(buf) == n else None
        return None

    def _rx_loop(self):
        while not self._stop_rx.is_set() and self.is_connected:
            hdr_b = self._rx_read_exact(HEADER_SIZE)
            if hdr_b is None:
                break
            magic, ptype, flags, p1, p2, plen = unpack_header(hdr_b)
            if magic != PROTOCOL_MAGIC:
                # Try to resync gently
                continue
            payload = self._rx_read_exact(plen) if plen > 0 else b""
            if plen > 0 and payload is None:
                break

            if ptype == PKT_TELEMETRY:
                self.telemetry = parse_telemetry(payload)
            elif ptype == PKT_CAPTURE_RESP:
                try:
                    self._capture_queue.put_nowait((p1, p2, payload))
                except queue.Full:
                    pass

        was_conn = self.is_connected
        if was_conn and not self._stop_rx.is_set():
            self.disconnect()
            if self.on_disconnect:
                self.on_disconnect("Remote device disconnected")

    def send_raw(self, data: bytes) -> bool:
        if not self.is_connected or not data:
            return False
        try:
            with self._tx_lock:
                if self._sock is not None:
                    self._sock.sendall(data)
                elif self._ser is not None:
                    self._ser.write(data)
                else:
                    return False
            n = len(data)
            self.bytes_sent += n
            self._stat_bytes += n
            self._update_stats()
            return True
        except Exception:
            self.disconnect()
            return False

    def send_audio(self, data: bytes) -> bool:
        """
        Send audio packet over dedicated UDP :5557 in Wi-Fi mode (zero head-of-line
        blocking behind TCP video frames!), falling back to in-band SPP in Bluetooth mode.
        """
        if not self.is_connected or not data:
            return False
        if self.mode == MODE_WIFI and self._audio_udp_sock is not None and self._target_ip:
            try:
                self._audio_udp_sock.sendto(data, (self._target_ip, UDP_AUDIO_PORT))
                n = len(data)
                self.bytes_sent += n
                self._stat_bytes += n
                return True
            except Exception:
                return False
        return self.send_raw(data)

    def send_media_frame(
        self,
        video_pkt: Optional[bytes],
        audio_pkt: Optional[bytes],
        raw_video_bytes: int = 0,
        codec_name: str = "-",
    ) -> bool:
        if not self.is_connected:
            return False
        buf = bytearray()
        if audio_pkt:
            buf.extend(audio_pkt)
        if video_pkt:
            buf.extend(video_pkt)
        if not buf:
            return True
        ok = self.send_raw(bytes(buf))
        if ok and video_pkt:
            self.frames_sent += 1
            self._stat_frames += 1
            self._stat_raw += max(raw_video_bytes, len(video_pkt))
            self.raw_equiv_bytes += max(raw_video_bytes, len(video_pkt))
            self.last_codec = codec_name
        return ok

    def send_control(self, subcmd: int, param1: int = 0, param2: int = 0) -> bool:
        return self.send_raw(pack_control_packet(subcmd, param1, param2))

    def set_osd(self, enabled: bool) -> bool:
        return self.send_control(CTRL_SET_OSD, 1 if enabled else 0, 0)

    def set_resolution(self, width: int, height: int) -> bool:
        return self.send_control(CTRL_SET_RES, width, height)

    def set_board_mode(self, mode: int) -> bool:
        return self.send_control(CTRL_SET_MODE, mode, 0)

    def set_hw_volume(self, scale_0_256: int) -> bool:
        return self.send_control(CTRL_SET_VOLUME, max(0, min(256, scale_0_256)), 0)

    def set_screen_offset(self, ox: int, oy: int = 0) -> bool:
        """Set absolute VGA horizontal/vertical offset (persisted in ESP32 NVS)."""
        return self.send_control(CTRL_MOVE_SCREEN, int(ox) & 0xFFFF, int(oy) & 0xFFFF)

    def move_screen(self, dx: int, dy: int = 0) -> bool:
        return self.set_screen_offset(dx, dy)

    def send_reset(self) -> bool:
        return self.send_raw(pack_reset_packet())

    def capture_framebuffer(self, timeout: float = 4.0) -> Optional[Tuple[int, int, bytes]]:
        if not self.is_connected:
            return None
        while not self._capture_queue.empty():
            try:
                self._capture_queue.get_nowait()
            except Exception:
                break
        if not self.send_raw(pack_capture_req()):
            return None
        try:
            return self._capture_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _update_stats(self):
        now = time.time()
        elapsed = now - self._stat_t0
        if elapsed >= 0.5:
            self.tx_fps = self._stat_frames / elapsed
            self.bitrate_kbps = (self._stat_bytes * 8.0 / 1024.0) / elapsed
            if self._stat_bytes > 0 and self._stat_raw > 0:
                self.compression_ratio = self._stat_raw / max(self._stat_bytes, 1)
            self._stat_frames = 0
            self._stat_bytes = 0
            self._stat_raw = 0
            self._stat_t0 = now

    def disconnect(self):
        self._stop_rx.set()
        self.is_connected = False
        with self._tx_lock:
            if self._sock is not None:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
            if self._audio_udp_sock is not None:
                try:
                    self._audio_udp_sock.close()
                except Exception:
                    pass
                self._audio_udp_sock = None
            self._target_ip = ""
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
