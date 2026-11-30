# Honcho 优先的可视化模块重构设计与实施移交

更新日期：2026-11-30，Asia/Shanghai。交接对象：在同一仓库继续实施的新对话。

本次重构统一主 Agent、绘图 DS、审图 Qwen 的会话与记忆来源，解决图卡反馈不进入主对话、已保存偏好被任务说明覆盖、长对话膨胀、父子任务受预算牵连及真实图表交付失败。**R0—R6已完成，R6已迁移生产记忆并上线，生产真实后验通过。R0/R1证据见第16节，R2/R3真实与回放边界见第17节，R4见第18节，R5真实绘图及审图限制见第19节，R6上线见第20节；随后图卡换数据热修复及当前运行版本见第21节。**

本文件是实施入口；历史依据见 [原计划第 18.17 节](AUTONOMOUS_VISUALIZATION_PLAN.md#1817-统一上下文通用记忆与可视化任务重构2026-11-29实施前记录)。发生冲突时，以用户最新要求、本文件及原计划 18.17.6 为准，旧 P0—P6 和早期方案中的预算、图表专属记忆设计仅作历史记录。

## 1 已确认的要求

1. 固定 ECharts 等已验证可视化库，模型自由编写绘图代码；使用独立可识图模型检查实际结果，再交付用户。
2. 绘图用独立 DS API，审图用 `qwen3.7-plus` API，均为官方直连。URL 和模型配置由现有服务端配置提供，禁止把密钥放进对话、源码、图表或 Git。
3. **优先使用现有 Honcho**：负责长期记忆存储、异步归纳和召回。应用保留原始事件、投递回执、任务快照及一致性缓存，不另造语义偏好库。
4. 用户对话、图卡反馈及任务结果进入统一会话。主 Agent 解释当前任务和显式记忆操作；DS、Qwen 使用同版本有效要求。
5. 作用范围从自然语言和上下文理解。用户不填写 `scope`、`task_type` 或单位结构化参数；内部身份、版本、引用仍需结构化校验。
6. 不增加每工具一套记忆页面或专属记忆接口。复用现有通用记忆控制；已删除的 `/api/v1/hermes/memory/chart-preferences` 保持 404。
7. **项目程序不设置 token、模型/工具调用次数、Agent 轮次、绘图修订次数、每日消耗和费用硬限制**。不能改成更大数字继续限额。用量及费用估算只用于观测。
8. API Key 预算/余额提醒可选，优先供应商原生告警，仅提醒，不自动停止；需要额外开发则跳过，不作为重构前置条件。当前没有配置实际告警。
9. 保留模型自身容量、供应商限流、单次请求超时、容器资源隔离、并发调度、租约、取消、权限校验、幂等与 unknown 核实。这些不得变相成为累计费用/次数预算。
10. 用户接受约 9/10 的图表，可第二轮反馈修订。真实数据、单位、明确任务缺失和不可读必须处理；普通坐标留白或轻微美观建议不能一律阻断。
11. 复用现有 SQLite 任务队列、worker、Docker 沙箱、全量快照和调用账本，不另建任务队列。
12. 修改最终作用于 `main` 和 `codex/jev-decision-integration` 两个分支，通过正常快进同步，禁止强推覆盖历史。
13. 短日志输出终端；长证据留既有验证目录。此次移交较长，单独保存本文件；不要每做一步新建报告。

## 2 当前代码、环境与生产基线

### 2.1 Git 与本机

- 仓库：`C:\python\scat-hermes-platform`，PowerShell；交接前两本地分支及 `origin` 均为 `00989da`。本文件提交后 HEAD 会前进，进入新对话必须重新核对。
- 远端：`https://github.com/ham114/scat-hermes-platform.git`，此前已核实本人账号及推送权限；使用正常原子推送。
- 未跟踪的 `docs/assets/uav-sensor-analysis.png` 是无关用户文件，保留，不加入此次提交。
- 应用/测试 Python：`C:/ProgramData/anaconda3/envs/scat-frontend/python.exe`。
- SSH 辅助 Python：`C:/ProgramData/anaconda3/python.exe`，已有 Paramiko；用 `-X utf8` 读取中文文件。
- 前端使用现有 `frontend/node_modules` 和项目 npm 脚本，不随意重装依赖。
- 截图：`C:/Users/24461/.codex/visualizations/2026/11/26/01a219c2-8b5b-7243-afc5-ffb8f7ce8e9f/release-qa/`。
- 新对话先读取适用的 AGENTS.md 和当前权限；不得因为旧对话工具可用就假定新对话权限相同。

### 2.2 上次核验的生产状态

| 项目 | 已知值 |
| --- | --- |
| 宿主 | `h3c@172.26.67.148` |
| 项目根目录 | `/home/h3c/project/python/scat-hermes-platform` |
| 宿主 Python | `/home/h3c/anaconda3/envs/scat-agent/bin/python` |
| 最近上线的运行时代码 | `a27ec82`；随后提交为方案/记录，不代表已部署新架构 |
| 门户制品 | `20261128-main-context-12c7f33876d7` |
| 实际在用 Compose | 上次仍为 `var/deploy/visualization/20261128/compose-after.json`，以运行容器标签再确认 |
| 渲染镜像 | `sha256:5ceae598b2c551e8e5bc2432ece0e2a62d0467f918da92778f5bfa9ce56b7c80` |
| 门户 | `https://172.26.67.148:8444/assistant` |
| 容器 | platform、actions、hermes-main、visualization-worker、worker、hermes-worker、hermes-author、author-api，上次均 healthy |
| 切换记录/备份 | `var/deploy/visualization/main-context-repair-20261128/`，七份 SQLite 和图表产物 |
| 主状态 | `var/deploy/h7b/shared/state/` 下 bindings、tasks、results、diagnostics 等 SQLite |
| 通用记忆状态 | `var/autonomy/memory/state.sqlite` |
| 主 Agent 旧用量库 | `var/deploy/h7b/shared/homes/main/skill-loads.sqlite` |
| Honcho | 现有自托管服务，当前适配层固定访问 `http://127.0.0.1:18140/v3` |

以上是上次核验结果，不是新对话实时探测。实施前只读确认实际镜像、配置路径、服务及 Honcho 版本，禁止盲跑旧部署驱动。

### 2.3 已有工具和证据

- `.tmp/render-repair-release-20261128/ssh_transport.py`：已用过的持久 SSH/SFTP 连接辅助器，保留 known-host 校验。
- `.tmp/main-context-repair-20261128/remote.py`：将本地 Python 脚本通过 SSH stdin 交给宿主执行；读完源码再用，输出须有界。
- `.tmp/main-context-repair-20261128/`：旧候选测试、原生封装兼容、真实回执摘要和部署驱动；不是新版本一键部署器。
- 宿主 `.tmp/memory-redesign-20261129/user-facing-snapshot.json`：2026-11-29 调查快照，仅含用户可见消息和任务请求。
- 本机 `.tmp/memory-redesign-20261129/`：本轮调查和方案修订辅助脚本；不提交私有状态或截图。
- 截图 `redesign-f1a0b7ef-{desktop,mobile}.png`、`redesign-dbc6151e-{desktop,mobile}.png`：已核验 SHA 的原任务图片。
- SSH 和 GitHub 曾间歇超时/重置，后来恢复。网络失败不代表模型请求失败，不能因此重发 unknown 模型调用。

## 3 必须复现的真实故障

会话：`db4c8b73-3d6a-4b16-bbd2-20519c5603f5`；所属用户 `scat-researcher`，门户 HYN。时间为 2026-11-29 02:53—03:07 上海时间，7 次主对话加 1 次图卡反馈，8 个图表任务中 4 个失败。

| 证据 | 已确认事实 |
| --- | --- |
| `825a5db885f640b9a71d5a345b310bad` | 图卡要求“将纵轴地速的单位改为米/每秒，后续如果没有特殊说明，都是用米/每秒作为地速单位”；修图成功、memory outcome=saved，源码有 0.514444 换算 |
| 后续记忆状态 | 本地旧偏好库已保存该要求，主 Agent 的 memory_requests 快照也包含它；不能归因于本例未落库 |
| 会话分裂 | 该反馈进入 visualization_dialogue，没进入 conversation_turns；主 Agent 和专业模型读取不同历史 |
| `3e9f0e29860c4b898ff480d43719febc`、`6aaaae2068894865915dea75bfc6e56e` | 新热力图原话未改地速单位，主 Agent brief 自行写 kt，记忆和绘图历史又要求 m/s；Qwen 明确指出冲突，后者图片实际仍为 kt |
| `run_3ebebddcc5fc464c9b7e4df723ad5af0` | 主 Agent 触发 max_llm_tokens；1784104 是应用保守计量，provider 输入554955/输出1096，不能混称实际计费 token |
| `ecee0d0121534eac8c855c9c6c493dbf` | DS 已生成采用 m/s 的面板代码，随后父预算检查失败，未进入 Qwen |
| 三个任务预算失败 | 散点/两次热力图实际计量28539/39931/20508，均低于60000；下一调用保守预留不足触发停止 |
| 长对话 | 八个委派包1187→14573字节，逼近16000；另有128条历史等硬门槛，缺少整个上下文的持续治理 |
| 图片与审核 | 手机图确有标题重叠、文本/刻度裁切；散点桌面自动留白被判 major 的依据不足。不能简单放松所有审核 |

此前 `run_68f0fc83d0ba43f1869ebc815d51747d` 的100016全轨迹查询在250/509点时预算失败，错误码已通过旧修复在页面显示。保留该旧失败，不重置预算、不自动重跑。

## 4 目标架构与职责

```mermaid
flowchart LR
    U[主对话和图卡反馈] --> E[统一事件与请求入口]
    E <--> H[Honcho 适配层与服务]
    E --> A[主 Agent]
    H --> C[共同任务上下文]
    A --> C
    C --> D[DS 自由绘图代码]
    C --> Q[Qwen 审图]
    D --> R[固定 Docker 渲染]
    R --> Q
    Q -->|具体修订意见| D
    Q --> O[任务结果事件与产物]
    O --> E
```

| 组件 | 责任 | 权威边界 |
| --- | --- | --- |
| 统一事件层 | 保存真实用户输入、反馈、可见回复、记忆回执及任务事件 | 来源、顺序、幂等与页面恢复；不自行推断长期偏好 |
| Honcho | 长期存储、后台归纳、会话摘要及相关记忆查询 | 主要记忆系统；推断仍不能覆盖用户最新明确要求 |
| 主 Agent | 解释当前任务，选数据，处理明确记住/更正/撤销，委派专业任务 | Agent 补充说明不能升级为用户指令 |
| 上下文构建器 | 组合当前原话、近期事件、Honcho记忆、任务与授权引用 | DS/Qwen 共同语义输入的版本与摘要 |
| DS | 自由编写和修订代码 | 读取全量授权快照，按共同要求绘图；没有独立长期记忆 writer |
| Qwen | 看实际PNG、核对任务与数据依据、指出具体问题 | 读取与DS相同版本要求；审核建议不等于用户偏好 |
| 队列/worker/账本 | 生命周期、租约、调用回执、恢复、计量 | 不按累计费用/次数/token阻断新任务 |

保留固定库与渲染沙箱，不退回固定图形模板。Honcho、用户身份、模型密钥和模型执行代码的安全边界继续由服务端维护。

## 5 统一事件与请求入口

### 5.1 事件记录

建议在现有 bindings 状态边界新增通用 conversation_events；确切表名可按仓库风格调整。内部字段至少包含 event_id、owner、thread_id、单调 sequence、request_id、kind、actor、content/content_sha、source_ref、目标 artifact/task、memory_epoch、created_at。

事件包括 user.message、user.feedback、assistant.message、memory.operation、task.state、artifact.published。actor 明确区分 user/main/plot_ds/review_qwen/system；同一请求和来源事件的重试只能生成一个逻辑输入。事件源顺序使用提交序列，不能按异步完成时间把旧任务排成最新要求。展示语义状态与投递状态分开，不能把本地 pending 写成 Honcho 已保存。

旧 conversation_turns 与 visualization_dialogue 通过只读适配/幂等迁移合并；核验原问题SHA和对话内容摘要，同一 chat 来源去重，图卡原话保留 user 作者和目标图。不得导入原生隐藏推理、凭据或未经归属核验的生成文本。

### 5.2 图卡与主对话走同一请求链

推荐复用主对话 runs 入口：图卡反馈作为 message，UI选中的 artifact 作为可选目标引用；服务端校验所属用户/会话后绑定请求上下文。该引用由页面提供并经后端校验，不要求用户填写作用范围。

前端收到运行回执后展示本次用户反馈和主Agent进度，任务由主Agent正常委派；后续图表任务通过 run/request 关联显示。避免图卡直接创建图表任务的同时，又启动一条主Agent请求。主Agent询问澄清或未创建图时，应有可见回复和最终请求状态，不能让图卡永久等待task_id。

旧 revisions/create POST 需要明确兼容策略：新版前端切到统一入口；旧接口若保留，必须转同一协调器，响应类型变动需版本化/更新客户端。无法兼容的旧页面返回明确刷新说明，不能继续从旧路径独立落任务。现有图表、文件、历史读取保持可用。复查自动展开/绘图相关watcher，确认读取不会意外触发第二次创建。

### 5.3 跨本地库与远端写入

本地用户事件提交与投递记录尽量在同一事务；跨任务库事件可复用已有持久outbox并按event_id归并。Honcho远端写入不属于SQLite事务，使用明确状态 pending/sending/acknowledged/unknown/failed。metadata中的事件ID不自动赋予Honcho幂等性；超时后按来源核对实际记录，不盲重发。复用已有投递机制，不新增消息中间件或另一套任务队列。

## 6 Honcho 通信与即时一致性

### 6.1 身份和会话映射

- 沿用用户及删除世代隔离的workspace，同一用户的主Agent/DS/Qwen共用；不同用户继续隔离。
- user peer 跨网页会话稳定。网页thread对应session，连续会话和图卡反馈不拆成许多微session。
- main、plot_ds、review_qwen使用不同机器人peer，保证作者可追溯。用户允许建模，机器人关闭不必要画像和相互建模；标记属于peer还是session配置须按实际版本核验。
- 所有身份由后端生成/绑定，模型只能给查询或用户事件引用，不能自行指定任意workspace/user。

### 6.2 版本能力检查

现有适配器只实现部分v3 HTTP操作。`scripts/prepare_honcho_test_source.py` 中的历史测试源码固定值为 `e2d2aba182862deeb846e5cd4a30a41bce0ed82a`，**不能据此认定当前生产版本**。先读取实际部署清单、镜像、SDK版本/源码与接口契约。

R0必须给出：消息存取/过滤、跨会话用户上下文、session context与peer目标、语义chat、显式结论创建/查询/删除、来源证据、观察配置、暂停/删除、投递后查询这些能力的“当前支持/需要适配/需要升级”表。GET或只读源码检查不应触发模型推理；chat/representation/显式写入是否调用模型要分开记录。

官方最新版文档仅作设计参考。若缺关键能力，先在隔离环境验证兼容或升级；不得偷偷升级生产Honcho，也不能回退成本地图表偏好库。接口具体参数以验证结果落定，不照抄最新版SDK。

### 6.3 写入与读取

用户原话和已选择记录的用户可见交互经统一入口送入Honcho，不用旧正则筛选“像偏好”才发送。来源内容按角色保存。完整点集、源码和PNG仍在既有数据/产物系统，Honcho接收必要文字、结果摘要和引用。

每轮自动读取当前session上下文和同一user peer的跨会话相关记忆。不能只读session摘要而遗漏用户长期记忆，也不能仅取无关画像而丢最新反馈。复杂条件或旧图问题按需向Honcho语义问询，保留返回的真实证据引用；主Agent可以补查，专业模型缺上下文时通过统一适配层补查。

### 6.4 刚提出的要求立即生效

区分“本地记录成功”“Honcho消息/结论已存储”“归纳处理中”“已经可召回”。当前原话始终进入本轮任务，不等待后台归纳。用户明确说“以后默认…”时，主Agent按需调用当前版本支持的Honcho显式结论能力，写入自然语言要求及来源，取得并核对回执；普通对话继续由Honcho异步归纳，不为DS/Qwen额外加每轮提取调用。

为支持写完立即新开会话，构建上下文时带上最近已确认记忆操作的原话/结论引用，直到有真实来源证据证明新要求已可召回。此处是事件与回执的一致性缓存，不保存另一份palette/units等语义状态表。不以固定睡眠或全局队列为零证明某条记忆就绪。

临时要求保留在当前任务/session，例如“仅这张用节”；长期要求保留原话条件，例如“除非特别说明，地速用米/秒”。当前明确要求优先于相关先前要求，再应用长期默认，最后才是Agent选择。源字段ground_speed_knots不是用户要求显示kt的证据。

### 6.5 更正、撤销、暂停及清空

操作通过统一适配层落到Honcho，主Agent只能引用所属用户的真实原话和结论。普通纠正、单项撤销与整清分开验证：删除一条结论未必阻止旧消息重新推导，必须处理关联/派生与最新撤回证据，并做实际不复活测试。

整清沿用memory epoch，撤销旧上下文、缓存、待投递及旧世代回调；禁止将旧历史自动导入新世代。暂停时停止记忆写入与读取，当前任务仍可使用本轮原话。Honcho故障时注明缓存/待投递/待核实状态，不假称已保存；本轮明确任务可按可用信息继续。

## 7 上下文组装与专业委派

建议新增独立于原生SDK的 `conversation_runtime` 薄层，路径名称是待实现建议，不是现有文件：

| 建议模块 | 核心接口/数据 |
| --- | --- |
| events.py | append_input、append_task_event、list_events、require_owner；稳定event_id与单调序列 |
| honcho.py | ingest、context、ask、remember_explicit、correct/forget、reconcile；封装已验证Honcho能力 |
| context.py | build_turn_context、build_task_context；保留原话与来源，产生可复现摘要 |
| requests.py | accept_chat/feedback、绑定目标/请求/运行/任务；统一幂等与进度 |
| contracts.py | 内部事件/记忆回执/上下文模型；无需用户填写语义scope |

先复用现有模块中的身份、状态、连接和投递，避免为了该包再引入框架或重复服务。

### 7.1 主Agent与任务快照

每轮构建：当前原话、活动任务和仍适用约定、必要近期事件、Honcho相关记忆、数据/图表引用。早期历史使用Honcho摘要和按需原文读取；当前指令和用户明确更正不可静默裁掉。原始事件完整保留，外发上下文按模型真实容量持续整理，不用“超过128条/16000字节便永久拒绝”代替治理。

必须接入**主Agent原生实际出站请求**：只缩小DS/Qwen的包，主Agent仍从原生SessionDB加载全历史，不能解决长对话。核验固定Hermes API对显式conversation_history、空历史、session恢复与ephemeral instructions的优先级。旧解析可能只保留role/content，不应将历史工具调用协议拼成失配消息；历史语义上下文与当前轮合法工具协议分开处理。

去掉 `attach_budget` 时，必须单独保留 `ReadonlyInputProjection`、回执哈希校验、不可信数据封装，以及必要的bridge绑定/清理和诊断钩子。SDK重建客户端也必须经过统一适配；不能只改一个client对象。

Honcho摘要优先复用；若启用原生辅助压缩模型，其调用也进入统一观测和错误处理，不能保持隐藏调用。保留固定原生源码及工具权限校验，`services/hermes/budget.lock.json` 中的源码pin不能因名称含budget就一并删除；确需改适配钩子时更新对应契约及验证。

### 7.2 同版本共同上下文

建议内部快照包含schema_version、context_id、event_cursor、memory_epoch、Honcho回执/来源、当前user_message、有效任务说明、相关历史、memory_context、data_refs、target_artifact_id和canonical摘要。字段用于后端一致性，不是新的用户参数。序列化稳定、不可变、可重建。

DS和Qwen请求携带完全相同的共同语义部分及摘要；Qwen另接实际PNG和独立数据核验依据。Agent的建议brief与用户原话分开归属；任务入口消解冲突，禁止将主Agent猜测的单位当作用户覆盖。补查产生新共同版本，影响任务的新信息不能只给一方。渲染、源码和审核回执绑定到正确任务、候选与快照。

新反馈产生新事件和候选，保留旧产物可复现。独立任务按接受时要求执行，用户明确替换/取消目标时再改变相应生命周期；不因无关记忆变化重新生成所有旧图。

## 8 代码改造清单

| 当前文件/区域 | 改造要求 |
| --- | --- |
| `src/hermes_runtime/conversation_history.py`、`registry.py` | 接入统一事件，兼容旧问题SHA、历史、所有权和运行绑定；合并图卡来源 |
| `src/hermes_runtime/client.py` | 请求准备时读取共享上下文；将实际历史输入交给原生API，保证幂等及unknown处理 |
| `src/service/hermes_api.py` | 统一主对话/反馈入口与GET/SSE恢复；保留固定错误目录和真实阶段 |
| `src/service/visualization_api.py` | 图卡创建/修订转统一协调路径；保留旧产物读取及权限，不留第二生产者 |
| `src/hermes_runtime/honcho_memory.py` | 拆出/复用身份、开关、投递、更正、删除；退休正则筛选与admitted图表写入；适配Honcho完整上下文 |
| `src/service/memory_api.py` | 复用通用入口；返回真实写入/归纳状态，兼容通用版本字段；专属图表记忆路由继续404 |
| `src/application/visualization_tasks.py` | 使用共同上下文、目标图和原始事件；去除本地偏好语义及图成功才记忆的耦合 |
| `src/visualization_runtime/delegation.py` | v2共同上下文；退休DS memory_changes解析和commit_memory副作用；旧任务v1只读兼容 |
| `preferences.py`、`preference_extraction.py` | 作为旧迁移/兼容代码逐步退休，新路径不得调用extract/resolve/本地图表writer |
| `worker.py`、`review.py`、`publication.py` | DS/Qwen共用上下文；自由代码与审图修订；发布不承担长期记忆提交 |
| `contracts.py`、`settings.py` | 版本化上下文/回执契约，移除累计用量与修订次数限额；保留运行安全配置 |
| `ledger.py`、`ledger_provider.py`、`parent_budget.py`、`store.py` | 调用账本改为观测和状态核实，移除预算准入/父预算耗尽联动；保留指纹、防重发和fencing |
| `skill_budget.py`、`native_budget.py`、`skill_policy.py`、相关daily/job/campaign入口 | 审计主链所有隐藏额度门槛；新路径使用不阻断的用量观察器，保留权限guard和旧历史可读 |
| `scripts/run_hermes_api.py` | 接上统一上下文与主Agent可用的Honcho操作，SDK client工厂接线完整；旧budget退出不误删投影/回调 |
| `src/hermes_runtime/visualization_bridge.py`、`scripts/run_visualization_tool.py` | 服务端注入事件/身份/共同上下文引用，不让模型伪造用户原话或目标权限 |
| `frontend/src/views/HermesAssistantView.vue`、`HistoryView.vue` | 统一展示主输入、图卡反馈与任务回流；刷新/历史继续一致 |
| `frontend/src/components/VisualizationTaskPanel.vue`、`VisualizationArtifactView.vue` | 反馈走统一请求，显示真实记忆操作回执，不能以出图成功代替记忆保存 |
| `frontend/src/api/hermes.ts`、`visualizations.ts`、`workspace.ts`、`memory.ts` | 统一请求和事件类型，兼容旧读取，移除图卡独立记忆版本写入决策 |
| `.env.example`、配置/发布校验、相关文档 | 退休旧累计限额配置及依赖门禁；保留模型凭据、运行保护和来源说明 |

上表是实施边界，不要求一次替换全部文件。原读写/恢复/权限检查必须在新接线测试通过后才能退休；旧预算错误码仍需解释历史，不能为了“无预算”删除旧失败原因。

## 9 无预算限制的实施要求

全面搜索 `max_llm_tokens/max_turns/max_tool_calls/max_cost/max_provider_requests/max_total_tokens/max_revisions/daily_*/parent_budget/validation_campaign` 的创建、预留、调用、配置验证和发布门禁。移除主Agent—可视化—Honcho新路径的本地累计门槛；后台/技能共享预算若影响这条链，需一起解耦，不能只删除worker一处判断。

计量适配器只记录provider usage、缓存用量、估算费用和实际调用状态；估算与真实用量分列，缺失用量不伪造，费用告警不使任务失败。旧账本和unknown记录保留。原任务总时长预算与单HTTP/渲染技术超时分开，前者不能作为累计费用限制替代物。

模型自身上下文/最大输出、供应商限流、GPU/容器调度和脚本沙箱边界属于能力或运行约束；不要误删权限检查、脚本安全边界或租约。原生框架默认迭代上限也要核验，不能靠设极大数字隐藏次数限制。确实无法推进时记录具体错误/停滞原因，不把固定调用次数当“预算耗尽”。

单元/集成测试用模拟usage跨越旧60000、2000000、调用与日限额，证明不会本地拒绝，没必要真实花费到这些数值。真实模型测试按实际任务执行并记录成本，不再沿用旧80/120等数字作项目运行门槛。

## 10 分阶段实施与中断点

| 阶段 | 实施交付 | 验收条件 | 合理中断点 |
| --- | --- | --- | --- |
| R0 基线与能力 | 读取Git/生产/Honcho版本，故障快照、API能力表、预算耦合图、迁移映射 | 事实可复查；未知能力明确；没有生产写入或模型请求被当作只读 | 基线与接口方案落定后 |
| R1 统一事件 | EventStore、输入/反馈幂等、旧历史读取桥、任务回流基础与前端接线 | 主对话和图卡交替输入在同一历史；目标正确；刷新/重启无重复输入；另一用户拒绝 | **建议新对话首批做到R0+R1**，先在隔离状态验证，不切换生产 |
| R2 Honcho适配 | 当前版本读写、同用户跨session、显式记忆操作、投递核实、立即生效缓存、开关删除 | 真实Honcho合成数据；归纳暂停时当前任务及新会话正确；写入回执真实；unknown不重发 | Honcho独立契约与故障矩阵通过后 |
| R3 共同上下文 | 主Agent实际历史接线、同版本DS/Qwen快照、旧图引用、受观测的摘要/补查 | 20/100轮及超过128事件可持续；任务要求保真；原始全量数据完整；出站上下文能核验 | 主Agent/专业模型接线均验证后 |
| R4 生命周期与限额退休 | 替换预算适配为观察器、主/子任务解耦、删除隐藏门槛及DS记忆writer | 跨旧额度不拒绝；父轮正常结束不杀子任务；取消/撤权和unknown仍正确 | 新路径零预算阻断，旧回执兼容通过后 |
| R5 端到端质量 | 真实主Agent+Honcho+DS+Docker+Qwen连续矩阵，数值与图面核对，桌面/手机 | 核心要求、真实产物和页面一致；次要美观可交付；非只测worker | 验收报告列明真实/模拟/未测，才能讨论生产切换 |
| R6 迁移与上线 | 迁移演练、旧writer停用、回滚方案、离线候选镜像/前端预检、受控切换 | 保留旧数据/unknown/凭据隔离；读写来源唯一；实际源码/接口/页面一致；两个分支同步 | 切换并完成后验或恢复旧服务后汇报 |

测试必须独立于上一阶段模型的“自称成功”。每阶段交付实现提交、关键验证和既有计划中的简短记录；长日志进入相应验证目录。不要把R5成功写在R1完成报告里。

## 11 必须通过的验收矩阵

| 场景 | 动作 | 核心证据 |
| --- | --- | --- |
| 同会话连续性 | 对话出图→图卡改单位→下一轮换数据 | 三者历史一致；新图数值和标签落实要求 |
| 立刻新会话 | 明确长期默认后立即新建聊天 | Honcho结论/最新写入回执进入新上下文；新图正确 |
| 归纳延迟 | 隔离环境暂停Honcho后台归纳 | 不依赖固定睡眠；即时修改和新会话仍使用明确新要求 |
| 临时覆盖 | 默认m/s→仅本图kt→后续新图 | 当前图kt，后续恢复m/s；不产生新长期默认 |
| 单独记忆 | 只说“以后地速用米/秒” | 无需出图也有真实Honcho操作回执 |
| 图失败 | 记忆写入成功后让模拟渲染失败 | 图保持失败，记忆已确认状态独立保留 |
| 多指标 | 高度米、地速m/s、升降率按原话 | 条件分别保留，不能一个units键覆盖全部 |
| 主题切换 | 速度图→方向玫瑰图/无关任务 | 不继承不适用指标与图形要求 |
| 定向旧图 | 新图发布后修改更早图 | 正确artifact及数据引用，不擅改最新图 |
| 全量数据 | 509点/11页，预览少量样本 | 快照509点有序完整；模型不以预览替全量 |
| 单位事实 | 原始kt→m/s，原始ft→m | 实际数值转换与静态标签一致，核验依据独立于DS文本 |
| 两模型通信 | 给出修改意见并生成候选 | 实际出站共享上下文摘要相同，原话/反馈存在，Qwen看到实际PNG |
| 自然语言条件 | “以后…除非…”、“本次…”、引用/解释 | 条件保留，引用和机器人自述不能变成明确默认 |
| 撤销/删除 | 撤回一条及整体清空，随后旧后台任务完成 | 旧结论/缓存/世代不复活，新会话不恢复已删除偏好 |
| 暂停记忆 | 关记忆后提当前修改，再恢复 | 当前任务可做；暂停期间不学习或召回 |
| 用户隔离 | 两个实际身份查询/修改同引用 | 他人记录不可读写，workspace不是模型可选参数 |
| 并发与恢复 | 重复request、页面刷新、worker重启 | 一条输入、逻辑任务不重复、状态可恢复 |
| 结果未知 | 模拟Honcho或模型请求超时但服务端已收 | 进入核实路径，不自动重发未知非幂等写入 |
| 父子生命周期 | 父回复结束/发生非取消错误 | 已接受子任务按自身生命周期继续，明确取消另测 |
| 无人工预算 | 模拟用量跨旧全部限额 | 只有观测记录，无budget_exhausted本地阻断 |
| 长对话 | 20轮、100轮、超过128事件 | 原话与活动约定保真；外发上下文不无控制线性增长 |
| 图形覆盖 | 散点、直方、箱线、热力、玫瑰、多面板 | 请求指标全覆盖，统计/分箱合理，桌面手机可读 |
| 审核校准 | 散点正常留白、说明缺失数0、轻微排版 | 不把可接受改进一律当major；真实单位/缺图仍阻断 |
| 页面状态 | 入队、审图、修订、失败、发布、历史恢复 | Agent完成与图完成分开，明确阶段/错误，不假称记住 |

报告分列确定性测试、模型响应回放、真实Honcho、真实主Agent、真实DS/Qwen、Docker数据/图面和实际生产页面。模拟或只读探针不能替代真实整轮；记录实际外发提示摘要及必要来源，避免保存隐藏推理和密钥。

## 12 测试命令与已知环境差异

现有快速基线（不是新实现验收，新增测试按各阶段增加）：

```powershell
C:/ProgramData/anaconda3/envs/scat-frontend/python.exe -m pytest tests/hermes_runtime/test_conversation_history.py tests/hermes_runtime/test_platform_api.py tests/hermes_runtime/test_readonly_projection.py tests/hermes_runtime/test_run_failures.py tests/visualization_runtime/test_delegation.py tests/visualization_runtime/test_model_evidence.py -q
C:/ProgramData/anaconda3/envs/scat-frontend/python.exe -m ruff check src/hermes_runtime src/visualization_runtime src/service/hermes_api.py src/service/visualization_api.py
```

在 `frontend` 工作目录执行 `npm run check`。按项目Playwright配置运行相关e2e的chromium和mobile-chromium；新加图卡/记忆连续流测试，不能只重跑旧budget提示用例。新对话检查可用Browser技能，存在则按其工作流使用；否则沿用项目Playwright并说明。截图保存在仓库外授权目录。

历史回归供比对：受影响后台330、前端187、最终相关44项及生产桌面/手机只读验证曾通过。Linux广泛回归844通过、1跳过、3失败；三项在旧基线同样失败：`test_authoring_s7::test_update_leaf_requires_dependent_version_repairs`，`test_skill_s2_completion::test_template_reuse_has_different_parameters_and_selective_branches`，`test_skill_s2_completion::test_draft_is_separate_hashed_and_cannot_add_unregistered_tools`。不要冒称全绿。

Windows广泛测试有既有只读文件fsync的EBADF及清理差异。Linux曾因临时目录父路径/umask导致大批fixture错误，修正测试环境后才得到上述计数；一个依赖git可执行文件的测试在精简镜像中被排除，本机通过。新候选如需复现，使用无网络隔离容器、项目内basetemp及合适权限，保留基线对照，不为此次重构顺带改无关发布存储。

## 13 迁移、部署与回滚

### 13.1 迁移

先做只读迁移报告，统计每用户/世代的有效旧偏好、撤销项、原话来源、对话与图卡记录。只迁移核验来源的有效状态；保留自然语言条件、身份和删除关系，不把旧失效偏好或所有历史助手描述重新灌入Honcho。

沿用用户Honcho命名空间，识别既有记忆及未完成投递，避免重复导入。使用稳定migration/source ID和回执核对，先在隔离状态演练。原事件可按需迁移用于会话恢复，原图任务/产物只读保留，不替用户重跑。影子比较不得同时启用两套真实写入、两套归纳或重复付费生成。

### 13.2 生产切换

先完成候选代码、离线角色镜像、前端归档与独立端口门户预检，再选择无活动请求/任务的窗口。按实际在用Compose构建覆盖镜像，不改变DNS、凭据分发、其他业务配置或固定渲染环境。

短暂停写，备份绑定/事件、任务、结果、诊断、记忆/投递、旧用量状态及产物，检查SQLite完整性。停用旧正则、DS memory writer和重复Honcho插件投递，开启唯一新路径。schema变更必须有兼容说明，服务启动就绪后再恢复入口。

后验必须包括：角色健康和源码哈希、Honcho读写回执、专属记忆路由404、通用控制、旧图读取、真实新会话与图卡反馈、手机/桌面、任务和错误阶段、无重复输入/模型请求、无人工预算门槛。健康检查不是完整可用性证明。

### 13.3 回滚

保存准确镜像、Compose、门户制品、配置和迁移版本。新路径有写入后，不可直接用旧SQLite备份覆盖活库或清空新增事件。回滚到兼容读取的旧服务并保留新事件/回执，禁止再次启用两个记忆writer；若旧版不兼容，保持入口维护并恢复可读状态，先制定前向修复，不伪造schema版本。

明确已知限制、未测项及回滚结果。旧failed/unknown记录保持原状，新代码只改善后续行为，不篡改历史成成功。

## 14 新对话开始时的执行指令

将下面文字复制到新的项目对话；不必重新描述历史。这里是可执行移交提示，不表示本轮已授权或执行了所有生产操作。

```text
请在 C:\python\scat-hermes-platform 继续实施 Honcho 优先的可视化模块重构。
先完整读取 docs/HONCHO_VISUALIZATION_REBUILD_HANDOFF.md，以及 docs/AUTONOMOUS_VISUALIZATION_PLAN.md 第18.17.5—18.17.6节，再核对Git、适用AGENTS.md及实际环境。
最新决定：Honcho负责主要长期存储/归纳/召回；主Agent解释当前任务并处理明确记忆操作；DS自由绘图、Qwen看实际图审查，两者共享同版本原话与记忆上下文。图卡反馈进入统一会话。
项目程序不设token、调用次数、Agent轮次、绘图修订次数或费用硬限制，保留用量观测、运行安全、取消、幂等及unknown核实；不使用改大常数的办法。
不增加工具专属记忆页/接口，不要求用户填写scope等作用范围参数；复用现有队列、Docker、ECharts、全量数据快照和调用账本。
先实施R0和R1，完成基线/Honcho能力审计、统一事件与图卡入口的隔离验证后汇报，指出下一阶段依赖；本批不切换生产、不迁移生产记忆，不发起无关真实模型测试。
持续维护移交文档及原计划中的阶段状态，区分已实现、已测试和待做。两个分支main与codex/jev-decision-integration正常快进同步，保留无关未跟踪图片docs/assets/uav-sensor-analysis.png。
后续真实验收必须覆盖主Agent+Honcho+DS+Docker+Qwen+页面连续流程，不以worker或模拟测试冒充全链路通过。新增真实数据外发按具体目的地和数据范围核对授权；旧单次验收许可不代表任意数据或新目的地均可发送。
```

## 15 官方设计参考

下列文档解释Honcho能力和推荐接线，实施时核对已部署版本，不能视为当前生产已支持全部接口：

- [Honcho身份与会话设计](https://github.com/plastic-labs/honcho/blob/main/docs/v3/documentation/core-concepts/design-patterns.mdx)
- [Honcho架构及异步处理](https://github.com/plastic-labs/honcho/blob/main/docs/v3/documentation/core-concepts/architecture.mdx)
- [会话上下文与用户目标](https://github.com/plastic-labs/honcho/blob/main/docs/v3/documentation/features/get-context.mdx)
- [语义问询与证据](https://github.com/plastic-labs/honcho/blob/main/docs/v3/documentation/features/chat.mdx)
- [显式结论与消息操作](https://github.com/plastic-labs/honcho/blob/main/mcp/instructions.md)
- [Hermes Honcho插件](https://github.com/plastic-labs/honcho/blob/main/hermes-plugin-honcho/README.md)
- [阿里云原生预算提醒](https://www.alibabacloud.com/help/en/model-studio/budget-management)
- [DeepSeek账号余额接口](https://api-docs.deepseek.com/api/get-user-balance/)


## 16 R0 / R1 实施记录（2026-11-29）

本批以 `a19254c` 为源快照，在服务器 `/home/h3c/project/python/scat-hermes-platform/.tmp/honcho-r01-20261129/candidate` 修改和测试，随后同步本机代码。仓库及父目录未发现适用 AGENTS.md；部署目录无 `.git`，不能以宿主目录冒充部署 Git 版本。无关未跟踪图片保持原样。本批未切换应用生产、未迁移生产记忆、未发起真实主Agent / DS / Qwen / Honcho语义推理测试。用户随后明确允许修改 Honcho 配置，归纳批处理配置纳入本批，实际生效状态另见下文。

### 16.1 R0 实时基线和 Honcho 能力

实际 Compose 仍为 `var/deploy/visualization/20261128/compose-after.json`。八个应用角色均 healthy。platform 实际镜像 `sha256:ff5d792963bc588a19022658f552484a423e5dfde5e0d2c7fd3e65b4a6dfeb9e`；hermes-main 为 `sha256:6990b56589caa03ec2150f2c9868828765d603f1e7b4df38de40c49717befa88`。这些是容器实际 Image 字段，不以 Compose 的旧 image 标签替代。运行中 platform 的 client.py SHA 为 `9e60ba53640257a3c04c88b56bd46daad68e7b04c2a5b47e028f33ba78df3024`，visualization_api.py SHA 为 `4ad38ae340f32846187aa75409c517b3fbc25e14520a8c32a1b66114c5ac3750`。

Honcho API/deriver 使用相同实际镜像 `sha256:f251369c1c8c0db47e91bd68800e890330684188d38fb9cf53c1cd9524e823a9`；运行服务 `/openapi.json` 版本 **3.2.2**，镜像内 SDK **honcho-ai 2.5.1**。运行源码没有可核对 Git HEAD，因此保存镜像和源码 SHA 清单，不宣称部署 commit 等于历史测试 pin。运行中 config.py SHA 为 `9ca85c2b9c1d74c018a3c26c31e36b91c2b857f100df28dd84b4b597cff0aa3c`，sessions.py 为 `e1bf7ddafe0cca7994c3341c435d23c0178ecee69307779c99bdd8453a7aafce`。

以下为**运行 OpenAPI + 镜像源码契约审计**，不等于真实读写/归纳验收；未向生产写入合成数据。

| 能力 | 当前服务支持 / 应用接线 | 推理与下一阶段结论 |
| --- | --- | --- |
| 消息存取及过滤 | 支持 session messages POST、messages/list POST、单消息 GET/PUT；应用需适配分页和 metadata 来源过滤 | list POST 是只读查询；写消息可后台入归纳队列并调 embedding，不能算免费纯存储 |
| 跨 session 用户上下文 | 支持 peers/user/context、card GET；现适配只接部分字段 | 无 search_query 的 card/context 读取现有资料；带 search_query 的 context/representation 会调 embedding |
| session context / peer_target | 支持 session context GET，peer_target 可读同 user peer 跨会话 representation/card；peer_perspective 可选 | 需接入每轮读取，不能仅取摘要；不需升级服务才能接线 |
| 语义 chat | 支持 workspace/peer chat POST | 会运行模型及检索，只按需调用，本批未调用 |
| 显式结论创建/查询/删除 | 支持 conclusions POST、list POST、query POST、GET/DELETE ID | 创建调用 batch embedding，不是额外语义提取；语义 query 调 embedding；list/GET/DELETE 不等于 LLM 推理。需适配及真实隔离契约测试 |
| 来源证据 | Conclusion 响应有 source_ids、session_id；手工结论源码明确 internal_metadata={}，没有 message_ids | 显式结论 API 不接任意 metadata/用户事件证据字段；必须由本地操作回执关联真实 user event 与远端 conclusion ID，不能伪造 Honcho 原生消息引用 |
| 观察配置 | observe_me / observe_others 属于 SessionPeerConfig；peer card use/create 属于配置对象 | 同一 user 可观察；main/plot_ds/review_qwen 在 session 关闭不必要观察；R2 验证具体组合 |
| 暂停 / 删除 | reasoning、summary、peer_card 有配置控制；workspace/session DELETE 支持，结论 DELETE 是软删除，reconciler 后清理向量 | 应用现有 enabled/epoch 要继续 fencing；单项撤销后不复活仍须 R2 实测，不能以 DELETE 204 证明 |
| 超时后核实 | 消息可按来源 metadata 过滤/分页取回，结论可 list/GET 对账 | metadata 没有唯一约束保证；unknown 不盲重发。显式结论无幂等字段，需回执及内容/身份核实 |
| 累积后归纳 | 支持 token 累积阈值、最长年龄、FLUSH 开关 | 无需每次绘图额外调提取模型；当前生产配置偏向测试即时 flush，见16.4 |

目前未发现上述能力必须升级服务才能实现；SDK 与 API 版本不同，R2 优先按已部署 HTTP 契约适配，兼容问题须隔离验证，不能照抄最新版 SDK。

只读状态统计：65 个 thread，106 条 conversation_turns，17 条 visualization_dialogue，21 个图任务（13 succeeded / 8 failed）；3 个 memory_users、2 条已 sent 旧 outbox、2 条 active 旧偏好。chat 原问题 SHA、dialogue 内容 SHA 校验无失配。故障快照保留原位置，105154 字节，SHA `08065c05d11b839c2bb74ac0c65bf6e8a84a64568b79479a8637d8919bc20ba3`。按用户/世代/状态脱敏分组在验证目录，不导出私有正文。

迁移映射已落定：conversation_turns 由 scope_key→runtime_threads 的所属用户/会话核验，input_sha 校验；visualization_dialogue 的 chat:* 是已存在主对话的拷贝、chart:* 为图卡来源，按 owner/thread/source_id 核验去重；旧 chart_preferences 仅为后续迁移来源，需以 owner/epoch/state/evidence/source_artifact/supersedes 关系筛选，不能把 active 计数当作已获迁移授权。**没有执行生产迁移。**

预算耦合扫描记录344处引用，主要链路为：主 Agent RunBudget/native_budget/skill_budget → parent allocations → visualization ledger/provider 预留 → worker 修订/任务期限；另有 daily、job/campaign 及验收门禁。R4须整体退休累计准入，R1没有将旧限制改大，也未声称已经解除旧生产预算。ReadonlyInputProjection、来源哈希、unknown和取消仍需保留。特别是 scripts/run_autonomy_proxy.py / DailyBudget 对 Honcho memory 角色仍有 daily 请求/用量 reserve 与429门槛，不能漏改；本批只调整归纳节奏，没有宣称已退休这些门槛。

### 16.2 R1 实现边界

- `ConversationEvents` 复用 bindings SQLite：稳定 event_id、单调提交 sequence、owner/thread/request、作者、正文 SHA、目标图/任务/epoch 字段；用户事件、目标 envelope、旧 turn 与 pending 投递意图同事务提交。冲突/繁忙全部回滚，重复 request 不重复输入。投递表目前为**未启用的 R2 投递基础**，pending 不表示 Honcho 已保存。
- 图卡和手动绘图经主对话 runs 入口；服务端验证目标图与数据引用，原话保留，目标作为服务端 instructions 单独传给主 Agent。私有绘图桥校验显式图卡目标，禁止模型换成别的图或另走 create。请求号和目标保存在主对话 pending 中，未知回执不自动再次创建。
- 新反馈出现在 conversation_turns / 主会话恢复中。主 Agent 澄清或没有创建图任务也可正常结束，前端不等待不存在的 task_id。旧写接口统一409并说明刷新页面，不再保留第二生产者；旧产物/文件/任务读取和取消保持原有权限。
- 增加通用 `/threads/{thread_id}/events` 增量读取；旧历史为单独 legacy_items 只读桥，不自动投递旧历史至新记忆世代。任务状态/发布从既有 visualization_events 按稳定来源重放至统一事件，跨库中断可重复核实；无需新建任务队列。该回流为读取驱动基础，后台持续派发和 memory.operation 完整接线留 R2/R3。
- 前端移除图卡独立 readMemoryVersion 和 create/revision POST 决策；复用主对话用户原话、请求恢复、进度与最终回复。不新增图表记忆页或用户 scope 参数。旧内部任务 v1 和语义 writer 尚供旧代码兼容，R2—R4 退休；不得把当前候选提前作为整套 Honcho 重构上线。

### 16.3 服务器验证

所有测试只在服务器执行。本机仅编辑、同步和 Git 操作。候选 `umask 077`，项目内 basetemp 先创建父目录；初次 fixture 权限和缺少父目录错误已修正，未通过修改业务逻辑绕过。

| 类别 | 结果与限制 |
| --- | --- |
| 后端确定性 / 回放回归 | hermes_runtime + visualization_runtime：851 passed、1 skipped、3 failed；三项均在同服务器 `a19254c` 原快照对照复现，详见 baseline-tests.log。新增事件层覆盖并发幂等、目标变更冲突、所有权、重启、chat→feedback→chat、繁忙回滚、任务回流及无图澄清 |
| 已有三项失败 | test_authoring_s7::test_update_leaf_requires_dependent_version_repairs；test_skill_s2_completion::test_template_reuse_has_different_parameters_and_selective_branches；test_skill_s2_completion::test_draft_is_separate_hashed_and_cannot_add_unregistered_tools |
| 前端 | npm run check：187 tests通过，format/lint/typecheck/build通过；保留既有大 bundle 提示 |
| 桌面 / 手机 Playwright | 6 passed，接口回放：主对话出图→图卡反馈进入runs→新版本→刷新不发POST；未知入队保留同request/target→恢复→取消；失败阶段说明。URL/title、非空、无overlay、console、图片完成与横向溢出检查通过 |
| 浏览器路径 | Browser skill/runtime 未列出，按 frontend-testing-debugging 技能使用项目 Playwright；服务器已有固定renderer镜像内 Chromium，以 network none 容器运行，候选依赖在独立目录安装 |
| 真实 Honcho | 仅 OpenAPI / 镜像源码 / 只读状态核验；没有合成消息、显式结论、真实归纳或跨session召回测试 |
| 真实主Agent / DS / Qwen / Docker图面 / 生产页面 | 未运行新的真实连续流程；页面图像为合成fixture，不能当作绘图质量或默认规则验收 |

长证据统一保存在服务器 `.tmp/honcho-r01-20261129/`：baseline.json、honcho-openapi.json、honcho-source-identity.txt、honcho-*.py、contracts-summary.json、budget-couplings.txt、migration-readonly-{counts,groups}.json、backend5.log、baseline-tests.log、front-check2.log、front-final2.log、targeted-final.log、e2e2.log、screenshots/。不得提交凭据、私有事件正文或原生隐藏推理。

### 16.4 最新记忆节奏与后续依赖

用户进一步确认：相邻几轮要求作为上下文送给绘图 Agent；**每个绘图请求都读取 Honcho 的同一 user peer / session 上下文**（包含可用 peer card / representation），普通持久语义归纳等累计消息/token 达阈值后触发，不按每次绘图另做一次提取。显式“以后默认…”仍须当前上下文立即生效，远端显式结论/回执由 R2 处理；不依赖自动归纳恰好完成。

生产审计原值为 `DERIVER_FLUSH_ENABLED=true`、`DERIVER_REPRESENTATION_BATCH_WORK_UNIT_TARGET_TOKENS=0`、`DERIVER_REPRESENTATION_BATCH_MAX_AGE_SECONDS=1`。根因为旧 manage_honcho_test.py 将测试即时 flush 参数一并用于 --production。候选已分开生产与隔离smoke默认：生产 false / 512 / 1800，测试仍可 true / 0 / 1；配置样例同步。512 是每工作单元的累积触发阈值，1800秒是低流量老化兜底，**均不拒绝用户请求、不限制总用量/费用**，与每轮读取独立。用户已授权修改 Honcho 配置；现已实际应用并核验：在 network none、只读根文件系统的同镜像容器验证配置加载；切换前 active_queue_sessions=0、无 error 的 pending queue=0；只替换 API/deriver 的三个环境值，镜像、数据库及挂载不变，无 schema 迁移。两服务 `/health` 就绪、运行中 deriver 的实际 settings 为 False / 512 / 1800，切换后队列仍为0。八个应用角色保持原容器且 healthy，未切换应用候选。

持久化环境文件仅更新这三个键；Honcho 管理脚本和配置样例同步修复，避免以后启动又带入测试参数。旧 API/deriver 容器以 `-before-batching` 后缀停止保留、restart=no，避免双writer；原环境与容器配置在服务器验证目录 honcho-batching/ 中以0600保留，含凭据，**禁止下载或提交该目录**。本次回滚预备已完成，未实际触发回滚，不能声称回滚演练通过。脱敏结果为 honcho-batching-result.json。批处理配置补充测试与事件/客户端/通用记忆回归60项通过（targeted-final.log）；最终 ruff 检查通过。前端最后格式化后 npm run check 再通过（front-final2.log）。这证明配置生效，不代表真实归纳/召回与跨轮默认流程已经验收。

R2需要：按本次3.2.2契约适配可靠投递和unknown核实、source关联、epoch/暂停/删除、阈值归纳与每轮召回；R3接主Agent真实出站上下文及DS/Qwen同版本快照；R4退休全部累计预算和旧writer；R5验证“首次出图→以后默认的新反馈→第三次省略规则→多轮无关图后仍使用新默认”，并覆盖临时覆盖/撤销/新session/归纳延迟。**本批没有宣称最终默认规则流程已全链路通过。**

## 17 R2 / R3 实施记录（2026-11-29）

以两分支共同的 `706056e` 为基线，候选在服务器 `.tmp/honcho-r23-20261129/candidate`。本机只编辑、同步和 Git；测试、真实 Honcho 及浏览器均在服务器执行。**R2/R3 实现与隔离验证完成，未切换应用生产、未迁移生产记忆。** 八个生产应用角色收尾仍 healthy；R0记录的 platform/hermes-main 实际 Image 保持一致。无关未跟踪图片继续保留。

### 17.1 R2：Honcho 唯一新路径

- `honcho_v3.py` 按部署 3.2.2 HTTP 契约实现真实消息投递、按来源核实、全部分页、session context 指向同一 user、跨 session peer context、结论及带真实证据的按需 chat。用户 peer 观察开启，main/plot_ds/review_qwen 关闭自画像和相互观察；作者及事件/任务/产物引用保留。未升级生产 Honcho。
- `unified_memory.py` 复用原 memory_outbox 与身份 HMAC/epoch，原协议1记录保留，不由协议2重新发送。启动水位避免将旧历史自动导入；新普通可见事件不再按偏好正则挑选，memory.operation 仅作回执，不重复当用户消息。任务事件从原 visualization_events 后台幂等回流，不增任务队列。
- pending→sending 技术租约→acknowledged/unknown 分开。消息 unknown 按准确事件ID、正文和作者查远端；结论 unknown 按准确内容和用户视角核实，缺失/歧义不重发。显式操作计划、每条存储回执及恢复租约持久化；部分成功、并发核实和重启可恢复，不把空计划误认为未知 chat 已成功。
- 每轮共享上下文读取 session、user peer 及结论；不为每张图另调语义提取。显式默认保留完整用户原话，立即进入当前任务和最近操作一致性缓存；拿到准确结论ID并在召回中核实后，缓存可仅保留回执引用。显式保存不依赖出图成功。
- 主 Agent 新增内部 run 绑定的通用 memory_control，支持 remember/correct/forget_one/ask/read_events/reconcile；必须引用当前真实用户事件，不能指定 owner/workspace。专业模型无记忆 writer 或凭据。沿用通用记忆页面/API，新增 acknowledged、revoked 文案；工具专属路由仍404，无用户 scope 参数。
- 实际部署的消息 PUT 只能改 metadata，不能删除正文。因此单项更正/撤回采用**世代轮换，保存未撤销的真实 Honcho 结论，再异步删除旧 workspace**；递归排除 source_ids 指向已撤销结论的派生项。来源事件与旧/新结论ID映射留在操作计划/回执。旧任务/归纳只能写旧世代，新召回不会复活旧默认。已有独立绘图任务保留接受时冻结要求，整清/暂停/撤权仍阻止旧上下文发布。
- 此兼容策略保留其他结论及页面原始聊天/产物，但不会把旧世代所有原始消息和 session 摘要重新灌进新世代；短期上下文从新事件与保留结论重建。旧来源仍有本地审计记录。物理删除依赖 Honcho 后台状态，pending 必须如实显示。
- 暂停在接收时记录 epoch/revision/enabled，恢复后才 drain 也不学习暂停输入。在途复制逐条检查状态；暂停或整清撤销未完成计划。清空撤销旧操作、投递、缓存及迟到回调，新世代不导入旧历史。已发送远端调用不能假称撤回，旧世代另排幂等清理。

### 17.2 R3：原生出站与专业模型共同版本

- `turn_context.py` 在统一用户事件基础上形成可复现快照：精确当前原话、近期真实事件、Honcho及操作回执、来源水位、目标图、内部版本和 canonical SHA。当前原话不截断；近期历史采用约12000字符投影目标，超出部分用 Honcho现有摘要/画像及分页原文补查，不再以128条/16000字节拒绝新路径。
- `native_context.py` 接入固定 Hermes **实际 provider 请求**，同时处理顶层 messages 与 DeepSeek 的 extra_body.messages。显式非空 sentinel 防止原生 API/SessionDB 恢复全历史；替换历史语义部分，保留当前轮合法 assistant tool_calls/tool 响应协议，精确恢复被原生合并的当前原话。SDK重建客户端也装同一适配。当前快照变化在下一次出站生效，记录 context_id/revision/outbound SHA。
- ReadonlyInputProjection 独立保留，支持 extra_body，核对真实回执 SHA、不可信数据封装和完整数据引用；不会改持久化全量数据。原生源码及 budget.lock.json pin 保留。R4尚未退休的旧预算适配仍在，因此本批不宣称整个项目已无预算门槛。
- 主 Agent委派只传服务端真实快照；v2将其建议 task_brief 与用户原话分开，数据/目标引用和共同摘要冻结。DS生成及Qwen实际HTTP包的共同语义内容完全相同；Qwen另接实际候选PNG和独立数据依据。v2不调用旧 extract/resolve、本地语义偏好或 DS memory_changes writer，发布也不写长期偏好。
- DS/Qwen缺少历史可提出自然语言 context_request。统一适配向Honcho补查后保存新共同版本，再从DS生成继续；双方不会只收到一侧的新要求。原版本和问询回执保留，重复同问题无新证据返回具体错误；未知外部问询保持 needs_reconciliation，不借绘图账本核实伪装成功。

### 17.3 服务器证据与实际边界

| 类别 | 本批结果 |
| --- | --- |
| 后台完整回归 | **868 passed、1 skipped、3 failed**。三失败与R1旧基线相同：authoring_s7 的依赖版本修复；skill_s2_completion 的模板参数/分支及未注册工具草稿。没有冒称全绿 |
| R2/R3专项 | **37 passed**：普通输入全部投递且每轮读取、消息/结论丢回执不重发、跨会话显式默认、140轮无关消息、重开快照、暂停恢复、单项撤销保留其他默认、迟到旧世代、部分复制/并发核实、通用页面UUID回执、memory代理跨旧日/总/活动限额、extra_body投影、两模型同版本及补查换版 |
| 真实Honcho契约 | 使用独立数据库/卷及18340端口，同生产3.2.2镜像，无生产记忆挂载。真实消息ID/结论ID、关闭归纳worker时立即跨session默认、单项撤回地速并保留高度、暂停和整清后的空新世代通过 |
| 真实远端故障注入 | 在真实写入提交后丢消息/结论回执：核实后各只有一条远端记录；写入后立刻清空的迟到回调不恢复新世代。隔离deriver停止时旧workspace物理删除为 **pending**，状态真实，未宣称已物理清除 |
| 真实自然归纳 | false / 512 / 1800配置；两条合成用户消息累计 **842 token**，没有调用显式结论写入，真实worker形成6条结论。其中 `p2JKsx6N_gxD3CX9rbUzb` 保留“未来地速图用m/s，明确要求knots例外”。另含真实数值换算、缺失保留间隙、方向图不强加速度轴条件 |
| 真实语义补查 | 对上述合成workspace提出省略单位的新问题，返回m/s默认和例外，evidence含实际结论ID，非模型自行编造引用 |
| 固定Hermes原生Agent | 服务器既有固定镜像实例化真实 AIAgent，经过真实run_conversation/历史解析/SDK调用边界；模拟provider响应，未调用云端主模型。1次边界调用，无旧SessionDB全历史，context及outbound SHA可核验 |
| 专业模型/渲染 | 捕获真实HTTP组包，**provider响应与渲染器为回放/fixture**，证明DS/Qwen共同摘要、原话/建议分离、Qwen带图和v2无DS writer；不是实际云模型绘图质量验收 |
| 前端 | npm run check：**187 tests**，format/lint/typecheck/build通过；既有大bundle提示保留。新增e2e状态断言随后由服务器Prettier及Playwright验证 |
| 桌面/手机页面 | **8 passed**，服务器固定renderer内Chromium、network none、4173候选。图卡反馈/刷新无POST、unknown恢复取消、失败阶段，以及通用记忆pending→unknown→acknowledged→revoked→删除pending/completed。URL/title、非空、无overlay、console、交互、图片和横向溢出检查通过；接口为回放，不是生产页面验收 |
| 静态检查 | 本批全部34个Python变更文件ruff format/check通过；git diff --check通过 |

Browser插件所需browser技能未列出，沿用 frontend-testing-debugging 的服务器Playwright回退；没有在本机启动测试或浏览器。截图 screenshots/memory-ack-{chromium,mobile-chromium}.png 显示远端存储确认文案；unified-memory及visualization截图覆盖删除和图卡状态。

真实模型外发最初被自动审批拒绝，原因是隔离代理挂载现有官方密钥并向外部模型发送内容尚无具体授权；用户随后明确允许仅向 **https://api.deepseek.com** 发送合成绘图偏好对话。授权后完成真实归纳和语义补查，没有发送生产记忆、真实轨迹或PNG。独立18342代理仅对memory角色观察用量，不走daily/lifetime/campaign准入；其他角色完整限额退休仍属R4。

最初隔离代理受服务器DNS解析异常影响，保留12条unknown；旧库零默认值**不代表实测0 token**，用量未知。修复为沿用现有代理容器的DNS配置，仅作用于新隔离容器，未改宿主或生产DNS；新增unknown指纹阻止同体重放。最终 **2条成功调用** provider usage合计输入 **5762**、输出 **267** token；其中自然归纳1条为1684/132，另一条为语义补查。没有为unknown编造费用或覆盖旧回执。实际金额未核算。

收尾停止隔离API、deriver及模型代理，保留隔离数据库/卷、失败/unknown和私有证据。隔离代理启动时只读挂载经授权的既有密钥，私有环境/账本留服务器0600/0700目录，禁止下载或提交。

证据统一留服务器 `.tmp/honcho-r23-20261129/`：live-honcho-contract.json、live-fault-result.json、natural-derivation-{observation,result}.json、semantic-query-result.json、provider-usage-final.json、native-actual.log、new-tests-final.log、backend-final.log、frontend-check-final.log、e2e-final.log、ruff-final.log、lint-final.log、production-final-health.json、screenshots/。`isolated-private/`含凭据，不进入Git；不提交原生隐藏推理。

### 17.4 下一阶段

R4继续整体退休主Agent/专业任务及共享技能链上的累计token、调用/轮次、修订、时长/费用准入与父子预算联动，保留权限、取消、租约、来源投影、unknown和历史失败可读。memory代理为本批真实归纳已先解除累计准入，不能据此宣称所有角色已完成R4。

R5仍须真实主Agent→Honcho→DS→Docker→Qwen→页面连续验收：首次出图、图卡“以后默认”的修改、第三次省略、多轮无关绘图后继续默认，及临时覆盖/新session/撤回。**本批验证了记忆与共同上下文机制，没有宣称这条真实图表交付全链路通过。** R6迁移演练、离线角色镜像、独立门户预检和受控生产切换均未执行。

## 18 R4 实施记录（2026-11-29）

本批基于 `dd3dbd8`，全部执行、测试及浏览器运行在服务器 `.tmp/honcho-r4-20261129/candidate/`。没有切换应用生产、迁移生产记忆或调用真实云模型；本机仅同步代码、查看服务器截图和操作Git。R2/R3记录保留其当时边界，以下为R4最终状态。

### 18.1 用量观察与原生迭代

- 主Agent、技能作者、专业子任务及Honcho/author/trial代理均退休累计token、模型/工具调用、轮次、修订、总时长及费用准入。旧字段只用于兼容历史，输入旧数值不会恢复限额；配置、设置页和直接预测表单不再提供累计额度设置。单HTTP、渲染、脚本沙箱技术超时以及并发/容量/权限边界保留。
- `RunBudget`、`JobBudget`、`DailyBudget`及可视化账本保留既有数据库名称和回执，记录调用状态、请求估计及供应商实际usage；估计不冒充token实测。缺失usage保留空值或未报告标记，未知调用不编造费用。没有把上限改成巨大整数，也不缩小未指定的max_tokens。旧已终结运行不重新开放，旧预算失败原因仍可读。
- 新增持久化主模型调用状态与请求指纹，SDK自动重试关闭；发送中/unknown的相同请求跨重启禁止重发。代理及绘图账本保留既有unknown核实、唯一调用键和实际副作用回执，已知连接失败与结果不明分别记录。
- 固定原生Hermes默认有限迭代不能直接接受None。`native_unbounded.py`先核对 `observation.lock.json` 中7份原生源码SHA，再仅在进程内适配已审计的计数比较、警告和诊断；无上限明确为None，供应商调用计数只观测。原生文件、`budget.lock.json`及工具权限pin保持原状。重复外层错误和无进展仍报具体错误，不以累计成功调用次数终止。
- 重建SDK客户端时按包装链重装观察器及共同上下文，修复同对象重置create方法绕开观察的问题。ReadonlyInputProjection、可信回执SHA、不可信输入封装、bridge绑定/清理及R3共同上下文继续保留；Honcho负责摘要，未启用隐藏辅助压缩调用。

### 18.2 生命周期、旧writer及兼容

- 接受子任务后只记录父运行来源，不等待父轮结束，不导入父用量，不从父账本扣费，也不随父轮正常结束终止。专业任务自有持久状态、worker租约和generation；暂停、取消、撤权、过期批准及失效世代仍阻止执行/发布。结束一个委派会话不会结束整个job。
- 可视化任务不再以累计请求/token、max_revisions或任务总耗时停止；相同源码、反馈和上下文反复失败时返回render_no_progress/review_no_progress。单次HTTP/渲染超时、容器安全、产物来源和审图绑定保留。
- 新建/修订仅接受统一共享上下文，移除旧入口的extract/resolve、本地偏好语义决策及DS memory_changes提交副作用；发布成功不等同记忆保存。旧v1、历史记忆回执与预算失败记录继续只读且校验来源摘要，迁移代码保留。Honcho仍每轮读取，普通消息按既有阈值归纳，不新增每图提取或专属记忆页。
- 共享脚本/RAG路径退休累计工具、检索、读取、总脚本执行次数和代理总数量门槛；保留根代理委派权限、证据亲自回读、不可重发、副作用指纹，以及单脚本CPU/内存/协议/循环安全边界。历史独立验收脚本的数据和外发授权不由本批扩大。

### 18.3 服务器验证及限制

| 类别 | 结果与边界 |
| --- | --- |
| 后台最终完整回归 | **831 passed、1 skipped、3 failed**。失败仍为R1/R2基线的authoring_s7依赖版本修复、skill_s2_completion模板参数/分支及草稿依赖版本两项；没有新增失败，也不宣称全绿 |
| 专项矩阵 | **104 passed**：跨旧60000/2000000及调用/日/活动额度、真实usage超过估计、SDK重建/流式、unknown重启、来源投影、父子独立、撤权/取消与共同上下文。完整回归另包含脚本连续12次后unknown不重发等收尾断言 |
| 固定原生AIAgent | 实际run_conversation/工具循环，**71次模拟provider边界、70次合成工具效果**，max_iterations=None，模拟输入usage累计3550000，71条成功调用账本及共同context_id一致；Docker network none，无真实模型外发 |
| 代理边界 | 三角色ASGI+MockTransport越过旧1请求/1token及8000000日额度仍继续；未指定输出上限保持未指定，鉴权及相同unknown指纹禁止重发。不是云端吞吐/费用测试 |
| 暂停/清空发布围栏 | 共享v2审图通过后暂停或清空记忆，仍返回memory_context_revoked且不发布；DS writer无副作用，旧保存回执可读 |
| 前端 | npm run check：**40文件、186测试通过**，格式/lint/typecheck/build通过；仅既有bundle体积提示。移除了一项已退休额度校验测试，以新行为断言替换 |
| 桌面/手机浏览器 | **12 passed**：设置页用量/无轮次编辑、直接表单无额度输入且参数校验有效、历史部分结果、Honcho状态、图卡反馈恢复、unknown取消和失败阶段。服务器Chromium、network none、接口回放；截图已检查无横向溢出及遮挡 |
| 静态检查 | **69个Python变更文件**ruff format/check通过；策略schema由服务器模型重新生成；本机/服务器最终源码SHA清单留档；RAG收尾专项53通过 |
| 应用生产只读核对 | 8角色镜像、运行及healthy状态与R2/R3结束记录完全一致；无生产配置/数据库写入，无生产记忆迁移 |

旧额度拒绝、DS语义writer及本地偏好集成的测试已按退休契约替换，故完整回归数量不能与R2/R3的868项直接相减评判覆盖率。保留历史格式/回执、所有权、unknown和迁移校验；不靠skip掩盖退休路径。浏览器所需browser技能未列出，沿用frontend-testing-debugging的服务器Playwright回退。

证据位于服务器 `.tmp/honcho-r4-20261129/`：backend5.log、backend-summary.json、candidate/.tmp/results5.xml、final-matrix.log、native-actual.log、frontend-check-final.log、e2e-final.log、format.log、lint.log、production-final-health.json、source-manifest.json及screenshots/。证据为合成/回放，不提交凭据、运行数据库或隐藏推理。无关未跟踪图片继续保留。

### 18.4 后续边界

R4完成的是生命周期及累计限额退休的隔离实现。**R5真实主Agent→Honcho→DS→Docker→Qwen→页面连续绘图仍未完成**，必须验证“以后默认”修改、第三次省略、多轮无关绘图后继续默认，以及临时覆盖、新session、撤回和归纳延迟。R6迁移演练、生产上线和回滚仍未执行；不能将本批回放作为生产就绪或真实图表质量验收。

## 19 R5 实施与真实验收记录（2026-11-29）

本批基于 `051a3df`。全部测试、真实模型调用、Docker及Playwright运行在服务器 `.tmp/honcho-r5-20261129/`，本机仅编辑、同步、操作Git及查看服务器PNG。R5已完成，以下区分真实模型整轮与故障fixture，不能将候选页等同生产门户。

### 19.1 隔离环境和外发范围

- 候选使用独立SQLite、产物目录、认证密钥及只含合成数据的独立Mongo；复用R2/R3隔离Honcho数据库。没有挂载或读取生产记忆。Honcho deriver全程停止，验证显式要求无需等待自然归纳；普通消息仍走既有投递/阈值归纳机制，未增加每次绘图提取。
- 实际固定Hermes `AIAgent`、`run_hermes_api.py`、DeepSeek SDK、工具桥、可视化worker、固定renderer及Qwen均运行；主模型与绘图模型为独立配置的 `deepseek-flash`，官方 `https://api.deepseek.com`；审图为现有 `qwen3.7-plus`，官方阿里云北京实例 `https://ws-sndxmaj2vw2brl4s.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`。没有替换真实验收的模型响应。
- 用户先授权合成偏好真实归纳，随后明确授权本批仅外发 **scat20161015_20161021 / 100016 的509点**及对应PNG至上述官方接口。真实数据由既有只读MCP读取11页，隔离来源服务只提供这一个被授权航班及合成fixture，没有外发其他航班或生产记忆。服务器私有配置和密钥未下载或提交。
- 候选平台18440、原生Agent18441、隔离来源服务18137、渲染18444、Mongo18445、Vite4176均为服务器回环地址。候选页连接真实API，不mock业务接口；不包含生产门户认证部署、生产工作流目录及生产模型任务。两身份隔离使用服务端配置的Alice/Bob身份，不是两个生产门户账号。

### 19.2 本批代码修复

- v2生成协议明确要求完整JSON对象；官方DeepSeek JSON模式需要提示含JSON。修订末尾再次提供完整输出契约，防止只返回函数续片。无效输出仍报 `invalid_shared_generation`，不拼接猜测代码、不执行、不交付。
- 绘图提示明确缺失值必须先判空再换算，不能 `Number(null)` 或 `null * factor` 造零值；补充实际 `{width,height}` 视口契约、手机短标题和换行，以及刻度、轴名、颜色条/图例、页脚分别留空间。图形和统计仍由模型自由编写，没有换成固定图表模板。
- 实际修订发现连续visualMap的itemWidth/itemHeight被当成CSS宽高，导致横向配置仍呈高竖条；补充其旋转前短边/长边含义。依据为[Apache ECharts官方测试示例](https://github.com/apache/echarts/blob/master/test/visualMap-continuous.html)中的横向20/200配置。审图图片后的结尾不再重复v2旧图投诉，原话和任务仍完整保留在共同上下文中，减少旧缺陷锚定。
- Qwen除实际两张PNG及独立全量数值/时间摘要外，还读取**经SHA核验的实际候选源码**；源码内容只是证据，不是审核指令。源码被替换则 `review_source_changed`。审核提示明确旧图反馈不证明当前候选仍有同样缺陷，裁切/遮挡需指出当前文字和遮挡元素；正常末端刻度不等于数据截断。仍阻断真实单位、数据、缺图和不可读问题。
- 供应商错误只提取有限长度响应中的已知错误码，账户欠费/余额不足显示 `provider_account_unavailable`，不当作JSON能力协商再发第二次。已知连接前失败与发送后结果未知分别显示；无效生成显示未执行代码。旧调用和失败回执保留。
- 真实长历史发现Honcho `sessions/context` 默认又返回全历史messages，虽本地近期事件已投影，SDK出站仍膨胀。现将该重复原文列表从模型投影移除，保留Honcho摘要、画像/peer card、结论及来源，并提供认证原始事件补查入口。原始消息仍在归档，不删除；当前原话不截断，也未新增token或字节拒绝门槛。

### 19.3 真实连续绘图链路

以下均通过实际候选页或实际API进入主Agent，使用真实Honcho、DeepSeek、Docker和Qwen。图卡反馈通过页面表单进入同一会话；定向修订更早图时使用明确artifact，未偷偷改成最新图。

| 场景 | 已核验证据 |
| --- | --- |
| 首轮及图卡长期默认 | 初始合成地速图 `5a380aac03174c66808bdb7781817e7b` 使用kt；图卡反馈“以后未说明默认米/秒，仅本图用节例外”生成 `648749daa3bd42b8af1a2af44b3de58d`。真实Honcho结论 `xj4w8QJLqoKShvJ1g9vaf` 已确认；49个有效值真实换算，缺失点不补零 |
| 第三轮省略单位、换真实数据 | 509点地速散点+直方双面板 `721183b7835f441d874c0bea50b93fdc` 使用m/s；后续只修旧图手机版式生成 `cb0cc5008ebc4966a342e38fae8ef661`。快照11页509唯一点与授权原始捕获逐点一致，散点509有效值，最大换算误差0.000257m/s，24个等宽分箱频数逐项匹配，总数509 |
| 多个无关绘图后默认仍在 | 实际完成方向玫瑰、高度箱线、航向时间热力图，再回到省略单位的地速图 `75f20101d9224fa4827ca1e31ed43381`，仍用m/s；未把速度单位或散点图要求强加给无关主题 |
| 临时覆盖与新会话 | `9a9e96d62380427cb77bcd75e70592b2` 仅该图用kt；点击真实“新建会话”后的 `1b186d7ae92344f3b52ca10fe9ca8bc5` 再次省略单位，恢复m/s。独立执行ECharts读取实际series，均49有效观测，另一个null保留缺失；数组有50个槽不等于50个有效值 |
| 最终重复链 | 多次无关任务及长历史之后，再实际提交三轮：省略单位 `9a0ba4420e2246679d2b20d294cd668e` 为m/s；仅本图kt `896d1d099343441aa10768c5dc3de219`；真实新聊天省略单位 `90475e331ace4e4b8efbe0bc23f7a428` 恢复m/s。两个视口均49有效值，m/s最大误差0.000067，kt精确匹配。Alice全批仍仅2次已确认remember，未逐图新增长期规则 |
| 单独记忆及多指标 | 不出图的高度规则得到第二条真实Honcho操作回执；高度米、地速m/s、升降率按原话分别保留。高度箱线 `967d9da4cb7741f7a48432a7e01591cc` 原始ft乘0.3048，5组各10点，线性分位数与独立计算最大误差0.004m（显示保留两位） |
| 方向统计和旧图修订 | 玫瑰最终 `7e6dcf06508a4a28914af7f315243578` 为原50点的16扇区，频数逐项独立核对，总数50；短方位与独立角度定义避免原图手机圆周文字重叠 |
| 热力图最终修订 | `d9ef4acdfe054ebaaf434f714fb16d3e` 经真实图卡反馈及DS/Qwen完成，手机时间刻度、轴名、横向颜色条和页脚分开。6个50秒时间箱×8个45度航向箱共48格，两个视口每格频数与独立计算一致，总数50。人工复核确认前版颜色条及轴名遮挡已修复 |
| 两模型共同上下文 | 对每个实际context_id+snapshot_id归组比较DS/Qwen的canonical共同语义SHA，全部一致；保留精确当前原话和目标图引用。每次实际审图发送桌面/手机PNG，记录真实字节SHA，不用文件名或模型自述证明看图 |
| 父子生命周期 | 主回复完成后child仍继续生成/渲染/审图并独立发布；真实主运行和任务ID分开留档。取消和unknown围栏未因移除父预算而放开 |

数值核验是在独立审计容器中执行实际发布源码及同一全量输入，固定同一renderer镜像、network none；额外采集ECharts `getOption`，未替换正式渲染器或供应商响应。单位标签、有效观测、统计与实际生成值同时核验，未只读DS解释。原始509点SHA `19b2fede325056c6ae60e636271f5541bcdbb98f7ee4bc891e74416f363dde26`，证据完整留服务器。

### 19.4 长历史、故障及隔离矩阵

| 类别 | 结果与边界 |
| --- | --- |
| 长历史真实SDK出站 | **生成20/100/140事件历史fixture，各接一次真实原生Agent/DeepSeek问答**，不是140轮云端对话。修复前SDK消息约103/158/400KB；修复后102865/97800/97829字节，19/18/18条，均保留精确当前原话并召回m/s默认，无新增持久记忆操作。引用“以后用节”的文字没有变成新默认 |
| 归纳延迟 | 本批真实绘图全程deriver停止，显式结论确认后下一轮及新session仍正确；自然阈值归纳的真实验证见17.3，不把显式写入伪装成自然归纳 |
| 图失败与记忆独立 | 专用控制身份，**真实Honcho和Docker，模型响应为明确fixture**；记忆确认后代码受控抛错，重复同源码 `render_no_progress`，Qwen未被调用，已确认规则仍存在；另一个排队任务取消成功。该故障不是云模型生成质量验收 |
| 暂停、撤销、清空 | 同一控制身份真实Honcho：暂停保留当前输入、无Honcho召回且暂停消息未补学；单条撤销地速保留高度；整清后空新世代。物理删除仍 **pending**，未宣称已删除。迟到回调围栏及unknown丢回执故障见R2/R3、R4专项，本批未重做有副作用的未知外发 |
| 用户隔离 | 两个服务端实际配置身份，Bob读取Alice历史、任务、产物和PNG均404，Bob新记忆为空；浏览器不传用户scope，也不开放工具专属记忆页 |
| 页面真实API | 服务器Playwright，桌面1280×900及手机390×844：URL/title、非空、无overlay、console无错误、无横向溢出，实际PNG加载、来源展开、反馈输入可用；刷新0次POST runs。此前真实表单提交和旧图反馈完成整轮，无接口回放 |
| 回归 | 后台完整 **835 passed、1 skipped、3 failed**；三项仍为原有authoring_s7依赖修复及skill_s2_completion两项，未新增失败。专项56通过，11个Python文件ruff format/check通过。前端源码未改变，R4完整npm check基线保留，本批增加实际API浏览器验证 |

Browser技能未列出，按已读取的frontend-testing-debugging使用服务器既有Playwright回退，没有在本机启动测试或浏览器。实际生产门户没有部署候选代码，本节页面验证不等同生产页面验收。

### 19.5 保留的失败和收尾边界

- 首次隔离来源服务连接配置错误和JSON提示缺失均产生明确失败，修复后通过新用户请求重试；没有覆盖旧任务或重复发送unknown。
- 真实Qwen曾返回Arrearage，用户在阿里云恢复后继续真实验收。旧400回执保留；新账户错误分类专项确认只发一次、不做schema回退。没有替换Key、自动充值或改生产配置。
- 方向图修订曾返回缺失函数头的非JSON续片，严格失败；强化完整输出协议后新请求成功。模型仍可能返回无效格式，失败会明确展示。
- Qwen存在误报和漏报：一度反复沿用旧图标题/竖条指控，人工查看当前PNG后取消三个修订任务，分别修正旧反馈锚定和颜色条参数指导；取消中断的 **3个发送后调用** 保持unknown，不重发，任务经沙箱停止核实均cancelled。另有获pass的手机热力图颜色条/轴名遮挡，通过新图卡反馈实际修订到上述最终图。没有降低major门槛或人工修改审图回执；最终验收通过不代表自动视觉审核无误或未来每次都一次通过。
- 保留失败/取消/unknown及真实调用用量，未知usage不冒充0、不编造实际费用。没有增加累计调用、修订、token或费用硬限制。

证据位于服务器 `.tmp/honcho-r5-20261129/`：flow.json、real-509-integrity.json、numeric-audit/、numeric-verification.json、histogram-final-verification.json、box-rose-verification.json、heatmap-final-verification.json、communication-evidence.json、long-history{,-fixed}.json、memory-final.json、identity-isolation.json、control-matrix.json、ui-final{,-heatmap}.json、backend-final5.log、shared-contract.log、format.log、lint.log、production-final-health.json、cleanup.json、source-manifest.json及screenshots/。`candidate/var/r5-private/`、`.env`、数据库、真实提示正文仅留服务器私有目录，不进Git，不提交隐藏推理。

收尾停止本批隔离平台、主Agent、绘图worker、来源服务、沙箱、Mongo、Vite，以及为本批重启的R2/R3隔离Honcho API/模型代理；deriver未启动。保留隔离数据库、待物理删除状态、失败/取消/unknown和私有证据。生产8服务的镜像、入口命令和running/healthy状态与批前一致。两分支正常快进同步并原子推送，没有强推。本机GitHub连接重置，服务器独立bare仓库可校验bundle但无推送认证；最终经现有SSH透明转发GitHub TLS，由本机Git使用现有认证完成推送，TLS主机校验保留、凭据未复制到服务器，也未修改生产checkout。

**R5验收完成，下一阶段为R6：迁移演练、离线角色镜像、门户预检、生产切换/回滚均未执行；本批不迁移生产记忆。** 继续实施前须重新核对当前分支和服务器状态；用户未要求R6时不要自行切换生产。无关未跟踪图片继续保留。

## 20 R6 迁移与上线（2026-11-30，已完成）

用户明确要求继续完成R6；另明确允许两条已核验旧规则原话（地速默认m/s及高度默认米，含原条件）用于现有官方DeepSeek与阿里云Qwen真实后验。轨迹仍只允许scat20161015_20161021 / 100016的509点及对应PNG；不扩大到其他旧对话或航班。所有测试继续仅在服务器，本机仅编辑/同步/Git及查看证据。

### 20.1 候选与迁移准备

- 基于 `3b14ed4`，服务器候选 `.tmp/honcho-r6-20261130/candidate/`。生产初始仍为第2节旧版本，8角色healthy；旧21个图任务、49次专业模型调用（3个unknown）、106条旧对话行及13个已发布图均保留。另有旧共享代理24条unknown，保留其回执而非重发。
- `memory_migration.py` 和 `migrate_unified_memory.py` 提供只读报告及显式apply：先核验原话SHA、用户归属、父图与请求来源，仅导入当前世代有效且explicit的规则。旧聊天副本去重，原生隐藏推理/机器人陈述不作用户证据；旧记录按原始顺序和时间归档且禁止补学，不批量重放到Honcho。沿用用户HMAC、workspace和epoch，继承原revision；不创建另一张语义偏好表。
- 报告核验3个用户、97条可验证历史输入、2条有效规则，无待人工判定项。稳定source/operation ID及迁移日志支持中断恢复；已有精确Honcho结论复用真实回执，未知写入仅查询核实。单项撤回/整清后不重灌旧规则。
- 真实迁移演练在生产数据库副本及R2/R3隔离Honcho上执行；归纳worker、外部模型代理关闭，仅调用本机18141的BGE嵌入。2条真实结论确认，重复apply无重复；第二份新副本复用已有真实结论，97条历史未重放，旧任务和unknown保持原样。演练阶段没有写生产Honcho，随后实际迁移见20.2。
- `ReleaseMaintenanceMiddleware` 增加部署环境只读恢复模式：停止后台记忆投递及新写入口，保留历史/产物读取；阻止可能写远端的memory/context读取。它仅由服务端环境控制，不增加用户参数。回滚采用兼容读取和入口维护，保留新增事件/回执，禁止旧备份覆盖新活库。
- 8个应用角色及独立memory/author/trial共享代理均做断网候选镜像；固定renderer、原生源码及权限pin不变。三个原生角色通过实际pin及无轮次上限适配探针。Compose仅更换镜像、解除旧entrypoint覆盖，并补齐主Agent及专业worker必需的记忆配置/私有挂载；DNS、业务配置、凭据及权限隔离保持。
- 门户增加仅运维CLI可选的回环候选upstream，正式默认地址不变；拒绝外部主机、凭据、路径等重定向。预检18169门户连接18450真实候选API及迁移副本，未mock业务接口。桌面1280×900及手机390×844的URL/title、非空、无overlay、console、实际旧PNG、来源展开/反馈控件、历史读取、刷新0次POST及无横向溢出通过。有效本人请求200、另一实际身份404，专属记忆路由404，维护写入503。
- 最终服务器后台 **849 passed、1 skipped、3项既有失败**；三项与R5一致。专项29通过；前端完整check中186测试、静态检查和build通过。源码/接口/页面证据与镜像关联，全部私有配置留服务器0600/0700目录，Browser技能未列出，使用服务器Playwright回退。

### 20.2 生产迁移与受控切换

运行时代码提交 `6bd2e61`，部署配置修复提交 `900ade8`。九个镜像为6bd2e61断网构建并通过实际运行容器源码摘要核验；900ade8只修复运维Compose生成器及契约测试，运行镜像不变，宿主运维辅助源码另有deployment-tool-overlay.json记录。不要把随后文档提交冒充镜像构建提交。

- 在admissions、skill/model/visualization活动任务、专业及共享代理活动调用均为0的窗口，关闭identity门户，停止全部八角色、沙箱、共享代理、Honcho deriver及自动学习调度。Compose默认stop遗漏两个profile角色，显式停止后**重新生成并校验**冷备份；第一次快照保留为pre-seal-snapshot，不冒充最终冷备份。
- `var/deploy/visualization/honcho-r6-20261130/cold-backup/` 保存50份相关SQLite、图表产物及Honcho PostgreSQL dump，共198个校验文件。SQLite quick_check、产物SHA、pg_restore --list及备份manifest均通过。PG按实际容器1000用户执行pg_dump，未使用不适用的postgres OS用户。原生profile SessionDB未迁移，不把当前备份称为它的迁移前副本。
- 只读报告SHA `eff99b5a3f2ba9e04c2f76d654c5482df31aa15038c1c42e124005b11e2a3d16` 再核验后apply。97条原始输入归档但禁止补学；生产Honcho两条真实结论分别为高度 `mijI5S9KxQKsD8oIkxt0E`、地速 `DAQm6d7SEdRxI6WhdAqp9`，显式操作均acknowledged。旧表、旧21任务、49专业调用、13产物、106条对话及旧共享代理151条调用原记录完整保留，包含专业3条unknown和共享24条unknown，没有重发或改为成功。
- 启动八个新应用角色及新共享代理，再恢复Honcho归纳和生产门户。门户制品为 `20261130-honcho-r6-aca46e7bdac0`，前端文件集合SHA `aca46e7bdac0b7dff5abf6f1de82a74840c3d742f862e78de5423e581ff2d1a9`；实际index字节与制品相符。八角色healthy，共享代理18142返回usage_mode=observation_only；固定renderer、原生pin、DNS、凭据和原有权限保护保持。
- 首个真实后验主运行完整读取509点、选对两个默认单位，但actions的trusted_delegation初始化Honcho时缺失现有签名密钥只读挂载，导致入队拒绝。保留该可见失败，2项服务器部署契约测试通过后，仅补齐actions挂载并重建该容器；新会话新请求成功，不回退或覆盖新库。该挂载也进入Compose生成器，防止后续发布再次遗漏。

| 角色 | 已部署镜像SHA256前缀 |
| --- | --- |
| platform / actions | d75c07bd9150 / e90f8cb46e3d |
| hermes-main / visualization-worker | 8269d099f97f / 142d56420f2b |
| worker / hermes-worker | 3f00bc888794 / 16491c070398 |
| hermes-author / author-api | 29a04c618a05 / 9743825ac7bd |
| memory/author/trial共享代理 | a4b2e5791e64 |

### 20.3 生产真实后验

实际生产identity门户资产与API、真实主Agent、生产Honcho、现有官方DeepSeek、固定Docker及现有官方Qwen全链路运行。浏览器通过服务器令牌保护、仅允许本批新会话和指定消息的临时回环代理进入，生产front key只在代理服务端内存；**没有测试HTTPS密码登录**。HTTPS8444未认证及伪造身份头均401，现有认证配置没有改动。该边界不同于R5隔离候选，也不冒充完整登录链验收。

| 场景 | 真实结果 |
| --- | --- |
| 新会话省略两个单位 | thread `9f46f74a-2226-41c3-bd2f-c17c55fb96cb`，首图 `38cfb73593484da9aff10dc493e4eac6`，地速m/s、高度米，两面板509点 |
| 实际图卡反馈 | 对首图提交蓝橙配色和手机说明调整，回到同一主会话，目标引用完整。初修图 `548a746825304ac1b203bcb7407ca9c3`；逐图查看后继续修底部重叠及随后遗漏的手机轴单位，最终 `225cdba421824180ba4643afd1738967`，桌面/手机均可读，轴单位和蓝橙配色保留 |
| 再点击新建会话、省略单位 | thread `f8f075b0-3840-4084-bf02-b8ac30b3c605`，初图 `82256582843e4fd3b95a99496ca8552d` 仍为m/s、米；修复底部时间戳裁切后最终 `94e0215631fb468485e53f326e4ce757`，默认及全部数据不变 |
| 独立数据与单位核验 | 六个已发布版本均在服务器断网审计容器执行实际源码、读取ECharts结果。每份快照的509点与此前授权原始捕获逐点一致；每个面板509个有效观测，地速对原始kt×1852/3600最大误差0.000256667m/s，高度对ft×0.3048最大误差约1.82e-12m。最终两张图的四个PNG逐图查看并核对字节SHA |
| 召回与持久化频率 | 七个已接纳主轮（含首个入队失败）都实际读取Honcho，available=true，保留两条迁移回执；本批所有绘图及追加样式反馈后仍只有2次remember/acknowledged。普通事件经Honcho消息投递，不逐图新增显式长期规则；99条旧归档/操作事件cancelled，未重放。自然阈值归纳的真实证明沿用17.3，本批没有把显式迁移当成自然归纳 |
| 同版本、用量及生命周期 | 六份任务与发布manifest的共同上下文SHA一致，当前原话、Honcho来源及目标图保留；运行代码验证DS/Qwen均读取该冻结包。R6未另装原始出站抓包，实际出站逐包通信证明见R5。专业25次真实调用均成功并保存provider usage及model_matches=true，未伪造价格；父回复结束后子任务继续修订、审图及发布，无累计预算拒绝 |
| 页面、旧读取及权限 | 桌面1280×900、手机390×844最终四组生产页面检查通过：title/URL、非空、无overlay/console错误，真实PNG、来源和反馈入口、历史可读、无横向溢出、刷新0次写入。旧messages/图/PNG本人200，另一实际身份404；工具专属记忆路由404，旧revision提交409并要求刷新，没有独立创建任务 |

Qwen仍会漏检：初修图底部重叠、长时间裁切以及一次手机单位遗漏均曾获得pass，已通过真实追加反馈修到上述最终版本；旧回执保留，没有降低审核门槛或修改为人工pass。一个排版请求在前一主轮活动时明确409、没有run_id，等待空闲后以新请求重提；不是unknown自动重发。旧failed、unknown与本批已知失败/拒绝均保留。跨无关主题、临时覆盖、长历史、撤回/清空和故障矩阵见R2—R5，本批没有在生产重复清空用户记忆。

### 20.4 恢复边界与收尾

stage保存准确旧/新Compose、九镜像完整ID、门户/代理systemd unit、配置、源摘要、迁移报告/回执、冷备份，以及 `compose-readonly.json` / `RECOVERY.md`。只读恢复模式在真实迁移副本和实际候选门户通过：新事件与两条回执可读，写入503，memory/context禁用。**本批没有实际生产回滚或恢复旧数据库**；入队故障采用保留新库的前向修复。后续故障若旧版不兼容，停writer并启用新兼容reader维护，不恢复旧备份覆盖新增事件/回执，不伪造schema，不重新启用双writer。

收尾八角色healthy；生产Honcho API/deriver/DB运行，门户、沙箱、共享模型代理及原自动学习调度均active。临时预检平台、Mongo、候选门户、QA代理和本批重启的R2/R3 API已停止，18169/18179/18450/18455/18340/18342均关闭；隔离数据库及私有证据保留。没有下载密钥、数据库或隐藏推理，仅查看实际PNG证据。两个分支正常快进及原子推送，保留无关未跟踪图片。GitHub旧DNS地址间歇不可达，最终按三个HTTPS DNS解析器一致的当前地址连接，仍保留github.com TLS主机校验，没有改生产DNS或全局Git配置。

准备/测试证据位于服务器 `.tmp/honcho-r6-20261130/`：baseline.json、migration-report.json、rehearsal{,-v2}-result.json、images.json、image-source-manifest.json、native-pin-probes.json、preflight-api-result.json、browser-qa/preflight-ui-result.json、backend-final.log、migration-tests.log、actions-config-tests.log、frontend-check.log。生产证据为post-static.json、live-source-check.json、actions-config-fix.json、final-health-cleanup.json及production-qa下flow.json、numeric-verification.json、state-verification.json、visual-final.json、ui-final-repaired.json和screenshots/；发布stage的final-result.json及rollout-progress.json标记production_postvalidation_complete。

## 21 图卡更换数据范围与采样修复（2026-11-30，已上线）

用户要求调查最新两次绘图失败，并去除可能的100点限制。实际会话 `6bb0d679-bedc-49a5-b50f-15a74b4f8b61` 最近两轮为“绘制此轨迹的200-300点，其他要求不变”和“对整体轨迹509个点进行采样，每5个点进行一次采样，同样的绘制要求”。实际读取分别为序号200–299共100点，以及序号0、5至505共102点；两轮均未入队，没有专业模型调用，不是渲染或审图失败。

根因是两条请求都绑定图卡 `b074d3fda60441ce990f86f1f8079ff1`。桥接代码要求有图卡目标时只能revise，但revise固定旧快照；Agent换区间/采样后正确使用create和新回执，反被trusted_visualization_target_mismatch挡住，再被通用错误描述为引用/授权问题。生产已有509点完整图及箱线图成功，100只是get_scat_track_points单页上限，不是绘图总点数上限。

修复保留服务端图卡目标绑定：create在有目标时先核验旧图归属，再用新数据快照生成关联新版本，冻结共同上下文中的目标，保留旧图作为版本/样式来源；revise的错误目标拒绝及新回执权限、SHA、撤权、幂等继续有效。不新增用户scope或模型可选目标字段。工具说明明确换区间/采样使用create，未限定范围时分页读取完整轨迹，不能擅自只取前100点；单页技术边界保持。

服务器专项33通过，覆盖真实桥接调用下100/102/509/1500点、版本发布、重复请求、原图不变、跨用户/会话及错误目标。完整后台855通过、1跳过、3项原有失败；第一次完整运行缺少077 umask导致6个既有私钥夹具权限错误，纠正运行环境后消失，未放松私钥检查。八角色候选镜像断网构建并校验，固定renderer不变。原生角色镜像按实际职责校验源码，不为不执行应用层的原生Python额外安装pydantic-settings。

运行修复提交 `d81f98b1a501f40eb0799ee0c98ee72c532f64c3` 已上线。八角色镜像前缀：platform b7980fdfdea3、actions de4cbdb673ae、hermes-main 02c7cb1d0d94、visualization-worker ded968530a3b、worker 7dc27851ce19、hermes-worker ad0fd068bc06、hermes-author 1a16913bd859、author-api 99de766a5915。实际运行容器四个覆盖文件SHA与候选一致，新工具契约已生效，八角色healthy。仅替换镜像/相关宿主源码，Compose业务环境、凭据、DNS、固定renderer、门户制品及Honcho配置保持。

在无活动主轮/后台任务窗口暂停入口和八角色，保存8份SQLite冷备份（包括实际主Agent的shared/homes/main/state.db）、图表产物、旧镜像/Compose及宿主源码；完整性校验后切换，恢复门户及原自动学习调度。生产原35个图任务、98条专业调用、27产物、124条对话、4条记忆操作及2条旧偏好原记录全部保留，3条专业unknown不变，没有重新迁移记忆。原两条失败回复不改写为成功；本次没有自动重新提交用户旧请求。

真实DS/Docker/Qwen验收在生产状态副本中执行，使用获准的100016轨迹和合成任务上下文，清空外发包中的旧会话/生产记忆；桥接、来源授权、目标及版本真实运行，**没有调用真实主Agent或生产Honcho**，不冒充整条主对话重验。中间100点、每5点采样的102点、全509点均成功生成关联新版本。独立断网执行实际源码并采集ECharts结果，最终各视口有效点数分别100/102/509，序列和时间—地速配对逐项一致，地速最大误差0kt，JS时间表示最大误差0.875ms；1500点为确定性夹具回归，不是1500点真实业务外发。初始生成的实际DS/Qwen共同上下文逐包SHA一致，实际审图均带两个PNG的字节摘要。

图面复核发现初版时间轴被替换成序号、一个区间图grid.right被误当右边界坐标导致过窄。通过真实追加反馈修复时间轴及边距；一条隔离修订反复沿用错误边距建议，按已确认停滞原因取消，保留其1条发送后unknown，不重发。SSH中断后以持久日志/账本观察；取消夹具的父占位导致一次明确ThreadBusy、未发送新模型请求，关闭该已取消父占位后继续。审计器同时修正无时区SCAT时间按UTC解释，不能用宿主时区计算伪差异。模型仍可能漏检或错误表述采样边界，最终采样说明应准确为102点、序号0–505，不声称包含原末点508；不通过降低审图门槛或修改真实回执强行通过。

生产后验：当前会话messages/tasks、指定旧图和PNG、通用记忆本人200，另一身份读取404，专属记忆路由404；旧两轮原话及回复逐字保留。门户、沙箱、自动学习和共享模型代理均active。隔离渲染资源无active，所有已知失败、取消、unknown与副本保留。`var/deploy/visualization/target-data-repair-20261130/` 保存发布/冷备份、result.json及保留新状态的compose-readonly.json恢复配置；未实际回滚或恢复旧库。

服务器证据 `.tmp/latest-plot-repair-20261130/`：latest-turns.private.json、native-admission-arguments.private.json、failed-source-receipts.private.json（仅工具参数及可见原话，未读取隐藏推理）、targeted.log、backend-final.log、real-flow.json、outbound/、numeric-verification.json（初版数值）、numeric-final.json（最终真实时间配对）、layout-cancellation.json、post-validation.json及numeric-audit/。密钥、数据库、原生推理和生产记忆没有下载或提交，只有实际PNG用于图面复核。main/codex两个分支正常快进并原子同步，无关图片保留。
