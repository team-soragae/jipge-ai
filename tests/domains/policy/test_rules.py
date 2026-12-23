"""정책 규칙 버전 로딩·검증 테스트. (ai #50, D-32)"""

import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.domains.policy import rules as rules_module
from app.domains.policy.rules import PolicyRuleSet, list_rule_versions, load_rule_set
from app.domains.policy.schemas import ConditionId, PolicyId

CURRENT = "policy-rules-2026.1"


@pytest.fixture
def rule_dict() -> dict:
    """현재 규칙 파일을 dict로 읽는다. 값을 바꿔 검증 실패를 확인할 때 쓴다."""
    path = rules_module.RULES_DIR / f"{CURRENT}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture
def isolated_rules_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """규칙 폴더를 임시 폴더로 바꾼다. 캐시도 비운다."""
    shutil.copy(rules_module.RULES_DIR / f"{CURRENT}.yaml", tmp_path)
    monkeypatch.setattr(rules_module, "RULES_DIR", tmp_path)
    rules_module._load.cache_clear()
    yield tmp_path
    rules_module._load.cache_clear()


def test_load_latest_rule_set() -> None:
    rule_set = load_rule_set()
    assert rule_set.rule_version == CURRENT
    assert rule_set.base_year == 2026
    assert load_rule_set(CURRENT) is rule_set  # 같은 버전은 캐시


def test_unknown_version_raises_lookup_error() -> None:
    with pytest.raises(LookupError):
        load_rule_set("policy-rules-2025.1")
    with pytest.raises(LookupError):
        load_rule_set("../secrets")  # 파일 이름 형식이 아니면 읽지 않는다


@pytest.mark.parametrize(
    ("pct", "size", "expected"),
    [
        # 설계서 4.2절 표 (원문 값)
        (48, 1, 1_230_834),
        (60, 1, 1_538_543),
        (100, 1, 2_564_238),
        (150, 1, 3_846_357),
        (100, 7, 9_515_150),
        (150, 7, 14_272_725),
        # 원문 표가 없는 칸: 100% × 비율, 원 단위 반올림
        (50, 1, 1_282_119),
        (50, 5, 3_778_360),  # 3,778,359.5 → 반올림
        (60, 7, 5_709_090),
        # 8인 이상 100%: 7인 + 959,198원 × (가구원 수 - 7)
        (100, 8, 10_474_348),
        (100, 9, 11_433_546),
    ],
)
def test_median_income(pct: int, size: int, expected: int) -> None:
    assert load_rule_set().median_income_krw(pct, size) == expected


def test_median_income_rejects_zero_household() -> None:
    with pytest.raises(ValueError):
        load_rule_set().median_income_krw(100, 0)


def test_policies_have_design_conditions() -> None:
    rule_set = load_rule_set()
    molit = rule_set.policy(PolicyId.MOLIT_YOUTH_MONTHLY_RENT)
    seoul = rule_set.policy(PolicyId.SEOUL_YOUTH_MONTHLY_RENT)
    assert len(molit.conditions) == 11
    assert len(seoul.conditions) == 15
    assert ConditionId.RENT_LIMIT not in molit.conditions  # 국토부는 임차 금액 기준 없음
    assert ConditionId.ORIGIN_HOUSEHOLD not in seoul.conditions


def test_unsupported_policy_has_no_rules() -> None:
    with pytest.raises(LookupError):
        load_rule_set().policy(PolicyId.SH_YOUTH_PURCHASE_RENTAL)


def test_every_condition_points_to_known_source() -> None:
    rule_set = load_rule_set()
    for policy_id in (PolicyId.MOLIT_YOUTH_MONTHLY_RENT, PolicyId.SEOUL_YOUTH_MONTHLY_RENT):
        for condition in rule_set.policy(policy_id).conditions.values():
            assert condition.source.source_id in rule_set.sources
            assert condition.source.page or condition.source.article


# --- 잘못된 규칙 파일은 읽을 때 실패한다 ---


def test_missing_condition_fails(rule_dict: dict) -> None:
    del rule_dict["policies"]["SEOUL_YOUTH_MONTHLY_RENT"]["conditions"]["CAR_VALUE"]
    with pytest.raises(ValidationError, match="CAR_VALUE"):
        PolicyRuleSet.model_validate(rule_dict)


def test_unknown_source_fails(rule_dict: dict) -> None:
    rule_dict["policies"]["MOLIT_YOUTH_MONTHLY_RENT"]["conditions"]["AGE"]["source"] = {
        "source_id": "SRC_UNKNOWN",
        "page": 1,
    }
    with pytest.raises(ValidationError, match="SRC_UNKNOWN"):
        PolicyRuleSet.model_validate(rule_dict)


def test_unknown_field_fails(rule_dict: dict) -> None:
    rule_dict["policies"]["MOLIT_YOUTH_MONTHLY_RENT"]["asset_max"] = 1  # 오타
    with pytest.raises(ValidationError):
        PolicyRuleSet.model_validate(rule_dict)


def test_median_table_must_increase(rule_dict: dict) -> None:
    rule_dict["median_income"]["table"][100][2] = 1  # 2인이 1인보다 작음
    with pytest.raises(ValidationError, match="커져야"):
        PolicyRuleSet.model_validate(rule_dict)


def test_notice_codes_must_match_design(rule_dict: dict) -> None:
    del rule_dict["notices"]["SEOUL_LOTTERY"]
    with pytest.raises(ValidationError, match="SEOUL_LOTTERY"):
        PolicyRuleSet.model_validate(rule_dict)


def test_rule_version_year_must_match_base_year(rule_dict: dict) -> None:
    rule_dict["base_year"] = 2027
    with pytest.raises(ValidationError, match="base_year"):
        PolicyRuleSet.model_validate(rule_dict)


# --- 버전 보존 (D-32) ---


def test_new_revision_keeps_previous_version(isolated_rules_dir: Path, rule_dict: dict) -> None:
    rule_dict["rule_version"] = "policy-rules-2026.2"
    rule_dict["policies"]["SEOUL_YOUTH_MONTHLY_RENT"]["asset_max_krw"] = 140_000_000
    (isolated_rules_dir / "policy-rules-2026.2.yaml").write_text(
        yaml.safe_dump(rule_dict, allow_unicode=True), encoding="utf-8"
    )
    (isolated_rules_dir / "policy-rules-2026.10.yaml").write_text(
        yaml.safe_dump({**rule_dict, "rule_version": "policy-rules-2026.10"}, allow_unicode=True),
        encoding="utf-8",
    )

    # 개정 번호는 숫자로 정렬한다 (2026.10이 2026.2보다 뒤)
    assert list_rule_versions() == [CURRENT, "policy-rules-2026.2", "policy-rules-2026.10"]
    assert load_rule_set().rule_version == "policy-rules-2026.10"
    # 이전 버전도 그대로 읽힌다
    old = load_rule_set(CURRENT).policy(PolicyId.SEOUL_YOUTH_MONTHLY_RENT)
    new = load_rule_set("policy-rules-2026.2").policy(PolicyId.SEOUL_YOUTH_MONTHLY_RENT)
    assert old.asset_max_krw == 130_000_000
    assert new.asset_max_krw == 140_000_000


def test_file_name_must_match_rule_version(isolated_rules_dir: Path, rule_dict: dict) -> None:
    (isolated_rules_dir / "policy-rules-2026.3.yaml").write_text(
        yaml.safe_dump(rule_dict, allow_unicode=True), encoding="utf-8"
    )  # 안의 rule_version은 2026.1
    with pytest.raises(ValueError, match="파일 이름"):
        load_rule_set("policy-rules-2026.3")
