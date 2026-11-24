# Livis 米家服务

一个 Docker 容器运行三个进程：米家环境 API、Cloudflare Tunnel 连接器、小智 MCP 连接器。当前已经在 Mac + OrbStack、ESP32 和米家设备上联调；飞牛 NAS 的安装、扫码登录、重启恢复和网络权限尚未实测。

```text
ESP32 ── HTTPS + 环境 API 令牌 ──> Cloudflare Tunnel ──> 环境 API ──> 米家云
小智官服 <──────────── WSS ────────────> MCP 连接器 ────────────> 米家云
```

两条链路使用不同的连接和凭据。MCP 提供设备查询、属性读取/设置、场景和设备动作；环境 API 只提供读取。两者使用同一米家授权文件，通过文件锁协调访问。容器不发布宿主机端口；但宿主机管理员和同 Docker 网络中的容器仍可能访问 API，因此仍需要 API 令牌。

## 理想汽车 MCP

本服务也可通过**同一个小智 MCP 接入点**查询和控制理想汽车，不需要安装 Home Assistant，也不需要修改 ESP32 固件。当前只支持非理想 ONE 车型，使用理想汽车小号登录；小号需在理想 App 中获得相应车辆权限。具体功能还取决于车型、账号授权和理想云的实际返回。协议提取来源、设计和验收范围见[理想汽车 MCP 设计](../../docs/lixiang-mcp.md)。

首次部署时，在运行 systemd 的服务器上以 root 在本目录执行 `bash setup-lixiang-key.sh`，生成主机加密密钥并启用开机解密服务。默认容器用户为 UID/GID 1000；修改用户时也需相应修改 `livis-key.service` 中的属主。`/run/livis-indoor-api` 为临时运行目录，Compose 只读挂载它。完成准备后，首次使用或需要更换账号时执行：

```sh
export LIVIS_UID=1000 LIVIS_GID=1000
docker compose stop
docker compose run --rm --no-deps --entrypoint python livis-indoor /app/lixiang_login.py
docker compose up -d --no-build
```

终端依次提示输入**小号**手机号和密码；密码输入时不会显示，也不要放进命令参数或聊天。如果理想要求验证，终端会显示理想官方登录地址：在自己的浏览器打开它，完成滑块和短信验证，再回终端按 Enter。验证码只在理想页面输入。账号下有多辆车时按提示选择一辆。登录失败或取消后也可执行最后一条命令恢复原服务；不要反复尝试被限流的登录。

登录成功后，`data/lixiang-auth.json` 以 AES-256-GCM 加密保存小号密码、会话、令牌和车辆信息，权限为 `0600`，以便会话失效时自动重新登录。应用密钥由 `systemd-creds` 用本机 host 密钥加密保存，运行时解密到 `/run`。宿主机 root 和 Docker 管理员仍可读取运行中的凭据；备份也应妥善保护。密钥丢失、更换主机或重装系统后需重新配置密钥并重新登录；不会自动读取旧版明文授权文件。若不再使用理想功能，先停止服务，再自行删除授权文件；之后理想工具会提示尚未配置，米家功能仍可使用。已有文件只有在新登录和车辆选择均成功后才会替换。

没有 TPM 时，systemd 的 host 根密钥本身受宿主机 root 权限保护，但可能明文存放于未加密的磁盘（通常为 `/var/lib/systemd/credential.secret`）。因此拿到完整磁盘或 root 权限的人可能解密授权文件；对这类威胁需另行配置硬件密钥、外部密钥服务或磁盘加密。

可对小智说「查一下车的电量和续航」「车门和车窗关好了吗」或「把车内空调打开并设为 23 度」。车辆 MCP 提供概况、门窗、空调、胎压和充电状态查询，以及空调、座椅加热/通风、方向盘加热和空调快捷功能。车锁、车窗、尾门和寻车控制不向 MCP 注册。哨兵模式的上游控制通道尚未验证可用，暂不提供。不同车型未必支持所有功能，服务端拒绝或数据未上报时会如实返回。

车辆概况的纯电续航和燃油续航使用 WLTC 口径；`reported_at` 是车辆上报时间，可能早于查询时间。

`GET /v1/vehicle` 与室内 API 使用相同 Bearer 令牌，只读返回 WLTC 续航、电量、车锁、车内温度及空调状态，不返回 VIN 或账号凭据。响应包含 `read_at` 和每个字段的 `reported_at`；服务对成功结果缓存 60 秒，未登录或无法读取时返回 503。持有该令牌即可读取室内与车辆数据，须保护好令牌；此接口不支持控制车辆。

车控结果分为**已下发、执行中、执行成功、失败和未知**。已下发不表示车辆已执行；遇到超时或未知结果，应查询操作结果或车辆状态，不要直接重复下发。操作记录在本地内存保留 30 分钟，MCP 连接重启后无法继续按记录查询，应直接查车辆状态。空调打开时如果未指定温度，服务会先读取车辆当前设定温度；读不到时要求指定温度。

尚未登录时，理想工具会提示先登录，不影响已有米家工具和室内环境 API。现有部署已验证小号登录和车辆只读状态查询；真实车辆控制动作仍需实测。

## 准备工作

- Docker 和 Docker Compose 插件；NAS 需要有可写的持久目录，并能访问米家云、MIoT 规格服务、小智官服、Docker 镜像仓库和 Python 包源。NAS 需要能通过出站 UDP 或 TCP 7844 连接 Cloudflare Tunnel；客户端通过 HTTPS 访问 Cloudflare。国内网络和 DNS 的实际可用性需实测。
- Cloudflare 已创建 Tunnel，Published application 的主机名指向它，Service 类型选 **HTTP**，地址填 `livis-indoor:18761`。这是容器内访问，ESP32 到 Cloudflare 仍使用 HTTPS。
- 小智智能体的 MCP 接入点完整 `wss://` 地址。它包含凭据，不能公开。
- 米家账号和米家 App，用于首次扫码或重新授权。

当前 Dockerfile 按版本 + SHA256 固定三个架构（amd64/arm64/armv7）的 `cloudflared` 官方二进制，米家库及主要 MCP 依赖在构建阶段先落成 wheel 再离线安装；Python 基础镜像及其他间接依赖仍未完全锁定。**构建前需先运行 `python vendor_cloudflared.py`** 将二进制填充到 `vendor/`（该目录被 Git 忽略；下载需访问 GitHub，必要时设置 `https_proxy` 环境变量）。armv7（32 位，如 Orange Pi PC）上 `pillow`、`pycryptodome` 没有现成 wheel，会在构建阶段源码编译，交叉构建耗时明显更长。构建默认使用清华 PyPI 镜像，可通过 `LIVIS_PIP_INDEX_URL` 覆盖；armv7 需要安装编译工具链时，可通过 `APT_MIRROR` 指定 Debian 镜像站（如 `mirrors.tuna.tsinghua.edu.cn`）加速。

## NAS 首次部署

将本目录的代码、`Dockerfile` 和 `compose.yaml` 放到 NAS 的持久目录。以下命令在该目录执行。`data/`、`secrets/` 是私有运行数据，已被 `.gitignore` 和 `.dockerignore` 排除，不要打包进镜像或提交仓库。

1. 创建目录并设置运行用户。此示例使用当前终端用户；运行容器的 UID/GID 必须能读写数据目录、读取两个密钥文件。NAS 上若使用专用用户，请改成对应 UID/GID，并自行确保目录属主和权限正确。

   ```sh
   umask 077
   mkdir -p data secrets
   chmod 700 data secrets
   export LIVIS_UID=$(id -u) LIVIS_GID=$(id -g)
   ```

   每次在新终端运行会重建容器的 Compose 命令前，都要重新设置这两个变量；也可以在 NAS 的容器管理界面持久配置。没有设置时，Compose 默认使用 UID/GID `1000:1000`。

2. 通过 NAS 本地安全方式创建以下**单行文件**，内容不要粘贴到聊天、命令行参数或日志。可以在 NAS 终端使用编辑器创建；确保每个文件都可由容器运行用户读取，且不可被其他普通用户读取：

   | 文件 | 内容 |
   |---|---|
   | `secrets/tunnel_token` | Cloudflare Tunnel 的完整连接器令牌 |
   | `secrets/mcp_endpoint` | 小智 MCP 的完整 `wss://...` 接入点，含其令牌 |

   ```sh
   chmod 600 secrets/tunnel_token secrets/mcp_endpoint
   ```

   两个文件都必须存在，即便只运行下面的临时扫码容器，因为当前 Compose 会挂载两个 secret。环境 API 使用的是第三个、单独的令牌，见后文。Docker 管理员仍可以访问挂载的密钥。

3. 构建镜像并扫码登录。二维码会显示在终端；使用米家 App 扫码确认。`docker compose run` 启动的是一次性容器，退出后授权文件保存在 `data/`。

   ```sh
   docker compose build
   docker compose run --rm --no-deps --entrypoint mijiaAPI \
     livis-indoor login -p /data/mijia-test-auth.json
   ```

   如果该文件里已经有有效认证，库可能直接复用或刷新，不一定再次显示二维码。切勿同时让正在运行的服务和扫码命令写入同一授权文件。NAS 的终端二维码显示和认证持久化仍需实测。

4. 启动并查看状态：

   ```sh
   docker compose up -d
   docker compose ps
   docker compose logs --tail=80
   ```

   API 首次启动会在 `data/indoor-api-token` 生成随机令牌；同时会自动发现设备，不需要手工编写来源列表。日志中 `Livis indoor API listening` 表示 API 已启动，`XiaoZhi MCP connected` 表示小智 WSS 已连接，Tunnel 日志的 `Registered tunnel connection` 表示连接器已连上 Cloudflare。连接成功仍需通过实际请求确认服务可用。MCP 工具失败时会输出不含设备名称、参数和异常内容的类型化诊断；排障时不要公开完整日志或密钥。

容器内三个主进程中任一进程意外退出，监督进程会退出，由 Docker `unless-stopped` 策略重启整个容器。MCP 连接断开时会自动退避重试，稳定连接至少 60 秒后重置重试间隔。连接存活和 NAS 开机恢复仍需要在目标 NAS 验证。米家云请求默认连接超时 5 秒、单次读取超时 8 秒；共享凭据锁最多等待 5 秒，MCP 工具调用超时 35 秒。读写超时不是总时限：DNS 和持续有数据到达的慢响应仍可能延长操作。设备控制超时后应查询状态，不能认定设备未执行。规格发现期间不占用凭据锁。FastMCP 的新缓存写入容器临时目录；原 `data/.local/share/fastmcp/` 若存在，仅为旧缓存。

米家 MCP 工具调用通过**常驻会话**执行：每条小智 WSS 连接维护一个米家 MCP 服务子进程，所有工具调用复用同一会话，不再每次调用重新启动进程（在 Orange Pi PC 2 等慢 CPU 上单次冷启动约 10 秒，常驻后仅 WSS 重连时支付一次）。米家子进程是纯请求驱动的，自身不持有凭据锁；bridge 在**每次工具调用的持续期间**持有和释放共享文件锁，与环境 API 采集的互斥语义与逐调用进程方案逐条等价。调用失败或超时会销毁会话（下次调用重建），工具不会被自动重试执行，因此控制类操作不会重复下发；锁等待超时会以 `LIVIS_MCP lock_timeout` 类型化诊断输出。

## 从 Mac 迁移现有部署

1. 在 Mac 上进入此目录，先运行 `docker compose stop`，防止两个 MCP 连接器和米家进程同时使用同一套凭据；迁移期间语音控制和环境读取会中断。
2. 将代码和需要保留的私有文件通过可信方式复制到 NAS：`secrets/tunnel_token`、`secrets/mcp_endpoint`、`data/indoor-api-token`，以及可选的 `data/indoor-sources.json`。米家授权可复制 `data/mijia-test-auth.json`，也可在 NAS 上按上面的方法重新扫码。理想汽车授权密钥绑定原主机，新主机应初始化密钥并重新登录。不要复制临时锁文件或规格缓存作为必要条件。
3. 检查 NAS 上文件属主、权限及目录挂载，构建并启动。Tunnel 的 Published application 继续使用 `http://livis-indoor:18761`；它是 Docker Compose 服务名，不能写成 NAS 的 `localhost` 或 HTTPS。
4. 根据下文验证 HTTPS、设备列表和小智语音控制；NAS 运行稳定后再处理 Mac 上的旧数据。

保留现有公网域名和 `data/indoor-api-token` 时，ESP32 的环境读取地址和令牌不需要改变。**ESP32 的 URL 和 API 令牌通过编译选项注入固件**；若改变域名或 API 令牌，仍需重新编译并烧录。

## ESP32 编译配置

ESP32 的室内 API 地址、令牌和刷新周期分别由 `CONFIG_LIVIS_INDOOR_URL`、`CONFIG_LIVIS_INDOOR_TOKEN`、`CONFIG_LIVIS_INDOOR_INTERVAL_SECONDS` 控制。空地址或空令牌会停用读取；地址必须为 HTTPS。刷新周期为 60–3600 秒，默认 120 秒。设置仅在编译时生效，不提供设备上的运行时修改界面。

在项目根目录加载 ESP-IDF 6.1 环境后，可以使用构建脚本从私有文件读取令牌；示例域名需要替换为实际域名：

```sh
python tools/livis-indoor-api/build_firmware.py \
  --url https://your-indoor.example.com/v1/indoor \
  --token-file tools/livis-indoor-api/data/indoor-api-token \
  --interval 120
```

`--token-file` 和 `--interval` 可省略，默认使用本机数据目录中的 API 令牌和 120 秒。脚本调用 ESP-IDF 项目的 `scripts/build.py`，临时生成被 Git 忽略的板型配置，并在正常退出时删除；如果异常中断残留 `livis-private.json`，检查后再删除。地址不允许包含用户凭据、查询参数或片段，令牌不会作为命令行参数传递，脚本会遮蔽构建输出中的令牌。

**构建产物仍包含令牌**：包括固件二进制、ELF、`sdkconfig`、`sdkconfig.old`、`build/` 中生成的配置与中间文件；不要提交、上传或分发。设备 Flash 若未加密，持有设备的人也可能提取令牌。其他方式直接运行 `scripts/build.py` 时，它可能打印包含令牌的构建选项，请勿在公开终端或日志中使用私有配置。固件构建和烧录环境可参考项目的 `docs/build-baseline.md`；烧录时不要擦除 NVS/Wi-Fi 配置。

## 验证

以下示例从容器发起公网 HTTPS 请求，不会输出令牌；将 `url` 改为实际的 Cloudflare 域名：

```sh
docker compose exec -T livis-indoor python - <<'PY'
import json, urllib.request, urllib.error
url = 'https://your-indoor.example.com/v1/indoor'
token = open('/data/indoor-api-token').read().strip()
for label, credential in [('无令牌', None), ('错误令牌', 'invalid'), ('正确令牌', token)]:
    headers = {'User-Agent': 'LivisDesktop/0.1'}
    if credential:
        headers['Authorization'] = 'Bearer ' + credential
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as response:
            data = json.load(response)
            print(label, response.status, '状态', data.get('status'), '在线来源', data.get('sources_configured'))
    except urllib.error.HTTPError as error:
        print(label, error.code)
    except Exception as error:
        print(label, type(error).__name__)
PY
```

期望无令牌和错误令牌为 401，正确令牌为 200；如没有有效来源或米家授权失效，正确令牌也可能返回 503。再检查 ESP32 首页，并让 Livis 查询设备状态；如果要验证控制，选择方便恢复的设备，确认实际动作和恢复。`MCP tool request: ...` 日志只表明收到工具调用，还应核对语音回答和设备结果。

`/v1/indoor/sources` 使用相同 Bearer 令牌，返回设备 ID、名称、在线状态、选中属性和待确认属性；这些信息属于私有数据。需要查看时可在容器内运行以下命令，**不要公开输出**：

```sh
docker compose exec -T livis-indoor python - <<'PY'
import urllib.request
token = open('/data/indoor-api-token').read().strip()
request = urllib.request.Request('http://127.0.0.1:18761/v1/indoor/sources',
                                 headers={'Authorization': 'Bearer ' + token})
with urllib.request.urlopen(request, timeout=45) as response:
    print(response.read().decode())
PY
```

此 HTTP 请求只在容器内部回环；它使用与公网相同的 API 鉴权。

## 环境来源与配置

每次采集重新获取米家设备列表；根据 MIoT 原始规格，自动选择 `environment` 或 `temperature-humidity-sensor` 服务里可读、数值类型、单位为摄氏度/百分比的 `temperature` 和 `relative-humidity`。`target-temperature` 等设定值不会作为室温。语义不明或重复的属性列为待确认，不自动纳入；规格按型号缓存并在 24 小时后尝试更新。

仅在线设备参与汇总；已纳入的在线属性读取失败时状态为 `partial`，离线设备重新上线后自动参与。温湿度分别计算范围及完整性。发现规格失败会设置 `discovery_incomplete`；范围只包含可读取且有效的数据。`read_at` 是服务读取时间，**不是传感器实际采样时间**。

如需排除某设备，或明确指定特殊设备的属性，在 `data/indoor-sources.json` 中使用设备 ID 配置：

```json
{
  "exclude": ["不参与汇总的设备ID"],
  "include": {
    "需要手动指定的设备ID": {
      "temperature": {"siid": 3, "piid": 7},
      "humidity": {"siid": 3, "piid": 1}
    }
  }
}
```

示例里的数字并非通用值，必须从设备规格确认。`include` 可只指定一个属性，覆盖该属性的自动选择；同一设备不能同时出现在 `exclude` 和 `include`。配置在下次重新采集时读取，无需重启；有效结果缓存 60 秒。旧版名称数组不再限制自动发现，应改为上述对象格式。来源配置会影响显示，不会限制 MCP 控制权限。

## 授权失效和常见问题

- **米家授权失效**：在部署目录先 `docker compose stop`，再执行首次部署中的扫码命令，成功后 `docker compose up -d`。授权文件已有效时可能不会出二维码；不要随意删除认证文件，删除后需重新登录。
- **HTTPS 502**：检查 Tunnel 日志和 Published application；Service 必须是 HTTP `livis-indoor:18761`。还要检查当前连接器和服务位于同一 Compose 网络。
- **HTTPS 401**：检查 ESP32 使用的 API 令牌是否与 `data/indoor-api-token` 一致；它不是 Tunnel 令牌，也不是小智 MCP 接入点令牌。
- **小智 MCP 未连接**：检查 `secrets/mcp_endpoint` 文件及容器用户读取权限、WSS 网络、接入点是否仍有效；只有 `XiaoZhi MCP connected` 不足以证明工具调用成功。
- **无温湿度或 503**：检查米家授权、设备在线状态、`/v1/indoor/sources` 和 MIoT 规格访问；初次发现设备可能需要一段时间。若来源规格不明确，需要人工确认后配置。
- **更新镜像**：先核对 Dockerfile 的固定版本及更新内容，再在部署目录使用 `docker compose up -d --build`。`data/` 和 `secrets/` 为挂载目录，重建容器不会自动删除，但仍应自行做好安全备份。

此前使用的 Tunnel 和小智 MCP 凭据曾出现在聊天记录中，迁移正式运行前应轮换；环境 API 令牌也应按实际需要轮换。轮换 API 令牌后须使用新的令牌文件重新构建并更新固件。
