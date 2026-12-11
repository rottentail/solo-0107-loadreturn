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
| `examples/arbor-drift-left.lrq`、`examples/arbor-drift-right.lrq` | 41–46 六周期谱；关键载荷 60 在 41、42、44、45 同方向超差，43 缺档，46 反向超差 |
| `examples/arbor-drift-filled.lrq` | 与漂移右谱相同，但把 43 的 60 档补成同方向实测 |
| `examples/arbor-fault.lrq` | 整谱长度与校验均完整，声明周期数超过实际周期数 |
| `examples/arbor-short.lrq` | 外封尾签截断 |

标准库运行入口可输出任意一个业务流程的成功和对照结果，使用隔离的临时目录。例如：

```sh
python3 -m loadreturn.walkthrough inspect
python3 -m loadreturn.walkthrough compare
python3 -m loadreturn.walkthrough stamp
python3 -m loadreturn.walkthrough retest
```

`retest` 依次观察：窗口 41–46、关键载荷 60、两列允许差 3、最短连续数 3 时只安排 43 号补档；把 43 号补成同方向实测再复核，形成跨过原缺档位置 41–45 的查台架工单；按工单号取回先前的补档工单，两侧原件与安排仍是登记时的原样。最后用 32 周期、三个关键载荷的谱验收：60 在 55–58 同向漂移、90 只在一侧漏档、120 两侧都漏，只有漏档的那组需要补测，任何工单都不重复取样也不越出窗口。网页「复测工单」一栏可对当前谱生成同样的工单，结果中列出断开位置与缺测点两侧可证实的区间。`python3 -m loadreturn.example_records` 在标准输出生成 128 周期、每周期 256 档的源表。`--cycles`、`--points` 和 `--jump` 可缩小样本或改用读数跃变较多的源表。源表可在网页制谱，或按规格调用 HTTP 接口。项目以实际业务流程完成基线核验，自动化测试暂缓。
