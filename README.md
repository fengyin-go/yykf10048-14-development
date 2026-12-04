# 租约调度网关

接收执行请求，按任务类型分配带过期时间的租约并核对抗体回执与超时回收。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/HandoffView.vue        优雅停服批量移交专用视图
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/handoff.py   批量移交固定路径接口（先于通用路由注册）
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/handoff.py  批量移交表与逐条接班受理
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 接收端点 | `endpoint` | 接收端点 | 端点地址、协议类型、认证方式 |
| 租约分配 | `lease` | 租约 | 租约编号、任务类型、分配时间 |
| 回执核验 | `callback` | 回执 | 回执编号、关联租约、回执状态 |
| 超时回收 | `timeout` | 超时回收 | 租约编号、超时时长、回收时间 |
| 队列管理 | `queue` | 队列 | 队列名称、最大长度、当前积压 |
| 重试策略 | `retry` | 重试策略 | 策略名称、最大次数、退避间隔 |
| 流量控制 | `throttle` | 流量控制 | 控制名称、窗口时长、请求上限 |
| 执行器状态 | `worker` | 执行器 | 执行器编号、运行状态、当前任务 |
| 路由规则 | `routing` | 路由规则 | 规则名称、匹配条件、目标队列 |
| 审计日志 | `audit` | 审计日志 | 事件时间、事件类型、租约编号 |
| 黑名单 | `blacklist` | 黑名单 | 来源标识、封禁原因、封禁时间 |
| 配额配置 | `quota` | 配额 | 配额名称、周期类型、最大调用 |
| 定时任务 | `schedule` | 定时任务 | 任务名称、cron表达式、上次执行 |
| 依赖检查 | `dependency` | 依赖检查 | 检查名称、前置任务、超时阈值 |
| 优雅停服 | `drain` | 优雅停服 | 停服时间、排空窗口、未完成任务 |
| 批量移交 | `handoff` | 批量移交表 | 批次编号、原负责人、逐项受理结果、实际接班人 |
| 告警规则 | `alert` | 告警规则 | 规则名称、监控指标、告警阈值 |
| 检查点 | `checkpoint` | 检查点 | 检查点名称、快照时间、恢复位置 |
| 死信队列 | `deadletter` | 死信 | 死信编号、原始队列、失败原因 |
| 命名空间 | `namespace` | 命名空间 | 空间名称、隔离级别、资源限制 |
| 熔断规则 | `circuit` | 熔断规则 | 规则名称、失败阈值、半开探测 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 优雅停服批量移交

`handoff`（批量移交表）在通用资源路由之外，另有专用视图（`/handoff-batches`）和
固定路径接口（`app/routers/handoff.py`，先于 `/{module}` 通用路由注册）。
租约分配逐条受理移交项，受理结果回写优雅停服 `drain` 记录的「排空清单」。

领域规则（`app/services/handoff.py`）：

- **批量提交、逐条受理**：一次提交多份租约，每项记录原负责人、拟接班人、受理结果、实际接班人。
- **已办结不派发**：租约处于已确认/已完成时，受理结果为「原租约已办结」，不向新执行器派单。
- **不重复移交**：已被接班或在其它批次在途的租约，结果为「重复移交拦截」，不会再次派单。
- **幂等重送**：相同「批次编号」重复提交只认每份租约原来的移交结果，仅累加「提交次数」。
- **接班确认逐条受理**：接班人须与移交表指定执行器一致；迟到答复沿用原接班结果，不重复派单。
- **迟到完成回执**：租约已被接走时旧执行器的完成回执被忽略并标记异常，接班人不变。
- **重新打开批次**：可逐条查看与原租约关联的接替结果；仅未转走租约可「单独重提」。
- **凭据补报**：接班执行器补报原接收凭据后，排空清单可逐项核对实际接班人。
- 每项移交结果都同时给出「原负责人」与「实际接班人」。

接口（前缀 `/api/handoff`）：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/batches` | 批量提交移交表（按批次编号幂等） |
| POST | `/accept` | 逐条接班确认（支持迟到标记） |
| POST | `/stale-completion` | 原执行器迟到完成回执 |
| POST | `/retry` | 单独重提未转走租约 |
| POST | `/credential` | 补报原接收凭据 |
| GET | `/batches/{批次编号}` | 重新打开批次，关联原租约逐条核对 |
