# batch52-py-game-a-24

## 题面

装备租用上线一周，账单先对不上：有玩家租满七天，第八天才把装备还回来，押金一分不少退给他，运营按流水核算，这一单连一天的租金都没多收；另一头是玩家归还时被扣的维护费比整把装备的日租还贵，核对下来是按装备当前耐久总值算的，正常磨损被重复收了一遍。范围是 gsb/batch52-py-game-a-24 的 gear_rental_ledger.py，类 GearRentalLedger，负责押金托管、预付租金、续租、逾期结算与按耐久差值收维护费。

公开接口：GearRentalLedger(*, daily_rent=50, deposit=200, grace_days=1, max_renewals=2, maintenance_per_point=5, max_leases=16, max_durability=100)；credit(player, amount)；balance(player)；register_gear(gear_id, owner, durability=100)；gear(gear_id)；quote(gear_id, days)；rent(request_id, gear_id, renter, days, now)；renew(request_id, lease_id, days, now)；return_gear(lease_id, now)；settle_overdue(lease_id, now)；apply_wear(gear_id, points)；lease(lease_id)；active_leases()；snapshot()；restore(state)；stats()。拒绝一律抛 RentalError(code, detail)，时间参数是带时区的 ISO 字符串。

要修的行为：①register_gear 的耐久必须在 1 到 max_durability 之间，装备 ID 重复报 GEAR_DUPLICATE，空白 ID 或空白所有者报 GEAR_INVALID，查询不存在的装备报 GEAR_UNKNOWN。②quote 按天数乘日租给出租金总额，押金固定，天数非正报 GEAR_INVALID。③rent 一次扣掉租金加押金，租金当时结给出租方，押金留在台账；同一装备同时只能租给一个角色，已被租走报 GEAR_BUSY；承租方余额不足报 GEAR_INSUFFICIENT 且不扣款；出租方不能租自己的装备，报 GEAR_INVALID；在租租约数受 max_leases 硬顶，超出报 GEAR_CAPACITY。④租用与续租都按 request_id 幂等，同一 request_id 重复提交返回原租约，余额与计数不得再变。⑤renew 只对进行中的租约生效，按新增天数收租金并累加 renewal_count，次数达到 max_renewals 后再续报 GEAR_RENEWAL_LIMIT，余额不足报 GEAR_INSUFFICIENT。⑥续租后的到期时刻要把每次续租的天数累加上去，不能在首次租用时刻上直接加总天数把中间的到期时刻盖掉。⑦return_gear 只对进行中的租约生效，提前或按期归还要把押金退回，装备回到 available 并把所有权记回出租方，租约转 returned，重复归还报 GEAR_NOT_ACTIVE，未知租约报 GEAR_UNKNOWN。⑧逾期归还按超出到期日的整天数从押金里逐日扣租金，扣完为止，剩余押金才退给承租方，不能只按整段租期的租金结账把逾期那几天免掉。⑨维护费按租用开始到归还之间耐久下降的差值乘单价收，只收实际磨损掉的那部分，不能拿归还时的耐久总值当基数。⑩settle_overdue 在到期日加宽限天数之后才生效，未过宽限报 GEAR_NOT_OVERDUE；没收时押金全额划给出租方，装备转为 damaged，租约转 confiscated，重复结算返回原结果并带 duplicate 标记。⑪apply_wear 只对在租装备生效，扣耐久最低到 0，非正扣减量报 GEAR_INVALID，未出租报 GEAR_NOT_RENTED。⑫stats 返回 registered、rented、renewed、returned、confiscated、rent_collected 六项，被拒的调用不计入。

硬约束：租用、续租、归还、逾期结算共用一把锁，同一件装备被多路协程并发租用时只能成功一次，押金与租金只扣一份；快照是深拷贝，含 version、gears、leases、balances、requests、stats，恢复后装备状态、租约、余额、request 幂等记录与计数与中断前一致，缺字段或 version 不是 1 报 GEAR_SNAPSHOT_INVALID 且不动现有数据；在租租约数与续租次数都是硬上限。

验收：python3 -m pytest -q tests 的 15 条用例全过；不得改测试、跳过或按固定输入写死；并发租用与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: gear_rental_ledger
- typeName: GearRentalLedger
