"""Restricted client creation and admin sessions."""

import fcntl
import hashlib
import hmac
import os
import re
import secrets
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from uuid import uuid4

import yaml
from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ValidationError

from income_book_automation.client_profile_generator import SourceClient, build_profile
from income_book_automation.config import ClientConfigError, load_client_profile
from income_book_automation.models import ClientProfile
from income_book_automation.web.admin_accounts import (
    LOGIN_PATTERN,
    minimum_password_length,
    password_digest,
)

COOKIE = "income_book_admin"
ADMIN_PATH = "/admin/clients"
SESSION_SECONDS = 8 * 60 * 60


class Account(BaseModel):
    salt: str
    digest: str


class AdminSettings(BaseModel):
    key: str
    accounts: dict[str, Account]


def _settings() -> AdminSettings:
    config = os.environ.get("INCOME_BOOK_ADMIN_FILE")
    if not config:
        raise HTTPException(404)
    try:
        settings = AdminSettings.model_validate_json(Path(config).read_bytes())
        if (
            len(bytes.fromhex(settings.key)) != 32
            or len(settings.accounts) != 2
            or not all(
                LOGIN_PATTERN.fullmatch(username)
                and len(bytes.fromhex(account.salt)) == 16
                and len(bytes.fromhex(account.digest)) == 64
                for username, account in settings.accounts.items()
            )
        ):
            raise ValueError("Invalid admin account settings")
    except (OSError, ValidationError, ValueError) as error:
        raise HTTPException(503, "Налаштування входу недоступні.") from error
    return settings


def _signature(settings: AdminSettings, payload: str) -> str:
    return hmac.digest(
        bytes.fromhex(settings.key), payload.encode(), hashlib.sha256
    ).hex()


def _session(request: Request, settings: AdminSettings) -> tuple[str, str] | None:
    token = request.cookies.get(COOKIE, "")
    try:
        payload, signature = token.rsplit(":", 1)
        username, expires, nonce = payload.split(":")
        if (
            hmac.compare_digest(
                _signature(settings, payload).encode(), signature.encode()
            )
            and int(expires) > time.time()
            and (not username or username in settings.accounts)
        ):
            return username, nonce
    except ValueError:
        pass
    return None


def _set_session(
    response: Response, settings: AdminSettings, username: str, nonce: str
) -> None:
    duration = SESSION_SECONDS if username else 900
    payload = f"{username}:{int(time.time()) + duration}:{nonce}"
    response.set_cookie(
        COOKIE,
        f"{payload}:{_signature(settings, payload)}",
        max_age=duration,
        path="/admin",
        httponly=True,
        secure=os.environ.get("INCOME_BOOK_ADMIN_LOCAL_HTTP") != "1",
        samesite="strict",
    )


def _require_session(
    request: Request, settings: AdminSettings, csrf: str, *, login: bool = False
) -> str:
    session = _session(request, settings)
    if not session or bool(session[0]) == login:
        raise HTTPException(403, "Відкрийте сторінку входу й спробуйте ще раз.")
    if not hmac.compare_digest(session[1].encode(), csrf.encode()):
        raise HTTPException(403, "Оновіть сторінку й спробуйте ще раз.")
    return session[1]


class ClientInputError(ValueError):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


NAME_PUNCTUATION = str.maketrans("’ʼ‘‐‑–—", "'''----")
TAX_ID_WEIGHTS = (-1, 5, 7, 9, 4, 6, 10, 5, 7)


def _name_parts(name: str) -> list[str]:
    parts = unicodedata.normalize("NFC", name).translate(NAME_PUNCTUATION).split()
    if parts and parts[0].casefold() == "фоп":
        parts.pop(0)
    return parts


def _name_key(name: str) -> str:
    return " ".join(_name_parts(name)).casefold()


def _validated_name(raw_name: str) -> str:
    parts = _name_parts(raw_name)
    name = " ".join(parts)
    if len(parts) < 2:
        raise ClientInputError("Вкажіть прізвище та ім’я. По батькові — за наявності.")
    if len(name) > 160:
        raise ClientInputError("ПІБ має містити не більше 160 символів.")
    for part in parts:
        if not all(segment.isalpha() for segment in re.split("[-']", part)):
            raise ClientInputError(
                "У ПІБ дозволені літери, пробіли, апострофи та дефіси між літерами."
            )
        scripts = {unicodedata.name(letter, "").split(" ", 1)[0] for letter in part}
        if {"LATIN", "CYRILLIC"} <= scripts:
            raise ClientInputError(
                "Перевірте ПІБ: в одному слові змішані латинські й кириличні літери."
            )
    return name


def _validated_tax_id(raw_tax_id: str) -> str:
    tax_id = raw_tax_id.strip()
    if not re.fullmatch(r"[0-9]{10}", tax_id):
        raise ClientInputError("РНОКПП має складатися з 10 цифр.")
    if tax_id == "0000000000":
        raise ClientInputError("РНОКПП не може складатися лише з нулів.")
    weighted_sum = sum(
        int(digit) * weight
        for digit, weight in zip(tax_id[:-1], TAX_ID_WEIGHTS, strict=True)
    )
    if weighted_sum % 11 % 10 != int(tax_id[-1]):
        raise ClientInputError(
            "Контрольна цифра РНОКПП не збігається. Звірте номер із документом."
        )
    return tax_id


def _profiles(directory: Path) -> list[tuple[Path, ClientProfile]]:
    return [
        (path, load_client_profile(path))
        for pattern in ("*.yaml", "*.yml")
        for path in directory.glob(pattern)
    ]


def _select_profile(
    profiles: list[tuple[Path, ClientProfile]], client_id: str
) -> tuple[Path, ClientProfile]:
    matches = [
        (path, profile) for path, profile in profiles if profile.client_id == client_id
    ]
    if not matches:
        raise ClientInputError("Цього ФОПа вже немає у списку.", 404)
    if len(matches) != 1:
        raise ClientInputError("Кілька профілів мають однаковий ідентифікатор.", 409)
    return matches[0]


def _archive_profile(directory: Path, client_id: str) -> str:
    with (directory / ".client-admin.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path, profile = _select_profile(_profiles(directory), client_id)
        archive = directory / ".archived"
        archive.mkdir(mode=0o700, exist_ok=True)
        path.rename(archive / f"{uuid4().hex}_{path.name}")
    return profile.legal_name


def _save_profile(directory: Path, name: str, tax_id: str) -> str:
    name = _validated_name(name)
    tax_id = _validated_tax_id(tax_id)

    profile = build_profile(SourceClient(1, name, tax_id))
    with (directory / ".client-admin.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = [profile for _, profile in _profiles(directory)]
        name_key = _name_key(name)
        for client in existing:
            if client.tax_id.strip() == tax_id:
                if _name_key(client.legal_name) == name_key:
                    raise ClientInputError(
                        f"ФОП «{client.legal_name}» уже є у списку.", 409
                    )
                raise ClientInputError(
                    f"Цей РНОКПП уже записано для «{client.legal_name}». Звірте ПІБ і номер.",
                    409,
                )
        for client in existing:
            if _name_key(client.legal_name) == name_key:
                raise ClientInputError(
                    f"«{client.legal_name}» уже є з іншим РНОКПП. Звірте дані.", 409
                )
            if client.client_id == profile["client_id"]:
                raise ClientInputError(
                    "Профіль конфліктує з наявним записом. Зверніться до адміністратора.",
                    409,
                )

        for _, archived in _profiles(directory / ".archived"):
            if archived.tax_id.strip() == tax_id:
                raise ClientInputError(
                    f"«{archived.legal_name}» з цим РНОКПП уже є в архіві. "
                    "Зверніться до адміністратора, щоб відновити профіль.",
                    409,
                )

        target = directory / f"{profile['client_id']}.yaml"
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, delete=False
        ) as staged:
            temporary = Path(staged.name)
            try:
                yaml.safe_dump(profile, staged, allow_unicode=True, sort_keys=False)
                staged.flush()
                try:
                    os.link(temporary, target)
                except FileExistsError as error:
                    raise ClientInputError(
                        "Файл профілю вже існує. Зверніться до адміністратора.", 409
                    ) from error
            finally:
                temporary.unlink()
    return name


def build_admin_router(
    templates: Jinja2Templates, client_directory: Callable[[], Path]
) -> APIRouter:
    router = APIRouter(prefix="/admin")

    def render(
        request: Request, csrf: str, *, status: int = 200, **context: object
    ) -> Response:
        if context.get("authenticated"):
            query = str(context.get("query", ""))
            confirmation_id = context.pop("confirmation_id", None)
            try:
                profiles = _profiles(client_directory())
                names = _name_key(query).split()
                context["clients"] = sorted(
                    (
                        profile
                        for _, profile in profiles
                        if all(name in _name_key(profile.legal_name) for name in names)
                    ),
                    key=lambda profile: _name_key(profile.legal_name),
                )
                if isinstance(confirmation_id, str):
                    context["confirm_client"] = _select_profile(
                        profiles, confirmation_id
                    )[1]
            except ClientInputError as error:
                status = error.status
                context["error"] = str(error)
            except (OSError, ClientConfigError):
                status = 503
                context["error"] = "Не вдалося прочитати список ФОПів."
        return templates.TemplateResponse(
            request=request,
            name="client_admin.html",
            context={"csrf": csrf, "page_title": "Керування клієнтами", **context},
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/login", response_class=HTMLResponse)
    def login_page(request: Request) -> Response:
        settings = _settings()
        session = _session(request, settings)
        if session and session[0]:
            return RedirectResponse(ADMIN_PATH, status_code=303)
        nonce = secrets.token_urlsafe(24)
        response = render(request, nonce)
        _set_session(response, settings, "", nonce)
        return response

    @router.post("/login")
    def login(
        request: Request,
        username: Annotated[str, Form(max_length=48)],
        password: Annotated[str, Form()],
        csrf: Annotated[str, Form(max_length=64)],
    ) -> Response:
        settings = _settings()
        nonce = _require_session(request, settings, csrf, login=True)
        if not minimum_password_length() <= len(password) <= 256:
            return render(
                request, nonce, status=401, error="Невірний логін або пароль."
            )
        account = settings.accounts.get(username)
        candidate = account or next(iter(settings.accounts.values()))
        digest = password_digest(password, bytes.fromhex(candidate.salt))
        if (
            not hmac.compare_digest(digest, bytes.fromhex(candidate.digest))
            or not account
        ):
            return render(
                request, nonce, status=401, error="Невірний логін або пароль."
            )
        response = RedirectResponse(ADMIN_PATH, status_code=303)
        _set_session(response, settings, username, secrets.token_urlsafe(24))
        return response

    @router.get("/clients", response_class=HTMLResponse)
    def clients(
        request: Request,
        q: Annotated[str, Query(max_length=160)] = "",
        remove: Annotated[str | None, Query(max_length=256)] = None,
    ) -> Response:
        session = _session(request, _settings())
        if not session or not session[0]:
            return RedirectResponse("/admin/login", status_code=303)
        return render(
            request, session[1], authenticated=True, query=q, confirmation_id=remove
        )

    @router.post("/clients")
    def add_client(
        request: Request,
        csrf: Annotated[str, Form(max_length=64)],
        full_name: Annotated[str, Form(max_length=200)] = "",
        tax_id: Annotated[str, Form(max_length=32)] = "",
    ) -> Response:
        nonce = _require_session(request, _settings(), csrf)
        try:
            name = _save_profile(client_directory(), full_name, tax_id)
        except ClientInputError as error:
            return render(
                request,
                nonce,
                status=error.status,
                authenticated=True,
                error=str(error),
                full_name=full_name,
                tax_id=tax_id,
            )
        except (OSError, ClientConfigError):
            return render(
                request,
                nonce,
                status=503,
                authenticated=True,
                error="Не вдалося зберегти профіль. Зверніться до адміністратора.",
                full_name=full_name,
                tax_id=tax_id,
            )
        return render(request, nonce, status=201, authenticated=True, created=name)

    @router.post("/clients/delete")
    def delete_client(
        request: Request,
        client_id: Annotated[str, Form(max_length=256)],
        csrf: Annotated[str, Form(max_length=64)],
    ) -> Response:
        nonce = _require_session(request, _settings(), csrf)
        try:
            name = _archive_profile(client_directory(), client_id)
        except ClientInputError as error:
            return render(
                request,
                nonce,
                status=error.status,
                authenticated=True,
                error=str(error),
            )
        except (OSError, ClientConfigError):
            return render(
                request,
                nonce,
                status=503,
                authenticated=True,
                error="Не вдалося видалити профіль. Зверніться до адміністратора.",
            )
        return render(request, nonce, authenticated=True, removed=name)

    @router.post("/logout")
    def logout(request: Request, csrf: Annotated[str, Form(max_length=64)]) -> Response:
        _require_session(request, _settings(), csrf)
        response = RedirectResponse("/", status_code=303)
        response.delete_cookie(COOKIE, path="/admin")
        return response

    return router
