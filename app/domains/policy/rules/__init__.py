"""정책 판정 규칙 버전 관리. (ai #50, 담당: 용현)

규칙은 버전마다 `policy-rules-<기준연도>.<개정번호>.yaml` 파일 하나다(설계서 5절, D-32).
- 기준값·근거 쪽수를 바꾸면 새 파일을 만들고 개정 번호를 올린다. 이전 파일은 지우지 않는다.
- 저장된 결과는 결과에 적힌 rule_version으로 규칙을 다시 읽어 설명할 수 있다.
- 파일은 읽을 때 Pydantic으로 검증한다. 형식이 틀리면 서버가 판정하기 전에 실패한다.

사용 예
    rules = load_rule_set()                       # 최신 버전
    rules = load_rule_set("policy-rules-2026.1")  # 특정 버전
    rules.median_income_krw(60, household_size=1)     # 1538543
"""

import re
from functools import lru_cache
from pathlib import Path

import yaml

from app.domains.policy.rules.models import PolicyRuleSet

RULES_DIR = Path(__file__).parent
RULE_FILE_PATTERN = re.compile(r"^policy-rules-(\d{4})\.(\d+)\.yaml$")


def list_rule_versions() -> list[str]:
    """규칙 파일이 있는 버전을 오래된 것부터 돌려준다. (기준연도, 개정번호) 순."""
    versions: list[tuple[int, int, str]] = []
    for path in RULES_DIR.glob("policy-rules-*.yaml"):
        match = RULE_FILE_PATTERN.match(path.name)
        if match:
            versions.append((int(match[1]), int(match[2]), path.stem))
    return [stem for _, _, stem in sorted(versions)]


def latest_rule_version() -> str:
    versions = list_rule_versions()
    if not versions:
        raise FileNotFoundError(f"정책 규칙 파일이 없습니다: {RULES_DIR}")
    return versions[-1]


def load_rule_set(version: str | None = None) -> PolicyRuleSet:
    """규칙 버전을 읽어 검증한다. version이 없으면 최신 버전.

    없는 버전이면 LookupError. 형식 오류면 pydantic.ValidationError 또는 ValueError.
    """
    # 버전 이름을 먼저 정해야 "최신"과 같은 버전 이름이 하나의 캐시를 쓴다
    return _load(version or latest_rule_version())


@lru_cache
def _load(version: str) -> PolicyRuleSet:
    path = RULES_DIR / f"{version}.yaml"
    if not RULE_FILE_PATTERN.match(path.name) or not path.is_file():
        raise LookupError(f"정책 규칙 버전이 없습니다: {version}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    rule_set = PolicyRuleSet.model_validate(raw)
    if rule_set.rule_version != version:
        raise ValueError(f"{path.name}: 파일 이름과 rule_version({rule_set.rule_version})이 다름")
    return rule_set


__all__ = ["PolicyRuleSet", "latest_rule_version", "list_rule_versions", "load_rule_set"]
