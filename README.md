# batch52-py-game-a-15

## 题面

键位设置页这周连着收到两条投诉：一个玩家想给键盘和手柄各配一套，保存键盘的 Ctrl+S 时被提示与 S 冲突，可这两个键位本来就该分给不同动作；另一个玩家在云端同步之后，自己手动清空的几个绑定又被恢复成默认值，进游戏乱按技能。改动落在 gsb/batch52-py-game-a-15 的 keybind_profile_store.py，对外类是 KeybindProfileStore。

每个动作在键盘和手柄上各可以有一套绑定，设备之间互不影响；绑定用有序键位元组表示，修饰键按 ctrl、alt、shift、meta 的固定次序排在前面，主键放在最后，比较前统一转小写。冲突只在同一设备内判定：只有归一化之后完全相同的组合才算冲突，组合键与单键可以共存。档案按设备维护单调递增的版本号，云端同步按版本裁决，版本更高的一方生效。

公开接口保持现有签名：KeybindProfileStore(*, defaults=None, actions=None, devices=("keyboard", "gamepad"), version_start=1)；normalize_combo(combo)；bind(device, action, combo) 返回新版本号；unbind(device, action)；binding_of(device, action)；effective_binding(device, action)；bindings(device)；detect_conflict(device, combo, *, exclude_action=None)；version_of(device)；merge(device, remote) 返回 MergeResult；reset_to_defaults(device)；devices()；snapshot() 与 restore(state)。DeviceProfile 携带 device、version、bindings；MergeResult 携带 applied、version、adopted。

要修的行为如下。一、未知设备抛 UNKNOWN_DEVICE，未知动作抛 UNKNOWN_ACTION，构造时设备或动作集合为空抛 INVALID_CONFIG。二、空组合、只有修饰键、含两个主键的组合都抛 INVALID_COMBO。三、冲突判定必须比较完整组合：Ctrl+S 与 S 分别绑到两个动作是合法共存，只有归一化后完全相同的组合才算冲突；按主键 S 判冲突会拒绝合法保存，这是本期工单的主因。四、冲突时抛 CONFLICT，detail 带上肇事的动作名，版本号不变、绑定不落库。五、手柄摇杆方向与键盘按键不能共用同一键码空间做跨设备判定，一台设备内的拒绝不得影响另一台设备已保存的内容。六、binding_of 对从未设置过的动作返回 None，对显式清空的动作返回空元组；effective_binding 对从未设置的动作回退到默认档案。七、每次成功的 bind 或 unbind 让该设备版本号加一，失败不加。八、设备版本互相独立，键盘连改两次不影响手柄版本。九、merge 只在远端版本严格更高时采纳，采纳后版本号等于远端版本，远端未覆盖的动作按未设置处理；版本相同或更低一律忽略并返回 applied 为假。十、reset_to_defaults 要保留玩家显式清空的空绑定，不能把空绑定当成未设置而恢复成默认键位，否则会抹掉玩家意图。十一、merge 传入错设备或结构非法的档案抛 DEVICE_MISMATCH 或 INVALID_PROFILE，当前档案不变。十二、快照要覆盖每台设备的版本与绑定，恢复后行为与未中断时一致，非法结构抛 SNAPSHOT_INVALID 且不改原状态。

硬约束：同一设备的保存要串行，版本号单调递增、不得跳号，并发保存同一设备时不能出现两个动作共用同一组合；不同设备之间互不阻塞。冲突检测要遍历排序后的动作集合，同一输入重复检测结果必须一致，不得依赖字典遍历顺序。快照要能在重启后完整还原版本与绑定。设备与动作集合是固定边界，任何路径都不得突破。验收按 python3 -m pytest -q tests 执行，15 条必须全过，不得改测试、跳过或按固定输入写死；并发保存与重启恢复自行验证；只做本地实现。

## 运行方式

```bash
python3 -m pytest -q tests
```

## 平台字段

- domain: 游戏、图形与多媒体
- sub: 游戏开发
- type: Bugfix
- module: keybind_profile_store
- typeName: KeybindProfileStore
