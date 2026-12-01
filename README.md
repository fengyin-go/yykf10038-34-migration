# 生态巡护协同台

保护站、巡护员和管理局协同记录巡护路线、上报动植物观测、跟踪违法线索、评估栖息地变化并进行年度统计归档。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/migration.py 迁移联、交接回执、切换/恢复/回滚接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/services/migration.py 存量迁移编排
│   ├── app/store.py          数据仓库门面（内存 / SQLite 分派）
│   ├── app/memory_store.py   内存旧端
│   ├── app/sqlite_store.py   SQLite 新端
│   ├── app/runtime.py        运行期后端状态与旧端流水
│   └── var/                  运行期目录（状态文件、SQLite 库、流水），已忽略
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
| 巡护路线 | `patrol_route` | 路线 | 路线名称、覆盖区域、路线长度 |
| 物种观测 | `observation` | 观测记录 | 观测物种、观测数量、发现位置 |
| 违法线索 | `illegal_clue` | 线索 | 线索编号、违法类型、发现地点 |
| 栖息地评估 | `habitat` | 评估记录 | 评估区域、植被覆盖率、水源情况 |
| 红外相机 | `camera_trap` | 相机 | 相机编号、安装位置、安装日期 |
| 样本采集 | `sample` | 样本 | 样本编号、样本类型、采集地点 |
| 突发事件 | `incident` | 事件 | 事件类型、发生地点、发生时间 |
| 社区共管 | `community` | 共管记录 | 社区名称、共管区域、共管事项 |
| 装备管理 | `equipment` | 装备 | 装备名称、型号规格、配备人员 |
| 培训管理 | `training` | 培训记录 | 培训主题、培训对象、培训日期 |
| 气象记录 | `meteorology` | 气象数据 | 记录站点、气温、降水量 |
| 防火监测 | `fire_prevention` | 监测记录 | 监测区域、监测方式、火险等级 |
| 访客管理 | `tourism` | 访客 | 访客姓名、到访日期、到访区域 |
| 科研合作 | `research` | 合作项目 | 项目名称、合作单位、研究方向 |
| 种质保存 | `seed_bank` | 保存记录 | 物种名称、采集地点、采集数量 |
| 资金使用 | `funding` | 资金单 | 资金编号、资金来源、拨付金额 |
| 年度报告 | `report` | 报告 | 报告年份、报告类型、报告内容 |
| 志愿者管理 | `volunteer` | 志愿者 | 姓名、专业背景、服务领域 |
| 疫病监测 | `disease` | 监测记录 | 监测物种、疑似症状、样本送检 |
| 植被恢复 | `restoration` | 恢复记录 | 恢复区域、恢复面积、种植物种 |

## 巡护路线 / 违法线索的 SQLite 迁移

巡护路线和违法线索可以从内存旧端切换到 SQLite 新端，切换前后原接口（列表、详情、动作、
跨模块查询）保持兼容：路线号 `ROUTE-2026-00x`、线索号 `ILLE-2026-00x` 与原路线引用
`linked_route_id` 都可回查。其余 18 个模块仍留在内存，不受影响。

运行期文件默认落 `backend/var/`，可用环境变量覆盖：

| 变量 | 作用 |
| --- | --- |
| `PATROL_VAR_DIR` | 状态文件、SQLite 库、内存流水所在目录 |
| `PATROL_DB_PATH` | 单独指定 SQLite 文件 |
| `PATROL_STORE` | 强制开机后端 `memory` / `sqlite`（优先级低于状态文件） |

### 切换流程

```bash
# 1. 导入存量到新库（不翻转读路径），可用 route_code 只迁一条路线
curl -X POST localhost:8000/api/migration/start -H 'Content-Type: application/json' \
  -d '{"route_code":"ROUTE-2026-002"}'

# 2. 核对新库：记录数、自然键、交接接收状态、回执证据
curl -X POST localhost:8000/api/migration/verify -d '{}' -H 'Content-Type: application/json'

# 3. 重放切换窗口内旧端流水、校验，然后翻转运行期后端
curl -X POST localhost:8000/api/migration/commit -d '{}' -H 'Content-Type: application/json'

# 中断后恢复（迁移联停在 pending_commit 时可重复调用）
curl -X POST localhost:8000/api/migration/recover -d '{}' -H 'Content-Type: application/json'

# 重复导入同一批存量：只补缺，不重复建记录，不覆盖已受理证据
curl -X POST localhost:8000/api/migration/reimport -d '{}' -H 'Content-Type: application/json'

# 回滚到内存旧端（新库保留备查；旧端流水按种子+流水重建）
curl -X POST localhost:8000/api/migration/rollback -d '{}' -H 'Content-Type: application/json'
```

### 回执与交接

- `GET /api/patrol_route/{id}/handovers`：巡护交接记录，按回执号 `HO-...` 去重；
  已接收的交接保留原 `received_at`，重复导入不降级。
- `GET /api/illegal_clue/{id}/receipts`：线索办理回执，按回执号 `RC-...` 去重；
  `evidence_state` 区分 `待补证据` / `已受理` / `已确认移交`。
- `POST /api/illegal_clue/{id}/handover`：凭原回执续办审核移交（拒绝跨线索复用回执，
  待补证据的回执不能直接确认）。
- `POST /api/migration/resume`：在迁移联范围内按原线索编号续办。
- `GET /api/migration/links/{link_no}`：迁移联核对，返回原编号 → 迁入 ID、
  原路线引用、已接收交接，以及每个线索的证据与待补项。
- `GET /api/cross/route/{id}/evidence`：巡护路线反查实际迁入的证据、交接与待补项。
- `GET /api/migration/status`、`GET /api/storage/status`：当前后端与两端计数。

### 本地演练

`make drill`（或 `cd backend && ./scripts/cutover_drill.sh`）会用临时目录和独立端口
起两次 uvicorn，完整走一遍：旧页受理但暂扣审核回信 → 硬杀进程模拟切换中断 →
恢复并持原回执续办 → 重复导入 → 重启新库进程核对 → 回滚核对旧端交接。

- 同一批存量重复导入不会产生重复记录（自然键：路线编号/线索编号；回执号：`HO-*`/`RC-*`）；
- 已受理/已确认移交的证据不被重复导入或滞后流水覆盖；
- 切换或导入中断后，迁移联与旧端流水会留在 `var/` 中，恢复接口据此续办。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个业务模块的领域逻辑位于 `backend/app/services/`。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
