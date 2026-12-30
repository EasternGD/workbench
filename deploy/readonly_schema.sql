-- Lets workbench_ro read one more schema, including tables its owner adds later.
GRANT USAGE ON SCHEMA :"schema" TO workbench_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA :"schema" TO workbench_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA :"schema" GRANT SELECT ON TABLES TO workbench_ro;
