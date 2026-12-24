import os

from fastapi import APIRouter
from backend.app.config import settings

router = APIRouter()


@router.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": settings.APP_NAME,
        "serper_api_key_present": bool((os.getenv("SERPER_API_KEY") or "").strip()),
        "google_search_provider": (os.getenv("GOOGLE_SEARCH_PROVIDER") or "").strip() or None,
    }