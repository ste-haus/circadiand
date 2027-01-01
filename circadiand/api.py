"""FastAPI application: list/power/public-key routes with optional auth."""

import json
import logging
import secrets
from enum import Enum
from importlib.resources import files
from typing import Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import __version__, scripts
from .addresses import AddressBook
from .config import Config
from .errors import (
    ExecutionError,
    HealthNotMonitored,
    HostNotFound,
    RequestError,
    UnsupportedAction,
)
from .health import HEALTH_ALIVE, HealthMonitor
from .methods import ACTION_DOWN, ACTION_UP, ACTIONS
from .reload import ConfigStore

APP_TITLE = "circadiand"
APP_DESCRIPTION = (
    "Power hosts up (Wake-on-LAN, IPMI, macOS) and down (SSH, macOS, Windows sleep) via "
    "POST /{host}/{action}. "
    "The method is an optional query param; it falls back to the host then "
    "global default for the action."
)


class Action(str, Enum):
    up = ACTION_UP
    down = ACTION_DOWN

TAG_HOSTS = "hosts"
TAG_POWER = "power"
TAG_IDENTITY = "identity"
TAG_HEALTH = "health"
TAG_SCRIPTS = "scripts"
TAG_AUTH = "auth"

STATUS_OK = "ok"
STATUS_ERROR = "error"

_LOGGER = logging.getLogger("circadiand")

# Request log events, one per kind of externally initiated call.
LOG_EVENT_STATUS = "status"
LOG_EVENT_POWER = "power"
LOG_EVENT_REJECTED = "rejected"

METHOD_SOURCE_QUERY = "query"
METHOD_SOURCE_DEFAULT = "default"

PATH_PARAM_HOSTNAME = "hostname"

SCRIPT_MEDIA_TYPE = "text/plain; charset=utf-8"
# Scripts carry the key and URL of the moment, so nothing should reuse a copy.
SCRIPT_CACHE_CONTROL = "no-store"

DOCS_URL = "/docs"
REDOC_URL = "/redoc"
FAVICON_URL = "/favicon.ico"
FAVICON_MEDIA_TYPE = "image/x-icon"
ICON_CACHE_CONTROL = "public, max-age=86400"
# Read once at import; shipped as package data (see setup.cfg).
FAVICON = files(__package__).joinpath("static/favicon.ico").read_bytes()

# For phones' home screens. They also look for it at this URL on pages without a link.
TOUCH_ICON_URL = "/apple-touch-icon.png"
TOUCH_ICON_MEDIA_TYPE = "image/png"
TOUCH_ICON = files(__package__).joinpath("static/apple-touch-icon.png").read_bytes()

# The web UI, read once at import. Names map to media types so that a request can
# only ever select one of these files.
UI_URL = "/ui"
UI_INDEX = "index.html"
FONT_MEDIA_TYPE = "font/woff2"
UI_MEDIA_TYPES = {
    UI_INDEX: "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "theme.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "logo.svg": "image/svg+xml",
    "open-sans-light.woff2": FONT_MEDIA_TYPE,
    "open-sans-semibold.woff2": FONT_MEDIA_TYPE,
}
UI_FILES = {
    name: files(__package__).joinpath("static/ui", name).read_bytes()
    for name in UI_MEDIA_TYPES
}
UI_HEADERS = {
    # The files change together, so a browser must not mix two versions.
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
# Fonts don't change between versions, and refetching them makes the text flicker.
FONT_HEADERS = {**UI_HEADERS, "Cache-Control": "public, max-age=2592000"}

LOG_VALUE_SPECIAL_CHARS = ('"', "=")


def _format_log_value(value: object) -> str:
    text = str(value)
    needs_quoting = not text or any(
        char.isspace() or char in LOG_VALUE_SPECIAL_CHARS for char in text
    )
    return json.dumps(text) if needs_quoting else text


def _log_request(level: int, event: str, **fields: object) -> None:
    """Log a request as ``event key=value ...``, omitting fields that are None."""
    pairs = " ".join(
        f"{key}={_format_log_value(value)}"
        for key, value in fields.items()
        if value is not None
    )
    _LOGGER.log(level, "%s %s", event, pairs)


class MethodInfo(BaseModel):
    type: str = Field(..., description="Method type, e.g. 'wol', 'ipmi', 'ssh'.")
    actions: list[str] = Field(..., description="Actions this method supports.")


class ActionResult(BaseModel):
    hostname: str
    method: str
    action: str
    status: str = STATUS_OK
    detail: str


class HealthSampleInfo(BaseModel):
    state: str = Field(..., description="Liveliness state at this probe.")
    checked_at: str = Field(..., description="UTC ISO-8601 timestamp of the probe.")
    detail: Optional[str] = Field(
        None, description="Down or error message when not alive."
    )


class _NamedHost(BaseModel):
    hostname: str


class UptimeInfo(BaseModel):
    ratio: Optional[float] = Field(
        None,
        description="Share of the last 24 hours spent alive, from 0 to 1, leaving out "
        "any time when the state wasn't known.",
    )
    hours: list[Optional[float]] = Field(
        ...,
        description="The same for each hour, oldest first; null where not known.",
    )


class HealthSummary(BaseModel):
    state: str = Field(..., description="Liveliness state: alive, dead, or unknown.")
    method: str = Field(..., description="Method type used to probe the host.")
    interval: int = Field(..., description="Probe interval in seconds.")
    checked_at: Optional[str] = Field(
        None, description="UTC ISO-8601 timestamp of the last probe, if any."
    )
    since: Optional[str] = Field(
        None, description="UTC ISO-8601 timestamp of when the current state began."
    )
    uptime: Optional[UptimeInfo] = Field(
        None, description="How much of the last 24 hours the host was alive."
    )
    detail: Optional[str] = Field(
        None, description="Down or error message when the host is not alive."
    )


# _NamedHost is the last base so that ``hostname`` stays the first field.
class HostHealth(HealthSummary, _NamedHost):
    samples: list[HealthSampleInfo] = Field(
        default_factory=list,
        description="Recent probes, oldest first — up to the last hour or 100 samples.",
    )


class AuthInfo(BaseModel):
    required: bool = Field(..., description="Whether an API key is configured.")
    valid: bool = Field(
        ..., description="Whether this request may use protected endpoints."
    )


class GroupInfo(BaseModel):
    name: str
    hosts: list[str] = Field(..., description="Hosts in the group, in the order they're configured.")


class HostInfo(BaseModel):
    group: Optional[str] = Field(
        None, description="The group the host is in; null if it isn't in one."
    )
    ip: Optional[str] = Field(
        None,
        description="The host's IP address; null if it isn't known, or if an API "
        "key is configured and the request didn't send it.",
    )
    methods: list[MethodInfo]
    power: dict[str, str] = Field(
        default_factory=dict,
        description="Resolved power method type per action (host or global).",
    )
    health: Optional[HealthSummary] = Field(
        None,
        description="Latest cached health check result; null if the host isn't "
        "monitored or hasn't been probed yet.",
    )


class ScriptInfo(BaseModel):
    name: str
    platform: str
    description: str
    url: str = Field(..., description="Where to download the script.")
    command: str = Field(..., description="One-line install command.")


def _resolved_power(config: Config, hostname: str) -> dict[str, str]:
    host = config.hosts[hostname]
    resolved: dict[str, str] = {}
    for action in ACTIONS:
        method_type = host.power.get(action) or config.power.get(action)
        if method_type and method_type in host.methods:
            resolved[action] = method_type
    return resolved


def create_api(
    config: Union[Config, ConfigStore],
    api_token: Optional[str] = None,
    public_key: Optional[str] = None,
    health_monitor: Optional[HealthMonitor] = None,
    external_url: Optional[str] = None,
    address_book: Optional[AddressBook] = None,
) -> FastAPI:
    # Sort operations and tags alphabetically in the Swagger UI so the endpoint
    # list is stable and easy to scan (routes are declared in match-priority
    # order, which isn't alphabetical).
    #
    # FastAPI's built-in /docs and /redoc pages hardcode FastAPI's own favicon, so
    # they're disabled here and re-declared below with ours.
    app = FastAPI(
        title=APP_TITLE,
        version=__version__,
        description=APP_DESCRIPTION,
        swagger_ui_parameters={"operationsSorter": "alpha", "tagsSorter": "alpha"},
        docs_url=None,
        redoc_url=None,
    )
    bearer_scheme = HTTPBearer(auto_error=False)

    # Accept a live ConfigStore (reloadable) or a fixed Config. Handlers always
    # read the current config through this so live reloads take effect.
    store = config if isinstance(config, ConfigStore) else None

    def current() -> Config:
        return store.config if store is not None else config

    async def is_authorized(
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ) -> bool:
        if not api_token:
            return True
        return credentials is not None and secrets.compare_digest(
            credentials.credentials.encode(), api_token.encode()
        )

    async def require_auth(authorized: bool = Depends(is_authorized)) -> None:
        if not authorized:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid or missing bearer token",
            )

    @app.exception_handler(RequestError)
    async def _handle_request_error(request: Request, exc: RequestError) -> JSONResponse:
        # Power failures on the target are logged by the power handler with the
        # full action context.
        if not isinstance(exc, ExecutionError):
            _log_request(
                logging.WARNING,
                LOG_EVENT_REJECTED,
                host=request.path_params.get(PATH_PARAM_HOSTNAME),
                request=f"{request.method} {request.url.path}",
                status=int(exc.status_code),
                detail=str(exc),
            )
        return JSONResponse(status_code=int(exc.status_code), content={"detail": str(exc)})

    error_responses = {
        status.HTTP_400_BAD_REQUEST: {"description": "Unsupported action or no default"},
        status.HTTP_404_NOT_FOUND: {"description": "Host or method not found"},
        status.HTTP_502_BAD_GATEWAY: {"description": "Power method failed on target"},
    }

    def _root_path(request: Request) -> str:
        # Honour a proxy prefix the same way FastAPI's built-in docs routes do.
        return request.scope.get("root_path", "").rstrip("/")

    @app.get("/", include_in_schema=False)
    def root() -> Response:
        return ui_file(UI_INDEX)

    @app.get(UI_URL + "/{name}", include_in_schema=False)
    def ui_file(name: str) -> Response:
        # Unauthenticated: the page has to load before it can ask for the key.
        content = UI_FILES.get(name)
        if content is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown file"
            )
        media_type = UI_MEDIA_TYPES[name]
        return Response(
            content=content,
            media_type=media_type,
            headers=FONT_HEADERS if media_type == FONT_MEDIA_TYPE else UI_HEADERS,
        )

    @app.get(
        "/auth",
        response_model=AuthInfo,
        tags=[TAG_AUTH],
        summary="Check whether an API key is required, and whether yours is valid",
    )
    def auth_info(
        response: Response, authorized: bool = Depends(is_authorized)
    ) -> AuthInfo:
        response.headers["Cache-Control"] = "no-store"
        return AuthInfo(required=bool(api_token), valid=authorized)

    @app.get(FAVICON_URL, include_in_schema=False)
    def favicon() -> Response:
        # Unauthenticated, like the docs pages that reference it. Declared ahead
        # of GET /{hostname} so it isn't treated as an unknown host.
        return Response(
            content=FAVICON,
            media_type=FAVICON_MEDIA_TYPE,
            headers={"Cache-Control": ICON_CACHE_CONTROL},
        )

    @app.get(TOUCH_ICON_URL, include_in_schema=False)
    def touch_icon() -> Response:
        # Unauthenticated, and ahead of GET /{hostname}, like the favicon.
        return Response(
            content=TOUCH_ICON,
            media_type=TOUCH_ICON_MEDIA_TYPE,
            headers={"Cache-Control": ICON_CACHE_CONTROL},
        )

    @app.get(DOCS_URL, include_in_schema=False)
    def swagger_ui(request: Request) -> HTMLResponse:
        root_path = _root_path(request)
        oauth2_redirect_url = app.swagger_ui_oauth2_redirect_url
        return get_swagger_ui_html(
            openapi_url=root_path + app.openapi_url,
            title=f"{app.title} - Swagger UI",
            oauth2_redirect_url=(
                root_path + oauth2_redirect_url if oauth2_redirect_url else None
            ),
            init_oauth=app.swagger_ui_init_oauth,
            swagger_favicon_url=root_path + FAVICON_URL,
            swagger_ui_parameters=app.swagger_ui_parameters,
        )

    if app.swagger_ui_oauth2_redirect_url:

        @app.get(app.swagger_ui_oauth2_redirect_url, include_in_schema=False)
        def swagger_ui_oauth2_redirect() -> HTMLResponse:
            return get_swagger_ui_oauth2_redirect_html()

    @app.get(REDOC_URL, include_in_schema=False)
    def redoc(request: Request) -> HTMLResponse:
        root_path = _root_path(request)
        return get_redoc_html(
            openapi_url=root_path + app.openapi_url,
            title=f"{app.title} - ReDoc",
            redoc_favicon_url=root_path + FAVICON_URL,
        )

    def cached_health(hostname: str) -> Optional[HealthSummary]:
        result = health_monitor.get(hostname) if health_monitor is not None else None
        if result is None:
            return None
        return HealthSummary.model_validate(result, from_attributes=True)

    @app.get(
        "/list",
        response_model=dict[str, HostInfo],
        tags=[TAG_HOSTS],
        summary="List configured hosts, their methods, and latest health",
    )
    def list_hosts(authorized: bool = Depends(is_authorized)) -> dict[str, HostInfo]:
        active = current()
        result: dict[str, HostInfo] = {}
        by_name = sorted(active.hosts.items(), key=lambda item: item[0].casefold())
        for name, host in by_name:
            methods = [
                MethodInfo(
                    type=method.TYPE,
                    actions=[a for a in ACTIONS if method.supports(a)],
                )
                for method in host.methods.values()
            ]
            show_ip = authorized and address_book is not None
            result[name] = HostInfo(
                group=active.group_of(name),
                ip=address_book.get(host.address) if show_ip else None,
                methods=methods,
                power=_resolved_power(active, name),
                health=cached_health(name),
            )
        return result

    @app.get(
        "/groups",
        response_model=list[GroupInfo],
        tags=[TAG_HOSTS],
        summary="List host groups and their hosts, in the order they're configured",
    )
    def list_groups() -> list[GroupInfo]:
        # Intentionally unauthenticated: /list gives each host's group too.
        return [
            GroupInfo(name=name, hosts=members)
            for name, members in current().groups.items()
        ]

    @app.get(
        "/public-key",
        response_class=PlainTextResponse,
        tags=[TAG_IDENTITY],
        summary="Get the circadiand SSH public key",
        responses={
            status.HTTP_200_OK: {
                "content": {"text/plain": {}},
                "description": "The public key, suitable for an authorized_keys entry.",
            },
            status.HTTP_404_NOT_FOUND: {"description": "No public key configured"},
        },
    )
    def get_public_key() -> str:
        # Intentionally unauthenticated: a public key is meant to be distributed,
        # and hosts typically fetch it while being provisioned (before they trust
        # the identity).
        if not public_key:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="no public key configured",
            )
        return public_key

    def script_context(request: Request, user: Optional[str]) -> tuple[str, str, str]:
        """Return the validated (base_url, username, public_key) for a script."""
        if not public_key:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="no public key configured",
            )
        requested_url = external_url or (
            f"{request.url.scheme}://{request.headers.get('host', '')}{_root_path(request)}"
        )
        try:
            return (
                scripts.validate_url(requested_url),
                scripts.validate_username(user),
                scripts.clean_public_key(public_key),
            )
        except scripts.InvalidScriptValue as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    script_responses = {
        status.HTTP_400_BAD_REQUEST: {"description": "Unsafe user, URL or public key"},
        status.HTTP_404_NOT_FOUND: {"description": "No such script, or no public key"},
    }
    user_query = Query(
        None, description="Account the script sets up. Defaults to 'circadiand'."
    )

    # Both script routes are unauthenticated, like /public-key: they're fetched
    # by a host that is still being set up, and hold nothing secret.
    @app.get(
        scripts.SCRIPTS_PATH,
        response_model=list[ScriptInfo],
        tags=[TAG_SCRIPTS],
        summary="List host setup scripts",
        responses=script_responses,
    )
    def list_scripts(
        request: Request, response: Response, user: Optional[str] = user_query
    ) -> list[ScriptInfo]:
        base_url, username, _ = script_context(request, user)
        response.headers["Cache-Control"] = SCRIPT_CACHE_CONTROL
        return [
            ScriptInfo(
                name=script.name,
                platform=script.platform,
                description=script.description,
                url=script.url(base_url, username),
                command=script.command(base_url, username),
            )
            for script in scripts.SCRIPTS.values()
        ]

    @app.get(
        scripts.SCRIPTS_PATH + "/{name}",
        response_class=PlainTextResponse,
        tags=[TAG_SCRIPTS],
        summary="Download a host setup script",
        responses=script_responses,
    )
    def get_script(
        request: Request, name: str, user: Optional[str] = user_query
    ) -> Response:
        # A lookup in a fixed set; the name never becomes part of a path.
        script = scripts.SCRIPTS.get(name)
        if script is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown script"
            )
        base_url, username, key = script_context(request, user)
        return PlainTextResponse(
            content=script.render(base_url=base_url, username=username, public_key=key),
            media_type=SCRIPT_MEDIA_TYPE,
            headers={
                "Cache-Control": SCRIPT_CACHE_CONTROL,
                "Content-Disposition": f'inline; filename="{script.name}"',
            },
        )

    @app.post(
        "/{hostname}/{action}",
        response_model=ActionResult,
        tags=[TAG_POWER],
        summary="Power a host up or down",
        responses=error_responses,
        dependencies=[Depends(require_auth)],
    )
    async def power(
        hostname: str,
        action: Action,
        method: Optional[str] = Query(
            None,
            description="Method type to use. Optional — falls back to the host "
            "then global default for the action.",
        ),
    ) -> ActionResult:
        resolved = current().resolve(hostname, action.value, method)
        if not resolved.supports(action.value):
            raise UnsupportedAction(resolved.TYPE, action.value)

        log_fields = {
            "host": hostname,
            "action": action.value,
            "method": resolved.TYPE,
            "method_source": METHOD_SOURCE_QUERY if method else METHOD_SOURCE_DEFAULT,
        }
        try:
            detail = await run_in_threadpool(resolved.run, action.value)
        except ExecutionError as exc:
            _log_request(
                logging.WARNING,
                LOG_EVENT_POWER,
                **log_fields,
                status=STATUS_ERROR,
                detail=exc.detail,
            )
            raise

        _log_request(
            logging.INFO, LOG_EVENT_POWER, **log_fields, status=STATUS_OK, detail=detail
        )
        return ActionResult(
            hostname=hostname, method=resolved.TYPE, action=action.value, detail=detail
        )

    # Declared last so the literal GET routes (/list, /groups, /auth, /public-key, /favicon.ico,
    # /docs, /redoc) and FastAPI's own /openapi.json win the match for a bare
    # depth-1 GET path.
    @app.get(
        "/{hostname}",
        response_model=HostHealth,
        tags=[TAG_HEALTH],
        summary="Get a host's latest liveliness status",
        responses={
            status.HTTP_404_NOT_FOUND: {
                "description": "Host not found or no health check configured"
            },
            status.HTTP_503_SERVICE_UNAVAILABLE: {
                "description": "Host is down (dead) or its state can't be confirmed"
            },
        },
    )
    def health(hostname: str, response: Response) -> HostHealth:
        # Intentionally unauthenticated: read-only liveliness metadata, the same
        # class as /list.
        active = current()
        if hostname not in active.hosts:
            raise HostNotFound(hostname)
        result = health_monitor.get(hostname) if health_monitor is not None else None
        if result is None:
            raise HealthNotMonitored(hostname)
        response.status_code = (
            status.HTTP_200_OK
            if result.state == HEALTH_ALIVE
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )

        _log_request(
            logging.INFO,
            LOG_EVENT_STATUS,
            host=hostname,
            state=result.state,
            method=result.method,
            interval=result.interval,
            checked_at=result.checked_at,
            detail=result.detail,
        )
        return HostHealth(
            hostname=hostname,
            state=result.state,
            method=result.method,
            interval=result.interval,
            checked_at=result.checked_at,
            since=result.since,
            uptime=(
                UptimeInfo.model_validate(result.uptime, from_attributes=True)
                if result.uptime is not None
                else None
            ),
            detail=result.detail,
            samples=[
                HealthSampleInfo(
                    state=s.state, checked_at=s.checked_at, detail=s.detail
                )
                for s in result.samples
            ],
        )

    return app
