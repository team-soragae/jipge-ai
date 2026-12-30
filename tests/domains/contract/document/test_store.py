"""등기부 문서 임시 저장소 테스트. Valkey는 메모리 저장소로 바꾼다(conftest)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from ulid import ULID

from app.domains.contract.config import ContractSettings
from app.domains.contract.document import crypto, store


@pytest.mark.anyio
async def test_create_and_load(valkey, upload_input):
    document_id = store.new_document_id()
    expires_at = await store.create(valkey, document_id, "1", upload_input)

    document = await store.load(valkey, document_id, "1")

    assert document_id.startswith("doc_")
    assert document["status"] == store.STATUS_EXTRACTING
    assert document["expiresAt"] == expires_at
    assert document["input"] == upload_input


@pytest.mark.anyio
async def test_other_member_gets_not_found(valkey, upload_input):
    """다른 회원의 문서는 있다는 것도 알려 주지 않는다."""
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)

    with pytest.raises(store.DocumentNotFoundError):
        await store.load(valkey, document_id, "2")


@pytest.mark.anyio
async def test_missing_recent_document_is_not_found(valkey):
    with pytest.raises(store.DocumentNotFoundError):
        await store.load(valkey, store.new_document_id(), "1")


@pytest.mark.anyio
async def test_missing_old_document_is_expired(valkey):
    """키가 없고 만든 지 1시간이 지났으면 410."""
    old = ULID.from_datetime(datetime.now(UTC) - timedelta(hours=1, minutes=1))

    with pytest.raises(store.DocumentExpiredError):
        await store.load(valkey, f"doc_{old}", "1")


@pytest.mark.parametrize("document_id", ["doc_not-a-ulid", "res_01MAEHC1JRJA5NGT4HMQA1NACX", ""])
@pytest.mark.anyio
async def test_malformed_id_is_not_found(valkey, document_id):
    with pytest.raises(store.DocumentNotFoundError):
        await store.load(valkey, document_id, "1")


@pytest.mark.anyio
async def test_save_does_not_recreate_deleted_key(valkey, upload_input):
    """취소·만료로 지워진 뒤 늦게 끝난 추출이 문서를 다시 만들지 않는다."""
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)
    document = await store.load(valkey, document_id, "1")
    valkey.data.clear()  # 만료된 것처럼 지운다

    assert await store.save(valkey, document) is False
    assert valkey.data == {}


@pytest.mark.anyio
async def test_close_removes_input_and_fields(valkey, upload_input):
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)
    document = await store.load(valkey, document_id, "1")
    document["fields"] = [{"key": "address", "value": "합성 주소", "source": "OCR"}]
    await store.save(valkey, document)

    await store.close(valkey, document, store.STATUS_CANCELLED)

    raw = json.loads(crypto.decrypt(next(iter(valkey.data.values()))))
    assert raw["status"] == store.STATUS_CANCELLED
    assert raw["input"] == {} and raw["fields"] == []
    assert "합성 주소" not in json.dumps(raw, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 암호화 (설계서 11.1절)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_value_in_valkey_is_encrypted(valkey, upload_input):
    """Valkey(와 AOF)에 들어가는 값은 암호문이다. 주소가 그대로 보이지 않는다."""
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)

    raw = next(iter(valkey.data.values()))
    assert "월드컵로" not in raw
    assert "documentId" not in raw
    assert (await store.load(valkey, document_id, "1"))["input"] == upload_input


@pytest.mark.parametrize("key", [None, "", "not-a-fernet-key"])
@pytest.mark.anyio
async def test_missing_or_invalid_key_stores_nothing(valkey, upload_input, monkeypatch, key):
    """키가 없거나 틀리면 평문으로 저장하지 않고 503."""
    settings = ContractSettings(_env_file=None, document_key=SecretStr(key) if key else None)
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)

    with pytest.raises(crypto.DocumentKeyMissingError):
        await store.create(valkey, store.new_document_id(), "1", upload_input)
    assert valkey.data == {}


@pytest.mark.anyio
async def test_changed_key_is_treated_as_expired(valkey, upload_input, monkeypatch):
    """키가 바뀌어 복호화할 수 없으면 만료처럼 410. 다시 올리면 된다."""
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)
    new_settings = ContractSettings(
        _env_file=None, document_key=SecretStr(Fernet.generate_key().decode())
    )
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: new_settings)

    with pytest.raises(store.DocumentExpiredError):
        await store.load(valkey, document_id, "1")


def test_prod_requires_key(monkeypatch):
    """운영에서 키가 없으면 앱 시작을 막는다."""
    settings = ContractSettings(_env_file=None, document_key=None)
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)
    monkeypatch.setattr(crypto, "get_settings", lambda: SimpleNamespace(app_env="prod"))

    with pytest.raises(RuntimeError):
        crypto.require_key_in_prod()


def test_local_does_not_require_key(monkeypatch):
    settings = ContractSettings(_env_file=None, document_key=None)
    monkeypatch.setattr(crypto, "get_contract_settings", lambda: settings)
    monkeypatch.setattr(crypto, "get_settings", lambda: SimpleNamespace(app_env="local"))

    crypto.require_key_in_prod()  # 예외 없음


@pytest.mark.anyio
async def test_update_keeps_change_made_in_between(valkey, upload_input):
    """읽고 저장하는 사이 다른 요청이 고치면, 다시 읽고 그 위에 고친다."""
    document_id = store.new_document_id()
    await store.create(valkey, document_id, "1", upload_input)
    other = json.loads(crypto.decrypt(next(iter(valkey.data.values()))))
    other["warnings"] = ["먼저 저장됨"]
    seen: list[list[str]] = []

    def change(document):
        if not seen:  # 처음 한 번만 다른 요청이 끼어든다
            (key,) = valkey.data
            valkey.data[key] = crypto.encrypt(json.dumps(other))
        seen.append(document["warnings"])
        document["status"] = store.STATUS_REVIEW

    await store.update(valkey, document_id, "1", change)

    saved = await store.load(valkey, document_id, "1")
    assert seen == [[], ["먼저 저장됨"]]
    assert (saved["status"], saved["warnings"]) == (store.STATUS_REVIEW, ["먼저 저장됨"])
