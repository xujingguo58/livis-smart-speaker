# codex-ble-sync

Mac 侧 Codex 余量同步 agent（[设计文档](../../docs/codex-usage-sync.md)）。每次周期由 launchd 拉起，读取 `~/.codex/auth.json`，请求 ChatGPT 后端的用量接口，经 BLE 写入设备后退出。无状态、跑完即退。

## 安装

```sh
cd tools/codex-ble-sync
python3 -m venv .venv                 # 需 Python 3.9+，macOS 自带亦可
.venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple bleak

# 首次必须从终端手动跑一次，触发 macOS 蓝牙隐私授权（TCC）弹窗；
# 直接被 launchd 拉起会静默失败
.venv/bin/python sync.py --once

cp com.xujingguo.livis-codex-ble.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.xujingguo.livis-codex-ble.plist
```

日志在 `~/Library/Logs/livis-codex-ble.log`。退出码：0 已推送，1 跳过本轮（token 过期、接口异常），2 传输失败（下轮重试）。

## 已知事项

- **token 过期**：`auth.json` 的 access token 数小时过期，Codex CLI 运行时会自动刷新。agent 只读不刷新（设计 §3）；发现过期就跳过本轮，运行一次 codex 即恢复。
- **设备重刷后配不上**：macOS 缓存旧 bond 会报 CBError 14 "Peer removed pairing information"。在 系统设置 → 蓝牙 → Livis-xxxx → 忽略此设备 后重连即重新配对（blueutil 的 `--unpair` 是实验特性，本机实测删不掉）。
- **接口无公开文档**：全部解析收敛在 `usage.py`；服务器返回的 `reset_at` 是本地墙钟当 epoch（差一个时区），因此用 `reset_after_seconds` 自行计算，勿改回 `reset_at`。
- auth.json 含长期凭证：不打印、不外发，日志只有百分比与耗时。
