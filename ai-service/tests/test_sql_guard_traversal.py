"""SQL 검사가 구문 트리의 모든 위치를 빠짐없이 확인하는지 보는 표 기반 테스트.

식이 올 수 있는 위치마다 금지 요소를 넣는다. 순회가 어느 필드를 건너뛰면 그 위치의
테스트가 실패한다. DB는 쓰지 않는다.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "FastAPI"))

from sql_guard import find_sql_problem

TABLES = ["stocks_master", "stock_price_daily", "company_news"]

# 넣을 금지 요소와 막는 이유
FORBIDDEN = {
    "pg_sleep(1)": "허용하지 않는 함수: pg_sleep",
    "(SELECT 1 FROM users LIMIT 1)": "허용하지 않는 테이블: users",
    "(1).pg_sleep": "식에 붙은 .이름",
    "1::regclass": "허용하지 않는 형식: regclass",
    "current_user": "허용하지 않는 값: SVFOP_CURRENT_USER",
    "(SELECT pg_sleep(1))": "허용하지 않는 함수: pg_sleep",
    "EXISTS (TABLE users)": "허용하지 않는 테이블: users",
}

# 식이 올 수 있는 위치. {x}에 1을 넣으면 통과하고 금지 요소를 넣으면 막혀야 한다.
POSITIONS = {
    "target": "SELECT {x} FROM stocks_master sm",
    "target alias": "SELECT {x} AS a FROM stocks_master sm",
    "where": "SELECT 1 FROM stocks_master sm WHERE {x} IS NOT NULL",
    "group by": "SELECT 1 FROM stocks_master sm GROUP BY {x}",
    "grouping sets": "SELECT 1 FROM stocks_master sm GROUP BY GROUPING SETS ((sm.ticker), ({x}))",
    "rollup": "SELECT 1 FROM stocks_master sm GROUP BY ROLLUP (sm.ticker, {x})",
    "cube": "SELECT 1 FROM stocks_master sm GROUP BY CUBE (sm.ticker, {x})",
    "group distinct": "SELECT 1 FROM stocks_master sm GROUP BY DISTINCT ROLLUP (sm.ticker, {x})",
    "having": "SELECT 1 FROM stocks_master sm GROUP BY sm.ticker HAVING {x} IS NOT NULL",
    "order by": "SELECT 1 FROM stocks_master sm ORDER BY {x}",
    "order by using": "SELECT 1 FROM stocks_master sm ORDER BY {x} USING <",
    "limit": "SELECT 1 FROM stocks_master sm LIMIT {x}",
    "offset": "SELECT 1 FROM stocks_master sm OFFSET {x}",
    "fetch first": "SELECT 1 FROM stocks_master sm ORDER BY 1 FETCH FIRST ({x}) ROWS WITH TIES",
    "distinct on": "SELECT DISTINCT ON ({x}) 1 FROM stocks_master sm",
    "window partition": "SELECT count(*) OVER (PARTITION BY {x}) FROM stocks_master sm",
    "window order": "SELECT count(*) OVER (ORDER BY {x}) FROM stocks_master sm",
    "window frame start": "SELECT count(*) OVER (ORDER BY sm.per ROWS BETWEEN {x} PRECEDING AND CURRENT ROW) FROM stocks_master sm",
    "window frame end": "SELECT count(*) OVER (ORDER BY sm.per ROWS BETWEEN CURRENT ROW AND {x} FOLLOWING) FROM stocks_master sm",
    "window range": "SELECT count(*) OVER (ORDER BY sm.per RANGE BETWEEN {x} PRECEDING AND {x} FOLLOWING EXCLUDE TIES) FROM stocks_master sm",
    "named window partition": "SELECT count(*) OVER w FROM stocks_master sm WINDOW w AS (PARTITION BY {x})",
    "named window order": "SELECT count(*) OVER (w ORDER BY {x}) FROM stocks_master sm WINDOW w AS (PARTITION BY sm.ticker)",
    "named window unused": "SELECT 1 FROM stocks_master sm WINDOW w AS (ORDER BY {x})",
    "func arg": "SELECT abs({x}) FROM stocks_master sm",
    "agg order": "SELECT string_agg(sm.name, ',' ORDER BY {x}) FROM stocks_master sm",
    "agg filter": "SELECT count(*) FILTER (WHERE {x} IS NOT NULL) FROM stocks_master sm",
    "within group": "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY {x}) FROM stocks_master sm",
    "within group arg": "SELECT percentile_cont({x}) WITHIN GROUP (ORDER BY sm.per) FROM stocks_master sm",
    "variadic": "SELECT concat(VARIADIC ARRAY[{x}]) FROM stocks_master sm",
    "case arg": "SELECT CASE {x} WHEN 1 THEN 2 END FROM stocks_master sm",
    "case when": "SELECT CASE WHEN {x} IS NULL THEN 2 END FROM stocks_master sm",
    "case then": "SELECT CASE WHEN true THEN {x} END FROM stocks_master sm",
    "case else": "SELECT CASE WHEN true THEN 1 ELSE {x} END FROM stocks_master sm",
    "coalesce": "SELECT COALESCE(NULL, {x}) FROM stocks_master sm",
    "greatest": "SELECT GREATEST(1, {x}) FROM stocks_master sm",
    "least": "SELECT LEAST(1, {x}) FROM stocks_master sm",
    "nullif": "SELECT NULLIF(1, {x}) FROM stocks_master sm",
    "array": "SELECT ARRAY[1, {x}] FROM stocks_master sm",
    "array nested": "SELECT ARRAY[[1], [{x}]] FROM stocks_master sm",
    "row": "SELECT ROW(1, {x}) FROM stocks_master sm",
    "implicit row": "SELECT (1, {x}) FROM stocks_master sm",
    "row compare": "SELECT 1 FROM stocks_master sm WHERE (1, {x}) = (1, 2)",
    "subscript": "SELECT (ARRAY[1,2])[{x}] FROM stocks_master sm",
    "slice lower": "SELECT (ARRAY[1,2])[{x}:2] FROM stocks_master sm",
    "slice upper": "SELECT (ARRAY[1,2])[1:{x}] FROM stocks_master sm",
    "subscript base": "SELECT (ARRAY[{x}])[1] FROM stocks_master sm",
    "typecast arg": "SELECT ({x})::text FROM stocks_master sm",
    "CAST arg": "SELECT CAST({x} AS text) FROM stocks_master sm",
    "typmod": "SELECT 1::numeric({x}, 2) FROM stocks_master sm",
    "between low": "SELECT 1 FROM stocks_master sm WHERE 1 BETWEEN {x} AND 3",
    "between high": "SELECT 1 FROM stocks_master sm WHERE 1 BETWEEN 0 AND {x}",
    "between sym": "SELECT 1 FROM stocks_master sm WHERE 1 BETWEEN SYMMETRIC {x} AND 3",
    "not between": "SELECT 1 FROM stocks_master sm WHERE {x} NOT BETWEEN 0 AND 3",
    "in list": "SELECT 1 FROM stocks_master sm WHERE 1 IN (1, {x})",
    "in lhs": "SELECT 1 FROM stocks_master sm WHERE {x} IN (1, 2)",
    "any array": "SELECT 1 FROM stocks_master sm WHERE 1 = ANY (ARRAY[{x}])",
    "all": "SELECT 1 FROM stocks_master sm WHERE 1 < ALL (ARRAY[{x}])",
    "like": "SELECT 1 FROM stocks_master sm WHERE sm.name LIKE {x}",
    "ilike": "SELECT 1 FROM stocks_master sm WHERE sm.name ILIKE {x}",
    "is distinct": "SELECT 1 FROM stocks_master sm WHERE 1 IS DISTINCT FROM {x}",
    "is null": "SELECT 1 FROM stocks_master sm WHERE {x} IS NULL",
    "is true": "SELECT 1 FROM stocks_master sm WHERE ({x} IS NULL) IS TRUE",
    "not": "SELECT 1 FROM stocks_master sm WHERE NOT ({x} IS NULL)",
    "and": "SELECT 1 FROM stocks_master sm WHERE true AND {x} IS NULL",
    "unary minus": "SELECT -({x}) FROM stocks_master sm",
    "concat op": "SELECT 'a' || {x} FROM stocks_master sm",
    "at time zone": "SELECT now() AT TIME ZONE {x} FROM stocks_master sm",
    "extract": "SELECT EXTRACT(year FROM {x}) FROM stocks_master sm",
    "substring": "SELECT SUBSTRING('abc' FROM {x} FOR 2) FROM stocks_master sm",
    "position": "SELECT POSITION({x} IN 'abc') FROM stocks_master sm",
    "overlay": "SELECT OVERLAY('abc' PLACING {x} FROM 1) FROM stocks_master sm",
    "trim": "SELECT TRIM(BOTH {x} FROM 'abc') FROM stocks_master sm",
    "join on": "SELECT 1 FROM stocks_master sm JOIN company_news cn ON {x} IS NOT NULL",
    "join nested on": "SELECT 1 FROM stocks_master sm JOIN (company_news cn JOIN stock_price_daily spd ON {x} IS NULL) ON true",
    "left join on": "SELECT 1 FROM stocks_master sm LEFT JOIN company_news cn ON {x} = 1",
    "subquery in from": "SELECT 1 FROM (SELECT {x}) q",
    "lateral": "SELECT 1 FROM stocks_master sm, LATERAL (SELECT {x}) q",
    "cte body": "WITH c AS (SELECT {x}) SELECT 1 FROM c",
    "cte materialized": "WITH c AS MATERIALIZED (SELECT {x}) SELECT 1 FROM c",
    "cte nested": "WITH c AS (WITH d AS (SELECT {x}) SELECT * FROM d) SELECT 1 FROM c",
    "cte unused": "WITH c AS (SELECT {x}) SELECT 1 FROM stocks_master",
    "union right": "SELECT 1 FROM stocks_master UNION ALL SELECT {x}",
    "union left": "SELECT {x} UNION ALL SELECT 1 FROM stocks_master",
    "intersect": "(SELECT 1) INTERSECT (SELECT {x})",
    "except order": "(SELECT 1) EXCEPT (SELECT 2) ORDER BY {x}",
    "union limit": "(SELECT 1) UNION (SELECT 2) LIMIT {x}",
    "values": "VALUES (1, {x})",
    "values in from": "SELECT 1 FROM (VALUES (1), ({x})) v",
    "values order": "VALUES (1) ORDER BY {x}",
    "values limit": "VALUES (1) LIMIT {x}",
    "sublink expr": "SELECT (SELECT {x}) FROM stocks_master sm",
    "sublink exists": "SELECT 1 FROM stocks_master sm WHERE EXISTS (SELECT {x})",
    "sublink any testexpr": "SELECT 1 FROM stocks_master sm WHERE {x} = ANY (SELECT 1)",
    "sublink in testexpr": "SELECT 1 FROM stocks_master sm WHERE {x} IN (SELECT 1)",
    "sublink row testexpr": "SELECT 1 FROM stocks_master sm WHERE (1, {x}) = (SELECT 1, 2)",
    "sublink all": "SELECT 1 FROM stocks_master sm WHERE 1 > ALL (SELECT {x})",
    "array sublink": "SELECT ARRAY(SELECT {x}) FROM stocks_master sm",
    "grouping()": "SELECT GROUPING({x}) FROM stocks_master sm GROUP BY 1",
    "TABLE-less select": "SELECT {x}",
    "deep paren": "SELECT ((((({x}))))) FROM stocks_master sm",
}

# 식이 아니라 이름이 오는 위치. 이름에 든 백슬래시로 순회가 닿는지 본다.
NAME_POSITIONS = {
    "column": 'SELECT "{x}" FROM stocks_master sm',
    "join using": 'SELECT 1 FROM stocks_master sm JOIN company_news cn USING ("{x}")',
    "subquery column alias": 'SELECT 1 FROM (SELECT 1) q ("{x}")',
    "cte column alias": 'WITH c ("{x}") AS (SELECT 1) SELECT 1 FROM c',
}


@pytest.mark.parametrize("template", POSITIONS.values(), ids=POSITIONS.keys())
def test_forbidden_expression_is_found_in_every_position(template):
    assert find_sql_problem(template.format(x="1"), TABLES) is None
    problems = {x: find_sql_problem(template.format(x=x), TABLES) for x in FORBIDDEN}
    assert problems == FORBIDDEN


@pytest.mark.parametrize("template", NAME_POSITIONS.values(), ids=NAME_POSITIONS.keys())
def test_forbidden_name_is_found_in_every_position(template):
    assert find_sql_problem(template.format(x="ticker"), TABLES) is None
    problem = find_sql_problem(template.format(x="a\\b"), TABLES)
    assert problem == "문자열에 백슬래시 포함"
