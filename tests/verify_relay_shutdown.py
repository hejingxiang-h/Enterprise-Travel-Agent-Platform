"""操控一次性 Compose 工程，验证真实 Relay 的停机边界。"""

import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4


class ShutdownMatrix:
    def __init__(self, project, override, directory):
        assert re.fullmatch(r"relay-audit-[a-f0-9]{8}", project)
        self.directory = Path(directory)
        self.compose = [
            "docker",
            "compose",
            "-f",
            "compose.yaml",
            "-f",
            override,
            "-p",
            project,
            "--profile",
            "relay-test",
        ]
        self.psql = [
            *self.compose,
            "exec",
            "-T",
            "postgres",
            "psql",
            "-X",
            "-qAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "relay_test_compose",
        ]

    @staticmethod
    def run(command, **kwargs):
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=40,
            **kwargs,
        )
        if result.returncode:
            raise AssertionError(f"Isolation command failed: {result.stderr.strip()}")
        return result.stdout.strip()

    @staticmethod
    def wait(condition, label, seconds=16):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            if result := condition():
                return result
            sleep(0.025)
        raise AssertionError(f"Missing shutdown evidence: {label}")

    def query(self, sql):
        return self.run(self.psql, input=sql)

    def seed(self):
        tenant, user, agent, session, task, event = [str(uuid4()) for _ in range(6)]
        self.query(f"""
            BEGIN;
            INSERT INTO tenants (id,name,status) VALUES ('{tenant}','shutdown-fixture','ACTIVE');
            INSERT INTO users (tenant_id,id,subject,status)
                VALUES ('{tenant}','{user}','fixture','ACTIVE');
            INSERT INTO agents (tenant_id,id,code,version,graph_ref,status)
                VALUES ('{tenant}','{agent}','fixture',1,'fixture','PUBLISHED');
            INSERT INTO agent_sessions (tenant_id,id,user_id,status)
                VALUES ('{tenant}','{session}','{user}','ACTIVE');
            INSERT INTO agent_tasks
              (tenant_id,id,session_id,agent_id,actor_id,thread_id,status,version,
               deadline,input_ref,version_snapshot)
            VALUES ('{tenant}','{task}','{session}','{agent}','{user}','{task}','PENDING',1,
                    clock_timestamp()+interval '1 hour','fixture:shutdown','{{}}');
            INSERT INTO outbox_events
              (tenant_id,id,task_id,kind,aggregate_type,aggregate_id,event_key,schema_version,payload)
            VALUES ('{tenant}','{event}','{task}','task.created','TASK','{task}',
                    'task.created:'||'{task}',1,jsonb_build_object(
                    'event_id','{event}','event_type','task.created','aggregate_type','TASK',
                    'aggregate_id','{task}','schema_version',1));
            COMMIT;
        """)
        return event

    def snapshot(self, event):
        return json.loads(
            self.query(f"""
            SELECT json_build_object('tenant',e.tenant_id,'event',e.id,'status',e.status,
                'claim',e.claim_token,'owner',e.claimed_by,'count',e.publish_attempts,
                'attempts',COALESCE((SELECT json_agg(json_build_object(
                    'id',a.attempt_id,'state',a.status,'result',a.publish_result,
                    'token',a.claim_token,'budget',a.budget_state) ORDER BY a.attempt_no)
                    FROM outbox_publish_attempts a WHERE a.event_id=e.id),'[]'::json))
            FROM outbox_events e WHERE e.id='{event}';
        """)
        )

    def queue_count(self, event):
        output = self.run(
            [
                *self.compose,
                "exec",
                "-T",
                "redis",
                "sh",
                "-ec",
                'REDISCLI_AUTH="$COMPOSE_REDIS_PASSWORD" redis-cli --raw -n 1 '
                "LRANGE travel.harness.relay_test 0 -1",
            ]
        )
        return sum(json.loads(line)["headers"]["id"] == event for line in output.splitlines())

    @contextmanager
    def hold_row(self, event):
        with subprocess.Popen(
            self.psql,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as holder:
            try:
                holder.stdin.write(
                    "BEGIN; SET LOCAL lock_timeout='2s'; "
                    f"SELECT id FROM outbox_events WHERE id='{event}' FOR UPDATE;\n"
                )
                holder.stdin.flush()
                assert holder.stdout.readline().strip() == event
                yield
            finally:
                if holder.poll() is None:
                    holder.communicate("ROLLBACK;\n", timeout=6)

    def marker(self, case, phase):
        return self.directory / f"{case}.{phase}"

    def create_relay(self, case, stage):
        env = {**os.environ, "RELAY_SHUTDOWN_CASE": case, "RELAY_SHUTDOWN_STAGE": stage}
        self.run([*self.compose, "up", "-d", "--no-deps", "--force-recreate", "relay"], env=env)
        return self.run([*self.compose, "ps", "-q", "relay"])

    def stop_command(self, relay, case, grace):
        stopped = subprocess.Popen(
            ["docker", "stop", "-t", str(grace), relay],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.wait(lambda: self.marker(case, "sigterm").exists(), "real SIGTERM marker", 5)
            return stopped
        except BaseException:
            stopped.communicate(timeout=20)
            raise

    def verify_exit(self, stopped, relay, expected):
        _, error = stopped.communicate(timeout=20)
        assert stopped.returncode == 0, error
        code = self.run(["docker", "inspect", "-f", "{{.State.ExitCode}}", relay])
        assert code == str(expected), code

    def verify_recovered(self, case, event, before, stage):
        self.query(f"UPDATE outbox_events SET claim_until=clock_timestamp() WHERE id='{event}';")
        recovery = self.create_relay(case + "-recovery", "none")
        after = self.wait(
            lambda: s if (s := self.snapshot(event))["status"] == "PUBLISHED" else None,
            "new Relay published original event",
        )
        old, new = after["attempts"]
        assert (old["state"], old["result"], old["budget"]) == (
            "FINALIZED",
            "PUBLISH_UNKNOWN",
            "SPENT",
        )
        assert old["token"] == before["claim"] != new["token"]
        assert (new["state"], new["result"], after["claim"]) == ("FINALIZED", "PUBLISHED", None)
        assert after["event"] == event and self.queue_count(event) == (
            2 if stage == "received" else 1
        )
        assert (
            self.query(f"""
            SET ROLE relay_service;
            SELECT relay_api.finalize_publish('{before["tenant"]}','{event}','{before["claim"]}',
                '{before["owner"]}','{old["id"]}','PUBLISHED',NULL,false);
        """)
            == "f"
        )
        assert self.snapshot(event) == after
        self.run(["docker", "stop", "-t", "12", recovery])
        print(f"{case}: takeover same event_id={event}; prior UNKNOWN; stale write rejected")

    def check(self, stage, forced=False):
        case = stage + ("-forced" if forced else "-grace")
        event = self.seed()
        relay = self.create_relay(case, stage)
        self.wait(lambda: self.marker(case, "reached").exists(), stage)
        before = self.snapshot(event)
        assert before["status"] == "PUBLISHING" and before["claim"]
        state = before["attempts"][0]["state"] if before["attempts"] else None
        assert state == {"claimed": None, "reserved": "RESERVED"}.get(stage, "STARTED")
        broker_received = stage in {"received", "confirming"}
        assert self.queue_count(event) == int(broker_received)
        # 进程停在发送边界时，独立事务能够立刻取同一行锁。
        assert (
            self.query(f"SELECT id FROM outbox_events WHERE id='{event}' FOR UPDATE NOWAIT;")
            == event
        )
        sentinel = self.seed()
        if stage == "confirming":
            with self.hold_row(event):
                self.marker(case, "release").touch()
                self.wait(
                    lambda: (
                        self.query(
                            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                            "WHERE usename='relay_service' AND wait_event_type='Lock' "
                            "AND query LIKE '%finalize_publish%');"
                        )
                        == "t"
                    ),
                    "real database confirmation waiting for lock",
                    3,
                )
                stopped = self.stop_command(relay, case, 12)
        else:
            stopped = self.stop_command(relay, case, 2 if forced else 12)
            if not forced:
                self.marker(case, "release").touch()
        self.verify_exit(stopped, relay, 137 if forced else 0)
        assert self.snapshot(sentinel)["status"] == "PENDING"
        # 仅退役此次新建的隔离哨兵，防止下个用例领取。
        self.query(f"UPDATE outbox_events SET status='FAILED' WHERE id='{sentinel}';")
        if forced:
            assert self.snapshot(event) == before
            self.verify_recovered(case, event, before, stage)
        else:
            after = self.snapshot(event)
            assert (after["status"], after["claim"], after["count"]) == ("PUBLISHED", None, 1)
            assert after["attempts"][0]["result"] == "PUBLISHED"
            assert self.queue_count(event) == 1
        print(f"{case}: SIGTERM observed; state={state}; sentinel untouched; exit verified")


if __name__ == "__main__":
    matrix = ShutdownMatrix(*sys.argv[1:])
    assert matrix.query("SELECT current_database();") == "relay_test_compose"
    for boundary in ("claimed", "reserved", "started", "received", "confirming"):
        matrix.check(boundary)
    for boundary in ("started", "received"):
        matrix.check(boundary, forced=True)
