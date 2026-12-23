from __future__ import annotations

import hashlib
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from qdrant_client import QdrantClient
from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .answering import generate_answer
from .config import get_settings
from .database import SessionLocal, create_schema, get_session
from .evidence import validate_answer_citations
from .ingest import enqueue
from .logging_setup import configure_logging
from .models import AnswerAudit, Document, Feedback, IngestJob
from .retrieval import RetrievedChunk, SearchEngine, should_refuse
from .schemas import (
    AnswerAuditRead,
    AnswerRequest,
    AnswerResponse,
    Citation,
    DocumentRead,
    FeedbackCreate,
    FeedbackRead,
    JobRead,
    SearchRequest,
    SearchResponse,
    UploadResult,
)

settings = get_settings()
configure_logging(settings.log_level)
logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.data_dir.joinpath("uploads").mkdir(parents=True, exist_ok=True)
    settings.data_dir.joinpath("processed").mkdir(parents=True, exist_ok=True)
    create_schema()
    yield


app = FastAPI(
    title="Evidence-Grounded Visual AI Paper Assistant",
    version="0.2.0",
    lifespan=lifespan,
)


def _citation(item: RetrievedChunk) -> Citation:
    return Citation(
        chunk_id=uuid.UUID(item.chunk_id),
        document_id=uuid.UUID(item.document_id),
        document=item.document,
        document_page_count=item.document_page_count,
        section=item.section,
        page_from=item.page_from,
        page_to=item.page_to,
        quote=" ".join(item.text.split())[:800],
        score=round(item.score, 6),
        markdown_line_from=item.markdown_line_from,
        markdown_line_to=item.markdown_line_to,
        block_type=item.block_type,
    )


@app.get("/health")
def health() -> dict:
    checks: dict[str, str] = {}
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        checks["postgres"] = f"error: {exc}"
    try:
        Redis.from_url(settings.redis_url).ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"error: {exc}"
    try:
        QdrantClient(url=settings.qdrant_url).get_collections()
        checks["qdrant"] = "ok"
    except Exception as exc:
        checks["qdrant"] = f"error: {exc}"
    return {
        "status": "ok"
        if all(value == "ok" for value in checks.values())
        else "degraded",
        **checks,
    }


@app.post("/v1/documents", response_model=list[UploadResult], status_code=202)
def upload_documents(
    files: list[UploadFile] = File(...),
    session: Session = Depends(get_session),
) -> list[UploadResult]:
    if not files:
        raise HTTPException(status_code=400, detail="At least one PDF is required")
    results: list[UploadResult] = []
    upload_dir = settings.data_dir / "uploads"
    for upload in files:
        filename = Path(upload.filename or "paper.pdf").name
        if Path(filename).suffix.lower() != ".pdf":
            raise HTTPException(
                status_code=415, detail=f"Only PDF files are accepted: {filename}"
            )
        temporary = upload_dir / f".{uuid.uuid4()}.upload"
        digest = hashlib.sha256()
        with temporary.open("wb") as destination:
            while block := upload.file.read(1024 * 1024):
                digest.update(block)
                destination.write(block)
        with temporary.open("rb") as source:
            if source.read(5) != b"%PDF-":
                temporary.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=415, detail=f"Invalid PDF file: {filename}"
                )
        sha256 = digest.hexdigest()
        existing = session.scalar(select(Document).where(Document.sha256 == sha256))
        if existing:
            temporary.unlink(missing_ok=True)
            job = session.scalar(
                select(IngestJob)
                .where(IngestJob.document_id == existing.id)
                .order_by(IngestJob.created_at.desc())
                .limit(1)
            )
            results.append(
                UploadResult(
                    document=DocumentRead.model_validate(existing),
                    job=JobRead.model_validate(job) if job else None,
                    duplicate=True,
                )
            )
            continue
        target = upload_dir / f"{sha256[:16]}-{filename}"
        shutil.move(str(temporary), target)
        document = Document(filename=filename, sha256=sha256, source_path=str(target))
        session.add(document)
        session.flush()
        job = IngestJob(document_id=document.id)
        session.add(job)
        session.commit()
        enqueue(job.id)
        logger.info(
            "document_queued",
            document_id=str(document.id),
            job_id=str(job.id),
            filename=filename,
        )
        results.append(
            UploadResult(
                document=DocumentRead.model_validate(document),
                job=JobRead.model_validate(job),
            )
        )
    return results


@app.get("/v1/documents", response_model=list[DocumentRead])
def list_documents(session: Session = Depends(get_session)) -> list[Document]:
    return list(
        session.scalars(select(Document).order_by(Document.created_at.desc())).all()
    )


@app.get("/v1/jobs/{job_id}", response_model=JobRead)
def get_job(job_id: uuid.UUID, session: Session = Depends(get_session)) -> IngestJob:
    job = session.get(IngestJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.post("/v1/search", response_model=SearchResponse)
def search(
    request: SearchRequest, session: Session = Depends(get_session)
) -> SearchResponse:
    engine = SearchEngine(session)
    results, elapsed_ms = engine.search(
        request.query,
        request.document_ids,
        mode=request.mode,
        rerank=request.rerank,
        limit=request.limit,
    )
    logger.info(
        "search_complete",
        mode=request.mode,
        rerank=request.rerank,
        result_count=len(results),
        elapsed_ms=round(elapsed_ms, 2),
    )
    return SearchResponse(
        query=request.query,
        mode=request.mode,
        elapsed_ms=elapsed_ms,
        results=[_citation(item) for item in results],
        retrieval_trace=engine.last_trace,
    )


@app.post("/v1/answer", response_model=AnswerResponse)
def answer(
    request: AnswerRequest, session: Session = Depends(get_session)
) -> AnswerResponse:
    started = time.perf_counter()
    engine = SearchEngine(session)
    results, _ = engine.search(
        request.query,
        request.document_ids,
        mode=request.mode,
        rerank=request.rerank,
        limit=max(request.limit, request.max_citations),
    )
    refused, reason, confidence = should_refuse(
        request.query, results, settings.refusal_threshold
    )
    evidence_check = None
    if refused:
        text = "无法从已收录论文中可靠回答这个问题。"
        citations: list[Citation] = []
    else:
        try:
            generated = generate_answer(
                request.query, results[: request.max_citations], settings
            )
            text = generated.text
            citations = [
                _citation(results[index - 1]) for index in generated.cited_indexes
            ]
            evidence_check = validate_answer_citations(
                text, results[: request.max_citations]
            )
        except RuntimeError as exc:
            refused = True
            reason = f"答案引用校验失败：{exc}"
            text = "无法生成经过证据校验的答案。"
            citations = []
            confidence = 0.0
    trace = {
        **engine.last_trace,
        "confidence": round(confidence, 6),
        "evidence_accepted": bool(evidence_check and evidence_check.accepted),
        "evidence_warnings": evidence_check.warnings if evidence_check else [],
    }
    audit = AnswerAudit(
        question=request.query,
        answer=text,
        refused=refused,
        confidence=confidence,
        retrieval_mode=request.mode,
        trace=trace,
    )
    session.add(audit)
    session.commit()
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "answer_complete",
        refused=refused,
        confidence=round(confidence, 4),
        citation_count=len(citations),
        elapsed_ms=round(elapsed_ms, 2),
    )
    return AnswerResponse(
        question=request.query,
        answer=text,
        citations=citations,
        confidence=confidence,
        refused=refused,
        refusal_reason=reason,
        elapsed_ms=elapsed_ms,
        retrieval_mode=request.mode,
        audit_id=audit.id,
        retrieval_trace=trace,
    )


@app.post("/v1/feedback", response_model=FeedbackRead, status_code=201)
def create_feedback(
    payload: FeedbackCreate, session: Session = Depends(get_session)
) -> FeedbackRead:
    feedback = Feedback(**payload.model_dump())
    session.add(feedback)
    session.commit()
    return FeedbackRead(id=feedback.id)


@app.get("/v1/audits/{audit_id}", response_model=AnswerAuditRead)
def get_answer_audit(
    audit_id: uuid.UUID, session: Session = Depends(get_session)
) -> AnswerAudit:
    audit = session.get(AnswerAudit, audit_id)
    if not audit:
        raise HTTPException(status_code=404, detail="Answer audit not found")
    return audit
