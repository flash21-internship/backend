CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE professors (
  id bigint PRIMARY KEY,
  name text NOT NULL,
  affiliation text,
  field text,
  orcid text
);

CREATE TABLE venues (
  id bigint PRIMARY KEY,
  name text NOT NULL,
  is_top boolean NOT NULL
);

CREATE TABLE papers (
  id bigint PRIMARY KEY,
  title text NOT NULL,
  venue_id bigint REFERENCES venues (id),
  published_at date,
  -- 원천 데이터에 같은 논문이 중복될 수 있어 UNIQUE를 걸지 않는다.
  doi text
);

CREATE TABLE authorships (
  paper_id bigint NOT NULL REFERENCES papers (id),
  professor_id bigint NOT NULL REFERENCES professors (id),
  author_order int CHECK (author_order > 0),
  is_co_first boolean NOT NULL DEFAULT false,
  PRIMARY KEY (paper_id, professor_id)
);

CREATE INDEX ON authorships (professor_id);
