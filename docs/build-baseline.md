# 固件构建环境与操作记录

更新时间：2026-11-11。本文供后续开发者和 Agent 复用；绝对路径适用于当前 Mac，换电脑或移动项目后需要重新配置。

## 已验证的版本与板型

- 项目根目录：`/Users/xujingguo/workspace/01code/speaker`。
- 固件子模块：`firmware/xiaozhi-esp32`，来源为 `https://github.com/xujingguo58/xiaozhi-esp32.git`，基线是官方 v2.5.2 对应提交 `49b4380b3faa0ceadd28a3e78aaf0f311c46c57e`。
- ESP-IDF：v6.1，提交 `fff9895c82d744c7237be8847347bdd1b07c6643`；当前固件基线要求至少 v6.0.1，不能用本机已有的 5.5 代替。
- 构建板型：上游 `lckfb/szpi-esp32s3`，变体 `lichuang-dev`，目标 `esp32s3`。本次配置启用了设备 AEC、16 MB Flash。
- 当前实物已通过串口识别为 ESP32-S3 revision v0.2、16 MB Flash、8 MB PSRAM；屏幕与音频外设是否完全匹配该板型配置仍需实机验证。

## 本机工具与文件位置

以下均位于项目根目录的 `.toolchains/`；该目录已被 Git 忽略，不会随仓库克隆，也不覆盖用户原有的 ESP-IDF。清理或迁移前请确认是否还需要这些文件。

| 路径 | 用途 |
|---|---|
| `.toolchains/official/esp-idf-v6.1/` | 本次构建实际使用的 ESP-IDF 6.1，环境入口为其中的 `export.sh`。 |
| `.toolchains/espressif-v6.1/` | 本项目独立安装的 ESP32-S3 编译工具、下载缓存及 Python 环境。 |
| `.toolchains/espressif-v6.1/python_env/idf6.1_py3.14_env/bin/python` | 本次 IDF Python 环境，也包含 esptool。 |
| `.toolchains/esp-idf-v6.1-official.zip` | 从乐鑫国内下载站取得的官方 ESP-IDF v6.1 完整源码包。 |
| `.toolchains/esp-idf-v6.1/` | 通过国内 Git 镜像获取的另一份源码；**不是本次构建使用的目录**。 |
| `.toolchains/idf-export.log`、`.toolchains/build.log` | 当次环境加载与构建日志，后续重定向可能覆盖。 |
| `firmware/xiaozhi-esp32/build/` | 被固件项目忽略的构建输出，含 `xiaozhi.bin`、`merged-binary.bin` 和 `flash_args`。 |

本机使用 `/opt/homebrew/bin/python3`（Python 3.14.3）、Homebrew 的 CMake 和 Ninja。系统默认 Python 3.9 不满足 ESP-IDF 6.1 安装器的 Python 3.10+ 要求。

## 加载环境并编译

在项目根目录运行以下命令。每个新终端都需要加载环境；`IDF_TOOLS_PATH` 应指向项目内独立工具目录。

```bash
cd /Users/xujingguo/workspace/01code/speaker
export PATH="/opt/homebrew/bin:$PATH"
export IDF_TOOLS_PATH="$PWD/.toolchains/espressif-v6.1"
export IDF_GITHUB_ASSETS=dl.espressif.cn/github_assets
export IDF_COMPONENT_STORAGE_URL=https://components-file.espressif.cn
export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
source .toolchains/official/esp-idf-v6.1/export.sh
idf.py --version
cd firmware/xiaozhi-esp32
python scripts/build.py lckfb/szpi-esp32s3 --name lichuang-dev
```

组件由上游构建脚本和 ESP-IDF 组件管理器解析；首次下载需要联网。固件仓库自己的 `AGENTS.md` 要求不要手动编辑 `build/`、`managed_components/`、`sdkconfig*` 等生成文件。更改板型或构建参数前应阅读固件仓库说明。

## 国内安装来源

本次安装使用乐鑫官方完整包：`https://dl.espressif.cn/github_assets/espressif/esp-idf/releases/download/v6.1/esp-idf-v6.1.zip`，解压到 `.toolchains/official/`。之后从项目根目录使用如下命令安装 ESP32-S3 工具；只在当前命令设置国内源和独立工具路径：

```bash
PATH="/opt/homebrew/bin:$PATH" \
IDF_TOOLS_PATH="$PWD/.toolchains/espressif-v6.1" \
IDF_GITHUB_ASSETS=dl.espressif.cn/github_assets \
PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  .toolchains/official/esp-idf-v6.1/install.sh esp32s3
```

`IDF_COMPONENT_STORAGE_URL=https://components-file.espressif.cn` 用于构建时加速组件获取，参考[乐鑫组件管理器配置说明](https://docs.espressif.com/projects/idf-component-manager/en/latest/use/how_to_configuration.html)。不要为此修改用户的全局 Git 或 Python 配置。国内源码镜像 v6.1 标签曾与官方 GitHub 标签核对一致，但单独克隆的源码缺少完整子模块，故本次实际使用官方完整包。

## 本次结果与设备状态

- 使用 `main/boards/lckfb/szpi-esp32s3/livis.json` 以中文 MultiNet 7 识别 `li wei si`，显示 `Livis`，当前阈值 15%。文件由 `config-livis.json` 改名，避免与上游板型配置扫描冲突。使用 `python scripts/build.py lckfb/szpi-esp32s3 --config livis.json --name lichuang-dev` 构建。15% 版本已写入并校验；原“你好小智”不是此版本的主要唤醒方式。
- 2026-11-11 构建成功；`xiaozhi.bin` 大小 `0x2b9bd0` 字节，最小应用分区剩余 `0x136430` 字节（31%）。
- 已按上游生成的 `build/flash_args` 将固件写入设备，写入校验通过并重启。串口当时为 `/dev/cu.usbmodem12301`，重新连接后名称可能变化。
- 重启后短时监听串口未收到输出；**尚未确认程序、显示、音频、联网或官方公版服务正常运行**。先查看屏幕及设备状态并进一步诊断。
- 本次解析的第三方组件版本及构建环境未整理成独立锁定方案，后续重新解析可能产生不同结果；需在长期复现前进一步固定和验证。
- 2026-11-12 在 `livis.json` 追加 `CONFIG_BT_ENABLED`/`CONFIG_BT_NIMBLE_ENABLED`（NimBLE host 任务栈 5120）后构建成功；`xiaozhi.bin` 为 `0x30f480` 字节，最小应用分区剩余约 0xe0b80 字节（22%）。软件共存 `CONFIG_ESP_COEX_SW_COEXIST_ENABLE` 在 Wi-Fi 与 BT 同开时默认启用。该版本尚未刷写设备，BLE 内存占用与语音会话共存待实机验证。

刷写会改变设备上的固件和分区数据，应根据用户当前任务、实际板型及备份需要决定；本记录不是后续自动刷写的授权。
