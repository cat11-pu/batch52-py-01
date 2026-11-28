# batch52-py-game-a-14

## 题面

宝石镶嵌上线一周，玩家反馈开始变味：三颗红宝石明明打出了共鸣，拆掉中间那颗之后面板加成还在，属性凭空多了一截；也有人拆宝石失败，宝石碎了、孔位却被告知损坏不能再用，背包和装备两头对不上；还有玩家连开两个客户端同时镶同一颗宝石，背包扣了一颗、孔位里却出现两颗。改动落在 gsb/batch52-py-game-a-14 的 gem_inlay_ledger.py，对外类是 GemInlayLedger。

孔位按颜色登记，宝石只能镶进同色孔位，镶入后宝石绑定、从背包扣除，孔位记录宝石编号与等级。拆卸按宝石等级决定成功率：1 到 3 级 90，4 到 6 级 70，7 到 9 级 50，10 级及以上 30，掷点严格小于成功率算成功；成功时宝石回到背包并解除绑定，孔位空出可以再用；失败时宝石销毁、孔位同样空出、不额外损坏。同色宝石在装备上达到 resonance_threshold 颗触发共鸣，加成等于参与共鸣的宝石数乘以 bonus_per_gem 个百分点；主导颜色取当前数量最多的那种。

公开接口保持现有签名：GemInlayLedger(*, resonance_threshold=3, bonus_per_gem=4)；add_socket(equipment_id, socket_id, color)；bag_add(player_id, gem_id, color, level=1) 按 gem_id 叠加计数；socket(equipment_id, socket_id, gem_id, *, player_id)；unsocket(equipment_id, socket_id, *, roll=None) 返回 UnsocketResult；sockets_of(equipment_id)；resonance(equipment_id) 返回 ResonanceState；bag_count(player_id, gem_id)；bound(gem_id)；destroyed_gems(player_id)；inventory_summary(player_id)；socket_color_matches(equipment_id, socket_id, gem_color)；unsocket_rate(gem_level)；snapshot() 与 restore(state)。SocketState 携带 socket_id、color、gem_id、gem_level；ResonanceState 携带 active、color、count、bonus；UnsocketResult 携带 socket_id、gem_id、success、destroyed、roll、rate。

要修的行为如下。一、未知孔位抛 UNKNOWN_SOCKET，孔位已被占用抛 SOCKET_OCCUPIED，重复登记同一孔位抛 SOCKET_DUPLICATE。二、颜色不匹配抛 COLOR_MISMATCH，宝石必须留在背包、孔位保持空置，镶嵌与背包扣减要在同一事务内完成，不能先扣包再校验。三、背包里没有该宝石抛 GEM_NOT_IN_BAG，不得改动孔位。四、空孔位拆卸抛 EMPTY_SOCKET。五、共鸣按颜色统计，数量达到阈值即生效，加成等于数量乘 bonus_per_gem，未达阈值时 bonus 为 0，但仍要如实报告当前数量最多的颜色与该颜色的颗数。六、任何孔位变化之后都必须立即重算共鸣：拆卸失败分支同样要把宝石从孔位清除并重算，只在镶嵌成功分支里重算会让玩家保留不该有的属性加成，这是本期最严重的工单。七、拆卸失败时孔位必须仍然可用，不能把孔位一并判成损坏，也不能悄悄吞掉宝石的销毁记录。八、宝石绑定标记只在镶嵌成功且背包扣减成功之后写入，任何一步失败回滚后不得残留绑定。九、destroyed_gems 按销毁先后顺序返回，只包含该玩家自己的宝石。十、inventory_summary 返回三个计数，键为 bag、bound、destroyed，分别表示背包中未镶嵌件数、已镶嵌件数与已销毁件数。十一、unsocket_rate 按等级段返回整数百分比，等级小于 1 抛 INVALID_LEVEL。十二、快照要覆盖孔位、背包、绑定、销毁记录与共鸣状态，恢复后继续操作的结果与未中断时一致，非法结构抛 SNAPSHOT_INVALID 且不改原状态。

硬约束：同一孔位的并发镶嵌只能成功一次，背包只能扣一颗，孔位状态与绑定标记必须同时生效；同一件装备的镶嵌与拆卸串行，读到的共鸣永远是重算后的完整状态，不得出现半更新。快照要能在重启后完整还原并继续镶嵌与拆卸。孔位数量与共鸣阈值是硬边界，任何路径都不得突破。验收按 python3 -m pytest -q tests 执行，15 条必须全过，不得改测试、跳过或按固定输入写死；并发镶嵌与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: gem_inlay_ledger
- typeName: GemInlayLedger
