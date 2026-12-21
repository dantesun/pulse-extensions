# 自建扩展商店发布 · Self-hosted store publishing

`.github/workflows/store.yml` 在 PR、`main` push 时运行目录校验和 Python 工具测试；在 `workflow_dispatch` 勾选 `publish` 或推送 `store-v*` tag 时把版本化扩展包和签名目录发布到 Cloudflare R2。

Pushes and pull requests run catalog validation and tool tests. A manual dispatch with `publish` enabled, or a `store-v*` tag, builds versioned packages for the configured publisher, uploads them to Cloudflare R2, and publishes the signed catalog.

## 仓库配置 · Repository configuration

GitHub Secrets:

| Secret | 用途 |
| --- | --- |
| `CLOUDFLARE_ACCOUNT_ID` | Wrangler R2 账户 |
| `CLOUDFLARE_API_TOKEN` | 允许编辑目标 R2 bucket 并清除目标 zone 缓存 |
| `CLOUDFLARE_ZONE_ID` | 目录自定义域所在 Cloudflare zone，发布后 purge `index.json`、`index.sig.json`、`icons.json` |
| `STORE_R2_BUCKET` | 公开读取的 R2 bucket 名称 |
| `STORE_CATALOG_PRIVATE_KEY_B64` | 目录签名私钥（RSAFULLPRIVATEBLOB 的 Base64） |
| `STORE_PUBLISHER_PRIVATE_KEY_B64` | 扩展包签名私钥（RSAFULLPRIVATEBLOB 的 Base64） |

Repository variable:

| Variable | 用途 |
| --- | --- |
| `STORE_PUBLIC_BASE_URL` | R2 自定义域的公开 HTTPS 根地址，例如 `https://extensions.example.com` |
| `STORE_CATALOG_EXPIRES_DAYS` | 可选，目录有效期天数，默认 `30` |

目录对象以 `Cache-Control: public, max-age=60` 上传并在上传后清理 CDN 缓存；扩展包按 `<extension-id>/<version>/` 版本化路径以一年 `immutable` 缓存上传。每次发布下载线上 `index.json` 递增 `sequence`，并按当前时间刷新 `expires`。

## 扩展源码位置 · Extension source locations

- `sources/**`（本仓库）：可自动编译打包的商店扩展源码。当前有 `sources/wsl`（`pulse.wsl`，CMake 原生 DLL）和 `sources/themes/pulse.themes.official`（声明式视觉包，无 DLL）。
- Pulse 主仓库（默认 `${{ github.repository_owner }}/pulse` 的 `main`，可用仓库变量 `PULSE_SOURCE_REPOSITORY` / `PULSE_SOURCE_REF` 覆盖）：`extensions/desktop`（`pulse.desktop`）与 `extensions/7zip`（`pulse.7zip`）。`build-sources` job 会 sparse-checkout 其 `extensions/desktop`、`extensions/7zip`、`src`、`cmake`、`native`、`sdk/native/include`、`third_party/lumatext`，编译并打包这两个官方扩展；`pulse.7zip` 需要的官方 7z.dll/License.txt 从固定版本的上游 `pulse.7zip-1.1.11.pulse-ext` 提取并校验 `7z.dll` SHA-256，同时安装 Rust 工具链编译 `native/pulse_archive`。
- 示例与 SDK 模板（`dantesun/pulse` 的 `examples/native`、`examples/extensions`、`sdk/native/samples`）不是商店正式包；`pulse.ai`、`pulse.content`、`pulse.ffmpeg`、`pulse.git`、`pulse.images`、`pulse.raw` 目前只有目录条目和发布包，没有公开源码目录；`strangelion.companion` 源码在外部 `strangelion/pulse-extras`。

## 自动编译与打包 · Automatic build and packaging

`store.yml` 的 `build-sources` job 在 PR/push 时自动：

1. sparse-checkout Pulse 主仓库的 `extensions/desktop`、`extensions/7zip` 及构建依赖；下载并校验 `native-sdk-v1.0.0` 的公共 SDK 头文件；准备官方 7-Zip 26.00 的 `7z.dll` + `License.txt`（校验 `7z.dll` SHA-256）。
2. 运行 `python tools/build_sources.py build --sdk-include <sdk>/sdk/native/include --output dist/source-builds --pulse-root external/pulse --pulse-7zip-dir dist/pulse-7zip-engine`：
   - 发现 `sources/**/CMakeLists.txt` 与同目录 `manifest.json`，以及 Pulse 仓库的 `extensions/desktop`、`extensions/7zip`；
   - 用 CMake + Ninja + MSVC 编译（`pulse.desktop` 打包 `pulse_desktop.dll` + host/transcoder + `lumatext.dll`；`pulse.7zip` 打包 `pulse_7zip.dll` + worker + `7z.dll` + `License.txt` + `NOTICE.txt`）；本仓库源若有 CTest 则运行；
   - 自动查找导出 `PulsePluginEntryV1` 和 `PulsePluginSdkPreview` 的入口 DLL，或读取源目录可选 `build.json` / 内置 Pulse 扩展配置；
   - 把 DLL/附属文件复制到 `dist/source-builds/` 并写出 `libraries.json`（键为 `pulse.wsl`、`pulse.desktop`、`pulse.7zip` 等）。
3. 用临时 CI 密钥运行 `python tools/build_sources.py pack --libraries dist/source-builds/libraries.json ... --pulse-root external/pulse`，生成所有源包的 `.pulse-ext`/`.sig.json` 预览产物并上传 Actions artifacts。Pulse 仓库扩展的版本取 `extensions/<id>/extension.json` 最新版本（`pulse.7zip` 源码仓库中的旧 `showcase.version` 会被覆盖为该版本）。

可选 `sources/<id>/build.json` 字段（路径相对 CMake build 目录）：

```json
{
  "library": "pulse_wsl.dll",
  "files": ["extra.dat"],
  "cmake_args": ["-DPULSE_EXAMPLE=ON"],
  "target": "pulse_wsl",
  "skip_tests": false
}
```

未提供 `library` 时自动根据导出符号检测唯一入口 DLL；`sources/wsl/build.json` 显式指定 `pulse_wsl.dll`。

发布 job 会检出 Pulse 扩展 manifest、下载 `source-builds` artifact，并把 `libraries.json` 与 `--pulse-root external/pulse` 传给 `python tools/store_release.py sync ...`，用真实 publisher 私钥为匹配的扩展签名并上传版本化包到 R2。`pulse.desktop`/`pulse.7zip` 的 publisher 是官方发布者，只有在 `STORE_PUBLISHER_PRIVATE_KEY_B64` 是官方 publisher 私钥时才会被发布；否则会被跳过（非官方 publisher 不能使用 `pulse.*` 命名空间）。

## 发布自己的扩展 · Publishing your own extension

1. 用 `tools/pulse_sign.py keygen --out-dir <dir>` 分别生成目录密钥和 publisher 密钥（仅 Windows CNG）。把 publisher 公钥写入 `publishers/<指纹>.json`（`official` 留空或 `false`）；非官方扩展不能使用 `pulse.*` 命名空间。
2. 在 `extensions/<id>/extension.json` 声明扩展元数据；最新版本放在 `versions[0]`。发布 workflow 会根据源目录重新计算并更新该版本的包 URL、大小、哈希和 resources；其余字段（`version`、`released`、`minPulse`、`sdkPreview`、`notes`）由你填写。
3. 把包源码放在 `sources/<id>/manifest.json`：
   - 原生扩展：同时提供 `sources/<id>/CMakeLists.txt`（构建出的 DLL 需导出 `PulsePluginEntryV1` 和 `PulsePluginSdkPreview`）或已编译的 `sources/<id>/publish.json`（`{ "library": "构建产物相对路径.dll", "files": [...] }`）；
   - 声明式视觉包：直接使用 `manifest.json` 及引用的图标/壁纸文件，无需 CMake。
4. 触发 `Extension store` workflow（勾选 `publish`）或推送 `store-v*` tag。

`tools/store_release.py sync` 只为 `extensions/<id>/extension.json` 的 `publisher` 与 `STORE_PUBLISHER_PRIVATE_KEY_B64` 对应指纹一致的源目录构建包并签名；其他发布者的源目录会被跳过。本地手动打包也可使用：

```powershell
python tools/store_release.py build --manifest sources/<id>/manifest.json --version 1.0.0 `
  --private-key publisher.private.blob --base-url https://extensions.example.com `
  --output dist/packages/<id>/1.0.0
```

`tools/store_release.py build` 输出 `.pulse-ext`、`.pulse-ext.sig.json`、`.sha256` 和 `release-entry.json`；`--archive` 可对已有 `.pulse-ext` 重新签名并按版本化路径暂存。

未配置上述 secrets 时，PR/push 只会运行目录校验与单元测试（包含 Windows CNG 签名和 `publish --dry-run` 用例），publish job 不会执行。
