"""검사한 SQL을 원천 DB에서 읽기 전용으로 실행한다."""

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager

import psycopg
from psycopg.rows import dict_row

from app import search_limits, source_db
from app.first_search.contracts import SearchRejected, SearchUnavailable
from app.search import guard

logger = logging.getLogger(__name__)
Connect = Callable[[], AbstractContextManager[psycopg.Connection]]


def fetch(sql: str, params: dict | None = None, connect: Connect = source_db.connect) -> list[dict]:
    """일반 SQL은 모든 반환 행을 제한한다."""
    return list(_read(sql, params, connect, candidates_only=False))


def candidates(sql: str, params: dict, connect: Connect) -> Iterator[dict]:
    """조립한 검색 SQL에서 충족한 지원서만 한도에 포함한다."""
    return _read(sql, params, connect, candidates_only=True)


def _read(sql, params, connect, *, candidates_only):
    checked = guard.check(sql)
    try:
        limit = search_limits.max_rows()
        if candidates_only:
            # Read matches first so an over-limit search stops before unresolved rows.
            query = f"SELECT * FROM ({checked}) AS q ORDER BY verdict DESC NULLS LAST, apply_no"
        else:
            query = f"SELECT * FROM ({checked}) AS q LIMIT {limit + 1}"
        query = source_db.apply_mapping(query, bool(params))
        name = "search_candidates" if candidates_only else ""
        with connect() as conn, conn.cursor(name=name, row_factory=dict_row) as cur:
            cur.execute(query, params or None)
            count = 0
            for row in cur:
                if not candidates_only or row["verdict"]:
                    count += 1
                    if count > limit:
                        raise SearchRejected("결과가 너무 많습니다. 조건을 좁혀 주세요.")
                yield row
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
