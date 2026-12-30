"""검사한 SQL을 원천 DB에서 읽기 전용으로 실행한다."""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager

import psycopg
from psycopg.rows import dict_row

from app import search_limits, source_db
from app.first_search.contracts import SearchRejected, SearchUnavailable
from app.search import guard

logger = logging.getLogger(__name__)
Connect = Callable[[], AbstractContextManager[psycopg.Connection]]


def fetch(
    sql: str, params: dict | None = None, connect: Connect = source_db.connect, groups: int = 1
) -> list[dict]:
    """전체 결과를 반환한다. 최대 행 수를 넘으면 일부만 돌려주지 않고 거부한다.

    페이지는 대화 쪽에서 나눈다. 여기서 자르면 첫 페이지가 전체 후보로 저장될 수 있다.
    groups는 한도를 따로 적용할 묶음 수다. 묶음별 한도는 호출한 쪽에서 확인한다.
    """
    # 하위 쿼리의 ORDER BY 순서는 바깥에 정렬이나 조인이 없으면 PostgreSQL에서 유지된다.
    checked = guard.check(sql)
    try:
        limit = search_limits.max_rows() * groups
        query = f"SELECT * FROM ({checked}) AS q LIMIT {limit + 1}"
        query = source_db.apply_mapping(query, bool(params))
        with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(query, params or None).fetchall()
    except psycopg.errors.QueryCanceled:
        raise TimeoutError("검색 시간이 초과되었습니다.") from None
    except (psycopg.ProgrammingError, psycopg.DataError) as exc:
        # DB 오류 문구에는 지원자 데이터가 들어갈 수 있어 종류만 남긴다.
        logger.warning("search rejected by database: %s", type(exc).__name__)
        raise SearchRejected("DB가 실행을 거부한 SQL입니다.") from None
    except psycopg.Error as exc:
        # 그대로 두면 대화 저장소의 오류로 처리된다. 오류 문구에는 접속 주소가 있어 종류만 남긴다.
        logger.error("search database unavailable: %s", type(exc).__name__)
        raise SearchUnavailable from None
    except (RuntimeError, OSError) as exc:  # 접속 정보가 비었거나 매핑 파일을 읽을 수 없음
        logger.error("search database not configured: %s", exc)
        raise SearchUnavailable from None
    if len(rows) > limit:
        raise SearchRejected("결과가 너무 많습니다. 조건을 좁혀 주세요.")
    return rows
