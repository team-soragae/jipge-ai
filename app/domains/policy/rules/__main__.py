"""규칙 파일 검사 스크립트. (ai #50, 담당: 용현)

    uv run python -m app.domains.policy.rules

모든 규칙 버전을 읽어 검증하고 요약을 출력한다. 하나라도 실패하면 종료 코드 1.
규칙 파일을 새로 만들거나 고친 뒤, 커밋 전에 돌린다.
규칙은 DB 테이블로 만들지 않으므로(설계서 5절) 이 검사가 시드 단계를 대신한다.
"""

import sys

from app.domains.policy.rules import latest_rule_version, list_rule_versions, load_rule_set
from app.domains.policy.schemas import PolicyId

SUPPORTED = (PolicyId.MOLIT_YOUTH_MONTHLY_RENT, PolicyId.SEOUL_YOUTH_MONTHLY_RENT)


def main() -> int:
    versions = list_rule_versions()
    if not versions:
        print("규칙 파일이 없습니다.")
        return 1

    failed = 0
    latest = latest_rule_version()
    for version in versions:
        try:
            rule_set = load_rule_set(version)
        except Exception as error:  # 검사 스크립트라 모든 오류를 모아서 보여 준다
            failed += 1
            print(f"[실패] {version}: {error}")
            continue
        conditions = sum(len(rule_set.policy(p).conditions) for p in SUPPORTED)
        mark = " (최신)" if version == latest else ""
        print(
            f"[통과] {version}{mark}: 기준연도 {rule_set.base_year}, "
            f"정책 {len(SUPPORTED)}개, 조건 {conditions}개, "
            f"근거 문서 {len(rule_set.sources)}개, 안내 문구 {len(rule_set.notices)}개"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
