# Pulse 插件商店 · Pulse Extensions

Pulse 的插件商店从这里读取目录。在使用新版界面的客户端中，打开「插件中心 → 发现插件」即可浏览和安装。Pulse 会核对插件包的大小、SHA-256 和发布者签名。

The Pulse plugin store reads its catalog from this repository. In the updated interface, open Plugins → Explore plugins. Every extension is reviewed; packages are signed by their publisher, and Pulse checks size, SHA-256 and signature before installing.

## 新上架 · New in the store

| 插件 | 用途 | 获取 |
| --- | --- | --- |
| [WSL 文件系统](sources/wsl/) | 从侧栏打开多个发行版，双向复制，默认保护原文件。基于 lkaiiu 的 MIT 插件，由 Pulse 维护。 | [1.1.0 · 下载与签名](https://github.com/jimmgreen/pulse-extensions/releases/tag/pulse.wsl-1.1.0) |
| [桌宠增强包](extensions/strangelion.companion/extension.json) | strangelionL 发布的桌宠管理插件，支持本地导入和 OpenPets 在线市场。 | [1.0.0 · 作者发布页](https://github.com/strangelion/pulse-extras/releases/tag/companion-v1.0.0) |

推荐从 Pulse 商店安装，客户端会自动取得签名。原生插件以当前用户权限运行，请确认发布者和所需权限。

## 插件开发 · Native SDK 1.0.0

**[下载 Windows x64 SDK](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/Pulse-NativeSDK-1.0.0-windows-x64.zip)** · [版本说明](https://github.com/jimmgreen/pulse-extensions/releases/tag/native-sdk-v1.0.0) · [SHA-256](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/Pulse-NativeSDK-1.0.0-windows-x64.zip.sha256) · [兼容性清单](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/native-sdk-compatibility.json)

从 [“我的工作台”示例](CONTRIBUTING.md#sdk-quickstart) 开始，为 Pulse 添加快捷键、右键命令、侧栏入口和可筛选的目录面板。SDK 包含 34 个服务的接口目录、11 个项目模板、8 组示例源码和离线测试工具。

**运行要求**　离线编译和测试无需安装 Pulse。加载原生插件需要支持 SDK 1.0.0 的 Pulse 1.0.65 或更高版本。

**Developers** · [Build your first workbench plugin](CONTRIBUTING.md#sdk-quickstart). The SDK includes an offline test harness. Running plugins in Pulse requires a compatible host, version 1.0.65 or later.

## 工作方式 · How it works

```
publishers/<fingerprint>.json   发布者与公钥（审核后合并）       publisher + public key
extensions/<id>/extension.json  扩展信息与各版本下载地址          extension + released versions
tools/catalog.py                校验目录、生成并发布签名索引      validate, build and publish
tools/pulse_sign.py             生成密钥、签名清单与目录          keys and signatures
```

1. 作者在自己的 GitHub 仓库发布 Release，附上 `.pulse-ext` 安装包和 `.sig.json` 签名。
2. 作者向本仓库提交 PR，新增或更新 `extensions/<id>/extension.json`（首次发布再加 `publishers/<指纹>.json`）。
3. CI 下载安装包，核对大小、哈希、清单、x64 DLL 和签名。
4. 维护者审核合并后运行 `tools/catalog.py publish`，用 Pulse 官方密钥签名 `index.json`，上传到 [`catalog` Release](https://github.com/jimmgreen/pulse-extensions/releases/tag/catalog)。
5. Pulse 通过配置的下载源（镜像 1、镜像 2、GitHub）读取 `index.json` 和 `index.sig.json`，用内置的官方公钥验证。

Authors publish a GitHub release with the `.pulse-ext` package and `.sig.json` signature, then open a pull request here. CI verifies the download; after review the maintainer signs and uploads `index.json` to the `catalog` release, which Pulse fetches through its usual download sources and verifies with the pinned official key.

## 发布扩展 · Publishing

见 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [安装前的自定义图标](CONTRIBUTING.md#store-icons)。

## 安全 · Security

原生扩展是在 Pulse 进程内运行的 DLL，拥有与 Pulse 相同的权限。审核关注来源可追溯、行为与说明一致、不联网上传数据、写文件经过 Pulse 的确认流程。发现问题请提交 issue 并标注 `security`，维护者会从目录下架该版本；已安装的副本在 Pulse 下次检查目录时提示停用。

Native extensions are DLLs that run inside the Pulse process with its privileges. Report a problem with the `security` label; the maintainer removes the version from the catalog and Pulse offers to disable installed copies on its next catalog check.
