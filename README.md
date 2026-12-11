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

`python3 -m loadreturn.example_records` 在标准输出生成 128 周期、每周期 256 档的源表。`--cycles`、`--points` 和 `--jump` 可缩小样本或改用读数跃变较多的源表。源表可在网页制谱，或按规格调用 HTTP 接口。

## 发版签核

`python3 -m loadreturn.signoff` 用干净状态跑一遍完整签核：在临时目录起一个只监听本机的工位，经真实 HTTP 请求核对读数、拒收和留证三组结果，按项分别报告，任一项失败即以非零码退出。整个过程（含冷启动与输出）目标在 10 秒内完成。

```sh
python3 -m loadreturn.signoff              # 逐项报告
python3 -m loadreturn.signoff --json       # 机器可读结果
python3 -m loadreturn.signoff --repeat 2   # 连续两次干净签核并核对结论一致
```

固定预期不取自产品编解码器。两代合法原件的字节由协议直接手算（`loadreturn/signoff.py` 内保留独立编码器，每次运行复现），因此制谱与复读即使犯同一个错误也会被识破。覆盖内容包括：

- 四份小样源表，两代各一份，逐档读回一致：短差及其 −127/+127 边界与转长差、跨全 16 位范围的长差、有符号 16 位两端、以及 1/2/100/2³²−1 周期号、65535 载荷与 60000 ms 停稳等边界。
- 每份小样两代互相换版，成品字节与手算一致且读数指纹不变。
- 一份 128 周期 × 256 档（32768 档上限）原件的制谱、复读、限差与首/中/末周期逐档核对。
- 外封截断三例（头部、周期区、CRC 尾签）与外封完整但内层未完成两例（块长度超出、声明周期数多于实际）分别核对拒收；五例都不得经由 inspect、stamp、qualify、transcode 产出任何成品。
- 同一工位与同一留证目录登记一份好件，重复登记复用同一身份，清单里没有坏件，取回字节与原件逐字节一致；另把一份损坏存量写入目录，须在清单中标记不可取回且取回时拒收。

签核结束会删除临时留证目录，不会触碰 `.loadreturn`。
