-- 가상 데이터를 검색하는 읽기 전용 계정. DB 관리자가 schema.sql 다음에 한 번 실행한다.
-- 비밀번호는 실행 후 psql에서 \password search_reader 로 정한다.
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'search_reader') THEN
    CREATE ROLE search_reader LOGIN;
  END IF;
END
$$;

-- 검색에 필요한 표만 허용한다. 로그인과 대화가 저장되는 app 스키마에는 권한을 주지 않는다.
GRANT SELECT ON applicants, achievements, degrees, theses, careers, top_venues, code_labels TO search_reader;
