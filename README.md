# batch52-py-safety-b-20

## 题面

训练集群上周出现一批 NCCL 超时：一个租户的容器把单卡 HCA 对象池占满，句柄数才用了一个，同一张卡上其他租户的新建队列对全部失败；另一张卡被热移除后，账面上仍挂着该容器已用的额度，后续申请一直被拒；还有一个容器分别在三张卡上各开 40 个句柄，单卡都没超，跨卡总量却把节点拖垮。值班同学翻监控才发现，三张卡的单卡曲线都很平，合计曲线早就贴着天花板。范围是 gsb/batch52-py-safety-b-20 下的 rdma_cgroup_guard.py，类名 RdmaCgroupGuard，按设备记账 RDMA 句柄与对象数，硬上限准入并及时回收。

公开接口：RdmaCgroupGuard(*, cgroup="default", max_total_handles=64, state_path=None)；register_device(device, *, hca_handle_limit, hca_object_limit)；remove_device(device)；devices()；limits(device)；acquire_handle(device, count=1)；release_handle(device, count=1)；acquire_object(device)；release_object(token)；usage(device)；usage_total()；active_objects()；snapshot()；restore(state)；stats()。额度与用量分别用 DeviceQuota、Usage 表示，DeviceQuota 字段为 device、hca_handle_limit、hca_object_limit，Usage 字段为 device、hca_handle、hca_object，对象令牌用 ObjectToken 表示且字段为 token、device，拒绝抛 RdmaError(code, detail)。

现象与边界：①设备名必须非空，重复登记报 RDMA_DEVICE_EXISTS，限额必须为正整数，否则报 RDMA_CONFIG_INVALID，devices() 按名字升序返回；②未登记设备上的申请、查询与移除都报 RDMA_DEVICE_UNKNOWN，remove_device 只对已登记设备生效；③单设备 hca_handle 是硬上限，超过直接报 RDMA_QUOTA_EXCEEDED，不排队、不改计数；④hca_object 是独立计量，达到上限后再创建对象必须拒绝，不能只看句柄数就放行，两个计数都不能变；⑤跨设备总量也受限，同一容器在多张卡上的句柄合计不得超过 max_total_handles，不能只在单卡维度判断；⑥acquire_object 返回全局唯一的对象令牌，令牌形如 obj-<序号>，全局不复用，active_objects 按令牌升序；⑦release_handle 的 count 必须为正，释放量超过已用报 RDMA_RELEASE_UNDERFLOW 且计数不变，release_object 对未知或已释放令牌报 RDMA_OBJECT_UNKNOWN；⑧设备热移除必须按设备回收该容器已用额度并清理残留对象，额度不能继续挂在已消失的设备上，移除返回回收的对象数；⑨申请与释放共享同一临界区，同一设备并发申请必须串行扣减，多线程争抢不得突破上限；⑩snapshot 深拷贝，快照包含 version、devices、handles、objects、tokens、stats 六个键，restore 非法结构报 RDMA_SNAPSHOT_INVALID 且不破坏现有用量；⑪账目先落盘再返回，设备、限额与统计一并持久化，另起实例从同一 state_path 恢复后已用量、活跃对象与统计一致；⑫usage 返回设备维度用量，usage_total 返回跨设备合计，合计包含 hca_handle 与 hca_object 两个键且补零不省略，stats 覆盖 acquired_handles、released_handles、acquired_objects、released_objects、rejections、devices，其中申请与释放的成功计数按调用次数累计，rejections 统计被拒的申请与释放。

硬约束：单次申请要在同一临界区完成上限判断与扣减；热移除与并发申请同时发生时，不得把额度记到已移除设备上；状态文件用同目录临时文件原子替换；快照恢复后设备、限额、用量、令牌与统计齐全且不与原实例共享可变结构。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，测试不得修改、跳过或按固定输入写死；并发、热移除与重启自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 安全
- sub: 系统安全
- type: Bugfix
- module: rdma_cgroup_guard
- typeName: RdmaCgroupGuard
