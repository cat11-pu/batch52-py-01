# batch52-py-game-r-01

## 题面

美术组这周连着报同一个毛病：同一张烟雾特效在战斗里时而正常、时而整片盖住角色，切到慢镜头能看到边缘一闪一闪；另一处更怪，两团不同纹理的火花叠在一起，离镜头远的反而压在近的上面；还有一次程序同学把深度写入整体关掉做性能对比，石头碎片直接穿过了半透明的爆炸烟雾，前后关系彻底乱了。范围是 gsb/batch52-py-game-r-01 的 particle_batch_renderer.py，类 ParticleBatchRenderer，负责把同帧提交的粒子按材质、混合模式与纹理合并成批，排出绘制顺序并给出每个批次的深度状态。值班同学还发现，同一帧复现两次，产物目录里的批次编号每次都不一样，比对时只能靠肉眼，美术只好在编辑器里手工调顺序，运行时完全对不上。

公开接口：ParticleBatchRenderer(*, max_particles_per_batch=512, camera_position=(0.0, 0.0, 0.0))；submit(particle_id, *, material, blend, texture, position, size=1.0, depth_write=None)；remove(particle_id)；clear()；particle(particle_id)；set_camera_position(position)；camera_position()；build_batches()；draw_plan()；depth_state(batch_id)；stats()；snapshot()、restore(state)。拒绝统一抛 ParticleError(code, detail)。

故障与边界：①编号、材质、纹理必须是非空字符串，混合模式只接受 opaque、alpha、additive、multiply，尺寸为正数，位置为三个有限实数，否则报 PARTICLE_INVALID；每一次被拒绝的调用都要计入 rejected；②同编号重复提交报 PARTICLE_DUPLICATE，不许静默覆盖已有粒子；③透明混合不接受调用方指定深度写入，传布尔值报 PARTICLE_DEPTH_CONFLICT，不透明粒子显式传 False 则整批关闭深度写入；④批次键是材质、混合模式、纹理三元组，任一不同就不许合批，同材质但混合模式不同必须分开，否则一遍绘制会套错混合状态；⑤单批粒子数受 max_particles_per_batch 限制，超限报 BATCH_CAPACITY_EXCEEDED，已经提交的粒子不受影响；⑥批次编号按三元组字典序从 1 连续分配，同一粒子集合重复构建必须逐字段一致，方便两次帧数据对比；⑦不透明批内按编号升序，透明批内按到相机的欧氏距离由远及近、同距离按编号升序；⑧透明批 depth_test 为真、depth_write 恒为假，不透明批默认两者皆真，depth_state 按 batch_id、layer、depth_test、depth_write 四项返回，深度写入关闭后仍要保证不透明批次先于透明批次进入绘制序列；⑨透明粒子不能各自排完就画，跨批次合并后按相机距离全局重排，再把同批连续粒子并成一次绘制调用，排序只在透明层内部进行；⑩相机位置非法报 CAMERA_INVALID，更新后下一次构建的透明排序随之改变；⑪remove 未知编号返回 False 不抛错，clear 清空粒子但保留累计计数，stats 给出 submitted、removed、rejected、particles、batches、opaque_batches、transparent_batches；⑫快照是深拷贝，含 version、particles、camera、counters 四项，counters 只含 submitted、removed、rejected 三个非负整数，恢复前校验版本、粒子字段、相机与计数，结构不对报 SNAPSHOT_INVALID 且现有状态不动。

硬约束：submit、remove 会被渲染线程与特效线程同时调用，锁内完成校验、计数与写入，不能出现计数加了粒子却没进表；build_batches 与 draw_plan 是纯查询，重复调用不改粒子、计数与相机；恢复只做原子替换，失败时旧粒子、相机与计数必须原样可用。

验收：python3 -m pytest -q tests 的 15 条用例必须全过，不得改测试、跳过或按固定输入写死；并发提交与快照恢复自行验证；只做本地实现，交付源码与测试输出。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 图形渲染
- type: Bugfix
- module: particle_batch_renderer
- typeName: ParticleBatchRenderer
