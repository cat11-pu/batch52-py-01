# batch52-py-safety-c-20

## 题面

红队交上来的利用链在实验环境里跑得通，换到目标版本上执行到一半就被截断，字符串拷贝那段直接断在换行符上。翻他们的片段清单才发现，索引只记了每条片段的起始地址和指令效果，压根没记这段指令的机器码里都出现了哪些字节，挑选时自然挑到了编码里带换行的那一条。范围是 gsb/batch52-py-safety-c-20 的 rop_gadget_indexer.py，类 RopGadgetIndexer，负责在反汇编结果上扫描以返回指令结尾的指令窗口，归一化寄存器与立即数后去重建索引，记录坏字节掩码与副作用，并在查询时按禁用字节过滤。

公开接口：RopGadgetIndexer(*, max_entries=4096, max_insns_per_section=1000000, max_gadget_len=4, page_size=1024)；index_section(insns, base=0) 返回本次新增条目数；normalize(insns) 返回归一化后的片段签名；effects_of(insns) 返回该片段的副作用集合；bad_bytes(addr, length) 返回覆盖该地址区间的坏字节掩码；query(effects=None, forbidden=None) 按副作用与禁用字节筛选；page(index) 与 pages() 做分页；stats()；snapshot()；restore(state)。拒绝类异常统一为 RopIndexError(code, detail)。

故障与边界：①只有以 ret、retq、retn 结尾的窗口才进索引，窗口最长 max_gadget_len 条指令，不得跨段起点取指令；②寄存器归一化为 R、立即数归一化为 IMM、内存操作数保留方括号形态，归一化后相同的片段只保留一条，地址取最小者并累加出现次数；③片段地址与编码里出现的换行字节必须算进坏字节掩码，查询带 forbidden 时要按掩码过滤掉命中的片段，否则利用链在目标进程里被截断；④寄存器与立即数归一化不能抹掉副作用差异，写内存与只读寄存器、清零与搬移必须分属不同效果，混成一条会选出破坏栈的片段；⑤效果集合按固定词典给出：pop 记为 pop:寄存器，ret 记为 ret，写内存记 write:mem，读内存记 read:mem，同寄存器异或记 zero:寄存器，系统调用记 syscall；⑥查询结果按地址升序，不带过滤时返回全部条目；⑦索引条目超过 max_entries 时必须按分页把本轮标记为不完整，静默丢弃会让查询得出"不存在可用片段"的错误结论；⑧单段指令数超过 max_insns_per_section 抛 ROP_SECTION_TOO_LARGE，地址为负或助记符为空抛 ROP_INSN_INVALID，都不能部分写进索引；⑨bad_bytes 查不到覆盖该区间的条目时抛 ROP_RANGE_UNKNOWN，不能返回零掩码冒充干净；⑩分页按 page_size 切分，页内同样按地址升序，页码越界抛 ROP_PAGE_OUT_OF_RANGE；⑪快照固定三个键 version/entries/stats，结构不合法抛 ROP_SNAPSHOT_INVALID 且不改动在线索引；⑫同一条目重复索引只累加次数，不新增条目，统计里 repeats 要如实增长。

硬约束：多段并发索引共享同一张索引表，条目写入、次数累加与容量判定必须在锁内完成，任何一次查询只能看到完整的新表或完整的旧表；快照要能深拷贝落盘，重启恢复后条目、出现次数与分页位置都要在；条目数、单段指令数与单页条目数都是硬上限，超限标记或报错而不是退化。

验收：python3 -m pytest -q tests 15 条全过；不得修改测试、跳过或用固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: rop_gadget_indexer
- typeName: RopGadgetIndexer
