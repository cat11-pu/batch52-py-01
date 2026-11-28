# batch52-py-game-b-08

## 题面

版本更新后客服收到一串截图：只下载了副本包 B 的玩家进副本，Boss 的甲片全是亮粉色，重新下载整个资源目录才能恢复；另一个问题是预下载完成后手机端加载进度卡在最后百分之三，日志里只看到依赖链在三个资源之间来回跳；还有一张单子是材质包和它的着色器变体被切进了两个包，客户端先加载了材质再加载变体，首帧渲染直接黑屏两秒。范围是 gsb/batch52-py-game-b-08 的 asset_bundle_packer.py，类 AssetBundlePacker，从资源依赖图生成分包清单，负责闭包计算、共享资源去重、预算切分与哈希清单，供下载器决定客户端到底该拉哪几个包，任何一处漏算都会变成缺材质、卡进度或者加载顺序错乱。

公开接口：AssetBundlePacker(*, max_assets=4096)；add_asset(asset_id, deps=(), size=1, *, atomic_group=None)；update_size(asset_id, size)；closure(roots)；shared_assets(roots=None)；plan(budget, roots=None)；manifest()；repack(changed_assets, budget, roots=None)；deps_of(asset_id)；dependents(asset_id)；bundles()；snapshot()；restore(state)。拒绝操作抛 BundleError(code, detail)。

故障与边界：①同一编号重复登记且内容一致时按幂等返回原记录，内容不一致必须报冲突，不能让后一次登记悄悄改掉资源大小；②闭包按编号去重且升序返回，跨根求并集，重复传入同一个根只算一次；③依赖指向未登记的资源时在求闭包阶段报缺失，不能当成空依赖放过；④依赖环必须报错并给出从环入口到重复节点的完整路径，不能死循环也不能截断成半条链；⑤两个根都引用同一份共享资源时，这份资源必须能被两个包同时使用，不能因为遍历顺序被固定到先处理的包里；⑥切包时资源与它的着色器变体属于同一原子组，不能被拆到两个包；⑦每个包的体积不得超过预算，单个资源本身就超预算时直接报错并且不产生半份清单；⑧包内资源按编号排序、包按编号排序，包编号为 bundle 冒号加根编号，同一个根切出的后续包依次加 #2、#3 后缀，哈希为小写 sha256 十六进制、长度六十四，同样输入必须得到逐字节一致的清单与哈希；⑨增量重打包只重算受影响的包并只替换这些包的哈希，没变的包哈希必须原样保留，repack 返回这次被重算的包编号；⑩预算为零或负数、编号为空、大小为负、依赖不是字符串时必须拒绝；⑪快照只含 version、assets、counters、bundles，其中 assets 与 bundles 都是字典列表，必须可 JSON 序列化且与实例不共享结构，恢复后资源图、包清单与哈希都要在，非法结构必须拒绝且不改动现有状态。错误码为 BUNDLE_INVALID_REQUEST、BUNDLE_ASSET_CONFLICT、BUNDLE_UNKNOWN_DEPENDENCY、BUNDLE_CYCLE、BUNDLE_BUDGET_EXCEEDED、BUNDLE_CAPACITY_EXCEEDED、BUNDLE_SNAPSHOT_INVALID；stats 返回 assets、edges、plans、repacks、conflicts、rejected，assets 与 dependents 都按编号升序返回。

硬约束：登记、改大小、切包与重打包在同一把锁内完成，多路并发登记不能丢资源也不能把依赖表写乱；快照恢复后闭包与清单立即可用，重启不能出现只恢复了一半资源导致依赖缺失；重复登记与空改动重打包必须幂等，重试不能把计数打花；资源总数受 max_assets 硬顶，超出报容量错误且不能半条落库。

验收：python3 -m pytest -q tests 15 条必须全过；不得改测试、跳过、按固定输入写死；并发与重启自行验证；只做本地实现，不引入外部依赖。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: asset_bundle_packer
- typeName: AssetBundlePacker
