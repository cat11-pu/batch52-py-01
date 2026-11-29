# Dynamic Resolution Governor 改动说明

## 改动范围

- 文件：`dynamic_resolution_governor.py`
- 类：`DynamicResolutionGovernor`
- 保持公开 API、`GovernorDecision` 与 `DynamicResolutionError` 契约不变。

## 行为修复

- 降档要求连续 `downgrade_frames` 个有效样本超过预算；升档要求连续
  `upgrade_frames` 个有效样本处于预算内；方向切换时另一方向的连续计数清零。
- 缩放档位只通过 `scales` 下标推进，每次最多移动一档，并在表首/表尾饱和，
  长时间运行不会产生表外缩放。
- 渲染尺寸使用 `floor(native_size * current_scale)` 且至少为 1 像素；
  UI 尺寸始终等于原生输出尺寸。
- 输出尺寸真正变化时更新原生尺寸并清零过载/欠载连续计数；重复设置相同尺寸
  是幂等操作，不打断已有判定。缩放真正变化时清空时域历史并累计 `resets`。
- `is_loading=True` 的有效样本返回 `sample_used=False`，不增加样本数、历史帧数
  或连续计数，也不触发升降档；非法 GPU 样本仍抛 `DR_INVALID_SAMPLE`。
- 构造与预算更新校验目标帧时间、档位表、帧阈值；尺寸入口校验正整数尺寸。
  错误码分别为 `DR_INVALID_CONFIG`、`DR_INVALID_SIZE`。
- 快照包含档位、连续计数、历史帧数、原生尺寸、目标帧时间及统计数据。
  `restore` 先完整校验再一次性提交，非法结构抛 `DR_SNAPSHOT_INVALID` 且不改状态。

## 并发与恢复

- 所有状态读写、判定推进、尺寸/预算更新和快照恢复共享同一把 `RLock`。
- 单次 `submit_frame` 在锁内完成分类、计数、档位、历史和统计的全部更新，
  查询不会观察到半次升降档。
- 快照恢复会同时还原档位、连续计数、历史帧数、原生尺寸、目标帧时间与统计，
  恢复后可继续按原状态推进。

## 验证

```text
$ PYTHONPATH=/home/cat/.pylibs python3 -m pytest -q tests
...............                                                          [100%]
15 passed in 0.01s

$ python3 artifacts/verify_dynamic_resolution.py
concurrency: OK samples=4000 level=5 downgrades=5 resets=5
restart restore: OK snapshot=identical level=1->0 history=3->0 target=17.5 native=1920x1080 samples=7
branch checks: OK loading/output/table-bound/snapshot-transaction
```

另外执行了本地边界脚本，覆盖加载样本忽略、方向翻转、重复尺寸幂等、
最小 1 像素和非法快照事务性；8 路并发提交 8000 帧期间持续查询快照，
未观察到方向计数冲突、表外档位或不一致统计。
