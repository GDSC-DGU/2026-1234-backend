"""입력 검증 오류(400 VALIDATION_ERROR)의 안내 문구."""

from typing import Annotated, Any, Literal

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import Field, field_validator

from app.common.exceptions import register_exception_handlers
from app.common.schemas import CamelModel


class Place(CamelModel):
    place_id: int


class Body(CamelModel):
    from_: Place = Field(alias="from")
    title: str = Field("집", min_length=1, max_length=5)
    mode: Literal["FAST", "EASY"] = "FAST"

    @field_validator("title")
    @classmethod
    def reject_secret(cls, value: str) -> str:
        if value == "비밀":
            raise ValueError("쓸 수 없는 이름입니다.")
        return value


app = FastAPI()
register_exception_handlers(app)


@app.post("/items")
def create(body: Body) -> None: ...


@app.get("/items")
def read(x: Annotated[float, Query(ge=0, le=10, allow_inf_nan=False)]) -> None: ...


client = TestClient(app)
OK = {"from": {"placeId": 1}}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"from": {"placeId": "나만의 메모"}}, "from.placeId: 정수를 입력해 주세요"),
        ({"from": {}}, "from.placeId: 꼭 필요한 값입니다"),
        ({**OK, "title": ""}, "title: 1자 이상 입력해 주세요"),
        ({**OK, "title": "여섯글자이름"}, "title: 5자 이하로 입력해 주세요"),
        ({**OK, "title": "비밀"}, "title: 쓸 수 없는 이름입니다."),
        ({**OK, "mode": "FLY"}, "mode: 'FAST', 'EASY' 중 하나여야 합니다"),
        (
            {"from": {}, "title": ""},
            "from.placeId: 꼭 필요한 값입니다, title: 1자 이상 입력해 주세요",
        ),
    ],
    ids=["int", "missing", "short", "long", "value-error", "literal", "two-errors"],
)
def test_body_error_message(body: dict[str, Any], message: str) -> None:
    response = client.post("/items", json=body)

    assert response.status_code == 400
    assert response.json() == {"error": {"code": "VALIDATION_ERROR", "message": message}}


@pytest.mark.parametrize(
    ("x", "message"),
    [
        ("nan", "x: 유한한 숫자를 입력해 주세요"),
        ("-1", "x: 0 이상이어야 합니다"),
        ("11", "x: 10 이하여야 합니다"),
        ("abc", "x: 숫자를 입력해 주세요"),
    ],
)
def test_query_error_message(x: str, message: str) -> None:
    response = client.get("/items", params={"x": x})

    assert response.json()["error"]["message"] == message


def test_broken_json_message() -> None:
    headers = {"Content-Type": "application/json"}

    response = client.post("/items", content='{"from": ', headers=headers)

    assert response.status_code == 400
    assert response.json()["error"]["message"] == "JSON 형식이 올바르지 않습니다"
