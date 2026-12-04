"""FastAPI application entrypoint for House Safety Knowledge Base (Wave-02 S3)."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.config import get_settings
from app.repo.evidence_repo import PublishVersionUnavailableError
from app.services.standards_search_service import StandardsIndexUnavailable
from core.retrieval.embedding_client import EmbeddingServiceUnavailable


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    get_settings()
    application = FastAPI(
        title="房屋安全知识库 API (Wave-02 S3)",
        version="0.2.0",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(PublishVersionUnavailableError)
    async def publish_snapshot_unavailable_handler(
        _request: Request,
        exc: PublishVersionUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc)},
        )

    @application.exception_handler(EmbeddingServiceUnavailable)
    async def embedding_service_unavailable_handler(
        _request: Request,
        _exc: EmbeddingServiceUnavailable,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "标准向量检索服务不可用，请稍后重试"},
        )

    @application.exception_handler(StandardsIndexUnavailable)
    async def standards_index_unavailable_handler(
        _request: Request,
        exc: StandardsIndexUnavailable,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": f"标准向量索引不可用：{exc}"},
        )

    application.include_router(api_router)

    @application.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
