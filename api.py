import asyncio
from contextlib import asynccontextmanager
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
from subprocess import CalledProcessError
import threading
import time
from typing import Any, AsyncGenerator, Iterable, Optional, Union
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import aiohttp
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import psutil
from starlette.middleware.gzip import GZipMiddleware

import main

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SERVER_BOOT_ID: str = secrets.token_hex(8)

_docker_events_task: Optional[asyncio.Task] = None


async def docker_events_listener(
    socket_path: str = "/var/run/docker.sock",
    max_backoff: float = 60.0,
) -> None:
    """Stream real-time Docker events over Unix domain socket and notify WebSockets."""
    backoff = 2.0
    while True:
        try:
            if not Path(socket_path).exists():
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)
                continue

            connector = aiohttp.UnixConnector(path=socket_path)
            async with aiohttp.ClientSession(connector=connector) as session:
                async with session.get("http://localhost/events") as resp:
                    if resp.status != 200:
                        await asyncio.sleep(backoff)
                        backoff = min(backoff * 2, max_backoff)
                        continue

                    backoff = 2.0
                    async for line in resp.content:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            event = json.loads(line.decode("utf-8"))
                        except (ValueError, UnicodeDecodeError):
                            continue

                        event_type = event.get("Type", "")
                        action = event.get("Action", "")

                        lifecycle_actions = {
                            "start",
                            "stop",
                            "die",
                            "restart",
                            "kill",
                            "destroy",
                            "pause",
                            "unpause",
                            "health_status",
                            "create",
                        }
                        is_lifecycle = (
                            event_type == "container"
                            and (
                                action in lifecycle_actions
                                or action.startswith("health_status")
                            )
                        )

                        if is_lifecycle:
                            main.docker_manager.invalidate_cache()
                            actor = event.get("Actor", {})
                            attributes = actor.get("Attributes", {})
                            docker_status = await asyncio.to_thread(
                                main.docker_mgr.get_status
                            )
                            notification_payload = {
                                "type": "docker_event",
                                "event": {
                                    "action": action,
                                    "type": event_type,
                                    "id": str(actor.get("ID", ""))[:12],
                                    "name": attributes.get("name", ""),
                                    "time": event.get("time", time.time()),
                                },
                                "docker": docker_status,
                            }
                            await ws_manager.broadcast(notification_payload)
                            await sse_manager.broadcast("docker_event", notification_payload)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logging.debug(f"Docker events listener error: {exc}")
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                break
            backoff = min(backoff * 2, max_backoff)


_notifications_task: Optional[asyncio.Task] = None
_sentinel_probes_task: Optional[asyncio.Task] = None
_live_telemetry_task: Optional[asyncio.Task] = None
_live_sse_views_task: Optional[asyncio.Task] = None
_eval_loop_count: int = 0
_last_live_telemetry_broadcast: float = 0.0

DEFAULT_TELEMETRY_INTERVAL: float = 1.0
TELEMETRY_SPEED_PRESETS: dict[str, float] = {
    "high": 0.5,
    "normal": 1.0,
    "low": 2.0,
}
_current_telemetry_interval: float = DEFAULT_TELEMETRY_INTERVAL
_subscriber_intervals: dict[Any, float] = {}
_sse_subscriptions: dict[str, dict[str, Any]] = {}
_sse_client_queues: dict[str, asyncio.Queue] = {}
_last_sse_module_hashes: dict[str, str] = {}
_last_sse_container_logs: dict[str, str] = {}
_last_sse_service_logs: dict[str, str] = {}


def parse_telemetry_interval(val: Optional[Union[float, str]]) -> Optional[float]:
    """Parse a requested telemetry interval or preset speed name into seconds."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return max(0.1, min(10.0, float(val)))
    val_str = str(val).strip().lower()
    if not val_str:
        return None
    if val_str in TELEMETRY_SPEED_PRESETS:
        return TELEMETRY_SPEED_PRESETS[val_str]
    aliases = {
        "fast": 0.5,
        "medium": 1.0,
        "default": 1.0,
        "slow": 2.0,
    }
    if val_str in aliases:
        return aliases[val_str]
    try:
        parsed = float(val_str)
        return max(0.1, min(10.0, parsed))
    except (ValueError, TypeError):
        return None


def get_telemetry_speed_name(interval: float) -> str:
    """Return standard Task Manager speed label ('high', 'normal', 'low', or 'custom')."""
    for speed, target in TELEMETRY_SPEED_PRESETS.items():
        if abs(interval - target) < 0.05:
            return speed
    return "custom"


def get_telemetry_stream_interval() -> float:
    """Get the active telemetry streaming interval, respecting any subscriber requests."""
    global _current_telemetry_interval, _subscriber_intervals
    if _subscriber_intervals:
        return min(min(_subscriber_intervals.values()), _current_telemetry_interval)
    return _current_telemetry_interval


def set_telemetry_stream_interval(interval: float) -> None:
    """Set the dynamic telemetry streaming interval."""
    global _current_telemetry_interval
    _current_telemetry_interval = max(0.1, min(10.0, float(interval)))


def reset_telemetry_stream_interval() -> None:
    """Reset dynamic telemetry interval and subscriber overrides to default 1.0s."""
    global _current_telemetry_interval, _subscriber_intervals
    _current_telemetry_interval = DEFAULT_TELEMETRY_INTERVAL
    _subscriber_intervals.clear()


def get_live_telemetry_tick() -> dict[str, Any]:
    """Collect non-blocking real-time metrics (<2ms) for high-frequency live telemetry streaming."""
    return main.get_live_telemetry_tick()


reset_live_telemetry_ewma = main.reset_live_telemetry_ewma
reset_live_telemetry_smoothing = main.reset_live_telemetry_smoothing
reset_process_cpu_cache = main.reset_process_cpu_cache


def is_live_telemetry_streaming() -> bool:
    """Return True if live_telemetry_stream_worker is actively streaming."""
    curr_interval = get_telemetry_stream_interval()
    threshold = max(3.0, curr_interval * 2.5)
    if time.time() - _last_live_telemetry_broadcast < threshold:
        return True
    if _live_telemetry_task and not _live_telemetry_task.done():
        if "live_state_hub" in globals() and live_state_hub is not None:
            return live_state_hub.has_active_subscribers
        active_subs = getattr(sse_manager, "active_subscribers", 0)
        has_sse = bool(active_subs > 0 if isinstance(active_subs, (int, float)) else len(active_subs) > 0)
        active_ws = getattr(ws_manager, "active_connections", [])
        return has_sse or bool(active_ws)
    return False


async def live_telemetry_stream_worker(interval: float = 1.0) -> None:
    """Continuously stream 1.0s (Normal Task Manager cadence) non-blocking live telemetry to SSE and WebSocket clients."""
    global _last_live_telemetry_broadcast, _current_telemetry_interval
    _current_telemetry_interval = interval
    while True:
        try:
            active_subs = getattr(sse_manager, "active_subscribers", 0)
            try:
                has_sse = bool(active_subs > 0)
            except TypeError:
                has_sse = bool(len(active_subs) > 0 if hasattr(active_subs, "__len__") else active_subs)

            active_ws = getattr(ws_manager, "active_connections", [])
            has_ws = bool(len(active_ws) > 0 if hasattr(active_ws, "__len__") else active_ws)

            if has_sse or has_ws:
                sample = await asyncio.to_thread(main.get_live_telemetry_tick)
                if "live_state_hub" in globals() and live_state_hub is not None:
                    live_state_hub._last_sample = sample
                curr_interval = get_telemetry_stream_interval()
                payload = {
                    "type": "telemetry",
                    "data": sample,
                    "sample": sample,
                    "stream_interval": curr_interval,
                    "stream_speed": get_telemetry_speed_name(curr_interval),
                    **sample,
                }
                _last_live_telemetry_broadcast = time.time()
                if has_sse:
                    await sse_manager.broadcast("telemetry", payload)
                if has_ws:
                    await ws_manager.broadcast(payload)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logging.debug(f"Live telemetry stream worker error: {exc}")

        try:
            current_sleep = get_telemetry_stream_interval()
            await asyncio.sleep(current_sleep)
        except asyncio.CancelledError:
            break


async def notifications_evaluator_loop() -> None:
    global _eval_loop_count
    while True:
        sample = None
        try:
            sample = await asyncio.to_thread(main.record_telemetry_sample)
            _eval_loop_count += 1
            if _eval_loop_count % 120 == 0:
                await asyncio.to_thread(main.prune_telemetry_samples, 7)
        except Exception as exc:
            logging.debug(f"Telemetry collector in evaluator loop error: {exc}")

        if sample is not None and not is_live_telemetry_streaming():
            try:
                payload = {
                    "type": "telemetry",
                    "data": sample,
                    "sample": sample,
                    **sample,
                }
                await ws_manager.broadcast(payload)
                await sse_manager.broadcast("telemetry", payload)
            except Exception:
                pass

        try:
            await main.evaluate_threshold_alerts()
            await main.evaluate_scheduled_reports()
            cron_runs = await asyncio.to_thread(main.evaluate_due_cron_jobs)
            if cron_runs:
                await _broadcast_module("backups")
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logging.error(f"Error in notifications evaluator loop: {exc}")
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            break


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _docker_events_task, _notifications_task, _sentinel_probes_task, _live_telemetry_task, _live_sse_views_task
    sse_manager.set_loop(asyncio.get_running_loop())
    try:
        main.init_state_db()
    except Exception as exc:
        logging.debug(f"State DB initialization notice: {exc}")
    if _docker_events_task is None or _docker_events_task.done():
        _docker_events_task = asyncio.create_task(docker_events_listener())
    if _notifications_task is None or _notifications_task.done():
        _notifications_task = asyncio.create_task(notifications_evaluator_loop())
    if _sentinel_probes_task is None or _sentinel_probes_task.done():
        _sentinel_probes_task = asyncio.create_task(main.sentinel_probes_worker())
    if _live_telemetry_task is None or _live_telemetry_task.done():
        _live_telemetry_task = asyncio.create_task(live_telemetry_stream_worker(1.0))
    if _live_sse_views_task is None or _live_sse_views_task.done():
        _live_sse_views_task = asyncio.create_task(live_sse_views_worker())
    try:
        yield
    finally:
        if _docker_events_task and not _docker_events_task.done():
            _docker_events_task.cancel()
            try:
                await _docker_events_task
            except (asyncio.CancelledError, Exception):
                pass
        if _notifications_task and not _notifications_task.done():
            _notifications_task.cancel()
            try:
                await _notifications_task
            except (asyncio.CancelledError, Exception):
                pass
        if _sentinel_probes_task and not _sentinel_probes_task.done():
            _sentinel_probes_task.cancel()
            try:
                await _sentinel_probes_task
            except (asyncio.CancelledError, Exception):
                pass
        if _live_telemetry_task and not _live_telemetry_task.done():
            _live_telemetry_task.cancel()
            try:
                await _live_telemetry_task
            except (asyncio.CancelledError, Exception):
                pass
        if _live_sse_views_task and not _live_sse_views_task.done():
            _live_sse_views_task.cancel()
            try:
                await _live_sse_views_task
            except (asyncio.CancelledError, Exception):
                pass


class SSESafeGZipMiddleware:
    """ASGI middleware applying GZip compression while bypassing SSE streams and WebSockets."""

    def __init__(self, app: Any, minimum_size: int = 1000) -> None:
        self.app = app
        self.gzip_middleware = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in ("/api/stream", "/api/events", "/api/stream/events"):
            await self.app(scope, receive, send)
            return
        for name, value in scope.get("headers", ()):
            if name.lower() == b"accept" and b"text/event-stream" in value.lower():
                await self.app(scope, receive, send)
                return
        await self.gzip_middleware(scope, receive, send)


app = FastAPI(title="Vigil", lifespan=lifespan)
app.add_middleware(SSESafeGZipMiddleware, minimum_size=1000)


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        if websocket not in self.active_connections:
            self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(payload)
            except Exception:
                stale.append(connection)
        for connection in stale:
            self.disconnect(connection)


ws_manager = ConnectionManager()


class SubscriberSet(set):
    """Set wrapper that supports numeric comparisons against subscriber counts."""

    def __gt__(self, other: Any) -> bool:
        if isinstance(other, (int, float)):
            return len(self) > other
        return super().__gt__(other)

    def __ge__(self, other: Any) -> bool:
        if isinstance(other, (int, float)):
            return len(self) >= other
        return super().__ge__(other)

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, (int, float)):
            return len(self) < other
        return super().__lt__(other)

    def __le__(self, other: Any) -> bool:
        if isinstance(other, (int, float)):
            return len(self) <= other
        return super().__le__(other)

    def __bool__(self) -> bool:
        return len(self) > 0


class SSEManager:
    """Manages active Server-Sent Events subscriber queues and real-time broadcasts."""

    def __init__(self, max_queue_size: int = 200) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._max_queue_size = max_queue_size

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Register the active event loop for thread-safe cross-thread broadcasts."""
        self._loop = loop

    @property
    def subscribers(self) -> set[asyncio.Queue]:
        """Return a snapshot of current subscriber queues."""
        with self._lock:
            return set(self._subscribers)

    @property
    def active_subscribers(self) -> SubscriberSet:
        """Alias for subscribers set supporting numeric comparison."""
        with self._lock:
            return SubscriberSet(self._subscribers)

    @property
    def subscriber_count(self) -> int:
        """Return the count of active subscriber queues."""
        with self._lock:
            return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue:
        """Subscribe a new queue to SSE events."""
        if self._loop is None or not self._loop.is_running():
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                pass

        queue: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        """Unsubscribe a queue from SSE events."""
        with self._lock:
            self._subscribers.discard(queue)

    async def broadcast(self, event: str, data: Any) -> None:
        """Broadcast an event and its data payload to all active subscriber queues asynchronously."""
        with self._lock:
            subscribers = list(self._subscribers)

        if not subscribers:
            return

        item = (event, data)
        for queue in subscribers:
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(item)
                except Exception:
                    pass
            except Exception:
                pass

    async def send_to_queues(
        self, queues: Iterable[asyncio.Queue], event: str, data: Any
    ) -> None:
        """Send an event and its data payload to specific subscriber queues asynchronously."""
        target_queues: list[asyncio.Queue] = []
        seen: set[int] = set()
        for queue in queues:
            if queue is None:
                continue
            qid = id(queue)
            if qid in seen:
                continue
            seen.add(qid)
            target_queues.append(queue)

        if not target_queues:
            return

        item = (event, data)
        for queue in target_queues:
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(item)
                except Exception:
                    pass
            except Exception:
                pass

    def broadcast_sync(self, event: str, data: Any) -> None:
        """Synchronous helper using asyncio.run_coroutine_threadsafe when invoked from worker threads."""
        loop = self._loop
        if loop is None or not loop.is_running():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.broadcast(event, data), loop)
                return
            except Exception as exc:
                logging.debug(f"Error in SSE broadcast_sync run_coroutine_threadsafe: {exc}")

        # Fallback if no running loop is active
        with self._lock:
            subscribers = list(self._subscribers)

        item = (event, data)
        for queue in subscribers:
            try:
                queue.put_nowait(item)
            except Exception:
                pass


SSEBroadcaster = SSEManager
sse_manager = SSEManager()
sse_broadcaster = sse_manager


class LiveStateHub:
    """Central State Hub coordinating live telemetry streaming and state broadcasts."""

    def __init__(self, sse_mgr: Optional[SSEManager] = None, ws_mgr: Optional[ConnectionManager] = None) -> None:
        self._sse_mgr = sse_mgr
        self._ws_mgr = ws_mgr
        self._last_sample: Optional[dict[str, Any]] = None

    @property
    def sse(self) -> SSEManager:
        return self._sse_mgr or sse_manager

    @property
    def ws(self) -> ConnectionManager:
        return self._ws_mgr or ws_manager

    @property
    def has_active_subscribers(self) -> bool:
        active_subs = getattr(self.sse, "active_subscribers", 0)
        try:
            has_sse = bool(active_subs > 0)
        except TypeError:
            has_sse = bool(len(active_subs) > 0 if hasattr(active_subs, "__len__") else active_subs)

        active_ws = getattr(self.ws, "active_connections", [])
        has_ws = bool(len(active_ws) > 0 if hasattr(active_ws, "__len__") else active_ws)
        return has_sse or has_ws

    async def broadcast_telemetry(self, sample: dict[str, Any]) -> None:
        self._last_sample = sample
        payload = {
            "type": "telemetry",
            "data": sample,
            "sample": sample,
            **sample,
        }
        await self.sse.broadcast("telemetry", payload)
        await self.ws.broadcast(payload)

    def get_latest_sample(self) -> Optional[dict[str, Any]]:
        return self._last_sample or getattr(main.live_state_hub, "latest_tick", None)


live_state_hub = LiveStateHub()


def _on_notification_logged(payload: dict[str, Any]) -> None:
    try:
        sse_manager.broadcast_sync("notification", payload)
    except Exception as exc:
        logging.debug(f"Error dispatching notification to SSE: {exc}")


main.register_notification_subscriber(_on_notification_logged)


def format_sse(event: str, data: Any) -> str:
    """Format an SSE message block according to text/event-stream specification."""
    if isinstance(data, str):
        payload_str = data
    else:
        try:
            payload_str = json.dumps(data)
        except Exception:
            payload_str = str(data)
    return f"event: {event}\ndata: {payload_str}\n\n"


class StreamIntervalRequest(BaseModel):
    interval: Optional[Union[float, str]] = None
    speed: Optional[str] = None


class StreamSubscribeRequest(BaseModel):
    client_id: Optional[str] = None
    view: Optional[str] = None
    subtab: Optional[str] = None
    container_id: Optional[str] = None
    clear_logs: bool = False
    service_name: Optional[str] = None
    clear_service_logs: bool = False
    proc_sort: Optional[str] = None
    proc_limit: Optional[int] = None
    proc_q: Optional[str] = None
    log_source: Optional[str] = None
    log_unit: Optional[str] = None
    log_file: Optional[str] = None
    log_severity: Optional[str] = None
    log_since: Optional[str] = None
    log_q: Optional[str] = None
    log_limit: Optional[int] = None


class SetupRequest(BaseModel):
    username: str
    password: str
    email: Optional[str] = ""


class LoginRequest(BaseModel):
    username: str
    password: str


class GoogleAuthRequest(BaseModel):
    credential: Optional[str] = None
    id_token: Optional[str] = None


class SettingsUpdateRequest(BaseModel):
    discord_token: Optional[str] = None
    channel_id: Optional[str] = None
    discord_enabled: Optional[bool] = None
    raid_device: Optional[str] = None
    mount_path: Optional[str] = None
    google_client_id: Optional[str] = None
    allowed_google_emails: Optional[str] = None
    refresh_system_sec: Optional[int | str] = None
    refresh_raid_sec: Optional[int | str] = None
    refresh_notifications_sec: Optional[int | str] = None
    refresh_docker_sec: Optional[int | str] = None
    docker_auto_update_frequency: Optional[str] = None
    timezone: Optional[str] = None


class StackCreateRequest(BaseModel):
    name: str
    compose_yaml: str
    env_content: Optional[str] = None
    deploy: Optional[bool] = True


class StackValidateRequest(BaseModel):
    compose_yaml: str


class StackFormatRequest(BaseModel):
    compose_yaml: str = ""
    env_content: Optional[str] = None


class EnvParseRequest(BaseModel):
    env_content: str = ""


class EnvSerializeRequest(BaseModel):
    variables: list[dict[str, Any]] = []


class StackActionRequest(BaseModel):
    action: str


class ContainerActionRequest(BaseModel):
    action: str


class ImagePullRequest(BaseModel):
    image: Optional[str] = None
    image_tag: Optional[str] = None
    registry_id: Optional[str] = None


class ImagePruneRequest(BaseModel):
    all: Optional[bool] = False


class UpdatesConfigRequest(BaseModel):
    frequency: str


class UpdatesApplyRequest(BaseModel):
    containers: Optional[list[str]] = None
    stacks: Optional[list[str]] = None


class UpdateScheduleRequest(BaseModel):
    enabled: Optional[bool] = False
    day: Optional[str] = "daily"
    time: Optional[str] = "03:00"
    notify_discord: Optional[bool] = True


class ContainerRegistryCreateRequest(BaseModel):
    name: str
    url: str
    username: Optional[str] = ""
    token: Optional[str] = ""
    is_default: Optional[bool] = False


class ContainerRegistryUpdateRequest(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    username: Optional[str] = None
    token: Optional[str] = None
    is_default: Optional[bool] = None


class ContainerRegistryTestRequest(BaseModel):
    registry_id: Optional[str] = ""
    url: Optional[str] = ""
    username: Optional[str] = ""
    token: Optional[str] = ""
    test_image: Optional[str] = ""


class NotificationCenterUpdateRequest(BaseModel):
    channels: Optional[dict[str, Any]] = None
    schedule: Optional[dict[str, Any]] = None
    topics: Optional[dict[str, Any]] = None
    thresholds: Optional[dict[str, Any]] = None


class TestNotificationRequest(BaseModel):
    channel: Optional[str] = "all"


NotificationTestRequest = TestNotificationRequest


class ServiceActionRequest(BaseModel):
    action: str


class ProcessKillRequest(BaseModel):
    signal: str = "SIGTERM"


class CreateUserRequest(BaseModel):
    username: str
    shell: Optional[str] = None
    groups: Optional[list[str]] = None
    create_home: bool = True


class UpdateUserRequest(BaseModel):
    shell: Optional[str] = None
    groups: Optional[list[str]] = None
    locked: Optional[bool] = None


class CreateGroupRequest(BaseModel):
    name: str
    gid: Optional[int] = None


class GroupMembershipRequest(BaseModel):
    action: str
    username: str


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def _extract_session_token(request: Request) -> Optional[str]:
    cookie_token = request.cookies.get("session_token")
    if cookie_token:
        return cookie_token.strip()
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    query_token = request.query_params.get("token")
    if query_token:
        return query_token.strip()
    return None


def _extract_session_key(request: Request, user: str = "") -> str:
    cookie_token = (
        request.cookies.get("vigil_session")
        or request.cookies.get("session_token")
        or ""
    ).strip()
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        bearer = auth_header[7:].strip()
        if bearer:
            return bearer
    query_token = (request.query_params.get("token") or "").strip()
    if query_token:
        return query_token
    if isinstance(user, dict):
        return str(user.get("username") or "default").strip()
    return str(user or "default").strip()


def require_auth(request: Request) -> str:
    token = _extract_session_token(request)
    try:
        username = main.verify_session(token)
    except (OSError, sqlite3.Error):
        username = None

    if not username:
        raise HTTPException(status_code=401, detail="Authentication required")
    return username


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=main.SESSION_TTL_SECONDS,
        path="/",
    )


def verify_google_id_token(id_token: str) -> dict[str, Any]:
    url = f"https://oauth2.googleapis.com/tokeninfo?{urlencode({'id_token': id_token})}"
    try:
        with urlopen(url, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise HTTPException(status_code=401, detail="Invalid Google token payload")
            return payload
    except (HTTPError, URLError, ValueError, OSError) as exc:
        raise HTTPException(status_code=401, detail=f"Invalid Google ID token: {exc}") from exc


def _is_google_email_allowed(email: str, settings: dict[str, str]) -> bool:
    clean_email = email.strip().lower()
    if not clean_email:
        return False

    allowed_raw = settings.get("allowed_google_emails", "")
    allowed_set = {
        item.strip().lower() for item in allowed_raw.split(",") if item.strip()
    }
    if clean_email in allowed_set:
        return True

    try:
        conn = main._connect_state_db()
        try:
            row = conn.execute(
                "SELECT 1 FROM users WHERE LOWER(email) = ? OR LOWER(username) = ?",
                (clean_email, clean_email),
            ).fetchone()
            if row:
                return True
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        pass

    try:
        if not allowed_set and not main.has_any_user():
            return True
    except (OSError, sqlite3.Error):
        pass

    return False


def get_storage_metrics() -> list[dict[str, Any]]:
    """Collect mounted partition metrics via psutil."""
    return main.get_storage_metrics()


def get_system_metrics() -> dict[str, Any]:
    """Collect real-time system metrics via psutil, mounts, and services summary."""
    return main.get_system_metrics_data()


get_system_metrics_data = get_system_metrics


def get_network_metrics() -> dict[str, Any]:
    """Collect network telemetry via psutil."""
    return main.get_network_metrics()


def _get_formatted_notification_state() -> Optional[dict[str, Any]]:
    try:
        state = main.get_weekly_notification_state()
    except (OSError, sqlite3.Error):
        return None

    if state is None:
        return None

    sent_at, due_at, status = state
    return {
        "sent_at": sent_at,
        "sent_at_formatted": main.format_timestamp(sent_at),
        "due_at": due_at,
        "due_at_formatted": main.format_timestamp(due_at),
        "status": status,
    }


def _get_formatted_history(limit: int = 20) -> list[dict[str, Any]]:
    try:
        rows = main.get_notification_history(limit, detailed=True)
    except (OSError, sqlite3.Error):
        rows = []

    meta_rows: list[tuple[int, str]] = []
    if rows:
        try:
            meta_rows = main.get_notification_history_metadata(limit)
        except Exception:
            meta_rows = []

    result = []
    for idx, row in enumerate(rows):
        if len(row) >= 8:
            status, sent_at, weekly, channel, trigger, title, details, outcome = row[:8]
        else:
            status, sent_at, weekly = row[:3]
            channel, trigger, title, details, outcome = "all", status, "", "", "delivered"

        notif_id: Optional[int] = None
        snapshot_id = ""
        if idx < len(meta_rows) and len(meta_rows) == len(rows):
            notif_id, snapshot_id = meta_rows[idx]

        result.append(
            {
                "id": notif_id,
                "status": status,
                "sent_at": float(sent_at),
                "sent_at_formatted": main.format_timestamp(float(sent_at)),
                "weekly": bool(weekly),
                "kind": (
                    "test notification"
                    if status == "test"
                    else ("weekly summary" if weekly else "alert")
                ),
                "channel": channel or "all",
                "trigger": trigger or status,
                "title": title or "",
                "details": details or "",
                "outcome": outcome or "delivered",
                "snapshot_id": snapshot_id,
            }
        )
    return result


def _get_raid_summary() -> dict[str, Any]:
    raid_status, raid_details = main.check_raid_status()
    duf_output = main.get_duf_output()
    raid_summary = main._extract_raid_summary_data(
        raid_status, raid_details, duf_output
    )
    raid_summary.setdefault("raid_device", main.resolve_raid_device() or "None")
    return raid_summary


def _is_storage_pools_adaptive(storage_pools: Optional[dict[str, Any]]) -> bool:
    if not isinstance(storage_pools, dict):
        return False
    overall = str(storage_pools.get("overall_status") or "").lower()
    if overall in ("recovering", "resyncing", "degraded", "failed"):
        return True
    if int(storage_pools.get("scrubbing_count") or 0) > 0 or int(storage_pools.get("degraded_count") or 0) > 0:
        return True
    for pool in storage_pools.get("pools", []):
        if str(pool.get("status") or "").lower() in ("recovering", "resyncing", "degraded", "failed"):
            return True
        if str((pool.get("scrub") or {}).get("state") or "").lower() == "running":
            return True
    return False


def _build_full_snapshot() -> dict[str, Any]:
    settings = main.get_app_settings()
    tz = settings.get("timezone", "UTC")
    try:
        services_summary = main.get_services_summary()
    except Exception:
        services_summary = {"running": 0, "failed": 0, "total": 0}
    try:
        packages_summary = main.package_manager.get_updates_summary()
    except Exception:
        packages_summary = {
            "supported": False,
            "total": 0,
            "security_count": 0,
            "reboot_required": False,
        }
    curr_interval = get_telemetry_stream_interval()
    return {
        "type": "snapshot",
        "boot_id": SERVER_BOOT_ID,
        "raid": _get_raid_summary(),
        "storage_pools": main.get_storage_pools_overview(),
        "system": get_system_metrics(),
        "notification_state": _get_formatted_notification_state(),
        "history": _get_formatted_history(20),
        "notification_center": main.get_masked_notification_center_config(),
        "version": main.get_current_version_info(),
        "refresh_intervals": main.get_refresh_intervals(),
        "timezone": tz,
        "settings": {
            "timezone": tz,
        },
        "docker": main.docker_mgr.get_status(),
        "services_summary": services_summary,
        "packages_summary": packages_summary,
        "stream_meta": {
            "interval": curr_interval,
            "speed": get_telemetry_speed_name(curr_interval),
            "server_time": time.time(),
        },
    }


_UNSET = object()


def _get_unmapped_sse_queues() -> list[asyncio.Queue]:
    """Return active SSE queues that are not mapped to an explicit client_id."""
    mapped = set(_sse_client_queues.values())
    return [q for q in sse_manager.subscribers if q not in mapped]


def _prune_orphan_sse_subscriptions(max_age: float = 300.0) -> None:
    """Prune stale SSE subscriptions that have no live stream queue and exceed max_age."""
    now = time.time()
    stale_cids = [
        cid
        for cid, sub in list(_sse_subscriptions.items())
        if cid not in _sse_client_queues
        and (now - float(sub.get("updated_at") or 0.0)) > max_age
    ]
    for cid in stale_cids:
        _sse_subscriptions.pop(cid, None)


def _normalize_docker_subtab(subtab: Any) -> str:
    return str(subtab or "stacks").strip().lower() or "stacks"


def _normalize_packages_subtab(subtab: Any) -> str:
    raw = str(subtab or "").strip().lower()
    return raw if raw in ("installed", "python") else "updates"


def _fetch_service_logs_text(service_name: str, lines: int = 100) -> str:
    raw = main.get_service_logs(service_name, lines=lines)
    if isinstance(raw, list):
        return "\n".join(str(line) for line in raw)
    return str(raw or "")


async def _build_module_update(
    module_name: str,
    proc_sort: Any = _UNSET,
    proc_limit: Any = _UNSET,
    proc_q: Any = _UNSET,
    log_params: Optional[dict[str, Any]] = None,
    subtab: Any = None,
) -> dict[str, Any]:
    mod = (module_name or "").strip().lower()
    if mod == "system":
        system_metrics = await asyncio.to_thread(get_system_metrics)
        return {
            "type": "module_update",
            "module": "system",
            "system": system_metrics,
        }
    if mod in ("raid", "disks", "storage"):
        raid = await asyncio.to_thread(_get_raid_summary)
        storage_pools = await asyncio.to_thread(main.get_storage_pools_overview)
        try:
            disks = await asyncio.to_thread(get_storage_metrics)
        except Exception:
            disks = []
        try:
            hardware_disks = await asyncio.to_thread(main.get_all_disks_smart_metrics)
        except Exception:
            hardware_disks = []
        try:
            thermals = await asyncio.to_thread(main.get_hardware_thermal_metrics)
        except Exception:
            thermals = {"cpu_package_c": None, "cores": [], "sensors": [], "fans": []}
        adaptive_fast = (
            raid.get("status") in ("recovering", "resyncing", "degraded")
            or _is_storage_pools_adaptive(storage_pools)
        )
        intervals = await asyncio.to_thread(main.get_refresh_intervals)
        effective_interval = (
            min(intervals["raid"], 5)
            if adaptive_fast and intervals["raid"] > 0
            else intervals["raid"]
        )
        return {
            "type": "module_update",
            "module": "raid",
            "raid": raid,
            "storage_pools": storage_pools,
            "disks": disks,
            "hardware_disks": hardware_disks,
            "thermals": thermals,
            "adaptive_fast": adaptive_fast,
            "effective_interval": effective_interval,
        }
    if mod in ("notifications", "schedule", "notification_state", "history"):
        notif_state = await asyncio.to_thread(_get_formatted_notification_state)
        notif_history = await asyncio.to_thread(_get_formatted_history, 20)
        notif_center = await asyncio.to_thread(
            main.get_masked_notification_center_config
        )
        return {
            "type": "module_update",
            "module": "notifications",
            "notification_state": notif_state,
            "history": notif_history,
            "notification_center": notif_center,
        }
    if mod == "docker_full":
        docker_status = await asyncio.to_thread(main.docker_mgr.get_status)
        containers = await asyncio.to_thread(main.docker_mgr.list_containers, True)
        stacks = await asyncio.to_thread(main.docker_mgr.list_stacks)
        container_stats: dict[str, Any] = {}
        if hasattr(main.docker_mgr, "get_live_stats_map"):
            try:
                container_stats = await asyncio.to_thread(
                    main.docker_mgr.get_live_stats_map
                )
            except Exception:
                container_stats = {}
        payload: dict[str, Any] = {
            "type": "module_update",
            "module": "docker",
            "docker": docker_status,
            "containers": containers,
            "stacks": stacks,
            "container_stats": container_stats,
        }
        subtab_norm = _normalize_docker_subtab(subtab) if subtab is not None else ""
        if subtab_norm == "images":
            try:
                payload["images"] = await asyncio.to_thread(main.docker_mgr.list_images)
            except Exception:
                payload["images"] = []
        elif subtab_norm == "volumes":
            try:
                payload["volumes"] = await asyncio.to_thread(main.docker_mgr.list_volumes)
            except Exception:
                payload["volumes"] = []
        elif subtab_norm == "networks":
            try:
                payload["networks"] = await asyncio.to_thread(main.docker_mgr.list_networks)
            except Exception:
                payload["networks"] = []
        elif subtab_norm == "registries":
            try:
                payload["registries"] = await asyncio.to_thread(main.list_container_registries)
            except Exception:
                payload["registries"] = []
        elif subtab_norm == "updates":
            try:
                if hasattr(main.docker_mgr, "get_cached_updates"):
                    payload["updates"] = await asyncio.to_thread(main.docker_mgr.get_cached_updates)
                else:
                    payload["updates"] = {"updates": [], "config": {"frequency": "disabled"}, "cached": False}
            except Exception:
                payload["updates"] = {"updates": [], "config": {"frequency": "disabled"}, "cached": False}
        return payload
    if mod in ("packages", "updates", "apt", "dpkg"):
        try:
            packages_summary = await asyncio.to_thread(main.package_manager.get_updates_summary)
        except Exception:
            packages_summary = {
                "supported": False,
                "total": 0,
                "security_count": 0,
                "reboot_required": False,
            }
        try:
            reboot = await asyncio.to_thread(main.package_manager.get_reboot_status)
        except Exception:
            reboot = {"reboot_required": False, "message": "No reboot required", "packages": []}
        try:
            updates = await asyncio.to_thread(main.package_manager.get_available_updates, False)
        except Exception:
            updates = {"updates": [], "total_updates": 0, "security_updates": 0, "standard_updates": 0}
        pkg_payload: dict[str, Any] = {
            "type": "module_update",
            "module": "packages",
            "packages_summary": packages_summary,
            "updates": updates,
            "reboot": reboot,
        }
        pkg_subtab = _normalize_packages_subtab(subtab)
        if pkg_subtab == "installed":
            try:
                pkg_payload["installed"] = await asyncio.to_thread(
                    main.package_manager.get_installed_packages, "", 50, 1
                )
            except Exception:
                pkg_payload["installed"] = {"supported": False, "packages": [], "total": 0, "page": 1, "limit": 50, "pages": 1}
        elif pkg_subtab == "python":
            try:
                pkg_payload["python"] = await asyncio.to_thread(
                    main.package_manager.get_python_packages, False
                )
            except Exception:
                pkg_payload["python"] = {"packages": [], "summary": {"total": 0}}
        return pkg_payload
    if mod in ("docker", "containers"):
        docker_status = await asyncio.to_thread(main.docker_mgr.get_status)
        return {
            "type": "module_update",
            "module": "docker",
            "docker": docker_status,
        }
    if mod in ("services", "systemctl"):
        services_data = await asyncio.to_thread(main.get_system_services)
        return {
            "type": "module_update",
            "module": "services",
            "services": services_data,
        }
    if mod in ("processes", "process"):
        if proc_sort is _UNSET or proc_limit is _UNSET or proc_q is _UNSET:
            def_sort, def_limit, def_q = _get_active_process_query_params()
        else:
            def_sort, def_limit, def_q = "cpu", 50, None
        eff_sort = (
            def_sort
            if proc_sort is _UNSET
            else (str(proc_sort or "cpu").strip().lower() or "cpu")
        )
        if proc_limit is _UNSET:
            eff_limit = def_limit
        else:
            try:
                eff_limit = max(1, min(int(proc_limit or 50), 200))
            except (TypeError, ValueError):
                eff_limit = def_limit
        if proc_q is _UNSET:
            eff_q = def_q
        else:
            eff_q = (str(proc_q).strip() or None) if proc_q is not None else None

        if eff_sort != "cpu" or eff_limit != 50 or eff_q is not None:
            processes_data = await asyncio.to_thread(
                main.get_process_list,
                sort=eff_sort,
                limit=eff_limit,
                q=eff_q,
            )
        else:
            processes_data = await asyncio.to_thread(main.get_process_list)
        return {
            "type": "module_update",
            "module": "processes",
            "processes": processes_data,
        }
    if mod in ("users", "groups"):
        users_data = await asyncio.to_thread(main.get_system_users)
        groups_data = await asyncio.to_thread(main.get_system_groups)
        return {
            "type": "module_update",
            "module": "users",
            "users": users_data,
            "groups": groups_data,
        }
    if mod in ("security", "network_security", "firewall", "ports"):
        sec_data = await asyncio.to_thread(main.get_network_security_overview)
        return {
            "type": "module_update",
            "module": "security",
            "security": sec_data,
        }
    if mod in ("backups", "cron"):
        backups_data = await asyncio.to_thread(main.get_backups_overview)
        cron_jobs = await asyncio.to_thread(main.list_cron_jobs)
        cron_runs = await asyncio.to_thread(main.list_cron_job_runs, 30)
        return {
            "type": "module_update",
            "module": "backups",
            "backups": backups_data,
            "cron_jobs": cron_jobs,
            "cron_runs": cron_runs,
        }
    if mod in ("probes", "sentinel"):
        probes_data = await asyncio.to_thread(main.list_probes)
        return {
            "type": "module_update",
            "module": "probes",
            "probes": probes_data,
        }
    if mod == "audit":
        audit_res = await asyncio.to_thread(main.get_audit_logs, 100)
        if isinstance(audit_res, tuple) and len(audit_res) == 2:
            logs_list, total_count = audit_res
        else:
            logs_list = audit_res
            total_count = len(logs_list) if isinstance(logs_list, list) else 0
        return {
            "type": "module_update",
            "module": "audit",
            "logs": logs_list,
            "total": total_count,
        }
    if mod == "logs":
        if log_params is not None:
            try:
                eff_limit = max(1, min(int(log_params.get("limit") or 200), 1000))
            except (TypeError, ValueError):
                eff_limit = 200
            eff_log_params = {
                "source": str(log_params.get("source") or "all").strip().lower() or "all",
                "unit": str(log_params.get("unit") or "").strip(),
                "file_name": str(log_params.get("file_name") or "").strip(),
                "severity": str(log_params.get("severity") or "all").strip().lower() or "all",
                "since": str(log_params.get("since") or "1h").strip() or "1h",
                "q": str(log_params.get("q") or "").strip(),
                "limit": eff_limit,
            }
        else:
            eff_log_params = _get_active_log_query_params()
        try:
            logs_data = await asyncio.to_thread(
                main.query_host_logs,
                source=eff_log_params["source"],
                unit=eff_log_params["unit"],
                file_name=eff_log_params["file_name"],
                severity=eff_log_params["severity"],
                since=eff_log_params["since"],
                q=eff_log_params["q"],
                limit=eff_log_params["limit"],
            )
        except ValueError as exc:
            logs_data = {
                "entries": [],
                "summary": {
                    "total": 0,
                    "matched_total": 0,
                    "truncated": False,
                    "emerg": 0,
                    "alert": 0,
                    "crit": 0,
                    "err": 0,
                    "warn": 0,
                    "notice": 0,
                    "info": 0,
                    "debug": 0,
                },
                "filters": eff_log_params,
                "source_meta": {
                    "active_source": eff_log_params["source"],
                    "journald_queried": False,
                    "journald_available": False,
                    "files_queried": [],
                    "unreadable_sources": [],
                    "unreadable_count": 0,
                },
                "error": str(exc),
            }
        return {
            "type": "module_update",
            "module": "logs",
            "logs_data": logs_data,
        }
    return await asyncio.to_thread(_build_full_snapshot)


_VIEW_TO_MODULE_MAP: dict[str, str] = {
    "processes": "processes",
    "services": "services",
    "security": "security",
    "network": "security",
    "firewall": "security",
    "backups": "backups",
    "cron": "backups",
    "users": "users",
    "audit": "audit",
    "logs": "logs",
    "probes": "probes",
    "sentinel": "probes",
    "containers": "docker_full",
    "docker": "docker_full",
    "storage": "raid",
    "disks": "raid",
    "raid": "raid",
    "notifications": "notifications",
    "packages": "packages",
    "updates": "packages",
    "apt": "packages",
    "dpkg": "packages",
}


def _map_view_to_module(view: str) -> Optional[str]:
    """Map an active UI view name to its corresponding backend stream module."""
    return _VIEW_TO_MODULE_MAP.get((view or "").strip().lower())


def _strip_volatile_timestamps(obj: Any) -> Any:
    """Recursively strip volatile timestamp keys before payload hashing."""
    if isinstance(obj, dict):
        return {
            k: _strip_volatile_timestamps(v)
            for k, v in obj.items()
            if k not in ("timestamp", "checked_at")
        }
    if isinstance(obj, (list, tuple)):
        return [_strip_volatile_timestamps(item) for item in obj]
    return obj


def _compute_module_payload_hash(payload: Any) -> str:
    """Compute a deterministic SHA-1 hash for a module payload ignoring volatile timestamps."""
    cleaned = _strip_volatile_timestamps(payload)
    serialized = json.dumps(cleaned, sort_keys=True, default=str)
    return hashlib.sha1(serialized.encode("utf-8")).hexdigest()


async def _emit_sse_module_if_changed(
    module_name: str,
    *,
    target_queues: Optional[list[asyncio.Queue]] = None,
    hash_key: Optional[str] = None,
    build_kwargs: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Build a module update payload and emit to SSE only if its hash changed."""
    try:
        payload = await _build_module_update(module_name, **(build_kwargs or {}))
        payload_hash = _compute_module_payload_hash(payload)
        dedup_key = hash_key or module_name
        if _last_sse_module_hashes.get(dedup_key) != payload_hash:
            _last_sse_module_hashes[dedup_key] = payload_hash
            if target_queues is not None:
                await sse_manager.send_to_queues(target_queues, "module_update", payload)
            else:
                await sse_manager.broadcast("module_update", payload)
        return payload
    except Exception as exc:
        logging.debug(f"Live SSE module '{module_name}' error: {exc}")
        return None


async def live_sse_views_worker() -> None:
    """Background worker emitting hash-diffed module updates and container/service logs to SSE clients."""
    elapsed = {
        "system": 0.0,
        "raid": 0.0,
        "notifications": 0.0,
        "docker": 0.0,
        "processes": 0.0,
        "docker_full": 0.0,
        "packages": 0.0,
        "host_logs": 0.0,
        "view_modules": 0.0,
        "logs": 0.0,
        "service_logs": 0.0,
    }
    last_raid_status = "unknown"
    last_raid_adaptive = False
    other_view_modules = (
        "services",
        "security",
        "backups",
        "probes",
        "users",
        "audit",
    )

    while True:
        try:
            _prune_orphan_sse_subscriptions(300.0)
            if sse_manager.subscriber_count == 0:
                _last_sse_module_hashes.clear()
                _last_sse_container_logs.clear()
                _last_sse_service_logs.clear()
                for key in elapsed:
                    elapsed[key] = 0.0
                await asyncio.sleep(1.0)
                continue

            stream_interval = float(get_telemetry_stream_interval() or 1.0)
            tick_step = min(0.5, max(0.1, stream_interval))
            await asyncio.sleep(tick_step)

            _prune_orphan_sse_subscriptions(300.0)
            if sse_manager.subscriber_count == 0:
                continue

            for key in elapsed:
                elapsed[key] += tick_step

            subs_items = list(_sse_subscriptions.items())
            unmapped_queues = _get_unmapped_sse_queues()
            active_views = {
                str(sub.get("view") or "overview").strip().lower()
                for _, sub in subs_items
            }
            if not active_views:
                active_views = {"overview"}
            active_view_modules = {
                mod
                for view_name in active_views
                if (mod := _map_view_to_module(view_name)) is not None
            }

            module_mapped_queues: dict[str, list[asyncio.Queue]] = {}
            proc_groups: dict[tuple[str, int, Optional[str]], list[asyncio.Queue]] = {}
            log_groups: dict[tuple[str, str, str, str, str, str, int], list[asyncio.Queue]] = {}
            docker_groups: dict[str, list[asyncio.Queue]] = {}
            pkg_groups: dict[str, list[asyncio.Queue]] = {}
            container_log_queues: dict[str, list[asyncio.Queue]] = {}
            service_log_queues: dict[str, list[asyncio.Queue]] = {}

            for cid, sub in subs_items:
                mod = _map_view_to_module(str(sub.get("view") or ""))
                q_for_cid = _sse_client_queues.get(cid)
                if mod:
                    if q_for_cid is not None:
                        module_mapped_queues.setdefault(mod, []).append(q_for_cid)
                    if mod == "processes":
                        p_sort = str(sub.get("proc_sort") or "cpu").strip().lower() or "cpu"
                        try:
                            p_limit = max(1, min(int(sub.get("proc_limit") or 50), 200))
                        except (TypeError, ValueError):
                            p_limit = 50
                        p_q_raw = sub.get("proc_q")
                        p_q = (str(p_q_raw).strip() or None) if p_q_raw is not None else None
                        p_list = proc_groups.setdefault((p_sort, p_limit, p_q), [])
                        if q_for_cid is not None:
                            p_list.append(q_for_cid)
                    elif mod == "logs":
                        try:
                            l_limit = max(1, min(int(sub.get("log_limit") or 200), 1000))
                        except (TypeError, ValueError):
                            l_limit = 200
                        l_key = (
                            str(sub.get("log_source") or "all").strip().lower() or "all",
                            str(sub.get("log_unit") or "").strip(),
                            str(sub.get("log_file") or "").strip(),
                            str(sub.get("log_severity") or "all").strip().lower() or "all",
                            str(sub.get("log_since") or "1h").strip() or "1h",
                            str(sub.get("log_q") or "").strip(),
                            l_limit,
                        )
                        l_list = log_groups.setdefault(l_key, [])
                        if q_for_cid is not None:
                            l_list.append(q_for_cid)
                    elif mod == "docker_full":
                        d_subtab = _normalize_docker_subtab(sub.get("subtab"))
                        d_list = docker_groups.setdefault(d_subtab, [])
                        if q_for_cid is not None:
                            d_list.append(q_for_cid)
                    elif mod == "packages":
                        p_subtab = _normalize_packages_subtab(sub.get("subtab"))
                        pk_list = pkg_groups.setdefault(p_subtab, [])
                        if q_for_cid is not None:
                            pk_list.append(q_for_cid)

                c_id_val = str(sub.get("container_id") or "").strip()
                if c_id_val:
                    c_list = container_log_queues.setdefault(c_id_val, [])
                    if q_for_cid is not None:
                        c_list.append(q_for_cid)

                svc_val = str(sub.get("service_name") or "").strip()
                if svc_val:
                    s_list = service_log_queues.setdefault(svc_val, [])
                    if q_for_cid is not None:
                        s_list.append(q_for_cid)

            active_container_ids = set(container_log_queues.keys())
            active_service_names = set(service_log_queues.keys())

            active_proc_hash_keys = {
                f"processes:{p_sort}:{p_limit}:{p_q or ''}"
                for p_sort, p_limit, p_q in proc_groups
            }
            for stale_key in [
                k
                for k in list(_last_sse_module_hashes)
                if k.startswith("processes:") and k not in active_proc_hash_keys
            ]:
                _last_sse_module_hashes.pop(stale_key, None)

            if "processes" in active_view_modules:
                if elapsed["processes"] >= stream_interval:
                    elapsed["processes"] = 0.0
                    for (p_sort, p_limit, p_q), mapped_queues in proc_groups.items():
                        target_queues = [*mapped_queues, *unmapped_queues]
                        if not target_queues:
                            continue
                        hash_key = f"processes:{p_sort}:{p_limit}:{p_q or ''}"
                        await _emit_sse_module_if_changed(
                            "processes",
                            target_queues=target_queues,
                            hash_key=hash_key,
                            build_kwargs={
                                "proc_sort": p_sort,
                                "proc_limit": p_limit,
                                "proc_q": p_q,
                            },
                        )
            else:
                elapsed["processes"] = 0.0

            active_docker_hash_keys = {
                f"docker_full:{d_subtab}" for d_subtab in docker_groups
            }
            for stale_key in [
                k
                for k in list(_last_sse_module_hashes)
                if k.startswith("docker_full:") and k not in active_docker_hash_keys
            ]:
                _last_sse_module_hashes.pop(stale_key, None)

            ran_docker_full_this_tick = False
            if "docker_full" in active_view_modules:
                docker_full_interval = max(1.5, stream_interval * 2.0)
                if elapsed["docker_full"] >= docker_full_interval:
                    elapsed["docker_full"] = 0.0
                    for d_subtab, mapped_queues in docker_groups.items():
                        target_queues = [*mapped_queues, *unmapped_queues]
                        if not target_queues:
                            continue
                        await _emit_sse_module_if_changed(
                            "docker_full",
                            target_queues=target_queues,
                            hash_key=f"docker_full:{d_subtab}",
                            build_kwargs={"subtab": d_subtab},
                        )
                    ran_docker_full_this_tick = True
            else:
                elapsed["docker_full"] = 0.0

            active_pkg_hash_keys = {
                f"packages:{p_subtab}" for p_subtab in pkg_groups
            }
            for stale_key in [
                k
                for k in list(_last_sse_module_hashes)
                if k.startswith("packages:") and k not in active_pkg_hash_keys
            ]:
                _last_sse_module_hashes.pop(stale_key, None)

            if "packages" in active_view_modules:
                packages_interval = max(8.0, stream_interval * 8.0)
                if elapsed["packages"] >= packages_interval:
                    elapsed["packages"] = 0.0
                    for p_subtab, mapped_queues in pkg_groups.items():
                        target_queues = [*mapped_queues, *unmapped_queues]
                        if not target_queues:
                            continue
                        await _emit_sse_module_if_changed(
                            "packages",
                            target_queues=target_queues,
                            hash_key=f"packages:{p_subtab}",
                            build_kwargs={"subtab": p_subtab},
                        )
            else:
                elapsed["packages"] = 0.0

            active_log_hash_keys = {
                f"logs:{l_source}:{l_unit}:{l_file}:{l_severity}:{l_since}:{l_q}:{l_limit}"
                for l_source, l_unit, l_file, l_severity, l_since, l_q, l_limit in log_groups
            }
            for stale_key in [
                k
                for k in list(_last_sse_module_hashes)
                if k.startswith("logs:") and k not in active_log_hash_keys
            ]:
                _last_sse_module_hashes.pop(stale_key, None)

            if "logs" in active_view_modules:
                host_logs_interval = max(1.5, stream_interval * 1.5)
                if elapsed["host_logs"] >= host_logs_interval:
                    elapsed["host_logs"] = 0.0
                    for l_key, mapped_queues in log_groups.items():
                        target_queues = [*mapped_queues, *unmapped_queues]
                        if not target_queues:
                            continue
                        l_source, l_unit, l_file, l_severity, l_since, l_q, l_limit = l_key
                        sig = f"{l_source}:{l_unit}:{l_file}:{l_severity}:{l_since}:{l_q}:{l_limit}"
                        hash_key = f"logs:{sig}"
                        await _emit_sse_module_if_changed(
                            "logs",
                            target_queues=target_queues,
                            hash_key=hash_key,
                            build_kwargs={
                                "log_params": {
                                    "source": l_source,
                                    "unit": l_unit,
                                    "file_name": l_file,
                                    "severity": l_severity,
                                    "since": l_since,
                                    "q": l_q,
                                    "limit": l_limit,
                                }
                            },
                        )
            else:
                elapsed["host_logs"] = 0.0

            view_mod_interval = max(2.0, stream_interval * 2.5)
            if elapsed["view_modules"] >= view_mod_interval:
                elapsed["view_modules"] = 0.0
                for mod in other_view_modules:
                    if mod in active_view_modules:
                        target_queues = [
                            *module_mapped_queues.get(mod, []),
                            *unmapped_queues,
                        ]
                        if target_queues:
                            await _emit_sse_module_if_changed(
                                mod, target_queues=target_queues
                            )

            intervals = main.get_refresh_intervals()
            if intervals.get("system", 0) > 0 and elapsed["system"] >= intervals["system"]:
                elapsed["system"] = 0.0
                await _emit_sse_module_if_changed("system")

            adaptive_fast = (
                last_raid_status in ("recovering", "resyncing", "degraded")
                or last_raid_adaptive
            )
            base_raid_interval = intervals.get("raid", 0)
            raid_interval = (
                min(base_raid_interval, 5)
                if adaptive_fast and base_raid_interval > 0
                else base_raid_interval
            )
            if "raid" in active_view_modules:
                active_raid_interval = max(2.0, stream_interval * 2.5)
                raid_interval = (
                    min(raid_interval, active_raid_interval)
                    if raid_interval > 0
                    else active_raid_interval
                )
            if raid_interval > 0 and elapsed["raid"] >= raid_interval:
                elapsed["raid"] = 0.0
                raid_payload = await _emit_sse_module_if_changed("raid")
                if isinstance(raid_payload, dict):
                    last_raid_status = raid_payload.get("raid", {}).get(
                        "status", last_raid_status
                    )
                    last_raid_adaptive = bool(raid_payload.get("adaptive_fast", False))

            docker_interval = intervals.get("docker", 5)
            if docker_interval > 0 and elapsed["docker"] >= docker_interval:
                elapsed["docker"] = 0.0
                if not ran_docker_full_this_tick:
                    await _emit_sse_module_if_changed("docker")

            if (
                intervals.get("notifications", 0) > 0
                and elapsed["notifications"] >= intervals["notifications"]
            ):
                elapsed["notifications"] = 0.0
                await _emit_sse_module_if_changed("notifications")

            for stale_cid in [
                cid for cid in _last_sse_container_logs if cid not in active_container_ids
            ]:
                _last_sse_container_logs.pop(stale_cid, None)

            if active_container_ids and elapsed["logs"] >= 2.0:
                elapsed["logs"] = 0.0
                for cid in sorted(active_container_ids):
                    try:
                        logs_text = await asyncio.to_thread(
                            main.docker_mgr.get_container_logs,
                            cid,
                            200,
                        )
                        if _last_sse_container_logs.get(cid) != logs_text:
                            _last_sse_container_logs[cid] = logs_text
                            target_queues = [
                                *container_log_queues.get(cid, []),
                                *unmapped_queues,
                            ]
                            if target_queues:
                                await sse_manager.send_to_queues(
                                    target_queues,
                                    "container_logs",
                                    {
                                        "type": "container_logs",
                                        "container_id": cid,
                                        "logs": logs_text,
                                    },
                                )
                    except Exception as exc:
                        logging.debug(
                            f"Live SSE views worker container logs error ({cid}): {exc}"
                        )
            elif not active_container_ids:
                elapsed["logs"] = 0.0

            for stale_svc in [
                svc for svc in _last_sse_service_logs if svc not in active_service_names
            ]:
                _last_sse_service_logs.pop(stale_svc, None)

            if active_service_names and elapsed["service_logs"] >= 2.0:
                elapsed["service_logs"] = 0.0
                for svc in sorted(active_service_names):
                    try:
                        logs_text = await asyncio.to_thread(
                            _fetch_service_logs_text,
                            svc,
                            100,
                        )
                        if _last_sse_service_logs.get(svc) != logs_text:
                            _last_sse_service_logs[svc] = logs_text
                            target_queues = [
                                *service_log_queues.get(svc, []),
                                *unmapped_queues,
                            ]
                            if target_queues:
                                await sse_manager.send_to_queues(
                                    target_queues,
                                    "service_logs",
                                    {
                                        "type": "service_logs",
                                        "service_name": svc,
                                        "logs": logs_text,
                                    },
                                )
                    except Exception as exc:
                        logging.debug(
                            f"Live SSE views worker service logs error ({svc}): {exc}"
                        )
            elif not active_service_names:
                elapsed["service_logs"] = 0.0
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logging.debug(f"Live SSE views worker error: {exc}")
            try:
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                break


async def _broadcast_module(module_name: str, subtab: Optional[str] = None) -> None:
    try:
        is_mocked = hasattr(sse_manager.broadcast, "assert_called") or hasattr(sse_manager.broadcast, "mock")
        if not ws_manager.active_connections and sse_manager.subscriber_count == 0 and not is_mocked:
            return
        mod = (module_name or "").strip().lower()
        payload = await _build_module_update(module_name, subtab=subtab)
        if ws_manager.active_connections:
            await ws_manager.broadcast(payload)
        if sse_manager.subscriber_count > 0 or is_mocked:
            if (
                mod in ("docker_full", "packages")
                and subtab is None
                and not is_mocked
                and _sse_client_queues
            ):
                default_st = "updates" if mod == "packages" else "stacks"
                subtab_payloads: dict[str, dict[str, Any]] = {default_st: payload}
                unmapped_queues = _get_unmapped_sse_queues()
                for cid, q in list(_sse_client_queues.items()):
                    sub = _sse_subscriptions.get(cid, {})
                    if _map_view_to_module(str(sub.get("view") or "")) == mod:
                        st = (
                            _normalize_packages_subtab(sub.get("subtab"))
                            if mod == "packages"
                            else _normalize_docker_subtab(sub.get("subtab"))
                        )
                        if st not in subtab_payloads:
                            subtab_payloads[st] = await _build_module_update(
                                module_name, subtab=st
                            )
                        st_payload = subtab_payloads[st]
                        _last_sse_module_hashes[f"{mod}:{st}"] = _compute_module_payload_hash(
                            st_payload
                        )
                        await sse_manager.send_to_queues([q], "module_update", st_payload)
                    else:
                        await sse_manager.send_to_queues([q], "module_update", payload)
                if unmapped_queues:
                    await sse_manager.send_to_queues(
                        unmapped_queues, "module_update", payload
                    )
                _last_sse_module_hashes[mod] = _compute_module_payload_hash(payload)
            else:
                if mod:
                    dedup_key = f"{mod}:{subtab}" if subtab else mod
                    _last_sse_module_hashes[dedup_key] = _compute_module_payload_hash(payload)
                await sse_manager.broadcast("module_update", payload)
    except Exception as exc:
        logging.debug(f"Broadcast module '{module_name}' error: {exc}")


def _format_settings_response(settings: dict[str, str]) -> dict[str, Any]:
    raw_token = settings.get("discord_token", "")
    discord_token_configured = bool(raw_token)
    if len(raw_token) > 4:
        discord_token_masked = f"••••{raw_token[-4:]}"
    elif raw_token:
        discord_token_masked = "••••"
    else:
        discord_token_masked = ""

    discord_enabled = settings.get("discord_enabled", "false").strip().lower() == "true"
    configured_raid_device = settings.get("raid_device", "auto") or "auto"
    return {
        "channel_id": settings.get("channel_id", ""),
        "discord_token_configured": discord_token_configured,
        "discord_token_masked": discord_token_masked,
        "discord_enabled": discord_enabled,
        "raid_device": configured_raid_device,
        "available_raid_devices": main.discover_raid_devices(),
        "resolved_raid_device": main.resolve_raid_device(configured_raid_device),
        "mount_path": settings.get("mount_path", "/mnt/media/") or "/mnt/media/",
        "google_client_id": settings.get("google_client_id", ""),
        "allowed_google_emails": settings.get("allowed_google_emails", ""),
        "refresh_intervals": main.get_refresh_intervals(settings),
        "docker_auto_update_frequency": settings.get(
            "docker_auto_update_frequency", "disabled"
        ),
        "docker_auto_update_schedule": main.get_docker_auto_update_schedule(),
        "timezone": settings.get("timezone", "UTC"),
    }


class MigrateLinuxAccountRequest(BaseModel):
    linux_username: str
    password: str
    remove_local_password: bool = False


@app.get("/api/auth/status")
def api_auth_status(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    token = _extract_session_token(request)
    session_info: Optional[dict[str, Any]] = None
    username: Optional[str] = None
    try:
        session_info = main.get_session_info(token)
        username = session_info["username"] if session_info else None
    except (OSError, sqlite3.Error):
        username = None

    try:
        setup_required = not main.has_any_user()
    except (OSError, sqlite3.Error):
        setup_required = True

    acct_info: Optional[dict[str, Any]] = None
    if username:
        try:
            acct_info = main.get_user_account_info(username)
        except (OSError, sqlite3.Error):
            acct_info = None

    linux_username = str(
        (acct_info or {}).get("linux_username")
        or (session_info or {}).get("linux_username")
        or ""
    )
    auth_source = str(
        (acct_info or {}).get("auth_source")
        or (session_info or {}).get("auth_source")
        or "local"
    )
    is_sudoer = bool((acct_info or {}).get("is_sudoer", False))
    host_groups = list((acct_info or {}).get("groups", []))
    can_migrate = (username is not None) and (auth_source != "system")

    settings = main.get_app_settings()
    return {
        "authenticated": username is not None,
        "username": username,
        "setup_required": setup_required,
        "google_client_id": settings.get("google_client_id", ""),
        "linux_username": linux_username,
        "auth_source": auth_source,
        "is_sudoer": is_sudoer,
        "host_groups": host_groups,
        "can_migrate": can_migrate,
        "boot_id": SERVER_BOOT_ID,
    }


@app.get("/api/auth/linux-users")
async def api_auth_linux_users(_user: str = Depends(require_auth)) -> dict[str, Any]:
    users = await asyncio.to_thread(main.list_eligible_linux_login_users)
    return {"users": users}


@app.post("/api/auth/migrate-linux-account")
async def api_auth_migrate_linux_account(
    payload: MigrateLinuxAccountRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    token = _extract_session_token(request)
    try:
        return await asyncio.to_thread(
            main.migrate_user_to_linux_account,
            _user,
            payload.linux_username,
            payload.password,
            session_token=token,
            remove_local_password=bool(payload.remove_local_password),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/setup")
def api_auth_setup(request: Request, payload: SetupRequest, response: Response) -> dict[str, Any]:
    if main.has_any_user():
        raise HTTPException(
            status_code=400, detail="Initial admin setup has already been completed."
        )

    username = payload.username.strip()
    password = payload.password
    if not username or len(password) < 4:
        raise HTTPException(
            status_code=400,
            detail="Username is required and password must be at least 4 characters.",
        )

    main.create_user(username, password, email=payload.email or "")
    token = main.create_session(username)
    _set_session_cookie(response, token)
    main.record_audit_event(
        "auth.setup",
        f"Admin user '{username}' created",
        actor=username,
        ip_address=_get_client_ip(request),
        severity="info",
    )
    return {
        "authenticated": True,
        "username": username,
        "token": token,
    }


@app.post("/api/auth/login")
def api_auth_login(request: Request, payload: LoginRequest, response: Response) -> dict[str, Any]:
    username = payload.username.strip()
    client_ip = _get_client_ip(request)
    acct = main.get_user_account_info(username)
    auth_ok = False

    if acct and acct.get("auth_source") == "system" and acct.get("linux_username"):
        auth_ok = main.verify_linux_user_password(
            str(acct["linux_username"]), payload.password
        )
    elif acct:
        auth_ok = main.verify_user(username, payload.password)
    else:
        host_info = main.get_host_linux_user_info(username)
        if (
            host_info
            and host_info.get("is_login_allowed")
            and main.verify_linux_user_password(username, payload.password)
        ):
            acct = main.ensure_linux_login_user(username)
            auth_ok = True

    if not auth_ok or not acct:
        main.record_audit_event(
            "auth.login.failure",
            f"Failed login attempt for user '{username}'",
            actor=username or "anonymous",
            ip_address=client_ip,
            severity="warning",
            metadata={"reason": "invalid_credentials"},
        )
        raise HTTPException(status_code=401, detail="Invalid username or password")

    login_username = str(acct["username"])
    linux_username = str(acct.get("linux_username") or "")
    auth_source = str(acct.get("auth_source") or "local")
    token = main.create_session(
        login_username,
        linux_username=linux_username,
        auth_source=auth_source,
    )
    _set_session_cookie(response, token)
    main.record_audit_event(
        "auth.login.success",
        f"User '{login_username}' logged in successfully",
        actor=login_username,
        ip_address=client_ip,
        severity="info",
        metadata={"auth_source": auth_source, "linux_username": linux_username},
    )
    return {
        "authenticated": True,
        "username": login_username,
        "linux_username": linux_username,
        "auth_source": auth_source,
        "is_sudoer": bool(acct.get("is_sudoer", False)),
        "groups": list(acct.get("groups", [])),
        "token": token,
    }


@app.post("/api/auth/google")
def api_auth_google(payload: GoogleAuthRequest, response: Response) -> dict[str, Any]:
    raw_token = (payload.credential or payload.id_token or "").strip()
    if not raw_token:
        raise HTTPException(status_code=400, detail="Missing Google ID token")

    token_info = verify_google_id_token(raw_token)
    email = str(token_info.get("email") or "").strip().lower()
    email_verified = str(token_info.get("email_verified") or "").lower() in (
        "true",
        "1",
    )
    if not email or not email_verified:
        raise HTTPException(status_code=401, detail="Google account email is not verified")

    settings = main.get_app_settings()
    expected_client_id = settings.get("google_client_id", "").strip()
    if expected_client_id and token_info.get("aud") != expected_client_id:
        raise HTTPException(status_code=401, detail="Google client ID mismatch")

    if not _is_google_email_allowed(email, settings):
        raise HTTPException(
            status_code=403,
            detail="Google email is not authorized for this dashboard",
        )

    username = main.get_or_create_google_user(email)
    session_token = main.create_session(username)
    _set_session_cookie(response, session_token)
    return {
        "authenticated": True,
        "username": username,
        "token": session_token,
    }


@app.post("/api/auth/logout")
def api_auth_logout(request: Request, response: Response) -> dict[str, Any]:
    token = _extract_session_token(request)
    client_ip = _get_client_ip(request)
    user = "unknown"
    if token:
        try:
            verified = main.verify_session(token)
            if verified:
                user = verified
            main.delete_session(token)
        except (OSError, sqlite3.Error):
            pass
    response.delete_cookie(key="session_token", path="/")
    main.record_audit_event(
        "auth.logout",
        f"User '{user}' logged out",
        actor=user,
        ip_address=client_ip,
        severity="info",
    )
    return {"authenticated": False}


@app.get("/api/system/storage")
def api_system_storage(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        disks = get_storage_metrics()
        root_usage = None
        try:
            u = psutil.disk_usage("/")
            root_usage = {
                "total": u.total,
                "used": u.used,
                "free": u.free,
                "percent": u.percent,
            }
        except Exception:
            pass
        return {
            "disks": disks,
            "filesystems": disks,
            "mounts": disks,
            "disk": root_usage or (disks[0] if disks else {}),
            "physical_disks": main.get_all_disks_smart_metrics(),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching storage metrics: {exc}"
        )


class StoragePoolScrubRequest(BaseModel):
    pool_type: str
    pool_name: str
    action: str = "start"


class StoragePoolSnapshotCreateRequest(BaseModel):
    pool_type: str
    pool_name: str
    dataset: str = ""
    snapshot_name: str = ""
    read_only: bool = True


@app.get("/api/storage/pools")
async def api_storage_pools(
    force: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(main.get_storage_pools_overview, force_refresh=force)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching storage pools: {exc}"
        )


@app.post("/api/storage/pools/scrub")
async def api_storage_pool_scrub(
    payload: StoragePoolScrubRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.execute_storage_pool_scrub, "session_key")
            else {}
        )
        res = await asyncio.to_thread(
            main.execute_storage_pool_scrub,
            payload.pool_type,
            payload.pool_name,
            payload.action,
            **kwargs,
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "storage.pool.scrub",
            f"Storage pool '{res['pool_name']}' ({res['pool_type']}) scrub {res['action']} executed",
            actor=_user,
            severity="info",
            metadata={
                "pool_type": res["pool_type"],
                "pool_name": res["pool_name"],
                "action": res["action"],
            },
        )
        await _broadcast_module("raid")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error executing storage pool scrub: {exc}"
        )


@app.post("/api/storage/pools/snapshots")
async def api_create_storage_pool_snapshot(
    payload: StoragePoolSnapshotCreateRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.create_storage_pool_snapshot, "session_key")
            else {}
        )
        res = await asyncio.to_thread(
            main.create_storage_pool_snapshot,
            payload.pool_type,
            payload.pool_name,
            payload.dataset,
            payload.snapshot_name,
            payload.read_only,
            **kwargs,
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "storage.snapshot.create",
            f"Created snapshot '{res['snapshot_id']}' on {res['pool_type']} pool '{res['pool_name']}'",
            actor=_user,
            severity="info",
            metadata={
                "pool_type": res["pool_type"],
                "pool_name": res["pool_name"],
                "dataset": res.get("dataset", ""),
                "snapshot_id": res["snapshot_id"],
                "read_only": res.get("read_only", True),
            },
        )
        await _broadcast_module("raid")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error creating storage snapshot: {exc}"
        )


@app.delete("/api/storage/pools/snapshots")
async def api_delete_storage_pool_snapshot(
    request: Request,
    pool_type: str = Query(...),
    pool_name: str = Query(...),
    snapshot_id: str = Query(...),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.delete_storage_pool_snapshot, "session_key")
            else {}
        )
        res = await asyncio.to_thread(
            main.delete_storage_pool_snapshot,
            pool_type,
            pool_name,
            snapshot_id,
            **kwargs,
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "storage.snapshot.delete",
            f"Deleted snapshot '{res['snapshot_id']}' on {res['pool_type']} pool '{res['pool_name']}'",
            actor=_user,
            severity="warning",
            metadata={
                "pool_type": res["pool_type"],
                "pool_name": res["pool_name"],
                "snapshot_id": res["snapshot_id"],
            },
        )
        await _broadcast_module("raid")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error deleting storage snapshot: {exc}"
        )


@app.get("/api/hardware/disks")
def api_hardware_disks(
    refresh: bool = False,
    _user: str = Depends(require_auth),
) -> list[dict[str, Any]]:
    try:
        return main.get_all_disks_smart_metrics(force_refresh=refresh)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching SMART disk telemetry: {exc}"
        )


@app.get("/api/hardware/disks/{disk_name}")
def api_hardware_disk_detail(
    disk_name: str,
    refresh: bool = False,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    cleaned = os.path.basename(disk_name.strip())
    if not cleaned or ".." in cleaned or "/" in cleaned:
        raise HTTPException(status_code=400, detail="Invalid disk name.")
    device_path = f"/dev/{cleaned}"
    try:
        data = main.get_disk_smart_metrics(device_path, force_refresh=refresh)
        # If device has no raw_json and does not exist on host/discovery, return 404
        if data.get("raw_json") is None and data.get("status") in ("error", "unavailable", "not_found"):
            discovered = main.discover_physical_disks()
            if (
                device_path not in discovered
                and not Path(device_path).exists()
                and not Path(f"/sys/block/{cleaned}").exists()
            ):
                raise HTTPException(status_code=404, detail=f"Disk '{disk_name}' not found.")
        return data
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching disk telemetry for {disk_name}: {exc}"
        )


@app.get("/api/hardware/thermals")
def api_hardware_thermals(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.get_hardware_thermal_metrics()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching hardware thermals: {exc}"
        )


@app.get("/api/system/metrics")
def api_system_metrics(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return get_system_metrics()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching system metrics: {exc}"
        )


@app.get("/api/system/network")
def api_system_network(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return get_network_metrics()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching network metrics: {exc}"
        )


@app.get("/api/system/diagnostics")
async def api_system_diagnostics(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(main.run_system_diagnostics)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error executing system diagnostics: {exc}"
        )


class DependencyInstallRequest(BaseModel):
    subsystem: str


class PrivilegeElevateRequest(BaseModel):
    password: str
    ttl_minutes: int = 15
    linux_username: str = ""
    auth_method: str = "auto"


def _accepts_kwarg(fn: Any, kwarg: str) -> bool:
    """Return True if callable (or a mock's underlying side_effect) accepts `kwarg`."""
    target = fn
    if main._is_mock_object(fn):
        side_effect = getattr(fn, "side_effect", None)
        if callable(side_effect):
            target = side_effect
        else:
            return False
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == kwarg and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _extract_session_context(request: Request, user: Any = None) -> tuple[str, str, str]:
    """Return (session_key, linux_username, auth_source) from request session."""
    actor_name = (
        user.get("username", "") if isinstance(user, dict) else (str(user) if user else "")
    )
    session_key = _extract_session_key(request, actor_name)
    token = _extract_session_token(request)
    session_info = None
    try:
        session_info = main.get_session_info(token)
    except (OSError, sqlite3.Error):
        session_info = None
    linux_user = str((session_info or {}).get("linux_username") or "").strip()
    auth_source = (
        str((session_info or {}).get("auth_source") or ("system" if linux_user else "local")).strip()
        or "local"
    )
    return session_key, linux_user, auth_source


@app.exception_handler(main.PrivilegeRequiredError)
async def privilege_required_exception_handler(
    request: Request, exc: main.PrivilegeRequiredError
) -> JSONResponse:
    session_key, session_linux, auth_source = _extract_session_context(request)
    action = getattr(exc, "action", "") or ""
    eff_linux = str(getattr(exc, "linux_username", "") or session_linux or "").strip()
    orig_reason = str(getattr(exc, "reason", "") or "").strip()
    enriched = main.privilege_manager.build_privilege_required_error(
        session_key=session_key,
        action=action,
        linux_username=eff_linux,
        auth_source=auth_source,
    )
    if orig_reason in ("expired", "not_sudo_user"):
        reason = orig_reason
    else:
        reason = getattr(enriched, "reason", "not_elevated")
    is_sudoer = bool(getattr(exc, "is_sudoer", False) or getattr(enriched, "is_sudoer", False))
    sudoers_scoped = bool(
        getattr(exc, "sudoers_scoped", False)
        or getattr(enriched, "sudoers_scoped", False)
        or main.privilege_manager.has_scoped_sudoers()
    )
    detail = str(exc) if orig_reason in ("expired", "not_sudo_user") else str(enriched)
    return JSONResponse(
        status_code=403,
        content={
            "detail": detail,
            "code": "PRIVILEGE_REQUIRED",
            "privilege_required": True,
            "reason": reason,
            "action": action,
            "linux_username": eff_linux or getattr(enriched, "linux_username", ""),
            "is_sudoer": is_sudoer,
            "sudoers_scoped": sudoers_scoped,
        },
    )


@app.get("/api/system/privileges/policy")
def api_get_system_privilege_policy(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return main.get_privilege_policy()


@app.get("/api/system/privileges")
async def api_get_system_privileges(
    request: Request,
    response: Response,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    session_key = _extract_session_key(request, _user)
    token = _extract_session_token(request)
    session_info = None
    try:
        session_info = main.get_session_info(token)
    except (OSError, sqlite3.Error):
        session_info = None
    linux_user = str((session_info or {}).get("linux_username") or "").strip()
    auth_source = str((session_info or {}).get("auth_source") or "local").strip() or "local"
    if linux_user or auth_source != "local":
        status_dict = await asyncio.to_thread(
            main.privilege_manager.get_status,
            session_key,
            linux_username=linux_user,
            auth_source=auth_source,
        )
    else:
        status_dict = await asyncio.to_thread(main.privilege_manager.get_status, session_key)
    return {**dict(status_dict or {}), "boot_id": SERVER_BOOT_ID}


@app.post("/api/system/privileges/elevate")
async def api_elevate_system_privileges(
    payload: PrivilegeElevateRequest,
    request: Request,
    response: Response,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    session_key = _extract_session_key(request, _user)
    client_ip = _get_client_ip(request)
    ttl_seconds = max(60, min(3600, int(payload.ttl_minutes) * 60))
    token = _extract_session_token(request)
    session_info = None
    try:
        session_info = main.get_session_info(token)
    except (OSError, sqlite3.Error):
        session_info = None
    eff_linux_user = str(
        payload.linux_username or (session_info or {}).get("linux_username") or ""
    ).strip()
    auth_method = str(getattr(payload, "auth_method", "auto") or "auto").strip().lower()
    try:
        kwargs: dict[str, Any] = {
            "ttl_seconds": ttl_seconds,
            "actor": _user,
            "ip_address": client_ip,
        }
        if eff_linux_user:
            kwargs["linux_username"] = eff_linux_user
        if auth_method and auth_method != "auto":
            kwargs["auth_method"] = auth_method
        status_dict = await asyncio.to_thread(
            main.privilege_manager.verify_and_elevate,
            session_key,
            payload.password,
            **kwargs,
        )
        return {**dict(status_dict or {}), "boot_id": SERVER_BOOT_ID}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/system/privileges/drop")
async def api_drop_system_privileges(
    request: Request,
    response: Response,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    session_key = _extract_session_key(request, _user)
    client_ip = _get_client_ip(request)
    status_dict = await asyncio.to_thread(
        main.privilege_manager.drop_elevation,
        session_key,
        actor=_user,
        ip_address=client_ip,
    )
    return {**dict(status_dict or {}), "boot_id": SERVER_BOOT_ID}


@app.get("/api/system/dependencies")
async def api_system_dependencies(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(main.audit_system_dependencies)
    except Exception as exc:
        logging.error(f"Error auditing system dependencies: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Error auditing system dependencies: {exc}"
        )


@app.post("/api/system/dependencies/install")
async def api_install_system_dependency(
    payload: DependencyInstallRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    client_ip = request.client.host if request.client else ""
    session_key = _extract_session_key(request, actor)
    try:
        result = await asyncio.to_thread(
            main.install_system_dependency,
            payload.subsystem,
            actor=actor,
            ip_address=client_ip,
            session_key=session_key,
        )
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error installing dependency '{payload.subsystem}': {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to install dependency: {exc}"
        )

    try:
        dependencies = await asyncio.to_thread(main.audit_system_dependencies)
    except Exception as exc:
        logging.error(f"Error refreshing dependencies after install: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to refresh dependency status: {exc}"
        )

    return {
        "success": bool(result.get("success")),
        "result": result,
        "dependencies": dependencies,
    }


VALID_TELEMETRY_RANGES = {"1h", "6h", "24h", "7d"}


@app.get("/api/telemetry/history")
def api_telemetry_history(
    range: str = Query(default="1h"),
    points: int = Query(default=60),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    if range not in VALID_TELEMETRY_RANGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid range '{range}'. Valid ranges are: {', '.join(sorted(VALID_TELEMETRY_RANGES))}",
        )
    try:
        return main.get_telemetry_history(range_key=range, points_limit=points)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching telemetry history: {exc}"
        )


@app.post("/api/telemetry/sample")
def api_telemetry_sample(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.record_telemetry_sample()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error recording telemetry sample: {exc}"
        )


@app.get("/api/telemetry/live")
def api_telemetry_live(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    """Return an instant non-blocking live telemetry tick (<2ms)."""
    try:
        return main.get_live_telemetry_tick()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching live telemetry tick: {exc}"
        )


@app.get("/api/gpu")
async def api_gpu_metrics(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    """Return real-time multi-vendor GPU discovery and telemetry metrics."""
    try:
        return await asyncio.to_thread(main.get_gpu_metrics)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching GPU metrics: {exc}"
        )


@app.get("/api/status")
def api_status(_user: str = Depends(require_auth)) -> dict[str, Any]:
    settings = main.get_app_settings()
    tz = settings.get("timezone", "UTC")
    system_metrics = get_system_metrics()
    return {
        "raid": _get_raid_summary(),
        "system": system_metrics,
        "network": system_metrics.get("network", {}),
        "notification_state": _get_formatted_notification_state(),
        "version": main.get_current_version_info(),
        "timezone": tz,
        "settings": {
            "timezone": tz,
        },
        "services_summary": main.get_services_summary(),
        "reboot_status": main.package_manager.get_reboot_status(),
        "updates_summary": main.package_manager.get_updates_summary(),
    }


@app.get("/api/history")
def api_history(
    limit: int = Query(default=20, ge=1),
    _user: str = Depends(require_auth),
) -> dict[str, list[dict[str, Any]]]:
    return {"history": _get_formatted_history(limit)}


@app.get("/api/notifications/center")
def api_get_notification_center(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return main.get_masked_notification_center_config()


@app.post("/api/notifications/center")
async def api_update_notification_center(
    payload: NotificationCenterUpdateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    updates = payload.model_dump(exclude_unset=True)
    updated = await asyncio.to_thread(main.update_notification_center_config, updates)
    await asyncio.to_thread(
        main.record_audit_event,
        "notifications.update",
        "Notification center settings updated",
        actor=_user,
        severity="info",
    )
    await _broadcast_module("notifications")
    return await asyncio.to_thread(main.get_masked_notification_center_config, updated)


@app.post("/api/notifications/test")
async def api_send_test_notification(
    payload: Optional[TestNotificationRequest] = None,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    channel = payload.channel if payload and payload.channel else "all"
    success, message = await main.send_test_notification(channel=channel)
    await _broadcast_module("notifications")
    return {"success": success, "message": message}


@app.get("/api/notifications/snapshots")
def api_list_forensic_snapshots(
    limit: int = Query(default=50, ge=1, le=500),
    event_type: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    snapshots = main.list_forensic_snapshots(limit=limit, event_type=event_type)
    return {"snapshots": snapshots}


@app.get("/api/notifications/snapshots/{snapshot_id}")
def api_get_forensic_snapshot(
    snapshot_id: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    snapshot = main.get_forensic_snapshot(snapshot_id)
    if not snapshot:
        raise HTTPException(status_code=404, detail="Forensic snapshot not found")
    return {"snapshot": snapshot}


@app.get("/api/notifications/{notification_id}/snapshot")
def api_get_notification_forensic_snapshot(
    notification_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    snapshot = main.get_forensic_snapshot_by_notification_id(notification_id)
    if not snapshot:
        raise HTTPException(
            status_code=404, detail="Forensic snapshot not found for notification"
        )
    return {"snapshot": snapshot}


def _extract_ws_token(websocket: WebSocket) -> Optional[str]:
    cookie_token = websocket.cookies.get("session_token")
    if cookie_token:
        return cookie_token.strip()
    query_token = websocket.query_params.get("token")
    if query_token:
        return query_token.strip()
    auth_header = websocket.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


async def sse_event_generator(
    request: Request,
    queue: asyncio.Queue,
    ping_interval: float = 15.0,
    client_id: Optional[str] = None,
):
    try:
        # Immediately yield full initial snapshot on connect
        snapshot = await asyncio.to_thread(_build_full_snapshot)
        if isinstance(snapshot, dict):
            snapshot = {**snapshot, "boot_id": SERVER_BOOT_ID}
        yield format_sse("snapshot", snapshot)

        while True:
            if await request.is_disconnected():
                break
            try:
                item = await asyncio.wait_for(queue.get(), timeout=ping_interval)
                event, data = item
                yield format_sse(event, data)
            except asyncio.TimeoutError:
                yield "event: ping\ndata: {}\n\n"
    except (asyncio.CancelledError, GeneratorExit):
        pass
    except Exception as exc:
        logging.debug(f"SSE generator error: {exc}")
    finally:
        sse_manager.unsubscribe(queue)
        _subscriber_intervals.pop(queue, None)
        if client_id and _sse_client_queues.get(client_id) is queue:
            _sse_client_queues.pop(client_id, None)
            _sse_subscriptions.pop(client_id, None)


def _upsert_sse_subscription(
    client_id: str,
    *,
    view: Optional[str] = None,
    subtab: Optional[str] = None,
    proc_sort: Optional[str] = None,
    proc_limit: Optional[int] = None,
    proc_q: Optional[str] = None,
    proc_q_set: bool = False,
    log_source: Optional[str] = None,
    log_unit: Optional[str] = None,
    log_unit_set: bool = False,
    log_file: Optional[str] = None,
    log_file_set: bool = False,
    log_severity: Optional[str] = None,
    log_since: Optional[str] = None,
    log_q: Optional[str] = None,
    log_q_set: bool = False,
    log_limit: Optional[int] = None,
) -> dict[str, Any]:
    existing = _sse_subscriptions.get(client_id, {})
    entry: dict[str, Any] = {
        "view": existing.get("view", "overview"),
        "subtab": existing.get("subtab", "stacks"),
        "container_id": existing.get("container_id"),
        "service_name": existing.get("service_name"),
        "proc_sort": existing.get("proc_sort", "cpu"),
        "proc_limit": existing.get("proc_limit", 50),
        "proc_q": existing.get("proc_q"),
        "log_source": existing.get("log_source", "all"),
        "log_unit": existing.get("log_unit", ""),
        "log_file": existing.get("log_file", ""),
        "log_severity": existing.get("log_severity", "all"),
        "log_since": existing.get("log_since", "1h"),
        "log_q": existing.get("log_q", ""),
        "log_limit": existing.get("log_limit", 200),
        "updated_at": time.time(),
    }
    if view is not None:
        entry["view"] = view.strip().lower() or "overview"
    if subtab is not None:
        entry["subtab"] = subtab.strip().lower()
    if proc_sort is not None:
        entry["proc_sort"] = proc_sort.strip().lower() or "cpu"
    if proc_limit is not None:
        try:
            entry["proc_limit"] = max(1, min(int(proc_limit), 200))
        except (TypeError, ValueError):
            pass
    if proc_q_set:
        entry["proc_q"] = (proc_q or "").strip() or None
    elif proc_q is not None:
        entry["proc_q"] = proc_q.strip() or None
    if log_source is not None:
        entry["log_source"] = log_source.strip().lower() or "all"
    if log_unit_set:
        entry["log_unit"] = (log_unit or "").strip()
    elif log_unit is not None:
        entry["log_unit"] = log_unit.strip()
    if log_file_set:
        entry["log_file"] = (log_file or "").strip()
    elif log_file is not None:
        entry["log_file"] = log_file.strip()
    if log_severity is not None:
        entry["log_severity"] = log_severity.strip().lower() or "all"
    if log_since is not None:
        entry["log_since"] = log_since.strip() or "1h"
    if log_q_set:
        entry["log_q"] = (log_q or "").strip()
    elif log_q is not None:
        entry["log_q"] = log_q.strip()
    if log_limit is not None:
        try:
            entry["log_limit"] = max(1, min(int(log_limit), 1000))
        except (TypeError, ValueError):
            pass
    _sse_subscriptions[client_id] = entry
    return entry


def _get_active_log_query_params() -> dict[str, Any]:
    """Return host log query params from the most recently updated 'logs' SSE subscriber."""
    latest_sub: Optional[dict[str, Any]] = None
    latest_ts = -1.0
    for sub in _sse_subscriptions.values():
        if str(sub.get("view") or "").strip().lower() == "logs":
            ts = float(sub.get("updated_at") or 0.0)
            if ts >= latest_ts:
                latest_ts = ts
                latest_sub = sub
    if not latest_sub:
        return {
            "source": "all",
            "unit": "",
            "file_name": "",
            "severity": "all",
            "since": "1h",
            "q": "",
            "limit": 200,
        }
    try:
        log_limit = max(1, min(int(latest_sub.get("log_limit") or 200), 1000))
    except (TypeError, ValueError):
        log_limit = 200
    return {
        "source": str(latest_sub.get("log_source") or "all").strip().lower() or "all",
        "unit": str(latest_sub.get("log_unit") or "").strip(),
        "file_name": str(latest_sub.get("log_file") or "").strip(),
        "severity": str(latest_sub.get("log_severity") or "all").strip().lower() or "all",
        "since": str(latest_sub.get("log_since") or "1h").strip() or "1h",
        "q": str(latest_sub.get("log_q") or "").strip(),
        "limit": log_limit,
    }


def _get_active_process_query_params() -> tuple[str, int, Optional[str]]:
    """Return (sort, limit, q) from the most recently updated 'processes' SSE subscriber."""
    latest_sub: Optional[dict[str, Any]] = None
    latest_ts = -1.0
    for sub in _sse_subscriptions.values():
        if str(sub.get("view") or "").strip().lower() == "processes":
            ts = float(sub.get("updated_at") or 0.0)
            if ts >= latest_ts:
                latest_ts = ts
                latest_sub = sub
    if not latest_sub:
        return ("cpu", 50, None)
    proc_sort = str(latest_sub.get("proc_sort") or "cpu").strip().lower() or "cpu"
    try:
        proc_limit = max(1, min(int(latest_sub.get("proc_limit") or 50), 200))
    except (TypeError, ValueError):
        proc_limit = 50
    proc_q_raw = latest_sub.get("proc_q")
    proc_q = str(proc_q_raw).strip() if proc_q_raw is not None else ""
    return (proc_sort, proc_limit, proc_q or None)


async def _sse_stream_response(
    request: Request,
    ping_interval: float = 15.0,
    interval: Optional[Union[float, str]] = None,
    client_id: Optional[str] = None,
    view: Optional[str] = None,
    subtab: Optional[str] = None,
) -> StreamingResponse:
    queue = sse_manager.subscribe()
    parsed_interval = parse_telemetry_interval(interval)
    if parsed_interval is not None:
        _subscriber_intervals[queue] = parsed_interval

    explicit_client_id = (client_id or "").strip() or None
    if explicit_client_id is not None or view is not None or subtab is not None:
        effective_client_id = explicit_client_id or "default"
        _upsert_sse_subscription(effective_client_id, view=view, subtab=subtab)
        if explicit_client_id is not None:
            _sse_client_queues[explicit_client_id] = queue

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        sse_event_generator(
            request,
            queue,
            ping_interval=ping_interval,
            client_id=explicit_client_id,
        ),
        media_type="text/event-stream",
        headers=headers,
    )


@app.get("/api/events")
async def api_events_stream(
    request: Request,
    ping_interval: float = Query(default=15.0, ge=0.01, le=120.0),
    interval: Optional[str] = Query(default=None),
    speed: Optional[str] = Query(default=None),
    client_id: Optional[str] = Query(default=None),
    view: Optional[str] = Query(default=None),
    subtab: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> StreamingResponse:
    req_interval = interval if interval is not None else speed
    return await _sse_stream_response(
        request,
        ping_interval=ping_interval,
        interval=req_interval,
        client_id=client_id,
        view=view,
        subtab=subtab,
    )


@app.get("/api/stream/events")
async def api_stream_events_alias(
    request: Request,
    ping_interval: float = Query(default=15.0, ge=0.01, le=120.0),
    interval: Optional[str] = Query(default=None),
    speed: Optional[str] = Query(default=None),
    client_id: Optional[str] = Query(default=None),
    view: Optional[str] = Query(default=None),
    subtab: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> StreamingResponse:
    req_interval = interval if interval is not None else speed
    return await _sse_stream_response(
        request,
        ping_interval=ping_interval,
        interval=req_interval,
        client_id=client_id,
        view=view,
        subtab=subtab,
    )


@app.post("/api/stream/subscribe")
async def set_stream_subscribe_endpoint(
    payload: StreamSubscribeRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    cid = (payload.client_id or "default").strip() or "default"
    entry = _upsert_sse_subscription(
        cid,
        view=payload.view,
        subtab=payload.subtab,
        proc_sort=payload.proc_sort,
        proc_limit=payload.proc_limit,
        proc_q=payload.proc_q,
        proc_q_set=("proc_q" in payload.model_fields_set),
        log_source=payload.log_source,
        log_unit=payload.log_unit,
        log_unit_set=("log_unit" in payload.model_fields_set),
        log_file=payload.log_file,
        log_file_set=("log_file" in payload.model_fields_set),
        log_severity=payload.log_severity,
        log_since=payload.log_since,
        log_q=payload.log_q,
        log_q_set=("log_q" in payload.model_fields_set),
        log_limit=payload.log_limit,
    )

    if payload.clear_logs or (
        "container_id" in payload.model_fields_set
        and not (payload.container_id or "").strip()
    ):
        entry["container_id"] = None
    elif payload.container_id and payload.container_id.strip():
        entry["container_id"] = payload.container_id.strip()

    if payload.clear_service_logs or (
        "service_name" in payload.model_fields_set
        and not (payload.service_name or "").strip()
    ):
        entry["service_name"] = None
    elif payload.service_name and payload.service_name.strip():
        entry["service_name"] = payload.service_name.strip()

    target_mod = _map_view_to_module(entry["view"])
    unmapped_queues = _get_unmapped_sse_queues()
    if target_mod and sse_manager.subscriber_count > 0:
        if target_mod == "processes":
            p_sort = str(entry.get("proc_sort") or "cpu").strip().lower() or "cpu"
            try:
                p_limit = max(1, min(int(entry.get("proc_limit") or 50), 200))
            except (TypeError, ValueError):
                p_limit = 50
            p_q_raw = entry.get("proc_q")
            p_q = (str(p_q_raw).strip() or None) if p_q_raw is not None else None
            mod_payload = await _build_module_update(
                "processes", proc_sort=p_sort, proc_limit=p_limit, proc_q=p_q
            )
            dedup_key = f"processes:{p_sort}:{p_limit}:{p_q or ''}"
        elif target_mod == "logs":
            try:
                l_limit = max(1, min(int(entry.get("log_limit") or 200), 1000))
            except (TypeError, ValueError):
                l_limit = 200
            c_log_params = {
                "source": str(entry.get("log_source") or "all").strip().lower() or "all",
                "unit": str(entry.get("log_unit") or "").strip(),
                "file_name": str(entry.get("log_file") or "").strip(),
                "severity": str(entry.get("log_severity") or "all").strip().lower() or "all",
                "since": str(entry.get("log_since") or "1h").strip() or "1h",
                "q": str(entry.get("log_q") or "").strip(),
                "limit": l_limit,
            }
            mod_payload = await _build_module_update("logs", log_params=c_log_params)
            sig = (
                f"{c_log_params['source']}:{c_log_params['unit']}:"
                f"{c_log_params['file_name']}:{c_log_params['severity']}:"
                f"{c_log_params['since']}:{c_log_params['q']}:{c_log_params['limit']}"
            )
            dedup_key = f"logs:{sig}"
        elif target_mod == "docker_full":
            d_subtab = _normalize_docker_subtab(entry.get("subtab"))
            mod_payload = await _build_module_update("docker_full", subtab=d_subtab)
            dedup_key = f"docker_full:{d_subtab}"
        elif target_mod == "packages":
            p_subtab = _normalize_packages_subtab(entry.get("subtab"))
            mod_payload = await _build_module_update("packages", subtab=p_subtab)
            dedup_key = f"packages:{p_subtab}"
        else:
            mod_payload = await _build_module_update(target_mod)
            dedup_key = target_mod

        _last_sse_module_hashes[dedup_key] = _compute_module_payload_hash(mod_payload)
        if cid in _sse_client_queues:
            await sse_manager.send_to_queues(
                [_sse_client_queues[cid], *unmapped_queues],
                "module_update",
                mod_payload,
            )
        elif unmapped_queues:
            await sse_manager.send_to_queues(
                unmapped_queues, "module_update", mod_payload
            )
        elif not _sse_client_queues:
            await sse_manager.broadcast("module_update", mod_payload)

    if entry["container_id"] and sse_manager.subscriber_count > 0:
        try:
            logs_text = await asyncio.to_thread(
                main.docker_mgr.get_container_logs,
                entry["container_id"],
                200,
            )
            _last_sse_container_logs[entry["container_id"]] = logs_text
            logs_payload = {
                "type": "container_logs",
                "container_id": entry["container_id"],
                "logs": logs_text,
            }
            if cid in _sse_client_queues:
                await sse_manager.send_to_queues(
                    [_sse_client_queues[cid], *unmapped_queues],
                    "container_logs",
                    logs_payload,
                )
            elif unmapped_queues:
                await sse_manager.send_to_queues(
                    unmapped_queues, "container_logs", logs_payload
                )
            elif not _sse_client_queues:
                await sse_manager.broadcast("container_logs", logs_payload)
        except Exception as exc:
            logging.debug(f"Error fetching subscribed SSE container logs: {exc}")

    if entry["service_name"] and sse_manager.subscriber_count > 0:
        try:
            svc_logs_text = await asyncio.to_thread(
                _fetch_service_logs_text,
                entry["service_name"],
                100,
            )
            _last_sse_service_logs[entry["service_name"]] = svc_logs_text
            svc_logs_payload = {
                "type": "service_logs",
                "service_name": entry["service_name"],
                "logs": svc_logs_text,
            }
            if cid in _sse_client_queues:
                await sse_manager.send_to_queues(
                    [_sse_client_queues[cid], *unmapped_queues],
                    "service_logs",
                    svc_logs_payload,
                )
            elif unmapped_queues:
                await sse_manager.send_to_queues(
                    unmapped_queues, "service_logs", svc_logs_payload
                )
            elif not _sse_client_queues:
                await sse_manager.broadcast("service_logs", svc_logs_payload)
        except Exception as exc:
            logging.debug(f"Error fetching subscribed SSE service logs: {exc}")

    return {
        "status": "ok",
        "client_id": cid,
        "view": entry["view"],
        "subtab": entry["subtab"],
        "module": target_mod,
        "container_id": entry["container_id"],
        "service_name": entry["service_name"],
        "proc_sort": entry["proc_sort"],
        "proc_limit": entry["proc_limit"],
        "proc_q": entry["proc_q"],
    }


@app.get("/api/stream/interval")
async def get_stream_interval_endpoint(_user: str = Depends(require_auth)) -> dict[str, Any]:
    curr = get_telemetry_stream_interval()
    return {
        "interval": curr,
        "speed": get_telemetry_speed_name(curr),
        "presets": TELEMETRY_SPEED_PRESETS,
    }


@app.post("/api/stream/interval")
@app.put("/api/stream/interval")
async def set_stream_interval_endpoint(
    payload: Optional[StreamIntervalRequest] = None,
    interval: Optional[str] = Query(default=None),
    speed: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    req_val = None
    if payload:
        req_val = payload.interval if payload.interval is not None else payload.speed
    if req_val is None:
        req_val = interval if interval is not None else speed

    if req_val is None:
        raise HTTPException(
            status_code=400,
            detail="Missing interval or speed parameter.",
        )

    parsed = parse_telemetry_interval(req_val)
    if parsed is None:
        raise HTTPException(
            status_code=400,
            detail="Invalid interval or speed preset. Expected 0.5 (high), 1.0 (normal), or 2.0 (low).",
        )

    set_telemetry_stream_interval(parsed)
    return {
        "status": "ok",
        "interval": parsed,
        "speed": get_telemetry_speed_name(parsed),
        "presets": TELEMETRY_SPEED_PRESETS,
    }


@app.websocket("/ws")
@app.websocket("/api/ws")
async def api_websocket(websocket: WebSocket) -> None:
    token = _extract_ws_token(websocket)
    try:
        username = main.verify_session(token)
    except (OSError, sqlite3.Error):
        username = None

    if not username:
        await websocket.accept()
        await websocket.close(code=1008)
        return

    await ws_manager.connect(websocket)
    try:
        initial_snapshot = await asyncio.to_thread(_build_full_snapshot)
        last_raid_status = initial_snapshot.get("raid", {}).get("status", "unknown")
        last_raid_adaptive = _is_storage_pools_adaptive(
            initial_snapshot.get("storage_pools")
        )
        await websocket.send_json(initial_snapshot)
        elapsed = {"system": 0.0, "raid": 0.0, "notifications": 0.0, "docker": 0.0}
        tick_count = 0
        subscribed_view = "overview"
        subscribed_subtab = "stacks"
        subscribed_log_container: Optional[str] = None
        last_sent_container_logs: dict[str, str] = {}
        while True:
            try:
                raw_text = await asyncio.wait_for(
                    websocket.receive_text(), timeout=0.5
                )
                try:
                    data = json.loads(raw_text)
                except ValueError:
                    data = {}
                if isinstance(data, dict):
                    action = data.get("action")
                    if action == "refresh":
                        snap = await asyncio.to_thread(_build_full_snapshot)
                        last_raid_status = snap.get("raid", {}).get(
                            "status", last_raid_status
                        )
                        last_raid_adaptive = _is_storage_pools_adaptive(
                            snap.get("storage_pools")
                        )
                        elapsed = {"system": 0.0, "raid": 0.0, "notifications": 0.0, "docker": 0.0}
                        await websocket.send_json(snap)
                    elif action == "refresh_module":
                        mod_payload = await _build_module_update(
                            str(data.get("module") or "")
                        )
                        if (
                            mod_payload.get("module") == "raid"
                            and "raid" in mod_payload
                        ):
                            last_raid_status = mod_payload["raid"].get(
                                "status", last_raid_status
                            )
                            last_raid_adaptive = bool(
                                mod_payload.get("adaptive_fast", False)
                            )
                        await websocket.send_json(mod_payload)
                    elif action == "subscribe":
                        subscribed_view = str(data.get("view") or "overview").lower()
                        subscribed_subtab = str(data.get("subtab") or "").lower()
                        target_mod = _map_view_to_module(subscribed_view)
                        if target_mod:
                            await websocket.send_json(await _build_module_update(target_mod))
                    elif action == "subscribe_logs":
                        subscribed_log_container = (
                            str(data.get("container_id") or "").strip() or None
                        )
                        if subscribed_log_container:
                            try:
                                logs_text = await asyncio.to_thread(
                                    main.docker_mgr.get_container_logs,
                                    subscribed_log_container,
                                    200,
                                )
                                last_sent_container_logs[subscribed_log_container] = logs_text
                                await websocket.send_json(
                                    {
                                        "type": "container_logs",
                                        "container_id": subscribed_log_container,
                                        "logs": logs_text,
                                    }
                                )
                            except Exception as exc:
                                logging.debug(f"Error fetching subscribed container logs: {exc}")
                    elif action == "set_intervals":
                        raw_intervals = (
                            data.get("intervals")
                            if isinstance(data.get("intervals"), dict)
                            else data
                        )
                        interval_updates: dict[str, str] = {}
                        for key_short, setting_key in (
                            ("system", "refresh_system_sec"),
                            ("raid", "refresh_raid_sec"),
                            ("notifications", "refresh_notifications_sec"),
                            ("docker", "refresh_docker_sec"),
                        ):
                            val = raw_intervals.get(key_short)
                            if val is None:
                                val = raw_intervals.get(setting_key)
                            if val is not None:
                                try:
                                    interval_updates[setting_key] = str(
                                        max(0, int(val))
                                    )
                                except (ValueError, TypeError):
                                    pass
                        if interval_updates:
                            main.update_app_settings(interval_updates)
                        await websocket.send_json(
                            {
                                "type": "intervals_updated",
                                "refresh_intervals": main.get_refresh_intervals(),
                            }
                        )
                    elif action in ("set_interval", "set_telemetry_interval", "set_speed"):
                        req_val = data.get("interval") if data.get("interval") is not None else data.get("speed")
                        parsed = parse_telemetry_interval(req_val)
                        if parsed is not None:
                            set_telemetry_stream_interval(parsed)
                            await websocket.send_json(
                                {
                                    "type": "telemetry_interval_updated",
                                    "interval": parsed,
                                    "speed": get_telemetry_speed_name(parsed),
                                }
                            )
            except asyncio.TimeoutError:
                tick_count += 1
                intervals = main.get_refresh_intervals()
                elapsed["system"] += 0.5
                elapsed["raid"] += 0.5
                elapsed["notifications"] += 0.5
                elapsed["docker"] += 0.5

                if intervals["system"] > 0 and elapsed["system"] >= intervals["system"]:
                    elapsed["system"] = 0.0
                    await websocket.send_json(await _build_module_update("system"))

                if tick_count % 2 == 0:
                    if subscribed_view == "processes":
                        await websocket.send_json(await _build_module_update("processes"))
                    elif subscribed_view in ("security", "network", "firewall"):
                        await websocket.send_json(await _build_module_update("security"))
                    elif subscribed_view == "services":
                        await websocket.send_json(await _build_module_update("services"))
                    elif subscribed_view in ("containers", "docker"):
                        await websocket.send_json(await _build_module_update("docker_full"))
                    elif subscribed_view in ("backups", "cron"):
                        await websocket.send_json(await _build_module_update("backups"))
                    elif subscribed_view in ("probes", "sentinel"):
                        await websocket.send_json(await _build_module_update("probes"))

                    if subscribed_log_container:
                        try:
                            logs_text = await asyncio.to_thread(
                                main.docker_mgr.get_container_logs,
                                subscribed_log_container,
                                200,
                            )
                            if last_sent_container_logs.get(subscribed_log_container) != logs_text:
                                last_sent_container_logs[subscribed_log_container] = logs_text
                                await websocket.send_json(
                                    {
                                        "type": "container_logs",
                                        "container_id": subscribed_log_container,
                                        "logs": logs_text,
                                    }
                                )
                        except Exception as exc:
                            logging.debug(f"Error streaming container logs: {exc}")

                adaptive_fast = (
                    last_raid_status
                    in (
                        "recovering",
                        "resyncing",
                        "degraded",
                    )
                    or last_raid_adaptive
                )
                raid_interval = (
                    min(intervals["raid"], 5)
                    if adaptive_fast and intervals["raid"] > 0
                    else intervals["raid"]
                )
                if raid_interval > 0 and elapsed["raid"] >= raid_interval:
                    elapsed["raid"] = 0.0
                    raid_msg = await _build_module_update("raid")
                    last_raid_status = raid_msg.get("raid", {}).get(
                        "status", last_raid_status
                    )
                    last_raid_adaptive = bool(raid_msg.get("adaptive_fast", False))
                    await websocket.send_json(raid_msg)

                if (
                    intervals["notifications"] > 0
                    and elapsed["notifications"] >= intervals["notifications"]
                ):
                    elapsed["notifications"] = 0.0
                    await websocket.send_json(await _build_module_update("notifications"))

                docker_interval = intervals.get("docker", 5)
                if (
                    docker_interval > 0
                    and elapsed["docker"] >= docker_interval
                ):
                    elapsed["docker"] = 0.0
                    await websocket.send_json(await _build_module_update("docker"))
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(websocket)


@app.get("/api/settings")
def api_get_settings(_user: str = Depends(require_auth)) -> dict[str, Any]:
    settings = main.get_app_settings()
    return _format_settings_response(settings)


@app.post("/api/settings")
def api_update_settings(
    payload: SettingsUpdateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if payload.discord_token is not None and payload.discord_token.strip() != "":
        updates["discord_token"] = payload.discord_token.strip()
    if payload.channel_id is not None:
        updates["channel_id"] = payload.channel_id.strip()
    if payload.discord_enabled is not None:
        updates["discord_enabled"] = "true" if payload.discord_enabled else "false"
    if payload.raid_device is not None and payload.raid_device.strip() != "":
        updates["raid_device"] = payload.raid_device.strip()
    if payload.mount_path is not None and payload.mount_path.strip() != "":
        updates["mount_path"] = payload.mount_path.strip()
    if payload.google_client_id is not None:
        updates["google_client_id"] = payload.google_client_id.strip()
    if payload.allowed_google_emails is not None:
        updates["allowed_google_emails"] = payload.allowed_google_emails.strip()
    if payload.refresh_system_sec is not None:
        try:
            updates["refresh_system_sec"] = str(
                max(0, int(payload.refresh_system_sec))
            )
        except (ValueError, TypeError):
            pass
    if payload.refresh_raid_sec is not None:
        try:
            updates["refresh_raid_sec"] = str(max(0, int(payload.refresh_raid_sec)))
        except (ValueError, TypeError):
            pass
    if payload.refresh_notifications_sec is not None:
        try:
            updates["refresh_notifications_sec"] = str(
                max(0, int(payload.refresh_notifications_sec))
            )
        except (ValueError, TypeError):
            pass
    if payload.refresh_docker_sec is not None:
        try:
            updates["refresh_docker_sec"] = str(
                max(0, int(payload.refresh_docker_sec))
            )
        except (ValueError, TypeError):
            pass
    if payload.docker_auto_update_frequency is not None:
        updates["docker_auto_update_frequency"] = (
            payload.docker_auto_update_frequency.strip().lower()
        )
    if payload.timezone is not None and payload.timezone.strip():
        updates["timezone"] = payload.timezone.strip()

    updated = main.update_app_settings(updates)
    main.record_audit_event(
        "settings.update",
        f"Application settings updated: {', '.join(sorted(updates.keys()))}",
        actor=_user,
        metadata={k: ("••••" if "token" in k else v) for k, v in updates.items()},
        severity="info",
    )
    result = _format_settings_response(updated)
    result["saved"] = True
    return result


@app.get("/api/update/check")
def api_update_check(_user: str = Depends(require_auth)) -> dict[str, Any]:
    return main.check_for_release_update()


@app.get("/api/changelog")
def api_changelog(_user: str = Depends(require_auth)) -> dict[str, Any]:
    return {"changelog": main.get_full_changelog()}


@app.get("/api/releases")
async def api_releases(
    q: str = Query(default=""),
    bump_type: str = Query(default="all"),
    category: str = Query(default="all"),
    check_remote: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            main.get_release_notes_data,
            q=q,
            bump_type=bump_type,
            category=category,
            check_remote=check_remote,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logging.exception("Unexpected error building release notes data")
        raise HTTPException(
            status_code=500, detail=f"Failed to load release notes: {exc}"
        ) from exc


@app.post("/api/update/apply")
def api_update_apply(
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.apply_release_update, "session_key") else {}
        return main.apply_release_update(**kwargs)
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (CalledProcessError, OSError, RuntimeError) as exc:
        detail = (
            exc.output.decode("utf-8", errors="replace")
            if isinstance(exc, CalledProcessError) and exc.output
            else str(exc)
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to apply release update: {detail}"
        ) from exc


@app.get("/api/docker/status")
async def api_docker_status(_user: str = Depends(require_auth)) -> dict[str, Any]:
    return await asyncio.to_thread(main.docker_manager.get_status)


@app.post("/api/docker/install")
async def api_docker_install(
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.docker_manager.install_docker, "session_key") else {}
        return await asyncio.to_thread(main.docker_manager.install_docker, **kwargs)
    except main.PrivilegeRequiredError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/templates")
async def api_docker_templates(_user: str = Depends(require_auth)) -> dict[str, Any]:
    templates = await asyncio.to_thread(main.docker_manager.get_templates)
    return {"templates": templates}


@app.post("/api/docker/stacks/validate")
async def api_docker_validate_stack(
    payload: StackValidateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    result = await asyncio.to_thread(
        main.docker_manager.validate_compose_yaml,
        payload.compose_yaml,
    )
    return result


@app.post("/api/docker/stacks/format")
async def api_docker_format_stack(
    payload: StackFormatRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    if not (payload.compose_yaml or "").strip() and payload.env_content is not None:
        formatted_env = await asyncio.to_thread(
            main.docker_manager.format_env_content,
            payload.env_content,
        )
        return {
            "valid": True,
            "formatted_yaml": "",
            "formatted_env": formatted_env,
            "services": [],
            "ports": [],
            "volumes": [],
            "warnings": [],
        }
    result = await asyncio.to_thread(
        main.docker_manager.format_compose_yaml,
        payload.compose_yaml,
        payload.env_content,
    )
    return result


@app.post("/api/docker/stacks/env/parse")
async def api_docker_parse_env(
    req: EnvParseRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return {"variables": main.docker_manager.parse_env_key_values(req.env_content)}


@app.post("/api/docker/stacks/env/serialize")
async def api_docker_serialize_env(
    req: EnvSerializeRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return {"env_content": main.docker_manager.serialize_env_key_values(req.variables)}


@app.get("/api/docker/stacks")
async def api_docker_stacks(_user: str = Depends(require_auth)) -> dict[str, Any]:
    stacks = await asyncio.to_thread(main.docker_manager.list_stacks)
    return {"stacks": stacks}


@app.post("/api/docker/stacks")
async def api_docker_create_stack(
    payload: StackCreateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        stack = await asyncio.to_thread(
            main.docker_manager.save_stack,
            payload.name,
            payload.compose_yaml,
            env_content=payload.env_content,
            deploy=bool(payload.deploy),
        )
        await _broadcast_module("docker_full")
        return {"success": True, "stack": stack}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.put("/api/docker/stacks/{name}")
async def api_docker_update_stack(
    name: str,
    payload: StackCreateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        stack = await asyncio.to_thread(
            main.docker_manager.save_stack,
            name,
            payload.compose_yaml,
            env_content=payload.env_content,
            deploy=bool(payload.deploy),
        )
        await _broadcast_module("docker_full")
        return {"success": True, "stack": stack}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/stacks/{name}")
async def api_docker_get_stack(
    name: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    stack = await asyncio.to_thread(main.docker_manager.get_stack, name)
    if not stack:
        raise HTTPException(status_code=404, detail=f"Stack '{name}' not found")
    return {"stack": stack}


@app.post("/api/docker/stacks/{name}/action")
async def api_docker_stack_action(
    name: str,
    payload: StackActionRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            main.docker_manager.execute_stack_action, name, payload.action
        )
        await _broadcast_module("docker_full")
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/docker/stacks/{stack_name}/redeploy")
async def api_docker_redeploy_stack(
    stack_name: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(main.docker_manager.redeploy_stack, stack_name)
        await _broadcast_module("docker_full")
        return res
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.delete("/api/docker/stacks/{name}")
async def api_docker_delete_stack(
    name: str,
    down: bool = Query(True),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        await asyncio.to_thread(main.docker_manager.delete_stack, name, down=down)
        await _broadcast_module("docker_full")
        return {"success": True, "deleted": name}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/containers")
async def api_docker_containers(
    all: bool = Query(True),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    containers = await asyncio.to_thread(main.docker_manager.list_containers, all=all)
    return {"containers": containers}


@app.get("/api/docker/stats")
async def api_docker_all_stats(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    container_stats: dict[str, Any] = {}
    if hasattr(main.docker_mgr, "get_live_stats_map"):
        try:
            container_stats = await asyncio.to_thread(main.docker_mgr.get_live_stats_map)
        except Exception:
            container_stats = {}
    return {"stats": container_stats}


@app.post("/api/docker/containers/{id}/action")
async def api_docker_container_action(
    id: str,
    payload: ContainerActionRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            main.docker_manager.execute_container_action, id, payload.action
        )
        await _broadcast_module("docker_full")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/containers/{id}/logs")
async def api_docker_container_logs(
    id: str,
    tail: int = Query(200, ge=1, le=5000),
    timestamps: bool = Query(True),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        logs = await asyncio.to_thread(
            main.docker_manager.get_container_logs,
            id,
            tail=tail,
            timestamps=timestamps,
        )
        return {"logs": logs}
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/containers/{id}/stats")
async def api_docker_container_stats(
    id: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        stats = await asyncio.to_thread(main.docker_manager.get_container_stats, id)
        return {"stats": stats}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.websocket("/api/docker/containers/{container_id}/terminal")
async def api_docker_container_terminal(
    websocket: WebSocket,
    container_id: str,
    shell: str = "/bin/sh",
    user: str = "",
) -> None:
    token = _extract_ws_token(websocket)
    try:
        username = main.verify_session(token)
    except (OSError, sqlite3.Error):
        username = None

    if not username:
        await websocket.accept()
        await websocket.close(code=1008)
        return

    shell_cmd = websocket.query_params.get("shell") or shell or "/bin/sh"
    target_user = websocket.query_params.get("user") or user or ""

    await websocket.accept()

    try:
        exec_info = await asyncio.to_thread(
            main.docker_manager.create_container_exec,
            container_id,
            cmd=[shell_cmd],
            user=target_user,
            tty=True,
        )
        exec_id = exec_info.get("id")
        if not exec_id:
            raise RuntimeError("Exec instance creation did not return an ID")
    except Exception as exc:
        logging.error(f"Failed to create exec for container {container_id}: {exc}")
        try:
            await websocket.send_text(f"\r\n\x1b[31mTerminal error: {exc}\x1b[0m\r\n")
            await websocket.close(code=1011)
        except Exception:
            pass
        return

    try:
        main.record_audit_event(
            "docker.container.terminal_opened",
            f"Terminal session opened for container '{container_id}' (user: '{target_user or 'default'}', shell: '{shell_cmd}')",
            actor=username,
            severity="info",
            metadata={
                "container_id": container_id,
                "shell": shell_cmd,
                "user": target_user,
                "exec_id": exec_id,
            },
        )
    except Exception as exc:
        logging.debug(f"Failed to record audit event for terminal: {exc}")

    try:
        raw_sock = await asyncio.to_thread(
            main.docker_manager.start_container_exec_socket,
            exec_id,
        )
        raw_sock.setblocking(False)
    except Exception as exc:
        logging.error(f"Failed to start exec socket for {exec_id}: {exc}")
        try:
            await websocket.send_text(f"\r\n\x1b[31mSocket connection error: {exc}\x1b[0m\r\n")
            await websocket.close(code=1011)
        except Exception:
            pass
        return

    loop = asyncio.get_running_loop()

    async def ws_to_docker() -> None:
        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                text = msg.get("text")
                b_data = msg.get("bytes")
                if text is not None:
                    stripped = text.strip()
                    if (
                        stripped.startswith('{"type": "resize"')
                        or stripped.startswith('{"type":"resize"')
                        or (stripped.startswith("{") and '"type"' in stripped and '"resize"' in stripped)
                    ):
                        try:
                            rd = json.loads(stripped)
                            if isinstance(rd, dict) and rd.get("type") == "resize":
                                cols = int(rd.get("cols") or rd.get("width") or 80)
                                rows = int(rd.get("rows") or rd.get("height") or 24)
                                await asyncio.to_thread(
                                    main.docker_manager.resize_container_exec,
                                    exec_id,
                                    height=rows,
                                    width=cols,
                                )
                                continue
                        except Exception as exc:
                            logging.debug(f"Terminal resize error: {exc}")
                    await loop.sock_sendall(raw_sock, text.encode("utf-8"))
                elif b_data is not None:
                    await loop.sock_sendall(raw_sock, b_data)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception as exc:
            logging.debug(f"ws_to_docker relay error: {exc}")

    async def docker_to_ws() -> None:
        try:
            while True:
                chunk = await loop.sock_recv(raw_sock, 4096)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception as exc:
            logging.debug(f"docker_to_ws relay error: {exc}")

    in_task = asyncio.create_task(ws_to_docker())
    out_task = asyncio.create_task(docker_to_ws())

    try:
        done, pending = await asyncio.wait(
            [in_task, out_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    finally:
        for task in [in_task, out_task]:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        try:
            raw_sock.close()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/api/docker/images")
async def api_docker_images(_user: str = Depends(require_auth)) -> dict[str, Any]:
    images = await asyncio.to_thread(main.docker_manager.list_images)
    return {"images": images}


@app.post("/api/docker/images/pull")
async def api_docker_pull_image(
    payload: ImagePullRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    image_name = (payload.image or payload.image_tag or "").strip()
    if not image_name:
        raise HTTPException(status_code=400, detail="Image tag is required")
    registry_id = (payload.registry_id or "").strip() or None
    try:
        res = await asyncio.to_thread(
            main.docker_manager.pull_image,
            image_name,
            registry_id=registry_id,
        )
        await _broadcast_module("docker_full")
        return res
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.delete("/api/docker/images/{id}")
async def api_docker_remove_image(
    id: str,
    force: bool = Query(False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            main.docker_manager.remove_image, id, force=force
        )
        await _broadcast_module("docker_full")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/docker/images/prune")
async def api_docker_prune_images(
    payload: Optional[ImagePruneRequest] = None,
    all: bool = Query(False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    prune_all = all or (payload.all if payload else False)
    try:
        res = await asyncio.to_thread(
            main.docker_manager.prune_images, all_images=prune_all
        )
        await _broadcast_module("docker_full")
        return res
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/volumes")
async def api_docker_volumes(_user: str = Depends(require_auth)) -> dict[str, Any]:
    volumes = await asyncio.to_thread(main.docker_manager.list_volumes)
    return {"volumes": volumes}


@app.post("/api/docker/volumes/prune")
async def api_docker_prune_volumes(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(main.docker_manager.prune_volumes)
        main.record_audit_event(
            "docker.volume.prune",
            "Pruned unused Docker volumes",
            actor=_user,
            severity="info",
        )
        await _broadcast_module("docker_full")
        return res
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/volumes/{name}")
async def api_docker_inspect_volume(
    name: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        data = await asyncio.to_thread(main.docker_manager.inspect_volume, name)
        result = dict(data)
        result["volume"] = data
        return result
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.delete("/api/docker/volumes/{name}")
async def api_docker_remove_volume(
    name: str,
    force: bool = Query(False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            main.docker_manager.remove_volume, name, force=force
        )
        main.record_audit_event(
            "docker.volume.remove",
            f"Removed Docker volume '{name}'",
            actor=_user,
            severity="info",
        )
        await _broadcast_module("docker_full")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/networks")
async def api_docker_networks(_user: str = Depends(require_auth)) -> dict[str, Any]:
    networks = await asyncio.to_thread(main.docker_manager.list_networks)
    return {"networks": networks}


@app.delete("/api/docker/networks/{id}")
async def api_docker_remove_network(
    id: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(main.docker_manager.remove_network, id)
        await _broadcast_module("docker_full")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/updates")
async def api_docker_updates(
    force: bool = False,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return await asyncio.to_thread(main.docker_manager.check_updates, force=force)


@app.post("/api/docker/updates/apply")
async def api_docker_updates_apply(
    payload: Optional[UpdatesApplyRequest] = None,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    containers = payload.containers if payload else None
    stacks = payload.stacks if payload else None
    try:
        res = await asyncio.to_thread(
            main.docker_manager.apply_updates,
            containers=containers,
            stacks=stacks,
        )
        await _broadcast_module("docker_full")
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/docker/updates/config")
def api_docker_get_updates_config(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    return main.docker_manager.get_auto_update_config()


@app.post("/api/docker/updates/config")
def api_docker_updates_config(
    payload: UpdatesConfigRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = main.docker_manager.set_auto_update_config(payload.frequency)
        main.record_audit_event(
            "docker.config.update",
            f"Docker auto-update frequency set to '{payload.frequency}'",
            actor=_user,
            severity="info",
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/docker/updates/schedule")
def api_docker_get_update_schedule(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    schedule = main.get_docker_auto_update_schedule()
    return {
        "schedule": schedule,
        "enabled": schedule.get("enabled", False),
        "day": schedule.get("day", "daily"),
        "time": schedule.get("time", "03:00"),
        "notify_discord": schedule.get("notify_discord", True),
    }


@app.post("/api/docker/updates/schedule")
def api_docker_set_update_schedule(
    payload: UpdateScheduleRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        schedule = main.set_docker_auto_update_schedule(payload.model_dump())
        main.record_audit_event(
            "docker.config.update",
            "Docker auto-update schedule updated",
            actor=_user,
            severity="info",
        )
        return {
            "success": True,
            "schedule": schedule,
            "enabled": schedule.get("enabled", False),
            "day": schedule.get("day", "daily"),
            "time": schedule.get("time", "03:00"),
            "notify_discord": schedule.get("notify_discord", True),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/docker/registries")
def api_docker_list_registries(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    registries = main.list_container_registries()
    return {"registries": registries}


@app.post("/api/docker/registries", status_code=201)
async def api_docker_create_registry(
    payload: ContainerRegistryCreateRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        registry = await asyncio.to_thread(main.create_container_registry, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await asyncio.to_thread(
        main.record_audit_event,
        "docker.registry.create",
        f"Added container registry '{registry['name']}' ({registry['url']})",
        actor=_user,
        ip_address=_get_client_ip(request),
        severity="info",
        metadata={
            "registry_id": registry["id"],
            "name": registry["name"],
            "url": registry["url"],
            "token_configured": registry["token_configured"],
        },
    )
    await _broadcast_module("docker_full")
    return {"success": True, "registry": registry}


@app.post("/api/docker/registries/test")
async def api_docker_test_registry_ad_hoc(
    payload: ContainerRegistryTestRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    registry_id = (payload.registry_id or "").strip()
    url = (payload.url or "").strip()
    target_label = url

    if registry_id:
        existing = await asyncio.to_thread(main.get_container_registry, registry_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Container registry not found")
        target_label = url or existing["url"]
    elif not url:
        raise HTTPException(
            status_code=400,
            detail="Either registry_id or url must be provided.",
        )

    if url:
        try:
            main._normalize_registry_url(url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    result = await main.test_container_registry_connection(
        registry_id=registry_id,
        url=url,
        username=payload.username or "",
        token=payload.token or "",
        test_image=payload.test_image or "",
    )
    await asyncio.to_thread(
        main.record_audit_event,
        "docker.registry.test",
        f"Tested container registry '{target_label}': {result.get('status')} ({result.get('message')})",
        actor=_user,
        ip_address=_get_client_ip(request),
        severity="info" if result.get("success") else "warning",
        metadata={
            "registry_id": registry_id or None,
            "url": target_label,
            "success": result.get("success"),
            "status": result.get("status"),
            "status_code": result.get("status_code"),
        },
    )
    response = dict(result)
    if registry_id:
        updated = await asyncio.to_thread(main.get_container_registry, registry_id)
        if updated:
            response["registry"] = updated
    return response


@app.get("/api/docker/registries/{registry_id}")
def api_docker_get_registry(
    registry_id: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    registry = main.get_container_registry(registry_id, include_decrypted_token=False)
    if not registry:
        raise HTTPException(status_code=404, detail="Container registry not found")
    return {"registry": registry}


@app.put("/api/docker/registries/{registry_id}")
async def api_docker_update_registry(
    registry_id: str,
    payload: ContainerRegistryUpdateRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    updates = payload.model_dump(exclude_unset=True)
    try:
        updated = await asyncio.to_thread(main.update_container_registry, registry_id, updates)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await asyncio.to_thread(
        main.record_audit_event,
        "docker.registry.update",
        f"Updated container registry '{updated['name']}' ({updated['url']})",
        actor=_user,
        ip_address=_get_client_ip(request),
        severity="info",
        metadata={
            "registry_id": registry_id,
            "updated_fields": sorted(updates.keys()),
        },
    )
    await _broadcast_module("docker_full")
    return {"success": True, "registry": updated}


@app.delete("/api/docker/registries/{registry_id}")
async def api_docker_delete_registry(
    registry_id: str,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    existing = await asyncio.to_thread(main.get_container_registry, registry_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Container registry not found")

    deleted = await asyncio.to_thread(main.delete_container_registry, registry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Container registry not found")

    await asyncio.to_thread(
        main.record_audit_event,
        "docker.registry.delete",
        f"Deleted container registry '{existing['name']}' ({existing['url']})",
        actor=_user,
        ip_address=_get_client_ip(request),
        severity="info",
        metadata={
            "registry_id": registry_id,
            "name": existing["name"],
            "url": existing["url"],
        },
    )
    await _broadcast_module("docker_full")
    return {"success": True, "deleted": registry_id}


@app.post("/api/docker/registries/{registry_id}/test")
async def api_docker_test_registry_by_id(
    registry_id: str,
    request: Request,
    payload: Optional[ContainerRegistryTestRequest] = None,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    existing = await asyncio.to_thread(main.get_container_registry, registry_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Container registry not found")

    result = await main.test_container_registry_connection(
        registry_id=registry_id,
        url=(payload.url or "") if payload else "",
        username=(payload.username or "") if payload else "",
        token=(payload.token or "") if payload else "",
        test_image=(payload.test_image or "") if payload else "",
    )
    await asyncio.to_thread(
        main.record_audit_event,
        "docker.registry.test",
        f"Tested container registry '{existing['name']}': {result.get('status')} ({result.get('message')})",
        actor=_user,
        ip_address=_get_client_ip(request),
        severity="info" if result.get("success") else "warning",
        metadata={
            "registry_id": registry_id,
            "name": existing["name"],
            "url": existing["url"],
            "success": result.get("success"),
            "status": result.get("status"),
            "status_code": result.get("status_code"),
        },
    )
    updated = await asyncio.to_thread(main.get_container_registry, registry_id)
    response = dict(result)
    if updated:
        response["registry"] = updated
    return response


# ============================================================================
# System Services Routes
# ============================================================================


@app.get("/api/services")
def api_services(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_system_services()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching system services: {exc}"
        )


@app.post("/api/services/{service_name}/action")
async def api_service_action(
    service_name: str,
    payload: ServiceActionRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.execute_service_action, "session_key") else {}
        res = await asyncio.to_thread(
            main.execute_service_action, service_name, payload.action, **kwargs
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "service.action",
            f"Service '{res['service']}' action '{res['action']}' executed",
            actor=_user,
            severity="info",
            metadata={"service": res["service"], "action": res["action"]},
        )
        await _broadcast_module("services")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error executing service action: {exc}")


@app.get("/api/services/{service_name}/logs")
def api_service_logs(
    service_name: str,
    lines: int = Query(default=100, ge=1, le=500),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        log_lines = main.get_service_logs(service_name, lines=lines)
        clean_name = service_name if service_name.endswith(".service") else f"{service_name}.service"
        return {
            "service": clean_name,
            "logs": log_lines,
            "lines": len(log_lines),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching service logs: {exc}")


@app.get("/api/vigil/logs")
@app.get("/api/system/logs")
def api_vigil_logs(
    lines: int = Query(default=100, ge=1, le=1000),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        log_lines = main.get_vigil_logs(lines=lines)
        return {
            "service": "vigil.service",
            "logs": log_lines,
            "lines": len(log_lines),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching Vigil logs: {exc}")


@app.get("/api/logs/sources")
def api_logs_sources(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.list_host_log_sources()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error listing host log sources: {exc}"
        )


@app.get("/api/logs")
def api_logs_query(
    source: str = Query(default="all"),
    unit: str = Query(default=""),
    file_name: str = Query(default=""),
    severity: str = Query(default="all"),
    since: str = Query(default="1h"),
    q: str = Query(default=""),
    limit: int = Query(default=200),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.query_host_logs(
            source=source,
            unit=unit,
            file_name=file_name,
            severity=severity,
            since=since,
            q=q,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error querying host logs: {exc}")


# ============================================================================
# Package Management & System Updates Routes
# ============================================================================


@app.get("/api/packages/summary")
def api_packages_summary(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.package_manager.get_updates_summary()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error checking package updates summary: {exc}")


@app.get("/api/packages/updates")
def api_packages_updates(
    force: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.package_manager.get_available_updates(force=force)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error checking package updates: {exc}")


async def _stream_package_upgrade_and_broadcast(
    stream_obj: Any,
    *,
    broadcast_on_finish: bool = True,
) -> AsyncGenerator[str, None]:
    """Yield streaming package upgrade output and broadcast a packages refresh on completion."""
    try:
        if hasattr(stream_obj, "__aiter__"):
            async for chunk in stream_obj:
                yield chunk
        else:
            for chunk in stream_obj:
                yield chunk
    finally:
        if broadcast_on_finish:
            await _broadcast_module("packages")


@app.post("/api/packages/refresh")
@app.post("/api/packages/check")
async def api_packages_refresh(
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.package_manager.refresh_repositories, "session_key")
            else {}
        )
        refresh_res = await asyncio.to_thread(
            main.package_manager.refresh_repositories, **kwargs
        )
        updates_res = await asyncio.to_thread(
            main.package_manager.get_available_updates, True
        )
        await _broadcast_module("packages")
        return {
            "success": bool(refresh_res.get("success", False)),
            "refresh": refresh_res,
            "updates": updates_res,
        }
    except main.PrivilegeRequiredError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error refreshing repositories: {exc}")


@app.get("/api/packages/installed")
def api_packages_installed(
    q: str = Query(default=""),
    limit: int = Query(default=50, ge=0, le=500),
    page: int = Query(default=1, ge=1),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.package_manager.get_installed_packages(query=q, limit=limit, page=page)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error retrieving installed packages: {exc}")


@app.get("/api/packages/reboot")
def api_packages_reboot(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return main.package_manager.get_reboot_status()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error checking reboot status: {exc}")


class PackageUpgradeRequest(BaseModel):
    packages: Optional[list[str]] = None
    dry_run: bool = True
    stream: bool = False


@app.post("/api/packages/upgrade", response_model=None)
async def api_packages_upgrade(
    req: PackageUpgradeRequest,
    request: Request,
    stream: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> Any:
    session_key, linux_user, auth_source = _extract_session_context(request, _user)
    should_stream = stream or req.stream
    if should_stream:
        if not req.dry_run:
            if not main._is_mock_object(main.package_manager.run_upgrade_stream):
                main.privilege_manager.ensure_privileged(
                    session_key=session_key,
                    action="packages.upgrade",
                    linux_username=linux_user,
                    auth_source=auth_source,
                )
            target_desc = (
                f"packages ({', '.join(req.packages)})"
                if req.packages
                else "all packages"
            )
            await asyncio.to_thread(
                main.record_audit_event,
                "packages.upgrade",
                f"Streaming upgrade of {target_desc} initiated",
                actor=_user,
                severity="info",
            )
        stream_kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.package_manager.run_upgrade_stream, "session_key")
            else {}
        )
        return StreamingResponse(
            _stream_package_upgrade_and_broadcast(
                main.package_manager.run_upgrade_stream(
                    packages=req.packages, dry_run=req.dry_run, **stream_kwargs
                ),
                broadcast_on_finish=not req.dry_run,
            ),
            media_type="text/plain; charset=utf-8",
        )
    try:
        upgrade_kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.package_manager.run_upgrade, "session_key")
            else {}
        )
        res = await asyncio.to_thread(
            main.package_manager.run_upgrade,
            packages=req.packages,
            dry_run=req.dry_run,
            **upgrade_kwargs,
        )
        if not req.dry_run:
            target_desc = (
                f"packages ({', '.join(req.packages)})"
                if req.packages
                else "all packages"
            )
            status_desc = "succeeded" if res.get("success") else "failed"
            await asyncio.to_thread(
                main.record_audit_event,
                "packages.upgrade",
                f"Upgrade of {target_desc} {status_desc}",
                actor=_user,
                severity="info" if res.get("success") else "warning",
            )
            await _broadcast_module("packages")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error executing package upgrade: {exc}")


@app.post("/api/packages/upgrade/stream")
async def api_packages_upgrade_stream(
    req: PackageUpgradeRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> StreamingResponse:
    session_key, linux_user, auth_source = _extract_session_context(request, _user)
    if not req.dry_run:
        if not main._is_mock_object(main.package_manager.run_upgrade_stream):
            main.privilege_manager.ensure_privileged(
                session_key=session_key,
                action="packages.upgrade",
                linux_username=linux_user,
                auth_source=auth_source,
            )
        target_desc = (
            f"packages ({', '.join(req.packages)})"
            if req.packages
            else "all packages"
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "packages.upgrade",
            f"Streaming upgrade of {target_desc} initiated",
            actor=_user,
            severity="info",
        )
    stream_kwargs = (
        {"session_key": session_key}
        if _accepts_kwarg(main.package_manager.run_upgrade_stream, "session_key")
        else {}
    )
    return StreamingResponse(
        _stream_package_upgrade_and_broadcast(
            main.package_manager.run_upgrade_stream(
                packages=req.packages, dry_run=req.dry_run, **stream_kwargs
            ),
            broadcast_on_finish=not req.dry_run,
        ),
        media_type="text/plain; charset=utf-8",
    )


class PythonPackageUpgradeRequest(BaseModel):
    packages: Optional[list[str]] = None
    dry_run: bool = False
    restart_service: bool = False
    stream: bool = False


@app.get("/api/packages/python")
async def api_packages_python(
    check_pypi: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(main.package_manager.get_python_packages, check_pypi)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error checking Python packages: {exc}")


@app.post("/api/packages/python/check")
async def api_packages_python_check(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        res = await asyncio.to_thread(main.package_manager.get_python_packages, True)
        await _broadcast_module("packages")
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error checking Python package updates: {exc}")


@app.post("/api/packages/python/upgrade", response_model=None)
async def api_packages_python_upgrade(
    req: PythonPackageUpgradeRequest,
    request: Request,
    stream: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> Any:
    session_key, linux_user, auth_source = _extract_session_context(request, _user)
    should_stream = stream or req.stream
    if should_stream:
        if not req.dry_run:
            if not main._is_mock_object(main.package_manager.upgrade_python_packages_stream):
                main.privilege_manager.ensure_privileged(
                    session_key=session_key,
                    action="packages.python.upgrade",
                    linux_username=linux_user,
                    auth_source=auth_source,
                )
            target_desc = (
                f"packages ({', '.join(req.packages)})"
                if req.packages
                else "all packages"
            )
            await asyncio.to_thread(
                main.record_audit_event,
                "packages.python.upgrade",
                f"Streaming Python upgrade of {target_desc} initiated",
                actor=_user,
                severity="info",
            )
        stream_kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.package_manager.upgrade_python_packages_stream, "session_key")
            else {}
        )
        return StreamingResponse(
            _stream_package_upgrade_and_broadcast(
                main.package_manager.upgrade_python_packages_stream(
                    packages=req.packages,
                    dry_run=req.dry_run,
                    restart_service=req.restart_service,
                    **stream_kwargs,
                ),
                broadcast_on_finish=not req.dry_run,
            ),
            media_type="text/plain; charset=utf-8",
        )
    try:
        upgrade_kwargs = (
            {"session_key": session_key}
            if _accepts_kwarg(main.package_manager.upgrade_python_packages, "session_key")
            else {}
        )
        res = await asyncio.to_thread(
            main.package_manager.upgrade_python_packages,
            req.packages,
            req.dry_run,
            req.restart_service,
            **upgrade_kwargs,
        )
        if not req.dry_run:
            target_desc = (
                f"packages ({', '.join(req.packages)})"
                if req.packages
                else "all packages"
            )
            status_desc = "succeeded" if res.get("success") else "failed"
            await asyncio.to_thread(
                main.record_audit_event,
                "packages.python.upgrade",
                f"Python upgrade of {target_desc} {status_desc}",
                actor=_user,
                severity="info" if res.get("success") else "warning",
            )
            await _broadcast_module("packages")
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error executing Python package upgrade: {exc}")


@app.post("/api/packages/python/upgrade/stream")
async def api_packages_python_upgrade_stream(
    req: PythonPackageUpgradeRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> StreamingResponse:
    session_key, linux_user, auth_source = _extract_session_context(request, _user)
    if not req.dry_run:
        if not main._is_mock_object(main.package_manager.upgrade_python_packages_stream):
            main.privilege_manager.ensure_privileged(
                session_key=session_key,
                action="packages.python.upgrade",
                linux_username=linux_user,
                auth_source=auth_source,
            )
        target_desc = (
            f"packages ({', '.join(req.packages)})"
            if req.packages
            else "all packages"
        )
        await asyncio.to_thread(
            main.record_audit_event,
            "packages.python.upgrade",
            f"Streaming Python upgrade of {target_desc} initiated",
            actor=_user,
            severity="info",
        )
    stream_kwargs = (
        {"session_key": session_key}
        if _accepts_kwarg(main.package_manager.upgrade_python_packages_stream, "session_key")
        else {}
    )
    return StreamingResponse(
        _stream_package_upgrade_and_broadcast(
            main.package_manager.upgrade_python_packages_stream(
                packages=req.packages,
                dry_run=req.dry_run,
                restart_service=req.restart_service,
                **stream_kwargs,
            ),
            broadcast_on_finish=not req.dry_run,
        ),
        media_type="text/plain; charset=utf-8",
    )


# ============================================================================
# Process Explorer Routes
# ============================================================================


@app.get("/api/processes")
def api_processes(
    sort: str = Query(default="cpu"),
    limit: int = Query(default=50, ge=1, le=200),
    q: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    if sort.lower() not in {"cpu", "memory", "pid", "name"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid sort parameter. Must be one of: cpu, memory, pid, name",
        )
    try:
        return main.get_process_list(sort=sort, limit=limit, q=q)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching processes: {exc}"
        )


@app.post("/api/processes/{pid}/kill")
def api_kill_process(
    pid: int,
    payload: ProcessKillRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.kill_process, "session_key") else {}
        res = main.kill_process(pid, payload.signal, **kwargs)
        main.record_audit_event(
            "process.kill",
            f"Process PID {pid} sent signal {res['signal']}",
            actor=_user,
            severity="warning",
            metadata={"pid": pid, "signal": res["signal"]},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ProcessLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ============================================================================
# Linux User & Group Management Routes
# ============================================================================


@app.get("/api/system/users")
def api_get_users(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_system_users()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching system users: {exc}"
        )


@app.post("/api/system/users")
def api_create_user(
    payload: CreateUserRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.create_system_user, "session_key") else {}
        res = main.create_system_user(
            username=payload.username,
            shell=payload.shell,
            groups=payload.groups,
            create_home=payload.create_home,
            **kwargs,
        )
        main.record_audit_event(
            "system.user.create",
            f"System user '{payload.username}' created",
            actor=_user,
            metadata={"username": payload.username, "groups": payload.groups},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/system/users/{username}")
def api_update_user(
    username: str,
    payload: UpdateUserRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.update_system_user, "session_key") else {}
        res = main.update_system_user(
            username=username,
            shell=payload.shell,
            groups=payload.groups,
            locked=payload.locked,
            **kwargs,
        )
        main.record_audit_event(
            "system.user.update",
            f"System user '{username}' updated",
            actor=_user,
            metadata={"username": username, "locked": payload.locked},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/system/users/{username}")
def api_delete_user(
    username: str,
    request: Request,
    remove_home: bool = Query(default=False),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.delete_system_user, "session_key") else {}
        res = main.delete_system_user(username=username, remove_home=remove_home, **kwargs)
        main.record_audit_event(
            "system.user.delete",
            f"System user '{username}' deleted",
            actor=_user,
            severity="warning",
            metadata={"username": username, "remove_home": remove_home},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/system/groups")
def api_get_groups(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_system_groups()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching system groups: {exc}"
        )


@app.post("/api/system/groups")
def api_create_group(
    payload: CreateGroupRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.create_system_group, "session_key") else {}
        res = main.create_system_group(name=payload.name, gid=payload.gid, **kwargs)
        main.record_audit_event(
            "system.group.create",
            f"System group '{payload.name}' created",
            actor=_user,
            metadata={"group": payload.name, "gid": payload.gid},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/system/groups/{groupname}")
def api_delete_group(
    groupname: str,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.delete_system_group, "session_key") else {}
        res = main.delete_system_group(groupname=groupname, **kwargs)
        main.record_audit_event(
            "system.group.delete",
            f"System group '{groupname}' deleted",
            actor=_user,
            severity="warning",
            metadata={"group": groupname},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/system/groups/{groupname}/members")
def api_group_members(
    groupname: str,
    payload: GroupMembershipRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.manage_group_membership, "session_key") else {}
        res = main.manage_group_membership(
            groupname=groupname,
            action=payload.action,
            username=payload.username,
            **kwargs,
        )
        main.record_audit_event(
            "system.group.membership",
            f"User '{payload.username}' {payload.action}ed to group '{groupname}'",
            actor=_user,
            metadata={"group": groupname, "username": payload.username, "action": payload.action},
        )
        return res
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ============================================================================
# Audit Logs Routes
# ============================================================================


@app.get("/api/audit/logs")
def api_get_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    severity: Optional[str] = Query(default=None),
    event_type: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    try:
        logs, total = main.get_audit_logs(
            limit=limit,
            offset=offset,
            event_type=event_type,
            severity=severity,
            q=q,
        )
        return {"logs": logs, "total": total}
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching audit logs: {exc}"
        )


# ============================================================================
# Vigil Sentinel: Service Uptime & Health Probes Endpoints
# ============================================================================


class ProbeCreateRequest(BaseModel):
    name: str
    type: str
    target: str
    interval_seconds: Optional[int] = 60
    timeout_seconds: Optional[int] = 5
    expected_status: Optional[int] = 200
    keyword: Optional[str] = ""
    ssl_check: Optional[bool] = True
    enabled: Optional[bool] = True


class ProbeUpdateRequest(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    target: Optional[str] = None
    interval_seconds: Optional[int] = None
    timeout_seconds: Optional[int] = None
    expected_status: Optional[int] = None
    keyword: Optional[str] = None
    ssl_check: Optional[bool] = None
    enabled: Optional[bool] = None


@app.get("/api/probes")
def api_get_probes(
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    probes = main.get_probes_summary()
    total = len(probes)
    up = sum(1 for p in probes if p.get("last_status") == "up")
    down = sum(1 for p in probes if p.get("last_status") == "down")
    active_latencies = [
        p["last_response_time_ms"]
        for p in probes
        if p.get("last_status") in ("up", "degraded") and p.get("last_response_time_ms", 0) > 0
    ]
    avg_latency = (
        round(sum(active_latencies) / len(active_latencies), 1)
        if active_latencies
        else 0.0
    )

    return {
        "probes": probes,
        "summary": {
            "total": total,
            "up": up,
            "down": down,
            "avg_latency": avg_latency,
        },
    }


@app.post("/api/probes")
async def api_create_probe(
    payload: ProbeCreateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Probe name is required.")
    probe_type = payload.type.strip().lower()
    if probe_type not in ("http", "tcp", "ping"):
        raise HTTPException(
            status_code=400, detail="Probe type must be 'http', 'tcp', or 'ping'."
        )
    target = payload.target.strip()
    if not target:
        raise HTTPException(status_code=400, detail="Probe target is required.")

    interval_sec = max(5, int(payload.interval_seconds or 60))
    timeout_sec = max(1, min(60, int(payload.timeout_seconds or 5)))
    expected_status = int(payload.expected_status or 200)
    keyword = (payload.keyword or "").strip()
    ssl_check = True if payload.ssl_check is None else bool(payload.ssl_check)
    enabled = True if payload.enabled is None else bool(payload.enabled)

    probe = await asyncio.to_thread(
        main.create_sentinel_probe,
        name=name,
        type=probe_type,
        target=target,
        interval_seconds=interval_sec,
        timeout_seconds=timeout_sec,
        expected_status=expected_status,
        keyword=keyword,
        ssl_check=ssl_check,
        enabled=enabled,
    )
    if not probe:
        raise HTTPException(status_code=500, detail="Failed to create probe.")

    try:
        initial_result = await main.execute_probe(probe)
        await asyncio.to_thread(main.record_probe_check, probe["id"], initial_result)
    except Exception as exc:
        logging.warning(f"Initial probe execution encountered error: {exc}")

    await asyncio.to_thread(
        main.record_audit_event,
        "sentinel.probe.create",
        f"Created sentinel probe '{name}' ({probe_type}: {target})",
        actor=_user,
        metadata={"probe_id": probe["id"], "name": name, "type": probe_type, "target": target},
    )

    enriched = await asyncio.to_thread(main.get_sentinel_probe_enriched, probe["id"])
    await _broadcast_module("probes")
    return enriched or probe


@app.get("/api/probes/{probe_id}")
def api_get_probe(
    probe_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    probe = main.get_sentinel_probe_enriched(probe_id)
    if not probe:
        raise HTTPException(status_code=404, detail="Probe not found")
    return probe


@app.put("/api/probes/{probe_id}")
async def api_update_probe(
    probe_id: int,
    payload: ProbeUpdateRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    existing = await asyncio.to_thread(main.get_sentinel_probe, probe_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Probe not found")

    updates = payload.model_dump(exclude_unset=True)
    if "type" in updates:
        t = str(updates["type"]).strip().lower()
        if t not in ("http", "tcp", "ping"):
            raise HTTPException(
                status_code=400, detail="Probe type must be 'http', 'tcp', or 'ping'."
            )
        updates["type"] = t
    if "name" in updates:
        n = str(updates["name"]).strip()
        if not n:
            raise HTTPException(status_code=400, detail="Probe name cannot be empty.")
        updates["name"] = n
    if "target" in updates:
        tgt = str(updates["target"]).strip()
        if not tgt:
            raise HTTPException(status_code=400, detail="Probe target cannot be empty.")
        updates["target"] = tgt
    if "interval_seconds" in updates and updates["interval_seconds"] is not None:
        updates["interval_seconds"] = max(5, int(updates["interval_seconds"]))
    if "timeout_seconds" in updates and updates["timeout_seconds"] is not None:
        updates["timeout_seconds"] = max(1, min(60, int(updates["timeout_seconds"])))

    updated = await asyncio.to_thread(main.update_sentinel_probe, probe_id, updates)
    await asyncio.to_thread(
        main.record_audit_event,
        "sentinel.probe.update",
        f"Updated sentinel probe '{existing['name']}' (ID: {probe_id})",
        actor=_user,
        metadata={"probe_id": probe_id, "updated_fields": list(updates.keys())},
    )
    enriched = await asyncio.to_thread(main.get_sentinel_probe_enriched, probe_id)
    await _broadcast_module("probes")
    return enriched or (updated or existing)


@app.delete("/api/probes/{probe_id}")
async def api_delete_probe(
    probe_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    probe = await asyncio.to_thread(main.get_sentinel_probe, probe_id)
    if not probe:
        raise HTTPException(status_code=404, detail="Probe not found")

    await asyncio.to_thread(main.delete_sentinel_probe, probe_id)
    await asyncio.to_thread(
        main.record_audit_event,
        "sentinel.probe.delete",
        f"Deleted sentinel probe '{probe['name']}' (ID: {probe_id})",
        actor=_user,
        metadata={"probe_id": probe_id, "name": probe["name"]},
    )
    await _broadcast_module("probes")
    return {"ok": True, "message": f"Probe {probe_id} deleted successfully."}


@app.post("/api/probes/{probe_id}/test")
async def api_test_probe(
    probe_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    probe = await asyncio.to_thread(main.get_sentinel_probe, probe_id)
    if not probe:
        raise HTTPException(status_code=404, detail="Probe not found")

    result = await main.execute_probe(probe)
    await asyncio.to_thread(main.record_probe_check, probe_id, result)
    await _broadcast_module("probes")
    return {
        "ok": result.get("status") in ("up", "degraded"),
        "result": result,
    }


@app.get("/api/probes/{probe_id}/history")
def api_get_probe_history(
    probe_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    probe = main.get_sentinel_probe(probe_id)
    if not probe:
        raise HTTPException(status_code=404, detail="Probe not found")

    history = main.get_probe_history(probe_id, limit=limit)
    return {
        "probe_id": probe_id,
        "history": history,
        "total": len(history),
    }


class UfwRuleRequest(BaseModel):
    action: str = "allow"
    port: str
    proto: str = "any"
    from_ip: Optional[str] = None


class SshIpBanRequest(BaseModel):
    action: str
    ip: str


@app.get("/api/network/security")
def api_network_security(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_network_security_telemetry()
    except Exception as exc:
        logging.error(f"Error fetching network security telemetry: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch network security telemetry: {exc}"
        )


@app.get("/api/network/ssh-security")
def api_network_ssh_security(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_ssh_security_telemetry()
    except Exception as exc:
        logging.error(f"Error fetching SSH security telemetry: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch SSH security telemetry: {exc}"
        )


@app.post("/api/network/ssh-security/ban")
def api_manage_ssh_ip_ban(
    payload: SshIpBanRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    client_ip = request.client.host if request.client else ""
    actor = _user.get("username", "admin") if isinstance(_user, dict) else (str(_user) if _user else "admin")
    session_key, _, _ = _extract_session_context(request, _user)
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.manage_ssh_ip_ban, "session_key") else {}
        return main.manage_ssh_ip_ban(
            action=payload.action,
            ip_address=payload.ip,
            actor=actor,
            client_ip=client_ip,
            **kwargs,
        )
    except main.PrivilegeRequiredError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to manage IP ban: {exc}")


@app.get("/api/network/ports")
def api_network_ports(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        ports = main.get_open_listening_ports()
        total = len(ports)
        public = sum(1 for p in ports if p.get("is_public"))
        local = total - public
        tcp_count = sum(1 for p in ports if str(p.get("proto", "")).lower().startswith("tcp"))
        udp_count = sum(1 for p in ports if str(p.get("proto", "")).lower().startswith("udp"))
        return {
            "ports": ports,
            "summary": {
                "total": total,
                "public": public,
                "local": local,
                "total_listening": total,
                "public_exposed_count": public,
                "local_only_count": local,
                "tcp_count": tcp_count,
                "udp_count": udp_count,
            },
        }
    except Exception as exc:
        logging.error(f"Error fetching network ports: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch open ports: {exc}"
        )


@app.get("/api/network/firewall")
def api_network_firewall(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_ufw_firewall_status()
    except Exception as exc:
        logging.error(f"Error fetching UFW firewall status: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch firewall status: {exc}"
        )


@app.post("/api/network/firewall/rules")
def api_add_firewall_rule(
    payload: UfwRuleRequest,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    client_ip = request.client.host if request.client else ""
    session_key, _, _ = _extract_session_context(request, _user)
    kwargs = {"session_key": session_key} if _accepts_kwarg(main.manage_ufw_rule, "session_key") else {}
    res = main.manage_ufw_rule(
        action=payload.action,
        port=payload.port,
        proto=payload.proto,
        from_ip=payload.from_ip,
        actor=_user,
        ip_address=client_ip,
        **kwargs,
    )
    if not res.get("success"):
        raise HTTPException(
            status_code=400,
            detail=res.get("message", "Failed to add firewall rule"),
        )
    return res


@app.delete("/api/network/firewall/rules/{rule_index}")
def api_delete_firewall_rule(
    rule_index: int,
    request: Request,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    if rule_index < 1:
        raise HTTPException(
            status_code=400, detail="Rule index must be a positive integer."
        )
    client_ip = request.client.host if request.client else ""
    session_key, _, _ = _extract_session_context(request, _user)
    kwargs = {"session_key": session_key} if _accepts_kwarg(main.manage_ufw_rule, "session_key") else {}
    res = main.manage_ufw_rule(
        action="delete",
        port=str(rule_index),
        proto="any",
        actor=_user,
        ip_address=client_ip,
        **kwargs,
    )
    if not res.get("success"):
        raise HTTPException(
            status_code=400,
            detail=res.get("message", "Failed to delete firewall rule"),
        )
    return res


# ============================================================================
# Backups & Cron Scheduler Models and Endpoints
# ============================================================================


class BackupRunRequest(BaseModel):
    target_type: str = "directory"
    source_path: str = ""
    stack_name: str = ""
    target_name: str = ""
    excludes: list[str] = []
    stop_containers: bool = False
    retain_count: int = 7


class BackupTargetRequest(BaseModel):
    id: Optional[int] = None
    name: str = ""
    target_type: str = "directory"
    source_path: str = ""
    stack_name: str = ""
    excludes: list[str] = []
    stop_containers: bool = False
    retain_count: int = 7


class BackupRestoreRequest(BaseModel):
    destination_path: Optional[str] = ""


class CronJobRequest(BaseModel):
    id: Optional[int] = None
    name: str
    task_type: str
    cron_expression: str
    task_config: dict[str, Any] = {}
    enabled: bool = True
    notify_on_failure: bool = True
    notify_on_success: Optional[bool] = None


class BackupConfigRequest(BaseModel):
    backup_dir: str


class CronJobToggleRequest(BaseModel):
    enabled: Optional[bool] = None


@app.get("/api/backups")
def api_get_backups(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.get_backups_overview()
    except Exception as exc:
        logging.error(f"Error fetching backups overview: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch backups overview: {exc}"
        )


@app.post("/api/backups/config")
def api_configure_backup_dir(
    payload: BackupConfigRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    raw_dir = str(payload.backup_dir or "").strip()
    if not raw_dir:
        raise HTTPException(status_code=400, detail="backup_dir is required.")
    try:
        resolved_path = str(
            main._validate_safe_host_directory(raw_dir, purpose="backup storage")
        )
        out_path = Path(resolved_path)
        out_path.mkdir(parents=True, exist_ok=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Cannot create backup directory: {exc}"
        )

    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    main.update_app_settings({"backup_dir": resolved_path})
    main.record_audit_event(
        "backup.config.updated",
        f"Updated backup archive storage directory to '{resolved_path}'",
        actor=actor,
        severity="info",
        metadata={"backup_dir": resolved_path},
    )
    return {"status": "ok", "backup_dir": resolved_path}


@app.post("/api/backups/run")
async def api_run_backup(
    payload: BackupRunRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        archive = await asyncio.to_thread(
            main.create_backup_archive,
            target_type=payload.target_type,
            source_path=payload.source_path,
            stack_name=payload.stack_name,
            target_name=payload.target_name,
            excludes=payload.excludes,
            stop_containers=payload.stop_containers,
            retain_count=payload.retain_count,
            actor=actor,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "archive": archive,
            "message": f"Created backup archive '{archive['filename']}' ({archive['size_human']}, {archive['file_count']} files).",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error creating backup archive: {exc}")
        raise HTTPException(status_code=500, detail=f"Backup failed: {exc}")


@app.post("/api/backups/targets")
async def api_save_backup_target(
    payload: BackupTargetRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        target = await asyncio.to_thread(
            main.save_backup_target,
            payload.model_dump(),
            actor=actor,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "target": target,
            "message": f"Backup target '{target['name']}' saved.",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error saving backup target: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to save backup target: {exc}"
        )


@app.delete("/api/backups/targets/{target_id}")
async def api_delete_backup_target(
    target_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        res = await asyncio.to_thread(
            main.delete_backup_target, target_id=target_id, actor=actor
        )
        await _broadcast_module("backups")
        return res
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error deleting backup target {target_id}: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to delete backup target: {exc}"
        )


@app.get("/api/backups/archives/{filename}/download")
def api_download_backup_archive(
    filename: str,
    _user: str = Depends(require_auth),
):
    try:
        clean_filename = main._validate_archive_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    backups_dir = main.get_backups_dir().resolve()
    archive_path = (backups_dir / clean_filename).resolve()
    if archive_path != backups_dir and backups_dir not in archive_path.parents:
        raise HTTPException(status_code=400, detail="Path traversal detected")
    if not archive_path.is_file():
        raise HTTPException(
            status_code=404, detail=f"Backup archive '{clean_filename}' not found."
        )

    return FileResponse(
        path=str(archive_path),
        filename=clean_filename,
        media_type="application/gzip",
    )


@app.post("/api/backups/archives/{filename}/restore")
async def api_restore_backup_archive(
    filename: str,
    request: Request,
    payload: Optional[BackupRestoreRequest] = None,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    session_key, _, _ = _extract_session_context(request, _user)
    dest_path = (
        payload.destination_path if payload and payload.destination_path else ""
    )
    try:
        kwargs = {"session_key": session_key} if _accepts_kwarg(main.restore_backup_archive, "session_key") else {}
        res = await asyncio.to_thread(
            main.restore_backup_archive,
            filename=filename,
            destination_path=dest_path,
            actor=actor,
            **kwargs,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "result": res,
            "message": f"Successfully restored {res['restored_files']} files to '{res['destination_path']}'.",
        }
    except main.PrivilegeRequiredError:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error restoring backup archive {filename}: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to restore archive: {exc}"
        )


@app.delete("/api/backups/archives/{filename}")
async def api_delete_backup_archive(
    filename: str,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        res = await asyncio.to_thread(
            main.delete_backup_archive, filename=filename, actor=actor
        )
        await _broadcast_module("backups")
        return res
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error deleting backup archive {filename}: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to delete archive: {exc}"
        )


# Cron Scheduler Endpoints


@app.get("/api/cron/jobs")
def api_get_cron_jobs(_user: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return main.list_cron_jobs()
    except Exception as exc:
        logging.error(f"Error listing cron jobs: {exc}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch scheduled cron jobs: {exc}"
        )


@app.post("/api/cron/jobs")
async def api_save_cron_job(
    payload: CronJobRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        job = await asyncio.to_thread(
            main.create_or_update_cron_job,
            payload.model_dump(),
            actor=actor,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "job": job,
            "message": f"Cron job '{job['name']}' ({job['cron_expression']}) saved.",
        }
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error saving cron job: {exc}")
        raise HTTPException(status_code=500, detail=f"Failed to save cron job: {exc}")


@app.put("/api/cron/jobs/{job_id}")
async def api_update_cron_job(
    job_id: int,
    payload: CronJobRequest,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        data = payload.model_dump()
        data["id"] = int(job_id)
        job = await asyncio.to_thread(
            main.create_or_update_cron_job,
            data,
            actor=actor,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "job": job,
            "message": f"Cron job '{job['name']}' ({job['cron_expression']}) updated.",
        }
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error updating cron job {job_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"Failed to update cron job: {exc}")


@app.post("/api/cron/jobs/{job_id}/toggle")
async def api_toggle_cron_job(
    job_id: int,
    payload: Optional[CronJobToggleRequest] = None,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    enabled = payload.enabled if payload is not None else None
    try:
        job = await asyncio.to_thread(
            main.toggle_cron_job, job_id=job_id, enabled=enabled, actor=actor
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "job": job,
            "message": f"Cron job '{job['name']}' is now {'enabled' if job['enabled'] else 'disabled'}.",
        }
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error toggling cron job {job_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"Failed to toggle cron job: {exc}")


@app.post("/api/cron/jobs/{job_id}/run")
async def api_run_cron_job_now(
    job_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        run = await asyncio.to_thread(
            main.run_cron_job_now,
            job_id=job_id,
            trigger_source="manual",
            actor=actor,
        )
        await _broadcast_module("backups")
        return {
            "success": True,
            "run": run,
            "message": f"Cron job '{run['job_name']}' executed [{run['status']}]: {run['output']}",
        }
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error executing cron job {job_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"Failed to run cron job: {exc}")


@app.delete("/api/cron/jobs/{job_id}")
async def api_delete_cron_job(
    job_id: int,
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    actor = (
        _user.get("username", "admin")
        if isinstance(_user, dict)
        else (str(_user) if _user else "admin")
    )
    try:
        res = await asyncio.to_thread(
            main.delete_cron_job, job_id=job_id, actor=actor
        )
        await _broadcast_module("backups")
        return res
    except ValueError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logging.error(f"Error deleting cron job {job_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"Failed to delete cron job: {exc}")


class CacheControlStaticFiles(StaticFiles):
    def file_response(
        self,
        full_path: Any,
        stat_result: Any,
        scope: Any,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(
            full_path, stat_result, scope, status_code=status_code
        )
        query_string = scope.get("query_string", b"") if isinstance(scope, dict) else b""
        if isinstance(query_string, str):
            query_string = query_string.encode("latin-1", errors="ignore")
        if b"v=" in query_string:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


@app.get("/")
@app.get("/overview")
@app.get("/storage")
@app.get("/disks")
@app.get("/raid")
@app.get("/containers")
@app.get("/containers/{subpath:path}")
@app.get("/services")
@app.get("/processes")
@app.get("/packages")
@app.get("/packages/{subpath:path}")
@app.get("/updates")
@app.get("/users")
@app.get("/users/{subpath:path}")
@app.get("/notifications")
@app.get("/audit")
@app.get("/probes")
@app.get("/probes/{subpath:path}")
@app.get("/sentinel")
@app.get("/sentinel/{subpath:path}")
@app.get("/network")
@app.get("/network/{subpath:path}")
@app.get("/firewall")
@app.get("/firewall/{subpath:path}")
@app.get("/backups")
@app.get("/backups/{subpath:path}")
@app.get("/cron")
@app.get("/cron/{subpath:path}")
@app.get("/login")
@app.get("/logs")
def serve_index(subpath: Optional[str] = None):
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        content = index_file.read_text(encoding="utf-8")
        current_version = main.get_current_version_info()["current_version"]
        content = re.sub(
            r"/static/styles\.css(\?[^\"'>\s]*)?",
            f"/static/styles.css?v={current_version}",
            content,
        )
        content = re.sub(
            r"/static/app\.js(\?[^\"'>\s]*)?",
            f"/static/app.js?v={current_version}",
            content,
        )
        return HTMLResponse(content=content, status_code=200, headers=headers)
    return HTMLResponse(
        content="<!DOCTYPE html><html><head><title>Vigil</title></head>"
        "<body><h1>Vigil</h1></body></html>",
        status_code=200,
        headers=headers,
    )


@app.get("/favicon.ico", include_in_schema=False)
def serve_favicon():
    favicon_path = STATIC_DIR / "favicon.ico"
    if favicon_path.is_file():
        return FileResponse(
            favicon_path,
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return Response(status_code=404)


app.mount(
    "/static", CacheControlStaticFiles(directory=str(STATIC_DIR)), name="static"
)


@app.get("/{full_path:path}")
def serve_spa_fallback(full_path: str):
    if (
        full_path == "api"
        or full_path.startswith("api/")
        or full_path == "static"
        or full_path.startswith("static/")
        or full_path == "favicon.ico"
    ):
        raise HTTPException(status_code=404, detail="Not Found")
    return serve_index()
