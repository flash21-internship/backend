-- 검색용 구조. 원천 DB의 실제 테이블명과 컬럼명은 이 레포에 적지 않는다.
-- 원천 값이 모두 문자열이라 날짜와 코드도 text로 두고, 해석은 검색 코드가 맡는다.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE applicants (
  apply_no text PRIMARY KEY,
  name text,
  field_code text,
  received_at text
);

CREATE TABLE achievements (
  id text PRIMARY KEY,
  apply_no text NOT NULL REFERENCES applicants,
  kind_code text,
  title text,
  venue text,
  author_code text,
  published_at text,
  doi text
);

CREATE TABLE degrees (
  id text PRIMARY KEY,
  apply_no text NOT NULL REFERENCES applicants,
  level_code text,
  university text,
  major text,
  acquired_at text
);

CREATE TABLE theses (
  id text PRIMARY KEY,
  apply_no text NOT NULL REFERENCES applicants,
  title text,
  acquired_at text
);

CREATE TABLE careers (
  id text PRIMARY KEY,
  apply_no text NOT NULL REFERENCES applicants,
  institution text,
  position text,
  workplace_code text,
  started_at text,
  ended_at text
);

CREATE INDEX ON achievements (apply_no);
CREATE INDEX ON degrees (apply_no);
CREATE INDEX ON theses (apply_no);
CREATE INDEX ON careers (apply_no);

-- 아래 두 표는 우리가 관리한다.
CREATE TABLE top_venues (
  alias text PRIMARY KEY CHECK (alias = lower(alias)),
  name text NOT NULL
);

CREATE TABLE code_labels (
  kind text,
  code text,
  label text NOT NULL,
  PRIMARY KEY (kind, code)
);
