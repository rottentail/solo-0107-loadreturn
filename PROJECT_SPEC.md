# 载回谱 · Loadreturn

计量台架操作员使用中文网页接收离线载荷往返记录。Python 工作台为每个二进制谱件核对边界、校验和读数约束，支持复测对读、成品复读和本机原件留证。

## 领域规则

- 谱件描述一个台架及一个统一的停稳间隔。周期号严格递增，可以缺号。缺号代表没有观测。
- 每周期从零载起，按实际载荷从低到高记录。每个档位提供该载荷的加载读数与卸载读数，两列为有符号整数刻度。协议中的卸载列也按载荷从低到高记录。
- 一个周期的最大回差为各档位两列读数之差的绝对值的最大值。并列时显示较低载荷档。回零差保留方向，取零载卸载读数减去零载加载读数。限差判读在最大回差或回零差绝对值严格超出上限时标记对应原因，所有周期通过才判定整谱通过。
- 原件指纹为完整原件 SHA-256。读数指纹为相同记录用原样代（含尾签）编码后的 SHA-256。两个不同谱代可以持有相同读数指纹。
- 对读要求台架和停稳时间一致，两个原件都有所选周期。只对共同载荷档计算两个方向的右谱减左谱。选段需包含用户指定闭区间内的所有周期，保留原周期号和每档两列。
- 留证以原件指纹标识完整字节。合法但超差的谱件仍可留证。登记先完成全件解码，然后才发布可见原件。取回重新核验字节和名称。清单按原件指纹排序，展示前 64 个候选及可取回状态。

## 字节协议

全部多字节整数大端，字段连续排列。整件最大 320 KiB，1–256 个周期，单周期 2–256 档，整件至多 32768 档。

| 区段 | 字段 |
| --- | --- |
| 外封 | `LRQF` 4 字节 magic，1 字节代号（1 或 2），8 字节台架代号（1–8 位大写 ASCII 字母、数字、短横线，由字母开头，右补零），`u16` 停稳毫秒（1–60000），`u16` 周期数，`u32` 周期区域长度 |
| 周期头 | `u32` 正整数周期号，`u16` 档数，`u32` 周期内容长度 |
| 原样代周期 | 每档 `u16` 载荷，`i16` 加载，`i16` 卸载 |
| 短差代周期 | 第一档原样。后续每档先记 `u16` 载荷，再依次记录加载、卸载读数。各自相对本周期前一档的同列读数差在 −127 到 127 内时用一字节有符号差值。其余用单字节 `0x80` 后接 `i16` 原样读数。读数复原必须处于有符号 16 位范围，长表示只用于短差值无法表示的读数。 |
| 外封尾签 | `u32` CRC32，覆盖此前所有字节 |

字节数、声明的周期数与档数、各周期消耗和最后一个字节均须匹配。任一条件失败只返回拒收，不给出部分读数、下载或留证。报告在能确定位置时附原件内的零基字节偏移。CRC32 用于发现传输差错。留证目录以及原件来源由台架操作者管理。

## HTTP 入口

`POST /loadreturn/api/<操作>` 接收 UTF-8 JSON。`content`、`left`、`right` 用标准 Base64 携带 `.lrq` 原件。成功输出 JSON；制谱、截谱、换版和取回会附带完整的 Base64 `content`。无法解码时返回结构化 `error`。接口仅监听本机，正文限 2 MiB，接收活动连接限 8 个。

| 操作 | 请求字段 | 业务结果 |
| --- | --- | --- |
| `mint` | `source, version` | 从源表生成可复读的原件 |
| `inspect` | `content` | 返回原件与读数身份、台架、停稳时间及周期统计 |
| `read` | `content, ordinal` | 读取单一周期所有档位 |
| `compare` | `left, right, ordinal` | 对读两谱相同载荷的带方向差值 |
| `trim` | `content, first, last, version` | 截取闭区间内完整周期并复读 |
| `transcode` | `content, version` | 维持读数身份换版并复读 |
| `qualify` | `content, gap_limit, zero_limit` | 返回整谱结果和逐周期超差理由 |
| `stamp` | `content` | 登记原件，重复登记返回已有原件身份 |
| `recall` | `original_id` | 复读并取回精确原件 |
| `catalog` | 空对象 | 查询最前 64 个留证候选及可取回状态 |
| `issue_order` | `base, remeasure, ordinal` | 用基谱与复测谱出只替换指定周期的更改单，返回单据对象、`order_text` 与 `order_b64` |
| `apply_order` | `order, base`（或 `order_b64`/`order_text`），可选 `version` | 核对单据身份与替换记录后应用到基谱，复读并附带完整 Base64 成品 `content` |

`issue_order` 的 `base` 是日间基谱原件（如 `arbor-r2.lrq`；与 `arbor-r1.lrq` 读数指纹相同），`remeasure` 是含复测周期的谱（如 `arbor-repeat.lrq`），`ordinal` 是唯一被替换的周期号。`order_issue`/`order_apply`/`change_issue`/`change_apply`/`issue_change_order`/`apply_change_order` 以及带 `action=issue|apply` 的 `change_order`、`cycle_order` 为等价别名。新接口同样只监听本机、受 2 MiB 正文与连接额度约束。

`source` 的字段为 `fixture`、`interval_ms` 和 `cycles`。每个 `cycles` 元素含 `ordinal` 与 `rows`，每个 `rows` 元素依次为整数载荷、加载读数和卸载读数。`examples/arbor-main.json` 提供一份可直接制谱的源表。

## 周期更改单（.lrco）

周期复测后以更改单交接单个周期的完整新网格，避免重发整本谱。更改单是紧凑 UTF-8 JSON 文本（扩展名 `.lrco`），整件不得超过 16 KiB；出单与应用都经 `loadreturn.order`（CLI 为 `python3 -m loadreturn.order issue|apply|show`，`loadreturn.change`、`loadreturn.change_order` 为等价入口）。

单据字段（封签覆盖除 `seal` 外的全部字段，规范化编码为键排序、无空白的 JSON，封签为其 SHA-256 十六进制）：

| 字段 | 含义 |
| --- | --- |
| `kind` / `format` | 固定 `lrq-cycle-order` / `1` |
| `fixture`、`interval_ms` | 基谱台架代号与停稳毫秒，须与基谱一致 |
| `base_trace_id` | 单据所指基谱的**读数指纹**（完整原件无关的原样代含尾签 SHA-256）；字节不同、读数相同的 `arbor-r1.lrq` 与 `arbor-r2.lrq` 共用同一值 |
| `base_cycle_digests` | 基谱每个周期号到该周期原样代块 SHA-256 前 16 位的映射，用于身份不符时定位差异周期 |
| `replacements` | 替换记录数组，每项 `{ordinal, rows}`；`rows` 为完整周期的 `[载荷, 加载, 卸载]` 三列，遵守与谱件相同的零载、载荷严格上升和 i16 量程约束 |
| `seal` | 受保护字段规范化 JSON 的 SHA-256 |

裁决规则（任一失败即整单拒收，不写出成品）：单据 JSON 重复键、结构/版本/封签错误返回 `order_json`/`order_shape`/`order_kind`/`order_format`/`order_seal`；同一 `ordinal` 在 `replacements` 中出现两次返回 `order_duplicate`（「给了两份替换」）；替换记录违反领域约束返回对应 `rules` 代码；基谱原件自身解码失败按谱件协议拒收；基谱 `trace_id` 与 `base_trace_id` 不符返回 `base_identity`，消息附差异周期定位（如仅 33 号改一笔即指明「周期 33 读数与单据所指基谱不同」）；目标周期在基谱不存在返回 `order_target_missing`。

应用成功后按基谱周期顺序拼接：命中替换号的周期整体换成单据网格（31 号完整采用复测网格，包括新增/消失的载荷档），其余周期逐档保留基谱；成品默认沿用基谱谱代编码，也可经 `version` 指定，并必须重新解码复读后才交付。同一张单对匹配基谱（r1 或 r2）交付成品，对异义基谱只返回结构化拒收。验收入口 `python3 -m loadreturn.order_acceptance`（或 `python3 -m loadreturn.walkthrough order`）以 128×256 档生成谱只重测最后周期，核对出单→应用→复读 3 秒内、单据 ≤ 16 KiB 及全部拒收分支。

## 责任边界

HTTP 层接收有限请求并映射拒收。外封和游标核对数据边界。两代表示只负责将字节恢复为档位。记录模型、周期规则和读数身份把编解码与领域门限连起来。读数分析根据完整记录计算对读和限差。成品操作经编码和复读才交回，原件留证负责原字节的持久发布。浏览器提供可操作的输入，显示后端裁决与原始档位。

运行 `python3 -m compileall -q loadreturn` 检查 Python 源码。README 中的运行入口用真实 HTTP 请求走过每个工作流的成功及异常分支。正式测试套件暂缓。
