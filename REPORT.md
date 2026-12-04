# 完工说明：课件明暗切换复核台

> 任务：用 Flask 做复核页，录入各片段时长/初始明暗/切换毫秒，网页排序并设置
> 含起点不含终点的保留区间；保留段开头沿用原片该刻明暗；拼接两侧不同才计一次
> 切换；列出成片中连续四次切换首末不足 1000 ms 的四个位置并标明原片时刻或
> 拼接处；复核中可改剪口、可点成片时刻实时查随后一秒；只有当前剪法查完且
> 无预警才标通过；用 Docker Compose 启动。

## 一、做成了什么

一套可运行的 Flask 单页复核应用（中文界面，原生 JS，无外部 CDN/前端构建依赖），
全部需求点均已落地并自测：

**后端（Python 3 + Flask 3.1）**

- `review_core.py`：纯函数核心，无框架依赖。
  - 整数毫秒时间模型；`brightness_at()` 按 `t <= x` 的切换次数求原片任意时刻明暗；
  - `build_timeline()`：按排序后的片段把 `[keep_start, keep_end)` 拼成成片，
    产出每个保留块的成片区间、开头/末态明暗，以及全部切换点：
    - 原片切换仅取严格落在保留区间内部的事件 `a < t < b`，映射为成片时刻
      `cursor + (t - a)`；`t == a` 的切换吸收为保留段开头状态（“沿用原片该刻明暗”），
      `t == b` 落在区间外；
    - 拼接处只在左段末态 ≠ 右段首态时生成**恰好一个**切换点，带双方片段名、
      保留区间、首尾明暗与中文说明；
  - `find_dense_windows()`：对成片切换序列做长度 4 的滑动窗口，严格
    `span < 1000` 判定（恰好 1000 不预警），重叠窗口分别列出，每个窗口携带
    四个切换的完整位置对象（`kind=source/splice`、`kind_label=原片时刻/拼接处`、
    `position_label`、`location_detail`、明暗变化）；
  - `query_next_second()`：点查窗口 `[t, t+1000)`（含点击时刻、不含右端点）；
  - `validate_segment()`：时长/明暗/切换毫秒/保留区间的完整中文校验。
- `store.py`：JSON 文件持久化（原子替换写）、线程锁、版本号状态机。
  - 每次增删改/排序 `version += 1` 且 `passed=False`；旧复核结果保留并带
    `review.version`，前端据此显示“已过期”；
  - `run_review()` 写入当前版本的预警结果；`mark_passed()` 服务端闸门：
    复核版本必须等于当前版本且 `warning_count == 0`，否则抛 `ReviewGateError`
    （路由返回 409）。
  - 内置 4 片段示例剪法，其中刻意构造一组 800 ms 跨度的跨拼接四连：
    成片 900（原片「开场概念」@1100）→ 1200（@1400）→ 1400（拼接处
    「开场概念」→「公式推导」，末亮/首暗）→ 1700（「公式推导」@300）。
- `server.py`：页面路由与 REST API（`/api/state`、`/api/segments` CRUD、
  `/api/reorder`、`/api/analyze`、`/api/query`（POST+GET）、`/api/pass`、
  `/api/reset`、`/api/timeline`、`/api/health`），统一错误 JSON。

**前端（`templates/index.html` + `static/app.js` + `static/styles.css`）**

- 片段卡片：名称、时长、初始明暗（亮/暗）、切换毫秒文本（逗号分隔）、
  保留起点/终点；字段 `change` 即自动保存，失败回滚并报错；卡片内迷你条
  可视化保留区间与切换刻度；↑/↓ 按钮与 HTML5 拖拽手柄两种排序；删除有确认。
- 成片时间线：按比例渲染片段块、12 个切换菱形/圆点标记（蓝=原片时刻、
  橙圆=拼接处）、当前查询窗口绿色遮罩与游标、毫秒/秒轴；属于实时密集四连的
  标记加红圈；**点击时间线任意位置或点击标记**即点查，也可输入毫秒查询；
  结果行展示成片时刻、类型标签、位置说明、明暗变化。
- 全片复核区：状态行（未复核/复核中/有预警/无预警待标记/结果过期/已通过）、
  预警卡片（每组一张，含跨度、四次位置表，行左侧色条区分原片/拼接）、
  全部切换明细表（密集四连行红底）、片段保留区间与首尾明暗表。
- 顶栏徽标 + 「全片复核」「标记为通过」「恢复示例」；通过按钮仅在
  “当前版本复核新鲜且零预警”时可用，服务端另有同样闸门；Toast 反馈；
  响应式布局，窄屏单列。

**Docker Compose**

- `Dockerfile`（`python:3.12-slim`，先装依赖再拷代码，`EXPOSE 8000`，
  `CMD ["python","server.py"]`，含 `/app/data`）；
- `docker-compose.yml`：构建本目录、端口 `${WEB_PORT:-8000}:8000`、
  卷 `./data:/app/data` 持久化、环境变量、`restart: unless-stopped`、
  访问 `/api/health` 的 healthcheck；
- `.dockerignore`、`.gitignore`、`requirements.txt`（`Flask==3.1.1`）。

## 二、实测结果（均在本工作环境实际执行）

1. **自动化测试：16/16 通过**
   `python3 -m unittest discover -s tests -v` → `Ran 16 tests ... OK`。
   覆盖：切换在该毫秒生效的边界；保留开头沿用起点刻明暗（含起点恰有切换被吸收）；
   片内切换过滤与成片映射；拼接仅在两侧不同时计一次；起点切换吸收后参与拼接比较；
   1000 ms 严格阈值（1000 不预警、999 预警）；重叠四连分别列出；随后一秒
   左右边界；种子数据跨拼接四连的时间/类型/标注；输入校验；以及 Flask
   test_client 全流程（健康页、种子查询、复核→409 闸门、清空重建干净剪法→
   复核→通过→改剪口失效→再复核→再通过、排序、400 校验、落盘持久化、重置）。
2. **语法检查**：`node --check static/app.js` 通过；`python3 -m py_compile`
   三个后端模块通过。
3. **真实启动 Flask 并 curl 实测（:8000）**：
   - `GET /api/health` → `{"ok":true,...}`；`GET /` → 200（7250 B，含标题）；
     `/static/app.js`、`/static/styles.css` → 200。
   - `GET /api/state`：种子 4 片段、成片总长 25400 ms、12 次切换，时刻与
     手算逐一吻合（900/1200/1400/1700/3500/5900/8400/12400/16400/20300/
     22000/23600；两处同明暗拼接未计数，符合规则）。
   - `POST /api/analyze` → `warning_count=1`，窗口 span=800，四次时间
     `[900,1200,1400,1700]`、类型 `[source,source,splice,source]`。
   - 有预警时 `POST /api/pass` → **HTTP 409**，中文原因“仍有 1 组…不能标记通过”。
   - `POST /api/query {"time_ms":800}` → 区间 `[800,1800)` 命中 4 次，正是
     密集四连；`GET /api/query?time_ms=1500` → 命中 1 次（1700）。
   - 改剪口 `PUT /api/segments/seg-opener {"keep_end_ms":1300}` →
     `version=2、passed=false、review_fresh=false`；时间线立即重算
     （簇被拆散，首两个切换变为 900、1400，拼接点移到 1100 且因两侧同暗
     不再计数）；**不重新复核**直接点查 800 → 命中数 4→2，证明点查实时。
   - 对新剪法 `POST /api/analyze` → `warning_count=0`（10 次切换）；
     `POST /api/pass` → **HTTP 200，passed=true，status=passed**。
   - 非法区间 `[800,500)` 新增片段 → **HTTP 400** 且返回中文校验信息。
   - `POST /api/reset` → 回到 `version=1`、4 片段、review=None 的示例。
   - 用全新空目录 `DATA_DIR=/tmp/fresh-review-data PORT=8011 python3 server.py`
     首启 → 自动创建 `state.json` 并播种示例，健康检查与状态接口正常
     （等价验证容器首次启动与卷为空的情形）。
4. **前端 DOM 行为冒烟（jsdom 26 加载真实页面 + 真实运行中的后端）**：
   自编 `/tmp/jsdom-smoke/smoke.mjs`（24 项断言）→ **24/24 PASS**，
   包括：4 张片段卡/12 个时间线标记/12 行切换明细/4 行片段表初始渲染；
   点「全片复核」后出现 1 张预警卡、表内 4 个位置行、徽标“预警 1 组”、
   文案含“原片时刻/拼接处/800 ms”；有预警时通过按钮禁用；点首个标记与
   手动输入 800 点查均命中 4 次且区间文案正确；改名称自动保存后徽标变
   “结果过期”、服务端 v2 且 `review_fresh=false`、通过按钮禁用；
   下移排序持久化；恢复示例回到 v1；**全过程无未捕获脚本错误**。
   另有专项 `/tmp/jsdom-smoke/smoke-add.mjs`（10 项断言）**10/10 PASS**：
   非法添加（起点 800 ≥ 终点 500）时表单内联报错且不发请求、仍为 4 张卡；
   合法添加（亮初始、切换 500/1500、保留 [0,4000)）后渲染第 5 张卡、字段
   正确回填、服务端持久化（v2）、新片段开头为亮、两个原片切换映射到成片
   25900/26900 ms；重置恢复 v1 四片段；无未捕获错误。
5. **Docker 交付物静态校验**：`docker-compose.yml` 通过 YAML 解析，
   服务名、`build: .`、端口 `${WEB_PORT:-8000}:8000`、卷 `./data:/app/data`、
   healthcheck 命令均正确；`Dockerfile` 关键指令（基础镜像、requirements
   预安装、三份 Python 源码与 templates/static 拷贝、EXPOSE 8000、CMD）
   齐全；`requirements.txt` 固定的 `Flask==3.1.1` 已在本机用 pip 实际
   安装并成功运行同一套代码。

## 三、在装有 Docker 的机器上验收（题目指定启动方式）

```bash
cd /workspace
docker compose up --build        # 首次会拉 python:3.12-slim 并 pip 安装 Flask
# 浏览器打开 http://localhost:8000
```

建议验收动线：打开页面即见 4 个示例片段与 12 个切换标记 → 点右上
「全片复核」→ 出现 1 张红色预警卡（800 ms 四连，第 3 次为
「开场概念→公式推导」拼接处）→ 点时间线 800 ms 处或对应标记，右侧列出
随后一秒 4 次切换 → 在左栏把「开场概念」保留终点改小（如 1300）或调整
排序，时间线立即变化、徽标提示复核过期、此时「标记为通过」不可用 →
点「全片复核」直到 0 预警 → 「标记为通过」变绿可用，顶栏显示“已通过”；
再任意改一个字段，通过状态立即失效。`WEB_PORT=8080 docker compose up --build`
可换端口。

## 四、待补事项与已知限制

1. **本沙箱无法实跑 Docker Compose**：环境中没有 `docker`/`docker-compose`
   二进制、没有 `/var/run/docker.sock`、当前用户无 sudo/root，且
   `unshare -U` 被拒（无 rootless 命名空间）。因此 Compose 启动这一步
   只做了 YAML/指令校验，并用“同版本 Flask 直接运行 + 全新 DATA_DIR 首启”
   做了等价验证；请在有 Docker 的环境按上节命令做一次真实 `docker compose
   up --build` 验收（构建需能访问 PyPI；若内网有镜像源可在 Dockerfile 的
   pip 命令加 `-i`）。
2. 服务使用 Flask 内置开发服务器、数据为单机单文件 JSON（`data/state.json`），
   面向老师单人复核场景；未做登录鉴权与多用户并发。若要长期/多人使用，
   建议换成 gunicorn（可加进 requirements 与 CMD）并对 `data/` 卷做备份。
3. 录入模型为“片段内整数毫秒偏移”。若老师手头素材是帧时间码
   （如 `00:01:23:12`）或各片段在原片上有全局起点，需要再加时间码/帧率
   换算与原片绝对时间字段；当前“原片时刻”标注到“片段名 + 片段内毫秒”，
   拼接处标注到“成片毫秒 + 双方剪口区间”。
4. 边界口径已在页面页脚与 README 显式写明（事件在该毫秒生效、区间半开、
   `<1000` 严格、点查 `[t,t+1000)`）。若后续需要按帧或“相隔 ≤1000”的
   口径，阈值常量集中在 `review_core.py` 顶部，调整后测试同步改即可。
5. 前端用 jsdom 验证了行为与无报错，但没有真实浏览器截图/视觉回归；
   样式按主流桌面/窄屏做了响应式，建议验收时人工快速过一眼视觉效果。
6. 按惯例未自动创建 git commit；全部交付文件目前在 `/workspace` 工作区
   （`git status` 可见为未跟踪新文件，`data/state.json` 与 `__pycache__`
   已被 `.gitignore` 排除），需要提交时可再执行 `git add` 与提交。
