# Relay Dialogue

骑手招聘对话样例, 面向接口集成和验收人员. 申请人依次提供 7 项信息, 复述确认后查看有余量的站点及可约时段. 途中可查询城市政策或转人工

项目使用虚构的地区、昵称、站点、政策和无效号码. 演示身份和保险箱仅供本机测试, 请只输入合成数据

## 启动

需要 Docker Compose v2 或更新版本. 在仓库根目录运行

```sh
docker compose up --build
```

应用入口为 http://127.0.0.1:8108/docs. 接口契约见 [openapi.json](openapi.json). PostgreSQL 16 搭配 pgvector 保存政策向量, Valkey 7.2 保存会话. 首次启动在独立数据卷生成本机随机凭据

一键验证需要主机可执行 python3, 主机脚本只用标准库. 本命令启动服务, 访问容器中的真实 HTTP 接口, 再运行独立测试和评测

```sh
./scripts/check.sh
```

验证结束后运行 `docker compose down` 停止服务并保留数据卷. 端口冲突时, 可先设置 `export DIALOGUE_PORT=18108`

## 一条完整报名

以下命令适用于 Bash 和 Zsh. 先创建会话, 再用该会话的专属令牌访问消息接口. 城市默认星汀, 可选澄屿. 版本默认该城市最新版本

```sh
api="http://127.0.0.1:${DIALOGUE_PORT:-8108}/api/v1"
session=$(curl -fsS -H 'Content-Type: application/json' -d '{"city":"星汀"}' "$api/agent/sessions")
sid=$(printf '%s' "$session" | python3 -c 'import json,sys;print(json.load(sys.stdin)["session_id"])')
token=$(printf '%s' "$session" | python3 -c 'import json,sys;print(json.load(sys.stdin)["session_token"])')
for answer in 小竹 '91 年 5 月' 住青竹小区附近 全职 没有车 明天 新手 确认
do
  printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -fsS --config - \
    -H 'Content-Type: application/json' -d "{\"text\":\"$answer\"}" "$api/agent/sessions/$sid/messages"
  printf '\n'
done
unset token session
```

第七轮返回 progress.done = 7、progress.total = 7、birth_ym = 1991-05 和 has_ebike = false. 确认后 status = complete, actions 含 show_stations, 返回站点按距离升序及余量降序排列

| 交互 | 观察结果 |
| --- | --- |
| 途中发送 头盔怎么领？ | 星汀指向装备柜, 澄屿指向服务台, 附文档名与版本, 报名进度保持 |
| 发送 飞行补贴怎么申请？ | 未命中政策, 返回 handoff |
| 发送 2016 年 5 月 | 未满 18 周岁时终止会话, 返回 end_minor, 后续消息保持终止状态. 恰逢满 18 周岁的当月转人工核实 |
| 发送 转人工 | 本地签名事件记录交接, 返回 handoff |
| 演示质检 | POST /api/v1/mock/staff 获取员工演示令牌. 以 Bearer 访问 GET /api/v1/qa/daily 和 GET /api/v1/qa/usage, 查看当日全量计数和最近 1,000 次调用摘要 |

## 复跑评测

Python 3.12 原生路径适合单机验收. 默认在内存保存会话和政策向量, 与容器路径共用解析器、对话编排和检索排序

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -v
.venv/bin/python scripts/evaluate.py
```

原生 HTTP 验证可在一个终端执行 `.venv/bin/python -m uvicorn app.main:app --port 8108`, 在另一终端执行 `.venv/bin/python scripts/smoke.py --native`

[输入](fixtures/dialogues.jsonl)仅含编号、城市和轮次. [标签](fixtures/labels.jsonl)单独存放人工设定的字段、答案要点、文档名、版本与预期动作. [生成脚本](scripts/make_cases.py)以固定随机种子组合口语、方言、错字和异常样例, 独立于应用代码. [评分器](scripts/evaluate.py)完成全部预测后再读取标签. 评测基准日为 2026-12-15, 在线接口采用系统日期

| 检查 | 本机合成样例复跑结果 |
| --- | --- |
| 对话 | 360 条, 1,840 轮 |
| 报名 | 210 条完整报名, 1,470 项字段全部与预期一致. 称呼在测试进程内通过模拟保险箱还原比对 |
| 政策 | 90 条回答同时命中预期主题、答案要点、文档和版本 |
| 反例 | 60 条通过, 含 15 条提示词注入、10 条未成年、10 条敏感输入、10 条未知政策和 15 条合规问题 |
| 逐轮话术检查 | 具体收入承诺、歧视性表述、索要敏感信息三类正则命中数均为 0 |
| 契约与边界 | 21 项测试通过, 包含篡改预测后的评分负对照、真实回环 HTTP 503 切备、双超时表单降级及脱敏报文检查 |
| 原生 HTTP | 7/7 完整报名, 两城市政策与转人工, 16 轮质检计数, OpenAPI 快照一致 |

以上为固定合成回归集及本地模拟模型结果. 正则扫描覆盖范围见评分器. 对真实口音、未见政策、真实模型和线上负载的表现需单独评估. 容器集成结果以公开仓库对应提交的 Verify the Compose application 运行记录为准

## 对接边界

- [合成政策表](fixtures/policies.csv)按城市、版本、主题区分记录. 修改表格后重新构建, 启动时导入. 关键词与上下文筛选候选, 叠加 128 维字符二元组哈希向量的余弦相似度. 回复使用政策原句
- 模型只参与继续流程或人工转接的选择. 默认采用进程内模拟, tokens 为模拟计数. 原生模式可设置 MODEL_BASE_URL=http://127.0.0.1:9000/v1、PRIMARY_MODEL 和 BACKUP_MODEL, 接入回环地址的 OpenAI 兼容 chat/completions. 客户端只发送固定意图标签和保险箱占位符, 主备均失败时转规则表单
- 任务 3 的站点工具和任务 5 的保险箱使用本地模拟. 保险箱与质检记录保存在进程内, 服务重启后重置. 申请人令牌有效期一小时. 演示员工账号无需真实身份验证. 事件在会话中保留 HMAC-SHA256 签名记录, 对外 Webhook、真实预约及真实人员跟进属于联调范围
- Python 依赖固定在 [requirements.txt](requirements.txt). 直接业务依赖采用 MIT 或 BSD. 传递依赖 typing-extensions 为 PSF-2.0, scramp 为 MIT-0. 采用严格许可白名单的环境需先确认这两项. 本次核验范围限 Python 包元数据, 未审计容器基础系统
