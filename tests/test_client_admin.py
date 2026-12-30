import json
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch, mark, raises

import income_book_automation.web.app as web_app
from income_book_automation.web.admin_accounts import password_digest
from income_book_automation.web.client_admin import ClientInputError, _save_profile


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match
    return match[1]


def test_admin_login_and_client_creation(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    password = secrets.token_urlsafe(24)
    salt = secrets.token_bytes(16)
    credentials = tmp_path / "admin.json"
    account = {"salt": salt.hex(), "digest": password_digest(password, salt).hex()}
    credentials.write_text(
        json.dumps(
            {
                "key": secrets.token_hex(32),
                "accounts": dict.fromkeys(("owner", "mama"), account),
            }
        ),
        encoding="utf-8",
    )
    directory = tmp_path / "clients"
    directory.mkdir()
    monkeypatch.setenv("INCOME_BOOK_ADMIN_FILE", str(credentials))
    monkeypatch.setattr(web_app, "CLIENT_CONFIG_DIRECTORY", directory)
    data = {"full_name": "Тестова Анна Олександрівна", "tax_id": "0000000017"}

    with TestClient(web_app.app, base_url="https://testserver") as client:
        assert client.get("/admin/clients", follow_redirects=False).status_code == 303
        assert (
            client.post("/admin/clients", data={**data, "csrf": "forged"}).status_code
            == 403
        )
        login = client.get("/admin/login")
        form = {"username": "mama", "password": password, "csrf": _csrf(login.text)}
        assert (
            client.post(
                "/admin/login", data={**form, "username": "employee"}
            ).status_code
            == 401
        )
        panel = client.post("/admin/login", data=form)
        csrf = _csrf(panel.text)
        assert (
            client.post("/admin/clients", data={**data, "csrf": "forged"}).status_code
            == 403
        )
        created = client.post("/admin/clients", data={**data, "csrf": csrf})
        assert created.status_code == 201
        assert data["full_name"] in client.get("/").text

        assert (
            client.post(
                "/admin/logout", data={"csrf": csrf}, follow_redirects=False
            ).status_code
            == 303
        )
        assert (
            client.post("/admin/clients", data={**data, "csrf": csrf}).status_code
            == 403
        )
        form["csrf"] = _csrf(client.get("/admin/login").text)
        panel = client.post("/admin/login", data={**form, "username": "owner"})
        csrf = _csrf(panel.text)
        exact_duplicate = client.post("/admin/clients", data={**data, "csrf": csrf})
        assert exact_duplicate.status_code == 409
        assert "уже є у списку" in exact_duplicate.text
        duplicate = client.post(
            "/admin/clients", data={**data, "csrf": csrf, "full_name": "Інша Анна"}
        )
        assert duplicate.status_code == 409
        assert data["full_name"] in duplicate.text
        same_name = client.post(
            "/admin/clients",
            data={
                **data,
                "csrf": csrf,
                "full_name": "фоп  ТЕСТОВА Анна Олександрівна",
                "tax_id": "0000000023",
            },
        )
        assert same_name.status_code == 409
        assert "іншим РНОКПП" in same_name.text
        (profile_path,) = directory.glob("*.yaml")
        delete_data = {"client_id": profile_path.stem, "csrf": csrf}
        assert (
            data["full_name"]
            in client.get("/admin/clients", params={"q": "тестова"}).text
        )
        assert (
            data["full_name"]
            not in client.get("/admin/clients", params={"q": "інша"}).text
        )
        confirmation = client.get(
            "/admin/clients", params={"remove": profile_path.stem}
        )
        assert "Підтвердити видалення" in confirmation.text
        assert profile_path.exists()
        assert (
            client.post(
                "/admin/clients/delete", data={**delete_data, "csrf": "forged"}
            ).status_code
            == 403
        )
        assert profile_path.exists()

        original_profile = profile_path.read_bytes()
        removed = client.post("/admin/clients/delete", data=delete_data)
        assert removed.status_code == 200
        assert "переміщено до архіву" in removed.text
        assert not profile_path.exists()
        (archived_path,) = (directory / ".archived").glob("*.yaml")
        assert archived_path.read_bytes() == original_profile
        assert data["full_name"] not in client.get("/").text
        archived = client.post("/admin/clients", data={**data, "csrf": csrf})
        assert archived.status_code == 409
        assert "уже є в архіві" in archived.text
        assert client.post("/admin/clients/delete", data=delete_data).status_code == 404
        client.post("/admin/logout", data={"csrf": csrf})
        assert client.post("/admin/clients/delete", data=delete_data).status_code == 403


@mark.parametrize(
    ("name", "tax_id", "error"),
    [
        ("", "0000000017", "прізвище та ім’я"),
        ("ФОП Тестова", "0000000017", "прізвище та ім’я"),
        ("Тестова Анна1", "0000000017", "дозволені літери"),
        ("Тестова -Анна", "0000000017", "дозволені літери"),
        ("Тестова Aнна", "0000000017", "змішані"),
        ("Тестова Анна", "", "10 цифр"),
        ("Тестова Анна", "000000001", "10 цифр"),
        ("Тестова Анна", "00000000I7", "10 цифр"),
        ("Тестова Анна", "0000000000", "лише з нулів"),
        ("Тестова Анна", "0000000018", "Контрольна цифра"),
    ],
)
def test_invalid_client_is_not_written(
    tmp_path: Path, name: str, tax_id: str, error: str
) -> None:
    with raises(ClientInputError, match=error):
        _save_profile(tmp_path, name, tax_id)
    assert not list(tmp_path.iterdir())


def test_concurrent_addition_rejects_normalized_duplicate(tmp_path: Path) -> None:
    def save(name: str) -> int:
        try:
            _save_profile(tmp_path, name, "0000000017")
        except ClientInputError as error:
            return error.status
        return 201

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(save, ("ФОП Лук’яненко‑Тестова Анна", "ЛУК'ЯНЕНКО-ТЕСТОВА  АННА"))
        )

    assert sorted(results) == [201, 409]
    assert len(list(tmp_path.glob("*.yaml"))) == 1
