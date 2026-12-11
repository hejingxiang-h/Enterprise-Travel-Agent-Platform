-- 由部署管理员在目标 PostgreSQL 数据库执行。未设置密码时只预建角色，不启用新凭据。
-- psql -v ON_ERROR_STOP=1 -f deploy/compose/provision-relay-roles.sql
\getenv relay_password COMPOSE_RELAY_DB_PASSWORD
\if :{?relay_password}
\else
\set relay_password ''
\endif

BEGIN;
DO $roles$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'relay_function_owner') THEN
        CREATE ROLE relay_function_owner NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'relay_service') THEN
        CREATE ROLE relay_service LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'relay_resolver_owner') THEN
        CREATE ROLE relay_resolver_owner NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_dispatch_service') THEN
        CREATE ROLE worker_dispatch_service LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_receipt_writer') THEN
        CREATE ROLE worker_receipt_writer NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'dispatch_operator') THEN
        CREATE ROLE dispatch_operator NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE
            NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='idempotency_function_owner') THEN
        CREATE ROLE idempotency_function_owner NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='worker_idempotency_writer') THEN
        CREATE ROLE worker_idempotency_writer NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    -- 独立配置管理员只管理主体，执行组在后续阶段才开放函数。
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'gateway_principal_admin') THEN
        CREATE ROLE gateway_principal_admin NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_gateway_executor') THEN
        CREATE ROLE worker_gateway_executor NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'intent_function_owner') THEN
        CREATE ROLE intent_function_owner NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_intent_writer') THEN
        CREATE ROLE worker_intent_writer NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'ledger_function_owner') THEN
        CREATE ROLE ledger_function_owner NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_ledger_writer') THEN
        CREATE ROLE worker_ledger_writer NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'attempt_function_owner') THEN
        CREATE ROLE attempt_function_owner NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'worker_attempt_reader') THEN
        CREATE ROLE worker_attempt_reader NOLOGIN NOSUPERUSER NOBYPASSRLS
            NOCREATEROLE NOCREATEDB NOREPLICATION;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname IN (
            'relay_function_owner', 'relay_service', 'relay_resolver_owner',
            'worker_dispatch_service', 'dispatch_operator', 'worker_receipt_writer',
            'idempotency_function_owner', 'worker_idempotency_writer',
            'gateway_principal_admin', 'worker_gateway_executor',
            'intent_function_owner', 'worker_intent_writer',
            'ledger_function_owner', 'worker_ledger_writer',
            'attempt_function_owner', 'worker_attempt_reader')
          AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
              OR rolcanlogin <> (rolname IN ('relay_service', 'worker_dispatch_service')))
    ) THEN
        RAISE EXCEPTION 'Existing roles do not meet Relay privilege requirements';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace
        WHERE (nspname = 'relay_api' AND nspowner <> 'relay_function_owner'::regrole)
           OR (nspname = 'dispatch_api' AND nspowner <> 'relay_resolver_owner'::regrole)
           OR (nspname = 'idempotency_api'
               AND nspowner <> 'idempotency_function_owner'::regrole)
           OR (nspname = 'attempt_api' AND nspowner <> 'attempt_function_owner'::regrole)
    ) THEN
        RAISE EXCEPTION 'Unexpected function schema owner';
    END IF;
END;
$roles$;
SELECT nullif(:'relay_password', '') IS NOT NULL AS set_relay_password \gset
\if :set_relay_password
ALTER ROLE relay_service PASSWORD :'relay_password';
\endif
GRANT USAGE ON SCHEMA public TO relay_function_owner;
-- 迁移角色只需 SET ROLE 管理专用函数。禁止无意继承跨租户策略。
GRANT relay_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS relay_api AUTHORIZATION relay_function_owner;
REVOKE ALL ON SCHEMA relay_api FROM PUBLIC;
GRANT USAGE ON SCHEMA relay_api TO relay_service;
GRANT USAGE ON SCHEMA public TO relay_resolver_owner;
GRANT relay_resolver_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS dispatch_api AUTHORIZATION relay_resolver_owner;
REVOKE ALL ON SCHEMA dispatch_api FROM PUBLIC;
GRANT USAGE ON SCHEMA dispatch_api TO worker_dispatch_service;
GRANT USAGE ON SCHEMA dispatch_api TO dispatch_operator;
GRANT USAGE ON SCHEMA relay_api TO worker_receipt_writer;
GRANT USAGE ON SCHEMA public TO idempotency_function_owner;
GRANT idempotency_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS idempotency_api AUTHORIZATION idempotency_function_owner;
REVOKE ALL ON SCHEMA idempotency_api FROM PUBLIC;
GRANT USAGE ON SCHEMA idempotency_api TO worker_idempotency_writer;
GRANT USAGE ON SCHEMA public TO intent_function_owner;
GRANT intent_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS intent_api AUTHORIZATION intent_function_owner;
REVOKE ALL ON SCHEMA intent_api FROM PUBLIC;
GRANT USAGE ON SCHEMA intent_api TO worker_intent_writer;
GRANT USAGE ON SCHEMA public TO ledger_function_owner;
GRANT ledger_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS ledger_api AUTHORIZATION ledger_function_owner;
REVOKE ALL ON SCHEMA ledger_api FROM PUBLIC;
GRANT USAGE ON SCHEMA ledger_api TO worker_ledger_writer;
GRANT USAGE ON SCHEMA public TO attempt_function_owner;
GRANT attempt_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS attempt_api AUTHORIZATION attempt_function_owner;
REVOKE ALL ON SCHEMA attempt_api FROM PUBLIC;
GRANT USAGE ON SCHEMA attempt_api TO worker_attempt_reader;
DO $restricted$
DECLARE
    role_name name;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'recovery_auth_function_owner', 'recovery_grant_admin',
        'worker_recovery', 'worker_evidence_verifier',
        'authorization_function_owner', 'principal_admin', 'verifier_grant_admin', 'provider_trust_admin',
        'permit_command_owner', 'permit_command_issuer', 'gateway_reservation_owner', 'gateway_reservation_runtime',
        'trusted_request_owner', 'trusted_snapshot_producer', 'trusted_request_compiler',
        'execution_authority_owner', 'execution_authority_reader',
        'execution_authority_publication_owner', 'execution_authority_publisher',
        'execution_approval_owner', 'execution_approver',
        'execution_decision_owner', 'execution_decider',
        'execution_proof_key_owner', 'execution_proof_issuer', 'execution_proof_verifier',
        'execution_proof_key_admin', 'execution_proof_owner', 'execution_consumption_owner',
        'isolated_dispatch_owner', 'isolated_execution_sender', 'evidence_function_owner',
        'recovery_observation_owner', 'reconciliation_function_owner', 'recovery_handoff_owner',
        'reconciliation_requester', 'reconciliation_approver'
    ]::name[] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
            EXECUTE pg_catalog.format(
                'CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION',
                role_name);
        ELSIF EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name
            AND (rolcanlogin OR rolinherit OR rolsuper OR rolbypassrls OR rolcreatedb
                 OR rolcreaterole OR rolreplication)
        ) THEN
            RAISE EXCEPTION 'Unsafe restricted-write role: %', role_name;
        END IF;
    END LOOP;
END;
$restricted$;
GRANT USAGE ON SCHEMA public TO evidence_function_owner;
GRANT evidence_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS evidence_api AUTHORIZATION evidence_function_owner;
REVOKE ALL ON SCHEMA evidence_api FROM PUBLIC;
GRANT USAGE ON SCHEMA evidence_api TO worker_evidence_verifier;
GRANT USAGE ON SCHEMA public TO recovery_observation_owner;
GRANT recovery_observation_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS recovery_observation_api AUTHORIZATION recovery_observation_owner;
REVOKE ALL ON SCHEMA recovery_observation_api FROM PUBLIC;
GRANT USAGE ON SCHEMA recovery_observation_api TO worker_recovery;
GRANT USAGE ON SCHEMA public TO reconciliation_function_owner;
GRANT reconciliation_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS reconciliation_api AUTHORIZATION reconciliation_function_owner;
REVOKE ALL ON SCHEMA reconciliation_api FROM PUBLIC;
GRANT USAGE ON SCHEMA reconciliation_api TO worker_recovery;
GRANT USAGE ON SCHEMA reconciliation_api TO reconciliation_requester, reconciliation_approver;
GRANT USAGE ON SCHEMA public TO recovery_handoff_owner;
GRANT recovery_handoff_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS recovery_handoff_api AUTHORIZATION recovery_handoff_owner;
REVOKE ALL ON SCHEMA recovery_handoff_api FROM PUBLIC;
GRANT USAGE ON SCHEMA recovery_handoff_api TO worker_recovery;
GRANT USAGE ON SCHEMA public TO recovery_auth_function_owner;
GRANT recovery_auth_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS recovery_api AUTHORIZATION recovery_auth_function_owner;
REVOKE ALL ON SCHEMA recovery_api FROM PUBLIC;
GRANT USAGE ON SCHEMA recovery_api TO recovery_grant_admin, worker_recovery;
GRANT USAGE ON SCHEMA public TO authorization_function_owner;
GRANT authorization_function_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS authorization_api AUTHORIZATION authorization_function_owner;
REVOKE ALL ON SCHEMA authorization_api FROM PUBLIC;
GRANT USAGE ON SCHEMA authorization_api TO principal_admin, verifier_grant_admin,
    provider_trust_admin, worker_evidence_verifier;
GRANT USAGE ON SCHEMA public TO permit_command_owner;
GRANT permit_command_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS permit_api AUTHORIZATION permit_command_owner;
REVOKE ALL ON SCHEMA permit_api FROM PUBLIC;
GRANT USAGE ON SCHEMA permit_api TO permit_command_issuer, app_migrator;
GRANT USAGE ON SCHEMA public TO gateway_reservation_owner;
GRANT gateway_reservation_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS reservation_api AUTHORIZATION gateway_reservation_owner;
REVOKE ALL ON SCHEMA reservation_api FROM PUBLIC;
GRANT USAGE ON SCHEMA reservation_api TO gateway_reservation_runtime;
GRANT USAGE ON SCHEMA public TO trusted_request_owner;
GRANT trusted_request_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS trusted_request_api AUTHORIZATION trusted_request_owner;
REVOKE ALL ON SCHEMA trusted_request_api FROM PUBLIC;
GRANT USAGE ON SCHEMA trusted_request_api TO trusted_snapshot_producer, trusted_request_compiler;
GRANT USAGE ON SCHEMA public TO execution_authority_owner;
GRANT execution_authority_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_authority_api AUTHORIZATION execution_authority_owner;
REVOKE ALL ON SCHEMA execution_authority_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_authority_api TO execution_authority_reader;
GRANT USAGE ON SCHEMA public TO execution_authority_publication_owner;
GRANT execution_authority_publication_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS authority_publication_api AUTHORIZATION execution_authority_publication_owner;
REVOKE ALL ON SCHEMA authority_publication_api FROM PUBLIC;
GRANT USAGE ON SCHEMA authority_publication_api TO execution_authority_publisher;
GRANT USAGE ON SCHEMA public TO execution_approval_owner;
GRANT execution_approval_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_approval_api AUTHORIZATION execution_approval_owner;
REVOKE ALL ON SCHEMA execution_approval_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_approval_api TO execution_approver;
GRANT USAGE ON SCHEMA public TO execution_decision_owner;
GRANT execution_decision_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_decision_api AUTHORIZATION execution_decision_owner;
REVOKE ALL ON SCHEMA execution_decision_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_decision_api TO execution_decider;
GRANT USAGE ON SCHEMA public TO execution_proof_key_owner;
GRANT execution_proof_key_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_proof_key_api AUTHORIZATION execution_proof_key_owner;
REVOKE ALL ON SCHEMA execution_proof_key_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_proof_key_api TO execution_proof_verifier, execution_proof_key_admin;
GRANT USAGE ON SCHEMA public TO execution_proof_owner;
GRANT execution_proof_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_proof_api AUTHORIZATION execution_proof_owner;
REVOKE ALL ON SCHEMA execution_proof_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_proof_api TO execution_proof_issuer, execution_proof_verifier, execution_proof_key_admin;
GRANT USAGE ON SCHEMA public TO execution_consumption_owner;
GRANT execution_consumption_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS execution_consumption_api AUTHORIZATION execution_consumption_owner;
REVOKE ALL ON SCHEMA execution_consumption_api FROM PUBLIC;
GRANT USAGE ON SCHEMA execution_consumption_api TO gateway_reservation_runtime;
GRANT USAGE ON SCHEMA public TO isolated_dispatch_owner;
GRANT isolated_dispatch_owner TO app_migrator WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA IF NOT EXISTS isolated_dispatch_api AUTHORIZATION isolated_dispatch_owner;
REVOKE ALL ON SCHEMA isolated_dispatch_api FROM PUBLIC;
GRANT USAGE ON SCHEMA isolated_dispatch_api TO isolated_execution_sender, gateway_reservation_runtime;
COMMIT;
