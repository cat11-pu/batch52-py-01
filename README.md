# batch52-py-safety-c-13

## 题面

钓鱼站点处置组这周复盘了两起漏封：一起是同一套钓鱼页面换了域名重新上线，工具把它当成两个互不相干的站点，封禁名单只覆盖了其中一个；另一起是两个明显同源的站点，因为静态资源目录从 /assets 换到 /static，被拆成两个套件，历史工单的归属全乱。范围是 gsb/batch52-py-safety-c-13 的 phishing_kit_clusterer.py，类 PhishingKitClusterer，负责从页面提取指纹、按加权相似度聚类、增量入库并维护套件编号。

公开接口：PhishingKitClusterer(*, similarity_threshold=0.75, max_kits=128, weights=None)；extract(page)；similarity(a, b)；fingerprint_digest(fingerprint)；assign(fingerprint)；merge(kit_a, kit_b)；kits()；kit(kit_id)；members(kit_id)；resolve(kit_id)；snapshot()；restore(state)；stats()。拒绝一律抛 KitError(code, detail)。

要修的地方：①extract 只接受带 form_fields、resources、icon_hash、cert_sans 四个键的页面对象，缺键、类型不对或出现空白项一律报 PHISH_PAGE_INVALID 且不计数；②表单字段去重后小写、按首次出现顺序保留，资源路径去掉查询串与锚点、小写、折叠重复斜杠并去掉末尾斜杠，证书主题备用名小写去重后排序；③相似度按四维加权：表单字段 0.40、资源路径 0.30、图标哈希 0.20、证书备用名 0.10，前三类按集合重合比例算，图标相同记 1、不同记 0，结果保留三位小数，入参不是页面指纹对象或等价结构报 PHISH_INPUT_INVALID；④同一套件换域名后表单字段顺序会变，输入字段序列 [user, pass, otp] 与 [otp, user, pass] 时字段必须按集合比较并给出满分，不能按有序列表逐位比较，否则同源钓鱼活动会被拆成多个套件；⑤图标哈希相同但资源路径模板不同的两个站点可能只是同一套件的不同部署，权重上要让图标与字段集合压过路径差异；⑥指纹摘要用规范化后的内容计算，相同内容得到相同摘要，图标或字段集合变化必须改变摘要；⑦assign 按摘要命中已入库指纹时直接返回原套件并标为命中缓存，不新建套件也不重复计数；否则与各套件代表指纹比较，达到 similarity_threshold 就并入最相似的套件，否则新建 kit-0001 这样的顺序编号，返回套件编号、摘要、是否新建、是否缓存命中与相似度得分；⑧套件总数受 max_kits 限制，超限报 PHISH_KIT_LIMIT 且不入库；⑨merge 把两个套件合成一个，成员合并、保留合并历史，套件数减一，合并自身是幂等的空操作且不得产生历史，未知套件报 PHISH_KIT_UNKNOWN；⑩合并后旧编号必须还能反查到新套件，历史工单不能失去归属；⑪kits 按编号升序返回，每项带成员摘要与成员数，members 返回该套件下按摘要升序的成员；⑫snapshot 是深拷贝，含 version、kits、aliases、fingerprints、next_kit、counters 六项，restore 遇到缺字段或类型不对报 PHISH_SNAPSHOT_INVALID 且不动现存索引，stats 固定返回 pages_extracted、assigned、kits_created、merged、cache_hits、similarity_lookups、restores。

硬性约束：增量入库时多线程并发提取与归并共享同一份索引与编号计数器，分配编号与写入成员必须持同一把锁，八路并发下不能出现重号或丢成员；快照恢复后套件编号、别名表、指纹索引与下一个可用编号都要与中断前一致。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: phishing_kit_clusterer
- typeName: PhishingKitClusterer
