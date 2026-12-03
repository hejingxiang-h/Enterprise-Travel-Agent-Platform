# PHASE 3.3-B 前置审计 · 发布预约表 DDL 草案

## 整改增量

`20261203_11` 保留预约表及历史记录，新增 `relay_operator_bindings`、`relay_requeue_approvals`、`relay_requeue_receipt_checks` 和 `relay_requeue_audit`，均启用 FORCE RLS。审计按租户、操作者和请求 ID 去重，按租户、事件和周期唯一。追加周期最多两个，每周期复用 8 次发布预算，预约序号连续。审计附原错误分类及批准记录。受限函数校验真实 PostgreSQL 登录角色与操作员绑定，显式拒绝超级用户、BYPASSRLS 和生产库。有效的 ABSENT 证据只代表隔离环境里允许尝试；缺失、过期或任意已知回执均拒绝。3.3-C 的实际回执必须与同一 Outbox 行锁一致。

本草案沿用独立预约表、租户复合引用、函数专用角色和现有四种 Outbox 状态。表约束负责合法行形状，触发器负责不可逆状态转移，受限函数负责令牌、跨行额度和事务边界。以下 SQL 为评审材料。

## 表、索引和状态约束

```sql
CREATE TABLE public.outbox_publish_attempts (
    tenant_id uuid NOT NULL,
    attempt_id uuid NOT NULL,
    event_id uuid NOT NULL,
    claim_token uuid NOT NULL,
    budget_cycle integer NOT NULL,
    attempt_no bigint NOT NULL,
    status text NOT NULL,
    budget_state text NOT NULL,
    reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    publish_started_at timestamptz,
    finalized_at timestamptz,
    publish_result text,
    error_code text,
    confirm_retry_count integer NOT NULL DEFAULT 0,
    CONSTRAINT pk_outbox_publish_attempts PRIMARY KEY (tenant_id, attempt_id),
    CONSTRAINT fk_outbox_publish_attempts_event FOREIGN KEY (tenant_id, event_id)
        REFERENCES public.outbox_events (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_outbox_publish_attempts_claim UNIQUE (tenant_id, event_id, claim_token),
    CONSTRAINT uq_outbox_publish_attempts_number UNIQUE (tenant_id, event_id, attempt_no),
    CONSTRAINT ck_outbox_publish_attempts_count
        CHECK (budget_cycle >= 0 AND attempt_no >= 1 AND confirm_retry_count >= 0),
    CONSTRAINT ck_outbox_publish_attempts_safe_error
        CHECK (error_code IS NULL OR error_code ~ '^[A-Z][A-Z0-9_]{0,63}$'),
    CONSTRAINT ck_outbox_publish_attempts_time CHECK (
        (publish_started_at IS NULL OR publish_started_at >= reserved_at)
        AND (finalized_at IS NULL OR finalized_at >= COALESCE(publish_started_at, reserved_at))
    ),
    CONSTRAINT ck_outbox_publish_attempts_shape CHECK ((
        (status = 'RESERVED' AND budget_state = 'HELD'
            AND publish_started_at IS NULL AND finalized_at IS NULL
            AND publish_result IS NULL AND error_code IS NULL AND confirm_retry_count = 0)
        OR (status = 'STARTED' AND budget_state = 'HELD'
            AND publish_started_at IS NOT NULL AND finalized_at IS NULL
            AND publish_result IS NULL AND error_code IS NULL)
        OR (status = 'FINALIZED' AND finalized_at IS NOT NULL AND (
            (publish_result = 'NOT_ATTEMPTED' AND budget_state = 'RELEASED'
                AND error_code IS NOT NULL)
            OR (publish_started_at IS NOT NULL AND (
                (publish_result = 'PUBLISHED' AND budget_state = 'SPENT' AND error_code IS NULL)
                OR (publish_result = 'PUBLISH_UNKNOWN' AND budget_state = 'SPENT'
                    AND error_code IS NOT NULL)
                OR (publish_result = 'FAILED_CONFIRMED' AND error_code IS NOT NULL AND (
                    budget_state = 'SPENT'
                    OR (budget_state = 'RELEASED' AND error_code = 'BROKER_AUTH_FAILED')
                ))
            ))
        ))
    ) IS TRUE)
);

CREATE UNIQUE INDEX uq_outbox_publish_attempts_active
    ON public.outbox_publish_attempts (tenant_id, event_id)
    WHERE status IN ('RESERVED', 'STARTED');

CREATE INDEX ix_outbox_publish_attempts_budget
    ON public.outbox_publish_attempts (tenant_id, event_id, budget_cycle)
    WHERE budget_state IN ('HELD', 'SPENT');
```

所有形状判断使用 `IS TRUE` 排除 SQL NULL 绕过。时间列由函数使用数据库时间填写。完成记录的错误码由函数白名单补充校验。复合唯一索引支持按事件读取历史。

## 状态转移保护

```sql
CREATE FUNCTION public.check_publish_attempt_transition()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'RESERVED' THEN
            RAISE EXCEPTION 'attempt must begin reserved' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF (NEW.tenant_id, NEW.attempt_id, NEW.event_id, NEW.claim_token,
        NEW.budget_cycle, NEW.attempt_no, NEW.reserved_at)
        IS DISTINCT FROM
       (OLD.tenant_id, OLD.attempt_id, OLD.event_id, OLD.claim_token,
        OLD.budget_cycle, OLD.attempt_no, OLD.reserved_at) THEN
        RAISE EXCEPTION 'attempt identity is immutable' USING ERRCODE = '23514';
    END IF;

    IF (
        (OLD.status = 'RESERVED' AND NEW.status = 'STARTED'
            AND NEW.confirm_retry_count = 0)
        OR (OLD.status = 'RESERVED' AND NEW.status = 'FINALIZED'
            AND NEW.publish_result = 'NOT_ATTEMPTED'
            AND NEW.publish_started_at IS NULL AND NEW.confirm_retry_count = 0)
        OR (OLD.status = 'STARTED' AND NEW.status = 'STARTED'
            AND NEW.publish_started_at = OLD.publish_started_at
            AND NEW.confirm_retry_count::bigint = OLD.confirm_retry_count::bigint + 1)
        OR (OLD.status = 'STARTED' AND NEW.status = 'FINALIZED'
            AND NEW.publish_started_at = OLD.publish_started_at
            AND NEW.confirm_retry_count = OLD.confirm_retry_count)
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'invalid attempt state transition' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.check_publish_attempt_transition() FROM PUBLIC;

CREATE TRIGGER enforce_publish_attempt_transition
BEFORE INSERT OR UPDATE ON public.outbox_publish_attempts
FOR EACH ROW EXECUTE FUNCTION public.check_publish_attempt_transition();
```

## RLS、角色和数据库函数边界

状态触发器是 invoker 函数，无直接调用授权。沿用已收紧 CREATE 权限的 public schema，迁移身份无需取得数据库级 CREATE 权限。

```sql
ALTER TABLE public.outbox_publish_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.outbox_publish_attempts FORCE ROW LEVEL SECURITY;
REVOKE ALL ON public.outbox_publish_attempts FROM PUBLIC;
REVOKE ALL ON public.outbox_publish_attempts FROM app_runtime, relay_service;

CREATE POLICY publish_attempts_owner_select ON public.outbox_publish_attempts
    FOR SELECT TO relay_function_owner USING (true);
CREATE POLICY publish_attempts_owner_insert ON public.outbox_publish_attempts
    FOR INSERT TO relay_function_owner WITH CHECK (true);
CREATE POLICY publish_attempts_owner_update ON public.outbox_publish_attempts
    FOR UPDATE TO relay_function_owner USING (true) WITH CHECK (true);

GRANT SELECT (tenant_id, attempt_id, event_id, claim_token, budget_cycle, attempt_no,
    status, budget_state, reserved_at, publish_started_at, finalized_at,
    publish_result, error_code, confirm_retry_count)
    ON public.outbox_publish_attempts TO relay_function_owner;
GRANT INSERT (tenant_id, attempt_id, event_id, claim_token, budget_cycle, attempt_no, status,
    budget_state, reserved_at)
    ON public.outbox_publish_attempts TO relay_function_owner;
GRANT UPDATE (status, budget_state, publish_started_at, finalized_at,
    publish_result, error_code, confirm_retry_count)
    ON public.outbox_publish_attempts TO relay_function_owner;
```

角色由授权部署身份预建。迁移角色持有对象所有权，运行身份不持有其成员关系。relay_function_owner 为独立 NOLOGIN，既无 SUPERUSER、BYPASSRLS，也不拥有表或可由服务登录身份 SET ROLE。跨租户策略只面向该函数所有者。Relay、app_runtime、Resolver 和 Worker 身份无预约表权，授权通过窄函数签名。函数定义阶段与撤销 PUBLIC EXECUTE 同事务部署，固定 search_path、限定 schema，并验证传递成员关系。Resolver 如需预约资格只通过窄布尔检查获得结论。

数据库函数在单事件事务锁定 Outbox，再按设计检查回执和预约。创建预约前校验当前令牌、数据库截止和剩余额度，按周期汇总 HELD/SPENT，递增事件累计预约数并创建 RESERVED。调用授权改 STARTED；确认或失败在同事务收尾预约与 Outbox。确认重试使用原 attempt_id，并校验 T_confirm 剩余截止和有限次数。接管选中已过期 Outbox 时，先处理旧预约再发新令牌：RESERVED 释放为 NOT_ATTEMPTED，STARTED 缺证据时记 PUBLISH_UNKNOWN 并消耗额度。只有当前持有者可提交该代结果；接管者可按上述有限规则收尾旧代，旧持有者一律 CAS 零行。明确系统级 Redis 认证拒绝可释放预算，按真实调用统计。上述跨行与证据判定属于数据库函数契约，不能只靠 CHECK，也不允许调用方直接 DML。

## 历史、回退和验收

人工重排在同一事件锁下写独立审批审计和周期额度。保留原 event_id、预约序号及所有终态，旧记录无预约为合法历史。发布历史、回执和待对账事件处于审计保留窗口时不得清除。运行角色无 DELETE 或 TRUNCATE 权。未来按批准的保留策略先归档再执行独立维护，外键禁止级联抹除证据。若已产生预约，回退前需要停派发并保全数据，不自动丢表。

工程验证须覆盖合法形状、NULL 绕过拒绝、非法初态/转移、终态篡改、重复活跃预约、跨租户引用、过期令牌和并发周期额度；在真实角色及 FORCE RLS 下复验表权、函数权和归档边界。
