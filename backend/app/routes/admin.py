"""Admin-only runtime diagnostics; no provider credentials are returned."""
from fastapi import APIRouter, Depends
from app.auth_middleware import AuthContext, require_admin
from services import llm_router

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/llm-status")
async def llm_status(_: AuthContext = Depends(require_admin)):
    return llm_router.status()
