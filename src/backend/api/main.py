"""Thin FastAPI app: webhooks, dashboard/demo API, and static SPA."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dashboard import (
    DashboardNotFoundError,
    build_employee_inbox,
    build_monitoring,
    build_overview,
    build_user_inbox,
    get_event,
    list_employees,
    list_events,
    list_handovers,
    list_leads,
    list_users,
    reset_user_flags,
)
from backend.api.dashboard_schemas import (
    ContactOut,
    CreateDemoUserIn,
    EmployeeInboxOut,
    EmployeeOut,
    EventOut,
    LeadOut,
    MonitoringOut,
    OverviewOut,
    PublicConfigOut,
    SimulateEventIn,
    UserInboxOut,
    UserOut,
)
from backend.api.ingestion import ingest_normalized_event
from backend.api.schemas import (
    InstagramWebhookPayload,
    WebhookIngestResponse,
    WebsiteWebhookPayload,
    normalize_phone,
)
from backend.config import Settings, load_settings
from backend.db.enums import ContactType, EventType, LeadSource
from backend.db.models import User, UserContact
from backend.db.session import create_db_engine, create_session_factory
from backend.kafka.producer import AIOKafkaEventProducer, EventProducer
from backend.kafka.topics import ensure_topics
from backend.profile_resolver import (
    InstagramProfile,
    InstagramProfileResolver,
    SimulatedInstagramProfileResolver,
    synthesize_instagram_profile,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


async def _verify_signature_if_enabled(
    *,
    enabled: bool,
    secret: SecretStr | None,
    request: Request,
    signature_header: str | None,
) -> None:
    if not enabled:
        return
    if secret is None or not signature_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing webhook signature or secret",
        )
    raw_body = await request.body()
    expected = hmac.new(
        secret.get_secret_value().encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    if not hmac.compare_digest(expected, provided):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature",
        )


def create_app(
    *,
    settings: Settings | None = None,
    producer_override: EventProducer | None = None,
) -> FastAPI:
    """Build the FastAPI application with lifespan-managed DB, Kafka, and static UI."""
    app_settings = settings or load_settings()
    engine = create_db_engine(app_settings.database_url)
    session_factory = create_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        kafka_producer: AIOKafkaEventProducer | None = None
        app.state.settings = app_settings
        app.state.session_factory = session_factory
        app.state.profile_resolver = SimulatedInstagramProfileResolver()
        if producer_override is None:
            await ensure_topics(app_settings.kafka_bootstrap_servers)
            kafka_producer = AIOKafkaEventProducer(app_settings.kafka_bootstrap_servers)
            await kafka_producer.start()
            app.state.producer = kafka_producer
        else:
            app.state.producer = producer_override
        try:
            yield
        finally:
            if kafka_producer is not None:
                await kafka_producer.stop()
            await engine.dispose()

    app = FastAPI(title="Agentic Lead Automation API", version="0.2.0", lifespan=lifespan)

    async def get_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    def get_producer(request: Request) -> EventProducer:
        producer: EventProducer = request.app.state.producer
        return producer

    def get_profile_resolver(request: Request) -> InstagramProfileResolver:
        resolver: InstagramProfileResolver = request.app.state.profile_resolver
        return resolver

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/mock/instagram/profiles/{account_id}/{sender_id}",
        response_model=InstagramProfile,
    )
    async def mock_instagram_profile(account_id: str, sender_id: str) -> InstagramProfile:
        """Simulated upstream Instagram profile API returning username and email."""
        return synthesize_instagram_profile(account_id, sender_id)

    @app.post("/webhooks/instagram", response_model=WebhookIngestResponse)
    async def ingest_instagram(
        request: Request,
        payload: InstagramWebhookPayload,
        x_hub_signature_256: str | None = Header(default=None),
        session: AsyncSession = Depends(get_session),  # noqa: B008
        producer: EventProducer = Depends(get_producer),  # noqa: B008
        profile_resolver: InstagramProfileResolver = Depends(get_profile_resolver),  # noqa: B008
    ) -> WebhookIngestResponse:
        await _verify_signature_if_enabled(
            enabled=app_settings.verify_webhook_signatures,
            secret=app_settings.ig_app_secret,
            request=request,
            signature_header=x_hub_signature_256,
        )
        return await ingest_normalized_event(
            session=session,
            producer=producer,
            normalized=payload.to_normalized(),
            publish_max_attempts=app_settings.max_retries,
            profile_resolver=profile_resolver,
        )

    @app.post("/webhooks/web", response_model=WebhookIngestResponse)
    async def ingest_website(
        request: Request,
        payload: WebsiteWebhookPayload,
        x_webhook_signature: str | None = Header(default=None),
        session: AsyncSession = Depends(get_session),  # noqa: B008
        producer: EventProducer = Depends(get_producer),  # noqa: B008
    ) -> WebhookIngestResponse:
        await _verify_signature_if_enabled(
            enabled=app_settings.verify_webhook_signatures,
            secret=app_settings.web_webhook_secret,
            request=request,
            signature_header=x_webhook_signature,
        )
        return await ingest_normalized_event(
            session=session,
            producer=producer,
            normalized=payload.to_normalized(),
            publish_max_attempts=app_settings.max_retries,
        )

    # ------------------------------------------------------------------ dashboard API

    @app.get("/api/config", response_model=PublicConfigOut)
    async def api_config() -> PublicConfigOut:
        return PublicConfigOut(
            email_provider="emailjs",
            llm_provider=app_settings.llm_provider.value,
            langsmith_tracing=app_settings.langsmith_tracing,
            rate_limit_max_messages_per_day=app_settings.rate_limit_max_messages_per_day,
            dedup_window_days=app_settings.dedup_window_days,
            max_retries=app_settings.max_retries,
        )

    @app.get("/api/handovers", response_model=list[EventOut])
    async def api_handovers(
        limit: int = 100,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> list[EventOut]:
        return await list_handovers(session, limit=max(1, min(limit, 500)))

    @app.get("/api/overview", response_model=OverviewOut)
    async def api_overview(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> OverviewOut:
        return await build_overview(session)

    @app.get("/api/monitoring", response_model=MonitoringOut)
    async def api_monitoring(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> MonitoringOut:
        return await build_monitoring(
            session,
            langsmith_enabled=app_settings.langsmith_tracing,
        )

    @app.get("/api/users", response_model=list[UserOut])
    async def api_users(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> list[UserOut]:
        return await list_users(session)

    @app.get("/api/employees", response_model=list[EmployeeOut])
    async def api_employees(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> list[EmployeeOut]:
        return await list_employees(session)

    @app.get("/api/events", response_model=list[EventOut])
    async def api_events(
        limit: int = 200,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> list[EventOut]:
        return await list_events(session, limit=max(1, min(limit, 500)))

    @app.get("/api/events/{event_id}", response_model=EventOut)
    async def api_event_detail(
        event_id: uuid.UUID,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> EventOut:
        try:
            return await get_event(session, event_id)
        except DashboardNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.get("/api/leads", response_model=list[LeadOut])
    async def api_leads(
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> list[LeadOut]:
        return await list_leads(session)

    @app.get("/api/users/{user_id}/inbox", response_model=UserInboxOut)
    async def api_user_inbox(
        user_id: uuid.UUID,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> UserInboxOut:
        try:
            return await build_user_inbox(session, user_id)
        except DashboardNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.post("/api/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
    async def api_create_user(
        payload: CreateDemoUserIn,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> UserOut:
        clean_email = str(payload.email).strip().lower()
        existing_email = (
            await session.execute(
                select(UserContact).where(
                    UserContact.contact_type == ContactType.EMAIL,
                    UserContact.value == clean_email,
                )
            )
        ).scalar_one_or_none()
        if existing_email is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A contact with this email already exists",
            )

        user = User(full_name=payload.full_name.strip())
        session.add(user)
        await session.flush()

        contacts: list[UserContact] = [
            UserContact(
                user_id=user.id,
                contact_type=ContactType.EMAIL,
                value=clean_email,
            )
        ]
        if payload.phone and payload.phone.strip():
            raw_phone = payload.phone.strip()
            if raw_phone.isdigit() and len(raw_phone) == 10:
                raw_phone = f"+91{raw_phone}"
            try:
                clean_phone = normalize_phone(raw_phone)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=str(exc),
                ) from exc
            contacts.append(
                UserContact(
                    user_id=user.id,
                    contact_type=ContactType.PHONE,
                    value=clean_phone,
                )
            )
        ig_handle = (
            payload.instagram_id.strip().lstrip("@").lower()
            if payload.instagram_id and payload.instagram_id.strip()
            else f"{clean_email.split('@')[0]}.demo"
        )
        contacts.append(
            UserContact(
                user_id=user.id,
                contact_type=ContactType.INSTAGRAM_ID,
                source_account_id="prewise_demo",
                value=ig_handle,
            )
        )
        session.add_all(contacts)
        await session.commit()
        await session.refresh(user)
        return UserOut(
            id=user.id,
            full_name=user.full_name,
            is_blacklisted=user.is_blacklisted,
            is_opted_out=user.is_opted_out,
            contacts=[ContactOut(contact_type=c.contact_type, value=c.value) for c in contacts],
        )

    @app.post("/api/users/{user_id}/reset-flags", response_model=UserOut)
    async def api_reset_user_flags(
        user_id: uuid.UUID,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> UserOut:
        try:
            return await reset_user_flags(session, user_id)
        except DashboardNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.get("/api/employees/{employee_id}/inbox", response_model=EmployeeInboxOut)
    async def api_employee_inbox(
        employee_id: uuid.UUID,
        session: AsyncSession = Depends(get_session),  # noqa: B008
    ) -> EmployeeInboxOut:
        try:
            return await build_employee_inbox(session, employee_id)
        except DashboardNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.post("/api/simulate", response_model=WebhookIngestResponse)
    async def api_simulate(
        payload: SimulateEventIn,
        session: AsyncSession = Depends(get_session),  # noqa: B008
        producer: EventProducer = Depends(get_producer),  # noqa: B008
    ) -> WebhookIngestResponse:
        user = await session.get(User, payload.user_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        contact_rows = (
            (
                await session.execute(
                    select(UserContact).where(UserContact.user_id == payload.user_id)
                )
            )
            .scalars()
            .all()
        )
        by_type: dict[ContactType, str] = {}
        for contact in contact_rows:
            by_type.setdefault(contact.contact_type, contact.value)

        now = datetime.now(UTC)
        skip_email_delivery = payload.override_email is None
        delivery_override_email = (
            str(payload.override_email).strip().lower()
            if payload.override_email is not None
            else None
        )
        user_email = by_type.get(ContactType.EMAIL)
        raw_user_phone = by_type.get(ContactType.PHONE)
        user_phone: str | None = None
        if raw_user_phone:
            candidate = (
                f"+91{raw_user_phone}"
                if raw_user_phone.isdigit() and len(raw_user_phone) == 10
                else raw_user_phone
            )
            try:
                user_phone = normalize_phone(candidate)
            except ValueError:
                user_phone = None
        normalized_payload: InstagramWebhookPayload | WebsiteWebhookPayload
        if payload.source is LeadSource.WEBSITE:
            if user_email is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="User has no email contact for website simulation",
                )
            normalized_payload = WebsiteWebhookPayload(
                submission_id=f"sim-{uuid.uuid4().hex[:16]}",
                full_name=user.full_name or "Website Visitor",
                email=user_email,
                company=payload.company,
                role=payload.role,
                requirement=payload.text,
                phone=user_phone,
                submitted_at=now,
                skip_email_delivery=skip_email_delivery,
                delivery_override_email=delivery_override_email,
            )
            normalized = normalized_payload.to_normalized()
        elif payload.source is LeadSource.INSTAGRAM:
            ig_id = by_type.get(ContactType.INSTAGRAM_ID)
            if ig_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="User has no Instagram contact for DM/comment simulation",
                )
            ig_event_type = payload.event_type or EventType.DM
            if ig_event_type not in (EventType.DM, EventType.COMMENT):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Instagram simulation supports dm or comment event_type",
                )
            extra_ig: dict[str, object] = {}
            if ig_event_type is EventType.COMMENT:
                extra_ig["media_id"] = "demo-post-001"
            normalized_payload = InstagramWebhookPayload(
                event_id=f"sim-{uuid.uuid4().hex[:16]}",
                event_type=ig_event_type,
                account_id="prewise_demo",
                sender_id=ig_id,
                sender_name=user.full_name,
                email=user_email,
                phone=user_phone,
                text=payload.text,
                timestamp=now,
                skip_email_delivery=skip_email_delivery,
                delivery_override_email=delivery_override_email,
                **extra_ig,
            )
            normalized = normalized_payload.to_normalized()
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Simulator supports instagram and website sources",
            )
        return await ingest_normalized_event(
            session=session,
            producer=producer,
            normalized=normalized,
            publish_max_attempts=app_settings.max_retries,
        )

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
