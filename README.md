# 旺财 · DSH 插件

把当前 DeepSeek Harness（DSH）的会话、聊天、模型切换和附件能力，通过一个带设备配对的本机桥接服务提供给「旺财」Android 客户端。一个手机客户端可以分别配对多台安装了本插件的电脑。

本仓库/包只包含 **DSH 桌面端插件和桥接服务**，不包含 Android APK、DeepSeek 账号、API Key 或任何已配对设备凭证。

## 功能

- DSH 加载插件后自动启动随包附带的桥接服务；DSH 正常退出或卸载插件时，停止由插件启动的进程。
- 会话目录、历史、搜索、导出、新建会话、重命名、归档、置顶。
- 发送消息（文本、图片、文件）、流式事件、停止生成、执行斜杠命令。
- 读取 DSH 当前模型目录，选择会话模型与推理档位。
- 本地记账：收支明细、分类、自定义标签、月度统计、资产/负债账本和可选 AI 分析摘要；电脑保存主账本，手机保留最近读取的缓存与离线待同步队列，恢复连接后自动同步。
- 每月定时支出：按固定金额、日期、分类和备注设置，到日自动入账；支持跨月补记、重复读取幂等、修改只影响未来、删除保留历史账目。
- 独立待办：与记账平级，支持到期日、多行备注、完成/恢复及删除；待办不参与收支统计，可离线保存并同步。
- 分类可新增和删除：手机端「管理分类」按支出/收入维护名称与图标；删除只是停用，历史账目、原名、统计和 AI 摘要仍保留，至少保留一个可用分类。
- 标签可新增、改名、删除：标签管理页独立保存；改名同步到所有关联账目与统计，删除只解除标签关系，不删除账目、不改金额和结余。
- 资产账本：手动记录当前资产与负债余额，实时计算总资产、总负债、净资产；余额为时点值，不随日常收支自动变化。
- 设备配对：一次性 6 位码、10 分钟有效期、最多 5 次尝试；已配对设备以独立 token 访问，服务端只保存 token 摘要。
- 无 npm 运行依赖、无原生构建步骤；运行只需要 Node.js（DSH 已自带）和 Python 3.8+。

## 环境要求

- DSH `0.4.0-rc.1`（`package.json` 的兼容范围是 `^0.4.0-rc.1`；本版本在 macOS arm64 的 DSH 0.4.0-rc.1 上验证）。
- Python 3.8 或更新版本，可从终端找到 `python3`（Windows 可使用 `py -3` 或 `python`）。
- 手机与电脑网络互通；如需跨网络直连，需要自行配置公网 IPv6、防火墙或 VPN。

当前验证环境为 macOS arm64（Node 26 / Python 3.14）。插件代码包含 Windows 与 Linux 分支，但尚未在 Windows 真机上验证。

## 安装

### 从 npm 安装

```bash
dsh plugin --profile desktop add dsh-zhangshanglaicai@1.6.0
```

### 从 GitHub Release 安装

下载 GitHub Release 中的 `dsh-zhangshanglaicai-1.6.0.tgz`，然后执行：

```bash
dsh plugin --profile desktop add ./dsh-zhangshanglaicai-1.6.0.tgz
```

也可以在 DSH 的插件管理界面选择本地插件包安装。安装后重启或重新加载 DSH，让插件生效。

## 配对手机

1. 确认 DSH 已启动、插件已加载，终端执行健康检查：

   ```bash
   curl http://127.0.0.1:3000/health
   ```

   返回 `"ok": true` 且 `"service": "zhangshanglaicai-remote"` 即表示桥接已启动。

2. 在电脑终端生成一次性配对码：

   ```bash
   # macOS / Linux
   python3 "$HOME/.dsh/zhangshanglaicai/runtime/remote_pair.py"

   # Windows PowerShell
   py -3 "$env:USERPROFILE\.dsh\zhangshanglaicai\runtime\remote_pair.py"
   ```

   如果系统已安装本包的命令行入口，也可以直接运行 `zhangshanglaicai-pair`。

3. 打开「旺财」Android 客户端，添加电脑，填写电脑地址、端口和刚生成的 6 位配对码。配对码默认 10 分钟有效，只能成功使用一次。

4. 查看、撤销已配对设备：

   ```bash
   python3 "$HOME/.dsh/zhangshanglaicai/runtime/remote_pair.py" --list
   python3 "$HOME/.dsh/zhangshanglaicai/runtime/remote_pair.py" --revoke <设备ID>
   ```

配对状态保存在本机 `~/.dsh/zhangshanglaicai/runtime/`，不会被打包或上传。

## 配置

默认监听 `::`（同时接受 IPv4/IPv6）、端口 `3000`。可通过 DSH 进程的环境变量配置：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ZHANGSHANGLAICAI_PORT` | `3000` | 桥接监听端口。每个 DSH 实例应使用独立端口。 |
| `BRIDGE_NAME` | `我的电脑` | 手机端显示的电脑名称。插件不会读取系统主机名作为默认显示名。 |
| `ZHANGSHANGLAICAI_STATE_DIR` | `~/.dsh/zhangshanglaicai` | 本插件的运行代码副本、配对状态与设备凭证目录。 |
| `ZHANGSHANGLAICAI_PYTHON` | 自动查找 | 指定 Python 可执行文件。 |
| `WANGCAI_DATA_DIR` | `~/.dsh/wangcai` | 本地账本数据库和附件发件箱的数据目录；不会随插件发布或上传。 |

插件 config 也接受同义键 `port`、`name`、`stateDir`、`python`。

**端口冲突保护**：如果端口已被另一个桥接进程占用，本插件不会复用它，也不会改动对方的设备文件，而是在 DSH 日志中提示端口冲突。请停止旧进程或更换端口。这样可避免旧版独立桥和插件版各自使用不同配对目录。

## 升级

插件每次启动会把包内的 `remote_bridge.py` 和 `remote_pair.py` 更新到状态目录的 `runtime/`，并保留 `bridge_identity.json`、`remote_devices.json` 等身份与设备文件。升级插件后重新加载 DSH 即可，已配对手机通常不需要重新配对。

## 卸载

1. 先用 `--revoke all` 或手机端解除配对，撤销全部设备。
2. 通过 DSH 插件管理移除 `dsh-zhangshanglaicai`。
3. 如需彻底清理，可手动删除状态目录 `~/.dsh/zhangshanglaicai`。删除前确认不再需要已配对设备。

## 安全边界

请先读 [SECURITY.md](./SECURITY.md)。这是供个人或受信任网络使用的远程控制入口，不是面向公网暴露的加固远程桌面网关。

## 隐私与可移植性

- **不内置任何个人配置。** 源码和 npm 包不包含 API Key、浏览器会话密钥、设备 token、真实会话 ID、个人目录路径或私网地址。
- **默认身份中立。** 新安装时电脑显示名固定为「我的电脑」，实例 ID 在用户本机首次启动时随机生成。可在插件 config 的 `name` 或环境变量 `BRIDGE_NAME` 中自定义。
- **新建会话不绑定特定工作目录。** 未指定工作区或 `cwd` 时，使用当前用户的主目录；原始工作区的路径不会被写死在代码里。
- **本机凭证不出机。** 桥接服务只从 `~/.dsh/.credentials.yaml`（或 `DSH_HOME` 指定的位置）读取本机 DSH 的会话签名密钥，用于调用回环 RPC；不会将其发送给手机端或任何外部服务。
- **状态与代码分离。** 配对设备、实例身份与配对码只保存在用户本机的 `~/.dsh/zhangshanglaicai/runtime/`；源码、发布包与 Git 仓库均不携带这些文件。

## 开发与发布前检查

需要 Node.js 22+、npm 和 Python 3.8+。测试使用临时 `DSH_HOME` 与合成凭据，**不会读取真实 DSH 配置、向外部发送网络请求，或改动本机已安装的插件**；连通性测试只访问本机回环地址。

```bash
npm run privacy     # 扫描个人路径、凭证、账号 ID、私网地址和私有状态文件
npm run privacy -- /path/to/extracted-tarball  # 也可扫描解包后的发布产物
npm test            # 隐私、元数据、隔离环境身份、桥接启停与端口保护测试
npm pack --dry-run  # 检查实际会进入 npm 包的文件
```

版本发布与 GitHub / 社区市场说明见 [PUBLISHING.md](./PUBLISHING.md)。

## 许可证

[MIT](./LICENSE)
