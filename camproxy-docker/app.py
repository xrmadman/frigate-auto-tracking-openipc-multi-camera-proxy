from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse
import base64
import datetime
import json
import os
import queue
import re
import signal
import threading
import time
import urllib.request

import yaml


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_FILE = os.path.join(DATA_DIR, "cameras.yaml")

DEFAULTS = {
    "listen_host": "0.0.0.0",
    "enabled": True,
    "preset_name": "parking",
    "motor_backend": "run.cgi",
    "pan_min": 0,
    "pan_max": 615,
    "pan_center": 307,
    "tilt_min": 0,
    "tilt_max": 180,
    "tilt_center": 140,
    "rel_deadband": 0.05,
    "rel_pan_scale": 100,
    "rel_tilt_scale": 70,
    "rel_pan_max_step": 60,
    "rel_tilt_max_step": 45,
    "cont_pan_step": 25,
    "cont_tilt_step": 15,
    "default_speed": 10,
    "abs_chunk_pan": 40,
    "abs_chunk_tilt": 20,
    "command_timeout": 10.0,
    "home_timeout": 180.0,
    "parking_strategy": "direct",
    "log_level": "info",
    "invert_pan": False,
    "invert_tilt": False,
}

RUNTIMES: list["CameraRuntime"] = []
SHUTDOWN = threading.Event()


def log(camera: str, message: str) -> None:
    print(f"[{camera}] {message}", flush=True)


def utc_iso() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def clamp(value: float | int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(float(value)))))


def safe_int(value: Any, default: int) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def safe_float(value: Any, default: float) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return default


def safe_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def extract_float(data: str, attr: str, default: float = 0.0) -> float:
    match = re.search(rf'{attr}="([-0-9.]+)"', data)
    if not match:
        return default
    try:
        return float(match.group(1))
    except ValueError:
        return default


def extract_pantilt_from_block(data: str, block: str) -> tuple[float, float]:
    match = re.search(
        rf'<[^>]*{block}[^>]*>.*?<[^>]*PanTilt[^>]*\sx="([-0-9.]+)"\sy="([-0-9.]+)"',
        data,
        re.S,
    )
    if not match:
        return 0.0, 0.0
    return float(match.group(1)), float(match.group(2))


def extract_preset_token(data: str, default: str = "1") -> str:
    patterns = [
        r"<[^>]*PresetToken[^>]*>([^<]+)</[^>]*PresetToken>",
        r'PresetToken="([^"]+)"',
        r'token="PresetToken_([^"]+)"',
        r'token="([^"]+)"',
    ]
    for pattern in patterns:
        match = re.search(pattern, data)
        if match:
            return match.group(1).strip()
    return default


@dataclass
class CameraConfig:
    name: str
    camera_ip: str
    camera_user: str
    camera_pass: str
    proxy_ip: str
    listen_port: int
    listen_host: str
    enabled: bool
    preset_name: str
    motor_backend: str
    pan_min: int
    pan_max: int
    pan_center: int
    tilt_min: int
    tilt_max: int
    tilt_center: int
    rel_deadband: float
    rel_pan_scale: int
    rel_tilt_scale: int
    rel_pan_max_step: int
    rel_tilt_max_step: int
    cont_pan_step: int
    cont_tilt_step: int
    default_speed: int
    abs_chunk_pan: int
    abs_chunk_tilt: int
    command_timeout: float
    home_timeout: float
    parking_strategy: str
    log_level: str
    invert_pan: bool
    invert_tilt: bool

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CameraConfig":
        data = dict(DEFAULTS)
        data.update(raw or {})
        return cls(
            name=str(data["name"]).strip(),
            camera_ip=str(data["camera_ip"]).strip(),
            camera_user=str(data["camera_user"]).strip() or "root",
            camera_pass=str(data["camera_pass"]).strip(),
            proxy_ip=str(data["proxy_ip"]).strip(),
            listen_port=safe_int(data["listen_port"], 8899),
            listen_host=str(data["listen_host"]).strip() or "0.0.0.0",
            enabled=safe_bool(data["enabled"], True),
            preset_name=str(data["preset_name"]).strip() or "parking",
            motor_backend=str(data["motor_backend"]).strip() or "run.cgi",
            pan_min=safe_int(data["pan_min"], 0),
            pan_max=safe_int(data["pan_max"], 615),
            pan_center=safe_int(data["pan_center"], 307),
            tilt_min=safe_int(data["tilt_min"], 0),
            tilt_max=safe_int(data["tilt_max"], 180),
            tilt_center=safe_int(data["tilt_center"], 140),
            rel_deadband=safe_float(data["rel_deadband"], 0.05),
            rel_pan_scale=safe_int(data["rel_pan_scale"], 100),
            rel_tilt_scale=safe_int(data["rel_tilt_scale"], 70),
            rel_pan_max_step=safe_int(data["rel_pan_max_step"], 60),
            rel_tilt_max_step=safe_int(data["rel_tilt_max_step"], 45),
            cont_pan_step=safe_int(data["cont_pan_step"], 25),
            cont_tilt_step=safe_int(data["cont_tilt_step"], 15),
            default_speed=safe_int(data["default_speed"], 10),
            abs_chunk_pan=safe_int(data["abs_chunk_pan"], 40),
            abs_chunk_tilt=safe_int(data["abs_chunk_tilt"], 20),
            command_timeout=safe_float(data["command_timeout"], 10.0),
            home_timeout=safe_float(data["home_timeout"], 180.0),
            parking_strategy=str(data["parking_strategy"]).strip() or "direct",
            log_level=str(data["log_level"]).strip() or "info",
            invert_pan=safe_bool(data["invert_pan"], False),
            invert_tilt=safe_bool(data["invert_tilt"], False),
        )


@dataclass
class CameraState:
    x: int
    y: int
    moving: bool = False
    last_cmd: str = ""
    last_error: str = ""
    last_real_sync: float = 0.0
    last_status_raw: str = ""


class CameraRuntime:
    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.state = CameraState(x=cfg.pan_center, y=cfg.tilt_center)
        self.state_lock = threading.RLock()
        self.motion_lock = threading.RLock()
        self.cmd_queue: queue.Queue[str] = queue.Queue(maxsize=1)
        self.worker = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker.start()
        self.server = ThreadingHTTPServer((cfg.listen_host, cfg.listen_port), self._make_handler())
        self.server.daemon_threads = True
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self.server_thread.start()
        log(self.cfg.name, f"listening on {self.cfg.listen_host}:{self.cfg.listen_port}")

    def stop(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass

    def _worker_loop(self) -> None:
        while not SHUTDOWN.is_set():
            try:
                cmd = self.cmd_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            acquired_motion = False
            try:
                if not self.motion_lock.acquire(blocking=False):
                    log(self.cfg.name, f"dropping queued cmd while busy: {cmd}")
                    continue
                acquired_motion = True
                with self.state_lock:
                    self.state.last_cmd = cmd
                    self.state.moving = True
                timeout = self.cfg.command_timeout
                if (
                    "--preset-go" in cmd
                    or "--absolute" in cmd
                    or "--center" in cmd
                    or "--home" in cmd
                ):
                    timeout = max(timeout, self.cfg.home_timeout)
                self.run_camera_cmd(cmd, timeout=timeout)
                self.get_real_xy()
            except Exception as exc:
                with self.state_lock:
                    self.state.last_error = str(exc)
                log(self.cfg.name, f"worker error: {exc}")
            finally:
                if acquired_motion:
                    self.motion_lock.release()
                with self.state_lock:
                    self.state.moving = False
                self.cmd_queue.task_done()

    def run_camera_cmd(self, cmd: str, timeout: Optional[float] = None) -> str:
        if self.cfg.motor_backend != "run.cgi":
            raise RuntimeError(f"unsupported motor backend: {self.cfg.motor_backend}")

        if self.cfg.log_level in {"debug", "trace"} or cmd.startswith("gpio-motors"):
            log(self.cfg.name, f"camera cmd: {cmd}")

        encoded = base64.b64encode(cmd.encode("utf-8")).decode("ascii")
        url = f"http://{self.cfg.camera_ip}/cgi-bin/j/run.cgi?web={encoded}"

        auth = base64.b64encode(
            f"{self.cfg.camera_user}:{self.cfg.camera_pass}".encode("utf-8")
        ).decode("ascii")
        req = urllib.request.Request(url)
        req.add_header("Authorization", f"Basic {auth}")

        with urllib.request.urlopen(req, timeout=timeout or self.cfg.command_timeout) as response:
            html = response.read().decode(errors="ignore")

        text = re.sub(r"<[^>]+>", "", html)
        text = text.replace("\r", "")
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        lines = [line for line in lines if not line.startswith("root@") and not line.startswith("#")]
        return "\n".join(lines)

    def queue_cmd(self, cmd: str) -> None:
        try:
            while not self.cmd_queue.empty():
                self.cmd_queue.get_nowait()
                self.cmd_queue.task_done()
        except Exception:
            pass
        try:
            self.cmd_queue.put_nowait(cmd)
        except queue.Full:
            pass

    def parse_status_output(self, output: str) -> tuple[int, int, bool] | None:
        match = re.search(r"\{.*\}", output, re.S)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
            return (
                clamp(data.get("x", self.cfg.pan_center), self.cfg.pan_min, self.cfg.pan_max),
                clamp(data.get("y", self.cfg.tilt_center), self.cfg.tilt_min, self.cfg.tilt_max),
                bool(data.get("moving", False)),
            )
        except Exception:
            return None

    def parse_xy_file(self, output: str) -> tuple[int, int] | None:
        mx = re.search(r"(^|\n)X=(\d+)(\n|$)", output)
        my = re.search(r"(^|\n)Y=(\d+)(\n|$)", output)
        if not mx or not my:
            return None
        return (
            clamp(mx.group(2), self.cfg.pan_min, self.cfg.pan_max),
            clamp(my.group(2), self.cfg.tilt_min, self.cfg.tilt_max),
        )

    def get_real_xy(self) -> tuple[int, int]:
        try:
            output = self.run_camera_cmd("gpio-motors --status", timeout=3.0)
            parsed = self.parse_status_output(output)
            if parsed is not None:
                x, y, moving = parsed
                with self.state_lock:
                    self.state.x = x
                    self.state.y = y
                    self.state.moving = moving
                    self.state.last_real_sync = time.time()
                    self.state.last_status_raw = output
                return x, y
        except Exception as exc:
            with self.state_lock:
                self.state.last_error = str(exc)

        with self.state_lock:
            return self.state.x, self.state.y

    def get_status_xy(self) -> tuple[int, int, bool]:
        if self.motion_lock.acquire(blocking=False):
            try:
                x, y = self.get_real_xy()
                with self.state_lock:
                    return x, y, self.state.moving
            finally:
                self.motion_lock.release()

        with self.state_lock:
            return self.state.x, self.state.y, True

    def read_parking_xy(self) -> tuple[int, int] | None:
        paths = [
            f"/etc/gpio-motors-presets/{self.cfg.preset_name}",
            "/etc/gpio-motors-presets/1",
        ]
        for path in paths:
            try:
                output = self.run_camera_cmd(f"cat {path}", timeout=3.0)
                parsed = self.parse_xy_file(output)
                if parsed is not None:
                    return parsed
            except Exception:
                continue
        return None

    def set_parking(self) -> str:
        return self.run_camera_cmd(f"gpio-motors --preset-set {self.cfg.preset_name}", timeout=5.0)

    def goto_parking(self) -> None:
        log(
            self.cfg.name,
            f"goto parking strategy={self.cfg.parking_strategy} speed={self.cfg.default_speed}",
        )
        if self.cfg.parking_strategy == "home_then_preset":
            def worker() -> None:
                self.calibrate_home_blocking()
                self.run_camera_cmd(
                    f"gpio-motors --preset-go {self.cfg.preset_name} {self.cfg.default_speed}",
                    timeout=max(30.0, self.cfg.command_timeout),
                )
                self.get_real_xy()
            threading.Thread(target=worker, daemon=True).start()
            return

        if self.cfg.parking_strategy == "chunked":
            def worker() -> None:
                if not self.motion_lock.acquire(blocking=False):
                    log(self.cfg.name, "ignoring parking request while motion is active")
                    return
                with self.state_lock:
                    self.state.last_cmd = f"chunked parking {self.cfg.preset_name} speed {self.cfg.default_speed}"
                    self.state.moving = True
                    self.state.last_error = ""
                try:
                    parking = self.read_parking_xy()
                    if parking is None:
                        raise RuntimeError(f"parking preset not found: {self.cfg.preset_name}")
                    log(self.cfg.name, f"chunked parking target=({parking[0]},{parking[1]})")
                    self.goto_xy_chunked(parking[0], parking[1], self.cfg.default_speed)
                except Exception as exc:
                    with self.state_lock:
                        self.state.last_error = str(exc)
                    log(self.cfg.name, f"parking error: {exc}")
                finally:
                    self.get_real_xy()
                    with self.state_lock:
                        self.state.moving = False
                    self.motion_lock.release()

            threading.Thread(target=worker, daemon=True).start()
            return

        self.queue_cmd(f"gpio-motors --preset-go {self.cfg.preset_name} {self.cfg.default_speed}")

    def calibrate_home_blocking(self) -> None:
        if not self.motion_lock.acquire(blocking=False):
            log(self.cfg.name, "ignoring home request while motion is active")
            return
        with self.state_lock:
            self.state.moving = True
        try:
            self.run_camera_cmd(
                "nohup sh -c 'gpio-motors --home; gpio-motors --off' "
                ">/tmp/gpio-motors-home.log 2>&1 &",
                timeout=max(5.0, self.cfg.command_timeout),
            )

            deadline = time.time() + self.cfg.home_timeout
            while time.time() < deadline:
                x, y = self.get_real_xy()
                with self.state_lock:
                    moving = self.state.moving
                if not moving and x == self.cfg.pan_center and y == self.cfg.tilt_center:
                    break
                time.sleep(3)
        finally:
            with self.state_lock:
                self.state.moving = False
            self.motion_lock.release()

    def calibrate_home_async(self) -> None:
        threading.Thread(target=self.calibrate_home_blocking, daemon=True).start()

    def norm_pan(self, x: int) -> float:
        return round((float(x) / float(self.cfg.pan_max)) * 2.0 - 1.0, 4)

    def norm_tilt(self, y: int) -> float:
        return round(1.0 - (float(y) / float(self.cfg.tilt_max)) * 2.0, 4)

    def denorm_pan(self, x: float) -> int:
        if self.cfg.invert_pan:
            x = -float(x)
        return clamp(((float(x) + 1.0) / 2.0) * self.cfg.pan_max, self.cfg.pan_min, self.cfg.pan_max)

    def denorm_tilt(self, y: float) -> int:
        if self.cfg.invert_tilt:
            y = -float(y)
        return clamp(((1.0 - float(y)) / 2.0) * self.cfg.tilt_max, self.cfg.tilt_min, self.cfg.tilt_max)

    def goto_xy_chunked(self, target_x: int, target_y: int, speed: Optional[int] = None) -> None:
        if not self.motion_lock.acquire(blocking=False):
            log(self.cfg.name, "ignoring absolute/chunked move while motion is active")
            return
        speed = speed or self.cfg.default_speed
        try:
            target_x = clamp(target_x, self.cfg.pan_min, self.cfg.pan_max)
            target_y = clamp(target_y, self.cfg.tilt_min, self.cfg.tilt_max)

            current_x, current_y = self.get_real_xy()

            for _ in range(80):
                dx = target_x - current_x
                dy = target_y - current_y
                if dx == 0 and dy == 0:
                    break

                step_x = clamp(dx, -self.cfg.abs_chunk_pan, self.cfg.abs_chunk_pan)
                step_y = clamp(dy, -self.cfg.abs_chunk_tilt, self.cfg.abs_chunk_tilt)

                log(
                    self.cfg.name,
                    f"chunk move current=({current_x},{current_y}) target=({target_x},{target_y}) step=({step_x},{step_y})",
                )
                self.run_camera_cmd(
                    f"gpio-motors {step_x} {step_y} {speed}",
                    timeout=max(15.0, self.cfg.command_timeout),
                )

                current_x, current_y = self.get_real_xy()
                with self.state_lock:
                    self.state.x = current_x
                    self.state.y = current_y

            self.get_real_xy()
        finally:
            self.motion_lock.release()

    def soap(self, body: str) -> bytes:
        return f'''<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
 xmlns:wsa="http://www.w3.org/2005/08/addressing"
 xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
 xmlns:trt="http://www.onvif.org/ver10/media/wsdl"
 xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"
 xmlns:tt="http://www.onvif.org/ver10/schema">
<s:Body>
{body}
</s:Body>
</s:Envelope>'''.encode("utf-8")

    def response_xml(self, name: str) -> str:
        return f"<tptz:{name}Response/>"

    def build_presets_response(self) -> str:
        parking = self.read_parking_xy() or (self.cfg.pan_center, self.cfg.tilt_center)
        px, py = parking
        return f'''
<tptz:GetPresetsResponse>
<tptz:Preset token="1">
<tt:Name>{self.cfg.preset_name}</tt:Name>
<tt:PTZPosition>
<tt:PanTilt x="{self.norm_pan(px)}" y="{self.norm_tilt(py)}" space="http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace"/>
<tt:Zoom x="0.0" space="http://www.onvif.org/ver10/tptz/ZoomSpaces/PositionGenericSpace"/>
</tt:PTZPosition>
</tptz:Preset>
<tptz:Preset token="home">
<tt:Name>home</tt:Name>
<tt:PTZPosition>
<tt:PanTilt x="{self.norm_pan(self.cfg.pan_center)}" y="{self.norm_tilt(self.cfg.tilt_center)}" space="http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace"/>
<tt:Zoom x="0.0" space="http://www.onvif.org/ver10/tptz/ZoomSpaces/PositionGenericSpace"/>
</tt:PTZPosition>
</tptz:Preset>
</tptz:GetPresetsResponse>'''.strip()

    def _make_handler(self):
        runtime = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"OpenIPC-ONVIF-PTZ/{runtime.cfg.name}"

            def log_message(self, fmt: str, *args) -> None:
                log(runtime.cfg.name, fmt % args)

            def send_text(self, text: str, code: int = 200) -> None:
                data = text.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def send_json(self, payload: dict[str, Any], code: int = 200) -> None:
                data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def send_soap(self, body: str) -> None:
                data = runtime.soap(body)
                self.send_response(200)
                self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                try:
                    if path in ("/", "/health"):
                        self.send_text(f"{runtime.cfg.name} proxy OK\n")
                        return
                    if path == "/status":
                        x, y = runtime.get_real_xy()
                        with runtime.state_lock:
                            payload = {
                                "name": runtime.cfg.name,
                                "x": x,
                                "y": y,
                                "moving": runtime.state.moving,
                                "last_cmd": runtime.state.last_cmd,
                                "last_error": runtime.state.last_error,
                                "last_real_sync": runtime.state.last_real_sync,
                            }
                        self.send_json(payload)
                        return
                    if path == "/preset-1":
                        preset = runtime.read_parking_xy()
                        if preset is None:
                            self.send_json({"preset": None}, 404)
                        else:
                            self.send_json(
                                {"preset": {"name": runtime.cfg.preset_name, "x": preset[0], "y": preset[1]}}
                            )
                        return
                    if path == "/save-here":
                        self.send_json({"saved": True, "camera_output": runtime.set_parking()})
                        return
                    if path == "/goto-saved":
                        runtime.goto_parking()
                        self.send_text(f"moving to {runtime.cfg.preset_name}\n")
                        return
                    if path == "/home":
                        runtime.calibrate_home_async()
                        self.send_text("homing\n")
                        return
                    test_moves = {
                        "/test-left": (-20, 0),
                        "/test-right": (20, 0),
                        "/test-up": (0, -20),
                        "/test-down": (0, 20),
                    }
                    if path in test_moves:
                        dx, dy = test_moves[path]
                        runtime.run_camera_cmd(
                            f"gpio-motors {dx} {dy} {runtime.cfg.default_speed}",
                            timeout=15.0,
                        )
                        x, y = runtime.get_real_xy()
                        self.send_json({"x": x, "y": y})
                        return
                    self.send_text("not found\n", 404)
                except Exception as exc:
                    self.send_text(f"error: {exc}\n", 500)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                data = self.rfile.read(length).decode(errors="ignore")

                try:
                    if "GetCapabilities" in data:
                        self.send_soap(f'''
<tds:GetCapabilitiesResponse>
<tds:Capabilities>
<tt:Device><tt:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/device_service</tt:XAddr></tt:Device>
<tt:Media><tt:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/media_service</tt:XAddr></tt:Media>
<tt:PTZ><tt:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/ptz_service</tt:XAddr></tt:PTZ>
</tds:Capabilities>
</tds:GetCapabilitiesResponse>''')
                        return

                    if "GetServices" in data:
                        self.send_soap(f'''
<tds:GetServicesResponse>
<tds:Service><tds:Namespace>http://www.onvif.org/ver10/device/wsdl</tds:Namespace><tds:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/device_service</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>0</tt:Minor></tds:Version></tds:Service>
<tds:Service><tds:Namespace>http://www.onvif.org/ver10/media/wsdl</tds:Namespace><tds:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/media_service</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>0</tt:Minor></tds:Version></tds:Service>
<tds:Service><tds:Namespace>http://www.onvif.org/ver20/ptz/wsdl</tds:Namespace><tds:XAddr>http://{runtime.cfg.proxy_ip}:{runtime.cfg.listen_port}/onvif/ptz_service</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>0</tt:Minor></tds:Version></tds:Service>
</tds:GetServicesResponse>''')
                        return

                    if "GetDeviceInformation" in data:
                        self.send_soap(f'''
<tds:GetDeviceInformationResponse>
<tds:Manufacturer>OpenIPC</tds:Manufacturer>
<tds:Model>{runtime.cfg.name} GPIO PTZ Proxy</tds:Model>
<tds:FirmwareVersion>multi-filecfg-1.0</tds:FirmwareVersion>
<tds:SerialNumber>{runtime.cfg.name}</tds:SerialNumber>
<tds:HardwareId>fd7901w-hi3518ev200</tds:HardwareId>
</tds:GetDeviceInformationResponse>''')
                        return

                    if "GetSystemDateAndTime" in data:
                        self.send_soap('''
<tds:GetSystemDateAndTimeResponse>
<tds:SystemDateAndTime>
<tt:DateTimeType>NTP</tt:DateTimeType>
<tt:DaylightSavings>false</tt:DaylightSavings>
<tt:TimeZone><tt:TZ>UTC</tt:TZ></tt:TimeZone>
</tds:SystemDateAndTime>
</tds:GetSystemDateAndTimeResponse>''')
                        return

                    if "GetVideoSources" in data:
                        self.send_soap('''
<trt:GetVideoSourcesResponse>
<trt:VideoSources token="video_source_token">
<tt:Framerate>20</tt:Framerate>
<tt:Resolution><tt:Width>1280</tt:Width><tt:Height>720</tt:Height></tt:Resolution>
</trt:VideoSources>
</trt:GetVideoSourcesResponse>''')
                        return

                    if "GetProfiles" in data:
                        self.send_soap('''
<trt:GetProfilesResponse>
<trt:Profiles token="Profile_0" fixed="true">
<tt:Name>OpenIPC PTZ Profile</tt:Name>
<tt:VideoSourceConfiguration token="video_source_token">
<tt:Name>VideoSourceConfig</tt:Name>
<tt:UseCount>1</tt:UseCount>
<tt:SourceToken>video_source_token</tt:SourceToken>
<tt:Bounds x="0" y="0" width="1280" height="720"/>
</tt:VideoSourceConfiguration>
<tt:VideoEncoderConfiguration token="venc_cfg1">
<tt:Name>VideoEncoderConfig</tt:Name>
<tt:UseCount>1</tt:UseCount>
<tt:Encoding>H264</tt:Encoding>
<tt:Resolution><tt:Width>1280</tt:Width><tt:Height>720</tt:Height></tt:Resolution>
<tt:Quality>5</tt:Quality>
<tt:RateControl><tt:FrameRateLimit>20</tt:FrameRateLimit><tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>4096</tt:BitrateLimit></tt:RateControl>
<tt:H264><tt:GovLength>20</tt:GovLength><tt:H264Profile>Main</tt:H264Profile></tt:H264>
<tt:SessionTimeout>PT60S</tt:SessionTimeout>
</tt:VideoEncoderConfiguration>
<tt:PTZConfiguration token="ptzcfg1">
<tt:Name>PTZConfig</tt:Name>
<tt:UseCount>1</tt:UseCount>
<tt:NodeToken>ptznode1</tt:NodeToken>
<tt:DefaultAbsolutePantTiltPositionSpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace</tt:DefaultAbsolutePantTiltPositionSpace>
<tt:DefaultRelativePanTiltTranslationSpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/TranslationSpaceFov</tt:DefaultRelativePanTiltTranslationSpace>
<tt:DefaultContinuousPanTiltVelocitySpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:DefaultContinuousPanTiltVelocitySpace>
<tt:DefaultPTZSpeed><tt:PanTilt x="1" y="1"/></tt:DefaultPTZSpeed>
<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>
</tt:PTZConfiguration>
</trt:Profiles>
</trt:GetProfilesResponse>''')
                        return

                    if "GetStreamUri" in data:
                        self.send_soap(f'''
<trt:GetStreamUriResponse>
<trt:MediaUri>
<tt:Uri>rtsp://{runtime.cfg.camera_ip}:554/11</tt:Uri>
<tt:InvalidAfterConnect>false</tt:InvalidAfterConnect>
<tt:InvalidAfterReboot>false</tt:InvalidAfterReboot>
<tt:Timeout>PT60S</tt:Timeout>
</trt:MediaUri>
</trt:GetStreamUriResponse>''')
                        return

                    if "GetNodes" in data or "GetNode" in data:
                        self.send_soap('''
<tptz:GetNodesResponse>
<tptz:PTZNode token="ptznode1">
<tt:Name>OpenIPC GPIO PTZ</tt:Name>
<tt:SupportedPTZSpaces>
<tt:AbsolutePanTiltPositionSpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:AbsolutePanTiltPositionSpace>
<tt:RelativePanTiltTranslationSpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/TranslationSpaceFov</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:RelativePanTiltTranslationSpace>
<tt:ContinuousPanTiltVelocitySpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:ContinuousPanTiltVelocitySpace>
</tt:SupportedPTZSpaces>
<tt:MaximumNumberOfPresets>16</tt:MaximumNumberOfPresets>
</tptz:PTZNode>
</tptz:GetNodesResponse>''')
                        return

                    if ("GetConfigurations" in data or "GetConfiguration" in data) and "GetConfigurationOptions" not in data:
                        self.send_soap('''
<tptz:GetConfigurationsResponse>
<tptz:PTZConfiguration token="ptzcfg1">
<tt:Name>PTZConfig</tt:Name>
<tt:UseCount>1</tt:UseCount>
<tt:NodeToken>ptznode1</tt:NodeToken>
<tt:DefaultAbsolutePantTiltPositionSpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace</tt:DefaultAbsolutePantTiltPositionSpace>
<tt:DefaultRelativePanTiltTranslationSpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/TranslationSpaceFov</tt:DefaultRelativePanTiltTranslationSpace>
<tt:DefaultContinuousPanTiltVelocitySpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:DefaultContinuousPanTiltVelocitySpace>
<tt:DefaultPTZSpeed><tt:PanTilt x="1" y="1"/></tt:DefaultPTZSpeed>
<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>
</tptz:PTZConfiguration>
</tptz:GetConfigurationsResponse>''')
                        return

                    if "GetConfigurationOptions" in data:
                        self.send_soap('''
<tptz:GetConfigurationOptionsResponse>
<tptz:PTZConfigurationOptions>
<tt:Spaces>
<tt:AbsolutePanTiltPositionSpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:AbsolutePanTiltPositionSpace>
<tt:RelativePanTiltTranslationSpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/TranslationSpaceFov</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:RelativePanTiltTranslationSpace>
<tt:ContinuousPanTiltVelocitySpace>
<tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:URI>
<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>
<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>
</tt:ContinuousPanTiltVelocitySpace>
</tt:Spaces>
</tptz:PTZConfigurationOptions>
</tptz:GetConfigurationOptionsResponse>''')
                        return

                    if "GetServiceCapabilities" in data:
                        self.send_soap('''
<tptz:GetServiceCapabilitiesResponse>
<tptz:Capabilities EFlip="false" Reverse="false" GetCompatibleConfigurations="true" MoveStatus="true" StatusPosition="true"/>
</tptz:GetServiceCapabilitiesResponse>''')
                        return

                    if "GetStatus" in data:
                        x, y, is_moving = runtime.get_status_xy()
                        moving = "MOVING" if is_moving else "IDLE"
                        self.send_soap(f'''
<tptz:GetStatusResponse>
<tptz:PTZStatus>
<tt:Position>
<tt:PanTilt x="{runtime.norm_pan(x)}" y="{runtime.norm_tilt(y)}" space="http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace"/>
<tt:Zoom x="0" space="http://www.onvif.org/ver10/tptz/ZoomSpaces/PositionGenericSpace"/>
</tt:Position>
<tt:MoveStatus><tt:PanTilt>{moving}</tt:PanTilt><tt:Zoom>IDLE</tt:Zoom></tt:MoveStatus>
<tt:UtcTime>{utc_iso()}</tt:UtcTime>
</tptz:PTZStatus>
</tptz:GetStatusResponse>''')
                        return

                    if "AbsoluteMove" in data:
                        x, y = extract_pantilt_from_block(data, "Position")
                        runtime.goto_xy_chunked(runtime.denorm_pan(x), runtime.denorm_tilt(y), runtime.cfg.default_speed)
                        self.send_soap(runtime.response_xml("AbsoluteMove"))
                        return

                    if "RelativeMove" in data:
                        rel_x, rel_y = extract_pantilt_from_block(data, "Translation")
                        if runtime.cfg.invert_pan:
                            rel_x = -rel_x
                        if runtime.cfg.invert_tilt:
                            rel_y = -rel_y
                        pan_delta = 0 if abs(rel_x) < runtime.cfg.rel_deadband else clamp(
                            int(rel_x * runtime.cfg.rel_pan_scale),
                            -runtime.cfg.rel_pan_max_step,
                            runtime.cfg.rel_pan_max_step,
                        )
                        tilt_delta = 0 if abs(rel_y) < runtime.cfg.rel_deadband else clamp(
                            int(-rel_y * runtime.cfg.rel_tilt_scale),
                            -runtime.cfg.rel_tilt_max_step,
                            runtime.cfg.rel_tilt_max_step,
                        )
                        if pan_delta != 0 or tilt_delta != 0:
                            runtime.queue_cmd(f"gpio-motors {pan_delta} {tilt_delta} {runtime.cfg.default_speed}")
                        self.send_soap(runtime.response_xml("RelativeMove"))
                        return

                    if "ContinuousMove" in data:
                        x = extract_float(data, "x", 0.0)
                        y = extract_float(data, "y", 0.0)
                        if runtime.cfg.invert_pan:
                            x = -x
                        if runtime.cfg.invert_tilt:
                            y = -y
                        dx = 0
                        dy = 0
                        if abs(x) >= abs(y):
                            if x > 0:
                                dx = runtime.cfg.cont_pan_step
                            elif x < 0:
                                dx = -runtime.cfg.cont_pan_step
                        else:
                            if y > 0:
                                dy = -runtime.cfg.cont_tilt_step
                            elif y < 0:
                                dy = runtime.cfg.cont_tilt_step
                        if dx or dy:
                            runtime.queue_cmd(f"gpio-motors {dx} {dy} {runtime.cfg.default_speed}")
                        self.send_soap(runtime.response_xml("ContinuousMove"))
                        return

                    if "Stop" in data:
                        self.send_soap(runtime.response_xml("Stop"))
                        return

                    if "GetPresets" in data:
                        self.send_soap(runtime.build_presets_response())
                        return

                    if "GotoPreset" in data:
                        token = extract_preset_token(data).replace("PresetToken_", "").strip().lower()
                        if token == "home":
                            runtime.calibrate_home_async()
                        elif token in {"1", runtime.cfg.preset_name.lower()}:
                            runtime.goto_parking()
                        self.send_soap(runtime.response_xml("GotoPreset"))
                        return

                    if "SetPreset" in data:
                        token = extract_preset_token(data).replace("PresetToken_", "").strip().lower()
                        if token in {"1", runtime.cfg.preset_name.lower()}:
                            runtime.set_parking()
                        self.send_soap('''
<tptz:SetPresetResponse>
<tptz:PresetToken>1</tptz:PresetToken>
</tptz:SetPresetResponse>''')
                        return

                    if "SetHomePosition" in data:
                        runtime.set_parking()
                        self.send_soap(runtime.response_xml("SetHomePosition"))
                        return

                    if "GotoHomePosition" in data:
                        runtime.calibrate_home_async()
                        self.send_soap(runtime.response_xml("GotoHomePosition"))
                        return

                    self.send_soap("<tds:GetSystemDateAndTimeResponse/>")
                except Exception as exc:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(str(exc).encode("utf-8"))

        return Handler


def load_config(path: str) -> list[CameraConfig]:
    with open(path, "r", encoding="utf-8") as fh:
        text = os.path.expandvars(fh.read())
        payload = yaml.safe_load(text) or {}
    cameras = payload.get("cameras", [])
    if not isinstance(cameras, list):
        raise ValueError("cameras must be a list")
    result: list[CameraConfig] = []
    used_ports: set[int] = set()
    for raw in cameras:
        cfg = CameraConfig.from_dict(raw)
        if not cfg.enabled:
            result.append(cfg)
            continue
        if not cfg.name:
            raise ValueError("camera name is required")
        if not cfg.camera_ip:
            raise ValueError(f"{cfg.name}: camera_ip is required")
        if not cfg.proxy_ip:
            raise ValueError(f"{cfg.name}: proxy_ip is required")
        if cfg.listen_port in used_ports:
            raise ValueError(f"duplicate listen_port: {cfg.listen_port}")
        used_ports.add(cfg.listen_port)
        result.append(cfg)
    return result


def handle_signal(_signum: int, _frame: Any) -> None:
    SHUTDOWN.set()
    for runtime in RUNTIMES:
        runtime.stop()


def main() -> None:
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    if not os.path.exists(CONFIG_FILE):
        raise FileNotFoundError(f"missing config: {CONFIG_FILE}")

    configs = load_config(CONFIG_FILE)

    for cfg in configs:
        if not cfg.enabled:
            log(cfg.name, "disabled, skipping")
            continue
        runtime = CameraRuntime(cfg)
        RUNTIMES.append(runtime)
        runtime.start()

    if not RUNTIMES:
        raise RuntimeError("no enabled cameras configured")

    while not SHUTDOWN.is_set():
        time.sleep(1)


if __name__ == "__main__":
    main()
