# 课件明暗切换复核台（Flask + Docker Compose）

课件剪好后，用来排查成片中“明暗切换太密”的地方。老师在网页上录入各片段的
**时长、初始明暗、切换毫秒**，对片段**排序**并设置**保留区间**（含起点、不含终点）；
页面实时拼出成片时间线，自动标出切换点；全片复核时找出“连续四次切换首末相隔
不足 1000 ms”的四连窗口，并逐个标明位置是**原片时刻**还是**拼接处**。

## 需求与实现对照

| 需求 | 实现 |
| --- | --- |
| Flask 复核页 | `server.py`（Flask 3）+ `templates/index.html` + `static/`（原生 JS，无外部 CDN 依赖） |
| 填片段时长、初始明暗、切换毫秒 | 每个片段卡片可编辑；切换毫秒支持逗号/中文逗号/分号/换行分隔，服务端严格校验 |
| 网页排序 | 卡片 ↑/↓ 按钮 + 拖拽手柄排序，`POST /api/reorder` 持久化 |
| 设置保留区间，含起点不含终点 | `keep_start_ms / keep_end_ms`，区间 `[a, b)`；卡片内有保留区间迷你条 |
| 保留段开头沿用原片该刻明暗 | `review_core.brightness_at(seg, keep_start)`：初始明暗按 `t <= 起点` 的切换次数翻转，恰在起点的切换计入开头状态 |
| 拼接两侧不同才计一次切换 | 仅当左保留段末态 ≠ 右保留段首态时，在拼接处生成 1 个 `splice` 切换点 |
| 连续四次切换首末 < 1000 ms，列出四次位置并标明原片时刻/拼接处 | `find_dense_windows` 滑动窗口（严格 `<`，恰好 1000 不预警；重叠窗口分别列出）；预警卡四行给出成片时刻、类型标签、原片片段内毫秒或拼接双方与细节 |
| 全片复核时仍可改剪口 | 所有输入随时可改；修改使版本 +1、通过标记失效，旧复核标记“已过期”，时间线立即按新剪法重算 |
| 点成片时刻查当前剪法随后一秒切换，不等全片结果 | 点击时间线/标记或输入毫秒 → `POST /api/query` 实时计算 `[t, t+1000)`；时间线还有查询窗口与命中高亮 |
| 只有当前剪法查完且无预警才标通过 | `POST /api/pass` 服务端闸门：复核版本必须等于当前版本且 `warning_count=0`，否则 409；任何修改自动清掉 `passed` |
| 复核页排帧指令 CSV（24/25/30 帧/秒） | 仅**已通过**剪法可排：`POST /api/schedule`（`scheduler.py` 贪心排帧）；总帧数向上取整、第 0 帧写初始明暗、切换只落 floor/ceil 帧、严格递增且 `0<帧<总帧数`、帧级仍禁首末不足一秒四连；原片时刻与拼接处全部保留；排不出指出卡住切换且不提供下载 |
| 排表失效闸门 | 改剪法/恢复示例（`version+1`）自动清空排表；换帧率未重排、排表不可行时 `GET /api/schedule.csv` 一律 409；下载前再跑一遍独立约束复核 |
| Docker Compose 启动 | `Dockerfile` + `docker-compose.yml`，状态卷 `./data:/app/data`，带 healthcheck |

## 用 Docker Compose 启动（推荐）

```bash
cd /workspace
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 宿主机端口可改：`WEB_PORT=8080 docker compose up --build`，然后访问 `http://localhost:8080`。
- 复核数据保存在宿主机 `./data/state.json`（卷挂载），容器重建不丢。
- 停止：`docker compose down`（加 `-v` 不影响宿主机 `./data` 目录）。

> 若 8000 端口被占用，用 `WEB_PORT` 换端口即可。

## 本地直接运行（无 Docker 时用于开发/自测）

```bash
python3 -m pip install -r requirements.txt
python3 server.py
# http://localhost:8000
```

可选环境变量：`HOST`（默认 `0.0.0.0`）、`PORT`（默认 `8000`）、`DATA_DIR`（默认
项目下 `./data`）。

## 自测

```bash
python3 -m unittest discover -s tests -v
```

覆盖：明暗状态边界、保留区间映射、起点切换吸收、拼接计数规则、1000 ms 严格阈值、
重叠窗口、随后一秒边界、示例数据的跨拼接密集四连，以及 Flask 接口的复核/通过
闸门/改剪口失效/排序/校验/持久化/重置；`tests/test_scheduler.py` 另覆盖帧换算与
总帧数向上取整、floor/ceil 候选帧、第 0 帧初始明暗、原片/拼接切换全保留、严格
递增与边界、帧级不足一秒四连、相邻切换争同一帧排不出并指出卡住切换、CSV 渲染，
以及排表/下载的通过闸门、帧率不符、改剪法与恢复示例失效、不可行不提供下载等接口。

## 时间与判定口径

1. 所有时刻为**整数毫秒**；片段的 `switches_ms` 是相对该片段原片起点的偏移。
2. 切换事件在 `t` 这一毫秒生效：原片偏移 `x` 的明暗 = 初始明暗按 `t <= x` 的切换数翻转。
3. 保留区间 `[keep_start_ms, keep_end_ms)`：含起点、不含终点。
4. 保留段开头明暗 = 原片在 `keep_start_ms` 该刻的明暗（含恰在该刻的切换）。
5. 计入成片的原片切换：`keep_start < t < keep_end`；`t == keep_start` 吸收为开头状态，
   `t == keep_end` 在区间外。
6. 成片切换序列 = 片内原片切换（按映射后的成片时刻）+ 拼接处差异切换；按时刻排序编号。
7. 预警：连续 4 次切换的 `末时刻 - 首时刻 < 1000`；阈值固定为题目口径，常量在
   `review_core.py` 顶部（`DENSE_COUNT / DENSE_SPAN_MS / QUERY_WINDOW_MS`）。
8. 点查窗口为 `[点击时刻, 点击时刻 + 1000)`，含点击时刻本身、不含右端点。
9. 帧指令排表（仅对已通过剪法）：
   - 帧率只支持 24 / 25 / 30 帧/秒；总帧数 = `ceil(成片毫秒 × 帧率 / 1000)`；
   - 第 0 帧写成片开头的初始明暗（保留段开头沿用原片该刻的明暗）；
   - 每个成片切换（原片时刻、拼接处一视同仁）只能落到其精确帧位的向下或向上
     取整帧（恰为整数时两值相同）；
   - 实际帧号严格递增，且都在第 0 帧之后、总帧数之前（`0 < 帧 < 总帧数`）；
   - 按实际帧时刻仍禁止“连续四次切换首末不足一秒”：等价于任意连续 4 个切换
     首末帧号差 `>= 帧率`（恰好一秒不违规，与毫秒阈值同口径）；
   - 贪心“取最小可行帧”：约束只对后续切换施加下界，故贪心无解即无任何合规排法；
     排不出时返回卡住切换的时刻、类型、原出处、允许帧、约束最早帧与中文原因，
     不提供 CSV 下载；
   - 排表后改剪法、恢复示例或换帧率，旧排表立即失效，须重新排表才能下载。
   CSV 列为 `frame,target,time_ms,source`（UTF-8 带 BOM，Excel 直接打开不乱码），
   `time_ms` 为该帧对应的实际时刻，`source` 标明第 0 帧初始明暗或切换的原出处。

内置示例剪法刻意包含一组 800 ms 跨度的四连（900 原片 → 1200 原片 → 1400 拼接 →
1700 原片），打开页面点「全片复核」即可看到预警效果；点时间线 800 ms 附近可点查
这四次切换。

## HTTP API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/` | 复核页 |
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/api/state` | 全部状态 + 实时 `timeline` + 复核状态/版本/常量 |
| `GET` | `/api/timeline` | 仅实时时间线 |
| `POST` | `/api/segments` | 新增片段（字段见下） |
| `PUT` | `/api/segments/<id>` | 部分更新片段（改时长/明暗/切换/剪口） |
| `DELETE` | `/api/segments/<id>` | 删除片段 |
| `POST` | `/api/reorder` | `{"order": [id,...]}` 全量排序 |
| `POST` | `/api/analyze` | 对当前剪法全片复核，写入 review 并返回预警 |
| `POST` | `/api/query` | `{"time_ms": 800}` 实时查随后一秒切换（也支持 `GET /api/query?time_ms=800`） |
| `POST` | `/api/pass` | 满足“当前版本已查完且零预警”才标记通过，否则 409 |
| `POST` | `/api/schedule` | `{"fps": 25}` 对**已通过**剪法排帧指令（仅 24/25/30）；未通过 409，帧率非法 400；不可行也返回 200 但 `feasible=false` 并带 `blocked` 诊断 |
| `GET` | `/api/schedule.csv?fps=25` | 下载帧指令 CSV（UTF-8 BOM）；无排表/剪法已改/帧率不符/不可行均 409，下载前再独立复核硬约束 |
| `POST` | `/api/reset` | 恢复内置示例（同时清空排表） |

片段字段：`name`（必填）、`duration_ms`（正整数）、`initial`（`bright`/`dark`）、
`switches_ms`（整数数组或逗号分隔字符串，每项满足 `0 < t < duration_ms`）、
`keep_start_ms`（`0 <= a < duration`）、`keep_end_ms`（`a < b <= duration`）。
校验失败返回 `400 {"error": "中文原因"}`。

## 目录结构

```
.
├── server.py            # Flask 路由与应用工厂（含排表/CSV 下载路由）
├── review_core.py       # 纯计算：状态/时间线/密集窗口/点查/校验
├── scheduler.py         # 纯计算：帧换算、贪心排帧、四连帧约束、卡住诊断、CSV 渲染与独立复核
├── store.py             # JSON 持久化、版本/通过/排表闸门、示例数据
├── templates/index.html # 复核页结构（含④帧指令排表面板）
├── static/app.js        # 前端渲染与交互（原生 JS）
├── static/styles.css    # 样式
├── tests/test_review_core.py
├── tests/test_scheduler.py
├── data/.gitkeep        # 运行时 state.json 落盘位置（Compose 卷挂载）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── README.md
└── REPORT.md            # 完工说明：做成了什么 / 实测结果 / 待补事项
```
