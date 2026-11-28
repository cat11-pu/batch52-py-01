# batch52-py-safety-b-17

## 题面

运维群里这周炸了两次：新内核上线后机器三分钟一崩，重启后每次都回到同一个坏内核，谁也进不去；另一台机器有人给引导项加了对齐参数，重启直接 panic，事后发现非法参数被悄悄剔掉又照常启动；还有一次写下次启动项时磁盘写满，环境文件被清成空文件，机器直接起不来。值班手册里写着坏内核只能人工进恢复环境，现场最怕的就是这种无解循环。范围是 gsb/batch52-py-safety-b-17 下的 boot_entry_guard.py，类名 BootEntryGuard，负责一次性启动项、连续失败回退链与内核参数白名单。

公开接口：BootEntryGuard(*, fallback_chain=(0,), max_failures=3, param_whitelist=("root=", "console=", "quiet", "ro"), env_path=None)；register_entry(index, title, params=())；remove_entry(index)；entries()；set_next_entry(index)；clear_next_entry()；next_entry()；begin_boot()；mark_success()；validate_params(params)；fallback_order()；failures()；history()；snapshot()；restore(state)；stats()。引导项与裁决结果分别用 BootEntry、BootDecision 表示，BootEntry 字段为 index、title、params，BootDecision 字段为 index、params、source、failures，拒绝抛 BootEntryError(code, detail)。

现象与边界：①index 为非负整数，重复登记报 BOOT_ENTRY_DUPLICATE，负数或非整数报 BOOT_ENTRY_INVALID；②params 每项必须是非空非纯空白字符串，否则报 BOOT_PARAM_INVALID，存储保持原顺序，重复参数保留不做去重；③entries 按 index 升序，remove_entry 返回被摘除的引导项，未知 index 报 BOOT_ENTRY_UNKNOWN；④set_next_entry 指向不存在的引导项报 BOOT_ENTRY_UNKNOWN 且原选择不变，clear_next_entry 返回布尔值表示原本是否存在选择；⑤设置成功后 next_entry 立即可读，begin_boot 返回该引导项、source 为 one_shot，并追加一条待确认的启动历史，history 每条包含 index、source、outcome 三个键，按发生顺序追加；⑥未设置一次性选择时 begin_boot 选 index 0，0 不存在则选已登记的最小 index，source 为 default；⑦无任何引导项时 begin_boot 报 BOOT_NO_ENTRY；⑧mark_success 只对最近一次 begin_boot 生效，没有待确认启动时报 BOOT_STATE_INVALID，成功时把该条历史置为 success 并把连续失败计数清零；⑨一次性选择不能被读取动作消费：读取 next_entry 或调用 begin_boot 都不清空，只有显式标记本次启动成功才清空，未标记则失败计数加一，连续达到 max_failures 后改选 fallback 链上的项并保留计数供审计；⑩白名单按前缀（带等号）或整词匹配，任何一项不在白名单时整条引导项拒绝并报 BOOT_PARAM_NOT_ALLOWED，不允许剔除非法参数后继续启动；⑪一次性选择写入失败时必须保留原引导项可用并返回明确错误，环境文件用同目录临时文件原子替换，任何时刻都不能留下空的或半写的环境文件，环境文件为 JSON 且至少包含 entries、next_entry、failures、history 四个键；⑫fallback_order 按配置去重且只保留已登记的 index，snapshot 深拷贝，快照包含 version、entries、next_entry、failures、history、stats 六个键，restore 非法结构报 BOOT_SNAPSHOT_INVALID 且不改动现有状态。

硬约束：登记、选择、启动与成功标记共享同一临界区，配置替换必须原子；设置 next_entry 时先落盘再返回，另起实例从同一 env_path 读到的是写入时的完整状态；快照恢复后引导项、下次选择、失败计数与历史齐全且不与原实例共享结构。stats 返回 entries、boots、successes、fallback_boots 四个键。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；重启与并发自行验证，只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: boot_entry_guard
- typeName: BootEntryGuard
