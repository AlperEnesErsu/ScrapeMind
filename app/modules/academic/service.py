"""Academic identity service layer.

Two areas:
  * Identifiers — historical/alternate academic identities (NOT the
    login email). Multi-allowed, optionally verified.
  * Keywords  — research interest tags (global lookup + user junction).
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError

from app.core.models.user import User
from app.extensions import db
from app.modules.academic.models import IdentifierType, Keyword, UserIdentifier, UserKeyword

EMAIL_VERIFY_SALT = "scrapemind-email-verify"
EMAIL_VERIFY_MAX_AGE = 24 * 3600  # 24h

ORCID_HELD_UNVERIFIED = (
    "This ORCID is registered on another account but not verified. "
    "Connect with ORCID to claim it."
)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=EMAIL_VERIFY_SALT)


# --------------------------------------------------------------------------
# Identifier types
# --------------------------------------------------------------------------


def get_identifier_type(code: str) -> IdentifierType:
    t = IdentifierType.query.filter_by(code=code).first()
    if t is None:
        raise RuntimeError(f"identifier_types seed missing: '{code}' — run scripts/seed.py")
    return t


def get_email_type() -> IdentifierType:
    return get_identifier_type("email")


# --------------------------------------------------------------------------
# Identifiers (any kind — email, ORCID, Scopus, …)
# --------------------------------------------------------------------------


def list_user_identifiers(user: User, *, type_code: str | None = None) -> list[UserIdentifier]:
    q = UserIdentifier.query.filter_by(user_id=user.id)
    if type_code is not None:
        q = q.join(IdentifierType).filter(IdentifierType.code == type_code)
    return q.order_by(UserIdentifier.created_at).all()


def add_identifier(
    user: User, type_code: str, value: str, *, verified: bool = False
) -> tuple[UserIdentifier | None, str | None]:
    """Add an academic identifier. Refuses if it duplicates User.email or
    is already owned (by anyone). Returns (identifier, error_msgid)."""
    value = value.strip()
    if not value:
        return None, "Value cannot be empty."

    t = get_identifier_type(type_code)

    if type_code == "email":
        value = value.lower()
        # Block the auth email — it belongs to the User row, not here.
        if value == (user.email or "").lower():
            return None, "This email is already your login email — no need to add it here."

    # Regex (if any)
    if t.validation_regex:
        if not re.match(t.validation_regex, value):
            return None, "Value does not match the expected format."

    # Already owned (by anyone) for this type → reject
    held = UserIdentifier.query.filter_by(identifier_type_id=t.id, value=value).first()
    if held:
        if type_code == "orcid" and not held.is_verified and held.user_id != user.id:
            from app.modules.academic.orcid_oauth import orcid_configured

            if orcid_configured():
                # Proving the iD through ORCID removes the unverified claim.
                return None, ORCID_HELD_UNVERIFIED
        return None, "This identifier is already registered."

    # Also catch the "value matches some other user's User.email" case for the email type
    if type_code == "email" and User.query.filter(User.email == value, User.id != user.id).first():
        return None, "This identifier is already registered."

    ident = UserIdentifier(
        user_id=user.id,
        identifier_type_id=t.id,
        value=value,
        is_verified=verified,
        verified_at=datetime.now(UTC) if verified else None,
    )
    db.session.add(ident)
    db.session.commit()
    return ident, None


# --------------------------------------------------------------------------
# ORCID ownership (verified through ORCID OAuth)
# --------------------------------------------------------------------------

ORCID_VERIFIED_ELSEWHERE = "This ORCID is already verified on another account."


@dataclass
class OrcidVerifyResult:
    identifier: UserIdentifier | None = None
    error: str | None = None
    evicted_user_ids: list[int] = field(default_factory=list)
    already_verified: bool = False


def verified_orcid(user: User) -> UserIdentifier | None:
    """The user's ORCID only if they proved it. The single answer to "is
    this researcher who they say they are": anything that ranks or compares
    researchers must go through this, never through an unverified row."""
    return (
        UserIdentifier.query.filter_by(user_id=user.id, is_verified=True, deleted_at=None)
        .join(IdentifierType)
        .filter(IdentifierType.code == "orcid")
        .order_by(UserIdentifier.verified_at.desc())
        .first()
    )


def _notify_evicted(user_id: int, orcid: str) -> None:
    from flask_babel import force_locale
    from flask_babel import gettext as _

    from app.core.i18n.utils import recipient_locale
    from app.core.models.notification import add_notification

    evicted = db.session.get(User, user_id)
    with force_locale(recipient_locale(evicted)):
        title = _("Your ORCID was removed")
        message = _(
            "%(orcid)s was verified by its owner on another account and removed from yours.",
            orcid=orcid,
        )
    add_notification(user_id, title, message)


def verify_orcid(user: User, orcid: str) -> OrcidVerifyResult:
    """Record that `user` proved `orcid` (the iD came from ORCID's token
    response, never from the browser).

    A verified claim elsewhere wins and is left alone; an unverified claim
    elsewhere is removed and its holder told. Audit entries are the caller's
    job -- it knows the request and the method."""
    orcid = (orcid or "").strip()
    t = get_identifier_type("orcid")
    if t.validation_regex and not re.match(t.validation_regex, orcid):
        return OrcidVerifyResult(error="Value does not match the expected format.")

    rows = UserIdentifier.query.filter_by(identifier_type_id=t.id, value=orcid).all()
    mine = next((r for r in rows if r.user_id == user.id), None)
    others = [r for r in rows if r.user_id != user.id]

    # A deleted account can never give the iD back, so its claim -- verified
    # or not -- must not lock out the real owner.
    if any(r.is_verified and not r.user.is_deleted for r in others):
        return OrcidVerifyResult(error=ORCID_VERIFIED_ELSEWHERE)
    if mine is not None and mine.is_verified:
        return OrcidVerifyResult(identifier=mine, already_verified=True)

    evicted = [r.user_id for r in others]
    for r in others:
        db.session.delete(r)
    if others:
        db.session.flush()

    now = datetime.now(UTC)
    if mine is None:
        mine = UserIdentifier(user_id=user.id, identifier_type_id=t.id, value=orcid)
        db.session.add(mine)
    mine.is_verified = True
    mine.verified_at = now
    mine.deleted_at = None  # verified_orcid() must see what was just verified
    try:
        db.session.commit()
    except IntegrityError:
        # Another account verified (or re-added) the same iD between our read
        # and this write; the unique constraint settled it. A refusal, not a
        # 500 -- and nobody was evicted, since the deletes rolled back too.
        db.session.rollback()
        return OrcidVerifyResult(error=ORCID_VERIFIED_ELSEWHERE)

    for uid in evicted:
        _notify_evicted(uid, orcid)
    return OrcidVerifyResult(identifier=mine, evicted_user_ids=evicted)


def make_email_verify_token(ident: UserIdentifier) -> str:
    return _serializer().dumps({"iid": ident.id, "v": ident.value})


def verify_email_token(token: str) -> UserIdentifier | None:
    try:
        data = _serializer().loads(token, max_age=EMAIL_VERIFY_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    ident = db.session.get(UserIdentifier, data.get("iid"))
    if ident is None or ident.is_deleted:
        return None
    if ident.value != data.get("v"):
        return None
    if not ident.is_verified:
        ident.is_verified = True
        ident.verified_at = datetime.now(UTC)
        db.session.commit()
    return ident


def delete_identifier(user: User, ident_id: int) -> tuple[bool, str | None]:
    ident = db.session.get(UserIdentifier, ident_id)
    if ident is None or ident.user_id != user.id or ident.is_deleted:
        return False, "Identifier not found."
    db.session.delete(ident)
    db.session.commit()
    return True, None


# --------------------------------------------------------------------------
# Keywords
# --------------------------------------------------------------------------


def _normalise_keyword(raw: str) -> str:
    return " ".join(raw.lower().split())[:64].strip()


def list_user_keywords(user: User) -> list[Keyword]:
    rows = UserKeyword.query.filter_by(user_id=user.id).join(Keyword).order_by(Keyword.value).all()
    return [r.keyword for r in rows]


def add_user_keywords_bulk(user: User, raw_input: str) -> tuple[list[Keyword], list[str]]:
    """Virgül veya noktalı virgülle ayrılmış birden fazla anahtar kelimeyi ekler.

    Returns:
        added   — başarıyla eklenen Keyword nesneleri
        skipped — zaten ekli veya çok kısa olduğu için atlanan ham değerler
    """
    import re as _re

    # `;` veya `,` ile böl, boşlukları temizle, boşları at
    terms = [t.strip() for t in _re.split(r"[;,]+", raw_input) if t.strip()]

    added: list[Keyword] = []
    skipped: list[str] = []

    for term in terms:
        kw, err = add_user_keyword(user, term)
        if kw:
            added.append(kw)
        else:
            skipped.append(term)

    return added, skipped


def add_user_keyword(user: User, raw_value: str) -> tuple[Keyword | None, str | None]:
    value = _normalise_keyword(raw_value)
    if not value or len(value) < 2:
        return None, "Keyword too short."

    keyword = Keyword.query.filter_by(value=value).first()
    if keyword is None:
        keyword = Keyword(value=value)
        db.session.add(keyword)
        db.session.flush()

    if UserKeyword.query.filter_by(user_id=user.id, keyword_id=keyword.id).first():
        return None, "You already follow this keyword."

    db.session.add(UserKeyword(user_id=user.id, keyword_id=keyword.id))
    db.session.commit()
    return keyword, None


def remove_user_keyword(user: User, keyword_id: int) -> tuple[bool, str | None]:
    link = UserKeyword.query.filter_by(user_id=user.id, keyword_id=keyword_id).first()
    if link is None:
        return False, "Keyword not found."
    db.session.delete(link)
    db.session.commit()
    return True, None
