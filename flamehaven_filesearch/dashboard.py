"""Addresses of the first admin pages: their content is in the dashboard now."""

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

router = APIRouter(prefix="/admin", include_in_schema=False)


@router.get("/dashboard")
async def dashboard() -> RedirectResponse:
    return RedirectResponse("/dashboard/keys.html")


@router.get("/health-check")
async def health_check_page() -> RedirectResponse:
    return RedirectResponse("/dashboard/server.html")
