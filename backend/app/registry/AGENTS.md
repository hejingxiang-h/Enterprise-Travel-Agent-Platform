# backend/app/registry 开发规范

## 模块职责

统一管理 Tool、Model、Prompt、MCP 和 Skill，维护 Tool Gateway 调用契约。

## 允许依赖

身份和授权端口、配置仓储、审计接口及已登记执行适配器。

## 禁止依赖

Agent 图内部状态、前端实现、其他业务模块私有仓储。

## 开发规范

发布版本保留不可变定义和追踪标识。Gateway 授权后执行 Schema 校验、审批核验、限流、超时和结果校验。Skill 由 Harness 编排，定义与契约由 Registry 管理。

## 安全要求

租户级访问控制，密钥使用引用，MCP 发现结果先审查再发布，执行时实施出站限制。

## 测试要求

覆盖版本锁定、Schema 漂移、权限拒绝、超时及 Gateway 绕行防护。

## 文档要求

同步注册数据契约、路由统计口径及 Tool 和 Skill 版本。
