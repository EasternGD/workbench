-- Run once as the database owner:
--   psql -v password='...' -v dbname=mydb -d mydb -f readonly_role.sql
-- SELECT-only grants are the real protection; the settings below are a second layer.
CREATE ROLE workbench_ro LOGIN PASSWORD :'password';
ALTER ROLE workbench_ro SET default_transaction_read_only = on;
ALTER ROLE workbench_ro SET statement_timeout = '30s';
GRANT CONNECT ON DATABASE :"dbname" TO workbench_ro;
GRANT USAGE ON SCHEMA public TO workbench_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO workbench_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO workbench_ro;
