from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from threading import local
from typing import Any

import cachecontrol
import google.auth.transport.requests
import requests
from cachecontrol.cache import DictCache
from fastapi import status
from google.auth.exceptions import TransportError
from google.oauth2 import id_token
from starlette.concurrency import run_in_threadpool

from app.common.exceptions import AppException, UnauthorizedException
from app.core.config import get_settings

# 서버 시계가 Google보다 조금 느려도 막 발급된 토큰을 거절하지 않게 한다
CLOCK_SKEW_SECONDS = 10
# Google 공개키를 받을 때 연결과 응답을 각각 기다리는 시간 (google-auth 기본값은 120초).
# 키를 못 받는 동안 모든 요청이 멈추고 스레드가 모자라지 않게 짧게 둔다.
KEY_FETCH_TIMEOUT_SECONDS = 5.0

_key_cache = DictCache()  # 안에 잠금이 있어 스레드끼리 나눠 써도 된다
_per_thread = local()


@dataclass(frozen=True)
class FirebaseIdentity:
    """검증된 Firebase ID 토큰에서 꺼낸 사용자 정보."""

    uid: str
    email: str
    name: str | None
    picture_url: str | None
    auth_time: datetime  # 마지막으로 직접 로그인한 시각. 토큰을 자동으로 갱신해도 바뀌지 않는다


def _cached_request() -> partial[Any]:
    """Google 공개키를 받는 요청 함수. 받은 키를 캐시해서 토큰마다 다시 받지 않는다.

    토큰은 여러 스레드에서 검증하는데(run_in_threadpool) requests.Session은 스레드끼리 나눠 쓰는
    것이 보장되지 않는다. 그래서 세션은 스레드마다 하나씩 두고 키 캐시만 같이 쓴다.
    """
    if not hasattr(_per_thread, "request"):
        session = cachecontrol.CacheControl(requests.Session(), cache=_key_cache)
        request = google.auth.transport.requests.Request(session=session)
        _per_thread.request = partial(request, timeout=KEY_FETCH_TIMEOUT_SECONDS)
    return _per_thread.request


def _verify(token: str, project_id: str) -> dict[str, Any]:
    return id_token.verify_firebase_token(
        token,
        _cached_request(),
        audience=project_id,
        clock_skew_in_seconds=CLOCK_SKEW_SECONDS,
    )


async def verify_id_token(token: str) -> FirebaseIdentity:
    """프론트가 보낸 Firebase ID 토큰을 검증한다. 잘못되거나 만료되면 401.

    Google 공개키를 받아 오지 못하면 토큰 잘못이 아니므로 503.

    서명·만료·audience(프로젝트 ID)·issuer·이메일 인증 여부를 확인한다. 서비스 계정 키는 필요 없다.
    """
    project_id = get_settings().firebase_project_id
    if not project_id:
        raise RuntimeError("FIREBASE_PROJECT_ID 설정이 필요합니다.")

    try:
        claims = await run_in_threadpool(_verify, token, project_id)
    except TransportError as exc:
        raise AppException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "AUTH_UNAVAILABLE",
            "로그인 확인 서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc
    except ValueError as exc:
        raise UnauthorizedException("유효하지 않은 로그인 토큰입니다.") from exc

    if claims.get("iss") != f"https://securetoken.google.com/{project_id}" or not claims.get("sub"):
        raise UnauthorizedException("유효하지 않은 로그인 토큰입니다.")

    email = claims.get("email")
    if not email:
        raise UnauthorizedException("이메일 정보가 없는 계정입니다.")
    # 관리자와 허용 도메인을 이메일로 판단하므로, 본인 것으로 확인된 이메일만 믿는다
    if claims.get("email_verified") is not True:
        raise UnauthorizedException("이메일 인증이 끝나지 않은 계정입니다.")
    return FirebaseIdentity(
        uid=claims["sub"],
        email=email.lower(),
        name=claims.get("name"),
        picture_url=claims.get("picture"),
        auth_time=datetime.fromtimestamp(claims.get("auth_time") or 0, UTC),
    )
