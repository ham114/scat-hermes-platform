# SCAT Hermes Platform

**用自然语言查询飞行数据，让智能体编写绘图代码、分析轨迹并运行模型实验。**

[智能体绘图](#智能体绘图) · [更多能力](#更多能力) · [快速开始](#快速开始) · [系统架构](#系统架构) · [底层设计](#底层设计与工程取舍) · [配置文档](docs/CONFIGURATION.md) · [部署指南](docs/DEPLOYMENT.md)

SCAT Hermes Platform 是一个可自部署的航空数据分析工作台。描述想看的航班、指标和图表，智能体负责查询数据、组织分析，并把结果带回同一个会话。你可以从一段航迹看到高度和速度的变化，也可以继续比较分布、检查数据质量，或提交后台预测任务。

平台接入两类数据：**SCAT** 的航班元数据、实飞轨迹和可用的 CFPL 计划航路，以及 **UAV** 的 GPS、速度、姿态和惯性等机载传感器通道。查询结果保留数据来源、样本窗口和单位，方便回查和复用。

## 智能体绘图

从一句分析需求到一张图：智能体读取查询结果，编写绘图代码，在隔离环境中渲染，再交由独立的视觉审核环节检查。航迹、时序、分布和多面板联图都可以围绕问题组织布局；需要调整时，也可以继续用自然语言修改配色、单位或图表形式。生成结果可下载为 PNG。

下面八张图来自实际航班窗口，展示同一套绘图能力如何回答不同问题。示例均使用批次 `scat20161015_20161021`，可以先在会话里指定这个批次，再接着这样提问。点序号从 0 开始；提示词按日常对话方式改写，保留对应截图的数据范围。

### 一段航迹，连同高度变化一起看

> 帮我把航班 101396 最后 100 个点画出来，航迹按高度渐变着色，再在旁边放一张高度随时间变化的图。平面上的距离比例保持一致，标一下起点和终点，整体用白底，清楚一点。

<img src="docs/assets/agent-flight-altitude.png" width="1000" alt="智能体生成的高度渐变航迹与高度时间剖面，航班101396末段100点" />

### 转弯时，速度和方向怎么变

> 看看航班 100810 最后 100 个点是怎么转弯的。上面画航迹，用颜色表示时间先后；下面把地速和航迹方向分别画出来，时间对齐，我想对照着看它转弯时的变化。

<img src="docs/assets/agent-turn-and-motion.png" width="1000" alt="航班100810的时间渐变航迹，以及对齐的地速和航迹方向曲线" />

### 把爬升过程拆成三条曲线

> 帮我看看航班 101174 前 100 个点的爬升过程。高度、垂直速度和地速分三行画，共用时间轴，高度用米、速度用米每秒，颜色区分开，方便上下对照。

<img src="docs/assets/agent-climb-profile.png" width="1000" alt="航班101174前100点的高度、垂直速度与地速三联时序图" />

<details>
<summary><strong>展开更多图表：分布、箱线、相关性、方向玫瑰与状态占比</strong></summary>

### 速度分布和累计比例一起看

> 航班 100064 前 100 个点的地速分布是什么样？帮我画个分成 10 档的直方图，再配一张累计分布图，把 P05、P50、P95 标出来，我想看看速度主要集中在哪一段。

<img src="docs/assets/agent-speed-distribution.png" width="1000" alt="航班100064的地速频数直方图与标注P05、P50、P95的经验累计分布曲线" />

### 用箱线图比较窗口前、中、后

> 把航班 100016 最后 100 个点按经过时间分成前、中、后三段，用箱线图比较一下每段的地速和垂直速度。两个指标分开画，每组有多少点也标一下，箱线外的点保留着。

<img src="docs/assets/agent-motion-boxplot.png" width="1000" alt="按经过时间三等分的地速与垂直速度箱线图，使用航班100016末段100点" />

### 看多个通道之间的同期相关性

> 帮我把航班 100701 前 100 个点的高度、东向速度、北向速度和垂直速度做成相关性热力图。每格写上相关系数和样本数，用冷暖色区分正负相关，看看哪些量变化比较同步。

<img src="docs/assets/agent-correlation-heatmap.png" width="1000" alt="高度、东向速度、北向速度和垂直速度的四通道Pearson相关性热力图" />

### 用玫瑰图看方向与速度分布

> 看看航班 101323 这段轨迹都朝哪些方向飞：从序号 954 开始，每 2 个点取 1 个，一共取 100 个点。做一张方向玫瑰图，每 30 度一格，再按低、中、高三个地速区间分颜色堆叠，让我能一起看到方向和速度的分布。

<img src="docs/assets/agent-direction-rose.png" width="1000" alt="航班101323的十二方向扇区玫瑰图，按三个地速区间堆叠，半径表示采样点数" />

### 比较上升、近零和下降样本的占比

> 从航班 101203 的序号 32 开始连续取 100 个点，按时间分成前、中、后三段，画一张百分比堆叠柱状图。垂直速度大于 0.5 米每秒算上升，小于 −0.5 算下降，其余算近零。每段把三类样本的数量和占比标出来，我想看看运动状态怎么变。

<img src="docs/assets/agent-vertical-state-share.png" width="1000" alt="航班101203窗口前中后三段的上升、近零和下降样本百分比堆叠柱状图" />

</details>

这些图描述的是所选观测窗口。时间分组用于比较窗口内的变化，方向和状态占比按采样点数量计算；相关性用于描述同期关系。图中的样本范围、抽样方式和指标单位随结果保留。

## 更多能力

| 场景               | 可以完成的工作                                                                           |
| ------------------ | ---------------------------------------------------------------------------------------- |
| 航班查询与轨迹回放 | 按批次、航班、机型和机场查找数据，检查轨迹覆盖范围，在二维地图和 Cesium 三维视图中回放。 |
| UAV 多通道分析     | 对同一架次的原始样本窗口比较 GPS、速度、姿态等通道的时序、同期相关性与分组分布。         |
| 数据质量检查       | 检查缺测、采样间隔与疑似跳变，保留对应窗口和源点序号，回查问题位置。                     |
| CFPL 航路误差评估  | 查看已有计划与实飞匹配结果，按时域、阶段或机型汇总误差，并定位误差较大的航班。           |
| 后台模型实验       | 使用匀速、Kalman 基线或已登记的 GBAR GPU 模型，执行未来预测、历史回测与同样本模型对比。  |
| 航空知识与结果复用 | 检索航空术语和规则的原文引用，从历史会话回读结果，导出数据或图片。                       |
| 记忆管理           | 查看当前记忆摘要，用自然语言更正分析与展示偏好，按需暂停记忆。                           |

### 二维地图与三维轨迹交互

轨迹可以直接在地图上打开，使用时间轴播放、暂停和调整倍速；切换到三维后，可以跟随飞机查看航迹与当前高度。

> 帮我把航班 100200 的轨迹放到地图上，我想沿着时间轴回放一下，看看它飞过哪些地方。

<img src="docs/assets/trajectory-playback.jpg" width="800" alt="航班100200在卫星底图上的二维轨迹交互，包含时间轴、倍速与当前高度" />

> 再切到三维视角，跟着飞机看一下这段轨迹。

<img src="docs/assets/trajectory-3d-follow.jpg" width="800" alt="航班100200的Cesium三维跟随视图，显示回放时间轴、视角选择与当前高度" />

### 误差汇总与最差案例

已有的 CFPL 计划与实飞误差可以按时域汇总，比较水平、垂直误差的 MAE、中位数和 P95，同时核对样本量与覆盖航班数。最差案例列表支持按误差指标筛选，并可导出 CSV。

> 帮我汇总一下这个批次已有的 CFPL 误差，按不同时域比较，再把水平误差最大的 10 条列出来，我想看看问题主要出在哪些航班。

<img src="docs/assets/cfpl-error-summary.png" width="1000" alt="CFPL误差管理页面，展示六档时域的指标汇总、样本量、覆盖航班数和水平误差最差案例" />

### 可查看、可更正的记忆

常用的分析和展示偏好可以在后续会话中复用。记忆页面提供摘要查看与刷新、自然语言更正和暂停入口，便于核对和调整智能体记住的内容。

> 这张图改成折线图吧。以后没有特别说明的话，随时间变化的趋势图都用折线图。

<img src="docs/assets/memory-management.png" width="1000" alt="记忆管理页面，包含记忆状态、摘要查看与刷新、更正输入和暂停记忆入口" />

### 在后台运行轨迹预测

> 用当前航班最后 200 个观测点，预测接下来 10、30、60 秒的轨迹。

预测任务会先给出数据窗口、模型版本和运行范围，确认后进入后台队列；完成后可以从原会话打开结果。历史回测使用可配对真值计算误差，并保留样本覆盖与排除原因。

## 快速开始

### 先运行本地数据浏览

准备 Python 3.12–3.14 Conda 环境、Node.js 24、npm 11，以及已导入 SCAT 航班数据的 MongoDB。根据 [`.env.example`](.env.example) 创建项目根目录的 `.env`，填写 `FLIGHT_MONGO_URI` 和 `FLIGHT_MONGO_DB`。

在已激活的 Conda 环境中，从仓库根目录安装依赖并启动数据 API：

```bash
python -m pip install -e .
python -m uvicorn service.scat_only:app --app-dir src --host 127.0.0.1 --port 8080
```

在另一个终端启动前端：

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
```

打开 Vite 输出的地址，进入「数据浏览」。前端默认将 `/api` 转发到 `127.0.0.1:8080`。运行依赖见 [`pyproject.toml`](pyproject.toml)，连接参数见[配置文档](docs/CONFIGURATION.md)。

### 启用完整智能体工作台

对话、智能体代码绘图和后台任务还需要原生 Hermes、模型连接及平台状态目录。按[运行时文档](services/hermes/README.md)准备 `scat-main`、`scat-worker` 和 `scat-author`，启动完整平台 API `service.hermes_app:app`，并将前端的 `SCAT_DEV_PROXY_TARGET` 指向该服务。

代码绘图需要独立的代码生成、视觉审核模型配置，以及绘图 worker 和隔离渲染服务。配置入口见[自主绘图配置](docs/CONFIGURATION.md#自主绘图与视觉审核配置准备)，团队部署与认证网关见[部署指南](docs/DEPLOYMENT.md)。

## 系统架构

```mermaid
flowchart LR
    UI[Vue 工作台] --> API[FastAPI 平台]
    API --> Main[Main Agent]
    Main --> Skills[版本化技能]
    Main --> MCP[SCAT 与 UAV 查询工具]
    Main --> RAG[知识检索与原文核验]
    MCP --> Data[(MongoDB)]
    MCP --> Results[结果引用与分析结果]
    Main --> Plot[智能体代码绘图]
    Results --> Plot
    Plot --> Sandbox[隔离渲染]
    Sandbox --> Review[独立视觉审核]
    Review --> Charts[图表制品]
    Charts --> UI
    Main --> Plan[模型实验方案]
    Plan --> Confirm[用户确认]
    Confirm --> Queue[(持久任务队列)]
    Queue --> Worker[Worker Agent]
    Worker --> Compute[CPU 基线或 GBAR GPU]
    Compute --> Results
    Results --> UI
```

Main Agent 根据问题加载技能、查询数据并组织分析；绘图任务由独立 worker 生成代码和调度渲染审核。模型实验依据确认后的数据范围与运行参数执行。Author 负责技能草稿与隔离试跑，发布由管理端审核，支持版本回滚。

业务结果通过 `AnalysisResult` 和受控结果引用传递，保留来源与观测范围。任务使用持久队列和租约跟踪执行状态；管理员可按配置接入自托管 Langfuse，用户登录后访问 `/diagnostics` 查看自己的工具步骤、失败位置与任务回执。[调用链配置](docs/CONFIGURATION.md#langfuse-调用链排查)

**技术栈** · Python · FastAPI · Hermes Agent · MCP · MongoDB · SQLite · Vue 3 · TypeScript · ECharts · Cesium · Docker · NVIDIA GPU

## 底层设计与工程取舍

平台围绕可核验的数据、持久化的任务状态和明确的执行权限组织智能体能力。自然语言需求、工具回执、生成代码和最终产物分别保存来源与版本，使一次分析能够沿着实际执行记录回查。

### 智能体分工与确定性业务执行

Main Agent 负责理解问题、选择技能、组织工具调用和解释结果；独立 worker 承接绘图或模型实验，Author 管理技能草稿与试跑。航班查询、数据窗口校验、模型登记及实验执行由业务服务完成，模型通过结构化契约调用这些能力。工具可调用范围受技能版本和能力授权约束，技能发布与运行中任务使用的版本分别管理。

这种分层让自然语言交互可以演进，同时保留查询条件、模型版本与实际计算结果的业务定义。CPU 基线与已登记的 GPU 模型通过运行时接入，分析结果使用 `AnalysisResult` 统一表达来源、观测范围及展示内容。[技能与运行时](src/hermes_runtime/) · [模型执行接口](src/scat_model_runtime/)

### 完整数据快照与模型输入投影分开保存

工具结果按用户会话、运行和调用关联，读取时校验归属及载荷 SHA-256；绘图请求引用已登记的结果或分析产物，再冻结为可校验的数据快照。后续修改同时记录父图及版本，能够定位到被修改的具体产物。

大结果进入主模型前，可投影为经回执核验的紧凑统计、数据范围和完整结果引用；完整原始回执与绘图快照继续保留。这样可以减少长轨迹在多轮对话中的重复传输，同时让绘图执行和独立统计核验使用获准的完整数据窗口。模型看到的摘要与最终图表使用的数据各有明确来源。[结果存储](src/hermes_runtime/results.py) · [输入投影](src/hermes_runtime/readonly_projection.py) · [绘图快照](src/visualization_runtime/snapshots.py)

### 多个 Agent 共用可校验的会话上下文

SQLite 会话事件记录用户原话、助手回复、图卡反馈及任务回流。每轮请求在此基础上构建带版本和内容哈希的上下文快照，汇集当前要求、近期事件、目标产物及 Honcho 记忆召回；绘图生成与审核模型接收同一版本的共同语义上下文。补查历史后，共同上下文随之更新，减少主 Agent、绘图模型和审核模型对需求理解不一致的问题。

近期原文与长期记忆分层处理：当前用户原话完整保留，近期事件按投影目标组织，更早信息通过摘要、画像和按来源补查衔接。适配器在实际模型请求边界替换原生恢复的历史，保留当前轮合法工具调用协议，避免底层再次灌入全部旧消息。记忆暂停、更正与清空使用世代和修订号校验，阻止旧上下文继续生效；记忆的远端存储确认与后台归纳状态分别记录。[上下文构建](src/hermes_runtime/turn_context.py) · [实际请求适配](src/hermes_runtime/native_context.py) · [长期记忆协调](src/hermes_runtime/unified_memory.py)

### 生成代码、隔离执行与独立审核形成发布链路

绘图模型根据数据与需求编写 ECharts 代码，受信渲染服务使用固定 SHA-256 镜像执行。渲染容器关闭网络、采用只读根文件系统和非 root 用户，移除额外 capabilities，并施加 seccomp、CPU、内存、进程数和执行超时约束。绘图 worker 通过受信启动服务申请渲染，容器内不挂载 Docker socket。

发布前检查实际生成的桌面与手机 PNG，独立审核环节同时读取经哈希核验的候选源码及从数据快照计算的数值、时间范围摘要。审核发现问题后进入修订流程，代码、图片和审核回执均可关联回任务。自动检查能覆盖空白图、视口缺失和部分数据、单位及版式问题；视觉审核仍可能误判，复杂图表还需要结合原始数据与人工复核。[隔离渲染](src/visualization_runtime/sandbox.py) · [审核依据](src/visualization_runtime/review.py) · [制品发布](src/visualization_runtime/publication.py)

### 持久任务状态与结果未知时的核实机制

请求 ID 与载荷哈希共同支持幂等准入，重试保持原请求身份；预测实验先冻结数据范围和模型参数，用户确认方案哈希后进入持久队列。worker 通过租约认领任务，绘图任务再以执行世代校验写入权限，避免过期执行者覆盖新状态。主对话结束后，已提交的后台任务按各自生命周期继续执行。

外部模型请求和任务步骤保留调用标识、指纹、状态与回执。发送后超时但无法确定执行结果时，记录为 `unknown` 或 `needs_reconciliation`，由核实流程处理，避免盲目重发造成重复计算或外部调用。界面刷新通过原运行 ID、事件序号和服务端记录续接，服务重建后也以持久状态进行恢复或核实。[任务队列](src/application/task_store.py) · [绘图任务状态](src/visualization_runtime/store.py) · [调用回执账本](src/visualization_runtime/ledger.py)

### 用户归属、状态分层与可回滚发布

执行身份来自受信服务端；门户模式使用签名身份断言，业务请求再按用户、会话及运行校验访问范围，模型参数不能自行指定授权身份。MongoDB 保存航空业务数据，SQLite 分别承载会话、任务和结果状态，Honcho 管理长期记忆；浏览器缓存负责页面恢复，历史记录以服务端为准。会话删除与长期记忆清空分别确认，运行中请求及任务限制删除，批量删除在事务中检查并执行。[身份与归属](src/service/ownership.py) · [执行上下文](src/application/context.py) · [会话接口](docs/HERMES_CONVERSATION_HISTORY_API.md)

部署使用固定镜像和前端制品清单，结合候选预检、状态库备份、健康检查与程序回滚。回滚程序时保留发布后的新事件和任务回执，避免旧备份覆盖新活动。按配置启用的 Langfuse 调用链可与任务及产物记录交叉排查，区分模型生成、工具执行、渲染和发布阶段的问题。[部署与恢复](docs/DEPLOYMENT.md) · [诊断配置](docs/CONFIGURATION.md#langfuse-调用链排查)

## 开发与文档

| 目录                                                     | 内容                                       |
| -------------------------------------------------------- | ------------------------------------------ |
| [`src/service`](src/service)                             | 平台路由、会话与任务接口、身份及结果归属   |
| [`src/hermes_runtime`](src/hermes_runtime)               | 原生 Agent 适配、技能加载、知识检索和回执  |
| [`src/visualization_runtime`](src/visualization_runtime) | 绘图代码生成、渲染调度、视觉审核与制品发布 |
| [`src/workflow_runtime`](src/workflow_runtime)           | 观测窗口、模型试验、评估与报告             |
| [`skills`](skills)                                       | 业务技能正文与参考资料                     |
| [`frontend`](frontend)                                   | Vue 工作台、图表、二维与三维可视化         |
| [`tests`](tests)                                         | API、权限、任务生命周期与业务契约测试      |

```bash
python -m pytest
npm --prefix frontend run check
npm --prefix frontend run test:e2e
```

[会话 API](docs/api/hermes-conversations.openapi.json) · [记忆与 Agent 设置 API](docs/api/hermes-memory-settings.openapi.json) · [技能锁](services/hermes/skills.lock.json) · [工作流操作契约](services/hermes/workflow-operations.v1.json)

## 来源与许可

项目持续开发，基于 [Agent Service Toolkit](https://github.com/JoshuaC215/agent-service-toolkit) 的业务实现扩展。源码许可与第三方来源见 [LICENSE](LICENSE) 和 [NOTICE.md](NOTICE.md)。运行所需的数据、模型权重和知识库由部署者提供。
