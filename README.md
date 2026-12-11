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
| `examples/arbor-patrol.lrq` | 抽检续单当前谱：31 换档，32/33 与旧件同义，34/35/36 为未检新周期 |
| `examples/arbor-legacy.lrq` | 另一台仍用旧原件的工位，31 旧实检结果保持有效 |
| `examples/arbor-patrol-seed.json` | 两张重叠白班抽检单与三份续单申请，可直接填入抽检续单表单 |

标准库运行入口可输出任意一个业务流程的成功和对照结果，使用隔离的临时目录。例如：

```sh
python3 -m loadreturn.walkthrough inspect
python3 -m loadreturn.walkthrough compare
python3 -m loadreturn.walkthrough stamp
```

`python3 -m loadreturn.example_records` 在标准输出生成 128 周期、每周期 256 档的源表。`--cycles`、`--points` 和 `--jump` 可缩小样本或改用读数跃变较多的源表。源表可在网页制谱，或按规格调用 HTTP 接口。项目以实际业务流程完成基线核验，自动化测试暂缓。

## 抽检续单核验

夜班截谱抽检承接白班已签抽检单。在网页「周期截谱抽检续单」载入 `arbor-patrol.lrq`，填入 `arbor-patrol-seed.json` 中的抽检单与续单申请，名额设为 3：

- 31 周期因换档（载荷档与读数改变）判为改谱失效，排入改谱重检；
- 32 周期在 `arbor-r1.lrq` 检过、当前以同义的 `arbor-r2.lrq` 持有，逐周期读数指纹一致，继承覆盖不重检；33 同理沿用；
- 34、35 是从未检查的新周期，按申请号顺序排入；成品含 31、34、35 三个完整周期；
- 36 周期夜班名额排不下，在覆盖单中仍标记欠验。

命令行以真实 HTTP 请求走过主场景、重叠单换序、32 条重叠旧单压力、旧原件工位与全部拒收分支：

```sh
python3 -I tools/patrol_demo.py
python3 -I tools/patrol_unit.py
```

