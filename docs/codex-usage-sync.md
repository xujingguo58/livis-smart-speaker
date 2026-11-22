# Codex 余量同步设计（Mac → ESP32，BLE）

版本：v0.2｜日期：2026-11-12｜状态：固件与 Mac agent 已实现并实机验证

## 1. 目标与现状

待机第三页 "Codex 用量" 的 UI 与数据结构已完成：`livis_pages.h` 的 `LivisPageData::Quota`（`five_hour`、`weekly`，0–100 剩余百分比 + 重置时间文案）及渲染、越界回退均已实现；Mac agent 周期性获取本机 Codex 套餐余量，经 BLE 写入设备显示。该链路已实现并经过实机验证。后续拟扩展的其他信息类数据（均为定时推送、无事件驱动与设备反控）复用同一通道。

## 2. 架构

```text
┌────────────────── Mac（launchd 每 5 分钟拉起） ──────────────────┐
│ ~/.codex/auth.json（OAuth token）                                │
│   → GET https://chatgpt.com/backend-api/codex/usage（未公开接口） │
│   → 换算 5 小时 / 每周剩余百分比与重置 epoch                      │
│ agent：按 Service UUID 扫描 → 连接 → 写 JSON → 读回执 → 退出      │
└───────────────────────────── BLE ────────────────────────────────┘
                                                                 ↓ 写入
ESP32-S3：NimBLE GATT Server（常广播）→ livis_ble.h 解析
        → NVS 缓存（重启恢复）→ LivisDisplay::SetQuota → 待机页渲染
        → 超时未更新按既有语义标记 " 旧"
```

角色分工：设备做外设（GATT Server，固定间隔广播），Mac 做中央（扫描、连接、写入、断开）。Mac 做广播方在 macOS 后台受限且固件需实现中央角色，不采用。

## 3. 关键决策

- **BLE 而非 WiFi HTTP 推送：** 与 standby-pages.md "未添加对外网络接收端" 的边界一致——不开放监听端口、距离受限、可绑定鉴权；且 WiFi 断连时余量页仍可更新。
- **Mac 侧每周期拉起（launchd `StartInterval`），不做常驻进程：** 后续扩展均为信息类定时数据，无常驻才能获得的事件源与设备反控需求；无状态运行天然自愈，Mac 睡眠不堆积、唤醒后下个周期自动补推。若将来出现"变化即推"需求，中间档可用 launchd `WatchPaths` 盯 `~/.codex/` 目录变化触发；再进一步才需要常驻，届时仅改主循环与 plist，模块代码不变。
- **单特征多路复用：** 载荷自 v1 起带消息类型字段 `k`（见 §5），固件按 `k` 路由、未知类型丢弃。后续加数据源只增消息类型，不动 Service、广播与配对，旧固件遇新 agent 自动降级。这是事后最难改的一点，故从第一天带上。
- **JSON 而非二进制结构体：** 固件已有 cJSON，nRF Connect 可手写测试；Mac 侧 CB 自动协商 MTU（≥185），百字节载荷单包足够，无应用层 CRC（链路层已有校验，写用带响应模式）。
- **重置时间传 epoch，由固件格式化：** 设备经 NTP 有本地时区，避免 Mac 侧时区/文案耦合。
- **v1 对 `auth.json` 只读不刷新：** 避免与 Codex CLI 的 refresh token 轮换互相踩踏；token 过期即跳过本轮并记日志，设备保留旧值。自续期（原子写回）列为二期。

## 4. Mac 侧数据源

Codex 套餐余量（5 小时滚动窗口 + 每周窗口）**没有官方公开 API**，社区工具统一走 ChatGPT 内部接口：

- 端点：`GET https://chatgpt.com/backend-api/codex/usage`（部分版本为 `rate_limits`），返回 `rate_limits.primary / secondary`，各含 `used_percent`、`window_minutes`（300 = 5h，10080 = 周）、`reset_at`。接口未公开、结构可能变化，解析收敛在 `usage.py` 单模块，形状不符整轮跳过。
- 2026-11-12 实测响应为 `rate_limit.primary_window / secondary_window`，字段 `used_percent`、`limit_window_seconds`（18000/604800）、`reset_after_seconds`、`reset_at`；另有 `plan_type`、`credits` 等。**`reset_at` 陷阱**：服务器把它按本地墙钟当 epoch 编码（与真实 UTC epoch 差一个时区，实测差 8 小时），不能直接用；必须用 `reset_after_seconds` 加取数时刻自行计算。
- 鉴权：读 `~/.codex/auth.json`（`access_token` JWT / `refresh_token` / `account_id`），请求带 `Authorization: Bearer` 与 `chatgpt-account-id`。本机 Codex 为 ChatGPT.app 捆绑 CLI（`/Applications/ChatGPT.app/Contents/Resources/codex-cli`），agent 不依赖 CLI 本体，仅读 auth.json。
- 换算：剩余% = `100 - used_percent` 四舍五入到整数；重置时间透传 `reset_at` 的 epoch 秒。
- 安全：auth.json 含长期凭证，agent 不打印、不外发，日志仅记百分比与耗时。

## 5. BLE 协议（GATT）

自定义 128-bit Service，UUID 实现时随机生成一次、两侧同步，下为例值：

| 项 | UUID（例） | 属性 | 说明 |
|---|---|---|---|
| Service | `e5a10000-c6d2-4b3a-9f0e-5a1ec0ffee01` | — | 广播携带，Mac 仅按此扫描 |
| Quota | `...0001` | Write + Write No Rsp，`max_len 200`，要求加密 | 写入消息 JSON，带响应写成功后才算送达 |
| Status | `...0002` | Read | 设备返回 `{"updated":<epoch>,"fw":"..."}`，调试与联调用 |

Quota 消息 v1：

```json
{"k":"quota","v":1,"t":1731418000,"f":62,"w":83,"fr":1731420000,"wr":1731902400}
```

`t` 发送时刻、`f`/`w` 5 小时与每周剩余百分比（0–100）、`fr`/`wr` 重置 epoch 秒；固件忽略未知字段，百分比越界按既有 `SetQuota` 逻辑回退 `--`。设备名 `Livis-XXXX`（MAC 尾字节）。

安全：NimBLE 开 bonding（LE Secure Connections，just-works），Quota 特征要求加密后可写；首次配对窗口理论上可被近处设备抢占，纯展示数据可接受，收紧手段（静态 PIN）列为二期。bond 存设备 NVS，常规 `idf.py flash` 不擦除，重刷不断链。密钥分发必须同时含 ENC 与 ID（IRK/身份地址）：macOS 中央用轮换私有地址（RPA）重连，只换 LTK 时设备无法把新地址解析到旧 bond，第二次连接起即报 CBError 14（实测踩坑）。

**时间域约定**：载荷 `t/fr/wr` 一律为真实 UTC epoch。设备侧系统时钟是"服务器 UTC + 时区偏移后当 UTC 用"（`ota.cc` 的配网/校时逻辑，全程未设 TZ），因此固件用 `设备当前时间 − t` 推出偏移，把所有载荷时间换算到设备时钟域后再渲染与做陈旧判断；这样 Mac 换时区也能自动正确，顺带修复了"陈旧检查恒差一个时区"的隐患。

## 6. 固件侧改动（fork 子模块内）

实施前状态：当时 `sdkconfig` 未启用 BT（仅 `CONFIG_ESP_COEX_ENABLED=y`），板级未使用 BluFi，无 GATT 冲突。当前 Livis 配置已启用 NimBLE；下述内容记录实现和当时的验证结果。

- **`livis_ble.h`（新建，header-only，风格对齐 `livis_feeds.h`）：** `class LivisBle { explicit LivisBle(LivisDisplay*); void Start(); }`。NimBLE 初始化与 GATT 注册、500ms 固定间隔广播（桌面供电）、写回调解析（cJSON 纯函数，含校验与 epoch → `重置 HH:MM` / `重置 周X HH:MM` 格式化）、NVS 命名空间 `livis_codex`（键 `blob` 存原始 JSON + 时间戳，开机恢复）、`esp_timer` 每 10 分钟检查最后写入，超 6 小时给更新文案追加 `" 旧"`（与天气/股票陈旧语义一致）。
- **`livis_display.h`：** 仿 `SetWeather`/`SetStocks` 增加 `SetQuota(five, weekly, updated)`，`DisplayLockGuard` 加锁；`livis_pages.h` 增加对应分项方法（现仅有 `SetData/SetWeather/SetStocks`）。
- **`lichuang_dev_board.cc`：** 在 `livis_feeds_->Start()` 旁实例化并启动。
- **sdkconfig（livis.json `sdkconfig_append`）：** `CONFIG_BT_ENABLED`、`CONFIG_BT_NIMBLE_ENABLED`、host 任务栈 5120，以及实测内存压力后的裁剪：`MAX_CONNECTIONS=1`、`ROLE_CENTRAL/OBSERVER=n`、`ATT_PREFERRED_MTU=185`、`MSYS1_BLOCK_COUNT=8`。软件共存 `ESP_COEX_SW_COEXIST_ENABLE` 在 WiFi+BT 同开时默认启用，无需显式设置。
- **主机测试：** 解析函数为纯函数，按 `firmware/tests` 现有 host-test 模式补用例（正常载荷、越界百分比、坏 JSON、未知 `k`）。

2026-11-12 实机结论：开机即在板级构造期启动 NimBLE 会压垮启动分配风暴——MQTT TLS 读缓冲分配失败（`errno=12`）后断连且不再重连，语音通道失效。两项修复后实测稳定：NimBLE **延迟 15 秒启动**（避开唤醒词模型与音频管线加载），加上述裁剪；`xiaozhi.bin` 最终 `0x30c480`，应用分区余量约 22%，稳态内部 SRAM 约 7.5–8KB（写入前后无变化），MQTT 连续观察无错误，BLE 推送与语音链路并存正常。首个固件版本曾把 UUID 中间字节对写反（`BLE_UUID128_INIT` 是 LSB-first），广播的 Service UUID 与设计不符，已修正并注明；语音会话高峰期的长时间压力测试仍建议后续补做。

## 7. Mac 侧落地（主仓库）

```text
tools/codex-ble-sync/
  usage.py        # auth.json → usage 端点 → 余量结构（唯一可能随接口变动的文件）
  transport.py    # bleak 扫描→连接→写→读 Status→退出；断连/配对丢失诊断
  sync.py         # 单周期编排；--once 手动模式，默认跑一次即退
  com.xujingguo.livis-codex-ble.plist   # launchd：StartInterval=300、RunAtLoad
```

- Python 3 + bleak，独立 venv；无状态单次运行，日志经 launchd `StandardOutPath` 落 `~/Library/Logs/livis-codex-ble.log`。常驻安装步骤（venv、终端首跑触发蓝牙授权、launchd 加载/验证/卸载）见 [tools/codex-ble-sync/README.md](../tools/codex-ble-sync/README.md)；装好后功能常驻（登录自启、每 5 分钟一轮、失败自愈），进程不驻留内存。真常驻进程（`KeepAlive` + 进程内循环）仅在将来接入事件类数据时再引入（§3 决策）。
- **蓝牙隐私权限（TCC）：** 首次须从 Terminal 手动 `sync.py --once` 触发授权弹窗，之后再加载 launchd（直接被 launchd 拉起会静默失败）。
- **bond 丢失：** 设备侧密钥不匹配时 macOS 报 CBError 14 "Peer removed pairing information"。blueutil 的 `--unpair` 为实验特性（本机实测删不掉），可靠做法是 系统设置 → 蓝牙 → Livis-xxxx → 忽略此设备，再重连即重新配对。
- 推送周期 5 分钟：5 小时窗口 1% 粒度足够；单次余量骤降最多滞后 5 分钟。

## 8. 失效与降级

| 场景 | 行为 |
|---|---|
| Mac 睡眠 / 关机 | 无推送；设备 6 小时后标记 " 旧"，数值保留 |
| ESP32 重启 | NVS 恢复上次值与时间戳，超龄同样标 " 旧" |
| usage 接口 401 / 结构变化 | agent 跳过本轮并记日志；设备保留旧值。token 过期同此（v1 不自续期） |
| BLE 扫描不到 / 连接失败 | 本轮退出，launchd 下轮重试；连续失败日志计数 |
| 未知 `k` 或坏载荷 | 固件丢弃该消息，显示不变 |

## 9. 实施顺序

1. 固件先行（不依赖 Mac agent 即可验证）：sdkconfig 开 BT → `livis_ble.h` + display/pages 接线 → nRF Connect 手写 JSON 验证渲染、NVS 恢复、" 旧" 标记，并完成语音会话中写入的内存实测。
2. Mac agent：`usage.py` 先以真实响应敲定字段，再接 bleak，`sync.py --once` 跑通并完成 TCC 授权。
3. launchd 常驻观察一周：关注 token 过期频率、睡眠唤醒后的补推。
4. 二期（按需）：token 自续期（原子写回 auth.json）、静态 PIN、`k` 扩展新消息类型（如 `plan` 字段显示 plus/pro）。

提交流程遵循现有约定：固件改动先在 fork 子模块提交推送，主仓库更新引用；设计文档与 agent 代码进主仓库，密钥不入库。

## 10. 参考来源

usage 端点与响应结构来自社区逆向与 issue 实测，非官方文档，随时可能变动：

- [pi-codex-status（端点与 rate_limits 解析）](https://pi.dev/packages/pi-codex-status)
- [solvr：各 AI 提供商用量监控接口梳理](https://solvr.dev/blog/what-ai-provider-apis-actually-expose-for-usage-monitoring-claude-chatgptcodex-openrouter-groq)
- [openai/codex issue #23190（secondary 窗口真实响应片段）](https://github.com/openai/codex/issues/23190)
- [openai/codex issue #37455（rate_limits 快照字段）](https://github.com/openai/codex/issues/37455)
- codex-rs `token_data.rs`（auth.json 的 JWT 与 plan 字段结构）
