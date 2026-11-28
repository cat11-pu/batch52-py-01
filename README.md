# batch52-py-safety-b-08

## 题面

跨架构镜像上线那天出了两起事故：按文件头通配注册的解释器一条都没生效，外来架构的二进制全部报格式错误，发布流水线整条堵住；另一头有人把同名条目注册了两次，注册表里并存两条，最后哪条生效只能靠猜，还把一个纯文本文件交给了 Python 解释器去执行。范围是 gsb/batch52-py-safety-b-08 的 binfmt_registry_guard.py，类 BinfmtRegistryGuard，负责每个挂载命名空间的二进制格式注册表，包括注册、注销、按文件头或扩展名匹配解释器，以及解释器路径、标志组合与注册名唯一性校验。

公开接口：BinfmtRegistryGuard(*, max_entries=128)；register(name, *, interpreter, magic=None, mask=None, extension=None, flags="", offset=0, namespace="default")；unregister(name, *, namespace="default")；get(name, *, namespace="default")；entries(*, namespace="default")；namespaces()；match_entry(path, header, *, namespace="default", executable=True)；open_binary(path, header, *, namespace="default", executable=True)；handle(handle_id)；close_handle(handle_id)；snapshot()；restore(state)；stats()。匹配结果用 Match(entry, via, argv)，条目用 Entry(index, name, namespace, interpreter, magic, mask, extension, flags, offset) 表示，打开的文件用 OpenHandle(handle_id, path, entry_name, namespace, interpreter, argv, pinned) 表示；拒绝时抛 BinfmtError(code, detail)。

要修的行为：①注册名只允许字母数字与 . _ -，长度 1 到 64，同一挂载命名空间里重名要覆盖旧条目而不是并存，覆盖后的条目排在注册序末尾并记一次覆盖；magic 与 extension 同时给或都不给、mask 长度与 magic 不一致、扩展名不以点开头、offset 为负，都报 BINFMT_ENTRY_INVALID；解释器必须是绝对路径，否则报 BINFMT_INTERPRETER_INVALID；②标志串只接受 F、C、O 三个字母且不得重复，存储时按字母序归一化，非法报 BINFMT_FLAG_INVALID；F 表示固定二进制，O 表示把打开的描述符交给解释器，此时 argv 末位用 @fd 占位替代路径；③mask 省略时按 magic 长度补满 0xff，条目统一记录补全后的 mask；④文件头匹配先按 offset 取窗口，头部长度不足直接不命中，两侧都先与 mask 位与再比较，mask 为 0 的位表示忽略，注册 magic 为 b"\\x7fELF"、mask 全 0 的通配条目必须命中所有长度足够的文件，不能拿位与结果去和 magic 原文比较；⑤扩展名条目按路径后缀比较且区分大小写，.py 不命中 run.PY，匹配前必须先判定文件可执行位，不可执行的文件一律不交给解释器；⑥同一命名空间内按注册顺序取首个命中，先注册的优先，条目序号在同一命名空间内单调递增；⑦未命中返回 None 并记未命中计数，命中记命中计数并返回 Match，argv 默认是（解释器, 文件路径）；⑧注销返回被删条目，注销不存在的名字报 BINFMT_UNKNOWN_ENTRY，剩余条目保持原有先后；⑨open_binary 未命中报 BINFMT_NO_MATCH，成功返回 OpenHandle，带 F 标志的句柄在条目注销后仍可用，不带 F 的句柄在条目注销后报 BINFMT_HANDLE_STALE，关闭不存在的句柄报 BINFMT_UNKNOWN_HANDLE；⑩每个挂载命名空间的注册表互相独立，命名空间名同样受字符集限制，单个命名空间条目数超过 max_entries 报 BINFMT_CAPACITY_EXCEEDED 且整次注册不生效；⑪快照是 dict 深拷贝，含 version、namespaces（每张表的 next_index 与条目，magic 与 mask 用十六进制串存放）、handles 与 stats，恢复后条目顺序、标志位、句柄与 next_index 一致，缺字段或类型不对报 BINFMT_SNAPSHOT_INVALID 且不动现存状态；⑫stats 返回 registrations、unregistrations、matches、no_match、replaced、handles、closed 七项。

硬性约束：注册表变更必须原子生效，并发读方只能看到完整旧表或完整新表，不能看到只换了一半标志位的条目；快照恢复后 next_index 接着往下发号，不复用已经发过的序号；同一注册名重复注册按覆盖处理，覆盖不得留下两条指向同一文件的解释器；条目数与打开句柄数受上限约束，超限报错不静默扩容。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: binfmt_registry_guard
- typeName: BinfmtRegistryGuard
