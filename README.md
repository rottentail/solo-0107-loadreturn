# 载回谱 · Loadreturn

载回谱用来查验台架的一次载荷往返交接。有了同一档位的加载和卸载读数，就能复核回差、回零差和复测差值。在浏览器里可直接查验真实二进制原件，并下载或留存经过复读的谱件。示例均为合成数据。

## 启动工位

需要 Python 3.11 或更新版本。Python 使用标准库，浏览器使用原生 HTML、CSS 与 JavaScript。进入项目目录运行：

```sh
python3 -m loadreturn.server
```

浏览器打开 `http://127.0.0.1:8617/loadreturn/`。`--port` 可指定另一个端口，`--home` 可选择独立的留证目录，默认路径为 `.loadreturn`。多个工作台可共用同一受信任的本机目录。请把目录放在支持文件硬链接和目录同步的本机文件系统中。

## 收谱作业（台架落地文件）

夜班不必再把每份谱拖进工位。工位启动后会在主目录下建立接收目录 `inbox/`（可用 `--inbox` 指向台架实际落地的目录），后台收谱作业自动处理台架落地的 `.lrq` 文件：

- **交付完成时点**：台架先把整份原件写到接收目录里的临时名（不以 `.lrq` 结尾，或以点开头），写完并 `fsync` 后再原子改名为最终的 `xxx.lrq`。改名即投递方可确认的交付时点。
- **半写不认领**：工位只处理可见 `.lrq` 且大小与修改时间连续稳定 0.2 秒的文件。文件只写了一半时不会被认领，也不会提前产生任何接收或拒收回执。
- **逐件回执**：每件交付在 `journal/` 落一份原子写入的 JSON 回执，含 `delivery_id`（交付标识，由落地文件名与完整字节确定）、`state`（`accepted`/`rejected`）、原件指纹与拒收原因。同名同字节重投沿用同一份回执与同一 `original_id`，标记 `registered=false`。
- **接收与拒收去向**：合法件经全件解码后原子入柜 `impressions/`，可在工位按指纹取回；坏件不进入留证，原件移到 `rejected/` 隔离，回执带拒收原因与字节偏移，工位清单中看不到它。
- **停机恢复**：收件途中停机再启动，工位重新扫描接收目录，已落地的好件继续入柜；早先入柜的原件仍可通过 `recall`/`catalog` 取回。同字节重投始终沿用同一原件身份。

`POST /loadreturn/api/deliveries`（空对象）返回全部交接回执 `receipts` 与接收目录中尚未完成认领的 `pending` 件。网页「收谱交接」卡片可刷新查看。运行 `python3 -m loadreturn.intake_check` 可在临时目录端到端核验半写保护、停机恢复、坏件隔离、同字节重投以及 24 份各 256 档好件加 3 份重投加 2 份坏件的 5 秒回执时效。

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
