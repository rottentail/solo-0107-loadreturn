# 载回谱 · Loadreturn

载回谱用来查验台架的一次载荷往返交接。有了同一档位的加载和卸载读数，就能复核回差、回零差和复测差值。在浏览器里可直接查验真实二进制原件，并下载或留存经过复读的谱件。示例均为合成数据。

## 启动工位

需要 Python 3.11 或更新版本。Python 使用标准库，浏览器使用原生 HTML、CSS 与 JavaScript。进入项目目录运行：

```sh
python3 -m loadreturn.server
```

浏览器打开 `http://127.0.0.1:8617/loadreturn/`。`--port` 可指定另一个端口，`--home` 可选择独立的留证目录，默认路径为 `.loadreturn`。多个工作台可共用同一受信任的本机目录。请把目录放在支持文件硬链接和目录同步的本机文件系统中。

初始谱件是 `ARBOR7` 台架的日间往返，含 31、32、33 三个周期。选一段周期可查看曲线和原始档位。用「换档复测」对读会看到共同档数减少。用回差上限 6 和回零差上限 2 判读，32 周期会超差。把回差上限改为 7 即可看到整谱通过。

## 样本与运行验证

| 样本 | 可观察结果 |
| --- | --- |
| `examples/arbor-r1.lrq`、`examples/arbor-r2.lrq` | 两份原件字节不同，读数指纹相同 |
| `examples/arbor-repeat.lrq` | 第 31 周期在两谱之间有同档，以及只在一份谱中的新旧档 |
| `examples/arbor-spaced.lrq` | 完整的合法原件，缺 32 号周期，截取 31 到 33 会被拒绝 |
| `examples/arbor-edge.lrq` | 含有符号 16 位端点和差值跨界表示 |
| `examples/arbor-fault.lrq` | 整谱长度与校验均完整，声明周期数超过实际周期数 |
| `examples/arbor-short.lrq` | 外封尾签截断 |

标准库运行入口可输出任意一个业务流程的成功和对照结果，使用隔离的临时目录。例如：

```sh
python3 -m loadreturn.walkthrough inspect
python3 -m loadreturn.walkthrough compare
python3 -m loadreturn.walkthrough stamp
```

`python3 -m loadreturn.example_records` 在标准输出生成 128 周期、每周期 256 档的源表。`--cycles`、`--points` 和 `--jump` 可缩小样本或改用读数跃变较多的源表。源表可在网页制谱，或按规格调用 HTTP 接口。项目以实际业务流程完成基线核验，自动化测试暂缓。

## 周期更改单（31 号复测交接）

31 号周期复测后，不必把整本新谱发给另一工位：用日间基谱（`examples/arbor-r2.lrq`，与 `arbor-r1.lrq` 字节不同但读数指纹同为 `862e49b3…b82c3`）和复测谱 `examples/arbor-repeat.lrq` 出一张只替换 31 号的周期更改单（`.lrco`，紧凑 UTF-8 JSON，含基谱读数指纹、各周期短摘要、完整替换网格和 SHA-256 封签，上限 16 KiB）。随库已附 `examples/arbor-cycle31-order.lrco`（424 字节）。

命令行出单（标准库，可在任意装了本项目的工位独立运行）：

```sh
python3 -m loadreturn.order issue \
  --base examples/arbor-r2.lrq \
  --remeasure examples/arbor-repeat.lrq \
  --ordinal 31 \
  --output cycle31-change.lrco
```

接收方把同一张单应用到读数相同的 `arbor-r1.lrq` 或 `arbor-r2.lrq`（也可用 `python3 -m loadreturn.change` / `loadreturn.change_order`，入口等价）：

```sh
python3 -m loadreturn.order apply \
  --order cycle31-change.lrco \
  --base examples/arbor-r1.lrq \
  --output arbor-r1-cycle31.lrq
python3 -m loadreturn.order apply \
  --order cycle31-change.lrco \
  --base examples/arbor-r2.lrq \
  --output arbor-r2-cycle31.lrq
```

成品 31 号完整采用复测网格（含新载荷档 20、不再保留旧档 30），32、33 号逐档保持基谱；r1 与 r2 出的成品读数指纹相同（`39279845…`，即 `arbor-repeat.lrq` 的读数身份），应用时默认沿用基谱谱代并经编码复读才写盘。

接收核对是整单原子的：单据封签或替换记录不合规、单内同一周期出现两份替换（`order_duplicate`）、来件基谱读数指纹与单据所指不符（`base_identity`，并定位到如「周期 33 读数不同」）都会拒绝整单、不写成品。网页「周期更改单」卡片提供出单下载、单据上传应用和随库单据下载；HTTP 对应 `POST /loadreturn/api/issue_order`（字段 `base`、`remeasure`、`ordinal`，返回 `order` 文档与 `order_b64`）和 `POST /loadreturn/api/apply_order`（字段 `order` 对象/文本或 `order_b64`、`base`、可选 `version`，成功附完整 Base64 成品 `content`）；`order_issue`、`order_apply`、`change_order`（带 `action`）等别名等价可用。

一键验收全部硬性条款（含 128×256 档只重测最后周期时出单→应用→复读 < 3 秒、单据 ≤ 16 KiB、匹配/异义基谱两请求对照和各类拒收）：

```sh
python3 -m loadreturn.order_acceptance   # 或 python3 -m loadreturn.walkthrough order
```

最近一次本机验收：35 项检查全部通过；128×256 大单 7445 字节，HTTP 全链路约 0.27 秒。
