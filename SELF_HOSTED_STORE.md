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

## 发布自己的扩展 · Publishing your own extension

1. 用 `tools/pulse_sign.py keygen --out-dir <dir>` 分别生成目录密钥和 publisher 密钥（仅 Windows CNG）。把 publisher 公钥写入 `publishers/<指纹>.json`（`official` 留空或 `false`）；非官方扩展不能使用 `pulse.*` 命名空间。
2. 在 `extensions/<id>/extension.json` 声明扩展元数据；最新版本放在 `versions[0]`。发布 workflow 会根据源目录重新计算并更新该版本的包 URL、大小、哈希和 resources；其余字段（`version`、`released`、`minPulse`、`sdkPreview`、`notes`）由你填写。
3. 把包源码放在 `sources/<id>/manifest.json`。原生扩展需要在 `sources/<id>/publish.json` 指向已编译的 x64 DLL（相对源目录）：
   ```json
   { "library": "build/Release/plugin.dll", "files": ["build/extra.dat"] }
   ```
   或在发布前通过其他 workflow 步骤把编译产物放到对应位置。声明式视觉包直接使用 `manifest.json` 及引用的图标/壁纸文件。
4. 触发 `Extension store` workflow（勾选 `publish`）或推送 `store-v*` tag。

`tools/store_release.py sync` 只为 `extensions/<id>/extension.json` 的 `publisher` 与 `STORE_PUBLISHER_PRIVATE_KEY_B64` 对应指纹一致的源目录构建包并签名；其他发布者的源目录会被跳过。本地手动打包也可使用：

```powershell
python tools/store_release.py build --manifest sources/<id>/manifest.json --version 1.0.0 `
  --private-key publisher.private.blob --base-url https://extensions.example.com `
  --output dist/packages/<id>/1.0.0
```

`tools/store_release.py build` 输出 `.pulse-ext`、`.pulse-ext.sig.json`、`.sha256` 和 `release-entry.json`；`--archive` 可对已有 `.pulse-ext` 重新签名并按版本化路径暂存。

未配置上述 secrets 时，PR/push 只会运行目录校验与单元测试（包含 Windows CNG 签名和 `publish --dry-run` 用例），publish job 不会执行。
