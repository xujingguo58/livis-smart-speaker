# 理想同学桌面语音助手

项目需求与路线见 [需求文档](docs/requirements.md)。第一阶段使用已购立创派 S3 套件和小智官方公版服务，先验证原版语音交互。

本机工具链位置、国内下载源、编译步骤及设备验证状态见[固件构建环境与操作记录](docs/build-baseline.md)。

三页待机界面、按键行为及数据接口见[待机页面与数据接口](docs/standby-pages.md)。Codex 余量经 BLE 由 Mac 周期推送，固件和 Mac agent 已实现并完成过实机验证，详见[Codex 余量同步设计](docs/codex-usage-sync.md)。

固件以 Git 子模块管理，来源为 [个人 Fork](https://github.com/xujingguo58/xiaozhi-esp32)，基于上游正式版 v2.5.2（`49b4380b3faa0ceadd28a3e78aaf0f311c46c57e`）继续开发；实际版本由子模块提交记录。正式发布不代表已验证套件兼容；必须确认具体板卡和固件配置后再构建或刷写。Fork 目前没有 v2.5.2 标签；子模块记录具体提交而非跟踪标签。

克隆主仓库后执行 `git submodule update --init --recursive`。固件的修改提交在子模块仓库中，主仓库记录子模块提交；文档与设计资料保存在主仓库。未来同步上游时先在固件仓库测试，再更新主仓库引用。

米家设备控制与室内环境数据由本机 Docker 服务提供，理想汽车 MCP 接入也使用该服务；部署和车辆验证说明见[米家与理想汽车服务](tools/livis-indoor-api/README.md)。Wi-Fi 密码、设备凭据及 API 密钥不得提交。

3D 结构外壳（V3.5 定型版）位于 [mechanical/当前定型/](mechanical/当前定型/README.md)，包含整机装配 `.FCStd`、一键重建宏、全套 13 件 Bambu Lab A1 打印包（`.3mf`）、单件 STL 以及配件与帽布模板；历史迭代与只读上游依赖收拢在 `mechanical/归档/`。
