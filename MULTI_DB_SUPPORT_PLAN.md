# MSSQL · PostgreSQL · MongoDB 지원 계획

현재 Anemometer는 MySQL 전용이다. 이 문서는 MSSQL, PostgreSQL, MongoDB를 추가로 지원하기 위한 계획이다. 코드는 아직 작성하지 않았다.

---

## 0. 범위: "지원"의 두 가지 의미

| | 의미 | 이 문서의 입장 |
|---|---|---|
| **A. 분석 대상 확장** | MSSQL·PostgreSQL·MongoDB 서버의 느린 쿼리를 수집해, 지금처럼 리포트·그래프·리뷰로 보여 준다 | **주목표** |
| **B. 저장소 교체** | Anemometer가 수집 결과를 저장하는 DB(현재 MySQL `slow_query_log`)를 다른 DBMS로 바꾼다 | 선택 사항. 비용이 크므로 필요할 때만 (6절) |

A를 하면 B는 필요 없다. 어떤 DBMS를 분석하든 수집 결과는 지금의 MySQL 저장소에 같은 형식으로 쌓으면 된다. 아래 계획은 이 전제(**저장소는 MySQL 유지**)를 따른다.

---

## 1. 현재 구조와 MySQL에 묶인 지점

```
[대상 MySQL] ─ 슬로우 로그 ─(pt-query-digest)→ [저장소 MySQL] ─→ Anemometer 웹
      ↑                                                            │
      └──────────── EXPLAIN / SHOW CREATE TABLE ───────────────────┘
```

| 영역 | MySQL 종속 내용 | 위치 | 대상 확장(A) 시 |
|---|---|---|---|
| 수집 | 슬로우 로그 + `pt-query-digest`(MySQL 로그 전용) | 외부 도구, `scripts/anemometer_collect.sh` | **DBMS별 수집기 새로 필요** |
| 대상 서버 조회 | `EXPLAIN`, `SHOW CREATE TABLE`, `SHOW TABLE STATUS`, DML→SELECT 변환(MySQL EXPLAIN 제약 대응) | `anemometer/explain.py`, `anemometer/sql/` | **DBMS별 구현 필요** |
| 체크섬 형식 | 16진수·숫자만 허용 | `controller.py` `_translate_checksum` | 수집기가 16진수로 맞추면 유지 |
| 소스 유형 분기 | `slow_query_log`, `performance_schema`, `performance_schema_history` 하드코딩 | `controller.py`, `model.py` | 유형 추가 |
| 화면 문구 | "Create Table Statements", SQL 문법 강조(`lang-sql`) | `templates/show_query.html` | DBMS별 문구 |
| 저장소 SQL | 백틱, `"문자열"`, `LIMIT`, `INFORMATION_SCHEMA`, `IF()`, `unix_timestamp()` | `report.py`, `model.py`, `conf/config.sample.py` | **변경 없음** (B일 때만 문제) |
| DB 드라이버 | PyMySQL | `db.py` | 대상 접속용 드라이버 추가 |

핵심: 리포트·그래프·리뷰 화면과 SQL 생성기(`report.py`)는 **저장소 형식에만 의존**한다. 따라서 수집기가 같은 형식으로 저장하면 화면은 대부분 그대로 쓸 수 있다.

---

## 2. 목표 구조

```
[MySQL]      ─ 슬로우 로그 ─(pt-query-digest)──┐
[PostgreSQL] ─ pg_stat_statements ─(수집기)────┤
[MSSQL]      ─ Query Store ─(수집기)───────────┼→ [저장소 MySQL: 공통 다이제스트 형식] ─→ 웹
[MongoDB]    ─ 프로파일러 ─(수집기)────────────┘                                        │
      ↑                                                                                │
      └──── DBMS별 어댑터: 실행계획 / 테이블(컬렉션) 정의 / 상태 ←───────────────────────┘
```

### 2.1 공통 다이제스트 형식 (저장소 스키마 유지)

`global_query_review`(쿼리별 1행, 리뷰 정보)와 `global_query_review_history`(쿼리 × 시간 구간 × 호스트별 집계)를 **DBMS 중립 형식**으로 쓴다. 스키마는 바꾸지 않는다. 각 수집기가 자기 통계를 이 컬럼에 맞춰 넣는다.

| 저장 컬럼 | 의미 | PostgreSQL | MSSQL (Query Store) | MongoDB (프로파일러) |
|---|---|---|---|---|
| `checksum` | 쿼리 식별자(16진수) | `queryid`(bigint) → 부호 없는 64비트 16진수 | `query_hash`(binary(8)) → 16진수 | `queryHash` (8.0+: `planCacheShapeHash`), 없으면 정규화한 명령 모양의 해시 |
| `fingerprint` | 정규화된 쿼리 | `query`(`$1` 치환된 문장) | `query_sql_text`(매개변수화된 문장) | 값을 `?`로 바꾼 명령 JSON (직접 구현) |
| `sample` | 실제 쿼리 예 | 없음 → fingerprint 사용 (선택: 로그에서 수집) | 없음 → fingerprint 사용 | `command` JSON |
| `hostname_max` / `db_max` / `user_max` | 출처 | 서버 / `datname` / `rolname` | 서버 / 데이터베이스 / (없음) | 서버 / `ns`의 DB / `user` |
| `ts_min` / `ts_max` | 집계 구간 | 수집 시점 사이 | 런타임 통계 구간 시작·끝 | 구간 내 첫·마지막 `ts` |
| `ts_cnt` | 실행 횟수 | `calls` 증가분 | `count_executions` | 항목 수 |
| `Query_time_sum` / `_max` | 실행 시간(초) | `total_exec_time` 증가분 / `max_exec_time` | `avg_duration`(µs)×횟수 / `max_duration` | `millis` 합 / 최대 |
| `Rows_sent_sum` | 반환 행 | `rows` 증가분 | `avg_rowcount`×횟수 | `nreturned` 합 |
| `Rows_examined_sum` | 읽은 양 | 해당 없음(NULL) | `avg_logical_io_reads`×횟수 (페이지 단위) | `docsExamined` 합 |
| `Full_scan_sum` | 전체 스캔 | 해당 없음 | 해당 없음 | `planSummary`가 `COLLSCAN`인 건수 |
| `Filesort_sum` | 정렬 | 해당 없음 | 해당 없음 | `hasSortStage` 건수 |

- 의미가 정확히 같지 않은 지표(예: MSSQL의 논리 읽기 페이지 수를 `Rows_examined`에)는 화면에서 DBMS별 라벨로 구분한다(3단계 4).
- 대응 지표가 없으면 NULL로 둔다. DBMS 고유 지표를 꼭 보관해야 하면 4단계에서 확장 테이블을 검토한다.

### 2.2 소스 유형과 데이터소스 설정

- 소스 유형(`source_type`)에 `postgresql`, `mssql`, `mongodb`를 추가한다. 저장 스키마가 `slow_query_log`와 같으므로 리포트 정의(`REPORTS`)도 같은 내용을 공유하고, 기본값(`REPORT_DEFAULTS` 등)만 유형별로 다르게 줄 수 있다. 유형별 기본값 구조는 이미 지원한다.
- 데이터소스는 지금처럼 **저장소** 접속 정보를 가진다. 대상 서버 접속 정보는 지금처럼 `PLUGINS["explain"]` 콜백이 이력 행을 보고 돌려준다. 이때 어떤 DBMS인지(`dbms`)도 함께 돌려주게 확장한다.

### 2.3 DBMS 어댑터 (`anemometer/sources/`)

대상 서버와 하는 일을 하나의 인터페이스로 묶는다. 현재 `explain.py`는 MySQL 어댑터가 된다.

| 기능 | MySQL (현재) | PostgreSQL | MSSQL | MongoDB |
|---|---|---|---|---|
| 접속 | PyMySQL | psycopg 3 | pyodbc (+ MS ODBC Driver 18), 대안 pymssql | pymongo |
| 실행계획 | `EXPLAIN` (DML은 SELECT로 변환) | `EXPLAIN` (실행하지 않음). 저장된 문장에 `$1`이 있으므로 16 이상은 `EXPLAIN (GENERIC_PLAN)`, 15 이하는 생략 | Query Store에 저장된 계획 XML 사용 (서버 접속 없이 가능), 또는 `SET SHOWPLAN_XML ON` | `explain` 명령(`queryPlanner`) |
| 정의 | `SHOW CREATE TABLE` | 카탈로그 조회로 구성 (`information_schema.columns`, `pg_indexes`) | 카탈로그 조회로 구성 (`sys.columns`, `sys.indexes`) | `listIndexes` 결과 |
| 상태 | `SHOW TABLE STATUS` | `pg_stat_user_tables`, `pg_total_relation_size` | `sys.dm_db_partition_stats` | `collStats` |
| 테이블 이름 추출 | 정규식 토크나이저 | 같은 토크나이저 재사용 (스키마 접두어 처리 보강) | 같음 (`[대괄호]` 처리 보강) | `ns`(db.collection)에서 바로 얻음 |
| 화면 문구 / 강조 | "Create Table Statements" / SQL | 같음 / SQL | 같음 / SQL | "Indexes" / JSON |

원칙:
- **어떤 경우에도 쿼리를 실제로 실행하지 않는다.** `EXPLAIN ANALYZE`, MongoDB `executionStats`, MSSQL 실제 실행 계획은 쓰지 않는다.
- 드라이버는 선택 설치로 둔다: `pip install anemometer[postgresql]`, `[mssql]`, `[mongodb]`. MySQL만 쓰는 사용자는 지금과 같다.

### 2.4 수집기 (`anemometer/collectors/`, 명령 `anemometer-collect`)

MySQL은 슬로우 로그 파일을 대상 서버에서 처리하지만, 나머지는 **통계 뷰를 원격으로 읽어** 저장소에 쓴다. 그래서 하나의 수집 명령을 cron 등으로 주기 실행하는 방식으로 통일한다.

| DBMS | 원천 | 방식 | 주의 |
|---|---|---|---|
| PostgreSQL | `pg_stat_statements` 확장 | 주기마다 스냅샷을 떠서 **직전 스냅샷과의 차이**를 한 구간으로 저장 | 누적 카운터라 통계 리셋·재시작 감지 필요. 12 이하는 컬럼명이 다름(`total_time`). 수집기 상태(직전 스냅샷) 저장 위치 필요 |
| MSSQL | Query Store (`sys.query_store_runtime_stats` 등) | 이미 **시간 구간별 통계**라 차이 계산 없이 구간 단위로 옮김. 마지막으로 가져온 구간 이후만 읽음 | 2016 이상. 데이터베이스마다 따로 켜져 있어 DB 목록을 돌며 수집. 2022부터 새 DB는 기본 활성. 꺼진 서버는 `sys.dm_exec_query_stats` 차이 계산으로 대체 |
| MongoDB | 데이터베이스 프로파일러 (`system.profile`, 느린 작업만 기록) | 마지막으로 읽은 시각 이후 항목을 쿼리 모양별·구간별로 집계 | 프로파일러는 부하가 있고 기록 크기가 제한된 컬렉션이라 수집 주기가 길면 유실. 대안: 4.4 이상의 JSON 형식 로그에서 "Slow query" 항목 파싱 |

공통 요구사항: 시각은 UTC로 저장, 같은 구간을 두 번 넣지 않기(재실행 안전), 실패 시 다음 실행에서 이어 받기.

---

## 3. 단계별 계획

의존 순서와 위험도 순으로 진행한다. 각 단계는 테스트를 통과해야 끝난다.

### 1단계. 공통 기반 (MySQL 동작 변화 없음)
- 어댑터 인터페이스를 만들고 현재 `explain.py`를 MySQL 어댑터로 옮긴다.
- 소스 유형 분기(`controller.py`, `model.py`)를 표 기반으로 바꿔 새 유형을 추가할 자리를 만든다.
- `explain` 콜백 반환값에 `dbms` 추가(없으면 `mysql`).
- 화면 문구·문법 강조를 어댑터가 정하도록 템플릿에 변수 추가.
- 선택 설치용 의존성 그룹 정의.
- **완료 기준**: 기존 테스트 521건(PHP 원본과 비교하는 기준 데이터 포함)이 그대로 통과. MySQL 화면 출력이 바뀌지 않음.

### 2단계. PostgreSQL
SQL 계열이고 표준 통계 확장이 있어 가장 먼저 한다.
- 수집기: `pg_stat_statements` 스냅샷 차이 → 공통 형식.
- 어댑터: 실행계획(16 이상), 테이블 정의·상태.
- 테스트 환경: `tools/test_postgres.sh` (Docker `postgres`, `pg_stat_statements` 사전 로드).
- **완료 기준**: 부하를 준 뒤 수집하면 리포트·그래프·쿼리 상세에 나타나고, 실행계획과 테이블 정의가 보임. 카운터 리셋 후에도 음수 값이 생기지 않음.

### 3단계. MSSQL
Query Store가 구간 통계를 주므로 수집은 단순하지만, 드라이버 설치(ODBC)가 까다롭다.
- 수집기: Query Store 구간 통계 → 공통 형식 (DB별 반복).
- 어댑터: Query Store 계획 XML 표시, 테이블 정의·상태.
- 테스트 환경: `tools/test_mssql.sh` (Docker `mcr.microsoft.com/mssql/server`).
- **완료 기준**: 2단계와 같음. Query Store가 꺼진 DB는 건너뛰고 경고를 남김.

### 4단계. MongoDB
SQL이 아니어서 정규화·표시를 따로 만들어야 하므로 마지막에 한다.
- fingerprint 정규화기: 명령 JSON의 값을 `?`로 바꾸고 키 순서를 고정.
- 수집기: 프로파일러 항목 집계 → 공통 형식.
- 어댑터: `explain`, 인덱스 목록, 컬렉션 통계. 화면은 JSON 강조.
- 테스트 환경: `tools/test_mongodb.sh` (Docker `mongo`).
- **완료 기준**: 2단계와 같음. 같은 모양의 쿼리가 값만 달라도 하나의 checksum으로 묶임.

### 5단계. 화면 다듬기
- DBMS별 지표 라벨(예: MongoDB의 `Rows_examined`는 "Docs examined"로 표시).
- 소스 유형별 리포트·그래프 기본 컬럼.
- 필요하면 DBMS 고유 지표용 확장 테이블.

| 단계 | 내용 | 선행 | 새 의존성 |
|---:|---|---|---|
| 1 | 공통 기반 | — | — |
| 2 | PostgreSQL | 1 | psycopg |
| 3 | MSSQL | 1 | pyodbc (+ ODBC 드라이버) |
| 4 | MongoDB | 1 | pymongo |
| 5 | 화면 다듬기 | 2~4 중 하나 이상 | — |

2~4단계는 서로 독립이라 순서를 바꾸거나 병렬로 진행할 수 있다.

---

## 4. 테스트 전략

- **수집기 단위 테스트(DB 없이)**: 각 통계 뷰의 결과 행을 픽스처로 저장해 두고, 공통 형식으로 바뀐 결과를 비교한다. 카운터 리셋, 구간 경계, 중복 수집 같은 경계 상황을 여기서 다룬다.
- **통합 테스트(DB 필요)**: DBMS별 Docker 스크립트로 서버를 띄우고, 정해진 부하를 준 뒤 수집 → 웹 화면까지 확인한다. 지금의 MySQL 테스트처럼 환경 변수가 없으면 건너뛴다.
- **회귀**: MySQL 경로는 PHP 원본과 비교하는 기존 기준 데이터 테스트로 계속 확인한다.

---

## 5. 운영 고려사항

| 항목 | PostgreSQL | MSSQL | MongoDB |
|---|---|---|---|
| 서버 설정 | `shared_preload_libraries`에 `pg_stat_statements` (재시작 필요) | Query Store 활성화 (DB별) | 프로파일러 수준 1 + `slowms` 설정 |
| 수집 계정 권한 | `pg_read_all_stats` | `VIEW DATABASE STATE` (실행계획 조회는 `SHOWPLAN`) | 프로파일러 읽기·`explain` 가능한 역할 (예: `clusterMonitor` + 대상 DB 읽기) |
| 부하 | 낮음 | 낮음 | 프로파일러 사용 시 쓰기 부하 있음 |
| 민감정보 | 저장 문장이 매개변수화되어 리터럴 없음 | 같음 | `command`에 실제 값이 들어감 → 샘플 저장 여부 결정 필요 |

공통: 대상 서버마다 Anemometer(또는 수집기)가 네트워크로 접속할 수 있어야 한다. MySQL 방식처럼 대상 서버에서 로그 파일을 처리할 필요는 없다.

---

## 6. 선택 사항: 저장소 DB 교체 (B)

저장소를 PostgreSQL이나 MSSQL로 바꾸려면 다음이 모두 필요하다. **수요가 분명할 때만 진행**하기를 권한다.

- SQL 생성기(`report.py`)를 방언별로 분리: 식별자 따옴표(백틱 / `"` / `[]`), 문자열 따옴표(현재 `"값"`은 MySQL에서만 문자열), `LIMIT`/`TOP`/`OFFSET FETCH`, `IF()`→`CASE WHEN`.
- 설정의 커스텀 필드(`unix_timestamp`, `DATE`, `substring` 등)를 방언별로 작성.
- **사용자가 직접 쓰는 원시 SQL 칸**(where, group, having, order)과 저장된 즐겨찾기 링크는 저장소 방언에 묶여 있어 그대로 옮겨지지 않는다.
- `install.sql`을 DBMS별로, `pt-query-digest --review/--history`는 MySQL에만 쓸 수 있어 MySQL 수집 경로도 바뀐다.
- MongoDB를 저장소로 쓰는 것은 리포트 엔진(SQL 생성)을 집계 파이프라인으로 새로 써야 하므로 사실상 별도 제품이라 제외한다.

---

## 진행 상황

7절 결정에 따라 순서는 MongoDB → MSSQL → PostgreSQL로 진행한다(3절의 단계 번호 순서와 다름).

- [x] 선행: 화면 출력 HTML 이스케이프
- [x] 1단계 공통 기반: 대상 서버 어댑터(`anemometer/explain.py`, `anemometer/sources/`), 소스 유형(`anemometer/source_types.py`), 수집기 공통부와 `anemometer-collect`(`anemometer/collectors/`)
- [x] MongoDB: 프로파일러 수집기, explain·인덱스·컬렉션 상태 어댑터
- [x] MSSQL: Query Store 수집기, 실행계획(Query Store 계획 XML)·정의·크기 어댑터. SQL Server 2022 실서버 통합 테스트 통과 (Docker Desktop 업그레이드 후 실행)
- [x] PostgreSQL: `pg_stat_statements` 스냅숏 차이 수집기, `EXPLAIN (GENERIC_PLAN)`·정의·통계 어댑터 (PostgreSQL 16으로 검증)
- [x] 화면 다듬기: 소스 유형별 리포트 머리글(예: MongoDB `Rows_examined` → `Docs_examined`, MSSQL → `Logical_reads`)과 샘플 설정의 유형별 기본 컬럼

구현하면서 바꾼 점:
- 시각은 UTC가 아니라 **수집기 설정의 시간대(기본: 현지 시각)** 로 저장한다. 기존 MySQL 데이터와 화면의 상대 날짜가 현지 시각 기준이기 때문이다.
- MongoDB 체크섬은 `queryHash`를 쓰지 않고 네임스페이스와 쿼리 모양으로 직접 만든다. `queryHash`는 컬렉션이 달라도 같은 값이 나온다.
- MongoDB 쓰기 작업의 영향 문서 수는 `Rows_affected` 컬럼에 저장한다.
- MSSQL 드라이버는 pyodbc 대신 pymssql을 쓴다. 운영체제에 ODBC 드라이버를 따로 설치하지 않아도 되기 때문이다.
- MSSQL·PostgreSQL 체크섬은 DB 이름과 `query_hash`/`queryid`로 만든다. 같은 문장이 여러 DB에 있으면 저장 키가 겹치기 때문이다.
- MSSQL `fingerprint`·`sample`은 Query Store 문장 앞의 매개변수 선언(`(@p1 int, ...)`)을 뗀 문장으로 저장한다. 목록의 snippet이 선언부터 보이지 않게 하기 위해서다. 실행계획은 선언을 떼어 낸 문장이 같은 Query Store 문장을 찾아 보여 준다.
- PostgreSQL의 최대·최소 실행 시간은 리셋 이후 누적값이라 구간 값으로 쓸 수 없어 저장하지 않는다. 첫 수집은 기준 스냅숏만 남긴다.
- Anemometer가 대상 서버에 실행하는 쿼리에는 `/* anemometer */` 표시를 달고, 수집할 때 제외한다.
- 원본 포크에서 꺼져 있던 쿼리 상세 화면의 실행계획 표시는 `PLUGINS["show_explain"]`으로 켤 수 있게 했다(기본 꺼짐).

## 7. 착수 전에 정할 사항

1. **범위**: A(분석 대상 확장)만
2. **우선순위**: 세 DBMS 중 실제로 가장 먼저 필요한 것. 문서는 MongoDB → MSSQL → PostgreSQL  순을 제안한다.
3. **대상 버전**: PostgreSQL(실행계획은 16 이상에서만 가능), MSSQL(2016 이상, Query Store 사용 가능 여부), MongoDB(4.2 이상 `queryHash`, 4.4 이상 JSON 로그).
4. **서버 설정 변경 가능 여부**: `pg_stat_statements` 사전 로드(재시작), Query Store 활성화, MongoDB 프로파일러 활성화를 운영 서버에 적용 가능.
5. **접속 허용**: 실행계획·정의를 보기 위해 웹 서버에서 각 대상 서버로 접속해도 되는지 가능 (안 되면 수집 데이터만 표시).
6. **MongoDB 샘플**: 실제 값이 포함된 명령을 저장.
7. **보안 수정 선행 여부**: 새 DBMS는 화면에 표시할 외부 텍스트(특히 MongoDB 명령 JSON)를 늘린다. 현재 템플릿에 HTML 이스케이프가 없으므로, 이 작업 전에 이스케이프를 먼저 적용.
