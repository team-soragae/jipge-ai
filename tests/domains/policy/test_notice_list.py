"""공고 목록 조회(LIST_NOTICES) 테스트. REQ-028, D-29, D-31.

고르는 규칙은 DB 없이, 저장 데이터 읽기는 db 마커로 확인한다.
"""

from datetime import UTC, date, datetime

import pytest

from app.domains.policy import service
from app.domains.policy.notice_list import (
    NoticeRow,
    build_notice_list,
    effective_status,
    expected_next_month,
)
from app.domains.policy.schemas import (
    ApplicationStatus,
    ExecutionContext,
    NoticeSearchOperation,
    PolicySearchRequest,
)
from app.schemas.tool_result import ToolResultStatus

TODAY = date(2026, 12, 30)
MAPO, GANGNAM = "11440", "11680"


def row(notice_id: str, district: str | None = "마포구", **overrides) -> NoticeRow:
    fields = {
        "notice_id": notice_id,
        "policy_id": None,
        "provider": "SH",
        "title": f"공고 {notice_id}",
        "district": district,
        "notice_date": date(2026, 12, 1),
        "apply_start": date(2026, 12, 20),
        "apply_end": date(2027, 1, 10),
        "apply_status": "OPEN",
        "url": "https://example.com/n",
    }
    return NoticeRow(**(fields | overrides))


def ids(outcome) -> list[str]:
    return [n.notice_id for n in outcome.notices]


# ---------------------------------------------------------------------------
# 상태 다시 계산
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "stored", "expected"),
    [
        (date(2026, 12, 1), date(2027, 1, 5), "UPCOMING", "OPEN"),  # 저장값이 늦어도 기간으로
        (date(2026, 12, 1), date(2026, 12, 29), "OPEN", "CLOSED"),
        (date(2027, 1, 5), date(2027, 1, 20), "OPEN", "UPCOMING"),
        (date(2026, 12, 30), date(2026, 12, 30), "UPCOMING", "OPEN"),  # 당일 시작·마감
        (None, None, "UPCOMING", "UPCOMING"),  # 기간이 없으면 저장값
        (date(2026, 1, 1), date(2026, 2, 1), "ALWAYS_OPEN", "ALWAYS_OPEN"),
    ],
)
def test_effective_status(start, end, stored, expected) -> None:
    r = row("a", apply_start=start, apply_end=end, apply_status=stored)
    assert effective_status(r, TODAY) == ApplicationStatus(expected)


# ---------------------------------------------------------------------------
# 구별 최대 3건, 마감 임박순, 30일 안 시작 (D-29)
# ---------------------------------------------------------------------------


def test_max_three_per_district_by_deadline() -> None:
    rows = [
        row("late", apply_end=date(2027, 2, 1)),
        row("soon", apply_end=date(2027, 1, 2)),
        row("mid", apply_end=date(2027, 1, 15)),
        row("always", apply_start=None, apply_end=None, apply_status="ALWAYS_OPEN"),
        row("mid2", apply_end=date(2027, 1, 20)),
    ]
    outcome = build_notice_list(rows, ["마포구"], TODAY)
    assert ids(outcome) == ["soon", "mid", "mid2"]  # 마감일 없는 상시 모집은 뒤로 밀려 빠짐
    assert all(not n.is_previous for n in outcome.notices)
    assert outcome.notices[0].sigungu_code == MAPO


def test_youth_policy_notices_come_before_deadline_order() -> None:
    """판정 대상 청년 정책 공고는 마감이 늦어도 먼저 보여 준다 (ai #54 후속)."""
    rows = [
        row("soon", apply_end=date(2027, 1, 2)),
        row("soon2", apply_end=date(2027, 1, 3)),
        row("soon3", apply_end=date(2027, 1, 4)),
        row("youth_late", policy_id="YOUTH_SAFE_HOUSING", apply_end=date(2027, 1, 27)),
        row("youth_mid", policy_id="SH_YOUTH_PURCHASE_RENTAL", apply_end=date(2027, 1, 20)),
    ]
    outcome = build_notice_list(rows, ["마포구"], TODAY)
    assert ids(outcome) == ["youth_mid", "youth_late", "soon"]


def test_citywide_group_shows_up_to_five() -> None:
    rows = [row(f"city{i}", district=None, apply_end=date(2027, 1, 2 + i)) for i in range(7)] + [
        row(f"mapo{i}", apply_end=date(2027, 1, 2 + i)) for i in range(5)
    ]
    outcome = build_notice_list(rows, None, TODAY)
    assert ids(outcome) == ["mapo0", "mapo1", "mapo2", "city0", "city1", "city2", "city3", "city4"]


def test_upcoming_within_30_days_only() -> None:
    rows = [
        row("in30", apply_start=date(2027, 1, 29), apply_end=date(2027, 2, 10)),
        row("after30", apply_start=date(2027, 1, 30), apply_end=date(2027, 2, 10)),
        row("closed", apply_start=date(2026, 11, 1), apply_end=date(2026, 11, 30)),
    ]
    outcome = build_notice_list(rows, ["마포구"], TODAY)
    assert ids(outcome)[:1] == ["in30"]
    assert "after30" not in ids(outcome)
    assert outcome.notices[0].apply_status is ApplicationStatus.UPCOMING


def test_districts_keep_request_order_without_citywide() -> None:
    """구를 주면 그 구 공고만 보여 준다. 서울 전체 공고가 그 구 공고처럼 보이지 않게 한다."""
    rows = [
        row("mapo"),
        row("gangnam", district="강남구"),
        row("city", district=None, provider="SEOUL"),
    ]
    outcome = build_notice_list(rows, ["강남구", "마포구"], TODAY)
    assert ids(outcome) == ["gangnam", "mapo"]


def test_district_without_notice_is_not_filled_with_citywide() -> None:
    """구 공고가 0건이면 서울 전체 공고로 채우지 않는다. 다른 구를 찾아도 같은 공고가 반복됐다."""
    rows = [row(f"city{i}", district=None, apply_end=date(2027, 1, 2 + i)) for i in range(3)]
    outcome = build_notice_list(rows, ["강서구"], TODAY)
    assert ids(outcome) == []
    assert outcome.empty_for == ["강서구"]


# ---------------------------------------------------------------------------
# 없으면 최근 공고와 다음 모집 예상 달 (D-31)
# ---------------------------------------------------------------------------


def test_previous_notice_when_no_active() -> None:
    rows = [
        row("old", notice_date=date(2025, 3, 2), apply_end=date(2025, 3, 20)),
        row("older", notice_date=date(2024, 5, 1), apply_end=date(2024, 5, 20)),
    ]
    outcome = build_notice_list(rows, ["마포구"], TODAY)
    assert ids(outcome) == ["old"]
    notice = outcome.notices[0]
    assert notice.is_previous
    assert notice.apply_status is ApplicationStatus.CLOSED
    assert notice.expected_next_month == "2027-03"  # 2026-03은 이미 지나 다음 해
    assert outcome.previous_for == ["마포구"]


@pytest.mark.parametrize(
    ("notice_date", "expected"),
    [
        (date(2026, 3, 2), "2027-03"),
        (date(2025, 12, 5), "2026-12"),  # 기준일과 같은 달은 아직 지나지 않은 것으로 본다
        (date(2023, 6, 1), "2027-06"),  # 오래된 공고도 기준일 이후로
    ],
)
def test_expected_next_month(notice_date, expected) -> None:
    assert expected_next_month(notice_date, TODAY) == expected


def test_district_without_any_notice_is_reported_empty() -> None:
    outcome = build_notice_list([row("mapo")], ["마포구", "강남구"], TODAY)
    assert ids(outcome) == ["mapo"]
    assert outcome.empty_for == ["강남구"]


def test_no_districts_shows_active_districts_only_without_fallback() -> None:
    rows = [
        row("gangnam", district="강남구"),
        row("mapo-old", notice_date=date(2025, 1, 1), apply_end=date(2025, 1, 20)),
        row("mapo", apply_end=date(2027, 1, 3)),
        row("jongno-old", district="종로구", apply_end=date(2025, 1, 20)),
        row("city-old", district=None, notice_date=date(2026, 4, 1), apply_end=date(2026, 5, 1)),
    ]
    outcome = build_notice_list(rows, None, TODAY)
    # 구 코드순(마포 11440 < 강남 11680), 종로는 모집 중 공고가 없어 빠짐, 서울 전체는 최근 공고
    assert ids(outcome) == ["mapo", "gangnam", "city-old"]
    assert outcome.previous_for == [None]


# ---------------------------------------------------------------------------
# service: 코드 변환, 경고, ToolResult 모양
# ---------------------------------------------------------------------------


def request(codes: list[str]) -> PolicySearchRequest:
    return PolicySearchRequest(
        operation=NoticeSearchOperation.LIST_NOTICES,
        district_codes=codes,
        execution_context=ExecutionContext(evaluation_date=TODAY),
    )


@pytest.fixture
def fake_rows(monkeypatch):
    calls: list = []
    rows: list[NoticeRow] = []

    async def fake_fetch(session, districts):
        calls.append(districts)
        return rows

    monkeypatch.setattr(service, "fetch_notice_rows", fake_fetch)
    return rows, calls


@pytest.mark.anyio
async def test_codes_deduplicated_and_converted(fake_rows) -> None:
    rows, calls = fake_rows
    rows.append(row("mapo", collected_at=datetime(2026, 12, 30, 1, tzinfo=UTC)))
    result = await service.list_notices(request([MAPO, GANGNAM, MAPO]), session=None)
    assert calls == [["마포구", "강남구"]]
    assert result.status is ToolResultStatus.OK
    assert result.data.passages == []
    assert result.data_version == "notices:2026-12-30"
    assert result.rule_version is None
    assert [s.source_id for s in result.basis.sources] == ["mapo"]
    # 강남은 공고가 없어 안내
    assert [w.code for w in result.warnings] == [service.NO_ACTIVE_NOTICE_CODE]


@pytest.mark.anyio
async def test_empty_codes_mean_all_seoul(fake_rows) -> None:
    _, calls = fake_rows
    result = await service.list_notices(request([]), session=None)
    assert calls == [None]
    assert result.status is ToolResultStatus.NO_RESULT
    assert result.data_version is None
    assert [w.code for w in result.warnings] == [service.NO_ACTIVE_NOTICE_CODE]


@pytest.mark.anyio
async def test_previous_notice_warning(fake_rows) -> None:
    rows, _ = fake_rows
    rows.append(row("old", apply_end=date(2026, 3, 1)))
    result = await service.list_notices(request([MAPO]), session=None)
    assert result.status is ToolResultStatus.OK
    assert [w.code for w in result.warnings] == [service.PREVIOUS_NOTICE_CODE]
    assert result.data.notices[0].expected_next_month is not None


@pytest.mark.anyio
async def test_non_seoul_code_is_rejected(fake_rows) -> None:
    _, calls = fake_rows
    with pytest.raises(service.InvalidDistrictCodeError) as e:
        await service.list_notices(request([MAPO, "26110"]), session=None)
    assert e.value.code == "POLICY_INVALID_DISTRICT_CODE"
    assert e.value.detail == {"district_codes": ["26110"]}
    assert calls == []


# ---------------------------------------------------------------------------
# DB: 구를 주면 그 구 공고만, 주지 않으면 서울 전체 공고까지 읽는다
# ---------------------------------------------------------------------------

TEST_IDS = ["test_list_mapo", "test_list_gangnam", "test_list_city", "GUIDE_test_list"]


@pytest.fixture
async def list_fixture():
    from sqlalchemy import delete

    from app.db.session import dispose_engine, get_sessionmaker
    from app.domains.policy.models import PolicyNotice

    async def wipe() -> None:
        async with get_sessionmaker()() as s, s.begin():
            await s.execute(delete(PolicyNotice).where(PolicyNotice.notice_id.in_(TEST_IDS)))

    await wipe()
    async with get_sessionmaker()() as s, s.begin():
        for notice_id, district in zip(TEST_IDS, ["마포구", "강남구", None, None], strict=True):
            s.add(
                PolicyNotice(
                    notice_id=notice_id,
                    provider="SH",
                    title=notice_id,
                    district=district,
                    notice_date=date(2026, 12, 1),
                    notice_year=2026,
                    apply_start=date(2026, 12, 20),
                    apply_end=date(2027, 1, 10),
                    apply_status="OPEN",
                    url="https://example.com/n",
                )
            )
    yield
    await wipe()
    await dispose_engine()


@pytest.mark.db
@pytest.mark.anyio
async def test_db_fetch_reads_only_requested_districts(list_fixture) -> None:
    from app.db.session import get_sessionmaker
    from app.domains.policy.notice_list import fetch_notice_rows

    async with get_sessionmaker()() as s:
        rows = await fetch_notice_rows(s, ["마포구"])
        everything = await fetch_notice_rows(s, None)

    got = {r.notice_id for r in rows} & set(TEST_IDS)
    assert got == {"test_list_mapo"}
    # 서울주거포털 안내(GUIDE_) 행은 공고 목록에 나오지 않는다 (ai #52)
    assert {r.notice_id for r in everything} & set(TEST_IDS) == set(TEST_IDS[:3])
    assert all(r.collected_at is not None for r in rows)
