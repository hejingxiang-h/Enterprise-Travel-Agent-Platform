"""审批主体从真实 PostgreSQL 会话派生，覆盖审批和撤销入口。"""

import asyncio
import json
import os
import secrets
from dataclasses import replace
from datetime import timedelta
from threading import Thread
from uuid import uuid4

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
from app.workers.permit_command_repository import PermitCommandRequest
from app.workers.trusted_request import ConnectorBinding, canonical_json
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
        await _exercise_dispatch(
            tenant, task, payload.proof_id, gateway_login, compiled.wire, binding.account_ref, mode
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


async def _exercise_dispatch(tenant, task, proof, gateway_login, wire, account, mode):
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
    server = MockFlightServer(secret, account, mode=mode)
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
        assert len(server.orders) == int(mode != "rejected")
        print(
            f"Mock HTTP {mode}: outcome={expected}, requests={server.requests}, "
            f"effects={len(server.orders)}"
        )
        async with connect_as(gateway_login) as db, db.transaction():
            await db.execute(_CONTEXT, str(tenant))
            assert tuple(await db.fetchrow(close, tenant, task, proof)) == (expected, 4)
            assert tuple(await db.fetchrow(close, tenant, task, proof)) == (expected, 4)
    finally:
        await engine.dispose()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        server_thread.join(timeout=2)
