# batch52-py-safety-c-25

## 题面

安全团队做季度加密体检时发现，业务代码里几乎搜不到 md5、电码本这些字样，扫描结论一片合规；直到外部评估指出，业务只调用项目内的 crypto_utils.encrypt(data, key)，封装内部固定使用电码本模式、初始向量写死成全零，调用点当然看不到任何模式参数。另一处是令牌生成调用了伪装成随机工具的项目内封装，底层用的是普通随机数，扫描器按函数名判断，直接放过。还有一处封装落到第三方库内部，扫描器顺着点进去把三方库的实现也判成业务缺陷，误报了一堆。体检报告要交给外部评估复核，结论必须能落到具体文件与行号，否则整改单开不出去。范围是 gsb/batch52-py-safety-c-25 的 crypto_misuse_auditor.py，类 CryptoMisuseAuditor，负责审计代码里的密码学调用，并跟随一层项目内封装定位真实实现。

公开接口：CryptoMisuseAuditor(*, max_wrapper_depth=1, max_findings=64, wrapper_index=None, cache_size=64)；audit_module(tree, filename="<module>")；audit_source(source, filename="<module>")；audit_file(path)；resolve_wrapper(call)；judge_impl(impl)；findings()；verdict()；rules()；stats()；snapshot()；restore(state)；reset()。拒绝操作抛 CryptoAuditError(code, detail)。

故障与边界：①源码语法错误抛 CRYPTO_SOURCE_INVALID，非语法树对象抛 CRYPTO_TREE_INVALID，文件不存在抛 CRYPTO_FILE_UNREADABLE，审计结果按文件、行号、规则名升序；②弱哈希 md5、sha1 与按名字构造的弱算法判 weak_hash，强哈希不得误报；③弱分组算法 DES、3DES、RC4、Blowfish 判 weak_cipher；④电码本模式判 ecb_mode，证据里带模式常量原文；⑤固定初始向量或固定随机数判 static_iv，由随机源生成的向量不算；⑥非密码学随机源用于令牌或盐判 insecure_random；⑦令牌算法写成 none 判 token_algo_none；⑧业务调用项目内封装时跟随一层到实现层再判定，封装深度有上限且只跟随项目内定义；⑨封装落到第三方库内部时按未知记录，不得把三方实现判成业务缺陷；⑩同一文件同一行同一规则只报一次，重复审计幂等；⑪同一文件内容按摘要缓存，重复审计直接复用；⑫快照深拷贝，非法结构抛 CRYPTO_SNAPSHOT_INVALID 且原状态不变。

分级口径：电码本、固定初始向量、弱分组算法判 high；弱哈希、非密码学随机源、令牌算法 none 判 medium；无发现判 none。规则表固定六条，顺序稳定。

硬约束：封装跟随深度与单次审计发现数都是硬上限，越界不得静默扩表；并发审计共享封装索引与计数，加锁且不丢发现；缓存按文件内容幂等，同一文件重复审计不得重复计分；快照恢复后发现、封装索引与计数都在。同一份代码在多个服务里复制，扫描量很大，缓存与并发不能拖慢流水线；误报和漏报都会直接进整改单。

验收：`python3 -m pytest -q tests` 15 条必须全过；不得修改测试、跳过或用固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: crypto_misuse_auditor
- typeName: CryptoMisuseAuditor
