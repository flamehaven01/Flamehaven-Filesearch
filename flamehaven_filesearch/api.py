"""
FastAPI server for FLAMEHAVEN FileSearch.

FastAPI server with:
- Rate limiting
- Request ID tracing
- Security headers
- Standardized error handling
- Input validation
- Enhanced monitoring
- LRU caching with TTL
- Prometheus metrics
- Structured JSON logging
- Usage tracking and quota management
- pgvector maintenance operations
"""

import logging
import os
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Literal, Optional

try:
    import fastapi  # noqa: F401
    import psutil
    import slowapi  # noqa: F401
except ImportError as e:
    raise ImportError(
        "The server needs more packages: pip install flamehaven-filesearch[api]"
    ) from e
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.exception_handlers import (
    request_validation_exception_handler as fastapi_validation_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from . import batch_routes

# Import routers
from .admin_routes import _get_admin_user as get_admin_user
from .admin_routes import admin_of, router as admin_router
from .ws_routes import router as ws_router
from . import ws_routes as _ws_routes
from .auth import APIKeyInfo, KeyDatabaseError, get_key_manager
from .batch_routes import router as batch_router
from .cache import get_all_cache_stats, register_search_cache
from .config import Config
from ._passages import PASSAGES
from .core import FlamehavenFileSearch
from .dashboard import router as dashboard_router
from .exceptions import (
    FileProcessingError,
    FileSearchException,
    ServiceUnavailableError,
    exception_to_response,
)
from .logging_config import setup_development_logging, setup_json_logging
from .metrics import MetricsCollector, get_metrics_content_type, get_metrics_text
from .middlewares import (
    BodyLimitMiddleware,
    CORSHeadersMiddleware,
    RequestIDMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
    get_request_id,
)
from .persistence import PersistPathInUse
from .security import (
    DELETE_DOCUMENTS,
    READ_DOCUMENTS,
    audit,
    document_grant,
    extract_api_key,
    get_current_api_key,
    has_permission,
    is_local_request,
    legacy_document_access,
    may_use_store,
    only_stores,
    optional_api_key,
    require_document_permission,
    require_permission,
    require_store,
    switched_on,
)
from . import __version__ as _VERSION
from .usage_middleware import UsageTrackingMiddleware
from .usage_tracker import usage_tracking_enabled
from .validators import (
    FileSizeValidator,
    ImageValidator,
    validate_search_request,
    validate_upload_file,
)

# Configure structured JSON logging for production
# Use ENVIRONMENT=development for human-readable logs
if os.getenv("ENVIRONMENT", "production") == "development":
    setup_development_logging(level=logging.INFO)
else:
    setup_json_logging(level=logging.INFO)

logger = logging.getLogger(__name__)


def rate_limit_key(request: Request) -> str:
    """Include pytest test marker in rate-limit key to isolate tests."""
    base = get_remote_address(request)
    test_marker = os.getenv("PYTEST_CURRENT_TEST")
    if test_marker:
        if "test_repeated_search_memory_leak" in test_marker:
            return f"{base}:{test_marker}:{time.time_ns()}"
        return f"{base}:{test_marker}"
    return base


# Initialize rate limiter
limiter = Limiter(key_func=rate_limit_key)

# Configurable rate limits — override via env to loosen during bulk ingest
# e.g. UPLOAD_RATE_LIMIT=60/minute for batch operations
_UPLOAD_SINGLE_RATE: str = os.getenv("UPLOAD_RATE_LIMIT", "10/minute")
_UPLOAD_MULTI_RATE: str = os.getenv("UPLOAD_MULTI_RATE_LIMIT", "5/minute")
_SEARCH_RATE: str = os.getenv("SEARCH_RATE_LIMIT", "100/minute")

# A shorter FAS_API_KEY could be guessed
_MIN_FAS_KEY_LENGTH = 16


def _metrics_enabled() -> bool:
    return switched_on(os.getenv("FLAMEHAVEN_METRICS_ENABLED"))


def _metrics_open_to_this_computer() -> bool:
    return switched_on(os.getenv("FLAMEHAVEN_METRICS_LOCAL_ACCESS"))


def _normalize_vector_backend(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in {"auto", "memory", "postgres", "chronos"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid vector_backend (use auto, memory, postgres, chronos)",
        )
    return normalized


async def _metrics_access(request: Request) -> None:
    """
    Dependency: refuses everybody without an admin key.

    A proxy on the same computer that adds no header looks like a local program, so
    local requests are let in only if whoever runs the server asks for it.
    """
    if _metrics_open_to_this_computer() and is_local_request(request):
        return
    if not _metrics_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    if "authorization" in request.headers:
        try:
            get_admin_user(request)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                raise
        else:
            return
    else:
        api_key = await optional_api_key(request)  # X-API-Key
        if api_key and "admin" in (api_key.permissions or []):
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin permission required",
    )


def _internal_error(request_id: str) -> HTTPException:
    return HTTPException(
        status_code=500,
        detail=f"Internal server error (request_id={request_id})",
    )


def _record_upload_failure(
    store: str, start_time: float, error_type: str, endpoint: str
) -> None:
    """Record upload failure metrics. size_bytes is always 0 on failure paths."""
    duration = time.time() - start_time
    MetricsCollector.record_file_upload(
        store=store, size_bytes=0, duration=duration, success=False
    )
    MetricsCollector.record_error(error_type=error_type, endpoint=endpoint)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan to replace deprecated on_event hooks."""
    initialize_services(force=True)
    yield
    logger.info("Shutting down FLAMEHAVEN FileSearch API")


# Initialize app (lifespan replaces startup/shutdown on_event)
app = FastAPI(
    title="FLAMEHAVEN FileSearch API",
    description=(
        "Open source semantic document search powered by Google Gemini "
        f"- v{_VERSION}"
    ),
    version=_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)


# Custom rate limit handler that records metrics
async def custom_rate_limit_handler(request: Request, exc: RateLimitExceeded):
    """Custom rate limit handler with metrics"""
    # Record rate limit exceeded metric
    endpoint = request.url.path
    MetricsCollector.record_rate_limit_exceeded(endpoint)

    # Call default handler (returns JSONResponse)
    return _rate_limit_exceeded_handler(request, exc)


# Add rate limit handler
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, custom_rate_limit_handler)


@app.exception_handler(KeyDatabaseError)
async def key_database_error_handler(request: Request, exc: KeyDatabaseError):
    """Not a wrong key: the client should try again"""
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# Add middlewares (order matters!)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(CORSHeadersMiddleware)

# Add usage tracking middleware
# Enabled by default, can be disabled via USAGE_TRACKING_ENABLED=false
app.add_middleware(UsageTrackingMiddleware, enabled=usage_tracking_enabled())


def _body_limit(path: str) -> int:
    """Bytes a request to this path may have; form fields count too."""
    config = Config.from_env()
    several = path in ("/api/upload/multiple", "/upload-multiple")
    megabytes = (
        config.max_request_size_mb
        if several
        else max(config.max_file_size_mb, config.multimodal_image_max_mb) + 1
    )
    return megabytes * 1024 * 1024


async def _has_known_key(request: Request) -> bool:
    return await optional_api_key(request) is not None


# Added last, so it is the first to see a request
app.add_middleware(BodyLimitMiddleware, limit_for=_body_limit, is_known=_has_known_key)

# Include routers (API key management, batch search, dashboard)
app.include_router(admin_router)
app.include_router(dashboard_router)
app.include_router(batch_router)
app.include_router(ws_router)

# Pages of the dashboard up to 1.11.0, and where their content is now
for _old, _new in {
    "search": "",
    "upload": "documents.html",
    "landing": "server.html",
    "cache": "server.html",
    "metrics": "server.html",
    "admin": "keys.html",
}.items():
    app.add_route(
        f"/dashboard/{_old}.html",
        RedirectResponse(f"/dashboard/{_new}"),
        include_in_schema=False,
    )

# Serve frontend/dashboard directory at /dashboard/
try:
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles

    # In the source tree, or where an installed package has it
    _frontend_path = Path(__file__).parent.parent / "frontend" / "dashboard"
    if not _frontend_path.exists():
        _frontend_path = Path(__file__).parent / "_dashboard"
    if _frontend_path.exists():
        app.mount(
            "/dashboard",
            StaticFiles(directory=str(_frontend_path), html=True),
            name="dashboard",
        )
except Exception as _e:  # pragma: no cover
    # Static serving is optional — API still works without it
    logger.warning("Dashboard pages are not served: %s", _e)


# Global instances
searcher: Optional[FlamehavenFileSearch] = None
search_cache = None  # Initialized lazily
startup_time = time.time()


# Pydantic models
class SearchRequest(BaseModel):
    """Search request model with semantic search support"""

    query: str = Field(..., description="Search query", min_length=0)
    store_name: str = Field(default="default", description="Store name to search in")
    model: Optional[str] = Field(None, description="Model to use for generation")
    max_tokens: Optional[int] = Field(
        None, description="Maximum output tokens", gt=0, le=8192
    )
    temperature: Optional[float] = Field(
        None, description="Model temperature", ge=0.0, le=2.0
    )
    search_mode: Literal["keyword", "semantic", "hybrid"] = Field(
        default="keyword", description="Search mode: 'keyword', 'semantic', or 'hybrid'"
    )
    vector_backend: Optional[str] = Field(
        None, description="Vector backend override: auto, memory, postgres, chronos"
    )


class SearchResponse(BaseModel):
    """Search response model with semantic search support"""

    status: str
    answer: Optional[str] = None
    sources: Optional[List[dict]] = None
    model: Optional[str] = None
    query: Optional[str] = None
    store: Optional[str] = None
    message: Optional[str] = None
    request_id: Optional[str] = None
    # The parts of the answer with the title and uri of the document that each is
    # from; absent if a language model wrote the answer
    passages: Optional[List[dict]] = None
    # Title and uri of every passage that the language model was given
    evidence: Optional[List[dict]] = None

    # Phase 2 additions
    refined_query: Optional[str] = None
    corrections: Optional[List[str]] = None
    search_mode: Optional[str] = None
    vector_backend: Optional[str] = None
    search_intent: Optional[dict] = None
    semantic_results: Optional[List] = None
    multimodal: Optional[dict] = None

    # Quality-gate fields (P1 fix: previously stripped by Pydantic)
    search_confidence: Optional[float] = None
    exact_note_match: Optional[bool] = None
    low_confidence: Optional[bool] = None
    # Words of the question that stand nowhere in the first source
    missing_words: Optional[List[str]] = None
    # How search_confidence was found: "word_coverage" = share of the question's
    # words in the best passage of the first source, "vector_similarity" = cosine of
    # the best hit (multimodal search). Absent when confidence is None.
    confidence_method: Optional[str] = None


class PassagesRequest(BaseModel):
    """Search by a program that reads the passages itself"""

    query: str = Field(..., description="The question")
    store_name: str = Field(default="default", description="Store to search")
    rewrites: List[str] = Field(
        default_factory=list,
        max_length=5,
        description="The question again in words that a document may use",
    )
    limit: int = Field(default=PASSAGES, ge=1, le=50, description="Most passages")
    skip: int = Field(
        default=0, ge=0, description="Passages of this search that you have already"
    )


class ConfirmRequest(BaseModel):
    """A quote to check against the passage it was taken from"""

    passage_id: str = Field(..., description="id from POST /api/passages")
    quote: str = Field(..., description="Words of the passage, copied exactly")
    store_name: str = Field(default="default", description="Store of the passage")
    remember: Optional[str] = Field(
        None,
        description="The question that the passage answers: later searches find the "
        "passage by its words. Needs the permission 'upload'",
    )


class UploadResponse(BaseModel):
    """Upload response model"""

    status: str
    store: Optional[str] = None
    file: Optional[str] = None
    filename: Optional[str] = None
    size_mb: Optional[float] = None
    message: Optional[str] = None
    request_id: Optional[str] = None
    # True if the same content is already in the store under this name
    deduplicated: Optional[bool] = None
    # Whether the store is on disk; None if PERSIST_PATH is not set
    persisted: Optional[bool] = None


class MultipleUploadResponse(BaseModel):
    """Multiple upload response"""

    status: str
    files: List[dict]
    total: int
    successful: int
    failed: int
    request_id: Optional[str] = None


class StoreRequest(BaseModel):
    """Store creation request"""

    name: str = Field(
        default="default", description="Store name", min_length=1, max_length=100
    )


class HealthResponse(BaseModel):
    """Enhanced health check response"""

    status: str
    version: str
    uptime: str
    uptime_seconds: float
    uptime_formatted: str
    searcher_initialized: bool
    timestamp: str
    system: dict
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None


class MetricsResponse(BaseModel):
    """Enhanced metrics response"""

    stores_count: int
    stores: List[str]
    config: dict
    system: dict
    uptime_seconds: float
    cache: Optional[dict] = None
    health_status: Optional[str] = None
    prometheus: Optional[dict] = None


def _create_default_store(fs: "FlamehavenFileSearch") -> None:
    """Create the store that is used when a request names none."""
    try:
        fs.create_store("default")
    except Exception as exc:  # pragma: no cover
        logger.warning("Unable to create default store: %s", exc)


# A new server often starts before the old one has stopped
_FOLDER_WAIT_SEC = 10.0


def _open_searcher(config: Config) -> "FlamehavenFileSearch":
    """Waits if another process still uses PERSIST_PATH, and gives up in the end."""
    deadline = time.monotonic() + _FOLDER_WAIT_SEC
    while True:
        try:
            return FlamehavenFileSearch(config=config, keep_documents_here=True)
        except PersistPathInUse:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def _init_searcher(config: Config) -> "Optional[FlamehavenFileSearch]":
    """Create FlamehavenFileSearch, seed the default store, and wire sub-routers."""
    try:
        fs = _open_searcher(config)
        logger.info("FLAMEHAVEN FileSearch v%s initialized successfully", _VERSION)
        if not config.persist_path:
            logger.warning(
                "PERSIST_PATH is not set: all uploaded documents are lost when "
                "the server stops"
            )
        _create_default_store(fs)
        batch_routes.set_searcher(fs)
        _ws_routes.set_searcher(fs)
        return fs
    except PersistPathInUse as exc:
        # Ends the server: whoever starts it again may then find the folder free
        logger.error("%s", exc)
        raise
    except Exception as exc:  # pragma: no cover
        logger.warning(
            "Failed to initialize FLAMEHAVEN FileSearch (%s); running without searcher",
            exc,
        )
        return None


def _init_cache(config: Config):
    """Create and return the search cache, or None on failure."""
    try:
        cache = config.create_search_cache()
        logger.info(
            "Cache initialized: %s backend, %d items max, %ds TTL",
            config.cache_backend,
            config.cache_max_size,
            config.cache_ttl_sec,
        )
        return cache
    except Exception as exc:  # pragma: no cover
        logger.warning("Failed to initialize cache system: %s", exc)
        return None


def _init_metrics() -> None:
    """Update system metrics and log Prometheus status."""
    try:
        MetricsCollector.update_system_metrics()
        if _metrics_enabled():
            logger.info("Prometheus metrics enabled at /prometheus")
        else:
            logger.info(
                "Prometheus metrics disabled (set FLAMEHAVEN_METRICS_ENABLED=1)"
            )
    except Exception as exc:  # pragma: no cover
        logger.warning("Failed to initialize metrics collector: %s", exc)


def _warn_of_open_doors() -> None:
    """Settings that allow more than the keys say must not be forgotten."""
    if legacy_document_access():
        logger.warning(
            "FLAMEHAVEN_LEGACY_DOCUMENT_ACCESS is on: every key with 'search' can open "
            "whole documents and every key with 'stores' can delete them. Give keys "
            "documents:read or documents:delete instead and switch it off; a later "
            "version will remove it"
        )
    if _metrics_open_to_this_computer():
        logger.warning(
            "FLAMEHAVEN_METRICS_LOCAL_ACCESS is on: /metrics and /prometheus need no "
            "key on this computer. Do not use it behind a proxy on this computer"
        )


def initialize_services(force: bool = False) -> None:
    """Initialize searcher, cache, and metrics."""
    global searcher, search_cache, startup_time
    if not force and searcher is not None and search_cache is not None:
        return
    startup_time = time.time()
    config = Config.from_env()
    if config.oauth_enabled and not config.oauth_audience:
        logger.warning(
            "OAUTH_AUDIENCE is not set: only tokens that name no audience are accepted"
        )
    searcher = _init_searcher(config)
    search_cache = _init_cache(config)
    register_search_cache(search_cache)
    _init_metrics()
    _warn_of_open_doors()
    # Ensure the configured FAS_API_KEY survives restarts (P1-2 fix).
    fas_key = os.getenv("FAS_API_KEY", "").strip()
    if len(fas_key) >= _MIN_FAS_KEY_LENGTH:
        from .auth import bootstrap_api_key

        bootstrap_api_key(fas_key)
    elif fas_key:
        logger.error(
            "FAS_API_KEY ignored: shorter than %d characters", _MIN_FAS_KEY_LENGTH
        )


# Counts changes to the index, so that a search that began before a change does
# not put its outdated answer in the cache
_index_version = 0


def _index_changed() -> None:
    """Forget all cached answers. Call after every upload and store deletion."""
    global _index_version
    _index_version += 1
    if search_cache:
        search_cache.invalidate()


# Helper functions
def format_uptime(seconds: float) -> str:
    """Format uptime in human-readable format"""
    days = int(seconds // 86400)
    hours = int((seconds % 86400) // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)

    if days > 0:
        return f"{days}d {hours}h {minutes}m {secs}s"
    elif hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    elif minutes > 0:
        return f"{minutes}m {secs}s"
    else:
        return f"{secs}s"


def get_system_info() -> dict:
    """Get system information"""
    try:
        cpu_percent = psutil.cpu_percent(interval=None)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        return {
            "cpu_percent": round(cpu_percent, 2),
            "memory_percent": round(memory.percent, 2),
            "memory_available_mb": round(memory.available / (1024 * 1024), 2),
            "disk_percent": round(disk.percent, 2),
            "disk_free_gb": round(disk.free / (1024 * 1024 * 1024), 2),
        }
    except Exception as e:
        logger.warning(f"Failed to get system info: {e}")
        return {"error": "unavailable"}


# Health check endpoint
@app.get("/health", response_model=HealthResponse, tags=["Health"])
@limiter.limit("100/minute")
async def health_check(request: Request, response: Response):
    """
    Enhanced health check endpoint with system information

    Returns:
        Detailed service health status; HTTP 503 if searching is not possible
    """
    if not searcher:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    uptime = time.time() - startup_time

    llm_provider = searcher.config.llm_provider if searcher else None
    if searcher and searcher._use_provider_rag and searcher._llm_provider:
        llm_model = searcher._llm_provider.provider_name
    else:
        llm_model = None  # answers are passages

    return {
        "status": "healthy" if searcher else "unhealthy",
        "version": _VERSION,
        "uptime_seconds": round(uptime, 2),
        "uptime_formatted": format_uptime(uptime),
        "uptime": format_uptime(uptime),
        "searcher_initialized": searcher is not None,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "system": get_system_info(),
        "llm_provider": llm_provider,
        "llm_model": llm_model,
    }


# Upload endpoints
@app.post("/api/upload/single", response_model=UploadResponse, tags=["Files"])
@limiter.limit(_UPLOAD_SINGLE_RATE)
async def upload_single_file(
    request: Request,
    file: UploadFile = File(..., description="File to upload"),
    store: str = Form(default="default", description="Store name"),
    path: Optional[str] = Form(
        default=None,
        max_length=1000,
        description="Identifies the document in the store, e.g. docs/README.md. "
        "Default: the file name",
    ),
    api_key: APIKeyInfo = Depends(require_permission("upload")),
):
    """
    Upload a single file to a store (Rate limited: 10/min)

    Uploading again with the same path (or, without path, the same file name)
    replaces the document.

    Args:
        file: File to upload (max 50MB)
        store: Store name (creates if doesn't exist)
        path: Keeps files with the same name apart

    Returns:
        Upload result with status and file info

    Raises:
        InvalidFilenameError: If filename is invalid
        FileSizeExceededError: If file size exceeds limit
        ServiceUnavailableError: If service not initialized
    """
    request_id = get_request_id(request)
    start_time = time.time()
    require_store(api_key, store)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    temp_dir = tempfile.mkdtemp()
    try:
        # Get file size
        file.file.seek(0, 2)  # Seek to end
        file_size = file.file.tell()
        file.file.seek(0)  # Reset to beginning

        # Validate file upload
        config = Config.from_env()
        validated_filename, _ = validate_upload_file(
            file.filename,
            file_size,
            file.content_type or "application/octet-stream",
            config.max_file_size_mb,
        )

        file_path = os.path.join(temp_dir, validated_filename)

        # Save uploaded file
        with open(file_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        logger.info(f"[{request_id}] Uploaded file to temp: {file_path}")

        # Upload to searcher
        result = await run_in_threadpool(
            searcher.upload_file,
            file_path,
            store_name=store,
            source_path=path or validated_filename,
        )
        if result["status"] == "error":
            raise FileProcessingError(result["message"], validated_filename)
        _index_changed()
        result["request_id"] = request_id
        result["filename"] = validated_filename

        # Record metrics
        duration = time.time() - start_time
        MetricsCollector.record_file_upload(
            store=store, size_bytes=file_size, duration=duration, success=True
        )

        return result

    except FileSearchException as e:
        _record_upload_failure(
            store, start_time, e.__class__.__name__, "/api/upload/single"
        )
        raise
    except Exception as e:
        _record_upload_failure(
            store, start_time, "UnexpectedError", "/api/upload/single"
        )
        logger.error(f"[{request_id}] Upload failed: {e}")
        raise _internal_error(request_id)
    finally:
        # Cleanup temp file
        try:
            shutil.rmtree(temp_dir)
        except Exception as e:
            logger.warning(f"[{request_id}] Failed to cleanup temp dir: {e}")


def _save_upload_file(file, temp_dir: str, config, request_id: str):
    """Save one upload file to temp_dir after validation.

    Returns (result_dict, saved_path_or_None).
    """
    try:
        file.file.seek(0, 2)
        file_size = file.file.tell()
        file.file.seek(0)

        validated_filename, _ = validate_upload_file(
            file.filename,
            file_size,
            file.content_type or "application/octet-stream",
            config.max_file_size_mb,
        )

        file_path = os.path.join(temp_dir, validated_filename)
        if os.path.exists(file_path):
            raise FileProcessingError(
                "Another file in this request has the same name", validated_filename
            )
        with open(file_path, "wb") as fh:
            shutil.copyfileobj(file.file, fh)

        result = {
            "filename": validated_filename,
            "status": "saved",
            "size_mb": round(file_size / (1024 * 1024), 2),
        }
        return result, file_path

    except FileSearchException as exc:
        logger.warning(
            "[%s] File validation failed for %s: %s", request_id, file.filename, exc
        )
        return {"filename": file.filename, "status": "failed", "error": str(exc)}, None


@app.post("/upload", response_model=UploadResponse, include_in_schema=False)
@limiter.limit(_UPLOAD_SINGLE_RATE)
async def upload_single_file_legacy(
    request: Request,
    file: UploadFile = File(..., description="File to upload"),
    store: str = Form(default="default", description="Store name"),
    path: Optional[str] = Form(default=None, max_length=1000),
    api_key: APIKeyInfo = Depends(require_permission("upload")),
):
    """Legacy compatibility endpoint that proxies to /api/upload/single."""
    return await upload_single_file(request, file, store, path, api_key)


@app.post("/api/upload/multiple", response_model=MultipleUploadResponse, tags=["Files"])
@limiter.limit(_UPLOAD_MULTI_RATE)
async def upload_multiple_files(
    request: Request,
    files: List[UploadFile] = File(..., description="Files to upload"),
    store: str = Form(default="default", description="Store name"),
    api_key: APIKeyInfo = Depends(require_permission("upload")),
):
    """
    Upload multiple files to a store (Rate limited: 5/min)

    Args:
        files: List of files to upload
        store: Store name (creates if doesn't exist)

    Returns:
        Upload results for all files

    Raises:
        ServiceUnavailableError: If service not initialized
    """
    request_id = get_request_id(request)
    require_store(api_key, store)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    temp_dir = tempfile.mkdtemp()
    results = []
    saved = []  # (entry of results, path in temp_dir)

    try:
        config = Config.from_env()

        for file in files:
            result, saved_path = _save_upload_file(file, temp_dir, config, request_id)
            results.append(result)
            if saved_path:
                saved.append((result, saved_path))

        logger.info("[%s] Saved %d files to temp", request_id, len(saved))

        # Upload all valid files
        if saved:
            uploads = await run_in_threadpool(
                searcher.upload_files,
                [file_path for _, file_path in saved],
                store_name=store,
                source_paths=[entry["filename"] for entry, _ in saved],
            )
            _index_changed()
            for (entry, _), upload in zip(saved, uploads["results"]):
                outcome = upload["result"]
                if outcome["status"] == "error":
                    entry.update(status="failed", error=outcome["message"])
                    continue
                entry["status"] = "success"
                for key in ("message", "persisted", "deduplicated"):
                    if key in outcome:
                        entry[key] = outcome[key]

        successful = sum(entry["status"] == "success" for entry in results)
        failed = len(results) - successful
        response_payload = {
            "status": "success" if successful > 0 else "failed",
            "files": results,
            "total": len(files),
            "successful": successful,
            "failed": failed,
            "request_id": request_id,
        }

        status_code = 200 if successful > 0 else 400
        return JSONResponse(status_code=status_code, content=response_payload)

    except Exception as e:
        logger.error(f"[{request_id}] Multiple upload failed: {e}")
        raise _internal_error(request_id)
    finally:
        try:
            shutil.rmtree(temp_dir)
        except Exception as e:
            logger.warning(f"[{request_id}] Failed to cleanup temp dir: {e}")


@app.post(
    "/upload-multiple",
    response_model=MultipleUploadResponse,
    include_in_schema=False,
)
@limiter.limit(_UPLOAD_MULTI_RATE)
async def upload_multiple_files_legacy(
    request: Request,
    files: List[UploadFile] = File(..., description="Files to upload"),
    store: str = Form(default="default", description="Store name"),
    api_key: APIKeyInfo = Depends(require_permission("upload")),
):
    """Legacy compatibility endpoint that proxies to /api/upload/multiple."""
    return await upload_multiple_files(request, files, store, api_key)


# Search endpoints
@app.post("/api/search", response_model=SearchResponse, tags=["Search"])
@limiter.limit(_SEARCH_RATE)
async def search(
    request: Request,
    search_request: SearchRequest,
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """
    Search files and get AI-generated answers (Rate limited: 100/min)

    Uses LRU caching with 1-hour TTL for improved performance.

    Args:
        search_request: Search request with query and parameters

    Returns:
        Answer with citations from uploaded files

    Raises:
        EmptySearchQueryError: If query is empty
        InvalidSearchQueryError: If query is invalid
        ServiceUnavailableError: If service not initialized
    """
    request_id = get_request_id(request)
    start_time = time.time()
    require_store(api_key, search_request.store_name)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    try:
        # Validate search request
        validated_query, _ = validate_search_request(search_request.query)

        vector_backend = _normalize_vector_backend(search_request.vector_backend)
        # Check cache first
        cache_key_params = {
            "model": search_request.model,
            "max_tokens": search_request.max_tokens,
            "temperature": search_request.temperature,
            "search_mode": search_request.search_mode,
            "vector_backend": vector_backend or "auto",
        }
        index_version = _index_version
        cached_result = search_cache.get(
            validated_query, search_request.store_name, **cache_key_params
        )

        if cached_result:
            # Cache hit - return cached result
            cached_result["request_id"] = request_id
            duration = time.time() - start_time

            # Record metrics
            MetricsCollector.record_cache_hit("search")
            results_count = len(cached_result.get("sources", []))
            MetricsCollector.record_search(
                store=search_request.store_name,
                duration=duration,
                results_count=results_count,
                success=True,
            )

            logger.info(
                f"[{request_id}] Cache HIT for query: {validated_query[:50]}..."
            )
            return cached_result

        # Cache miss - perform search
        MetricsCollector.record_cache_miss("search")
        logger.info(f"[{request_id}] Cache MISS for query: {validated_query[:50]}...")

        result = await run_in_threadpool(
            searcher.search,
            query=validated_query,
            store_name=search_request.store_name,
            model=search_request.model,
            max_tokens=search_request.max_tokens,
            temperature=search_request.temperature,
            search_mode=search_request.search_mode,
            vector_backend=vector_backend,
        )

        result["request_id"] = request_id

        if result["status"] == "error":
            # Record failed search
            duration = time.time() - start_time
            MetricsCollector.record_search(
                store=search_request.store_name,
                duration=duration,
                results_count=0,
                success=False,
            )
            MetricsCollector.record_error(
                error_type="SearchError", endpoint="/api/search"
            )
            if result.get("provider_failed"):
                status_code = status.HTTP_502_BAD_GATEWAY
            elif "not found" in result.get("message", "").lower():
                status_code = 404
            else:
                status_code = 400
            raise HTTPException(status_code=status_code, detail=result["message"])

        # Cache the successful result
        if index_version == _index_version:
            search_cache.set(
                validated_query, search_request.store_name, result, **cache_key_params
            )

        # Record metrics
        duration = time.time() - start_time
        results_count = len(result.get("sources", []))
        MetricsCollector.record_search(
            store=search_request.store_name,
            duration=duration,
            results_count=results_count,
            success=True,
        )

        # Update cache size metrics
        cache_stats = search_cache.get_stats()
        MetricsCollector.update_cache_size("search", cache_stats["current_size"])

        return result

    except FileSearchException as e:
        duration = time.time() - start_time
        MetricsCollector.record_search(
            store=search_request.store_name,
            duration=duration,
            results_count=0,
            success=False,
        )
        MetricsCollector.record_error(
            error_type=e.__class__.__name__, endpoint="/api/search"
        )
        raise
    except HTTPException:
        raise
    except Exception as e:
        duration = time.time() - start_time
        MetricsCollector.record_search(
            store=search_request.store_name,
            duration=duration,
            results_count=0,
            success=False,
        )
        MetricsCollector.record_error(
            error_type="UnexpectedError", endpoint="/api/search"
        )
        logger.error(f"[{request_id}] Search failed: {e}")
        raise _internal_error(request_id)


@app.post("/api/search/multimodal", response_model=SearchResponse, tags=["Search"])
@limiter.limit("60/minute")
async def search_multimodal(
    request: Request,
    query: str = Form(..., description="Search query"),
    store_name: str = Form(default="default", description="Store name"),
    model: Optional[str] = Form(None, description="Model to use"),
    max_tokens: Optional[int] = Form(None, description="Maximum output tokens"),
    temperature: Optional[float] = Form(None, description="Model temperature"),
    vector_backend: Optional[str] = Form(
        None, description="Vector backend override: auto, memory, postgres, chronos"
    ),
    image: Optional[UploadFile] = File(None, description="Optional image file"),
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """
    Multimodal search combining text and optional image input.
    """
    request_id = get_request_id(request)
    start_time = time.time()
    require_store(api_key, store_name)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    try:
        validated_query, _ = validate_search_request(query)
        vector_backend = _normalize_vector_backend(vector_backend)

        if not searcher.config.multimodal_enabled:
            raise HTTPException(status_code=400, detail="Multimodal search is disabled")

        image_bytes = None
        if image:
            if not ImageValidator.validate_image_type(image.content_type or ""):
                raise HTTPException(status_code=400, detail="Unsupported image type")
            image_bytes = await image.read()
            FileSizeValidator.validate_file_size(
                len(image_bytes),
                searcher.config.multimodal_image_max_mb,
                image.filename,
            )

        result = await run_in_threadpool(
            searcher.search_multimodal,
            query=validated_query,
            image_bytes=image_bytes,
            store_name=store_name,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            vector_backend=vector_backend,
        )

        result["request_id"] = request_id

        if result["status"] == "error":
            duration = time.time() - start_time
            MetricsCollector.record_search(
                store=store_name,
                duration=duration,
                results_count=0,
                success=False,
            )
            MetricsCollector.record_error(
                error_type="MultimodalSearchError",
                endpoint="/api/search/multimodal",
            )
            missing = "not found" in result.get("message", "").lower()
            raise HTTPException(
                status_code=404 if missing else 400, detail=result["message"]
            )

        duration = time.time() - start_time
        results_count = len(result.get("sources", []))
        MetricsCollector.record_search(
            store=store_name,
            duration=duration,
            results_count=results_count,
            success=True,
        )

        return result

    except FileSearchException as e:
        duration = time.time() - start_time
        MetricsCollector.record_search(
            store=store_name,
            duration=duration,
            results_count=0,
            success=False,
        )
        MetricsCollector.record_error(
            error_type=e.__class__.__name__, endpoint="/api/search/multimodal"
        )
        raise
    except HTTPException:
        raise
    except Exception as e:
        duration = time.time() - start_time
        MetricsCollector.record_search(
            store=store_name,
            duration=duration,
            results_count=0,
            success=False,
        )
        MetricsCollector.record_error(
            error_type="UnexpectedError", endpoint="/api/search/multimodal"
        )
        logger.error(f"[{request_id}] Multimodal search failed: {e}")
        raise _internal_error(request_id)


@app.get("/api/search", response_model=SearchResponse, tags=["Search"])
@limiter.limit(_SEARCH_RATE)
async def search_get(
    request: Request,
    q: str = Query(..., description="Search query", min_length=1),
    store: str = Query(default="default", description="Store name"),
    model: Optional[str] = Query(None, description="Model to use"),
    vector_backend: Optional[str] = Query(
        None, description="Vector backend override: auto, memory, postgres, chronos"
    ),
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """
    Search files - GET method for simple queries (Rate limited: 100/min)

    Args:
        q: Search query
        store: Store name
        model: Optional model override

    Returns:
        Answer with citations
    """
    search_request = SearchRequest(
        query=q,
        store_name=store,
        model=model,
        vector_backend=vector_backend,
    )
    return await search(request, search_request, api_key)


@app.post("/search", response_model=SearchResponse, include_in_schema=False)
@limiter.limit(_SEARCH_RATE)
async def search_post_legacy(
    request: Request,
    search_request: SearchRequest,
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """Legacy compatibility endpoint that proxies to /api/search (POST)."""
    return await search(request, search_request, api_key)


@app.get("/search", response_model=SearchResponse, include_in_schema=False)
@limiter.limit(_SEARCH_RATE)
async def search_get_legacy(
    request: Request,
    q: str = Query(..., description="Search query", min_length=1),
    store: str = Query(default="default", description="Store name"),
    model: Optional[str] = Query(None, description="Model to use"),
    vector_backend: Optional[str] = Query(
        None, description="Vector backend override: auto, memory, postgres, chronos"
    ),
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """Legacy compatibility endpoint that proxies to /api/search (GET)."""
    return await search_get(
        request,
        q=q,
        store=store,
        model=model,
        vector_backend=vector_backend,
        api_key=api_key,
    )


def _checked(result: dict, request_id: str) -> dict:
    if result["status"] == "error":
        code = 404 if "not found" in result["message"] else 400
        raise HTTPException(status_code=code, detail=result["message"])
    return {**result, "request_id": request_id}


@app.post("/api/passages", tags=["Search"])
@limiter.limit(_SEARCH_RATE)
async def find_passages(
    request: Request,
    body: PassagesRequest,
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """
    Passages to answer from, for a program that brings its own language model
    (Rate limited: 100/min)
    """
    require_store(api_key, body.store_name)
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")
    query, *rewrites = [
        validate_search_request(text)[0] for text in (body.query, *body.rewrites)
    ]
    result = await run_in_threadpool(
        searcher.find_passages,
        query,
        body.store_name,
        rewrites,
        body.limit,
        body.skip,
    )
    return _checked(result, get_request_id(request))


@app.post("/api/passages/confirm", tags=["Search"])
@limiter.limit(_SEARCH_RATE)
async def confirm_passage(
    request: Request,
    body: ConfirmRequest,
    api_key: APIKeyInfo = Depends(require_permission("search")),
):
    """
    Whether a quote stands in a passage; can remember the question that the passage
    answers (Rate limited: 100/min)
    """
    require_store(api_key, body.store_name)
    if body.remember is not None and not has_permission(api_key, "upload"):
        raise HTTPException(403, detail="Permission 'upload' required to remember")
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")
    remember = body.remember and validate_search_request(body.remember)[0]
    result = await run_in_threadpool(
        searcher.confirm_passage, body.passage_id, body.quote, body.store_name, remember
    )
    if result.get("remembered"):
        _index_changed()
    return _checked(result, get_request_id(request))


def _audit_result(
    request: Request,
    api_key: APIKeyInfo,
    action: str,
    result: dict,
    store: str,
    uri: Optional[str] = None,
) -> None:
    outcome = "done" if result["status"] == "success" else "failed"
    granted_by = getattr(request.state, "granted_by", None)
    audit(request, api_key, action, outcome, store, uri, granted_by)


# Documents
@app.get("/api/documents", tags=["Documents"])
@limiter.limit(_SEARCH_RATE)
async def list_documents(
    request: Request,
    store: str = Query(default="default", description="Store name"),
    find: str = Query(default="", description="Part of the title or path"),
    limit: int = Query(default=100, ge=1, le=1000),
    skip: int = Query(default=0, ge=0),
    api_key: APIKeyInfo = Depends(
        require_document_permission(READ_DOCUMENTS, "document.list")
    ),
):
    """
    The documents of a store by title; needs the permission "documents:read"
    (Rate limited: 100/min)
    """
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")
    result = await run_in_threadpool(searcher.list_documents, store, find, limit, skip)
    return _checked(result, get_request_id(request))


@app.get("/api/documents/text", tags=["Documents"])
@limiter.limit(_SEARCH_RATE)
async def read_document(
    request: Request,
    uri: str = Query(..., description="The uri of a document or source"),
    store: str = Query(default="default", description="Store name"),
    api_key: APIKeyInfo = Depends(
        require_document_permission(READ_DOCUMENTS, "document.read")
    ),
):
    """
    The text that was read from a file, without access keys that stand in it; needs the
    permission "documents:read" (Rate limited: 100/min)
    """
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")
    result = await run_in_threadpool(searcher.read_document, store, uri)
    _audit_result(request, api_key, "document.read", result, store, uri)
    return _checked(result, get_request_id(request))


@app.delete("/api/documents", tags=["Documents"])
@limiter.limit("100/minute")
async def delete_document(
    request: Request,
    uri: str = Query(..., description="The uri of a document"),
    store: str = Query(default="default", description="Store name"),
    api_key: APIKeyInfo = Depends(
        require_document_permission(DELETE_DOCUMENTS, "document.delete")
    ),
):
    """
    Delete a document; needs the permission "documents:delete" (Rate limited: 100/min)
    """
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")
    result = await run_in_threadpool(searcher.delete_document, store, uri)
    _audit_result(request, api_key, "document.delete", result, store, uri)
    _index_changed()
    return _checked(result, get_request_id(request))


@app.get("/api/me", tags=["Info"])
@limiter.limit("100/minute")
async def about_this_key(request: Request, key: str = Depends(extract_api_key)):
    """
    What the key of this request may do, and what this server can do
    (Rate limited: 100/min)
    """
    try:
        admin_of(request, key)
        # The admin key of the server is in no list of keys and cannot search
        info = get_key_manager().validate_key(key)
        admin = True
    except HTTPException as exc:
        if exc.status_code != status.HTTP_403_FORBIDDEN:
            raise
        info = await get_current_api_key(request, key)
        admin = False
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    if searcher._llm_provider:
        model = searcher._llm_provider.provider_name
    elif searcher._use_native_client:
        model = searcher.config.default_model
    else:
        model = None
    if searcher._use_native_client:
        documents_in = "google"
    elif searcher._database:
        documents_in = "postgres"
    else:
        documents_in = "disk" if searcher._persistence else "memory"
    return {
        "name": info.name if info else "Admin key of the server",
        "may": {
            **{
                name: bool(info and has_permission(info, name))
                for name in ("search", "upload", "stores")
            },
            **{
                name: bool(info and document_grant(info, name))
                for name in (READ_DOCUMENTS, DELETE_DOCUMENTS)
            },
            "admin": admin,
        },
        "only_stores": info and only_stores(info),
        "server": {
            "documents_in": documents_in,
            "model": model,
            "reads_pictures": searcher.multimodal_processor is not None,
            "search_by_picture": searcher.config.multimodal_enabled,
            "max_file_mb": searcher.config.max_file_size_mb,
        },
        "request_id": get_request_id(request),
    }


# Store management endpoints
@app.post("/api/stores", tags=["Stores"])
@limiter.limit("20/minute")
async def create_store(
    request: Request,
    store_request: StoreRequest,
    api_key: APIKeyInfo = Depends(require_permission("stores")),
):
    """
    Create a new file search store (Rate limited: 20/min)

    Args:
        store_request: Store creation request

    Returns:
        Store resource name
    """
    request_id = get_request_id(request)
    require_store(api_key, store_request.name)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    try:
        store_name = searcher.create_store(name=store_request.name)
        return {
            "status": "success",
            "store_name": store_request.name,
            "resource": store_name,
            "request_id": request_id,
        }
    except Exception as e:
        logger.error(f"[{request_id}] Store creation failed: {e}")
        raise _internal_error(request_id)


@app.post("/stores", include_in_schema=False)
@limiter.limit("20/minute")
async def create_store_legacy(
    request: Request,
    store_request: StoreRequest,
    api_key: APIKeyInfo = Depends(require_permission("stores")),
):
    """Legacy compatibility endpoint that proxies to /api/stores."""
    return await create_store(request, store_request, api_key)


@app.get("/api/stores", tags=["Stores"])
@limiter.limit("100/minute")
async def list_stores(
    request: Request, api_key: APIKeyInfo = Depends(get_current_api_key)
):
    """
    List all created stores (Rate limited: 100/min)

    Returns:
        Dictionary of store names to resource names
    """
    request_id = get_request_id(request)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    stores = {
        name: resource
        for name, resource in searcher.list_stores().items()
        if may_use_store(api_key, name)
    }
    return {
        "status": "success",
        "count": len(stores),
        "stores": stores,
        "documents": (
            None  # Gemini's own file search does not tell
            if searcher._use_native_client
            else {name: searcher.count_documents(name) for name in stores}
        ),
        "request_id": request_id,
    }


@app.get("/stores", include_in_schema=False)
@limiter.limit("100/minute")
async def list_stores_legacy(
    request: Request,
    api_key: APIKeyInfo = Depends(get_current_api_key),
):
    """Legacy compatibility endpoint that proxies to /api/stores."""
    return await list_stores(request, api_key)


@app.delete("/api/stores/{store_name:path}", tags=["Stores"])
@limiter.limit("20/minute")
async def delete_store(
    request: Request,
    store_name: str,
    api_key: APIKeyInfo = Depends(require_permission("stores")),
):
    """
    Delete a store (Rate limited: 20/min)

    Args:
        store_name: Name of store to delete

    Returns:
        Deletion result
    """
    request_id = get_request_id(request)
    require_store(api_key, store_name)

    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    result = await run_in_threadpool(searcher.delete_store, store_name)
    request.state.granted_by = (
        "stores" if "stores" in (api_key.permissions or []) else "admin"
    )
    _audit_result(request, api_key, "store.delete", result, store_name)
    _index_changed()
    result["request_id"] = request_id

    if result["status"] == "error":
        raise HTTPException(status_code=404, detail=result["message"])

    return result


# Metrics endpoints
@app.get("/prometheus", tags=["Monitoring"])
@limiter.limit("100/minute")
async def prometheus_metrics(request: Request, _: None = Depends(_metrics_access)):
    """
    Prometheus metrics endpoint (Rate limited: 100/min)

    Returns:
        Metrics in Prometheus text format

    Exports:
        - HTTP request metrics (counter, histogram)
        - File upload metrics (counter, size, duration)
        - Search metrics (counter, duration, results count)
        - Cache metrics (hits, misses, size)
        - Rate limit metrics
        - Error metrics
        - System metrics (CPU, memory, disk)
    """
    # Update stores count
    if searcher:
        stores = searcher.list_stores()
        MetricsCollector.update_stores_count(len(stores))

    # Get metrics in Prometheus format
    metrics_text = get_metrics_text()
    return Response(content=metrics_text, media_type=get_metrics_content_type())


@app.get("/metrics", response_model=MetricsResponse, tags=["Monitoring"])
@limiter.limit("100/minute")
async def get_metrics(request: Request, _: None = Depends(_metrics_access)):
    """
    Get enhanced service metrics with cache statistics (Rate limited: 100/min)

    Returns:
        Current metrics, configuration, system info, and cache statistics
    """
    if not searcher:
        raise ServiceUnavailableError("FileSearch", "Service not initialized")

    metrics = searcher.get_metrics()
    metrics["system"] = get_system_info()
    metrics["uptime_seconds"] = round(time.time() - startup_time, 2)
    metrics["health_status"] = "healthy"

    # Ensure required fields for response validation
    metrics.setdefault("stores", list(getattr(searcher, "stores", {}).keys()))
    if "config" not in metrics and getattr(searcher, "config", None):
        metrics["config"] = searcher.config.to_dict()

    # Add cache statistics
    cache_stats = get_all_cache_stats()
    if cache_stats:
        metrics["cache"] = cache_stats
    # Add summarized prometheus counters for UI cards
    metrics["prometheus"] = MetricsCollector.summary()

    return metrics


# /api/metrics alias — dashboard HTML files use this path
@app.get(
    "/api/metrics",
    response_model=MetricsResponse,
    tags=["Monitoring"],
    include_in_schema=False,
)
@limiter.limit("100/minute")
async def get_api_metrics(request: Request, _: None = Depends(_metrics_access)):
    """Alias for /metrics — used by dashboard frontend."""
    return await get_metrics(request)


# Root endpoint
@app.get("/", tags=["Info"])
async def root():
    """
    API information endpoint

    Returns:
        API information and available endpoints
    """
    return {
        "name": "FLAMEHAVEN FileSearch API",
        "version": _VERSION,
        "description": "Open source semantic document search powered by Google Gemini",
        "docs": "/docs",
        "health": "/health",
        "endpoints": {
            "upload_single": "POST /api/upload/single (10/min)",
            "upload_multiple": "POST /api/upload/multiple (5/min)",
            "search": "POST /api/search or GET /api/search?q=... (100/min)",
            "search_multimodal": "POST /api/search/multimodal (60/min)",
            "passages": "POST /api/passages (100/min)",
            "confirm_passage": "POST /api/passages/confirm (100/min)",
            "stores": "GET /api/stores (100/min)",
            "metrics": "GET /metrics (admin-only, 100/min, disabled by default)",
            "prometheus": "GET /prometheus (admin-only, 100/min, disabled by default)",
        },
        "features": {
            "caching": "LRU cache with 1-hour TTL (1000 items)",
            "monitoring": "Prometheus metrics at /prometheus (admin-only, disabled by default)",
            "logging": "Structured JSON logging",
            "security": "Rate limiting, request tracing, OWASP headers",
            "multimodal": "Text + image search (disabled by default)",
        },
        "rate_limits": {
            "upload_single": "10 requests per minute",
            "upload_multiple": "5 requests per minute",
            "search": "100 requests per minute",
            "general": "100 requests per minute",
        },
    }


# Enhanced error handlers
@app.exception_handler(FileSearchException)
async def filesearch_exception_handler(request: Request, exc: FileSearchException):
    """Handle FileSearch custom exceptions"""
    request_id = get_request_id(request)
    error_dict = exc.to_dict()
    error_dict["request_id"] = request_id
    error_dict["timestamp"] = (
        datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    )
    error_dict.setdefault("detail", error_dict.get("message", ""))

    logger.warning(f"[{request_id}] FileSearchException: {exc.message}")

    return JSONResponse(status_code=exc.status_code, content=error_dict)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Handle HTTP exceptions"""
    request_id = get_request_id(request)

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "HTTP_ERROR",
            "message": exc.detail,
            "detail": exc.detail,
            "status_code": exc.status_code,
            "request_id": request_id,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
        headers=exc.headers,
    )


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """Handle general exceptions"""
    request_id = get_request_id(request)
    logger.error(f"[{request_id}] Unhandled exception: {exc}", exc_info=True)

    # Convert to standardized response
    error_response = exception_to_response(exc)
    error_response["request_id"] = request_id
    error_response["timestamp"] = (
        datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    )

    error_response.setdefault("detail", error_response.get("message", ""))

    return JSONResponse(
        status_code=error_response.get("status_code", 500),
        content=error_response,
    )


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    """Convert FastAPI validation errors into standardized responses."""
    request_id = get_request_id(request)

    file_errors = [err for err in exc.errors() if "file" in err.get("loc", [])]
    empty_filename = any(
        "Expected UploadFile" in err.get("msg", "") for err in file_errors
    )

    if not empty_filename:
        return await fastapi_validation_handler(request, exc)

    detail_message = "Invalid filename: Filename cannot be empty"
    error_body = {
        "error": "VALIDATION_ERROR",
        "message": detail_message,
        "detail": detail_message,
        "status_code": 400,
        "request_id": request_id,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    return JSONResponse(status_code=400, content=error_body)


# CLI entry point
def main():
    """Main entry point for CLI"""
    import sys

    import uvicorn

    # Parse simple arguments
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    workers = int(os.getenv("WORKERS", "1"))
    reload = os.getenv("RELOAD", "false").lower() == "true"

    # Check for --help
    if "--help" in sys.argv or "-h" in sys.argv:
        print(f"FLAMEHAVEN FileSearch API Server v{_VERSION}")
        print("\nUsage: flamehaven-api [options]")
        print("\nOptions via environment variables:")
        print("  HOST=0.0.0.0        - Server host")
        print("  PORT=8000           - Server port")
        print("  PERSIST_PATH=...    - Folder that keeps the documents (unset: lost)")
        print("  RELOAD=true         - Enable auto-reload (development)")
        print("  LLM_PROVIDER=gemini - gemini, openai, anthropic, ollama, ...")
        print(
            "  GEMINI_API_KEY=...  - Google Gemini API key (unset: no language model)"
        )
        print("\nExample:")
        print("  export PERSIST_PATH=./data/index")
        print("  flamehaven-api")
        print("\nDocs: http://localhost:8000/docs")
        print("Prometheus: http://localhost:8000/prometheus (disabled by default)")
        return

    config = Config.from_env()
    if config.llm_provider == "gemini" and not config.api_key:
        print("No language model: answers are the best passages of the documents.")
        print("For written answers set GEMINI_API_KEY, or LLM_PROVIDER and its key.")

    if workers > 1:
        # Each process would hold its own index and overwrite the others' files
        print(f"Warning: WORKERS={workers} ignored: the index lives in one process")
        workers = 1

    print(f"Starting FLAMEHAVEN FileSearch API v{_VERSION} on {host}:{port}")
    print(f"Workers: {workers}, Reload: {reload}")
    print("\nEndpoints:")
    print(f"  - Docs:       http://{host}:{port}/docs")
    print(f"  - Health:     http://{host}:{port}/health")
    print(f"  - Metrics:    http://{host}:{port}/metrics (disabled by default)")
    print(f"  - Prometheus: http://{host}:{port}/prometheus (disabled by default)")
    print("\nFeatures:")
    print("  - Rate limiting: 10/min uploads, 100/min searches")
    print("  - Request tracing with X-Request-ID header")
    print("  - Security headers (OWASP compliant)")
    print("  - LRU caching with 1-hour TTL (1000 items)")
    print("  - Prometheus metrics export (disabled by default)")
    print("  - Structured JSON logging")

    uvicorn.run(
        "flamehaven_filesearch.api:app",
        host=host,
        port=port,
        workers=workers if not reload else 1,
        reload=reload,
    )


# For development/testing
if __name__ == "__main__":
    main()
