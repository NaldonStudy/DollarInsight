"""
모델이 만든 SQL을 실행하기 전에 검사하는 모듈

PostgreSQL의 실제 파서(pglast)로 구문 트리를 만들고, 허용한 노드만으로 이루어진 조회문
하나일 때만 통과시킨다. 모르는 노드, 파싱 실패, pglast가 없는 환경은 모두 막는다.

이 검사는 피해 범위를 줄이는 장치다. 근본 방어는 허용 테이블에만 SELECT 권한이 있는
읽기 전용 DB 계정이다.

알려진 한계:
- PostgreSQL은 별칭.이름 에 해당하는 컬럼이 없으면 이름(행 전체) 함수 호출로 해석한다.
  컬럼 목록을 모르므로 pg_로 시작하는 이름과 행 하나를 받을 수 있는 내장 함수 이름만
  막는다. 행을 받는 사용자 정의 함수가 DB에 있으면 컬럼으로 보고 통과시킨다.
- 결과의 행 수는 limit_rows로 제한하지만 행 하나의 크기와 계산량은 제한하지 않는다.
  오래 걸리는 문장은 연결에 건 실행 시간 제한(database.STATEMENT_TIMEOUT_MS)이 끊는다.
"""

try:
    from pglast import parse_sql
    from pglast.ast import Node
    from pglast.parser import scan
except ImportError:  # 파서가 없으면 검사할 수 없으므로 모든 SQL을 막는다
    parse_sql = None

# 파서와 트리 순회가 지나치게 깊어지지 않게 하는 길이 제한
MAX_SQL_LENGTH = 10000

_ALLOWED_NODES = frozenset(
    """
    SelectStmt ResTarget ColumnRef A_Star A_Const Integer Float Boolean String
    RangeVar RangeSubselect JoinExpr Alias WithClause CommonTableExpr
    A_Expr BoolExpr NullTest BooleanTest SubLink CaseExpr CaseWhen CoalesceExpr
    MinMaxExpr A_ArrayExpr RowExpr A_Indirection A_Indices TypeCast TypeName
    FuncCall SQLValueFunction WindowDef SortBy GroupingSet GroupingFunc
    """.split()
)

# 조회에 흔히 쓰는 내장 함수. 모두 값을 계산하기만 한다.
# 문자열을 SQL로 실행하거나 서버 상태, 파일, 설정에 접근하는 함수는 넣지 않는다.
# 분석에 쓸 일이 드문 repeat, lpad, rpad도 뺐다. 큰 결과를 막는 장치는 아니다. string_agg나
# || 로도 큰 값을 만들 수 있고, 실제 방어는 행 수 제한과 실행 시간 제한이다.
ALLOWED_FUNCTIONS = frozenset(
    """
    count sum avg min max stddev stddev_pop stddev_samp variance var_pop var_samp
    corr percentile_cont percentile_disc mode string_agg array_agg bool_and bool_or
    row_number rank dense_rank percent_rank cume_dist ntile lag lead
    first_value last_value nth_value
    abs ceil ceiling floor round trunc sign mod pow power sqrt exp ln log width_bucket
    lower upper initcap length char_length btrim ltrim rtrim substring substr
    left right strpos replace split_part concat concat_ws starts_with regexp_replace
    now date date_trunc date_part age make_date to_char to_date to_timestamp to_number
    """.split()
)

# 별칭.이름 으로 적으면 행 전체를 인자로 받을 수 있는 내장 함수와, 컬럼 이름일 리 없는 서버
# 정보 함수. pg_로 시작하는 이름은 따로 막는다.
# ALLOWED_FUNCTIONS에 있는 함수는 직접 불러도 되므로 넣지 않는다.
_ROW_FUNCTIONS = frozenset(
    """
    row_to_json to_json to_jsonb json_agg jsonb_agg json_agg_strict jsonb_agg_strict
    json_build_array jsonb_build_array json_build_object jsonb_build_object
    quote_literal quote_ident quote_nullable format num_nulls num_nonnulls any_value
    record_out record_send hash_record txid_current version
    """.split()
)

# EXTRACT(... FROM ...), AT TIME ZONE처럼 전용 문법으로 쓴 호출 (파서가 pg_catalog를 붙인다)
_ALLOWED_SYNTAX_FUNCTIONS = frozenset(
    "extract substring btrim ltrim rtrim position overlay timezone".split()
)

_ALLOWED_TYPES = frozenset(
    """
    int2 int4 int8 float4 float8 numeric text varchar bpchar bool
    date time timetz timestamp timestamptz interval
    """.split()
)

_ALLOWED_OPERATORS = frozenset(
    """
    = <> < > <= >= + - * / % ^ || ~ ~* !~ !~* ~~ !~~ ~~* !~~*
    """.split()
)
_BETWEEN_KINDS = frozenset(
    """
    AEXPR_BETWEEN AEXPR_NOT_BETWEEN AEXPR_BETWEEN_SYM AEXPR_NOT_BETWEEN_SYM
    """.split()
)

# current_user, session_user 등은 막고 날짜와 시간만 허용한다
_ALLOWED_VALUE_KEYWORDS = (
    "SVFOP_CURRENT_DATE",
    "SVFOP_CURRENT_TIME",
    "SVFOP_LOCALTIME",
)


class _Problem(Exception):
    """실행하면 안 되는 이유"""


def _names(strings):
    return [string.sval for string in strings]


class _Checker:
    def __init__(self, allowed_tables, existing_tables):
        self.allowed_tables = frozenset(allowed_tables)
        self.existing_tables = self.allowed_tables | frozenset(existing_tables)

    def check(self, value, ctes):
        """트리를 끝까지 순회한다. ctes는 이 위치에서 쓸 수 있는 WITH 이름"""
        if isinstance(value, (tuple, list)):
            for item in value:
                self.check(item, ctes)
            return
        if not isinstance(value, Node):
            return  # 숫자, 문자열, 열거형 같은 속성 값

        kind = type(value).__name__
        if kind not in _ALLOWED_NODES:
            raise _Problem(f"허용하지 않는 구문: {kind}")
        special_check = getattr(self, f"_check_{kind}", None)
        if special_check:
            ctes = special_check(value, ctes) or ctes
        for attribute in value:
            if kind == "SelectStmt" and attribute == "withClause":
                continue  # _check_SelectStmt에서 범위를 따져 이미 확인했다
            self.check(getattr(value, attribute), ctes)

    def _check_SelectStmt(self, node, ctes):
        if node.intoClause:
            raise _Problem("SELECT INTO")
        if node.lockingClause:
            raise _Problem("행 잠금(FOR ...)")
        if not node.withClause:
            return ctes
        if node.withClause.recursive:
            raise _Problem("WITH RECURSIVE")
        for cte in node.withClause.ctes:
            if cte.ctename in self.existing_tables:
                raise _Problem(f"실제 테이블과 이름이 같은 WITH: {cte.ctename}")
            # 자기 본문에서는 보이지 않고, 뒤에 오는 WITH와 이 문장에서만 보인다
            self.check(cte, ctes)
            ctes = ctes | {cte.ctename}
        return ctes

    def _check_RangeVar(self, node, ctes):
        if node.catalogname or node.schemaname not in (None, "public"):
            raise _Problem(f"허용하지 않는 스키마: {node.schemaname}")
        if node.relname in self.allowed_tables:
            return
        if node.schemaname or node.relname not in ctes:
            raise _Problem(f"허용하지 않는 테이블: {node.relname}")

    def _check_ColumnRef(self, node, ctes):
        if len(node.fields) > 2:
            raise _Problem("스키마까지 적은 컬럼")
        if len(node.fields) == 2 and type(node.fields[1]).__name__ == "String":
            name = node.fields[1].sval
            if name.startswith("pg_") or name in _ROW_FUNCTIONS:
                raise _Problem(f"함수로 해석될 수 있는 컬럼: {name}")

    def _check_FuncCall(self, node, ctes):
        names = _names(node.funcname)
        if node.funcformat.name == "COERCE_SQL_SYNTAX":
            is_allowed = names[-1] in _ALLOWED_SYNTAX_FUNCTIONS
        else:
            is_allowed = len(names) == 1 and names[0] in ALLOWED_FUNCTIONS
        if not is_allowed:
            raise _Problem(f"허용하지 않는 함수: {'.'.join(names)}")

    def _check_A_Indirection(self, node, ctes):
        # (값).이름 은 함수 호출로 해석될 수 있다. 배열 첨자만 허용한다.
        if any(type(part).__name__ != "A_Indices" for part in node.indirection):
            raise _Problem("식에 붙은 .이름")

    def _check_SQLValueFunction(self, node, ctes):
        if not node.op.name.startswith(_ALLOWED_VALUE_KEYWORDS):
            raise _Problem(f"허용하지 않는 값: {node.op.name}")

    def _check_TypeName(self, node, ctes):
        names = _names(node.names)
        has_known_schema = len(names) == 1 or names[:-1] == ["pg_catalog"]
        if not has_known_schema or names[-1] not in _ALLOWED_TYPES:
            raise _Problem(f"허용하지 않는 형식: {'.'.join(names)}")

    def _check_A_Expr(self, node, ctes):
        if node.kind.name not in _BETWEEN_KINDS:
            self._check_operator(node.name)

    def _check_SubLink(self, node, ctes):
        if node.operName:  # IN (SELECT ...)과 EXISTS에는 연산자 이름이 없다
            self._check_operator(node.operName)

    def _check_SortBy(self, node, ctes):
        if node.useOp:  # ORDER BY ... USING 연산자
            self._check_operator(node.useOp)

    def _check_operator(self, operator):
        names = _names(operator)
        if len(names) != 1 or names[0] not in _ALLOWED_OPERATORS:
            raise _Problem(f"허용하지 않는 연산자: {'.'.join(names)}")

    def _check_String(self, node, ctes):
        # standard_conforming_strings가 off인 서버에서는 문자열 경계가 달라진다
        if "\\" in node.sval:
            raise _Problem("문자열에 백슬래시 포함")


def _has_unicode_escape(sql):
    """U&"...", U&'...', UESCAPE가 있는지 확인한다. 이스케이프 문자는 구문 트리에 남지 않는다"""
    return any(token.name in ("UIDENT", "USCONST", "UESCAPE") for token in scan(sql))


def find_sql_problem(sql, allowed_tables, existing_tables=()):
    """
    실행하면 안 되는 이유를 돌려준다. 문제가 없으면 None

    Args:
        sql: 검사할 SQL
        allowed_tables: 조회를 허용하는 테이블 이름 (public 스키마). 비어 있으면 막는다
        existing_tables: DB에 있는 테이블 이름. WITH 이름이 이 이름을 가리면 막는다
    """
    if parse_sql is None:
        return "SQL 파서(pglast)를 불러올 수 없음"
    if not allowed_tables:
        return "허용 테이블 목록이 없음"

    try:
        if len(sql) > MAX_SQL_LENGTH or "\0" in sql:
            return "너무 길거나 해석할 수 없는 문자 포함"
        if _has_unicode_escape(sql):
            return "유니코드 이스케이프"
        statements = parse_sql(sql)
        if len(statements) != 1:
            return "문장이 하나가 아님"
        statement = statements[0].stmt
        if type(statement).__name__ != "SelectStmt":
            return "조회문이 아님"
        _Checker(allowed_tables, existing_tables).check(statement, frozenset())
    except _Problem as problem:
        return str(problem)
    except Exception as error:  # 문법 오류를 포함해 판단할 수 없으면 막는다
        return f"해석할 수 없음 ({type(error).__name__})"
    return None


def limit_rows(sql, row_limit):
    """
    find_sql_problem을 통과한 문장을 감싸, 서버가 돌려주는 행 수를 row_limit으로 제한한다.
    감싼 문장의 문법이 틀리거나 안쪽이 원문과 다르면 None을 돌려준다.
    """
    try:
        original = parse_sql(sql)
        body = sql
        for token in reversed(scan(sql)):
            if token.name == "ASCII_59":  # 문장 끝의 세미콜론 (문자열과 주석 속은 제외)
                body = f"{body[:token.start]} {body[token.end + 1:]}"
        # 원문이 줄 주석으로 끝나도 닫는 괄호가 주석에 들어가지 않게 줄을 바꾼다
        limited = f"SELECT * FROM (\n{body}\n) AS q LIMIT {int(row_limit)}"
        statements = parse_sql(limited)
        if len(original) != 1 or len(statements) != 1:
            return None
        # pglast의 노드 비교는 원문에서의 위치를 무시한다
        if statements[0].stmt.fromClause[0].subquery != original[0].stmt:
            return None
        return limited
    except Exception:  # pglast가 없는 경우를 포함해 확인할 수 없으면 실행하지 않는다
        return None
