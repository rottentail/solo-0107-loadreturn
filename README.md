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

## 零点校正会签（跨换班 r007）

外检员要签一份跨换班的零点校正版。台架每次换表前后各记一份零载参考，参考可能晚于待校原件才送进留证。工位新增「零点会签」流程，接收待校谱和按实测顺序登记的参考清单：

- 参考是完整 `.lrq` 原件（Base64 内联），或已留证原件的指纹（64 位小写十六进制串、`{"original_id": ...}`）。参考首个零载档的加载、卸载读数就是加载零点、卸载零点。
- 清单顺序即实测登记顺序；同字节参考按原件 SHA-256 去重，重复登记只保留一个参考时段。
- 每条参考用 `position`（0–周期数，落在第 p 个周期之前的分界）或 `after_ordinal` / `before_ordinal`（按真实周期号挂接）定位；全部不填且参考数恰为周期数加一时，按清单顺序拉链夹合。
- 周期在合并时间轴上取紧邻的前、后参考：两份参考都存在、与待校谱同台架同停稳间隔，且加载零点差、卸载零点差分别不超过 `load_drift_limit`、`unload_drift_limit`（等于上限通过），周期才能会签。
- 校正只采用它前一份参考的对应零点：`校正加载 = 原加载 − 前参考加载零点`，卸载列同理，两列独立。校正值越出有符号 16 位原读数边界 `[-32768, 32767]` 时该周期暂缓，不钳位、不进入校正版。
- 会签交付只含会签周期、保留原周期号且可直接复读的 `.lrq` 谱件，以及一份凭据：逐周期前后参考指纹与零点、两列漂移与上限、原因码、校正零点和裁决摘要，带确定性 `decision_digest`。会签单持久化在 `<home>/signings/sheets/<CS-id>/`。
- 迟到参考到达后，用扩充后的清单再开一张新会签单；旧单的 `credential.json`、`sheet.json` 与旧成品字节永不改写，先前成品和凭据始终指向原决策。

`POST /loadreturn/api/countersign` 的请求字段为 `content`、`references`、`load_drift_limit`、`unload_drift_limit`、可选 `version`（默认 2）。另有 `countersign_verify`（入参 `credential` 或 `sheet_id`，重做参考资格判断并用留证原件重算整单）、`sheets`（台账）、`sheet`（按编号取单）。HTTP 层同时登记了 `sign`、`credential_verify` 别名。

完整业务剧本用真实 HTTP 与隔离临时目录走完任务叙述，共 57 项断言：31/32/33 首轮中 32 的加载零点漂移 7 超过上限 3、校正版只交 31 和 33；迟到一件位于 32 与原后参考之间的合法参考后开第二单、32 按新相邻参考通过且首张单决策与成品不变；128 周期待校谱安排 4 个参考分界（三个参考时段）并附加一个同字节参考的重复登记，逐周期逐档核对两列校正值与各自凭据；并行提交两份同名 `ARBOR7` 但清单不同的会签，各自按本清单出件；另含溢出上下界、边界等值、台架/停稳不一致、坏参考拒收等核对。

```sh
python3 -m loadreturn.r007            # 跑完整 r007 剧本并输出 JSON 核对报告
python3 -m loadreturn.walkthrough countersign
python3 -m unittest discover -s tests  # 规则单测 + 同一剧本
```

网页「零点会签」区可用按钮载入 `examples/r007-round1.json`、`r007-round2.json`、`r007-128.json`、`r007-parallel-a.json`、`r007-parallel-b.json` 五份可直接提交的请求剧本，提交后逐周期查看两列漂移裁决，下载校正谱件与凭据 JSON。
