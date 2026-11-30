SlowQuery
=========

MySQL 슬로 쿼리 로그를 보는 웹 화면이다.
[pt-query-digest](https://docs.percona.com/percona-toolkit/pt-query-digest.html)가
MySQL에 저장한 쿼리 요약(digest)을 검색 가능한 표와 그래프로 보여 주고, 쿼리마다
리뷰를 남길 수 있다. MongoDB, PostgreSQL, SQL Server의 쿼리 통계도 같은 화면에서
볼 수 있다.

PHP로 된 [Box Anemometer](https://github.com/box/Anemometer)를 Python으로 옮긴
것이다. 이식 방법과 검증 결과는 [PORTING_RESULT.md](PORTING_RESULT.md)에 있다.

## 화면

데이터소스 종류별 리포트 화면(Table Search)이다. 작은 예제 부하를 돌려 수집했다.
표 머리글은 DBMS에 맞춰 바뀐다. MongoDB는 행(row) 대신 문서(document) 수를 보여
주고(`Docs_examined_sum` 등), SQL Server는 논리 읽기 수를 `Logical_reads_sum`으로
보여 준다.

| MySQL (pt-query-digest) | MongoDB |
|---|---|
| [![MySQL](docs/screenshots/mysql.png)](docs/screenshots/mysql.png) | [![MongoDB](docs/screenshots/mongodb.png)](docs/screenshots/mongodb.png) |
| **PostgreSQL** | **SQL Server** |
| [![PostgreSQL](docs/screenshots/postgresql.png)](docs/screenshots/postgresql.png) | [![SQL Server](docs/screenshots/mssql.png)](docs/screenshots/mssql.png) |

## 구성

```
슬로 쿼리 로그 --(pt-query-digest)--> MySQL "slow_query_log" DB --> SlowQuery
```

SlowQuery는 요약을 읽고 리뷰 내용을 덧붙이기만 한다. 요약을 만드는 일은
`pt-query-digest`가 하며, 보통 cron으로 주기적으로 돌린다.

## 설치

[릴리스](https://github.com/bylee5/slowquery/releases)에서 설치 패키지를 받을 수 있다.
패키지로 설치해도 저장용 데이터베이스(아래 1번)와 슬로 쿼리 수집(2번)은 따로 준비한다.

| 패키지 | 대상 | 설치 위치와 실행 |
|---|---|---|
| `slowquery-<버전>-1.amzn2023.x86_64.rpm` | Amazon Linux 2023 (x86_64) | 아래 "RPM" 참고 |
| `slowquery-<버전>-x64.msi` | Windows 10/11, Windows Server (x64) | 아래 "MSI" 참고 |

**RPM** (`sudo dnf install ./slowquery-*.rpm`)

- 앱과 전용 Python 가상환경(DB 드라이버, gunicorn 포함)이 `/opt/slowquery`에 설치된다.
- 설정은 `/etc/slowquery/config.py`, 실행 옵션(주소, 시간대 등)은 `/etc/sysconfig/slowquery`에서 바꾼다.
- 웹: `sudo systemctl enable --now slowquery` (기본 `127.0.0.1:8080`)
- MongoDB·PostgreSQL·SQL Server 수집기: `sudo systemctl enable --now slowquery-collect.timer` (1분마다)

**MSI**

- Python이 함께 들어 있어 따로 설치할 필요가 없다. `C:\Program Files\SlowQuery`에 설치되고
  `bin` 폴더가 PATH에 추가된다.
- `C:\Program Files\SlowQuery\conf\config.sample.py`를 `%ProgramData%\SlowQuery\config.py`로
  복사해 고친다.
- 웹: `slowquery-web` (기본 `127.0.0.1:8080`, 환경 변수 `SLOWQUERY_LISTEN`으로 변경)
- 수집기: `slowquery-collect` 를 작업 스케줄러에 등록해 주기적으로 실행한다.
- 서명하지 않은 설치 파일이라 Windows SmartScreen 경고가 나올 수 있다.

패키지를 직접 만들려면 `tools/build_rpm.sh`(Docker 필요), `tools/build_msi.ps1`(Python 3.13 필요)을
실행한다. 결과물은 `dist/`에 생긴다.

### 1. 저장용 데이터베이스

```sh
mysql -h db.example.com < install.sql
mysql -h db.example.com -e "CREATE USER 'slowquery'@'%' IDENTIFIED BY '...';
  GRANT ALL ON slow_query_log.* TO 'slowquery'@'%';"
```

체크섬은 `CHAR(32)`로 저장한다(Percona Toolkit 3.x 형식). MySQL 5.6
`performance_schema`를 소스로 쓰려면 `mysql56-install.sql`을 본다.

### 2. 슬로 쿼리 요약 수집

```sh
pt-query-digest --user=slowquery --password=... \
  --review  h=db.example.com,D=slow_query_log,t=global_query_review \
  --history h=db.example.com,D=slow_query_log,t=global_query_review_history \
  --no-report --limit=0% \
  --filter=" \$event->{Bytes} = length(\$event->{arg}) and \$event->{hostname}=\"$HOSTNAME\"" \
  /var/lib/mysql/db.example.com-slow.log
```

`scripts/slowquery_collect.sh`는 이 과정을 cron용으로 묶은 스크립트다. 정해진
시간 동안 슬로 로그를 켰다가 요약하고 다시 끈다(사용법은 스크립트 머리말 참고).

### 다른 DBMS: MongoDB, PostgreSQL, SQL Server

수집기(collector)가 각 DBMS의 자체 통계를 읽어 같은 테이블 형식으로 저장한다.
그래서 리포트와 리뷰 기능을 그대로 쓸 수 있다(계획과 진행 상황:
[MULTI_DB_SUPPORT_PLAN.md](MULTI_DB_SUPPORT_PLAN.md)).

| DBMS | 통계 출처 | 서버 설정 | 드라이버 extra |
|---|---|---|---|
| MongoDB | 데이터베이스 프로파일러 | `db.setProfilingLevel(1, {slowms: 100})` | `mongodb` |
| PostgreSQL | `pg_stat_statements` | `shared_preload_libraries = 'pg_stat_statements'`, `CREATE EXTENSION pg_stat_statements` | `postgresql` |
| SQL Server 2016 이상 | Query Store | `ALTER DATABASE ... SET QUERY_STORE = ON` | `mssql` |

1. 소스마다 리뷰 테이블을 만들고(`install.sql`, 예: `pg_query_log` 데이터베이스),
   `source_type`을 DBMS 이름(`mongodb`, `postgresql`, `mssql`)으로 지정한
   데이터소스를 추가한다.
2. 드라이버를 설치하고(`pip install -e ".[postgresql]"` 등) `COLLECTORS` 항목을
   추가한 뒤(`conf/config.sample.py`와 `slowquery/collectors/<dbms>.py`의
   설명 참고) `slowquery-collect`를 주기적으로 실행한다. 예를 들어 cron으로 1분마다
   돌린다.
3. 쿼리 상세 화면에 실행계획, 테이블·컬렉션 정의, 통계를 보여 주려면
   `PLUGINS["explain"]`이 `"dbms"` 키를 포함한 접속 정보를 돌려주게 하고
   `PLUGINS["show_explain"] = True`로 설정한다. 쿼리를 실제로 실행하지는 않는다.
   MongoDB는 `queryPlanner`, PostgreSQL 16 이상은 `EXPLAIN (GENERIC_PLAN)`,
   SQL Server는 Query Store에 저장된 계획을 쓴다.

### 3. 웹 애플리케이션 실행

```sh
python -m venv .venv
.venv/bin/pip install -e .                 # Windows: .venv\Scripts\pip
cp conf/config.sample.py conf/config.py    # 복사한 뒤 수정
export SLOWQUERY_SECRET_KEY=...           # 세션 쿠키 서명 키
.venv/bin/flask --app "slowquery.web:create_app()" run
```

운영 환경에서는 WSGI 서버를 쓴다. 예: `gunicorn "slowquery.web:create_app()"`
(Linux), `waitress-serve --call slowquery.web:create_app` (Windows).

환경 변수:

| 변수 | 의미 |
|---|---|
| `SLOWQUERY_CONFIG` | 설정 파일 (기본값 `conf/config.py`) |
| `SLOWQUERY_SECRET_KEY` | 세션 서명 키 |
| `SLOWQUERY_TIMEZONE` | 그래프에 쓰는 시간대 (기본값: 서버 현지 시간) |
| `SLOWQUERY_STATIC_DIR` | `js/`, `css/`, `img/`가 있는 디렉터리 (기본값: 이 저장소) |

URL은 PHP 버전과 같은 `/index.php?action=report&datasource=...` 형식이라 기존
북마크를 그대로 쓸 수 있다.

## 개발

```sh
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest                           # MySQL 테스트는 건너뜀
tools/test_mysql.sh start                  # Docker로 임시 MySQL 5.7 실행
export SLOWQUERY_TEST_MYSQL=root:test@127.0.0.1:33306
.venv/bin/pytest                           # 전체 테스트
tools/test_mysql.sh stop                   # 컨테이너와 데이터 삭제
tools/test_mongodb.sh start                # MongoDB 테스트: SLOWQUERY_TEST_MONGODB
tools/test_postgres.sh start               # PostgreSQL 테스트: SLOWQUERY_TEST_POSTGRES
tools/test_mssql.sh start                  # SQL Server 테스트: SLOWQUERY_TEST_MSSQL
```

`tools/load_demo_data.py`는 화면을 직접 써 볼 수 있도록 테스트 서버에 일주일 치
가짜 요약 데이터를 넣는다(`conf/config.py`가 33306 포트를 보게 설정).

많은 테스트가 PHP 원본에서 기록한 출력(`tests/golden/*.json`)과 결과를 비교한다.
PHP 애플리케이션의 페이지 전체를 비교하는 테스트도 있다(`tests/test_e2e.py`).

### 디렉터리 구조

| 경로 | 내용 |
|---|---|
| `slowquery/web.py` | Flask 앱, 라우팅(`?action=`) |
| `slowquery/controller.py` | 각 동작: 리포트, 그래프 검색, 쿼리 상세, 리뷰 |
| `slowquery/report.py` | 검색 폼 값으로 집계 SQL 생성 |
| `slowquery/model.py` | 데이터소스 설정, 리뷰 테이블 접근, 플러그인 |
| `slowquery/explain.py`, `slowquery/sources/` | 쿼리가 실행된 서버에서 실행계획·테이블 정의·통계 조회 (DBMS별 어댑터) |
| `slowquery/collectors/` | MongoDB·PostgreSQL·SQL Server 통계 수집기와 `slowquery-collect` 명령 |
| `slowquery/source_types.py` | 소스 유형별 차이 (표 머리글, 코드 강조 언어 등) |
| `slowquery/views.py`, `slowquery/templates/` | 화면 렌더링 |
| `slowquery/config.py`, `conf/config.sample.py` | 설정 |
| `slowquery/db.py`, `slowquery/request_vars.py`, `slowquery/sql/`, `slowquery/util/` | 보조 모듈 |
| `slowquery/mongo.py`, `slowquery/postgres.py`, `slowquery/mssql.py` | DBMS별 접속·공통 함수 |
| `js/`, `css/`, `img/` | 프런트엔드 파일 (PHP 버전 그대로) |

## 알려진 문제

PHP 버전에서 물려받았고 이식하면서 일부러 그대로 둔 것:

- 검색 폼 값이 SQL에 그대로 들어간다. `where`, `group`, `order`, `having`,
  `limit` 입력칸은 원래 SQL을 직접 쓰는 용도다. 가능하면 읽기 전용 DB 계정을 쓴다.

## 라이선스

Apache 2.0. [LICENSE](LICENSE) 참고.
