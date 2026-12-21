"""contract/building 테스트 공통 준비물."""

import pytest

from app.domains.contract.building.address_api import AddressInfo


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def address() -> AddressInfo:
    """테스트용 주소 검색 결과(실제 주소 아님)"""
    return AddressInfo(
        adm_cd="1144012500",
        sigungu_cd="11440",
        bjdong_cd="12500",
        mt_yn="0",
        bun="0123",
        ji="0004",
        pnu="1144012500101230004",
        bd_mgt_sn=None,
        road_addr=None,
        bd_kdcd=None,
    )
