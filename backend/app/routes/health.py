from fastapi import APIRouter
from backend.app.config import settings

router = APIRouter()


@router.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": settings.APP_NAME
    }