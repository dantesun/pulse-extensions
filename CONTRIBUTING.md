# 发布扩展 · Publishing an extension

<a id="sdk-quickstart"></a>

## 1. 创建第一个工作台插件 · Build a workbench plugin

[下载 SDK 1.0.0](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/Pulse-NativeSDK-1.0.0-windows-x64.zip) · [SHA-256](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/Pulse-NativeSDK-1.0.0-windows-x64.zip.sha256) · [兼容性清单](https://github.com/jimmgreen/pulse-extensions/releases/download/native-sdk-v1.0.0/native-sdk-compatibility.json)

SDK 1.0.0 使用正式标记 `PULSE_SDK_PREVIEW = 0`。解压后即可编译、打包和运行离线测试。加载插件需要支持这一标记的 Pulse 1.0.65 或更高版本。

### 验证下载

将 ZIP 和同名 `.sha256` 文件放在同一目录，在 PowerShell 中执行以下命令。校验成功后进入新解压的目录。

```powershell
$zip = "Pulse-NativeSDK-1.0.0-windows-x64.zip"
$expected = (Get-Content -LiteralPath "$zip.sha256" -Raw).Split(' ')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) { throw "SDK SHA-256 mismatch" }
Expand-Archive -LiteralPath $zip -DestinationPath PulseSDK-1.0.0
Set-Location PulseSDK-1.0.0
```

### 编译、测试和打包

在 Windows x64 上使用 Visual Studio 2022 或更新版本的 x64 开发者 PowerShell，准备好 C++20、CMake 3.25+、Ninja 和 Python 3。以下命令在 **SDK 解压目录** 运行。无需克隆主程序仓库。

```powershell
python tools/extensions/pulse_ext.py --json capabilities --interface pulse.palette
cmake -S sdk/native/samples/workbench-customizer -B build-workbench -G Ninja -DCMAKE_BUILD_TYPE=Release "-DPULSE_SDK_INCLUDE=$PWD/sdk/native/include"
cmake --build build-workbench
python tools/extensions/pulse_ext.py --json test sdk/native/samples/workbench-customizer --library build-workbench/pulse_workbench_customizer.dll --harness bin/pulse_plugin_harness.exe --smoke-commands --strict-resources
python tools/extensions/pulse_ext.py --offline --json native-manifest sdk/native/samples/workbench-customizer/manifest.json --library build-workbench/pulse_workbench_customizer.dll --output build-workbench/manifest.json
python tools/extensions/pulse_ext.py --offline --json pack build-workbench/manifest.json --output workbench-customizer.pulse-ext
python tools/extensions/pulse_ext.py --offline --json verify workbench-customizer.pulse-ext
```

成功时，测试报告中的 `commandsExecuted` 为 `4`，`unloadClean` 为 `true`。最后一条命令验证生成的 `workbench-customizer.pulse-ext`。测试程序会在当前用户权限下加载 DLL，请只运行可信代码。

在兼容的宿主中，按 Ctrl+Alt+F8 浏览内置操作，按 Ctrl+Alt+F9 筛选目录内容。快捷键以用户绑定为准。示例还演示了如何在状态栏显示选中数量、在双窗格间切换以及保存插件偏好。详见 ZIP 内的 `docs/extensions-native-platform.md`。

### 向商店提交插件

为自己的插件设置独立的 ID、名称和资源声明，再生成清单并签名。后面的步骤在 **pulse-extensions 仓库** 中执行，请将清单和插件包路径替换成你的构建产物路径。

SDK 下载和客户端插件上架是两个独立步骤。当前签名目录尚未接收正式标记 `0`。请先完成离线测试和宿主验证，等目录支持后再提交正式版插件。不要为通过校验而更改 DLL 的实际构建标记。

## 2. 签名 · Sign

第一次发布先生成发布者密钥。**私钥永远不要提交到任何仓库。**

```powershell
python tools/pulse_sign.py keygen --out-dir "$env:LOCALAPPDATA\PulseSigning\my-name"
python tools/pulse_sign.py sign-manifest out/manifest.json --private-key "$env:LOCALAPPDATA\PulseSigning\my-name\publisher.private.blob" --output out/my.ext-1.0.0.sig.json
```

签名针对清单的原始字节；重新生成清单后必须重新签名。

## 3. 发布 Release · Release

在你自己的 GitHub 仓库创建 Release，上传 `.pulse-ext` 和 `.sig.json`。下载地址必须是 `https://github.com/<owner>/<repo>/releases/download/<tag>/<file>` 形式，国内镜像只加速这种地址。

## 4. 提交 PR · Pull request

- 首次发布：新增 `publishers/<指纹>.json`，内容是 `keygen` 输出的 `publisher` 与 `publicKey`。
- 新增或更新 `extensions/<id>/extension.json`，版本按新到旧排列。字段见下方示例和 `tools/catalog.py`。
- 本地先运行 `python tools/catalog.py validate --download --only <id>`。

`pulse.*` 命名空间保留给官方扩展。`id` 必须与清单中的 `id` 一致，文件夹名同 `id`。

以下示意 SDK 1.0.0 插件的元数据。目录开放正式标记后，请替换示例中的地址、日期、大小和哈希。

```json
{
  "formatVersion": 1,
  "id": "example.rename-rules",
  "publisher": "<64 位小写指纹>",
  "name": { "zh": "批量重命名规则库", "en": "Rename rules" },
  "summary": { "zh": "一句话说明", "en": "One line" },
  "description": { "zh": "详细说明", "en": "Details" },
  "category": "fileops",
  "icon": { "glyph": "rename", "color": "#0F766E" },
  "license": "MIT",
  "source": "https://github.com/you/rename-rules",
  "versions": [{
    "version": "1.0.0",
    "released": "2026-11-09",
    "minPulse": "1.0.65",
    "sdkPreview": 0,
    "manifestSha256": "<清单 SHA-256>",
    "resources": ["settings.own"],
    "package": { "url": "https://github.com/you/rename-rules/releases/download/v1.0.0/example.rename-rules-1.0.0.pulse-ext", "size": 123456, "sha256": "<...>" },
    "signature": { "url": "https://github.com/you/rename-rules/releases/download/v1.0.0/example.rename-rules-1.0.0.sig.json", "size": 812, "sha256": "<...>" },
    "notes": { "zh": "首个版本", "en": "First release" }
  }]
}
```

分类：`fileops` 文件操作、`preview` 预览、`search` 搜索、`panel` 面板、`tools` 工具。图标从 `archive film image doc find ocr git rename duplicate compress cloud puzzle` 中选一个，颜色用大写 `#RRGGBB`。

<a id="store-icons"></a>

### 安装前的自定义图标 · Pre-install icons

在插件的 `manifest.json` 中声明矢量图标，用 `showcase.icon` 引用同一清单的 `contributes.icons[].id`。例如下面的终端图标。将字段并入现有清单，重新打包并由发布者签名。

```json
{
  "showcase": { "icon": "my-terminal", "iconColor": "#087E88" },
  "contributes": {
    "icons": [{
      "id": "my-terminal",
      "viewBox": 24,
      "layers": [
        { "path": "M5 6 L11 12 L5 18 M13 18 H20", "stroke": true, "strokeWidth": 1.8, "color": "inherit" }
      ]
    }]
  }
}
```

商店 `extension.json` 继续填写内置 `icon.glyph` 和 `icon.color`。建议让背景色和 `iconColor` 一致。优先使用 `inherit`，方便小尺寸和深浅主题显示。路径支持 M、L、H、V、C、S、A、Z 及小写形式。每个图标最多 32 层，每层路径最多 2048 字节，合计最多 8192 字节。不要嵌入 SVG 文档、脚本或外部链接。

维护者执行 `tools/catalog.py publish` 时，会从验证通过的最新版本提取图标所在的清单原文，生成 `icons.json`。支持此功能的插件中心先展示目录，再按需加载图标。每份清单的 SHA-256 必须匹配官方签名目录中的 `manifestSha256`。图标缺失或验证失败时使用内置图标，不影响下载。客户端无须为显示图标而运行插件。

Use the same package-local ID in `showcase.icon` and `contributes.icons`. Keep the built-in catalog glyph for fallback. The store publishes the original manifest bytes in an optional artwork file. Compatible clients check them against the signed catalog before drawing. See [WSL](sources/wsl/manifest.json) for a complete example.

## 5. 审核 · Review

维护者会检查：源码或构建说明可获取；行为与说明一致；不上传用户数据；写入文件通过 Pulse 的确认与暂存流程；许可证与第三方声明齐全。合并后维护者发布新的签名目录，Pulse 在下次检查时看到新版本。

Maintainers check that the source or build instructions are available, behavior matches the description, no user data is uploaded, file writes go through Pulse's confirmation and staging, and licenses are included. After merge the maintainer publishes a newly signed catalog.

## Official visual packages (declarative, no DLL)

Official theme, layout and icon-theme packs declare no resources and contain no executable code.
Use the compatible host SDK's `pulse_ext.py --pulse <host> pack <manifest> --output <file>`
so all referenced icons are included. Manifest-only packages use local format 1; packages with icons
use format 3 with the SDK-generated, sorted path/SHA-256 list. The catalog currently accepts only
static path-based SVGs under `icons/` for this profile (not wallpapers). The original signing,
download verification, review and signed catalog publication steps above still apply. The signed
manifest authenticates the declaration; the signed catalog binds the complete release archive,
including asset contents. Keep `minPulse` at or above the first compatible store host.
