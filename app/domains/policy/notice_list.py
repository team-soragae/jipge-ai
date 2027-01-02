"""공고 목록 조회(LIST_NOTICES). (담당: 용현)

REQ-028, D-29, D-31, 명세 docs/tools/policy_search_notices.md 5절.

- 구를 중복 제거하고, 구마다 모집 중이거나 30일 안에 시작하는 공고를
  최대 3건(서울 전체 묶음은 5건) 고른다. 판정 대상 청년 정책 공고(policy_id 있음)를
  먼저, 그다음 마감 임박순이다.
- 그런 공고가 없는 구는 가장 최근 공고 1건과
  다음 모집 예상 달(공고일의 다음 해 같은 달)을 보여 준다.
- 서울 전체 공고(district가 NULL)는 구를 주지 않았을 때만 마지막에 한 묶음으로 넣는다.
  구를 주면 그 구 공고만 보여 준다. 서울 전체 공고가 그 구 공고처럼 보이고,
  다른 구를 찾아도 같은 공고가 반복되었다(2027-01-02 소민 요청).

DB는 fetch_notice_rows만 읽고, 고르는 규칙(build_notice_list)은 DB 없이 테스트한다.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.policy.districts import DISTRICT_CODES_BY_NAME
from app.domains.policy.models import GUIDE_NOTICE_PREFIX, PolicyNotice
from app.domains.policy.schemas import ApplicationStatus, Notice

# D-29
MAX_PER_DISTRICT = 3
# 서울 전체 공고(district NULL) 묶음. SH·LH 공고가 대부분 여기에 모여 구별보다 많이 보여 준다
MAX_SEOUL_WIDE = 5
UPCOMING_WINDOW_DAYS = 30


@dataclass(frozen=True)
class NoticeRow:
    """policy_notices 한 줄에서 목록에 쓰는 값."""

    notice_id: str
    policy_id: str | None
    provider: str
    title: str
    district: str | None
    notice_date: date
    apply_start: date | None
    apply_end: date | None
    apply_status: str
    url: str
    collected_at: datetime | None = None


@dataclass
class NoticeListOutcome:
    notices: list[Notice]
    # 최근 공고로 대신 보여 준 묶음(구 이름, 서울 전체는 None)
    previous_for: list[str | None] = field(default_factory=list)
    # 공고가 하나도 없는 묶음
    empty_for: list[str | None] = field(default_factory=list)


async def fetch_notice_rows(
    session: AsyncSession, districts: Sequence[str] | None
) -> list[NoticeRow]:
    """구 이름 목록의 공고만 읽는다. districts가 None이면 서울 전체 공고까지 전부 읽는다.

    서울주거포털 안내 페이지(GUIDE_) 행은 공고가 아니라서 뺀다.
    """
    stmt = select(PolicyNotice).where(~PolicyNotice.notice_id.startswith(GUIDE_NOTICE_PREFIX))
    if districts is not None:
        stmt = stmt.where(PolicyNotice.district.in_(list(districts)))
    result = await session.scalars(stmt)
    return [
        NoticeRow(
            notice_id=n.notice_id,
            policy_id=n.policy_id,
            provider=n.provider,
            title=n.title,
            district=n.district,
            notice_date=n.notice_date,
            apply_start=n.apply_start,
            apply_end=n.apply_end,
            apply_status=n.apply_status,
            url=n.url,
            collected_at=n.collected_at,
        )
        for n in result
    ]


def effective_status(row: NoticeRow, today: date) -> ApplicationStatus:
    """저장된 상태 대신 기준일과 접수 기간으로 상태를 다시 계산한다.

    수집 배치가 하루 한 번이라 저장된 상태가 늦을 수 있다. 상시 모집과
    기간이 없는 공고는 저장된 상태를 그대로 쓴다.
    """
    stored = ApplicationStatus(row.apply_status)
    if stored is ApplicationStatus.ALWAYS_OPEN:
        return stored
    if row.apply_end is not None and today > row.apply_end:
        return ApplicationStatus.CLOSED
    if row.apply_start is not None and today < row.apply_start:
        return ApplicationStatus.UPCOMING
    if row.apply_start is not None or row.apply_end is not None:
        return ApplicationStatus.OPEN
    return stored


def _is_active(row: NoticeRow, status: ApplicationStatus, today: date) -> bool:
    """모집 중이거나 30일 안에 시작하는 공고인지 (D-29)."""
    if status in (ApplicationStatus.OPEN, ApplicationStatus.ALWAYS_OPEN):
        return True
    if status is ApplicationStatus.UPCOMING and row.apply_start is not None:
        return row.apply_start <= today + timedelta(days=UPCOMING_WINDOW_DAYS)
    return False


def _deadline_key(row: NoticeRow) -> tuple:
    """판정 대상 청년 정책 공고(policy_id 있음) 먼저, 그다음 마감 임박순.

    마감일이 없는 공고(상시 모집 등)는 뒤로, 같으면 시작일·ID순.
    """
    return (
        row.policy_id is None,
        row.apply_end is None,
        row.apply_end or date.max,
        row.apply_start or date.max,
        row.notice_id,
    )


def expected_next_month(notice_date: date, today: date) -> str:
    """다음 모집 예상 달. 공고일의 같은 달을 해마다 더해 기준일 달 이후가 되는 첫 달 (D-31)."""
    year = notice_date.year + 1
    while (year, notice_date.month) < (today.year, today.month):
        year += 1
    return f"{year:04d}-{notice_date.month:02d}"


def _to_notice(row: NoticeRow, status: ApplicationStatus, *, previous: bool, today: date) -> Notice:
    return Notice(
        notice_id=row.notice_id,
        policy_id=row.policy_id,
        provider=row.provider,
        title=row.title,
        district=row.district,
        sigungu_code=DISTRICT_CODES_BY_NAME.get(row.district) if row.district else None,
        notice_date=row.notice_date,
        apply_start=row.apply_start,
        apply_end=row.apply_end,
        apply_status=status,
        is_previous=previous,
        expected_next_month=expected_next_month(row.notice_date, today) if previous else None,
        url=row.url,
    )


def build_notice_list(
    rows: Sequence[NoticeRow], districts: Sequence[str] | None, today: date
) -> NoticeListOutcome:
    """구별 공고 묶음을 만든다. 순서: 요청한 구 순서.

    districts를 주면 그 구 공고만 보여 주고, 공고가 없는 구는 최근 공고로 대신한다.
    districts가 None(구를 주지 않음)이면 모집 중 공고가 있는 구만 코드순으로 보여 주고
    (구별 최근 공고 대체는 하지 않음), 마지막에 서울 전체 묶음을 대체 규칙과 함께 넣는다.
    """
    by_district: dict[str | None, list[NoticeRow]] = {}
    for row in rows:
        by_district.setdefault(row.district, []).append(row)

    if districts is None:
        groups: list[str | None] = sorted(
            (d for d in by_district if d is not None),
            key=lambda d: DISTRICT_CODES_BY_NAME.get(d, d),
        )
        groups.append(None)
        fallback_for_districts = False
    else:
        groups = list(districts)
        fallback_for_districts = True

    outcome = NoticeListOutcome(notices=[])
    for group in groups:
        candidates = by_district.get(group, [])
        statuses = {r.notice_id: effective_status(r, today) for r in candidates}
        active = sorted(
            (r for r in candidates if _is_active(r, statuses[r.notice_id], today)),
            key=_deadline_key,
        )
        if active:
            outcome.notices.extend(
                _to_notice(r, statuses[r.notice_id], previous=False, today=today)
                for r in active[: MAX_PER_DISTRICT if group is not None else MAX_SEOUL_WIDE]
            )
            continue
        if group is not None and not fallback_for_districts:
            continue
        if not candidates:
            outcome.empty_for.append(group)
            continue
        latest = max(candidates, key=lambda r: (r.notice_date, r.notice_id))
        outcome.notices.append(
            _to_notice(latest, statuses[latest.notice_id], previous=True, today=today)
        )
        outcome.previous_for.append(group)
    return outcome
