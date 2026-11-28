# batch52-py-game-a-03

## 题面

新手引导加上跳过券之后，运营对账发现章节大奖的发放量是预期的三倍，另一批玩家则投诉自己明明一步一步做完了引导，章节奖励却提示已经领过。还有人反馈跳过券扣掉了、步骤却没跳过去，只能从头再做一遍。范围是 gsb/batch52-py-game-a-03 的 onboarding_step_gate.py，类 OnboardingGate，引导按章节与步骤组织，每步有前置步骤集合，跳过券可以越过单步，章节进度按账号共享而不是按角色各算一套。活动期的引导一共三章，每章三到五步，章节奖励统一按金币发放，后台能查到每一次领取的账号与章节。完成事件带单调序号，服务端按序号接受并拒绝旧事件。公开接口：OnboardingGate(*, skip_tickets=3, max_steps=64)；define_chapter(chapter_id, steps, *, reward_gold=100)；report(account, character, step_id, *, seq, now=None)；skip(account, character, step_id, *, now=None)；claim_reward(account, chapter_id, *, now)；progress(account)；tickets(account)；top_up_tickets(account, count)；reset(account)；snapshot()；restore(state)；stats()。steps 每一项形如 {"step_id": "s1", "requires": []}。要修的地方：①章节模型校验，步骤编号唯一非空，前置必须引用本章已声明的步骤，出现环或空章节整份拒绝抛 ONBOARD_MODEL_INVALID，失败时不得留下半份模型；②完成事件按账号单调序号接收，seq 不大于已接受的最大值一律抛 ONBOARD_STALE_SEQ 且不得改动步骤状态；③前置步骤未完成时上报抛 ONBOARD_PREREQ_MISSING，未知步骤号抛 ONBOARD_UNKNOWN_STEP；④重复上报已完成的步骤返回 duplicate 状态，完成计数不增加；⑤章节完成只统计真正做完的步骤，被跳过的步骤不计入完成，跳过的那一步必须回补完成后才允许发章节奖励，把 skipped 与 completed 一起算成完成等于跳过券白送章节大奖；⑥跳过券扣减与步骤标记要在同一次判定里完成，无券抛 ONBOARD_NO_TICKETS，前置未完成时直接拒绝且不扣券；⑦章节奖励每账号每章只发一次，重复领取抛 ONBOARD_ALREADY_CLAIMED，章节没做完抛 ONBOARD_CHAPTER_INCOMPLETE；⑧进度按账号共享，账号下两个角色看到的是同一份步骤状态，不得按角色各存一套；⑨reset 只清步骤进度，不回收已发奖励也不回退事件序号水位，重置后再领仍判已领；⑩progress 返回章节号到 completed、skipped、total、claimed 四项的映射，tickets 返回剩余券数，top_up_tickets 返回充值后的余额；⑪快照含 version、chapters、progress、tickets、rewards、stats，非法结构抛 ONBOARD_SNAPSHOT_INVALID 且现网不动，stats 固定返回 reports、completions、skips、duplicates、stale_reports、rewards、restores。硬约束：上报、跳过与领奖共用一把锁，账号下两个角色并发上报同一步只留一条完成记录，不得出现读改写丢更新；重启恢复后步骤状态、剩余券数、已发奖励与事件序号水位都要与中断前一致。运营口径很明确：跳过券可以省掉一步的操作，但不能省掉那一步本身，章节大奖只认真正走完的章节。验收：python3 -m pytest -q tests 的 15 条用例必须全过；不得改测试、跳过或按固定输入写死；并发与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: onboarding_step_gate
- typeName: OnboardingGate
- file: onboarding_step_gate.py
