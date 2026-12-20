-- Run as PostgreSQL administrator. Choose a strong password yourself.
-- psql prompts securely for the password (do not put it in source code).
CREATE ROLE soros LOGIN;
\password soros
CREATE DATABASE soros OWNER soros;
