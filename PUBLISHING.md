# 公开发布指南

本目录已经整理成可公开的 **DSH bundle 源码包**。发布前请在仓库根目录执行下面所有命令；首次发布需要维护者自己的 GitHub、npm 账号和对应授权，仓库不会代填个人账号信息。

## 0. 当前状态

- 包名：`dsh-zhangshanglaicai`（未 scoped）；实际发布版本以 npm registry 与 [GitHub Releases](https://github.com/ameninner/zhangshanglaicai-dsh-plugin/releases) 为准。
- 版本：`1.5.0`。
- 代码与运行依赖：Node.js 22+（DSH 已带）、Python 3.8+；无 npm 第三方依赖、无原生编译。
- 本目录没有包含 Android APK。它是桌面端插件与手机通信协议的电脑侧部分；客户端需要单独发布并让用户从可信来源安装。
- 公开仓库：<https://github.com/ameninner/zhangshanglaicai-dsh-plugin>。社区索引收录需另行提交并等待维护者确认；本文件不代表已收录。

## 1. 发布前质量门

```bash
npm run privacy
npm test
npm pack --dry-run
```

`prepack` 会自动再跑一次隐私扫描与测试。请同时人工检查 `npm pack --dry-run` 的文件列表：应只有 `lib/`、`bin/`、`runtime/`、`cordis.patch.yml`、`assets/`、`locale/`、文档与许可证，不应出现测试临时目录、`.git`、密钥、设备文件或本机日志。

当前测试范围：隐私门、包元数据与版本一致性、中英文市场文案、图标签名与体积、临时 `DSH_HOME` 下首次身份生成、合成凭据配对与响应、新建会话默认目录、桥接自动启停、重复实例端口保护、资产余额幂等、标签改名/重名拒绝/删除后账目与金额保留，以及分类新增/归档/重名与最后分类保护/历史统计保留。已在 macOS arm64 / Node 26 / Python 3.14 实测，分类管理另在 Android 真机验证在线与离线队列；Linux、Windows 仍需在上线前用 CI 或真机补证。

发布包生成后建议解包再扫一遍：`mkdir /tmp/zlc-unpacked && tar -xzf dsh-zhangshanglaicai-1.5.0.tgz -C /tmp/zlc-unpacked && npm run privacy -- /tmp/zlc-unpacked/package`。

## 2. 建立公开 GitHub 仓库

先在 GitHub 网页新建**空仓库**（例如 `zhangshanglaicai-dsh-plugin`），不要勾选自动生成 README、`.gitignore` 或 LICENSE，以免首次推送冲突。使用 GitHub 提供的 noreply 邮箱作为提交身份，避免把私人邮箱写进公开 Git 历史：

```bash
git init -b main
git config user.name "<你的 GitHub 显示名>"
git config user.email "<GitHub Settings → Emails 中的 noreply 邮箱>"
git add .
git status
git commit -m "feat: release Zhangshang Laicai DSH bridge 1.0.0"
git remote add origin https://github.com/<你的 GitHub 用户名>/<仓库名>.git
git push -u origin main
git tag -a v1.0.0 -m "v1.0.0"
git push origin v1.0.0
```

推送前确认 `git status` 只有本包源码；`git log -1 --format='%an <%ae>'` 应显示你选定的公开提交身份。

仓库设置建议：

- Description：`DSH bridge for the Zhangshang Laicai Android client`
- Topics：`dsh-plugin`、`deepseek-harness`、`android`、`remote-control`
- 开启私密漏洞报告（Security → Private vulnerability reporting），对应 `SECURITY.md`。

## 3. 补齐 GitHub 元数据

仓库地址确定后，把下面三项加入 `package.json`（替换尖括号内容），提交并推送。不要在占位符仍是尖括号状态时发布到 npm。

```json
"repository": {
  "type": "git",
  "url": "git+https://github.com/<你的 GitHub 用户名>/<仓库名>.git"
},
"homepage": "https://github.com/<你的 GitHub 用户名>/<仓库名>#readme",
"bugs": {
  "url": "https://github.com/<你的 GitHub 用户名>/<仓库名>/issues"
}
```

随后生成最终源码归档与发布包。发布包文件名由包名和版本决定：

```bash
npm pack
# 生成 dsh-zhangshanglaicai-1.5.0.tgz
```

在 GitHub 网页创建 Release，Tag 选 `v1.0.0`，上传该 `.tgz`；不要把 `.tgz` 提交回 Git 仓库。

## 4. 发布到 npm

先确认登录状态和包名状态：

```bash
npm whoami
npm view dsh-zhangshanglaicai version
```

- `npm whoami` 应返回你的 npm 用户名；否则先执行 `npm login` 并按提示完成浏览器登录/邮箱验证码/2FA。
- 如果 `npm publish` 时 npm 要求一次性验证码，请维护者本人在终端完成。助手不应代填验证码、不应读取或打印 token。
- **不要**把 `.npmrc`、`NPM_TOKEN`、cookie 或 OTP 写入仓库。

确认身份和产物无误后由维护者本人执行：

```bash
npm publish
```

`prepack` 会在真正上传前再跑一次隐私扫描和全部测试。发布后用独立目录验证安装，而不是只看上传成功：

```bash
cd "$(mktemp -d)"
npm init -y
npm install dsh-zhangshanglaicai@1.5.0
npx zhangshanglaicai-pair --help
```

也可以回到 DSH 机器上用插件管理界面或第 2 步的官方安装命令验证。公开 npm 包名若已被抢占，需要改包名或改成自己的 scoped 包（`@<npm用户名>/dsh-zhangshanglaicai`），并同步修改 `package.json`、`cordis.patch.yml`、README 安装命令与测试断言；不要冒用已有包名。

## 5. 进入 DSH 插件生态与社区市场

DSH 自带插件管理/Discover 能力，但它不是一个“上传即审批”的官方应用商店。按 2026-12-30 查到的 DSH 0.4.0-rc.1 官方用户文档，Discover 可添加自定义静态索引（format 1），记录里可给 npm 包或 Git commit 源；没有 npm 包时安装过程通常需要构建/依赖步骤，因此**公开版本优先发布 npm 包**。社区入口和索引规则会更新，提交前重新读它们的当前说明：

- 社区 `dsh-market` 发布指南：<https://github.com/dsh-market/dsh-market>（页面站内指南：`site/guides/publish-a-plugin.zh.html`）。
- 社区 awesome list（自动收录 + PR）：<https://github.com/imsai-sh/awesome-deepseek-harness-plugins>。
- DSH 安装内自带文档：`user/guide/plugin-market.md`（在 DSH app 的 docs 目录；不同版本路径以本机为准）。

建议顺序：

1. 完成 GitHub 公开仓库、README 截图/GIF（可选）与 Release 资产。
2. npm 发布成功，且从干净环境能安装、启用、配对并完成一次本机聊天闭环。
3. 确认插件图标、中英文名称/说明、许可证、安全声明与私密漏洞报告渠道均已就绪。
4. 按社区仓库当前贡献指南提交 PR：仓库链接、npm 包名、版本、DSH 兼容范围、平台验证情况、是否需要客户端 APK、明文 HTTP 风险说明。
5. 如要接入 DSH Discover 自定义索引，按官方 format 1 提供你自行托管的 HTTPS 静态 JSON，并填入最终 npm 版本或 Git commit；本文不伪造尚未创建的仓库 URL 或 commit hash。

**不要声称“已上架/已收录”**，直到 npm 页面可访问、GitHub 仓库公开且维护者收到社区收录确认。

## 6. 后续版本与撤销

- 修改代码后先改 `package.json` 版本，并同步 `runtime/remote_bridge.py` 的 `APP_VERSION` 与 `CHANGELOG.md`；测试会断言前两者一致。
- 发布前重新跑 `npm run privacy && npm test && npm pack --dry-run`。
- 部分 DSH 市场要求 `source` 固定到完整 40 位 commit；推送后以 `git rev-parse HEAD` 为准更新索引。
- 如果泄漏凭证：先在电脑撤销设备（`zhangshanglaicai-pair --revoke all`），轮换对应密钥，清除 npm/Git 历史与 Release 资产，再发布新补丁版本；仅删除最新一次提交不能让 Git 历史消失。

## 7. 安全边界提醒

本项目是**明文 HTTP + 宽泛会话控制权限**的个人远程入口，不是公网加固网关。对外展示/上架时不要将其宣传为“零风险”或“默认互联网安全”；保留 `SECURITY.md` 中的明文链路、默认监听所有接口、手机丢失需撤销配对等警告。
