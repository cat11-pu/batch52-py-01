# batch52-py-safety-b-10

## 题面

运维把编辑器锁在 vim.basic 之后，装了一次补丁包，主链接被静默换成了没验证过的 vim.tiny，依赖旧行为的巡检脚本与发布流水线整批失败；同一周还出过另一类事故：切换时主链接已经指到新目标，slave 链接还停在旧目标，man 手册与实程序版本对不上，回滚脚本只恢复了主链接，机器停在半新半旧的中间态。范围是 gsb/batch52-py-safety-b-10 的 alternatives_link_guard.py，类 AlternativesGuard，负责命令链接组的候选登记、按优先级选主、自动与手动两种模式、主链接与 slave 链接的联动切换，以及切换失败时的整体回滚。

公开接口：AlternativesGuard(*, max_groups=128, max_candidates=64)；register_group(name, *, master_link, slaves=None)；unregister_group(name)；install_candidate(group, path, *, priority, slaves=None)；remove_candidate(group, path)；candidates(group)；selected(group)；set_target_state(path, *, exists=True, executable=True)；links(group)；recalculate(group)；switch(group, path)；set_mode(group, mode)；snapshot()；restore(state)；stats()。候选用 Candidate(group, path, priority, slaves, index) 表示，链接现状用 LinkState(group, mode, master_link, master_target, slaves, generation)，组配置用 GroupState(name, master_link, slaves, mode, selection, generation)，单个 slave 链接用 LinkTarget(name, link_path, target)，一次重算或切换用 SwitchResult(group, status, previous_target, target, generation)；install_candidate 与 remove_candidate 返回 Candidate，set_mode 返回 LinkState；拒绝时抛 AlternativesError(code, detail)。

要修的行为：①组名与 slave 名只允许字母数字与 . _ -，长度 1 到 64，主链接与 slave 链接必须是绝对路径，重复组名报 ALTERNATIVES_GROUP_EXISTS，表非法报 ALTERNATIVES_INVALID_ARGUMENT；②候选路径必须是绝对路径，优先级是 0 到 32767 的整数，越界或非整数报 ALTERNATIVES_INVALID_ARGUMENT，未知组报 ALTERNATIVES_UNKNOWN_GROUP；③候选必须为组里每个 slave 给出目标路径，缺一个报 ALTERNATIVES_SLAVE_INCOMPLETE，给出组里没有的 slave 名报 ALTERNATIVES_UNKNOWN_SLAVE，目标路径必须绝对；④候选按优先级降序、同优先级按注册顺序靠前者优先排列，同一路径重复登记按覆盖处理、保留原注册序号并刷新优先级，不得并存两条；⑤自动模式下重新计算选优先级最高的候选并一次性更新主链接与全部 slave 链接，代次加一；已经是最优时返回 unchanged 且代次不变；没有候选时主链接与 slave 目标全部清空；⑥手动模式下重新计算只刷新候选与优先级顺序，主链接必须维持在人工选择上，直到显式切回自动，绝不能按优先级把运维锁定的版本替换掉；⑦显式切换任意候选都会把模式置为 manual 并改写主链接与 slave 链接，切换到当前已选候选返回 unchanged 且代次不变；⑧主链接与 slave 链接必须在同一次切换里一起生效，主链接已切而任一 slave 仍指向旧目标时按失败处理并整体回滚，不允许停在部分更新的中间态；⑨目标不存在或不可执行时整体回滚到切换前状态并报 ALTERNATIVES_TARGET_UNUSABLE，回滚要逐条恢复已经改动的链接；⑩自动模式下移除当前候选要顺位选下一个，移除不存在的候选报 ALTERNATIVES_UNKNOWN_CANDIDATE；⑪set_mode 只接受 auto 与 manual，其它报 ALTERNATIVES_INVALID_MODE，切回 auto 立即按优先级重算；⑫快照是 dict 深拷贝，含 version、groups（主链接、slave 表、模式、选择、代次、候选、next_index）、targets 与 stats，恢复后模式、优先级、链接指向与代次一致，缺字段、类型不对、模式非法或选择指向不存在的候选都报 ALTERNATIVES_SNAPSHOT_INVALID 且不动现存状态；stats 返回 groups、candidates、installs、replaced、switches、recalculations、refused 七项。

硬性约束：切换要么全成要么全不动，并发切换与重新计算同时发生时读方只能看到完整旧状态或完整新状态，不能看到主链接已换、slave 未换的中间态；快照恢复后模式、优先级、代次与各链接指向必须自洽，重启后不重新洗牌；组数与每组候选数受 max_groups 与 max_candidates 硬性限制，超限报 ALTERNATIVES_CAPACITY_EXCEEDED 且整次登记不生效；同一路径重复登记按覆盖处理，覆盖后不得出现两条同路径候选。

验收：`python3 -m pytest -q tests` 15 条用例全过；测试不许改、不许跳过、不许按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: alternatives_link_guard
- typeName: AlternativesGuard
