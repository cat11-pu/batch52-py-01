# batch52-py-game-r-02

## 题面

地编组这周在大场景里反复撞见同一条硬边：从广场往城墙走，阴影在某个距离上突然跳一下，近处那层还是软的，跨过去就变成锯齿；更糟的是贴着墙根的树影在两级联交界处漏出一圈亮边，白天看不出，一到黄昏整条接缝像被人用刀划开。还有一次主光压得很低、几乎贴着地面斜射，整片远景地面浮起一层细密的自阴影，调大偏移量才压住，可近景的接触阴影又跟着丢了。范围是 gsb/batch52-py-game-r-02 的 cascade_shadow_guard.py，类 CascadeShadowGuard，负责按相机距离算级联分割、构建光源正交框、给出各级联的深度偏移，并在接缝处做混合与偏差校正。美术现在只能凭手感改偏移和分割比例，换一套场景参数整套就得重调，运行时的表现跟编辑器里完全对不上。

公开接口：CascadeShadowGuard(*, cascade_count=4, split_lambda=0.75, max_distance=120.0, resolution=1024, depth_bias=0.002, blend_ratio=0.12)；compute_splits(near, far)；cascade_range(cascade)；cascade_index(depth)；select_cascade(camera_depth, *, screen_ratio=0.0)；blend_weight(depth)；correct_seam(near_cascade, far_cascade, depth_near, depth_far, light_direction, *, weight=0.5)；light_frame(cascade, light_direction)；texel_world_size(cascade)；depth_offset(cascade, light_direction)；stats()；snapshot()、restore(state)。拒绝统一抛 CascadeError(code, detail)。

故障与边界：①分割面第 i 段取 p=i/N，对数项 near×(far/near)^p、均匀项 near+(far−near)×p，两者按 split_lambda 加权，末段强制等于 far；near 非正或 far 不大于 near 报 CASCADE_RANGE_INVALID，同一输入重复计算必须逐位相同；②分割面算出之前，依赖它的查询报 CASCADE_NOT_CONFIGURED，stats 与 snapshot 不受影响；③cascade_index 深度小于首个分割面为 0，落在第 i 与第 i+1 个分割面之间为 i+1，达到或超过最后一个分割面仍取最后一级，负值、非有限数或非数值报 CASCADE_DEPTH_INVALID；④cascade_range 返回本级的起止深度，第 0 级从 near 起，级联号不是 0 到 N−1 的整数报 CASCADE_INDEX_INVALID；⑤每级末段 blend_ratio 比例是重叠区，重叠区里按相机深度与分割面比较选级联，深度不超过分割面用近级、超过用远级，屏幕空间比例只记录不参与选择；⑥blend_weight 在重叠区内从 1 线性降到 0，重叠区外与最后一级恒为 1，供两级 PCF 混合使用；⑦light_frame 先归一化方向，up 默认 (0,0,1)，方向的 z 分量绝对值超过 0.99 时改用 (0,1,0)，right 由方向与 up 叉乘再归一化，up 再与 right 正交化，半幅取本段深度跨度的一半，近平面 0、远平面 2×max_distance，框内同时给出本级 texel，方向为零向量、长度不为三或含非数值报 CASCADE_LIGHT_INVALID，级联号非法报 CASCADE_INDEX_INVALID；⑧texel_world_size 等于 2×本段跨度/resolution；⑨深度偏移基准取 depth_bias，光源方向接近掠射、z 分量绝对值低于 0.25 时要按 texel 世界尺寸放大，取 depth_bias + texel_world_size×min(8, 0.25/|z|)，否则只取 depth_bias；⑩correct_seam 先把两级联深度各减去本级 depth_offset 换算到同一偏差基准再按 weight 加权，不许直接取两值较小者，近级号必须小于远级号，两级联深度必须是非负实数否则报 CASCADE_DEPTH_INVALID，weight 不在 0 到 1 报 CASCADE_WEIGHT_INVALID；⑪stats 给出 splits_computed、selections、matrices、offsets、seams、restores，校验失败不计；⑫快照含 version、near、far、splits 与 counters，为深拷贝，restore 校验版本、区间、分割面个数与递增性、计数键，结构不对报 SNAPSHOT_INVALID 且原分割面不动。

硬约束：分割表在相机切换时被渲染线程与阴影线程同时读取，重建要持锁并整体替换，不能出现半套分割面；恢复只做原子替换；同一输入重复计算必须得到相同结果，stats 的计数要能对上每次成功调用。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，不得改测试、跳过或按固定输入写死；并发读取与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: cascade_shadow_guard
- typeName: CascadeShadowGuard
