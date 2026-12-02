# 第二阶段 2.2 前端工程验收

## 目录与新增文件

开始前已阅读根目录与 frontend 的 AGENTS.md，以及 PRD、目录设计与总体架构。frontend 中已有的规范文件和目录均已保留。下列树中，除 frontend/AGENTS.md 和既有目录外，列出的文件均为本次新增。另新增本验收报告。

~~~text
frontend/
├── AGENTS.md
├── .prettierignore
├── .prettierrc.json
├── eslint.config.js
├── index.html
├── package.json
├── package-lock.json
├── tsconfig.json
├── vite.config.ts
├── src/
│   ├── App.vue
│   ├── main.ts
│   ├── api/
│   │   ├── AGENTS.md
│   │   ├── http.ts
│   │   └── types/http.ts
│   ├── assets/
│   ├── components/
│   ├── composables/
│   ├── config/http.ts
│   ├── features/
│   │   ├── auth/LoginPage.vue
│   │   └── dashboard/DashboardPage.vue
│   ├── layouts/WorkspaceLayout.vue
│   ├── router/index.ts
│   ├── stores/user.ts
│   ├── styles/global.css
│   ├── types/{session.ts,vite-env.d.ts}
│   └── utils/
└── tests/
~~~

空目录用于本地骨架，实际文件加入后由 Git 跟踪。

## 技术栈与核心配置

| 类别 | 实测版本 |
| --- | --- |
| 运行环境 | Node.js 24.22.3、npm 10.5.2 |
| 应用 | Vue 3.5.46、Element Plus 2.14.9、Pinia 3.0.4、Vue Router 4.6.5、Axios 1.21.1 |
| 编译 | Vite 6.4.6、@vitejs/plugin-vue 5.2.4、TypeScript 5.8.3、vue-tsc 2.2.12 |
| 代码检查及格式 | ESLint 9.39.4、typescript-eslint 8.74.0、eslint-plugin-vue 10.13.0、Prettier 3.10.1 |

Vite 加载 Vue 插件，TypeScript 启用 strict，组件使用 Composition API 和 script setup。应用入口全局注册 Element Plus（简体中文）、Pinia、Vue Router 和全局样式。ESLint 使用 flat config，分别解析 Vue 模板和 TypeScript，Prettier 负责格式。npm 锁文件固定实际依赖树。

开始检查时默认 Node 为 20.13.1。首次安装返回依赖引擎警告，最终用本机已有的 Node 24.22.3 启动 npm CLI 重跑安装，安装通过且无引擎警告。package.json 要求 Node 22.13+ 的 22.x 或 Node 24+。

在满足版本要求的终端进入 frontend，运行 `npm install` 与 `npm run dev` 可启动演示。生产构建使用 `npm run build`。

## 页面与状态

- **/** 为工作台，包含侧栏、顶部访客与租户区域、平台名称、三个指标和最近任务。统计与任务均为标记的演示数据。
- **/login** 为登录占位，通过链接返回工作台。Pinia 仅在内存保存用户摘要、租户摘要与登录状态。路由以 `requiresSession` 预留后续会话校验契约，当前演示工作台公开访问。
- 生产部署使用浏览器 History 路由，静态服务器需把页面深链接回退到 index.html。

## 请求入口

`src/api/http.ts` 是唯一的 Axios 实例入口。Base URL 取公开配置 `VITE_API_BASE_URL`，默认 `/api`，超时 10 秒。请求拦截器统一 Accept，保留 Axios 对请求体类型的处理。响应拦截器将 401、403、404、5xx、超时、网络错误与取消转换为类型化错误。客户端以安全提示和状态码反馈，原始响应内容与请求配置留在传输边界。页面当前使用静态演示数据。

## AGENTS.md 实际加载检查

以本机 Codex CLI 0.167.0 运行 `codex debug prompt-input` 生成本地提示输入，仅核对三个规则标记。该诊断未调用外部模型。

| 工作目录 | 根规范 | 前端规范 | API 规范 |
| --- | --- | --- | --- |
| frontend/ | 已加载，命中「关键业务逻辑使用中文注释」 | 已加载，命中「审批与预订确认分别展示」 | 不在目录链内 |
| frontend/src/api/ | 已加载 | 已加载 | 已加载，命中「唯一 Axios 实例创建位置」 |

## 验证结果

| 检查 | 结果 |
| --- | --- |
| `npm install --no-audit --no-fund` | Node 24 下通过 |
| `npm run build` | 通过，输出 dist，Vite 报告入口 JS 分块超过 500 kB |
| `npm run type-check` | 通过 |
| `npm run lint` | 通过 |
| `npm run format:check` | 通过 |
| HTTP 请求封装 | Axios 本地适配器验证请求头和超时设置，401、403、404、500、超时、网络及取消分类通过 |
| 本地预览 | / 和 /login 均返回 200，编译后的入口脚本可获取 |

## 遗留问题

Element Plus 全局注册使入口 JS 约 1,070.77 kB，gzip 约 353.54 kB。后续可评估组件按需导入及缓存策略。此次完成 HTTP 级冒烟检查，浏览器渲染和交互、真实后端会话和权限、业务接口在对应阶段验证。当前停在 2.2，等待人工验收。
