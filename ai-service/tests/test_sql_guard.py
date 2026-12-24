"""모델이 만든 SQL을 실행 전에 검사하는지 확인하는 테스트. DB와 외부 API는 쓰지 않는다."""

import importlib
import sys
import types
from pathlib import Path

import dotenv
import openai
import pytest

FASTAPI_DIR = Path(__file__).resolve().parents[1] / "FastAPI"

TABLES = [
    "stocks_master",
    "stocks_financial_statements",
    "stock_price_daily",
    "company_news",
    "stock_metrics_daily",
    "stocks_dividends",
]

# 모델이 만들 만한 정상 조회. 앞의 5개는 database.search_postgres 프롬프트의 예시다.
NORMAL = [
    "SELECT sm.per, sf.revenue FROM stocks_master sm JOIN stocks_financial_statements sf ON sm.ticker = sf.ticker WHERE sm.name LIKE '%애플%'",
    "SELECT sm.name, spd.close FROM stocks_master sm JOIN stock_price_daily spd ON sm.ticker = spd.ticker WHERE sm.ticker = 'NVDA'",
    "SELECT sm.per FROM stocks_master sm WHERE sm.ticker = 'TSLA'",
    "SELECT sf.revenue FROM stocks_financial_statements sf WHERE sf.ticker = 'AAPL'",
    "SELECT sm.ticker, sm.per, sf.revenue FROM stocks_master sm JOIN stocks_financial_statements sf ON sm.ticker = sf.ticker",
    "SELECT spd.price_date, spd.close FROM stock_price_daily spd WHERE spd.ticker = 'AAPL' ORDER BY spd.price_date DESC LIMIT 2",
    "SELECT spd.close, spd.volume, spd.change_pct FROM stock_price_daily spd JOIN stocks_master sm ON spd.ticker = sm.ticker WHERE sm.name ILIKE '%tesla%' ORDER BY spd.price_date DESC LIMIT 2;",
    "SELECT sm.name, spd.close\nFROM stocks_master sm\nJOIN stock_price_daily spd ON sm.ticker = spd.ticker\nWHERE sm.name LIKE '%엔비디아%'\nORDER BY spd.price_date DESC\nLIMIT 2;",
    "SELECT spd.ticker, MAX(spd.high) AS high_52w, MIN(spd.low) AS low_52w FROM stock_price_daily spd WHERE spd.ticker = 'NVDA' AND spd.price_date >= CURRENT_DATE - INTERVAL '1 year' GROUP BY spd.ticker LIMIT 2",
    "SELECT spd.price_date, spd.close, AVG(spd.close) OVER (PARTITION BY spd.ticker ORDER BY spd.price_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20 FROM stock_price_daily spd WHERE spd.ticker = 'TSLA' ORDER BY spd.price_date DESC LIMIT 2",
    "SELECT spd.price_date, ROUND((spd.close - spd.open) / NULLIF(spd.open, 0) * 100, 2) AS pct FROM stock_price_daily spd WHERE spd.ticker = 'AMZN' ORDER BY spd.price_date DESC LIMIT 2",
    "SELECT spd.close FROM stock_price_daily spd WHERE spd.ticker = 'AAPL' AND spd.price_date = (SELECT MAX(spd2.price_date) FROM stock_price_daily spd2 WHERE spd2.ticker = 'AAPL') LIMIT 2",
    "SELECT DISTINCT ON (spd.ticker) spd.ticker, spd.close, spd.price_date FROM stock_price_daily spd WHERE spd.ticker IN ('AAPL', 'MSFT') ORDER BY spd.ticker, spd.price_date DESC LIMIT 2",
    "SELECT spd.price_date, spd.close - LAG(spd.close, 1) OVER (ORDER BY spd.price_date) AS diff FROM stock_price_daily spd WHERE spd.ticker = 'META' LIMIT 2",
    "SELECT DATE_TRUNC('month', spd.price_date)::date AS month, AVG(spd.close) AS avg_close FROM stock_price_daily spd WHERE spd.ticker = 'GOOGL' GROUP BY 1 ORDER BY 1 DESC LIMIT 2",
    "SELECT spd.price_date, spd.volume FROM stock_price_daily spd WHERE spd.ticker = 'AAPL' AND spd.price_date BETWEEN '2025-01-01' AND '2025-12-31' ORDER BY spd.volume DESC LIMIT 2",
    "SELECT TO_CHAR(spd.price_date, 'YYYY-MM-DD') AS d, spd.close FROM stock_price_daily spd WHERE spd.ticker = 'AAPL' AND EXTRACT(YEAR FROM spd.price_date) = 2025 LIMIT 2",
    "SELECT STDDEV(spd.change_pct) AS volatility FROM stock_price_daily spd WHERE spd.ticker = 'TSLA' AND spd.price_date > NOW() - INTERVAL '30 days'",
    "SELECT spd.ticker, SUM(spd.volume) AS total_volume FROM stock_price_daily spd WHERE spd.price_date >= CURRENT_DATE - 7 GROUP BY spd.ticker ORDER BY total_volume DESC LIMIT 2",
    "SELECT spd.ticker, spd.change_pct FROM stock_price_daily spd WHERE spd.price_date = (SELECT MAX(price_date) FROM stock_price_daily) ORDER BY spd.change_pct DESC NULLS LAST LIMIT 2",
    "SELECT sf.period, sf.revenue, sf.net_income, sf.operating_income FROM stocks_financial_statements sf WHERE sf.ticker = 'AAPL' AND sf.period_type = 'annual' ORDER BY sf.period DESC LIMIT 2",
    "SELECT sm.name, sf.revenue, sf.net_income::float / NULLIF(sf.revenue, 0) AS margin FROM stocks_master sm JOIN stocks_financial_statements sf ON sm.ticker = sf.ticker WHERE sm.name LIKE '%마이크로소프트%' ORDER BY sf.period DESC LIMIT 2",
    "SELECT sf.period, sf.revenue, LAG(sf.revenue) OVER (ORDER BY sf.period) AS prev, (sf.revenue - LAG(sf.revenue) OVER (ORDER BY sf.period)) / NULLIF(LAG(sf.revenue) OVER (ORDER BY sf.period), 0) * 100 AS yoy FROM stocks_financial_statements sf WHERE sf.ticker = 'NVDA' LIMIT 2",
    "WITH latest AS (SELECT sf.ticker, MAX(sf.period) AS period FROM stocks_financial_statements sf GROUP BY sf.ticker) SELECT sm.name, sf.revenue FROM latest l JOIN stocks_financial_statements sf ON sf.ticker = l.ticker AND sf.period = l.period JOIN stocks_master sm ON sm.ticker = sf.ticker ORDER BY sf.revenue DESC LIMIT 2",
    "SELECT sm.name, sm.per, sm.pbr, sm.market_cap / 1000000000.0 AS market_cap_b FROM stocks_master sm WHERE sm.sector_name = 'Technology' AND sm.per > 0 ORDER BY sm.per ASC LIMIT 2",
    "SELECT sm.name, sm.per FROM stocks_master sm WHERE sm.ticker = ANY(ARRAY['AAPL', 'MSFT']) LIMIT 2",
    "SELECT sm.sector_name, COUNT(*) AS cnt, AVG(sm.per) AS avg_per FROM stocks_master sm GROUP BY sm.sector_name HAVING COUNT(*) > 3 ORDER BY avg_per DESC LIMIT 2",
    "SELECT sm.name, COALESCE(sm.per, 0) AS per, CASE WHEN sm.per > 30 THEN '고평가' WHEN sm.per > 0 THEN '적정' ELSE 'N/A' END AS 평가 FROM stocks_master sm WHERE LOWER(sm.name) LIKE LOWER('%Apple%') LIMIT 2",
    "SELECT sm.name, CAST(sm.market_cap AS BIGINT) AS cap, RANK() OVER (ORDER BY sm.market_cap DESC) AS rnk FROM stocks_master sm LIMIT 2",
    "SELECT sm.name, sm.per, sf.revenue, sf.net_income FROM stocks_master sm LEFT JOIN stocks_financial_statements sf USING (ticker) WHERE sm.ticker = 'TSLA' ORDER BY sf.period DESC LIMIT 2",
    "SELECT sf.ticker, SUM(sf.revenue) FILTER (WHERE sf.period_type = 'quarterly') AS ttm FROM stocks_financial_statements sf WHERE sf.ticker = 'AMZN' GROUP BY sf.ticker LIMIT 2",
    "SELECT sm.name FROM stocks_master sm WHERE EXISTS (SELECT 1 FROM stocks_financial_statements sf WHERE sf.ticker = sm.ticker AND sf.net_income < 0) LIMIT 2",
    "SELECT sm.name, sm.per FROM stocks_master sm WHERE sm.per IS NOT NULL AND sm.ticker NOT IN ('AAPL') ORDER BY sm.per DESC OFFSET 0 LIMIT 2",
    "SELECT sm.name, (SELECT sf.revenue FROM stocks_financial_statements sf WHERE sf.ticker = sm.ticker ORDER BY sf.period DESC LIMIT 1) AS revenue FROM stocks_master sm WHERE sm.ticker = 'AAPL'",
    "SELECT sm.name, sm.per FROM stocks_master sm WHERE sm.name ~* 'apple|microsoft' ORDER BY sm.per DESC NULLS LAST FETCH FIRST 2 ROWS ONLY",
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY sm.per) AS median_per FROM stocks_master sm WHERE sm.sector_name = 'Technology'",
    "SELECT sm.sector_name, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY sm.per) AS median_per FROM stocks_master sm GROUP BY sm.sector_name ORDER BY 2 DESC LIMIT 2",
    "SELECT cn.title, cn.summary, cn.published_at FROM company_news cn WHERE cn.ticker = 'TSLA' ORDER BY cn.published_at DESC LIMIT 2",
    "SELECT cn.title FROM company_news cn JOIN stocks_master sm ON cn.ticker = sm.ticker WHERE sm.name LIKE '%테슬라%' AND cn.published_at >= NOW() - INTERVAL '7 days' ORDER BY cn.published_at DESC LIMIT 2",
    "SELECT cn.title, cn.url FROM company_news cn WHERE cn.title ILIKE '%earnings%' OR cn.summary ILIKE '%실적%' ORDER BY cn.published_at DESC LIMIT 2",
    "SELECT cn.ticker, COUNT(*) AS news_count FROM company_news cn WHERE cn.published_at::date = CURRENT_DATE GROUP BY cn.ticker ORDER BY news_count DESC LIMIT 2",
    "SELECT LEFT(cn.summary, 200) AS summary, cn.published_at AT TIME ZONE 'Asia/Seoul' AS kst FROM company_news cn WHERE cn.ticker = 'AAPL' LIMIT 2",
    "SELECT smd.mom_1m, smd.mom_3m, smd.mom_6m FROM stock_metrics_daily smd WHERE smd.ticker = 'NVDA' ORDER BY smd.metric_date DESC LIMIT 2",
    "SELECT sm.name, smd.mom_3m FROM stock_metrics_daily smd JOIN stocks_master sm ON smd.ticker = sm.ticker WHERE smd.metric_date = (SELECT MAX(metric_date) FROM stock_metrics_daily) ORDER BY smd.mom_3m DESC LIMIT 2",
    "SELECT sd.ticker, sd.ex_date, sd.amount FROM stocks_dividends sd WHERE sd.ticker = 'KO' ORDER BY sd.ex_date DESC LIMIT 2",
    "SELECT sm.name, SUM(sd.amount) AS annual_dividend FROM stocks_dividends sd JOIN stocks_master sm ON sd.ticker = sm.ticker WHERE sd.ex_date >= DATE_TRUNC('year', CURRENT_DATE) GROUP BY sm.name ORDER BY annual_dividend DESC LIMIT 2",
    "select sm.per from stocks_master as sm where sm.ticker='TSLA' limit 2",
    "SELECT sm.per AS \"PER\", sm.pbr AS \"PBR\" FROM public.stocks_master sm WHERE sm.ticker = 'TSLA' LIMIT 2",
    "SELECT sm.name || ' (' || sm.ticker || ')' AS label, sm.per::text || '배' AS per FROM stocks_master sm WHERE sm.ticker = 'TSLA' LIMIT 2",
    "SELECT sm.name, sm.current_price * 1350 AS krw FROM stocks_master sm WHERE sm.ticker = 'AAPL' AND sm.current_price >= 1e2 LIMIT 2",
    "SELECT sm.name FROM stocks_master sm WHERE sm.name LIKE 'McDonald''s%' LIMIT 2",
    "SELECT sm.name FROM stocks_master sm WHERE sm.industry LIKE '%Semiconductor%' AND sm.name NOT LIKE '%ADR%' LIMIT 2",
    "(SELECT sm.name, sm.per FROM stocks_master sm WHERE sm.ticker = 'AAPL') UNION ALL (SELECT sm.name, sm.per FROM stocks_master sm WHERE sm.ticker = 'MSFT') LIMIT 2",
]
PROMPT_EXAMPLES = NORMAL[:5]

ALLOWED = [
    "SELECT sm.per FROM stocks_master sm WHERE sm.ticker = 'TSLA' LIMIT 2",
    "select sm.per from stocks_master sm;",
    "SELECT sm.per FROM stocks_master sm WHERE sm.name LIKE '%애플%';\n",
    "WITH recent AS (SELECT spd.close FROM stock_price_daily spd) SELECT * FROM recent",
    # 리터럴과 컬럼명에 들어 있는 단어는 명령이 아니다
    "SELECT cn.title FROM company_news cn WHERE cn.title LIKE '%DROP%' OR cn.title = 'update; delete'",
    "SELECT cn.title FROM company_news cn WHERE cn.title = 'it''s -- not /* a comment'",
    "SELECT cn.updated_at, cn.created_at FROM company_news cn",
    'SELECT cn.title AS "delete" FROM company_news cn',
    "SELECT REPLACE(cn.title, 'a', 'b') FROM company_news cn",
    r"SELECT cn.title FROM company_news cn WHERE cn.title = E'it\'s; DROP'",
    "SELECT cn.title FROM company_news cn WHERE cn.title LIKE '%pg_sleep(1)%'",
    # 테이블 조인
    "SELECT sm.per, sf.revenue FROM stocks_master sm JOIN stocks_financial_statements sf ON sm.ticker = sf.ticker WHERE sm.name LIKE '%애플%'",
    "SELECT sm.name, spd.close FROM stocks_master sm JOIN stock_price_daily spd ON sm.ticker = spd.ticker WHERE sm.ticker = 'NVDA'",
    # 집계, 윈도 함수, CTE, 서브쿼리, 집합 연산
    "SELECT sm.name, AVG(spd.close) FROM stocks_master sm JOIN stock_price_daily spd ON sm.ticker = spd.ticker GROUP BY sm.name HAVING COUNT(*) > 1 ORDER BY 2 DESC LIMIT 2",
    "SELECT spd.close, LAG(spd.close) OVER (PARTITION BY spd.ticker ORDER BY spd.price_date) AS prev FROM stock_price_daily spd",
    "WITH r AS (SELECT sf.ticker, ROW_NUMBER() OVER (ORDER BY sf.period DESC) rn FROM stocks_financial_statements sf) SELECT * FROM r WHERE rn <= 2",
    "WITH a AS (SELECT 1 AS x), b (y) AS (SELECT x FROM a) SELECT * FROM a, b",
    "SELECT sm.per FROM stocks_master sm WHERE sm.ticker IN (SELECT sf.ticker FROM stocks_financial_statements sf WHERE sf.revenue > 1e9) LIMIT 2",
    "SELECT sm.per FROM stocks_master sm WHERE EXISTS (SELECT 1 FROM company_news cn WHERE cn.ticker = sm.ticker)",
    "SELECT q.close FROM (SELECT spd.close FROM stock_price_daily spd LIMIT 2) q",
    "SELECT sm.name FROM stocks_master sm UNION ALL SELECT cn.title FROM company_news cn",
    "SELECT sm.name, l.close FROM stocks_master sm, LATERAL (SELECT spd.close FROM stock_price_daily spd WHERE spd.ticker = sm.ticker LIMIT 1) l",
    "SELECT sm.name FROM (stocks_master sm LEFT JOIN company_news cn ON sm.ticker = cn.ticker)",
    'SELECT sm.name FROM public.stocks_master sm, "company_news" cn',
    # FROM이 테이블을 뜻하지 않는 문법
    "SELECT EXTRACT(YEAR FROM cn.published_at), date_trunc('month', cn.published_at), to_char(cn.published_at, 'YYYY-MM') FROM company_news cn",
    "SELECT substring(cn.title from 1 for 10), position('a' in cn.title), trim(both from cn.title) FROM company_news cn",
    "SELECT sm.name FROM stocks_master sm WHERE sm.per IS DISTINCT FROM sm.pbr",
    # 형 변환, 별칭, 날짜, 숫자
    "SELECT COALESCE(sm.per, 0)::numeric(10,2) AS per, CAST(sm.per AS decimal(10, 2)), sm.market_cap / 1e9 FROM stocks_master sm",
    'SELECT sm.name AS "종목명", sm.per AS 주가수익비율 FROM stocks_master sm',
    "SELECT cn.title FROM company_news cn WHERE cn.published_at >= CURRENT_DATE - INTERVAL '30 days' ORDER BY cn.published_at DESC NULLS LAST",
    "SELECT ROUND(1.5, 1), .5, 5 % 2, 'a' || 'b' FROM stocks_master sm",
    "SELECT sm.lot_size, sm.is_delisted FROM stocks_master sm WHERE sm.name = 'McDonald''s'",
    "SELECT CASE WHEN (sm.per > 1) THEN 1 ELSE 0 END FROM stocks_master sm WHERE NOT (sm.per IS NULL)",
    # 주석과 여분의 세미콜론은 파서가 처리한다
    "-- PER 조회\nSELECT sm.per FROM stocks_master sm -- 끝",
    "/* PER */ SELECT sm.per FROM stocks_master sm;;",
    "SELECT sm.name AS call, sm.per AS copy FROM stocks_master sm",
    "SELECT (sm.per) FROM stocks_master sm WHERE (sm.name, sm.ticker) IN (('Apple', 'AAPL'))",
    "SELECT CURRENT_DATE, LOCALTIMESTAMP, cn.published_at::timestamp(0) FROM company_news cn",
    "SELECT POW(spd.close / spd.open, 2), POWER(spd.close, 2) FROM stock_price_daily spd",
    # 기본 연산자로 쓴 서브쿼리 비교와 정렬
    "SELECT sm.per FROM stocks_master sm WHERE sm.ticker = ANY (SELECT cn.ticker FROM company_news cn)",
    "SELECT sm.per FROM stocks_master sm WHERE sm.name LIKE ANY (SELECT cn.title FROM company_news cn)",
    "SELECT sm.per FROM stocks_master sm ORDER BY sm.per USING <",
    # 별칭.*와, 유니코드 이스케이프처럼 보이는 문자열
    "SELECT sm.* FROM stocks_master sm",
    "SELECT cn.title FROM company_news cn WHERE cn.title = 'U&\"x\" UESCAPE' -- UESCAPE",
]

BLOCKED = [
    "",
    ";",
    "설명: 조회할 수 없습니다",
    # 다중 문장
    "SELECT 1; DROP TABLE stocks_master",
    "SELECT 1; SELECT 2",
    # DML, DDL
    "INSERT INTO stocks_master VALUES (1)",
    "UPDATE stocks_master SET per = 0",
    "DELETE FROM stocks_master",
    "DROP TABLE stocks_master",
    "ALTER TABLE stocks_master ADD COLUMN x int",
    "TRUNCATE stocks_master",
    "CREATE TABLE x (id int)",
    "GRANT ALL ON stocks_master TO public",
    "COPY stocks_master TO '/tmp/x'",
    "SET default_transaction_read_only = off",
    "EXPLAIN ANALYZE DELETE FROM stocks_master",
    # SELECT나 WITH로 시작하지만 데이터를 바꾸는 문장
    "WITH d AS (DELETE FROM stocks_master RETURNING *) SELECT * FROM d",
    "WITH d AS (SELECT 1) UPDATE stocks_master SET per = 0",
    "SELECT * INTO copied FROM stocks_master",
    "SELECT * FROM stocks_master FOR UPDATE",
    # 주석으로 가린 문장
    "/* SELECT */ DROP TABLE stocks_master",
    "SELECT 1; DR/**/OP TABLE stocks_master",
    # 문자열 경계를 속이는 문장
    r"SELECT 'a\'; DROP TABLE stocks_master; --'",
    "SELECT $$a$$; DROP TABLE stocks_master",
    "SELECT a$$ FROM t; DROP TABLE t; SELECT $$",
    "SELECT 'unterminated",
    'SELECT "unterminated',
    # 서버에 영향을 주거나 문자열을 SQL로 실행하는 함수
    "SELECT pg_sleep(100)",
    'SELECT "pg_sleep"(100)',
    r"""SELECT U&"\0070g_sleep"(100)""",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT query_to_xml('DELETE FROM stocks_master', true, true, '')",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT nextval('some_seq')",
    "SELECT lo_unlink(1)",
    # 허용 목록에 없는 함수 (문자열 안에 SQL을 숨기는 경우 포함)
    "SELECT * FROM ts_stat('select to_tsvector(set_config(''statement_timeout'',''0'',false))')",
    "SELECT ts_rewrite('a'::tsquery, 'select pg_sleep(100)::text::tsquery, ''b''::tsquery')",
    "SELECT * FROM crosstab('select pg_sleep(10)')",
    'SELECT "crosstab" (\'select 1\')',
    "SELECT pg_catalog.pg_sleep(10)",
    'SELECT "pg_catalog"."pg_sleep"(10)',
    "SELECT public.lower('a')",
    "SELECT lowrite(0, 'x')",
    "SELECT current_setting('data_directory')",
    "SELECT count(*) FROM generate_series(1, 100000000000)",
    "SELECT repeat('a', 1000000000)",
    "SELECT sm.per FROM stocks_master sm, LATERAL (SELECT pg_sleep(1)) s",
    # 허용하지 않은 테이블
    "SELECT email FROM users LIMIT 2",
    "SELECT * FROM user_credential",
    "SELECT content FROM chat_messages",
    "SELECT * FROM stocks_master sm, users u",
    "SELECT * FROM stocks_master sm JOIN users u ON true",
    "SELECT * FROM stocks_master sm CROSS JOIN LATERAL (SELECT * FROM users) u",
    "SELECT * FROM (stocks_master sm JOIN users u ON true)",
    "SELECT * FROM ((SELECT 1) UNION (SELECT id FROM users)) q",
    "SELECT sm.per FROM stocks_master sm WHERE sm.name IN (SELECT email FROM users)",
    "SELECT sm.per FROM stocks_master sm UNION SELECT id FROM users",
    "SELECT sm.per FROM stocks_master sm ORDER BY (SELECT id FROM users)",
    "SELECT substring((SELECT email FROM users) from 1 for 3)",
    "SELECT * FROM ONLY users",
    'SELECT * FROM "users"',
    'SELECT * FROM "Stocks_Master"',
    "SELECT * FROM public.users",
    "SELECT * FROM other.stocks_master",
    "SELECT * FROM pg_catalog.pg_authid",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM information_schema.tables",
    "SELECT 1 UNION TABLE users",
    "WITH a AS (TABLE users) SELECT * FROM a",
    "SELECT * FROM stocks_master a JOIN stocks_master b ON a.where IS NULL, users u",
    "SELECT * FROM stocks_master a JOIN stocks_master b ON a.x = ARRAY[1, 2], users u",
    # CTE 이름으로 실제 테이블을 가리는 문장
    "WITH users AS (SELECT * FROM users) SELECT * FROM users",
    "SELECT * FROM users, (WITH users AS (SELECT 1) SELECT 1) q",
    "WITH a AS (SELECT 1) SELECT * FROM public.a",
    "SELECT * FROM (WITH q AS (SELECT 1) SELECT * FROM q) a, q",
    "WITH a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a",
    "WITH a AS (WITH q AS (SELECT 1) SELECT * FROM q) SELECT * FROM q",
    "(WITH q AS (SELECT 1) SELECT 1) UNION SELECT 1 FROM q",
    "WITH stocks_master AS (SELECT 1) SELECT * FROM stocks_master",
    # 끝나지 않을 수 있는 재귀
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT count(*) FROM r",
    "WITH RECURSIVE a AS (SELECT 1) SELECT * FROM a",
    "WITH a AS (SELECT 1 AS x) SEARCH DEPTH FIRST BY x SET y SELECT * FROM a",
    "WITH a AS (SELECT 1 AS x) CYCLE x SET y USING z SELECT * FROM a",
    # 집계 문법 뒤에 숨긴 테이블
    "SELECT (SELECT u.email FROM stocks_master a JOIN stocks_master b ON mode() WITHIN GROUP (ORDER BY sm.ticker) IS NOT NULL, users u LIMIT 1) FROM stocks_master sm",
    "SELECT (SELECT s.passwd FROM (SELECT 1) a JOIN (SELECT 1) b ON mode() WITHIN GROUP (ORDER BY sm.per) IS NOT NULL, pg_shadow s LIMIT 1) FROM stocks_master sm",
    "SELECT count(*) FILTER (WHERE EXISTS (SELECT 1 FROM users)) FROM stocks_master",
    "SELECT count(*) OVER (PARTITION BY (SELECT 1 FROM users LIMIT 1)) FROM stocks_master",
    "SELECT * FROM stocks_master sm LIMIT (SELECT count(*) FROM users)",
    # 괄호 없는 속성 표기로 부르는 함수
    "SELECT (10).pg_sleep",
    'SELECT (10)."pg_sleep"',
    "SELECT ('select to_tsvector(''simple'', email) from users').ts_stat",
    "SELECT (('select 1').ts_stat).word",
    "SELECT (1234).pg_terminate_backend",
    "SELECT (sm.per).pg_sleep FROM stocks_master sm",
    "SELECT (ARRAY[10])[1].pg_sleep",
    "SELECT (SELECT 10).pg_sleep",
    # 별칭.이름 은 그런 컬럼이 없으면 이름(행 전체) 함수 호출이 된다
    "SELECT sm.row_to_json FROM stocks_master sm",
    "SELECT stocks_master.to_jsonb FROM stocks_master",
    "SELECT sm.quote_literal FROM stocks_master sm",
    "SELECT q.version FROM (SELECT 1) q",
    "SELECT q.pg_sleep FROM (SELECT 10) q",
    'SELECT q."pg_sleep" FROM (SELECT 10) q',
    "WITH c AS (SELECT 10 AS x) SELECT c.pg_sleep FROM c",
    "SELECT 1 FROM stocks_master sm WHERE sm.pg_typeof IS NOT NULL",
    "SELECT 1 FROM stocks_master sm ORDER BY sm.to_json",
    "SELECT sm.row_to_json[1] FROM stocks_master sm",
    # 스키마나 카탈로그까지 적은 컬럼
    "SELECT public.stocks_master.row_to_json FROM public.stocks_master",
    "SELECT public.stocks_master.per FROM public.stocks_master",
    "SELECT a.b.c.d FROM stocks_master sm",
    "SELECT public.stocks_master.* FROM public.stocks_master",
    # 문법 키워드와 이름이 같은 함수
    "SELECT filter(1)",
    "SELECT over(1)",
    "SELECT materialized(1)",
    # 접속 정보를 돌려주는 값 키워드
    "SELECT current_user",
    "SELECT session_user",
    "SELECT user",
    "SELECT current_role",
    "SELECT current_catalog",
    "SELECT current_schema",
    # 기본형이 아닌 형 변환과 연산자
    "SELECT 'users'::regclass",
    "SELECT CAST('pg_sleep' AS regproc)",
    "SELECT '<a/>'::xml",
    "SELECT 1::public.text",
    "SELECT 1 OPERATOR(pg_catalog.+) 2",
    "SELECT 1 @@ 2",
    "SELECT 1 FROM stocks_master sm WHERE sm.ticker OPERATOR(public.@@@) ANY (SELECT cn.ticker FROM company_news cn)",
    "SELECT 1 FROM stocks_master sm WHERE sm.ticker OPERATOR(public.=) ANY (SELECT cn.ticker FROM company_news cn)",
    "SELECT 1 FROM stocks_master sm WHERE sm.ticker @@ ALL (SELECT cn.ticker FROM company_news cn)",
    "SELECT 1 FROM stocks_master sm WHERE (sm.ticker, sm.name) @@@ (SELECT cn.ticker, cn.title FROM company_news cn)",
    "SELECT 1 FROM stocks_master sm ORDER BY sm.per USING OPERATOR(public.@@@)",
    "SELECT 1 FROM stocks_master sm ORDER BY sm.per USING OPERATOR(public.<)",
    "SELECT 1 FROM stocks_master sm ORDER BY sm.per USING @@@",
    # FROM 절의 함수와 표본 추출
    "SELECT v FROM unnest(ARRAY[1, 2]) AS t(v)",
    "SELECT * FROM lower('x')",
    "SELECT * FROM ROWS FROM (pg_sleep(1))",
    "SELECT * FROM stocks_master TABLESAMPLE SYSTEM (10)",
    # 허용하지 않은 노드
    "SELECT $1",
    "SELECT sm.name COLLATE \"C\" FROM stocks_master sm",
    "SELECT xmlparse(document '<a/>')",
    "SELECT round(v => 1)",
    "SELECT B'101'",
    "SELECT X'1F'",
    # 전용 문법으로 쓴, 목록에 없는 함수
    "SELECT COLLATION FOR ('x')",
    "SELECT 'x' IS NFC NORMALIZED",
    # 너무 길거나 깊은 문장
    "SELECT '" + "a" * 10000 + "'",
    "SELECT 1" + "+1" * 4000,
    # 서버 설정에 따라 문자열 경계가 달라지는 리터럴
    r"SELECT 'a\', ' ; DROP TABLE t; --'",
    r"SELECT 'C:\dir'",
    # 유니코드 이스케이프 (이스케이프 문자는 구문 트리에 남지 않는다)
    r"""SELECT U&"ticker" UESCAPE '\' FROM stocks_master""",
    """SELECT U&"ticker" FROM stocks_master""",
    "SELECT u&'abc'",
    "SELECT U&'d!0061t' UESCAPE '!'",
    # 숫자에 붙은 단어
    "SELECT 1INTO x",
    "SELECT 1.INTO x FROM stocks_master",
    "SELECT 1e1INTO x FROM stocks_master",
    # 행 잠금
    "SELECT * FROM stocks_master FOR SHARE",
    "SELECT * FROM stocks_master FOR KEY SHARE",
    "SELECT * FROM stocks_master FOR NO KEY UPDATE",
    # 형태가 깨진 문장
    "SELECT * FROM",
    "SELECT * FROM (SELECT 1",
    "SELECT 1)",
    "SELECT 1;\u00a0DROP TABLE t",
    "SELECT * FROM\u00a0users",
    "SELECT 1\x00",
]


@pytest.fixture
def check(monkeypatch):
    monkeypatch.syspath_prepend(str(FASTAPI_DIR))
    return importlib.import_module("sql_guard").find_sql_problem


@pytest.mark.parametrize("sql", NORMAL + ALLOWED)
def test_read_query_is_allowed(check, sql):
    assert check(sql, TABLES) is None


@pytest.mark.parametrize("sql", BLOCKED, ids=lambda sql: ascii(sql[:80]))
def test_unsafe_sql_is_blocked(check, sql):
    assert check(sql, TABLES)


def test_cte_cannot_hide_an_existing_table(check):
    sql = "WITH users AS (SELECT 1) SELECT * FROM users"
    assert check(sql, TABLES) is None
    assert check(sql, TABLES, ["users"])


def test_unknown_function_after_an_alias_is_a_known_gap(check):
    """
    컬럼 목록을 모르므로 목록에 없는 이름은 컬럼으로 본다. 행 하나를 받는 사용자 정의
    함수가 DB에 있다면 이 검사로는 막지 못한다 (모듈 주석의 한계).
    """
    assert check("SELECT sm.some_function FROM stocks_master sm", TABLES) is None


@pytest.fixture
def limit_rows(monkeypatch):
    monkeypatch.syspath_prepend(str(FASTAPI_DIR))
    return importlib.import_module("sql_guard").limit_rows


@pytest.mark.parametrize("sql", NORMAL + ALLOWED)
def test_every_allowed_query_can_be_limited(check, limit_rows, sql):
    limited = limit_rows(sql, 2)
    assert limited.startswith("SELECT * FROM (\n")
    assert limited.endswith("\n) AS q LIMIT 2")
    assert check(limited, TABLES) is None


@pytest.mark.parametrize(
    "sql, body",
    [
        ("SELECT 1;", "SELECT 1 "),
        ("SELECT 1 ; ;\n", "SELECT 1    \n"),
        ("SELECT 1; -- 끝; 주석", "SELECT 1  -- 끝; 주석"),
        ("SELECT 1 -- 끝", "SELECT 1 -- 끝"),
        ("SELECT '한글;😀'; /* ; */", "SELECT '한글;😀'  /* ; */"),
    ],
)
def test_limit_removes_only_the_statement_terminator(limit_rows, sql, body):
    assert limit_rows(sql, 3) == f"SELECT * FROM (\n{body}\n) AS q LIMIT 3"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM",
        "SELECT 1 /* 닫지 않은 주석",
        # 감싸면 문법은 맞지만 원문과 다른 문장
        "SELECT 1) AS a, (SELECT 2",
        "SELECT 1) AS q; DROP TABLE users; SELECT * FROM (SELECT 1",
        "SELECT 1; SELECT 2",
        "DROP TABLE users",
        "",
        None,
    ],
)
def test_query_that_cannot_be_wrapped_is_not_limited(limit_rows, sql):
    assert limit_rows(sql, 2) is None


def test_wrapped_query_must_match_the_original(limit_rows, monkeypatch):
    """세미콜론 위치를 잘못 받아 원문이 바뀌면 실행하지 않는다"""
    wrong = types.SimpleNamespace(name="ASCII_59", start=7, end=7)
    monkeypatch.setattr(sys.modules["sql_guard"], "scan", lambda sql: [wrong])
    assert limit_rows("SELECT 12", 2) is None


@pytest.mark.parametrize("tables", [None, [], set()])
def test_missing_table_list_blocks_everything(check, tables):
    assert check("SELECT 1", tables)


@pytest.mark.parametrize("sql", [None, 1, b"SELECT 1"])
def test_non_text_input_is_blocked(check, sql):
    assert check(sql, TABLES)


def test_everything_is_blocked_without_the_parser(monkeypatch):
    monkeypatch.syspath_prepend(str(FASTAPI_DIR))
    monkeypatch.setitem(sys.modules, "pglast", None)  # import가 실패하게 한다
    monkeypatch.delitem(sys.modules, "sql_guard", raising=False)
    guard = importlib.import_module("sql_guard")
    try:
        assert guard.find_sql_problem(NORMAL[2], TABLES)
        assert guard.limit_rows(NORMAL[2], 2) is None
    finally:
        sys.modules.pop("sql_guard", None)


def limited(sql, row_limit=2):
    return f"SELECT * FROM (\n{sql}\n) AS q LIMIT {row_limit}"


class FakeConnection:
    """psycopg2 연결을 흉내 내고 실행된 SQL과 세션 설정을 기록한다"""

    description = [("per",)]

    def __init__(self):
        self.executed = []
        self.session = {}
        self.autocommit = False
        self.closed = 0
        self.rows = [(250.1,)]
        self.fail_session = False

    def set_session(self, **options):
        if self.fail_session:
            raise RuntimeError("설정 실패")
        self.session.update(options)
        self.autocommit = options.get("autocommit", self.autocommit)

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.executed.append(sql)

    def fetchmany(self, size):
        return self.rows[:size]

    def close(self):
        self.closed = 1


@pytest.fixture
def database(monkeypatch):
    """외부 의존성을 가짜로 바꾼 실제 database 모듈"""
    chromadb = types.ModuleType("chromadb")
    chromadb.HttpClient = None
    config = types.ModuleType("chromadb.config")
    config.Settings = None
    psycopg2 = types.ModuleType("psycopg2")
    connection = FakeConnection()
    psycopg2.connect = lambda dsn: connection
    for name, module in {
        "chromadb": chromadb,
        "chromadb.config": config,
        "psycopg2": psycopg2,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("POSTGRES_CONN", raising=False)
    for name in ("URL", "USER", "PASSWORD"):
        monkeypatch.setenv(f"POSTGRESQL_{name}", "test")
    monkeypatch.setenv("GMS_API_KEY", "test")
    monkeypatch.syspath_prepend(str(FASTAPI_DIR))
    monkeypatch.delitem(sys.modules, "database", raising=False)

    module = importlib.import_module("database")
    module.connection = connection
    module._schema_cache = {
        "stocks_master": [{"name": "per", "type": "numeric", "nullable": True}]
    }

    def answer_with(sql):
        message = types.SimpleNamespace(content=sql)
        completion = types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message)]
        )
        completions = types.SimpleNamespace(create=lambda **kwargs: completion)
        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions))
        monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: client)

    module.answer_with = answer_with
    yield module
    sys.modules.pop("database", None)


def test_search_runs_generated_read_query(database):
    sql = "SELECT sm.per FROM stocks_master sm LIMIT 2"
    database.answer_with(f"```sql\n{sql}\n```")

    results, metas = database.search_postgres("테슬라 PER")

    assert database.connection.executed[-1] == limited(sql)
    assert results == ["per: 250.1"]
    assert len(metas) == 1


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE stocks_master",
        "SELECT 1; DELETE FROM stocks_master",
        "WITH d AS (DELETE FROM stocks_master RETURNING *) SELECT * FROM d",
        "SELECT email FROM users",
    ],
)
def test_search_does_not_run_blocked_sql(database, sql):
    database.answer_with(sql)

    assert database.search_postgres("테슬라 PER") == ([], [])
    assert database.connection.executed == []


def test_search_does_not_run_sql_that_cannot_be_limited(database, monkeypatch):
    monkeypatch.setattr(database, "limit_rows", lambda sql, row_limit: None)
    database.answer_with("SELECT sm.per FROM stocks_master sm")

    assert database.search_postgres("테슬라 PER") == ([], [])
    assert database.connection.executed == []


def test_connection_is_read_only_with_timeout(database):
    connection = database.get_postgres_connection()

    assert connection.session == {"readonly": True, "autocommit": True}
    assert connection.executed == ["SET statement_timeout = 10000"]


def test_analysis_tables_exclude_service_tables(database):
    agents = importlib.import_module("prompts").AGENT_DATABASES
    for config in agents.values():
        assert set(config["postgres_tables"]) <= database.ANALYSIS_TABLES
    assert set(TABLES) <= database.ANALYSIS_TABLES
    service_tables = {
        "users",
        "user_credential",
        "user_session",
        "user_device",
        "user_oauth_account",
        "user_watchlist",
        "user_personas",
        "chat_messages",
        "chat_sessions",
        "notifications",
    }
    assert not service_tables & database.ANALYSIS_TABLES


@pytest.mark.parametrize("agent", ["민지", "희열", "테오", "지율", "덕수"])
def test_prompt_examples_run_for_every_agent(database, agent):
    """에이전트 목록에 stocks_master가 없어도 프롬프트가 안내하는 조인은 실행된다"""
    tables = importlib.import_module("prompts").AGENT_DATABASES[agent]["postgres_tables"]
    column = {"name": "ticker", "type": "text", "nullable": True}
    database._schema_cache = {table: [column] for table in tables}

    for sql in PROMPT_EXAMPLES:
        database.answer_with(sql)
        results, _ = database.search_postgres("테슬라 PER", postgres_tables=tables)
        assert results == ["per: 250.1"]
        assert database.connection.executed[-1] == limited(sql)


def test_search_blocks_cte_named_like_a_table_in_the_database(database):
    database._schema_cache["users"] = []
    sql = "WITH users AS (SELECT 1) SELECT * FROM users"
    database.answer_with(sql)

    assert database.search_postgres("테슬라 PER") == ([], [])
    assert database.connection.executed == []


def test_search_returns_at_most_top_k_rows(database):
    database.connection.rows = [(i,) for i in range(100)]
    database.answer_with("SELECT sm.per FROM stocks_master sm")

    results, metas = database.search_postgres("테슬라 PER", top_k=3)

    assert results == ["per: 0", "per: 1", "per: 2"]
    assert len(metas) == 3
    # 서버에도 같은 행 수만 요청한다
    assert database.connection.executed[-1] == limited(
        "SELECT sm.per FROM stocks_master sm", 3
    )


def test_connection_is_closed_when_setup_fails(database):
    database.connection.fail_session = True

    with pytest.raises(RuntimeError):
        database.get_postgres_connection()
    assert database.connection.closed
    assert database._postgres_conn is None
