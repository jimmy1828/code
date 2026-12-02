"""CAS 响应解析与主体属性映射测试。"""

import pytest

from app.auth.cas import (
    CasIdentity,
    parse_service_validate,
    principal_from_identity,
)
from app.core.errors import InvalidParamError

SUCCESS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationSuccess>
    <cas:user>u2023001</cas:user>
    <cas:attributes>
      <cas:role>dept_admin</cas:role>
      <cas:deptid>D01,D02</cas:deptid>
      <cas:buildingid>B01</cas:buildingid>
    </cas:attributes>
  </cas:authenticationSuccess>
</cas:serviceResponse>"""

FAILURE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationFailure code="INVALID_TICKET">ticket 已过期</cas:authenticationFailure>
</cas:serviceResponse>"""


def test_parse_success_with_attributes() -> None:
    identity = parse_service_validate(SUCCESS_XML)
    assert identity is not None
    assert identity.user_id == "u2023001"
    assert identity.attributes["deptid"] == "D01,D02"


def test_parse_failure_returns_none() -> None:
    assert parse_service_validate(FAILURE_XML) is None


def test_parse_without_user_returns_none() -> None:
    xml = SUCCESS_XML.replace("<cas:user>u2023001</cas:user>", "")
    assert parse_service_validate(xml) is None


def test_parse_malformed_xml_rejected() -> None:
    with pytest.raises(InvalidParamError):
        parse_service_validate("<cas:serviceResponse>")


def test_principal_from_attributes() -> None:
    principal = principal_from_identity(
        CasIdentity("u1", {"role": "dept_admin", "deptid": "D01, D02", "buildingid": "B01"})
    )
    assert principal.role == "dept_admin"
    assert principal.dept_ids == ("D01", "D02")
    assert principal.building_ids == ("B01",)


def test_principal_defaults_to_least_privilege() -> None:
    principal = principal_from_identity(CasIdentity("u2", {}))
    assert principal.role == "viewer"
    assert principal.dept_ids == ()
    assert principal.building_ids == ()
