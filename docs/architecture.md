# 架构与数据流

本文档说明项目的主要模块、数据流和 API 边界。


## 总览

```text
Lolalytics
  -> pre_fetch.py
  -> data/botlane_dataset.json
  -> bp_engine.py
  -> app.py API
  -> templates/index.html
```

项目运行时不实时请求 Lolalytics。线上和本地服务读取已经生成好的 `data/botlane_dataset.json`，因此推荐接口可以快速返回。


## 数据层

### `pre_fetch.py`

新版候选入口调用 `scripts/collect_kr_snapshot.py`，只接受独立的 `--output` 候选路径，不直接覆盖活动数据。

- 官方版本和双语身份资料明确版本；身份按数字 ID 核对。
- 从韩服 Emerald+ ranked 的 bottom/support 梯队冻结完整名单，逐位置保存 build 和配合原始响应。
- 核对请求范围、同页基础场次、胜率运算、原始内容哈希、结束名单及原有覆盖底线。关系至少 100 场。
- 时间趋势来自本轮 build 页，不读取旧趋势；无全服或旧版本兜底。
- 保存的真实响应可以显式回放，标为 `saved_real_source_replay`，不能冒充现场采集。

快照字段：`meta` 保存范围、版本、带时区的采集时间和更新比较记录；`champion_catalog` 内含配套身份资料；`hero_stats`、`tiers`、`synergy_by_lane`、`counter_by_lane` 按位置保存。新版 `synergy` / `counter` 固定为空，禁止回退无位置矩阵。旧格式仅保留回退读取能力。

### `update_data.py`

```text
独占更新锁并读取活动快照
  -> 独立路径完整采集与校验
  -> 名单消失的位置另查同口径详情和配合，并核对采集前后名单
  -> 比较同口径同版本每个英雄位置的基础场次
  -> 拒绝回落、无法核对的旧位置或旧版本
  -> 校验新头像且只新增，不覆盖已有 ID
  -> 新进程运行实际 API，核对全部候选/关系和 16 种选人状态
  -> 再核对活动文件未被其他程序修改
  -> 备份后原子替换整个快照（含身份资料）
```

失败不替换活动文件。经核实下架的位置在同版本内保留历史场次，重新上榜按该值比较；这份历史仅用于校验，不参与推荐。新增编号版本可重新累计，不从旧版补齐。`restore_backup` 也先校验和运行 API，再切换文件。恢复文件后必须重启/部署网页进程，不能把文件恢复当成服务已经恢复。

正式工作流使用已获用户批准的 `docs/release/update-data.production.yml` 配置，每日采集、校验通过后才提交数据与新增头像。隔离验收工作流只保留在测试分支，不能替代正式任务。

## 推荐引擎

### `bp_engine.py`

推荐引擎接收 BP 状态和推荐目标位置，输出排序后的候选英雄列表。

输入的 BP 状态：

```python
{
    "ally_ad": None,
    "ally_sup": None,
    "enemy_ad": None,
    "enemy_sup": None,
}
```

主要职责：

- 标准化英雄 ID 和 BP 状态。
- 推导当前 BP 场景：S1 到 S8。
- 过滤已选择英雄和 `tier="?"` 的英雄。
- 计算基础表现、配合分、对位分。
- 根据当前场景动态调整权重。
- 输出推荐依据、缺失数据提示、可信度和解释文案。

更多评分细节见 [评分模型](scoring-model.md)。


## API 层

### `app.py`

Flask 服务负责：

- 加载离线数据快照。
- 加载中文名、别名、头像和搜索 token。
- 暴露 JSON API。
- 渲染 `templates/index.html`。

主要接口：

```text
GET  /
GET  /api/health
GET  /api/champions
POST /api/recommend
GET  /api/synergy/<champion>
GET  /api/counter/<champion>
GET  /api/matchup/<champion>
GET  /api/tier/<bottom|support|adc>
```

### `POST /api/recommend`

请求示例：

```json
{
  "role": "support",
  "top_n": 10,
  "bp_state": {
    "ally_ad": "lucian",
    "ally_sup": null,
    "enemy_ad": "jinx",
    "enemy_sup": "leona"
  }
}
```

返回内容包含：

- `state` / `state_info`：当前 BP 场景。
- `weights`：基础、配合、对位的实际权重。
- `results`：推荐列表。
- `precise_results`：更偏精选展示的推荐列表。
- `bp_display`：前端可直接展示的 BP 槽位信息。
- `summary`：可信度统计。


## 前端层

### `templates/index.html`

页面通过浏览器直接调用 Flask API：

- `/api/champions` 初始化英雄池、头像、中文名和搜索数据。
- `/api/recommend` 获取 BP 推荐。
- `/api/synergy/<champion>` 获取协同查询。
- `/api/counter/<champion>` 获取克制查询。
- `/api/tier/<lane>` 获取梯队榜。

页面必须通过 Flask 服务访问，不能直接打开 HTML 文件，否则 API 请求无法工作。


## 静态资源

头像资源位于：

```text
static/avatars/
```

新版身份在快照的 `champion_catalog` 中。旧快照回退所需的中文名和 ID 映射位于：

```text
scraper/chinese_getchampion/英雄名字.txt
scraper/chinese_getchampion/hero_id_mapping.py
```

玩家常用别名位于：

```text
champion_aliases.py
```
