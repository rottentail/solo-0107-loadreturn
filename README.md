# 载回谱 · Loadreturn

载回谱用来查验台架的一次载荷往返交接。有了同一档位的加载和卸载读数，就能复核回差、回零差和复测差值。在浏览器里可直接查验真实二进制原件，并下载或留存经过复读的谱件。示例均为合成数据。

## 启动工位

需要 Python 3.11 或更新版本。Python 使用标准库，浏览器使用原生 HTML、CSS 与 JavaScript。进入项目目录运行：

```sh
python3 -m loadreturn.server
```

浏览器打开 `http://127.0.0.1:8617/loadreturn/`。`--port` 可指定另一个端口，`--home` 可选择独立的工作台目录，默认路径为 `.loadreturn`。留证原件存放在 `<home>/vault.sqlite3`，`--database` 可指向另一个本机库文件。多个工作台可共用同一受信任的本机库文件。

初始谱件是 `ARBOR7` 台架的日间往返，含 31、32、33 三个周期。选一段周期可查看曲线和原始档位。用「换档复测」对读会看到共同档数减少。用回差上限 6 和回零差上限 2 判读，32 周期会超差。把回差上限改为 7 即可看到整谱通过。

## 留证迁移

旧版留证是 `<home>/impressions/` 下按原件指纹命名的 `.lrq` 文件。迁移命令把有效原件原样导入 SQLite，逐件记录结果：

```sh
python3 -m loadreturn.migrate --home .loadreturn --report
python3 -m loadreturn.migrate --home .loadreturn --check
```

每件源文件都会记入清单，结果分为四类：`migrated`（首次导入）、`present`（相同字节已在库中，重跑时出现）、`bad`（文件名是合法指纹，但字节损坏或与文件名不符，单列 `reason`、说明与字节偏移）、`ignored`（不是合法的原件文件名）。坏件与忽略项不会进入留证库，也不会删除源文件。导入可安全重跑：相同源文件只保留一条处置记录并累计 `attempts`，库内原件不会重复。原字节按不分大小写不变的 BLOB 存储，因此迁移后用同一原件指纹取回的是精确相同的字节。

迁移在单次运行里逐件提交：原件字节、处置记录和运行计数在同一事务中写入。中途强停时，已完成的件可见、未完成的件不会留下半条记录；重跑会从目录重新逐件核对。`--check` 复算库内每件的长度和 SHA-256 并重新解码。`POST /loadreturn/api/migration` 与网页「迁移记录」展示同样的清单和坏件原因，重启工位后仍可复核。

`python3 -m loadreturn.migration_drill` 在隔离临时目录演练两轮：24 份合法存量（12 组两代同义谱，共 24 个原件号）加两类坏件连续迁移并逐件取回核对；以及迁移中途强停、期间登记并取回原件、重跑与再跑、把库文件复制到新位置后单独重启工位复核。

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
