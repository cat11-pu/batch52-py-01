# batch52-py-safety-c-09

## 题面

样本托管平台这周连续漏掉三个落盘文件：上传目录里出现的脚本外层只做了一层 base64，隔离系统看完说干净，人工解开后里面是两层编码包着的执行调用；另一个样本解出来是 gzip 流，被打成乱码直接放过；更怪的是这些样本的置信级别都落在干净一档，隔离队列里一条高危都没有。同一份内容改个文件名重新落盘，后台又完整分析了一遍，队列被拖爆。范围是 gsb/batch52-py-safety-c-09 的 webshell_obfuscation_classifier.py，类 WebShellClassifier，负责解码链还原、危险函数共现打分、样本分类与缓存。

公开接口：WebShellClassifier(*, max_layers=3, max_layer_bytes=65536)；decode_chain(blob)；iter_decode(blob, budget)；score_plaintext(text)；classify(path)；scan_bytes(blob, label="")；cache_key(blob)；reports()；snapshot()；restore(state)；stats()。样本内容按字节传入，哈希用 sha256 十六进制；拒绝时抛 WebShellError(code, detail)。

要修的行为：①decode_chain 对当前内容反复尝试 base64 与 hex，只有整段符合字符集、base64 长度是四的倍数、解出后能按 utf-8 解读且可打印比例不低于九成才算一层，层名按 base64、hex 记入 steps。②两层嵌套编码必须一层层解到不可解或到达层数上限，不能只解一层就把中间密文当最终明文。③解出的字节是二进制压缩流时按魔数识别 gzip 与 zlib 先解压再继续，不能当乱码丢掉。④iter_decode 的 budget 是 dict，必须带 max_layers 与 max_bytes 两个非负整数，缺项、负数或不是 dict 报 BUDGET_INVALID；到达层数上限但还能再解一层时 truncated 为真、原因记 MAX_LAYERS；单层输出超过字节上限时不采用该层，truncated 为真、原因记 MAX_BYTES。⑤score_plaintext 按执行、写入、网络三类整词统计：执行类 eval、assert、system、shell_exec、passthru、popen，权重 3；写入类 file_put_contents、fwrite、fopen、move_uploaded_file，权重 2；网络类 fsockopen、curl_exec、file_get_contents、socket，权重 1；hits 与 categories 都去重后升序，score 为各类命中数乘权重之和。⑥判定：执行类与写入类同时命中为 malicious；只要命中或解码被截断为 suspicious；两者都不是 clean。⑦classify 读文件内容，文件不存在报 SAMPLE_MISSING；classify 与 scan_bytes 共用一份以内容哈希为键的缓存，同一内容只分析一次，命中时 cached 为真。⑧reports 按 sha 升序返回已分析结论，同一份内容在结论列表里只能出现一条，重复扫描不得追加新记录。⑨快照是 dict，含 version、entries、stats，entries 与 stats 都是 dict，就地清空或改写不影响运行状态；缺字段或 version 不是 1 报 SNAPSHOT_INVALID 且不动现存状态。⑩stats 返回 scans、cache_hits、layers、truncated、restores 五项。⑪cache_key 对同一份内容永远给出同一个 sha256 十六进制串，与文件名、标签、调用次数都无关，命中缓存后再取键不得重复读盘。

硬性约束：并发分类共享同一份缓存与计数，加锁后 scans 与 cache_hits 不得丢；快照恢复后缓存与统计一并还原，restores 加一；层数与单层字节都是硬顶，超限按可疑处理而不是静默通过。

验收：`python3 -m pytest -q tests` 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: webshell_obfuscation_classifier
- typeName: WebShellClassifier
