# WSL 文件系统

<img src="icon.svg" width="72" height="72" alt="WSL 文件系统">

[下载 1.1.0 和签名](https://github.com/jimmgreen/pulse-extensions/releases/tag/pulse.wsl-1.1.0) · [原作者 lkaiiu](https://github.com/lkaiiu/pulse-wslfs/tree/7ebc9409b2510b685106e4b764f79fb4c0ab31e0) · [MIT 许可证](LICENSE)

这是 Pulse 维护的独立版本 `pulse.wsl`，基于 lkaiiu 的 1.0.1。原作者的代码和贡献按 MIT 许可保留。Pulse 对本版本的改动、构建和签名负责。如果已从作者处手动安装，请先停用原插件，以免两份挂载同时出现。

## 使用

在 Pulse 商店搜索「WSL 文件系统」，安装并启用。需要 Windows x64、Pulse 1.0.64 或更高的兼容版本，以及已注册的 WSL 发行版。

- 在侧栏的「此电脑」下打开发行版。也可点状态栏的「WSL 发行版」，有多个发行版时可从列表选择。安装新发行版后重启 Pulse。Docker Desktop 和 Podman 的内部发行版默认不显示。
- 从 Windows 粘贴新文件或新文件夹，或从发行版复制回 Windows。已有同名文件夹不会被整体替换。递归复制不跟随链接、联接或设备节点。
- 在虚拟磁盘所在文件夹可查看发行版列和角标。右键关联的 VHDX 文件，选择「打开对应的 WSL 发行版」。在插件设置中可以隐藏发行版列。

## 文件保护

「允许删除和覆盖」默认关闭。开启后可以删除、覆盖文件或将文件重命名为已有文件名。该设置作用于本插件挂载的所有发行版。修改前先确认目标和备份。

Windows 端仅复制默认数据流。插件在目标目录创建独立暂存项，先准备新内容，再将原件改名保留。批量提交失败会尝试回滚。Pulse 提示成功后可撤销最近一批操作。如果目标又被别的程序改动，请先检查内容，插件会拒绝冲突的还原。

下一次成功修改同一挂载点会尝试清理旧备份。退出、断线、权限问题或清理失败可能留下 `.pulse-wsl-` 开头的临时项，仍占用磁盘空间。它们不出现在插件列表中。用 WSL 自身工具打开原目录，显示隐藏项，核对时间和文件内容。需要恢复时，请先复制到新名称并检查，再自行决定是否清理。插件重启后不会自动删除遗留文件。

## 构建与验证

使用 Visual Studio x64 开发命令行、CMake 3.25+ 和 Ninja。此发行包面向 1.0.64，编译时使用该版本的公开头文件。SDK 1.0 也能用于开发，发布时应按目标宿主的实际 ABI 标记配置版本。

```powershell
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release "-DPULSE_SDK_INCLUDE=$env:PULSE_SDK_INCLUDE"
cmake --build build
ctest --test-dir build --output-on-failure
```

`PULSE_SDK_INCLUDE` 指向含有 `pulse/app.hpp` 的目录。测试用临时文件和模拟的发行版、设置接口，不会修改注册表。真实 WSL 的 9P 文件系统受权限和发行版配置影响。

## Changes from upstream

This independently signed Pulse build adds sidebar roots, a custom icon, a default-off delete and replace switch, same-directory staging and one-step undo. It removes temporary diagnostic path logging and retains the MIT attribution. The tests exercise Windows files and SDK callbacks without requiring a live distribution.
