# batch52-py-safety-b-04

## 题面

办公区换了新 AP 之后，笔记本从三楼走到五楼要重新输一次账号密码，切换过程中密钥对不上，客户端直接回落到完整认证；另一批 STA 只是在同一个园区里换了个 AP，抓包却发现两个 AP 派生出了同一把 PMK-R1；还有几台设备在两次漫游之间把密钥缓存弄丢了，重传的认证请求只能再走一遍完整流程；现场把 AP 日志导出来对比，同一把 R1 同时出现在两台 AP 的派生记录里。请在 gsb/batch52-py-safety-b-04 的 ft_roaming_key_guard.py 里补全 FtRoamingGuard，把 FT 密钥持有者的派生、缓存与认证校验做完整。

公开接口：FtRoamingGuard(*, mdid, r0kh_id, r1kh_id="", capacity=16, idle_timeout=600)；derive_pmk_r0(sta_mac, mdid, ssid, pmk) 返回 32 字节；pmk_r0_name(sta_mac, mdid, ssid) 返回 64 位小写十六进制；derive_pmk_r1(pmk_r0_name, target_bssid)；pmk_r1_name(pmk_r0_name, target_bssid)；register_pmk_r0(sta_mac, pmk_r0, mdid, ssid, rsnxe, now) 返回 HolderInfo；holder_for(sta_mac)；handle_ft_auth(sta_mac, mdid, ssid, rsnxe, target_bssid, now) 返回 FtAuthResult(accepted, code, pmk_r1_name, target_bssid, requires_full_auth)；begin_ft_flow(sta_mac) 与 end_ft_flow(handle)；purge_idle(now)；snapshot()、restore(state)、stats()。时间用整秒时间戳。

要修的地方：①同一组输入两次派生 PMK-R0 必须逐字节相同，换 PMK 结果不同，PMK-R0 名称稳定、64 位小写十六进制且不同 STA 名称不同；②登记后 HolderInfo 的创建时间、最近使用时间与使用次数要对得上，holder_for 查不到返回 None，同一 STA 再次登记覆盖旧记录并重置计数；③FT 认证通过时返回的 PMK-R1 名称必须与 pmk_r1_name 用同一个 R0 名称与目标 BSSID 算出的结果一致，并累加使用次数与最近使用时间；④SSID 与登记值不一致报 FT_SSID_MISMATCH，RSNXE 不一致报 FT_RSNXE_MISMATCH，两者都要 requires_full_auth 为真且不产生 R1；⑤STA 没有缓存持有者报 FT_UNKNOWN_STA，不抛异常只回落完整认证，使用次数保持为零；⑥缓存超过容量按最久未用淘汰，被淘汰的 STA 再来就是 FT_UNKNOWN_STA；⑦闲置超过 idle_timeout 的持有者由 purge_idle 清掉并计数，未到期的条目一条不动；⑧快照里不得出现明文密钥，只能用可还原的封装形式，恢复后同一 STA 的 R1 输出与中断前完全一致，非法结构报 FT_SNAPSHOT_INVALID 且现网缓存不动；⑨begin_ft_flow 返回的句柄要能区分并发流程，end_ft_flow 对未知句柄返回 False，流程计数单独统计。

硬约束：同一 STA 的 FT 请求必须串行处理，八路并发对同一 STA 发起认证不能出现重复计数或半个持有者；不同 STA 之间互不阻塞。stats 固定返回 registered、accepted、rejected、evicted、purged、restored、flows 七个键。

另外三条边界要点名：STA 携带的 MDID 与本域不一致时必须直接拒绝并指示走完整认证，不能只核对 SSID 与 RSNXE 就用本地 R0 派生 R1；PMK-R1 的派生输入必须包含目标 AP 的 BSSID 与 R0KH-ID，漏掉任一项会让同域内不同 AP 得到同一把 R1；缓存满时按最久未用淘汰，但正在被 FT 流程引用（begin_ft_flow 到 end_ft_flow 之间）的条目要跳过，否则重传请求会退回完整认证。

验收：python3 -m pytest -q tests 15 条全过；不得改测试、跳过或按固定输入写死；并发与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 网络与通信安全
- type: Bugfix
- module: ft_roaming_key_guard
- typeName: FtRoamingGuard
