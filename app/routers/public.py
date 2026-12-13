"""Öffentliche Endpunkte für die Homepage (kein Login erforderlich).

Die Meisterschafts-Daten werden nur ausgeliefert, wenn das Jahr in
``jahr_freigabe`` freigegeben wurde.
"""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, raiseload

from app.core.config import get_config
from app.core.database import get_homepage_db
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.models.adressen import Adressen
from app.models.anlaesse import Anlaesse
from app.models.anlass_anmeldung import AnlassAnmeldung
from app.models.bericht import Bericht
from app.models.besucher import BesucherZaehler
from app.models.clubmeister import Clubmeister
from app.models.jahr_freigabe import JahrFreigabe
from app.models.kegelmeister import Kegelmeister
from app.models.kontakt import Kontakt
from app.models.news import News
from app.schemas.anlass_anmeldung import AnmeldungPublicCreate
from app.schemas.bericht import BerichtPublic
from app.schemas.kontakt import KontaktPublicCreate
from app.schemas.news import NewsPublic
from app.schemas.public import AgendaPublic, CaptchaPublic, JahrFreigabePublic, MeisterPublic, TurnstilePublic
from app.schemas.ret_data import RetData
from app.utils.captcha import create_captcha
from app.utils.mail import send_mail
from app.utils.turnstile import get_turnstile_site_key, verify_turnstile

logger = get_logger(__name__)

router = APIRouter(prefix="/public", tags=["Public"])


@router.get("/turnstile", response_model=RetData[TurnstilePublic])
async def get_turnstile() -> RetData[TurnstilePublic]:
    return RetData(data=TurnstilePublic(site_key=get_turnstile_site_key()), message="Spam-Schutz")


@router.get("/news", response_model=RetData[list[NewsPublic]])
async def get_news(
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
    limit: int = Query(default=20, ge=1, le=100),
) -> RetData[list[NewsPublic]]:
    rows = (
        (
            await db.execute(
                select(News)
                .options(load_only(News.id, News.titel, News.text, News.bild, News.datum), raiseload("*"))
                .where(News.publiziert.is_(True))
                .order_by(News.datum.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[NewsPublic.model_validate(r) for r in rows], message="News")


@router.get("/berichte", response_model=RetData[list[BerichtPublic]])
async def get_berichte(
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
    limit: int = Query(default=20, ge=1, le=100),
) -> RetData[list[BerichtPublic]]:
    rows = (
        (
            await db.execute(
                select(Bericht)
                .options(
                    load_only(Bericht.id, Bericht.titel, Bericht.text, Bericht.datei, Bericht.datum), raiseload("*")
                )
                .where(Bericht.publiziert.is_(True))
                .order_by(Bericht.datum.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[BerichtPublic.model_validate(r) for r in rows], message="Berichte")


@router.get("/agenda", response_model=RetData[list[AgendaPublic]])
async def get_agenda(db: Annotated[AsyncSession, Depends(get_homepage_db)]) -> RetData[list[AgendaPublic]]:
    today = datetime.now(UTC).date()
    rows = (
        (
            await db.execute(
                select(Anlaesse)
                .options(
                    load_only(
                        Anlaesse.id,
                        Anlaesse.datum,
                        Anlaesse.name,
                        Anlaesse.beschreibung,
                        Anlaesse.istkegeln,
                        Anlaesse.istmotorrad,
                        Anlaesse.zeit_von,
                        Anlaesse.zeit_bis,
                        Anlaesse.ort,
                    ),
                    raiseload("*"),
                )
                .where(
                    and_(
                        Anlaesse.datum >= today,
                        Anlaesse.status == 1,
                        Anlaesse.nachkegeln.is_(False),
                    )
                )
                .order_by(Anlaesse.datum.asc())
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[AgendaPublic.model_validate(r) for r in rows], message="Agenda")


@router.get("/captcha", response_model=RetData[CaptchaPublic])
@limiter.limit("30/minute")
async def get_captcha(request: Request) -> RetData[CaptchaPublic]:
    frage, token = create_captcha()
    return RetData(data=CaptchaPublic(frage=frage, token=token), message="Captcha")


@router.post("/anmeldung", response_model=RetData[None], status_code=201)
@limiter.limit("5/minute")
async def create_anmeldung(
    request: Request,
    body: AnmeldungPublicCreate,
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
) -> RetData[None]:
    # Honeypot ausgefüllt → Bot; stillschweigend "Erfolg" melden
    if body.website:
        logger.warning("Anmeldung honeypot triggered from %s", request.client.host if request.client else "?")
        return RetData(data=None, message="Anmeldung erhalten")

    await verify_turnstile(body.turnstile_token, action="anmeldung")

    anlass = await db.get(
        Anlaesse,
        body.anlassid,
        options=(
            load_only(
                Anlaesse.id,
                Anlaesse.status,
                Anlaesse.datum,
                Anlaesse.istkegeln,
                Anlaesse.istmotorrad,
                Anlaesse.name,
            ),
            raiseload("*"),
        ),
    )
    today = datetime.now(UTC).date()
    if anlass is None or anlass.status != 1 or anlass.datum < today:
        raise HTTPException(status_code=404, detail="Anlass nicht gefunden oder bereits vorbei.")
    if anlass.istkegeln:
        raise HTTPException(status_code=400, detail="Für Kegel-Anlässe ist keine Anmeldung nötig.")
    if anlass.istmotorrad:
        raise HTTPException(status_code=400, detail="Für Motorrad-Anlässe ist keine Anmeldung nötig.")

    existing = await db.scalar(
        select(AnlassAnmeldung.id).where(
            and_(
                AnlassAnmeldung.anlassid == body.anlassid,
                AnlassAnmeldung.email == str(body.email).lower(),
            )
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Für diese E-Mail-Adresse existiert bereits eine Anmeldung.")

    # Adresse automatisch verknüpfen (Name, Vorname, E-Mail)
    adresse_id = await db.scalar(
        select(Adressen.id).where(
            and_(
                func.lower(Adressen.name) == body.name.strip().lower(),
                func.lower(Adressen.vorname) == body.vorname.strip().lower(),
                func.lower(Adressen.email) == str(body.email).lower(),
            )
        )
    )

    now = datetime.now(UTC)
    db.add(
        AnlassAnmeldung(
            anlassid=body.anlassid,
            adresseid=adresse_id,
            name=body.name.strip(),
            vorname=body.vorname.strip(),
            email=str(body.email).lower(),
            bemerkung=body.bemerkung,
            status=1,
            createdAt=now,
            updatedAt=now,
        )
    )
    await db.flush()

    # Mail senden an default Signatur
    cfg = get_config()
    signature = cfg.raw.get("defaultEmail", "JanineFranken")
    smtp_cfg = (cfg.raw or {}).get(signature)

    message = f"<p>{body.vorname} {body.name} hat sich für den Anlass {anlass.name} am {anlass.datum.strftime('%d.%m.%Y')} angemeldet.</p>"
    if adresse_id is None:
        message += "<p>Auf der Datenbank konnte keine passende Adresse mit diesem Namen, Vornamen und dieser E-Mail-Adresse gefunden werden.</p>"
    if smtp_cfg is None:
        raise RuntimeError(f'SMTP configuration for signature "{signature}" is missing.')
    await send_mail(
        subject="Neue Anmeldung",
        to=smtp_cfg.get("smtp_user"),
        sender_signature=signature,
        html=message,
    )
    return RetData(data=None, message="Anmeldung erhalten")


@router.get("/besucher", response_model=RetData[int])
async def get_besucher(db: Annotated[AsyncSession, Depends(get_homepage_db)]) -> RetData[int]:
    count = await db.scalar(select(BesucherZaehler.zaehler).where(BesucherZaehler.id == 1))
    return RetData(data=count or 0, message="Besucher")


@router.post("/besucher", response_model=RetData[int])
@limiter.limit("20/minute")
async def count_besucher(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
) -> RetData[int]:
    """Zählt einen neuen Besucher (atomarer Increment) und liefert den Stand."""
    count = await db.scalar(
        update(BesucherZaehler)
        .where(BesucherZaehler.id == 1)
        .values(zaehler=BesucherZaehler.zaehler + 1, updatedAt=datetime.now(UTC))
        .returning(BesucherZaehler.zaehler)
    )
    if count is None:
        db.add(BesucherZaehler(id=1, zaehler=1, updatedAt=datetime.now(UTC)))
        count = 1
    return RetData(data=count, message="Besucher gezählt")


@router.post("/kontakt", response_model=RetData[None], status_code=201)
@limiter.limit("5/minute")
async def create_kontakt(
    request: Request,
    body: KontaktPublicCreate,
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
) -> RetData[None]:
    # Honeypot ausgefüllt → Bot; stillschweigend "Erfolg" melden
    if body.website:
        logger.warning("Kontakt honeypot triggered from %s", request.client.host if request.client else "?")
        return RetData(data=None, message="Nachricht erhalten")

    await verify_turnstile(body.turnstile_token, action="kontakt")

    now = datetime.now(UTC)
    db.add(
        Kontakt(
            name=body.name.strip(),
            vorname=body.vorname.strip(),
            email=str(body.email).lower(),
            betreff=body.betreff.strip(),
            nachricht=body.nachricht.strip(),
            createdAt=now,
            updatedAt=now,
        )
    )
    await db.flush()

    # Mail senden an default Signatur
    cfg = get_config()
    signature = cfg.raw.get("defaultEmail", "JanineFranken")
    smtp_cfg = (cfg.raw or {}).get(signature)

    message = (
        "<p>Neue Kontaktanfrage über die Homepage:</p>"
        '<table cellpadding="4" style="border-collapse:collapse">'
        f"<tr><td><b>Vorname</b></td><td>{html.escape(body.vorname.strip())}</td></tr>"
        f"<tr><td><b>Name</b></td><td>{html.escape(body.name.strip())}</td></tr>"
        f'<tr><td><b>E-Mail</b></td><td><a href="mailto:{html.escape(str(body.email))}">'
        f"{html.escape(str(body.email))}</a></td></tr>"
        f"<tr><td><b>Betreff</b></td><td>{html.escape(body.betreff.strip())}</td></tr>"
        "</table>"
        f"<p><b>Nachricht:</b><br>{html.escape(body.nachricht.strip()).replace(chr(10), '<br>')}</p>"
    )
    text = (
        "Neue Kontaktanfrage über die Homepage:\n\n"
        f"Vorname: {body.vorname.strip()}\n"
        f"Name: {body.name.strip()}\n"
        f"E-Mail: {body.email}\n"
        f"Betreff: {body.betreff.strip()}\n\n"
        f"Nachricht:\n{body.nachricht.strip()}"
    )
    if smtp_cfg is None:
        raise RuntimeError(f'SMTP configuration for signature "{signature}" is missing.')
    await send_mail(
        subject=f"Kontaktanfrage: {body.betreff.strip()}",
        to=smtp_cfg.get("email_from"),
        cc=str(body.email).lower(),
        sender_signature=signature,
        text=text,
        html=message,
    )
    return RetData(data=None, message="Nachricht erhalten")


@router.get("/jahre", response_model=RetData[list[JahrFreigabePublic]])
async def get_jahre(db: Annotated[AsyncSession, Depends(get_homepage_db)]) -> RetData[list[JahrFreigabePublic]]:
    rows = (
        (
            await db.execute(
                select(JahrFreigabe)
                .options(load_only(JahrFreigabe.jahr, JahrFreigabe.clubmeister, JahrFreigabe.kegelmeister))
                .where(or_(JahrFreigabe.clubmeister.is_(True), JahrFreigabe.kegelmeister.is_(True)))
                .order_by(JahrFreigabe.jahr.desc())
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[JahrFreigabePublic.model_validate(r) for r in rows], message="Freigegebene Jahre")


async def _check_freigabe(db: AsyncSession, jahr: str, art: str) -> None:
    freigabe = await db.scalar(
        select(JahrFreigabe)
        .options(load_only(JahrFreigabe.jahr, JahrFreigabe.clubmeister, JahrFreigabe.kegelmeister))
        .where(JahrFreigabe.jahr == jahr)
    )
    if freigabe is None or not getattr(freigabe, art):
        raise HTTPException(status_code=404, detail="Dieses Jahr ist nicht freigegeben.")


def _to_public(row: Clubmeister | Kegelmeister) -> MeisterPublic:
    """Nachname aus Datenschutzgründen auf den ersten Buchstaben kürzen."""
    return MeisterPublic(
        rang=row.rang,
        vorname=row.vorname,
        nachname=f"{row.nachname[0]}." if row.nachname else None,
        punkte=row.punkte,
        anlaesse=row.anlaesse,
    )


@router.get("/clubmeister", response_model=RetData[list[MeisterPublic]])
async def get_clubmeister(
    jahr: str, db: Annotated[AsyncSession, Depends(get_homepage_db)]
) -> RetData[list[MeisterPublic]]:
    await _check_freigabe(db, jahr, "clubmeister")
    rows = (
        (
            await db.execute(
                select(Clubmeister)
                .options(
                    load_only(
                        Clubmeister.rang,
                        Clubmeister.vorname,
                        Clubmeister.nachname,
                        Clubmeister.punkte,
                        Clubmeister.anlaesse,
                    ),
                    raiseload("*"),
                )
                .where(and_(Clubmeister.jahr == jahr, Clubmeister.status.is_(True)))
                .order_by(Clubmeister.rang.asc())
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[_to_public(r) for r in rows], message="Clubmeisterschaft")


@router.get("/kegelmeister", response_model=RetData[list[MeisterPublic]])
async def get_kegelmeister(
    jahr: str, db: Annotated[AsyncSession, Depends(get_homepage_db)]
) -> RetData[list[MeisterPublic]]:
    await _check_freigabe(db, jahr, "kegelmeister")
    rows = (
        (
            await db.execute(
                select(Kegelmeister)
                .options(
                    load_only(
                        Kegelmeister.rang,
                        Kegelmeister.vorname,
                        Kegelmeister.nachname,
                        Kegelmeister.punkte,
                        Kegelmeister.anlaesse,
                    ),
                    raiseload("*"),
                )
                .where(and_(Kegelmeister.jahr == jahr, Kegelmeister.status.is_(True)))
                .order_by(Kegelmeister.rang.asc())
            )
        )
        .scalars()
        .all()
    )
    return RetData(data=[_to_public(r) for r in rows], message="Kegelmeisterschaft")
