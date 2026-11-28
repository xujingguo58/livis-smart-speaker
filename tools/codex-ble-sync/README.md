# codex-ble-sync

Mac 侧 Codex 余量同步 agent（[设计文档](../../docs/codex-usage-sync.md)）。每次周期由 launchd 拉起，读取 `~/.codex/auth.json`，请求 ChatGPT 后端的用量接口，经 BLE 写入设备后退出。无状态、跑完即退。

默认目标仍是原立创派 S3，现有 launchd 配置不变。2.1 英寸 HL 圆屏板使用独立的 BLE 服务；首次单独测试可运行 `.venv/bin/python sync.py --once --device hl`。两块板同时开机时，默认同步不会误连到 HL 板；如果需要定期同步两块板，HL 需要单独配置调度。

## 安装（常驻运行）

launchd 周期拉起模式下，**功能是常驻的**：装机一次，开机登录自动运行、每 5 分钟同步一轮、失败下轮自愈，进程本身不驻留内存（设计文档 §3 的决策：信息类数据无需真常驻进程）。

```sh
# 1. 一次性准备虚拟环境（Python 3.9+，macOS 自带亦可）
cd tools/codex-ble-sync
python3 -m venv .venv
.venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple bleak

# 2. 必须先从终端手动跑一次：首次使用蓝牙会弹隐私授权（TCC），
#    直接被 launchd 拉起拿不到授权会静默失败
.venv/bin/python sync.py --once

# 3. 安装 LaunchAgent（plist 已配 RunAtLoad=登录即跑、StartInterval=300）
cp com.xujingguo.livis-codex-ble.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.xujingguo.livis-codex-ble.plist
```

验证与排查：

```sh
launchctl list | grep livis-codex-ble          # 运行状态与最近退出码（0 成功/1 跳过/2 重试）
tail -f ~/Library/Logs/livis-codex-ble.log     # 每轮一条 fetched/pushed 日志
launchctl kickstart -k gui/$(id -u)/com.xujingguo.livis-codex-ble   # 不等周期，立即触发一轮
```

停用与卸载：

```sh
launchctl unload ~/Library/LaunchAgents/com.xujingguo.livis-codex-ble.plist
rm ~/Library/LaunchAgents/com.xujingguo.livis-codex-ble.plist
```

若将来接入事件类数据（变化即推、设备反控），再升级为真常驻进程（进程内循环 + plist 改 `KeepAlive`）；当前场景周期拉起即可，无需改动。

## 已知事项

- **token 过期**：`auth.json` 的 access token 数小时过期，Codex CLI 运行时会自动刷新。agent 只读不刷新（设计 §3）；发现过期就跳过本轮，运行一次 codex 即恢复。
- **设备重刷后配不上**：macOS 缓存旧 bond 会报 CBError 14 "Peer removed pairing information"。在 系统设置 → 蓝牙 → Livis-xxxx → 忽略此设备 后重连即重新配对（blueutil 的 `--unpair` 是实验特性，本机实测删不掉）。
- **接口无公开文档**：全部解析收敛在 `usage.py`；服务器返回的 `reset_at` 是本地墙钟当 epoch（差一个时区），因此用 `reset_after_seconds` 自行计算，勿改回 `reset_at`。
- auth.json 含长期凭证：不打印、不外发，日志只有百分比与耗时。
