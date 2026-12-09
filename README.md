# 仓冷 · 冷链配送特征兼容

按客户端版本提供冷链配送线路装车风险，明确主探头、备用和兜底来源。

滨东冷仓托管浦口方向保鲜货物出库。冷链探针采样由仓口上报，打包调度按旧客户端或当前特征契约获取装车风险。

监测探头校准单带版本，客户端契约规定时效、字段和单位。数据缺失、迟到、过期或单位不匹配时，实时特征选择备用或限定兜底。装车人签核前基于当前契约和可追踪读数再评估，遇到实测状态变化须重新生成建议。

## 快速启动

```sh
python3 -m app seed
python3 -m app demo
python3 -m unittest -q
docker compose up -d --build --wait
```

HTTP 网关默认监听本机 `19724` 端口，`GET /health` 可检查就绪。开发演示账号分别为 viewer、operator、admin，口令为对应角色加 `-demo`。正式启动前设置 `SERVICE_SECRET` 及三个角色的独立密码。

`POST /session` 提交角色和口令，返回短期签名令牌。调用 `POST /commands/<name>` 时发送 JSON 请求和 Bearer 令牌。CLI 使用 `python3 -m app call <name> --body '{}' --role <role>` 调同一业务指令。随时可用 `python3 -m app commands --role operator` 查看操作列表。

## 业务指令

| 指令 | 最低角色 |
| --- | --- |
| `enroll-cold-lane` | admin |
| `install-probe` | operator |
| `approve-calibration` | admin |
| `retire-probe` | admin |
| `route-profile` | viewer |
| `probe-certifications` | operator |
| `receive-probe-packet` | operator |
| `quarantined-packets` | operator |
| `probe-timeline` | operator |
| `draft-feature-contract` | operator |
| `set-contract-field` | operator |
| `publish-contract` | admin |
| `client-contract` | viewer |
| `read-online-features` | viewer |
| `compare-projections` | viewer |
| `feature-fallback-summary` | viewer |
| `create-loading-advice` | operator |
| `loading-advice` | operator |
| `confirm-loading` | admin |
| `loading-register` | operator |
| `explain-loading` | operator |
| `gate-open-shift` | operator |
| `gate-enqueue-vehicle` | operator |
| `gate-add-reading` | operator |
| `gate-inbox` / `gate-review-inbox` | operator |
| `gate-recommend` / `next-claimable-vehicle` | operator |
| `gate-claim` / `gate-claim-next` | operator |
| `gate-confirm` | admin |
| `gate-detail` / `gate-register` / `gate-explain` | operator |
| `gate-recheck` / `gate-stop` | operator |

仓口复核队列以车辆原单为单位登记待办，温度先归一到摄氏度（39.92°F 与 4.4°C 等价），
只改温标或显示单位不改变合温结论与签核结果。队列按“赶今天末班 → 高价货 → 截止时间 →
货值 → 显式优先级 → 单号”确定性排序；可领车号热查询只读 `gate_task` 快照索引，
百次查询绝大多数在 10 毫秒内返回。班次额度（默认一车）由单行条件更新原子占用，
并发重试不重复占额；签前再评估当前读数，迟到超温记录会停装原车并释放额度，
下一辆合温车即可领取。签核人写入原单，可经 `gate-detail` 与 `loading-advice` 追溯。

具体字段以及故障恢复参见 [业务操作](docs/coldlane.md)。

## 目录结构

```text
app.py               HTTP 服务和命令行入口
domain/              业务模型、规则和版本状态
  schema.sql         初始业务表
  migrations/       按顺序安装的业务数据约束
  fleet.py  冷藏线路与传感设备
  telemetry.py  时点观测和数据隔离
  contracts.py  特征版本兼容契约
  projection.py  在线特征与来源退化
  loadrisk.py  装车风险与复核记录
  gate.py      仓口复核装车建议、车辆队列与班次额度
  commands.py       HTTP 与 CLI 指令映射及角色
  seed.py           样例播种和终端业务演示
runtime/            标准库 HTTP、鉴权、SQLite 连接和后台服务
fixtures/           演示场景的业务输入
tests/              独立 SQLite 测试和领域断言
docs/               业务操作、角色、恢复、持久化和接口说明
Dockerfile          Python 3.11.2 镜像
docker-compose.yml  网关、API、后台任务、快照与审计
data/               本地运行时生成的 SQLite WAL 数据
```

## 运行条件

Python 3.11.2 标准库，SQLite WAL，Docker。运行命令前无需安装依赖。容器通过命名卷共同使用 SQLite 数据库，快照任务生成单独的可恢复副本。

项目采用 MIT 许可证。
