# batch52-py-safety-c-17

## 题面

防护规则表去年加到四百多条，最近做暴露面复核时发现一个怪现象：某条限制访问后台脚本的规则明明排在最前面，实际运行时一次都没命中过，流量早被上面那条只写了 `/admin` 前缀的规则拦掉了。规则维护同学按字面比较前缀字段，认为两条管的是不同路径，于是把这条规则一直算在"仍在生效"的清单里，暴露面报表因此长期偏乐观。范围是 gsb/batch52-py-safety-c-17 的 rule_shadow_analyzer.py，类 RuleShadowAnalyzer，读取有序规则集，逐对判断前序规则的条件是否完全覆盖后续规则，被完全覆盖的标为不可达并给出覆盖来源。

公开接口：RuleShadowAnalyzer(*, max_rules=512, max_comparisons=20000)；add_rule(rule) 返回注册下标；rules() 按顺序返回规则；remove_rule(rule_id) 返回是否删除；subsumes(a, b) 判断 a 是否完全覆盖 b；analyze() 返回本轮结论字典；shadowed() 按规则顺序返回不可达结论；shadowed_by(rule_id) 取覆盖来源；stats()；snapshot()；restore(state)。拒绝类异常统一为 ShadowError(code, detail)。

故障与边界：①rule_id 为空、action 不是 allow/deny、cidr 无法解析、端口区间反了或越界、方法集合为空，都抛 SHADOW_RULE_INVALID，且不入表；②规则数超过 max_rules 抛 SHADOW_CAPACITY_EXCEEDED，已有规则不动；③地址段按网络包含判定，前序 /8 覆盖后续 /16，反向不成立，完全不相交也不成立；④端口按闭区间包含判定，前序区间必须完整盖住后续区间；⑤方法集合里 "*" 表示全部方法，能覆盖任意方法集合，普通集合必须真包含对方；⑥路径条件由前缀与尾部形状组成，前缀为空且形状为空时覆盖任意路径，前缀不同的两条不能判覆盖；⑦后续规则限定在 `/admin` 之下的脚本后缀时，前序只写了 `/admin` 前缀也必须判为完全覆盖，否则实际不可达的规则会被当成仍在生效；⑧地址段只有部分重叠时不能判覆盖，只能算部分重叠，按完全覆盖处理会误删有效规则；⑨条件里带否定项时覆盖关系会反转，必须显式建模否定条件，不能拿肯定条件那套直接比；⑩分析只允许用排在前面的规则作为覆盖来源，后面的规则即使更宽也不能把前序规则标成不可达；⑪两两比较次数受 max_comparisons 硬顶，超出时只比较前若干对并把本轮标记为不完整，不能悄悄给出完整结论；⑫快照固定四个键 version/rules/findings/stats，结构不合法抛 SHADOW_SNAPSHOT_INVALID 且不改动在线结论。

硬约束：规则热加载与分析并发进行，注册、删除与分析必须共享同一把锁，任何一次分析只能看到完整的新规则表或完整的旧规则表；快照要能深拷贝落盘，重启恢复后规则顺序、覆盖结论与统计都要在；规则数与比较次数都是硬上限，超限报错或标记不完整，不得静默截断。

验收：python3 -m pytest -q tests 15 条全过；不得修改测试、跳过或用固定输入写死；热加载并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 漏洞检测与攻防
- type: Bugfix
- module: rule_shadow_analyzer
- typeName: RuleShadowAnalyzer
