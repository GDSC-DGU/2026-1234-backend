from typing import Annotated

from pydantic import AfterValidator

# id 컬럼은 INTEGER(32비트)다. SQLite는 더 큰 수도 받지만 PostgreSQL에 맞춘다.
MAX_DB_ID = 2**31 - 1

# DB가 id를 1부터 매기므로 0번은 항상 없다
MISSING_ID = 0


def _missing_if_out_of_range(value: int) -> int:
    return value if 0 < value <= MAX_DB_ID else MISSING_ID


# 경로로 받는 DB id. DB에 넣을 수 없는 수는 500 대신 없는 id와 같은 404가 되게 한다.
# DB를 정수 id로 조회하는 엔드포인트는 int 대신 이 타입을 쓴다.
DbId = Annotated[int, AfterValidator(_missing_if_out_of_range)]
