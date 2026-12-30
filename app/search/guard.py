"""실행 전에 SQL을 검사한다. 조립한 SQL과 AI가 만든 SQL에 같은 규칙을 적용한다.

DB 계정의 권한과 읽기 전용 설정을 대신하지 않는, 그 앞의 방어선이다.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from app.first_search.contracts import SearchRejected
from app.source_db import TABLES

# 허용 목록에 없는 함수는 모두 거부한다. 앞은 sqlglot이 이름만 아는 함수, 뒤는 종류까지 아는 함수다.
FUNCTIONS = frozenset({"regexp_match", "jsonb_agg", "jsonb_build_object"})
KNOWN_FUNCTIONS = (
    # 조건식과 형 변환
    exp.Connector, exp.Case, exp.If, exp.Cast, exp.Coalesce, exp.Nullif, exp.Exists,
    # 집계와 순위
    exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.LogicalOr, exp.LogicalAnd,
    exp.ArrayAgg, exp.GroupConcat, exp.RowNumber, exp.Rank, exp.DenseRank,
    # 문자, 숫자, 날짜
    exp.Lower, exp.Upper, exp.Trim, exp.Length, exp.Substring, exp.Left, exp.Right, exp.Concat,
    exp.Round, exp.Abs, exp.Greatest, exp.Least, exp.Extract, exp.CurrentDate,
    exp.DateFromParts, exp.MakeInterval,
)
# SELECT 안에 들어갈 수 있는 쓰기, 잠금, 관리 명령
FORBIDDEN = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock, exp.Set, exp.Copy)
QUERIES = (exp.Select, exp.SetOperation, exp.Subquery)


def check(sql: str) -> str:
    """안전하면 해석한 내용으로 다시 만든 SQL을 반환하고, 아니면 SearchRejected를 낸다.

    원문이 아닌 재생성한 SQL을 실행해야 검사기와 PostgreSQL의 해석 차이를 악용할 수 없다.
    """
    try:
        statements = sqlglot.parse(sql, dialect="postgres")
        if len(statements) != 1 or not isinstance(statements[0], QUERIES):
            raise SearchRejected("SELECT 한 문장만 실행할 수 있습니다.")
        tree = statements[0]
        _check_nodes(tree)
        _check_tables(tree)
        return tree.sql(dialect="postgres", comments=False)
    except (SqlglotError, RecursionError):
        raise SearchRejected("해석할 수 없는 SQL입니다.") from None


def _check_nodes(tree):
    for node in tree.walk():
        # exp.Query도 DDL, DML의 하위 클래스일 수 있어 SELECT 계열은 먼저 통과시킨다.
        if isinstance(node, FORBIDDEN) and not isinstance(node, QUERIES):
            raise SearchRejected("조회 외의 명령은 실행할 수 없습니다.")
        if isinstance(node, exp.Func) and not isinstance(node, KNOWN_FUNCTIONS):
            if not isinstance(node, exp.Anonymous) or node.name.lower() not in FUNCTIONS:
                raise SearchRejected("허용하지 않은 함수입니다.")
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            raise SearchRejected("스키마를 지정한 함수는 사용할 수 없습니다.")
        # regclass 등으로 시스템 객체를 찾거나 사용자 정의형으로 변환하는 것을 막는다.
        if isinstance(node, exp.ObjectIdentifier) or (
            isinstance(node, exp.DataType) and node.this == exp.DataType.Type.USERDEFINED
        ):
            raise SearchRejected("허용하지 않은 자료형입니다.")


def _check_tables(tree):
    ctes = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    if ctes & TABLES:
        raise SearchRejected("검색 테이블과 같은 이름을 다시 정의할 수 없습니다.")
    for table in tree.find_all(exp.Table):
        if table.db or table.catalog or not isinstance(table.this, exp.Identifier):
            raise SearchRejected("스키마나 함수를 조회 대상으로 지정할 수 없습니다.")
        if _name(table) not in TABLES | ctes:
            raise SearchRejected("허용하지 않은 조회 대상입니다.")
    # WITH x AS (SELECT * FROM x)의 안쪽 x처럼, CTE 이름을 빌려 실제 테이블을 가리키는 경우를 막는다.
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table) and _name(source) not in TABLES:
                raise SearchRejected("허용하지 않은 조회 대상입니다.")


def _name(table: exp.Table) -> str:
    # 따옴표로 감싼 이름만 PostgreSQL이 대소문자를 구분한다.
    return table.name if table.this.quoted else table.name.lower()
