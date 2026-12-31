"""등기부 PDF 추출 테스트 (ai #60, 설계서 3·4절). PDF는 모두 합성이다(fake_registry.py)."""

import json
import logging
import threading
import time
from typing import Any

import pdfplumber
import pytest

from app.domains.contract.document import extract, registry_pdf
from app.domains.contract.document.fields import LIST_KEYS, SCALAR_KEYS, missing_required
from app.domains.contract.document.registry_parser import (
    Extraction,
    NotRegistryDocumentError,
    UnreadableRegistryError,
    _join_wrapped,
    parse_registry,
)
from app.domains.contract.document.registry_pdf import read_pages
from tests.domains.contract.document.fake_registry import (
    FIRST_ROW,
    MORTGAGE_ROW,
    OWNER_ROW,
    RIGHTS_COLUMNS,
    RIGHTS_HEADER,
    FakeRegistry,
    build_registry,
    summary_row,
)


def _parse(content: bytes) -> Extraction:
    return parse_registry(read_pages(content))


def _values(content: bytes) -> dict[str, Any]:
    return {f["key"]: f["value"] for f in _parse(content).fields}


def _row(rank: str, purpose: str, detail: str = "", received: str = "2024년1월5일\n제77호"):
    return (rank, purpose, received, "", detail)


def _gapgu(*rows) -> bytes:
    return build_registry(gapgu=[FIRST_ROW, OWNER_ROW, *rows], eulgu=[MORTGAGE_ROW], summary=False)


def _eulgu(*rows, **options) -> bytes:
    return build_registry(eulgu=list(rows), **{"summary": False, **options})


NOT_COMPARED = "요약과 대조하지 못했어요. 읽은 내용을 원본과 비교해 주세요."
CREDITOR = "채권자 김철수 750101-1******\n서울특별시 중구 가상로 3"


# ---------------------------------------------------------------------------
# 기본 정보
# ---------------------------------------------------------------------------


def test_every_item_is_returned():
    summary = [summary_row("1", "근저당권설정")]
    result = _parse(build_registry(eulgu=[MORTGAGE_ROW], summary_eulgu=summary))

    assert [f["key"] for f in result.fields] == [*SCALAR_KEYS, *LIST_KEYS]
    assert missing_required(result.fields) == []
    values = {f["key"]: f["value"] for f in result.fields}
    assert values["issuedDate"] == "2026-12-15"
    assert values["uniqueNo"] == "1144-2005-999999"
    assert values["address"] == ("서울특별시 마포구 서교동 999 합성아파트 제101동 제12층 제1203호")
    assert (values["buildingUse"], values["exclusiveArea"]) == ("아파트", 59.9)
    assert values["owners"] == [
        {
            "rankNo": "2",
            "registeredAt": "2019-05-20",
            "holder": "홍길동",
            "holderType": "PERSON",
        }
    ]
    assert values["mortgages"] == [
        {
            "rankNo": "1",
            "registeredAt": "2021-03-02",
            "holder": "주식회사합성은행",
            "holderType": "CORPORATION",
            "maxClaimKrw": 240_000_000,
        }
    ]
    assert result.warnings == []


@pytest.mark.parametrize(
    "issued",
    [
        "열람일시 : 2026년12월15일 08시25분00초",
        "발행일 2026년 12월 15일",
        "서기 2026년 12월 15일",
        "2026년 12월 15일 법원행정처 등기정보중앙관리소",
    ],
)
def test_issued_date_formats(issued):
    assert _values(_eulgu(MORTGAGE_ROW, issued=issued))["issuedDate"] == "2026-12-15"


def test_registration_date_is_not_used_as_issued_date():
    assert _values(_eulgu(MORTGAGE_ROW, issued=""))["issuedDate"] is None


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["서울특별시 마포구 서교", "동 123"], "서울특별시 마포구 서교동 123"),
        (["마포구 서교동 123-", "4 합성빌라"], "마포구 서교동 123-4 합성빌라"),
        (["합성아파트 제10", "1동 제12층"], "합성아파트 제101동 제12층"),
        (["합성아파트 제101", "동 제12층"], "합성아파트 제101동 제12층"),
        (["마포구 월드컵로", "999"], "마포구 월드컵로 999"),
        (["서교동 999 합성아파트", "제101동"], "서교동 999 합성아파트 제101동"),
    ],
)
def test_wrapped_address_is_joined(lines, expected):
    assert _join_wrapped(lines) == expected


# ---------------------------------------------------------------------------
# 갑구·을구
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("purpose", "detail", "key", "holder"),
    [
        ("가압류", CREDITOR, "provisionalSeizures", "김철수"),
        ("압류", "권리자 국\n처분청 가상세무서", "seizures", "국"),
        ("압류", "권리자 마포구\n서울특별시", "seizures", "마포구"),
        ("임의경매개시결정", CREDITOR, "auctions", "김철수"),
        ("강제경매개시결정(3번가압류의 본압류로의 이행)", CREDITOR, "auctions", "김철수"),
        ("2번홍길동지분가압류", CREDITOR, "provisionalSeizures", "김철수"),
        (
            "소유권이전청구권가등기",
            "가등기권자 김철수 750101-1******",
            "provisionalRegistrations",
            "김철수",
        ),
    ],
)
def test_gapgu_rights(purpose, detail, key, holder):
    values = _values(_gapgu(_row("3", purpose, detail)))

    found = {k: v for k, v in values.items() if k in LIST_KEYS and v}
    assert set(found) == {"owners", "mortgages", key}
    assert [e["holder"] for e in values[key]] == [holder]
    assert [e["holder"] for e in values["owners"]] == ["홍길동"]


@pytest.mark.parametrize(
    ("purpose", "detail", "key"),
    [
        ("전세권설정", "전세금 금100,000,000원\n전세권자 김철수 750101-1******", "jeonseRights"),
        (
            "주택임차권",
            "임차보증금 금100,000,000원\n임차권자 김철수 750101-1******",
            "leaseRegistrations",
        ),
    ],
)
def test_eulgu_rights(purpose, detail, key):
    values = _values(_eulgu(_row("1", purpose, detail)))

    assert [e["holder"] for e in values[key]] == ["김철수"]
    assert values["mortgages"] == []


def test_trust_and_its_cancellation():
    """신탁은 소유권 이전과 같은 순위번호에 적힌다. 신탁 말소도 다음 소유권 이전에 붙어 있다."""
    trust = _row("3", "소유권이전", "수탁자 합성신탁주식회사 110111-0000002")
    sub = _row("", "신탁", "신탁원부 제2024-1호", received="")
    back = _row("4", "소유권이전", "소유자 김철수 750101-1******")
    cancel = _row("", "3번신탁등기말소", "신탁재산의 귀속", received="")

    trusted = _values(_gapgu(trust, sub))
    returned = _values(_gapgu(trust, sub, back, cancel))

    assert [e["holder"] for e in trusted["trusts"]] == ["합성신탁주식회사"]
    assert [e["holder"] for e in trusted["owners"]] == ["합성신탁주식회사"]
    assert returned["trusts"] == []
    assert [e["holder"] for e in returned["owners"]] == ["김철수"]


# ---------------------------------------------------------------------------
# 말소·변경
# ---------------------------------------------------------------------------

SECOND = _row("2", "근저당권설정", "채권최고액 금50,000,000원\n근저당권자 합성새마을금고")


@pytest.mark.parametrize(
    ("purpose", "left"),
    [
        ("1번근저당권설정등기말소", ["2"]),
        ("1번근저당권설정, 2번근저당권설정 등기말소", []),
        ("1번, 2번 근저당권설정등기말소", []),
        ("2번등기말소", ["1"]),
        ("1번근저당권일부말소", ["1", "2"]),  # 일부만 말소하면 남아 있다
    ],
)
def test_cancelled_mortgages_are_removed(purpose, left):
    values = _values(_eulgu(MORTGAGE_ROW, SECOND, _row("3", purpose)))

    assert [e["rankNo"] for e in values["mortgages"]] == left


def test_restored_mortgage_is_kept():
    values = _values(
        _eulgu(
            MORTGAGE_ROW,
            _row("2", "1번근저당권설정등기말소"),
            _row("3", "1번근저당권설정등기말소회복"),
        )
    )
    assert [e["rankNo"] for e in values["mortgages"]] == ["1"]


def test_number_one_does_not_cancel_number_eleven():
    rows = [_row(str(n), "근저당권설정", "채권최고액 금1,000원") for n in range(1, 12)]

    values = _values(_eulgu(*rows, _row("12", "1번근저당권설정등기말소")))

    assert [e["rankNo"] for e in values["mortgages"]] == [str(n) for n in range(2, 12)]


def test_changed_amount_and_creditor_are_used():
    values = _values(
        _eulgu(
            MORTGAGE_ROW,
            _row("1-1", "1번근저당권변경", "채권최고액 금120,000,000원"),
            _row("1-2", "1번근저당권이전", "근저당권자 합성저축은행주식회사 110111-0000003"),
        )
    )
    (mortgage,) = values["mortgages"]
    assert (mortgage["rankNo"], mortgage["maxClaimKrw"]) == ("1", 120_000_000)
    assert mortgage["holder"] == "합성저축은행주식회사"


def test_rights_on_other_rights_are_ignored():
    result = _parse(
        _eulgu(
            MORTGAGE_ROW,
            _row("1-1", "1번근저당권부질권", "채권자 합성캐피탈주식회사"),
            _row("1-2", "1번근저당권부채권가압류", CREDITOR),
        )
    )
    values = {f["key"]: f["value"] for f in result.fields}
    assert len(values["mortgages"]) == 1
    assert result.warnings == [NOT_COMPARED]


def test_unsupported_right_is_warned():
    result = _parse(_gapgu(_row("3", "가처분", CREDITOR)))
    assert result.warnings == [NOT_COMPARED, "갑구 3번 가처분: 분석하지 않는 등기예요."]

    cancelled = _parse(_gapgu(_row("3", "가처분", CREDITOR), _row("4", "3번가처분등기말소")))
    assert cancelled.warnings == [NOT_COMPARED]


# ---------------------------------------------------------------------------
# 못 읽은 것을 "해당 없음"으로 만들지 않는다
# ---------------------------------------------------------------------------


def test_no_eulgu_table():
    """을구 표가 없으면, "기록사항 없음"을 확인했을 때만 해당 없음이다."""
    assert _values(build_registry(eulgu=None))["mortgages"] == []  # 요약에 "기록사항 없음"
    assert _values(build_registry(eulgu=None, summary=False))["mortgages"] is None
    assert _values(_eulgu(_row("", "", "기록사항 없음", received="")))["mortgages"] == []


def test_missing_rank_makes_empty_items_unreadable():
    """1번 다음이 3번이면 2번 줄을 빠뜨린 것이다. 그 줄이 전세권일 수도 있다."""
    third = _row("3", "근저당권설정", "채권최고액 금1,000원\n근저당권자 합성은행")
    values = _values(_eulgu(MORTGAGE_ROW, third))

    assert len(values["mortgages"]) == 2
    assert values["jeonseRights"] is None


def test_current_only_copy_may_skip_ranks():
    values = _values(_eulgu(SECOND, title="등기사항전부증명서(현재 유효사항)"))

    assert [e["rankNo"] for e in values["mortgages"]] == ["2"]
    assert values["jeonseRights"] == []


def test_unknown_purpose_makes_empty_items_unreadable():
    result = _parse(_eulgu(MORTGAGE_ROW, _row("2", "알수없는등기")))
    values = {f["key"]: f["value"] for f in result.fields}

    assert values["jeonseRights"] is None
    assert "을구 2번 등기를 읽지 못했어요." in result.warnings


def test_summary_disagreement():
    """요약에 있는데 표에 없으면 읽지 못함, 표에만 있으면 남기고 알린다."""
    missing = _values(
        _eulgu(
            MORTGAGE_ROW,
            _row("2", "1번근저당권설정등기말소"),
            summary=True,
            summary_eulgu="3 근저당권설정",
        )
    )
    extra = _parse(_eulgu(MORTGAGE_ROW, summary=True))

    assert missing["mortgages"] is None
    assert len(next(f for f in extra.fields if f["key"] == "mortgages")["value"]) == 1
    assert "을구 내용이 요약과 달라요. 말소된 등기인지 확인해 주세요." in extra.warnings


def test_foreign_currency_claim_is_unknown():
    row = _row("1", "근저당권설정", "채권최고액 미화 100,000달러\n근저당권자 합성은행")
    assert _values(_eulgu(row))["mortgages"][0]["maxClaimKrw"] is None


# ---------------------------------------------------------------------------
# 소유자
# ---------------------------------------------------------------------------

SHARED = _row(
    "3",
    "소유권이전",
    "공유자\n지분 2분의 1\n김철수 750101-1******\n서울특별시 중구 가상로 3\n"
    "지분 2분의 1\n이영희 760101-2******\n서울특별시 중구 가상로 3",
)


def test_co_owners_without_summary():
    result = _parse(_gapgu(SHARED))
    owners = next(f for f in result.fields if f["key"] == "owners")["value"]

    assert [(o["holder"], o["holderType"]) for o in owners] == [
        ("김철수", "PERSON"),
        ("이영희", "PERSON"),
    ]
    assert result.warnings  # 여러 명이면 확인을 부탁한다


def test_co_owners_from_summary():
    owners = [
        ("김철수 (공유자)", "750101-1******", "2분의 1", "서울특별시 중구 가상로 3", "3"),
        ("이영희 (공유자)", "760101-2******", "2분의 1", "서울특별시 중구 가상로 3", "3"),
    ]
    values = _values(
        build_registry(gapgu=[FIRST_ROW, OWNER_ROW, SHARED], eulgu=None, summary_owners=owners)
    )
    assert [o["holder"] for o in values["owners"]] == ["김철수", "이영희"]
    assert {o["registeredAt"] for o in values["owners"]} == {"2024-01-05"}


def test_cancelled_transfer_returns_to_previous_owner():
    values = _values(
        _gapgu(
            _row("3", "소유권이전", "소유자 김철수 750101-1******"),
            _row("4", "3번소유권이전등기말소"),
        )
    )
    assert [o["holder"] for o in values["owners"]] == ["홍길동"]


@pytest.mark.parametrize("padding", range(12))
def test_registration_number_never_remains(padding):
    """번호가 어느 글자에서 잘려 줄이 바뀌어도 이름에 번호가 섞이지 않는다."""
    creditor = "가" * padding + "합성은행주식회사"
    row = _row("1", "근저당권설정", f"채권최고액 금1,000원\n근저당권자 {creditor} 110111-0000001")
    fields = _parse(_eulgu(row)).fields

    (mortgage,) = next(f for f in fields if f["key"] == "mortgages")["value"]
    assert mortgage["holder"] == creditor
    assert "800101" not in json.dumps(fields)


# ---------------------------------------------------------------------------
# 문서 확인·표 이어짐
# ---------------------------------------------------------------------------


def test_table_continues_on_next_page():
    rows = [_row(str(n), "근저당권설정", "채권최고액 금1,000원") for n in range(1, 60)]
    content = _eulgu(*rows)

    assert len(read_pages(content)) > 1
    assert len(_values(content)["mortgages"]) == 59


@pytest.mark.parametrize("title", ["건축물대장", "등기사항일부증명서(말소사항 포함)"])
def test_other_document_is_rejected(title):
    with pytest.raises(NotRegistryDocumentError):
        _parse(build_registry(title=title))


def test_scanned_pdf_is_unreadable():
    with pytest.raises(UnreadableRegistryError):
        _parse(FakeRegistry().build())


def test_too_long_pdf_is_rejected(monkeypatch):
    monkeypatch.setattr(registry_pdf, "MAX_PAGES", 1)
    with pytest.raises(registry_pdf.TooManyPagesError):
        read_pages(build_registry())


# ---------------------------------------------------------------------------
# 비슷한 이름의 등기
# ---------------------------------------------------------------------------


def test_security_provisional_registration_does_not_change_owner():
    values = _values(_gapgu(_row("3", "소유권이전담보가등기", f"가등기권자 {CREDITOR[4:]}")))

    assert [o["holder"] for o in values["owners"]] == ["홍길동"]
    assert [e["rankNo"] for e in values["provisionalRegistrations"]] == ["3"]


@pytest.mark.parametrize("purpose", ["민간임대주택등기", "거주의무등기"])
def test_notice_registration_keeps_other_items(purpose):
    """안내용 등기 하나 때문에 갑구 전체가 "읽지 못함"이 되면 안 된다."""
    content = build_registry(gapgu=[FIRST_ROW, OWNER_ROW, _row("2-1", purpose)], eulgu=[])
    result = _parse(content)
    values = {f["key"]: f["value"] for f in result.fields}

    assert values["seizures"] == []
    assert len([w for w in result.warnings if w.startswith("갑구")]) == 1


def test_added_collateral_is_not_another_mortgage():
    values = _values(_eulgu(MORTGAGE_ROW, _row("1-1", "1번근저당권담보추가")))

    assert [(m["rankNo"], m["maxClaimKrw"]) for m in values["mortgages"]] == [("1", 240_000_000)]


def test_pdf_content_is_not_logged_even_in_debug(caplog):
    with caplog.at_level(logging.DEBUG):
        _parse(_gapgu())

    assert caplog.records == []


# ---------------------------------------------------------------------------
# 장이 바뀌는 자리
# ---------------------------------------------------------------------------


def test_section_title_left_at_page_bottom():
    """을구 제목만 앞 장에 남고 표는 다음 장에 있어도 을구로 읽는다. 갑구를 한 줄씩 늘려 본다."""
    left_alone = 0
    for lines in range(20, 45):
        content = _gapgu(_row("3", "압류", "권리자 가상구" + "\n가상 처분청" * lines))
        left_alone += any(
            "을구" in p.tables[-1].title.replace(" ", "") for p in read_pages(content)
        )
        values = _values(content)

        assert len(values["seizures"]) == 1
        assert [m["rankNo"] for m in values["mortgages"]] == ["1"]
    assert left_alone  # 제목만 남는 경우가 실제로 있었는지


def test_mixed_sections_are_not_trusted():
    """순위번호가 다시 작아지면 다른 구역이 섞인 것이다. "해당 없음"으로 쓰지 않는다."""
    values = _values(_gapgu(_row("1", "압류", "권리자 가상구")))

    assert values["trusts"] is None


# ---------------------------------------------------------------------------
# 무엇을 말소했는지 분명할 때만 뺀다 (설계서 4.3절)
# ---------------------------------------------------------------------------


def _ranks(content: bytes, key: str = "mortgages") -> list[str]:
    return [e["rankNo"] for e in _values(content)[key]]


@pytest.mark.parametrize(
    "purpose",
    [
        "1번근저당권부질권등기말소",
        "1번근저당권부채권가압류등기말소",
        "1번근저당권변경등기말소",
        "1번전세권설정등기말소",  # 1번은 근저당이다. 번호와 이름이 맞지 않는다
        "1번가처분등기말소",
    ],
)
def test_other_cancellation_keeps_mortgage(purpose):
    assert _ranks(_eulgu(MORTGAGE_ROW, _row("2", purpose))) == ["1"]


def test_cancelled_change_makes_amount_unknown():
    """감액 변경이 말소되면 금액이 원래대로 돌아간다. 줄어든 금액으로 계산하면 안 된다."""
    content = _eulgu(
        MORTGAGE_ROW,
        _row("1-1", "1번근저당권변경", "채권최고액 금120,000,000원"),
        _row("2", "1-1번근저당권변경등기말소"),
    )
    assert _values(content)["mortgages"][0]["maxClaimKrw"] is None


@pytest.mark.parametrize(
    ("purpose", "left"),
    [
        ("1번(1)근저당권설정등기말소", ["1(2)"]),
        ("1번근저당권설정등기말소", ["1(1)", "1(2)"]),  # 둘 중 어느 것인지 모른다
    ],
)
def test_same_rank_mortgages(purpose, left):
    content = _eulgu(
        _row("1(1)", "근저당권설정", "채권최고액 금1,000원"),
        _row("1(2)", "근저당권설정", "채권최고액 금2,000원"),
        _row("2", purpose),
    )
    assert _ranks(content) == left


def test_same_rank_transfer_and_trust_need_a_name():
    """소유권이전과 신탁은 같은 순위번호를 쓴다. 번호만 있으면 둘 다 빼지 않고 알린다."""
    trust = _row("3", "소유권이전", "수탁자 합성신탁주식회사 110111-0000002")
    sub = _row("", "신탁", "", received="")

    unclear = _parse(_gapgu(trust, sub, _row("4", "3번등기말소")))
    named = _values(_gapgu(trust, sub, _row("4", "3번신탁등기말소")))

    values = {f["key"]: f["value"] for f in unclear.fields}
    assert len(values["trusts"]) == 1
    assert "갑구 4번 말소 내용을 확인해 주세요." in unclear.warnings
    assert named["trusts"] == []
    assert [o["holder"] for o in named["owners"]] == ["합성신탁주식회사"]


def test_range_cancellation():
    rows = [_row(str(n), "근저당권설정", "채권최고액 금1,000원") for n in range(1, 5)]
    assert _ranks(_eulgu(*rows, _row("5", "1번내지3번근저당권설정등기말소"))) == ["4"]


@pytest.mark.parametrize(
    "purpose",
    [
        "1번근저당권설정등기회복",
        "1번근저당권설정등기말소등기회복",
        "2번근저당권설정등기말소회복",  # 말소등기의 번호를 적은 경우
    ],
)
def test_restored_mortgage_forms(purpose):
    cancelled = (MORTGAGE_ROW, _row("2", "1번근저당권설정등기말소"))
    assert _ranks(_eulgu(*cancelled, _row("3", purpose))) == ["1"]
    again = _row("4", "1번근저당권설정등기말소")
    assert _ranks(_eulgu(*cancelled, _row("3", purpose), again)) == []


def test_unknown_restoration_is_not_none():
    """무엇이 되살아났는지 모르면 "해당 없음"이라고 하지 않는다."""
    cancelled = (MORTGAGE_ROW, _row("2", "1번근저당권설정등기말소"))
    values = _values(_eulgu(*cancelled, _row("3", "말소회복")))

    assert values["mortgages"] is None


def test_unreadable_changed_amount_is_unknown():
    change = _row("1-1", "1번근저당권변경", "채권최고액 미화금 100,000달러")
    assert _values(_eulgu(MORTGAGE_ROW, change))["mortgages"][0]["maxClaimKrw"] is None


CHANGE = _row("1-1", "1번근저당권변경", "채권최고액 금120,000,000원")
PLEDGE = _row("1-1", "1번근저당권부질권")


@pytest.mark.parametrize(
    ("rows", "left"),
    [
        # 주등기 번호: 부기등기도 같이 없어진다
        ([MORTGAGE_ROW, CHANGE, _row("2", "1번등기말소")], []),
        # 부기등기 번호: 주등기는 남는다. 변경이 되돌려지면 금액을 알 수 없다
        ([MORTGAGE_ROW, CHANGE, _row("2", "1-1번등기말소")], [("1", None)]),
        ([MORTGAGE_ROW, PLEDGE, _row("2", "1-1번등기말소")], [("1", 240_000_000)]),
        # 주등기와 부기등기 번호가 같이 있다
        (
            [MORTGAGE_ROW, CHANGE, SECOND, _row("3", "2번,1-1번등기말소")],
            [("1", None)],
        ),
        # "1번(1)"은 "1번"이 아닐 수 있다
        ([_row("1(1)", *SECOND[1::3]), _row("2", "1번등기말소")], [("1(1)", 50_000_000)]),
        # 1번이 10번대를 건드리지 않는다
        (
            [MORTGAGE_ROW, *(_row(str(n), "전세권설정") for n in range(2, 10))]
            + [_row("10", *SECOND[1::3]), _row("11", "1번등기말소")],
            [("10", 50_000_000)],
        ),
    ],
)
def test_cancellation_with_number_only(rows, left):
    mortgages = _values(_eulgu(*rows))["mortgages"]
    assert [(m["rankNo"], m["maxClaimKrw"]) for m in mortgages] == left


def test_number_only_keeps_sub_registration_of_other_kind():
    """3번에 압류와 다른 종류의 부기등기가 같이 있으면 빼지 않고 알린다."""
    result = _parse(
        _gapgu(
            _row("3", "압류", "권리자 국"),
            _row("3-1", "금지사항등기"),
            _row("4", "3번등기말소"),
        )
    )
    values = {f["key"]: f["value"] for f in result.fields}

    assert [e["rankNo"] for e in values["seizures"]] == ["3"]
    assert "갑구 4번 말소 내용을 확인해 주세요." in result.warnings


# ---------------------------------------------------------------------------
# 빠뜨린 줄 찾기
# ---------------------------------------------------------------------------


def test_last_row_missing_is_found_by_summary():
    """마지막 줄이 빠지면 번호가 비지 않는다. 요약과 번호를 비교해 찾는다."""
    summary = [summary_row("1", "근저당권설정"), summary_row("2", "근저당권설정")]
    result = _parse(build_registry(eulgu=[MORTGAGE_ROW], summary_eulgu=summary))
    values = {f["key"]: f["value"] for f in result.fields}

    assert [(m["rankNo"], m["maxClaimKrw"]) for m in values["mortgages"]] == [
        ("1", 240_000_000),
        ("2", None),
    ]
    assert values["jeonseRights"] is None
    assert "을구 2번이 요약에는 있는데 본문에서 확인되지 않아요." in result.warnings


def test_summary_and_body_disagree_on_cancellation():
    """본문은 1번 말소, 요약은 1번 유효. 한쪽을 믿지 않고 둘 다 보여 준다."""
    content = build_registry(
        eulgu=[MORTGAGE_ROW, SECOND, _row("3", "1번근저당권설정등기말소")],
        summary_eulgu=[summary_row("1", "근저당권설정")],
    )
    result = _parse(content)

    assert sorted(_ranks(content)) == ["1", "2"]
    assert "을구 1번이 요약에는 있는데 본문에서 확인되지 않아요." in result.warnings
    assert "을구 2번이 요약에는 없어요. 말소된 등기인지 확인해 주세요." in result.warnings


def test_summary_change_rows_are_not_missing():
    change = _row("1-1", "1번근저당권변경", "채권최고액 금120,000,000원")
    summary = [summary_row("1", "근저당권설정"), summary_row("1-1", "근저당권변경")]
    result = _parse(build_registry(eulgu=[MORTGAGE_ROW, change], summary_eulgu=summary))

    assert result.warnings == []


def test_owner_differs_from_summary():
    content = build_registry(
        gapgu=[FIRST_ROW, OWNER_ROW, _row("3", "소유권이전", "소유자 김철수")], eulgu=None
    )
    assert (
        "소유자가 요약과 달라요. 등기부에서 현재 소유자를 확인해 주세요."
        in _parse(content).warnings
    )


def test_summary_on_same_page():
    content = build_registry(
        eulgu=[MORTGAGE_ROW],
        summary_eulgu=[summary_row("1", "근저당권설정")],
        summary_on_new_page=False,
    )
    assert _parse(content).warnings == []
    assert _ranks(content) == ["1"]


def _registry_with(*lines: str, blank_page: bool = False) -> bytes:
    """갑구 표 아래에 표가 아닌 글을 쓴 등기부."""
    pdf = FakeRegistry()
    pdf.text("등기사항전부증명서(말소사항 포함)", "[집합건물] 서울특별시 마포구 서교동 999")
    title, rows = "【 갑 구 】 ( 소유권에 관한 사항 )", [FIRST_ROW, OWNER_ROW]
    pdf.table(title, RIGHTS_HEADER, rows, RIGHTS_COLUMNS)
    pdf.text(*lines)
    if blank_page:
        pdf.new_page()
    return pdf.build()


END = "-- 이 하 여 백 --"


@pytest.mark.parametrize(
    ("lines", "blank_page"),
    [
        (("3 압류 2024년1월5일 권리자 국", END), False),  # 테두리가 없어 표로 잡히지 않은 줄
        ((END, "열람일시 : 2026년12월15일 08시25분00초 1/4"), False),  # 4장 중 1장
        (("열람일시 : 2026년12월15일 08시25분00초",), False),  # 끝을 알리는 글이 없다
        ((END,), True),  # 글자가 없는 장(스캔)이 섞여 있다
    ],
)
def test_incomplete_document_is_not_none(lines, blank_page):
    assert _values(_registry_with(*lines, blank_page=blank_page))["seizures"] is None


def test_complete_document_is_none():
    assert _values(_registry_with(END, "열람일시 : 2026년12월15일 1/1"))["seizures"] == []


# ---------------------------------------------------------------------------
# 시간 제한
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_reading_stops_after_timeout(monkeypatch):
    """시간이 지나면 실패를 알리고, 스레드도 남은 장을 읽지 않고 멈춘다."""
    pages_read, stopped = [], threading.Event()

    def slow_read(content, deadline):
        try:
            return registry_pdf.read_pages(content, deadline)
        finally:
            stopped.set()

    original = pdfplumber.page.Page.find_tables

    def slow_find_tables(page, *args, **kwargs):
        pages_read.append(page.page_number)
        time.sleep(0.1)
        return original(page, *args, **kwargs)

    rows = [_row(str(n), "근저당권설정", "채권최고액 금1,000원") for n in range(1, 300)]
    monkeypatch.setattr(pdfplumber.page.Page, "find_tables", slow_find_tables)
    monkeypatch.setattr(extract, "EXTRACT_TIMEOUT_SEC", 0.25)
    monkeypatch.setattr(extract, "read_pages", slow_read)

    with pytest.raises(TimeoutError):
        await extract.extract_fields(_eulgu(*rows), "pdf")

    assert stopped.wait(timeout=5)
    assert len(pages_read) <= 4  # 전체는 10장이 넘는다


def test_page_without_table_lines_is_unreadable():
    """표의 선이 없으면 칸을 나눌 수 없다. "해당 없음"이 아니라 읽지 못함이다."""
    pdf = FakeRegistry()
    pdf.text("등기사항전부증명서(말소사항 포함)", "[집합건물] 서울특별시 마포구 서교동 999")
    pdf.text("【 갑 구 】 ( 소유권에 관한 사항 )", "1 소유권보존 2005년3월2일 소유자 합성건설")
    pdf.text(
        "【 을 구 】 ( 소유권 이외의 권리에 관한 사항 )", "1 근저당권설정 채권최고액 금1,000원"
    )
    pdf.text(END, "열람일시 : 2026년12월15일 08시25분00초")
    values = _values(pdf.build())

    assert values["mortgages"] is None
    assert values["seizures"] is None


def test_separate_land_registration_is_warned():
    """땅에만 잡힌 근저당은 건물 등기부의 을구에 없다. 토지 등기부를 보라고 알린다."""
    result = _parse(_registry_with("별도등기 있음 1토지(을구 1번 근저당권 설정등기)", END))

    assert "토지 별도등기 표시가 있어요. 토지 등기부도 확인해 주세요." in result.warnings
    assert (
        "토지 별도등기 표시가 있어요. 토지 등기부도 확인해 주세요."
        not in _parse(_registry_with(END)).warnings
    )
