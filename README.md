# re-cloud · 天光云影

**Blender 5.2 体积云插件 · 1.6.1 开发版**　|　Windows x64 · NVIDIA CUDA

[![re-cloud 天光云影，点击下载 36 秒横屏宣传片](docs/pv/preview.gif)](https://github.com/MyRemme/re-cloud/raw/refs/heads/main/docs/pv/re-cloud.mp4?v=2.0.3)

**[▶ 下载完整宣传片](https://github.com/MyRemme/re-cloud/raw/refs/heads/main/docs/pv/re-cloud.mp4?v=2.0.3)**　·　[仓库内的 MP4](docs/pv/re-cloud.mp4)　·　36 秒 / 1080p / 中文字幕 / 原创配乐

从一朵积云到整片云海，看看 42 种云形、光色调整与风场动画，再通过三维点云观察烘焙出的 OpenVDB 序列。

> 片中展示了 2.0.3 候选版的烘焙实测。当前公开安装包仍为 1.6.1，尚未包含「透光与层次」等新版功能。

用控制球、模型或 42 种云形生成体积云，烘焙为 Blender 原生 OpenVDB 静帧或序列。1.6 可以直接给已烘焙的云调色。选择轻量档保留色带和高光，或在完整档里用云底明暗和远景雾色区分层次。

[安装包](re-cloud-1.6.1.zip)　·　[本地拖动对比](docs/v16/index.html)　·　[使用指南](天光云影%201.6%20使用指南.md)　·　[实测与验收](tests/v16/验收.md)

当前 GitHub Release 已发布 1.6.1。它修复了重复材质标记节点的保护逻辑，1.6.0 的示例工程和性能特征保持不变。

![熔金晚霞，Blender Cycles CUDA 1920 × 1080 实测](docs/v16/Ember_after.png)

## 四组实测

每组使用同一台相机、同一片天空和同一批 VDB，渲染前后只切换云材质。点击原图可查看 1920 × 1080 的细节。离线对比页需要和 PNG 放在同一目录。

| 场景 | 1.5 原景 | 1.6 完整效果 |
| --- | --- | --- |
| 熔金晚霞 · 16 朵云 | ![晚霞原景](docs/v16/Ember_before.png) | ![晚霞完整档](docs/v16/Ember_after.png) |
| 晴空映雪 · 12 朵云 | ![晴空原景](docs/v16/Azure_before.png) | ![晴空完整档](docs/v16/Azure_after.png) |
| 紫暮余晖 · 18 朵云 | ![紫暮原景](docs/v16/Lilac_before.png) | ![紫暮完整档](docs/v16/Lilac_after.png) |
| 雨后青岚 · 12 朵云 | ![雨后原景](docs/v16/Jade_before.png) | ![雨后完整档](docs/v16/Jade_after.png) |

## 安装与操作

1. 下载或选取 [re-cloud-1.6.1.zip](re-cloud-1.6.1.zip)，保留 ZIP 格式。在 Blender「编辑 → 偏好设置 → 插件」的菜单选择「从磁盘安装」。
2. 启用 **re-cloud · 天光云影**。升级旧版后重启 Blender。进入物体模式，按 `N`，打开 **re-cloud** 侧栏。
3. 选中已烘焙的云，或点击「新建体积云」。在「天光云影」中点一个预设。点击「关闭并恢复原色」即可比较。纯物理模式下请先在「烘焙光照」中切换到预烘焙或混合。
4. 打开「轻量 · 仅色带」方便预览。需要同时改多朵云时，勾选「预设与开关作用于选中云」。微调数值后用「同步光色至选中云」。

插件内含预编译 PTX，造云使用第一块 CUDA 设备。内部模块沿用 `aurelia_clouds`，历史缓存和本地配方目录仍为 `AureliaClouds`。已有工程默认保留原色。插件不附带场景和缓存。

## 本地示例

双击 [Open_Light_Studio.cmd](Open_Light_Studio.cmd) 即可打开落日示例。首次使用需要本地源码、1.5 测试用安装包和上方 1.6 安装包，生成后会复用工程。可以设置环境变量 `BLENDER_EXE` 指定 Blender。启动器只在该进程中加载本地版本，不保存全局偏好。

| 入口 | 内容 |
| --- | --- |
| `Open_Light_Studio.cmd Azure` | 晴空映雪。另可指定 `Ember`、`Lilac`、`Jade` |
| [Open_Timeline_Studio.cmd](Open_Timeline_Studio.cmd) | [96 帧太阳与局部风场动画](Studio15/Timeline.mp4) |
| [Open_Wind_Studio.cmd](Open_Wind_Studio.cmd) | [48 帧盛夏积云循环动画](Studio14/Aurelia_Wind.mp4) |
| [Open_Cloud_Studio.cmd](Open_Cloud_Studio.cmd) | 静态造型与材质预览 |

## 造型和动画

- [造型与光照手册](使用说明.md) 包含控制球、模型转云、五种布尔组合、六层噪声、太阳跟随、三种光照模式和缓存管理。
- [逐帧采样指南](逐影流云%201.5%20使用指南.md) 记录关键帧、形态键、修改器、逐帧模型和坏帧修复。
- [风场与云海指南](风生云起%201.4%20使用指南.md) 介绍高度曲线、六种动画配方、局部风场、分层和共享实例。

## 构建与验证

在仓库根目录运行以下 PowerShell 命令。构建需要 Python，运行 Blender 测试需安装 5.2，`--playback` 需要三代本地示例。完整复测步骤见 [验收记录](tests/v16/验收.md)。

```powershell
python tests/package.py
python tests/v16/release.py $env:BLENDER_EXE --legacy --playback
```

修改 `cumulus.cu` 时，在 `CUDA_NVRTC_DIR` 或 `CUDA_PATH\bin` 提供 NVRTC 及 builtins DLL，再运行 `python tools/compile_ptx.py`。第三方编译器与本地缓存均不随仓库分发。

[公开版下载](https://github.com/MyRemme/re-cloud/releases/tag/v1.6.1) 对应 **re-cloud · 天光云影 1.6.1**。完整示例工程沿用 1.6.0 Release 的已验证资产。
