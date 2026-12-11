"""审批主体从真实 PostgreSQL 会话派生，覆盖审批和撤销入口。"""

import asyncio
import hashlib
import json
import os
import secrets
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import UUID, uuid4

import asyncpg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fixture_loader import load_fixture
from mock_flight_http_service import MockFlightServer
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_authorization_closure import _unique_login
from test_permit_command_postgres import issue
from test_postgresql_engineering_baseline import baseline_tasks, connect_as  # noqa: F401
from test_trusted_request_postgres import trusted_case  # noqa: F401

from app.workers.execution_approval import ApprovalTarget, ExecutionApprovalRepository
from app.workers.execution_authority_publication import (
    IsolatedAuthorityPublisher,
    PublicationTarget,
)
from app.workers.execution_decision import DecisionTarget, ExecutionDecisionRepository
from app.workers.execution_proof_crypto import (
    ExecutionProofPayloadV2,
    decision_facts_digest,
)
from app.workers.execution_proof_key_directory import ProofKeyDirectory
from app.workers.execution_proof_repository import (
    ExecutionProofRepository,
    independently_verify_proof,
    prepare_signed_proof,
)
from app.workers.isolated_booking_request import (
    FLIGHT_BOOKING_CONTRACT,
    booking_parameters,
    compile_flight_booking,
    flight_booking_build_digest,
)
from app.workers.isolated_execution_dispatch import dispatch_booking
from app.workers.isolated_reconciliation_query import query_isolated_booking
from app.workers.permit_command_repository import PermitCommandRequest
from app.workers.recovery_evidence_crypto import RecoveryEvidenceEnvelope, RecoveryEvidenceFact
from app.workers.recovery_evidence_registration import (
    _SOURCE_DOMAIN,
    TrustedEvidenceSource,
    evidence_observation_id,
    register_verified_evidence,
    verify_and_register_evidence,
)
from app.workers.recovery_observation_repository import (
    ObservationTarget,
    RecoveryObservationRepository,
)
from app.workers.recovery_reconciliation_service import investigate_observation
from app.workers.trusted_request import ConnectorBinding, ImmutableObjectStore, canonical_json
from app.workers.trusted_request_repository import TrustedRequestRepository

pytestmark = pytest.mark.anyio
_CONTEXT = "SELECT set_config('app.tenant_id',$1,true)"
_APPROVE = (
    "SELECT execution_approval_api.approve($1,$2,$3,$4,$5,clock_timestamp()+interval '2 minutes')"
)
_GUC = text("SELECT set_config('app.tenant_id',:tenant,true)")


@pytest.mark.parametrize(
    "mode",
    [
        "approval",
        "manual-decision",
        "policy-decision",
        "proof-success",
        "proof-lost",
        "proof-rejected",
        "proof-timeout",
        "proof-evidence",
        "proof-reconcile",
        "proof-handoff",
        "proof-manual",
        "proof-sealed-rejection",
        "proof-defer",
        "proof-investigate",
    ],
)
async def test_approval_session_identity_separation_and_revocation(trusted_case, mode):  # noqa: F811
    """分离的实际 USER 角色、审批 LOGIN 及事实发布 LOGIN。"""
    target, store, fingerprinter, _, producer, compiler = trusted_case
    tenant, task, ledger, snapshot = target.tenant, target.task, target.ledger, target.snapshot
    approver, executor, artifact = uuid4(), uuid4(), uuid4()
    fixture = load_fixture(
        "travel/execution_authority_fixture.json",
        schema="execution_authority_fixture.schema.json",
        expected_version=1,
    )
    raw = canonical_json(fixture["booking"])
    target = replace(target, object_ref=store.write_version(tenant, raw))
    contract = FLIGHT_BOOKING_CONTRACT
    mac = fingerprinter.fingerprint(contract, booking_parameters(raw))
    history = (mac, 1, 1)
    binding = ConnectorBinding(
        "mock-flight-booking",
        "1.0.0",
        flight_booking_build_digest(),
        "mock-flight",
        fixture["quote"]["provider_account"],
        contract.operation_type,
    )
    compiled = compile_flight_booking(raw, tenant, snapshot, binding)
    assert compiled.request_digest.hex() == fixture["quote"]["request_digest"]
    async with connect_as("postgres") as admin, admin.transaction():
        # 配置独立隔离预订样本，保留历史 quote 数据与实现。
        await admin.execute(
            "UPDATE public.worker_operation_intents SET parameter_snapshot_ref=$2,"
            "request_fingerprint=$3,operation_type=$4,operation_scope=$5,"
            "parameter_contract_version=$6 "
            "WHERE tenant_id=$1",
            tenant,
            target.object_ref,
            mac,
            contract.operation_type,
            contract.operation_scope,
            contract.contract_version,
        )
        await admin.execute(
            "UPDATE public.worker_idempotency_keys SET request_fingerprint=$2,operation_type=$3,"
            "operation_scope=$4 WHERE tenant_id=$1",
            tenant,
            mac,
            contract.operation_type,
            contract.operation_scope,
        )
        await admin.execute(
            "UPDATE public.worker_side_effects SET provider=$2,provider_account_ref=$3,"
            "connector_version=$4 WHERE tenant_id=$1",
            tenant,
            binding.provider,
            binding.account_ref,
            binding.version,
        )
        await admin.execute(
            "INSERT INTO public.worker_provider_trust_accounts VALUES($1,$2,$3)",
            tenant,
            binding.provider,
            binding.account_ref,
        )
        await admin.execute(
            "INSERT INTO public.worker_connector_bindings VALUES($1,$2,$3,$4,$5,$6,$7,NULL)",
            tenant,
            binding.connector_id,
            binding.version,
            binding.provider,
            binding.account_ref,
            binding.operation_type,
            binding.build_digest,
        )
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    for actor in (producer, compiler):
        engine = create_async_engine(url.set(username=actor))
        try:
            async with AsyncSession(engine) as db, db.begin():
                await db.execute(_GUC, {"tenant": str(tenant)})
                repo = TrustedRequestRepository(db, store)
                if actor == producer:
                    assert (
                        await repo.register_snapshot(
                            target, contract, fingerprinter, history, history
                        )
                        == snapshot
                    )
                else:
                    assert await repo.register_artifact(target, artifact, binding) == artifact
        finally:
            await engine.dispose()
    async with connect_as("postgres") as admin, admin.transaction():
        login = await _unique_login(admin, "execution_approver")
        bad = await _unique_login(admin, "execution_approver")
        publisher = await _unique_login(admin, "execution_authority_publisher")
        requester = await admin.fetchval(
            "SELECT actor_id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2",
            tenant,
            task,
        )
        for actor in (approver, executor):
            await admin.execute(
                "INSERT INTO public.users(tenant_id,id,subject,status) VALUES($1,$2,$3,'ACTIVE')",
                tenant,
                actor,
                str(actor),
            )
        for role, actor in ((login, approver), (bad, requester)):
            await admin.execute(
                "INSERT INTO public.execution_approver_scopes VALUES "
                "($1,$2,$3,$4,$5,clock_timestamp()+interval '1 hour',NULL)",
                tenant,
                task,
                role,
                actor,
                executor,
            )
        await admin.execute(
            "INSERT INTO public.execution_authority_publish_scopes VALUES "
            "($1,$2,'ROLE',$3,$4,gen_random_uuid(),clock_timestamp()+interval '1 hour',NULL)",
            tenant,
            task,
            approver,
            publisher,
        )
        await admin.execute(
            "INSERT INTO public.execution_authority_publish_scopes VALUES "
            "($1,$2,'POLICY',$3,$4,gen_random_uuid(),clock_timestamp()+interval '1 hour',NULL)",
            tenant,
            task,
            ledger,
            publisher,
        )
    args = tenant, task, ledger, snapshot, artifact
    async with connect_as(login) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchval(_APPROVE, *args)
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    publisher_engine = create_async_engine(url.set(username=publisher))
    try:
        async with AsyncSession(publisher_engine) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            now = await db.scalar(text("SELECT clock_timestamp()"))
            policy = fixture["policy"] | {"allow_exemption": mode == "policy-decision"}
            assert (
                await IsolatedAuthorityPublisher(db).publish(
                    PublicationTarget(
                        tenant=tenant, task=task, kind="POLICY", subject=ledger, expected=0
                    ),
                    not_before=now,
                    expires_at=now + timedelta(minutes=10),
                    body=policy,
                )
                == 1
            )
    finally:
        await publisher_engine.dispose()
    async with connect_as(publisher) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        await db.fetchval(
            "SELECT authority_publication_api.publish_fact($1,$2,'ROLE',$3,0,"
            "clock_timestamp()-interval '1 second',"
            "clock_timestamp()+interval '10 minutes',$4::jsonb)",
            tenant,
            task,
            approver,
            json.dumps(fixture["approver_role"]),
        )
    for untrusted_login in (bad, "baseline_worker"):
        async with connect_as(untrusted_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await db.fetchval(_APPROVE, *args)
    async with connect_as(login) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with db.transaction():
                await db.fetchval(_APPROVE, tenant, task, ledger, snapshot, uuid4())
    approval_engine = create_async_engine(url.set(username=login))
    try:
        async with AsyncSession(approval_engine) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            now = await db.scalar(text("SELECT clock_timestamp()"))
            repo = ExecutionApprovalRepository(db)
            approval = await repo.approve(
                ApprovalTarget(
                    tenant_id=tenant,
                    task_id=task,
                    ledger_id=ledger,
                    snapshot_id=snapshot,
                    artifact_id=artifact,
                    expires_at=now + timedelta(minutes=2),
                )
            )
            if mode == "approval":
                await repo.revoke(tenant, task, approval)
                await repo.revoke(tenant, task, approval)
    finally:
        await approval_engine.dispose()
    if mode != "approval":
        await _exercise_decision(
            args,
            approval if mode != "policy-decision" else None,
            requester,
            executor,
            fixture,
            login,
            proof_input=(target, store, fingerprinter, history, compiled, binding, mode[6:])
            if mode.startswith("proof-")
            else None,
        )
        return
    async with (
        connect_as(publisher) as publisher_db,
        connect_as(login) as approver_db,
        connect_as("postgres") as observer,
        approver_db.transaction(),
    ):
        await approver_db.execute(_CONTEXT, str(tenant))
        pending = None
        try:
            async with publisher_db.transaction():
                await publisher_db.execute(_CONTEXT, str(tenant))
                await publisher_db.execute(
                    "SELECT authority_publication_api.revoke_fact($1,$2,'POLICY',$3,1)",
                    tenant,
                    task,
                    ledger,
                )
                pending = asyncio.create_task(approver_db.fetchval(_APPROVE, *args))
                async with asyncio.timeout(1.5):
                    while publisher_db.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", approver_db.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            with pytest.raises(asyncpg.InsufficientPrivilegeError) as denied:
                await pending
            assert denied.value.sqlstate == "42501"
            print("Approval denied after actual PostgreSQL wait on revoked Policy anchor")
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    async with connect_as("postgres") as admin:
        row = await admin.fetchrow(
            "SELECT requester_id,approver_id,executor_id,"
            "role_version,policy_version,request_digest "
            "FROM public.execution_approvals WHERE tenant_id=$1 AND approval_id=$2",
            tenant,
            approval,
        )
        assert tuple(row) == (requester, approver, executor, 1, 1, compiled.request_digest)
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.execution_approvals WHERE tenant_id=$1 AND task_id=$2",
                tenant,
                task,
            )
            == 1
        )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.execution_approval_revocations "
                "WHERE tenant_id=$1 AND approval_id=$2 AND revoked_by=$3",
                tenant,
                approval,
                approver,
            )
            == 1
        )


async def _exercise_decision(
    artifact_scope,
    approval,
    requester,
    executor,
    fixture,
    approver_login,
    *,
    proof_input=None,
):
    """使用当前预约合约的隔离父行，实际并发调用独立决策身份。"""
    tenant, task, ledger, snapshot, artifact = artifact_scope
    bodies = (
        ("IDENTITY", ledger, dict(requester_id=str(requester), executor_id=str(executor))),
        ("ROLE", requester, fixture["requester_role"]),
        ("BUDGET", ledger, fixture["budget"]),
        ("QUOTE", ledger, fixture["quote"]),
    )
    async with connect_as("postgres") as admin, admin.transaction():
        decision_login = await _unique_login(admin, "execution_decider")
        publisher = await _unique_login(admin, "execution_authority_publisher")
        await admin.execute(
            "INSERT INTO public.execution_authority_scopes VALUES "
            "($1,$2,$3,$4,clock_timestamp()+interval '1 hour',NULL)",
            tenant,
            task,
            decision_login,
            executor,
        )
        for kind, subject, _ in bodies:
            await admin.execute(
                "INSERT INTO public.execution_authority_publish_scopes VALUES "
                "($1,$2,$3,$4,$5,gen_random_uuid(),clock_timestamp()+interval '1 hour',NULL)",
                tenant,
                task,
                kind,
                subject,
                publisher,
            )
        # 移除一次性只读夹具的预约，随后经真实签发、租约和预约入口建立执行状态。
        await admin.execute(
            "DELETE FROM public.worker_side_effect_attempts WHERE (tenant_id,ledger_id)=($1,$2)",
            tenant,
            ledger,
        )
        await admin.execute(
            "DELETE FROM public.worker_permit_commands WHERE (tenant_id,ledger_id)=($1,$2)",
            tenant,
            ledger,
        )
        intent, registry = await admin.fetchrow(
            "UPDATE public.worker_side_effects SET current_generation=0 "
            "WHERE (tenant_id,id)=($1,$2) RETURNING operation_id,idempotency_key_id",
            tenant,
            ledger,
        )
        gateway = await admin.fetchval(
            "DELETE FROM public.worker_gateway_leases "
            "WHERE (tenant_id,ledger_id)=($1,$2) RETURNING gateway_id",
            tenant,
            ledger,
        )
        gateway_login = await _unique_login(admin, "gateway_reservation_runtime")
        await admin.execute(
            "UPDATE public.worker_gateway_principals SET login_name=$3 "
            "WHERE (tenant_id,gateway_id)=($1,$2)",
            tenant,
            gateway,
            gateway_login,
        )
        await admin.execute(
            "INSERT INTO public.worker_permit_issuer_scopes VALUES "
            "($1,'permit_fixture_issuer',$2,$3,gen_random_uuid(),now()+interval '1 hour')",
            tenant,
            task,
            gateway,
        )
        await admin.execute(
            "UPDATE public.agent_tasks SET status='RUNNING',lease_until=clock_timestamp()+"
            "interval '10 minutes' WHERE tenant_id=$1 AND id=$2",
            tenant,
            task,
        )
    async with connect_as(publisher) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        for kind, subject, body in sorted(bodies):
            await db.fetchval(
                "SELECT authority_publication_api.publish_fact($1,$2,$3,$4,0,"
                "clock_timestamp()-interval '1 second',"
                "clock_timestamp()+interval '10 minutes',$5::jsonb)",
                tenant,
                task,
                kind,
                subject,
                json.dumps(body),
            )
    async with connect_as("permit_fixture_issuer") as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        now = await db.fetchval("SELECT clock_timestamp()")
        draft = PermitCommandRequest(
            tenant_id=tenant,
            task_id=task,
            ledger_id=ledger,
            intent_id=intent,
            registry_id=registry,
            gateway_id=gateway,
            task_version=1,
            expected_version=1,
            expires_at=now + timedelta(minutes=5),
        )
        permit = (await issue(db, draft))["permit_id"]
    async with connect_as(gateway_login) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        args = tenant, task, ledger, permit, 0
        lease = await db.fetchrow(
            "SELECT * FROM reservation_api.claim_gateway_lease($1,$2,$3,$4,$5)", *args
        )
        attempt = await db.fetchrow(
            "SELECT * FROM reservation_api.reserve_attempt($1,$2,$3,$4,$5,$6)",
            *args,
            lease["gateway_fence"],
        )
        assert (attempt["permit_state"], attempt["generation"]) == ("RESERVED", 1)
        print("Isolated booking issued, claimed and reserved through restricted APIs")
    statement = "SELECT execution_decision_api.record($1,$2,$3,$4,$5,$6,$7,$8::bigint[])"
    params = *artifact_scope, permit, approval, [1] * 5
    async with connect_as(decision_login) as db:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchval(statement, *params)

        async with db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            bad_requests = [(*artifact_scope, permit, approval, [1, 1, 2, 1, 1])]
            if approval is not None:
                bad_requests.append((*artifact_scope, permit, None, [1] * 5))
            for rejected in bad_requests:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with db.transaction():
                        await db.fetchval(statement, *rejected)

    target = DecisionTarget(
        tenant=tenant,
        task=task,
        ledger=ledger,
        snapshot=snapshot,
        artifact=artifact,
        permit=permit,
        approval=approval,
        identity_version=1,
        role_version=1,
        budget_version=1,
        quote_version=1,
        policy_version=1,
    )
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    engine = create_async_engine(url.set(username=decision_login))
    try:
        async with AsyncSession(engine) as db:
            async with db.begin():
                await db.execute(_GUC, {"tenant": str(tenant)})
                rolled_back = await ExecutionDecisionRepository(db).record(target)
                await db.rollback()
    finally:
        await engine.dispose()
    async with (
        connect_as(decision_login) as first,
        connect_as(decision_login) as second,
        connect_as("postgres") as observer,
        second.transaction(),
    ):
        await second.execute(_CONTEXT, str(tenant))
        pending = None
        try:
            async with first.transaction():
                await first.execute(_CONTEXT, str(tenant))
                recorded = await first.fetchval(statement, *params)
                assert recorded != rolled_back
                pending = asyncio.create_task(second.fetchval(statement, *params))
                async with asyncio.timeout(1.5):
                    while first.get_server_pid() not in await observer.fetchval(
                        "SELECT pg_blocking_pids($1)", second.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            assert await pending == recorded
            print("Concurrent Decision insert blocked and returned the original identity")
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    async with connect_as("postgres") as observer:
        assert (
            await observer.fetchval(
                "SELECT count(*) FROM public.execution_decisions "
                "WHERE tenant_id=$1 AND permit_id=$2",
                tenant,
                permit,
            )
            == 1
        )
        assert await observer.fetchval(
            "SELECT count(*) FROM public.execution_decision_fact_versions "
            "WHERE tenant_id=$1 AND decision_id=$2",
            tenant,
            recorded,
        ) == (6 if approval is not None else 5)
    if proof_input is not None:
        await _exercise_proof(
            artifact_scope, permit, approval, recorded, fixture, proof_input, gateway_login
        )
    if approval is not None:
        async with connect_as(approver_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            await db.execute(
                "SELECT execution_approval_api.revoke($1,$2,$3)", tenant, task, approval
            )
    else:
        async with connect_as(decision_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            await db.execute(
                "SELECT execution_decision_api.revoke($1,$2,$3)", tenant, task, recorded
            )
    async with connect_as(decision_login) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetchval(statement, *params)


async def _exercise_proof(scope, permit, approval, decision, fixture, prepared, gateway_login):
    """真实隔离签发和验签登录。管理员只预置 Key、角色与测试输入。"""
    tenant, task, ledger, snapshot, artifact = scope
    _, store, fingerprinter, history, compiled, binding, mode = prepared
    signing_key = Ed25519PrivateKey.generate()
    public_key = signing_key.public_key().public_bytes_raw()
    issuer_id, verifier_id, admin_id = uuid4(), uuid4(), uuid4()
    key_id = f"fixture-{uuid4().hex}"
    principals = (
        ("execution_proof_issuer", "ISSUER", issuer_id),
        ("execution_proof_verifier", "VERIFIER", verifier_id),
        ("execution_proof_key_admin", "KEY_ADMIN", admin_id),
    )
    async with connect_as("postgres") as db, db.transaction():
        logins = []
        for group, purpose, identity in principals:
            login = await _unique_login(db, group)
            logins.append(login)
            await db.execute(
                "INSERT INTO public.execution_proof_principals VALUES "
                "($1,$2,$3,$4,1,$5,clock_timestamp()+interval '1 hour',NULL)",
                tenant,
                task,
                login,
                identity,
                purpose,
            )
        await db.execute(
            "INSERT INTO public.execution_proof_keys VALUES "
            "($1,$2,$3,1,$4,1,'ISSUER',$5,clock_timestamp()-interval '1 second',"
            "clock_timestamp()+interval '10 minutes')",
            tenant,
            task,
            key_id,
            issuer_id,
            public_key,
        )
        attempt = await db.fetchrow(
            "SELECT gateway_id,task_fence,gateway_fence,generation,lease_until "
            "FROM public.worker_side_effect_attempts "
            "WHERE (tenant_id,task_id,permit_id)=($1,$2,$3)",
            tenant,
            task,
            permit,
        )
        now = await db.fetchval("SELECT clock_timestamp()")
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    read_engine = create_async_engine(url.set(username=logins[0]))
    try:
        async with AsyncSession(read_engine) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            material = await ExecutionProofRepository(db).read_material(tenant, task, decision)
    finally:
        await read_engine.dispose()
    facts = material.facts
    assert material.registry_fingerprint == history
    payload = ExecutionProofPayloadV2(
        tenant_id=tenant,
        task_id=task,
        ledger_id=ledger,
        proof_id=uuid4(),
        snapshot_id=snapshot,
        artifact_id=artifact,
        permit_id=permit,
        gateway_id=attempt["gateway_id"],
        generation=attempt["generation"],
        task_fence=attempt["task_fence"],
        gateway_fence=attempt["gateway_fence"],
        gateway_credential_epoch=1,
        expected_ledger_version=2,
        operation_type=binding.operation_type,
        operation_scope="ISOLATED_TRAVEL",
        business_fingerprint=history[0],
        fingerprint_version=1,
        fingerprint_key_version=1,
        provider_request_digest=compiled.request_digest,
        artifact_envelope_digest=compiled.envelope_digest,
        connector_id=binding.connector_id,
        connector_version=binding.version,
        connector_build_digest=binding.build_digest,
        canonical_version=1,
        provider_id=binding.provider,
        provider_account_id=binding.account_ref,
        decision_id=decision,
        policy_id=str(ledger),
        policy_version=1,
        decision_kind="MANUAL",
        issuer_id=issuer_id,
        issuer_credential_epoch=1,
        signing_key_id=key_id,
        signing_key_version=1,
        issued_at=now,
        not_before=now,
        expires_at=min(now + timedelta(seconds=20), attempt["lease_until"]),
        approval_id=approval,
        authority_facts_digest=decision_facts_digest(facts),
        authorized_amount_minor=fixture["booking"]["amount_minor"],
        authorized_currency=fixture["booking"]["currency"],
        authorized_quote_version=fixture["booking"]["quote_version"],
        quote_fact_version=1,
    )
    proof = prepare_signed_proof(
        payload,
        facts,
        store,
        fingerprinter,
        signing_key,
        snapshot_ref=material.snapshot_ref,
        artifact_ref=material.artifact_ref,
        registry_fingerprint=material.registry_fingerprint,
    )
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    issuer, verifier, key_admin = [create_async_engine(url.set(username=role)) for role in logins]
    try:
        async with AsyncSession(issuer) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            assert await ExecutionProofRepository(db).register(proof) == payload.proof_id
        async with AsyncSession(verifier) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            key = await ProofKeyDirectory(db).read(tenant, task, key_id, 1)
        verification = independently_verify_proof(proof, key)
        async with AsyncSession(verifier) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            repo = ExecutionProofRepository(db)
            assert await repo.record_verification(verification) == payload.proof_id
            assert await repo.record_verification(verification) == payload.proof_id
            with pytest.raises(DBAPIError):
                async with db.begin_nested():
                    await repo.register(proof)
        await _exercise_consumption(tenant, task, payload.proof_id, gateway_login)
        if mode == "handoff":
            await _exercise_recovery_handoff(payload)
            return
        if mode == "investigate":

            async def inspect(query):
                await _exercise_evidence_registration(
                    payload,
                    store,
                    None,
                    sealed_rejection=None,
                    manual=False,
                    defer=False,
                    query_followup=query,
                )

            await _exercise_dispatch(
                tenant,
                task,
                payload.proof_id,
                gateway_login,
                compiled.wire,
                binding.account_ref,
                "lost",
                inspect=inspect,
            )
            return
        scenarios = load_fixture(
            "reconciliation/provider_scenarios.json",
            schema="reconciliation_provider_scenarios.schema.json",
            expected_version=1,
        )
        reference, operation = await _exercise_dispatch(
            tenant,
            task,
            payload.proof_id,
            gateway_login,
            compiled.wire,
            binding.account_ref,
            {
                "evidence": scenarios["lost_success"],
                "reconcile": scenarios["lost_success"],
                "manual": scenarios["lost_success"],
                "defer": scenarios["lost_success"],
                "sealed-rejection": scenarios["lost_sealed_rejection"],
            }.get(mode, mode),
        )
        if mode in {"evidence", "reconcile", "manual", "sealed-rejection", "defer"}:
            await _exercise_evidence_registration(
                payload,
                store,
                reference if mode not in {"evidence", "defer"} else None,
                sealed_rejection=operation if mode == "sealed-rejection" else None,
                manual=mode == "manual",
                defer=mode == "defer",
            )
        async with AsyncSession(key_admin) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            await ExecutionProofRepository(db).revoke(tenant, task, payload.proof_id)
        async with AsyncSession(verifier) as db, db.begin():
            await db.execute(_GUC, {"tenant": str(tenant)})
            with pytest.raises(DBAPIError) as denied:
                await ExecutionProofRepository(db).record_verification(verification)
            assert denied.value.orig.sqlstate == "42501"
    finally:
        for engine in (issuer, verifier, key_admin):
            await engine.dispose()
    async with connect_as("postgres") as db:
        assert (
            await db.fetchval(
                "SELECT verifier_id FROM public.execution_proof_verifications "
                "WHERE tenant_id=$1 AND proof_id=$2",
                tenant,
                payload.proof_id,
            )
            == verifier_id
        )


async def _exercise_evidence_registration(
    payload: ExecutionProofPayloadV2,
    store: ImmutableObjectStore,
    confirmed_reference: str | None,
    *,
    sealed_rejection: UUID | None,
    manual: bool,
    defer: bool,
    query_followup=None,
) -> None:
    """同一临时真实 LOGIN 原子登记，拒绝伪造请求及冲突证据。"""
    tenant, task, ledger = payload.tenant_id, payload.task_id, payload.ledger_id
    provider, account = payload.provider_id, payload.provider_account_id
    verifier, key_id = uuid4(), str(uuid4())
    source = str(uuid4()) if sealed_rejection is None else f"sealed-rejection.{sealed_rejection}"
    key = Ed25519PrivateKey.generate()
    async with connect_as("postgres") as admin, admin.transaction():
        login = await _unique_login(admin, "worker_evidence_verifier")
        attempt = await admin.fetchrow(
            "SELECT provider_request_id, clock_timestamp() AS observed_at "
            "FROM public.worker_side_effect_attempts WHERE (tenant_id,permit_id)=($1,$2)",
            tenant,
            payload.permit_id,
        )
        now = attempt["observed_at"]
        await admin.execute(
            """INSERT INTO public.worker_evidence_verifier_principals
            (tenant_id,verifier_id,login_name,status,credential_version,created_at,expires_at)
            VALUES($1,$2,$3,'ACTIVE',1,$4,$5)""",
            tenant,
            verifier,
            login,
            now - timedelta(minutes=1),
            now + timedelta(minutes=5),
        )
        await admin.execute(
            """INSERT INTO public.worker_provider_trust_keys
            (tenant_id,signing_key_id,provider,provider_account_ref,verifier_id,algorithm,
             signature_version,public_key,not_before,expires_at)
            VALUES($1,$2,$3,$4,$5,'Ed25519',1,$6,$7,$8)""",
            tenant,
            key_id,
            provider,
            account,
            verifier,
            key.public_key().public_bytes_raw(),
            now - timedelta(minutes=1),
            now + timedelta(minutes=5),
        )
        await admin.execute(
            """INSERT INTO public.worker_evidence_verifier_task_grants
            (tenant_id,task_id,verifier_id,ledger_id,generation,provider,provider_account_ref,
             purpose,grant_version,status,issued_by,issued_at,not_before,expires_at)
            VALUES($1,$2,$3,$4,$5,$6,$7,'VERIFY_AUTHENTICATED_PROVIDER_QUERY',1,'ACTIVE',$3,$8,$8,$9)""",
            tenant,
            task,
            verifier,
            ledger,
            payload.generation,
            provider,
            account,
            now - timedelta(minutes=1),
            now + timedelta(minutes=5),
        )
    fixture = load_fixture(
        "evidence/query_inconclusive.json",
        schema="recovery_evidence_query.schema.json",
        expected_version=1,
    )
    fact = RecoveryEvidenceFact(
        tenant_id=tenant,
        task_id=task,
        ledger_id=ledger,
        permit_id=payload.permit_id,
        generation=payload.generation,
        observation_id=evidence_observation_id(tenant, provider, account, source),
        provider=provider,
        provider_account_ref=account,
        provider_request_id=attempt["provider_request_id"],
        request_digest=payload.provider_request_digest,
        source_ref=source,
        source_kind=fixture["source_kind"],
        contract_version=payload.connector_version,
        observed_at=now,
        outcome=(
            "FAILED_CONFIRMED"
            if sealed_rejection is not None
            else ("SUCCEEDED" if confirmed_reference is not None else fixture["outcome"])
        ),
        external_reference=confirmed_reference,
    )
    envelope = RecoveryEvidenceEnvelope(
        fact=fact, verifier_id=verifier, signing_key_id=key_id, signed_at=now
    )
    engine = create_async_engine(
        make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(username=login)
    )
    sessions = async_sessionmaker(engine)
    try:
        bad = envelope.model_copy(
            update={"fact": fact.model_copy(update={"request_digest": bytes(32)})}
        )
        with pytest.raises(DBAPIError) as denied:
            await register_verified_evidence(sessions, bad, bad.sign(key), key.public_key())
        assert denied.value.orig.sqlstate == "42501"
        source_key = Ed25519PrivateKey.generate()
        source_adapter = TrustedEvidenceSource(provider, account, source_key.public_key())
        raw = fact.model_dump_json().encode()
        original = store.write_version(tenant, raw)
        args = dict(
            tenant=tenant,
            object_ref=original,
            source_signature=source_key.sign(_SOURCE_DOMAIN + raw),
            verifier_id=verifier,
            signing_key_id=key_id,
            signed_at=now,
            signer=key,
        )
        for _ in range(2):
            assert (
                await verify_and_register_evidence(sessions, source_adapter, store, **args)
                == fact.observation_id
            )
        collision = envelope.model_copy(
            update={
                "fact": fact.model_copy(
                    update={
                        "outcome": "INCONCLUSIVE" if sealed_rejection else "FAILED_CONFIRMED",
                        "external_reference": None,
                    }
                )
            }
        )
        with pytest.raises(DBAPIError) as conflict:
            await register_verified_evidence(
                sessions, collision, collision.sign(key), key.public_key()
            )
        assert conflict.value.orig.sqlstate == "23505"
        if query_followup is not None:

            async def register_followup() -> ObservationTarget:
                queried = await query_followup()
                assert queried.outcome == "SUCCEEDED"
                identity = uuid4().hex
                observation = evidence_observation_id(tenant, provider, account, identity)
                followup = fact.model_copy(
                    update={
                        "source_ref": identity,
                        "observation_id": observation,
                        "outcome": queried.outcome,
                        "external_reference": queried.reference,
                    }
                )
                content = followup.model_dump_json().encode()
                await verify_and_register_evidence(
                    sessions,
                    source_adapter,
                    store,
                    **(
                        args
                        | dict(
                            object_ref=store.write_version(tenant, content),
                            source_signature=source_key.sign(_SOURCE_DOMAIN + content),
                        )
                    ),
                )
                return ObservationTarget(tenant, task, ledger, observation)

            await _exercise_scheduled_query(fact, register_followup)
            return
        await _exercise_evidence_revocation_wait(login, sessions, envelope, key)
    finally:
        await engine.dispose()
    async with connect_as("postgres") as admin:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.worker_attempt_evidence_facts WHERE tenant_id=$1",
                tenant,
            )
            == 1
        )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.worker_evidence_processing_todos WHERE tenant_id=$1",
                tenant,
            )
            == 1
        )
    await _exercise_recovery_observation(fact, manual=manual, defer=defer)


async def _exercise_scheduled_query(fact, register_followup):
    """初始观察领取提交后，才允许实际只读查询并登记第二份证据。"""
    tenant, task, ledger = fact.tenant_id, fact.task_id, fact.ledger_id
    async with connect_as("postgres") as admin, admin.transaction():
        recovery_login = await _seed_recovery_login(admin, tenant, task, "RECONCILE")
    engine = create_async_engine(
        make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(username=recovery_login)
    )
    target = ObservationTarget(tenant, task, ledger, fact.observation_id)
    found = None

    async def inspect():
        nonlocal found
        async with connect_as("postgres") as admin:
            assert (
                await admin.fetchval(
                    "SELECT claim_generation FROM public.worker_evidence_processing_todos "
                    "WHERE (tenant_id,ledger_id,observation_id)=($1,$2,$3)",
                    tenant,
                    ledger,
                    fact.observation_id,
                )
                == 1
            )
        assert found is None
        found = await register_followup()
        return found

    try:
        repo = RecoveryObservationRepository(async_sessionmaker(engine))
        result = await investigate_observation(repo, target, version=4, query_and_register=inspect)
        assert (result.initial_sequence, result.followup_sequence) == (5, 6)
        replay = await investigate_observation(repo, target, version=4, query_and_register=inspect)
        assert (replay.initial_sequence, replay.followup_sequence) == (5, None)
        assert found is not None
        async with connect_as(recovery_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            assert (
                await db.fetchval(
                    "SELECT reconciliation_api.resolve_success($1,$2,$3,$4,6)",
                    tenant,
                    task,
                    ledger,
                    found.observation,
                )
                == 8
            )
    finally:
        await engine.dispose()
    print("Committed recovery claim preceded one read-only provider query and follow-up receipt")


async def _exercise_evidence_revocation_wait(
    login: str, sessions, envelope: RecoveryEvidenceEnvelope, key: Ed25519PrivateKey
) -> None:
    """锁等待由 PostgreSQL 实际观测；撤销提交后旧 Verifier 写入被拒绝。"""
    pending = None
    try:
        async with connect_as("postgres") as admin, connect_as("postgres") as observer:
            async with admin.transaction():
                await admin.execute(
                    "UPDATE public.worker_provider_trust_keys SET revoked_at=clock_timestamp() "
                    "WHERE (tenant_id,signing_key_id)=($1,$2)",
                    envelope.fact.tenant_id,
                    envelope.signing_key_id,
                )
                pending = asyncio.create_task(
                    register_verified_evidence(
                        sessions, envelope, envelope.sign(key), key.public_key()
                    )
                )
                async with asyncio.timeout(1):
                    while not await observer.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM pg_stat_activity a WHERE a.usename=$1 "
                        "AND $2=ANY(pg_blocking_pids(a.pid)))",
                        login,
                        admin.get_server_pid(),
                    ):
                        await asyncio.sleep(0.01)
                print("Evidence registration observed a real PostgreSQL wait on Key revocation")
            with pytest.raises(DBAPIError) as denied:
                await pending
            assert denied.value.orig.sqlstate == "42501"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def _exercise_recovery_observation(
    fact: RecoveryEvidenceFact, *, manual: bool, defer: bool
) -> None:
    """验证隔离恢复领取、代次接管、事务回滚及历史回执读回。"""
    tenant, task, ledger = fact.tenant_id, fact.task_id, fact.ledger_id
    args = tenant, task, ledger, fact.observation_id
    claim = "SELECT recovery_observation_api.claim($1,$2,$3,$4)"
    adopt = "SELECT recovery_observation_api.adopt($1,$2,$3,$4,$5,$6)"
    receipt = "SELECT recovery_observation_api.read_receipt($1,$2,$3,$4)"
    async with connect_as("postgres") as admin, admin.transaction():
        logins = [await _seed_recovery_login(admin, tenant, task, "RECONCILE") for _ in range(2)]

    async def call(login: str, operation: str, *params: object):
        async with connect_as(login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            return await db.fetchval(operation, *params)

    tokens = await asyncio.gather(*(call(login, claim, *args) for login in logins))
    assert sorted(tokens, key=lambda token: token or 0) == [None, 1]
    winner, successor = logins[tokens.index(1)], logins[tokens.index(None)]
    async with connect_as("postgres") as admin:
        await admin.execute(
            "UPDATE public.worker_evidence_processing_todos "
            "SET claim_until=now()-interval '1 second' "
            "WHERE (tenant_id,ledger_id,observation_id)=($1,$2,$3)",
            tenant,
            ledger,
            fact.observation_id,
        )
        version = await admin.fetchval(
            "SELECT version FROM public.worker_side_effects WHERE (tenant_id,id)=($1,$2)",
            tenant,
            ledger,
        )
    assert await call(successor, claim, *args) == 2
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await call(winner, adopt, *args, 1, version)
    if defer:
        errors = load_fixture(
            "recovery/observation_retry.json",
            schema="recovery_observation_retry.schema.json",
            expected_version=1,
        )
        pause = "SELECT recovery_observation_api.defer($1,$2,$3,$4,$5,$6)"
        assert await call(successor, pause, *args, 2, errors["transient_error"]) is False
        assert await call(winner, claim, *args) is None
        async with connect_as("postgres") as admin:
            await admin.execute(
                "UPDATE public.worker_evidence_processing_todos "
                "SET next_retry_at=clock_timestamp() "
                "WHERE (tenant_id,ledger_id,observation_id)=($1,$2,$3)",
                tenant,
                ledger,
                fact.observation_id,
            )
        assert await call(winner, claim, *args) == 3
        assert await call(winner, pause, *args, 3, errors["manual_error"]) is True
        assert await call(successor, claim, *args) is None
        assert await call(successor, receipt, *args) is None
        return

    child = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("recovery_abort_probe.py")),
        successor,
        *(str(value) for value in (*args, 2, version)),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        assert child.stdout is not None
        assert (await asyncio.wait_for(child.stdout.readline(), 8)).strip() == b"UNCOMMITTED"
    finally:
        if child.returncode is None:
            child.kill()
        assert await child.wait() != 0
    print("Recovery process killed after database writes and before commit")
    assert await call(successor, receipt, *args) is None
    engine = create_async_engine(
        make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"]).set(username=successor)
    )
    repo = RecoveryObservationRepository(async_sessionmaker(engine))
    target = ObservationTarget(*args)
    try:
        assert await repo.adopt(target, claim=2, version=version) == version + 1
        assert await repo.read_receipt(target) == version + 1
        assert await repo.adopt(target, claim=2, version=version) == version + 1
        assert await repo.claim(target) is None
    finally:
        await engine.dispose()
    assert await call(winner, claim, *args) is None
    async with connect_as("postgres") as admin:
        assert tuple(
            await admin.fetchrow(
                "SELECT effect_status,version FROM public.worker_side_effects "
                "WHERE (tenant_id,id)=($1,$2)",
                tenant,
                ledger,
            )
        ) == ("UNKNOWN", version + 1)
    resolve = (
        "SELECT reconciliation_api.resolve_sealed_rejection($1,$2,$3,$4,$5)"
        if fact.outcome == "FAILED_CONFIRMED"
        else "SELECT reconciliation_api.resolve_success($1,$2,$3,$4,$5)"
    )
    read = "SELECT reconciliation_api.read_receipt($1,$2,$3,$4)"
    assert await call(winner, read, *args) is None
    if fact.outcome == "INCONCLUSIVE":
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await call(successor, resolve, *args, version + 1)
        return
    if manual:
        await _exercise_manual_reconciliation(fact, successor, version + 1)
    else:
        pending = None
        try:
            async with connect_as(winner) as resolving, connect_as("postgres") as observer:
                async with resolving.transaction():
                    await resolving.execute(_CONTEXT, str(tenant))
                    assert await resolving.fetchval(resolve, *args, version + 1) == version + 3
                    pending = asyncio.create_task(call(successor, resolve, *args, version + 1))
                    async with asyncio.timeout(1.5):
                        while not await observer.fetchval(
                            "SELECT EXISTS(SELECT 1 FROM pg_stat_activity a WHERE a.usename=$1 "
                            "AND $2=ANY(pg_blocking_pids(a.pid)))",
                            successor,
                            resolving.get_server_pid(),
                        ):
                            await asyncio.sleep(0.01)
                    print("Contending reconciliation waited for original receipt")
                assert await pending == version + 3
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        assert await call(successor, resolve, *args, version + 1) == version + 3
    assert await call(winner, read, *args) == version + 3
    async with connect_as("postgres") as admin:
        assert tuple(
            await admin.fetchrow(
                "SELECT effect_status,version,external_reference FROM public.worker_side_effects "
                "WHERE (tenant_id,id)=($1,$2)",
                tenant,
                ledger,
            )
        ) == (fact.outcome, version + 3, fact.external_reference)


async def _exercise_manual_reconciliation(
    fact: RecoveryEvidenceFact, executor: str, version: int
) -> None:
    tenant, task, ledger = fact.tenant_id, fact.task_id, fact.ledger_id
    args = (tenant, task, ledger, fact.observation_id)
    request = "SELECT reconciliation_api.request_review($1,$2,$3,$4,$5,$6)"
    decide = "SELECT reconciliation_api.decide_review($1,$2,$3,$4)"
    resolve = "SELECT reconciliation_api.resolve_approved_success($1,$2,$3,$4,$5,$6)"

    async def call(login: str, operation: str, *params: object):
        async with connect_as(login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            return await db.fetchval(operation, *params)

    applicant = uuid4()
    async with connect_as("postgres") as admin, admin.transaction():
        requester = await _unique_login(admin, "reconciliation_requester")
        self_approver = await _unique_login(admin, "reconciliation_approver")
        approver = await _unique_login(admin, "reconciliation_approver")
        revoker = await _unique_login(admin, "reconciliation_approver")
        for login, actor, purpose in (
            (requester, applicant, "REQUEST"),
            (self_approver, applicant, "APPROVE"),
            (approver, uuid4(), "APPROVE"),
            (revoker, uuid4(), "REVOKE"),
            (executor, uuid4(), "EXECUTE"),
        ):
            await admin.execute(
                "INSERT INTO public.worker_reconciliation_human_scopes"
                " VALUES($1,$2,$3,$4,$5,now()+interval '5 minutes',NULL)",
                tenant,
                task,
                login,
                actor,
                purpose,
            )
    manual_fixture = load_fixture(
        "manual_approval/late_confirmation.json",
        schema="manual_reconciliation_reason.schema.json",
        expected_version=1,
    )
    reason = manual_fixture["reason_code"]
    approval = await call(requester, request, *args, version, reason)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await call(self_approver, decide, tenant, task, approval, "APPROVE")
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await call(
            executor, "SELECT reconciliation_api.resolve_success($1,$2,$3,$4,$5)", *args, version
        )
    await call(approver, decide, tenant, task, approval, "APPROVE")
    pending = None
    try:
        async with connect_as(revoker) as revocation, connect_as("postgres") as observer:
            async with revocation.transaction():
                await revocation.execute(_CONTEXT, str(tenant))
                await revocation.fetchval(decide, tenant, task, approval, "REVOKE")
                pending = asyncio.create_task(call(executor, resolve, *args, version, approval))
                async with asyncio.timeout(1.5):
                    while not await observer.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM pg_stat_activity a WHERE a.usename=$1 "
                        "AND $2=ANY(pg_blocking_pids(a.pid)))",
                        executor,
                        revocation.get_server_pid(),
                    ):
                        await asyncio.sleep(0.01)
                print("Manual reconciliation execution waited for approval revocation")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await pending
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
    fresh = await call(requester, request, *args, version, reason)
    await call(approver, decide, tenant, task, fresh, "APPROVE")
    assert await call(executor, resolve, *args, version, fresh) == version + 2
    assert await call(executor, resolve, *args, version, fresh) == version + 2
    async with connect_as("postgres") as admin:
        assert (
            await admin.fetchval(
                "SELECT actor_role FROM public.worker_side_effect_events "
                "WHERE (tenant_id,ledger_id,sequence)=($1,$2,$3)",
                tenant,
                ledger,
                version + 2,
            )
            == "HUMAN_RECONCILIATION"
        )


async def _seed_recovery_login(admin, tenant, task, purpose):
    principal = uuid4()
    login = await _unique_login(admin, "worker_recovery")
    await admin.execute(
        """INSERT INTO public.worker_recovery_principals
        (tenant_id,recovery_id,login_name,status,credential_version,created_at,expires_at)
        VALUES($1,$2,$3,'ACTIVE',1,now()-interval '1 minute',now()+interval '5 minutes')""",
        tenant,
        principal,
        login,
    )
    await admin.execute(
        """INSERT INTO public.worker_recovery_task_grants
        (tenant_id,task_id,recovery_id,grant_version,authorization_id,status,purposes,
         issued_by,issued_at,not_before,expires_at)
        VALUES($1,$2,$3,1,gen_random_uuid(),'ACTIVE',ARRAY[$4::text],
          $3,now()-interval '1 minute',now()-interval '1 minute',now()+interval '5 minutes')""",
        tenant,
        task,
        principal,
        purpose,
    )
    return login


async def _exercise_recovery_handoff(payload: ExecutionProofPayloadV2) -> None:
    """Gateway 被撤销后，两个 Recovery 会话只能形成一个 UNKNOWN 回执。"""
    tenant, task, ledger = payload.tenant_id, payload.task_id, payload.ledger_id
    async with connect_as("postgres") as admin, admin.transaction():
        logins = [
            await _seed_recovery_login(admin, tenant, task, "UNKNOWN_HANDOFF") for _ in range(2)
        ]

    async def handoff(login: str):
        async with connect_as(login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            return await db.fetchval(
                "SELECT recovery_handoff_api.handoff_unknown($1,$2,$3,$4,$5)",
                tenant,
                task,
                ledger,
                payload.generation,
                3,
            )

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await handoff(logins[0])
    async with (
        connect_as("postgres") as admin,
        connect_as("postgres") as observer,
        connect_as(logins[0]) as recovery,
    ):
        waiting = None
        try:
            async with recovery.transaction():
                await recovery.execute(_CONTEXT, str(tenant))
                async with admin.transaction():
                    await admin.execute(
                        "UPDATE public.worker_gateway_principals SET status='REVOKED',"
                        "revoked_at=clock_timestamp() WHERE (tenant_id,gateway_id)=($1,$2)",
                        tenant,
                        payload.gateway_id,
                    )
                    waiting = asyncio.create_task(
                        recovery.fetchval(
                            "SELECT recovery_handoff_api.handoff_unknown($1,$2,$3,$4,3)",
                            tenant,
                            task,
                            ledger,
                            payload.generation,
                        )
                    )
                    async with asyncio.timeout(1):
                        while admin.get_server_pid() not in await observer.fetchval(
                            "SELECT pg_blocking_pids($1)", recovery.get_server_pid()
                        ):
                            await asyncio.sleep(0.01)
                    print("Recovery handoff observed a real PostgreSQL wait on Gateway revocation")
                assert await waiting == 4
        finally:
            if waiting is not None and not waiting.done():
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
    assert await asyncio.gather(*(handoff(login) for login in logins)) == [4, 4]
    async with connect_as("postgres") as admin:
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.isolated_execution_dispatches WHERE tenant_id=$1",
                tenant,
            )
            == 0
        )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.worker_recovery_handoffs WHERE tenant_id=$1", tenant
            )
            == 1
        )


async def _exercise_consumption(tenant, task, proof, gateway_login):
    """实际 Gateway LOGIN 的消费回滚、首次回执与重复消费拒绝。"""
    consume = "SELECT * FROM execution_consumption_api.consume_permit($1,$2,$3)"
    read = "SELECT * FROM execution_consumption_api.read_receipt($1,$2,$3)"
    async with connect_as(gateway_login) as db:
        transaction = db.transaction()
        await transaction.start()
        try:
            await db.execute(_CONTEXT, str(tenant))
            assert (await db.fetchrow(consume, tenant, task, proof))["event_sequence"] == 3
        finally:
            await transaction.rollback()
        async with db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            assert await db.fetchrow(read, tenant, task, proof) is None
            receipt = await db.fetchrow(consume, tenant, task, proof)
            assert receipt["event_sequence"] == 3
        async with db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            assert await db.fetchrow(read, tenant, task, proof) == receipt
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with db.transaction():
                    await db.fetchrow(consume, tenant, task, proof)
    async with connect_as("postgres") as observer:
        row = await observer.fetchrow(
            "SELECT l.effect_status,a.permit_state,e.event_type "
            "FROM public.execution_consumption_receipts r "
            "JOIN public.worker_side_effects l ON (l.tenant_id,l.id)=(r.tenant_id,r.ledger_id) "
            "JOIN public.worker_side_effect_attempts a "
            "ON (a.tenant_id,a.permit_id)=(r.tenant_id,r.permit_id) "
            "JOIN public.worker_side_effect_events e ON (e.tenant_id,e.ledger_id,e.sequence)="
            "(r.tenant_id,r.ledger_id,r.event_sequence) WHERE (r.tenant_id,r.proof_id)=($1,$2)",
            tenant,
            proof,
        )
        assert tuple(row) == ("EXECUTING", "AUTHORIZED", "ATTEMPT_AUTHORIZED")


async def _exercise_dispatch(
    tenant, task, proof, gateway_login, wire, account, mode, *, inspect=None
):
    """消费提交后走真实 HTTP，独立关闭会话只读取持久观察。"""
    async with connect_as("postgres") as db, db.transaction():
        login = await _unique_login(db, "isolated_execution_sender")
        await db.execute(
            "INSERT INTO public.isolated_sender_scopes VALUES "
            "($1,$2,$3,gen_random_uuid(),$4,clock_timestamp()+interval '10 minutes',NULL)",
            tenant,
            task,
            login,
            account,
        )
    close = "SELECT * FROM isolated_dispatch_api.close_attempt($1,$2,$3)"
    async with connect_as(gateway_login) as db, db.transaction():
        await db.execute(_CONTEXT, str(tenant))
        for statement, args in (
            (close, (tenant, task, proof)),
            (
                "SELECT * FROM isolated_dispatch_api.claim($1,$2,$3,$4)",
                (tenant, task, proof, bytes(32)),
            ),
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with db.transaction():
                    await db.fetchrow(statement, *args)
    secret = secrets.token_bytes(32)
    journal_directory = TemporaryDirectory() if mode == "rejected-lost" else None
    journal = Path(journal_directory.name) / "provider-journal.json" if journal_directory else None
    server = MockFlightServer(secret, account, mode=mode, journal=journal)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    url = make_url(os.environ["TASK_KERNEL_TEST_MIGRATION_URL"])
    engine = create_async_engine(url.set(username=login))
    try:
        sessions = async_sessionmaker(engine)
        kwargs = dict(
            tenant=tenant,
            task=task,
            proof=proof,
            wire=wire,
            port=server.server_port,
            secret=secret,
            receipt_key=server.signing_key.public_key(),
            timeout=0.15 if mode == "timeout" else 2,
        )
        first, second = await asyncio.gather(
            dispatch_booking(sessions, **kwargs),
            dispatch_booking(sessions, **kwargs),
        )
        assert (first is None) != (second is None)
        result = first or second
        expected = {"success": "SUCCEEDED", "rejected": "FAILED_CONFIRMED"}.get(mode, "UNKNOWN")
        assert result.outcome == expected
        assert server.requests == 1
        assert len(server.orders) == int(mode not in {"rejected", "rejected-lost"})
        print(
            f"Mock HTTP {mode}: outcome={expected}, requests={server.requests}, "
            f"effects={len(server.orders)}"
        )
        async with connect_as(gateway_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            assert tuple(await db.fetchrow(close, tenant, task, proof)) == (expected, 4)
            assert tuple(await db.fetchrow(close, tenant, task, proof)) == (expected, 4)
        async with connect_as("postgres") as db:
            operation = await db.fetchval(
                "SELECT operation_id FROM public.isolated_execution_dispatches "
                "WHERE (tenant_id,proof_id)=($1,$2)",
                tenant,
                proof,
            )

        async def lookup():
            return await asyncio.to_thread(
                query_isolated_booking,
                port=server.server_port,
                query_secret=server.query_secret,
                query_key=server.query_key.public_key(),
                account=account,
                operation=operation,
                body_digest=hashlib.sha256(json.loads(wire)[7].encode()).digest(),
            )

        if inspect is not None:
            await inspect(lookup)
            assert server.requests == 1 and server.query_requests == 1
            return None, operation
        queried = await lookup()
        assert queried.outcome == {
            "rejected": "UNKNOWN",
            "rejected-lost": "FAILED_CONFIRMED",
        }.get(mode, "SUCCEEDED")
        assert server.requests == 1 and server.query_requests == 1
        return queried.reference, operation
    finally:
        await engine.dispose()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        server_thread.join(timeout=2)
        if journal_directory:
            journal_directory.cleanup()
