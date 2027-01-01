# re-cloud · 天光云影

**Blender 体积云插件 2.0.3**　·　Windows x64　·　Blender 5.2+　·　NVIDIA CUDA

用 42 种云形搭建天空，或把自己的模型变成云。在 Blender 里调节日照、云底阴影和远雾，让局部风场带动云层，再把动画烘焙为原生 OpenVDB 序列。交接后的工程无需安装插件即可播放。

**[下载安装包 ZIP](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3.zip)**　·　[安装和使用](使用说明.md#常驻安装)　·　[完整示例含 VDB](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3_full_by_Remme.7z)　·　[全部发布文件](https://github.com/MyRemme/re-cloud/releases/tag/v2.0.3)

[![天光云影，点击下载 36 秒横屏宣传片](docs/pv/preview.gif)](https://github.com/MyRemme/re-cloud/raw/refs/heads/main/docs/pv/re-cloud.mp4?v=2.0.3)

[▶ 下载 36 秒宣传片](https://github.com/MyRemme/re-cloud/raw/refs/heads/main/docs/pv/re-cloud.mp4?v=2.0.3)　·　[仓库内的 MP4](docs/pv/re-cloud.mp4)　·　1080p / 中文字幕 / 原创配乐

## 安装与第一朵云

1. 下载 **[re-cloud-2.0.3.zip](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3.zip)** 并保留 ZIP 格式。GitHub 的 Source code 压缩包供开发使用。
2. 在 Blender 打开「编辑 → 偏好设置 → 插件」，从右上角菜单选择「从磁盘安装」，选中 ZIP，启用 **re-cloud · 天光云影**。升级前备份工程与缓存，升级后重启 Blender。
3. 保存工程，进入物体模式。鼠标移到 3D 视图，按 `N` 打开 **re-cloud** 侧栏。选择云形，点击「新建体积云」，切到渲染预览。
4. 选中云，在「天光云影」中应用预设。使用预烘焙或混合光照，关闭「轻量 · 仅色带」，把「透光与层次」从 0 调到 80% 对比云缘。点击「关闭并恢复原色」可还原。

安装包内含预编译 PTX，无需另装 CUDA Toolkit。造云需要带 OpenVDB 的 Blender 和 NVIDIA CUDA 驱动，默认使用设备 0，可从侧栏切换。2.0.3 在 Blender 5.2.2 LTS 与 5.3.1 上做过专项验证。

| 下载 | 适合谁 |
| --- | --- |
| [插件 ZIP](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3.zip) | 直接安装，自己创建工程 |
| [完整示例 7z](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3_full_by_Remme.7z) | 想直接打开效果工程。含安装 ZIP、说明、8 个工程和 23 个 VDB，整包解压并保留目录结构 |
| [轻量示例 7z](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/re-cloud-2.0.3_by_Remme.7z) | 已有配套 VDB。含安装 ZIP、说明和 8 个工程 |
| [SHA-256 清单](https://github.com/MyRemme/re-cloud/releases/download/v2.0.3/SHA256SUMS.txt) | 校验以上三个下载文件 |

> **旧版升级提醒**　Blender 5.2.2 上使用插件 1.7.0 或 1.8.0 导出交接工程可能触发崩溃。请保留原始 `.blend`、VDB 和已有交接目录，先升级再使用「复制到新目录」。

## 四景效果图

点击图片查看原图，点击场景下的链接查看同机位默认效果。这组静帧拍摄于 2.0.1，展示 2.0.3 沿用的完整档「透光与层次」。两组使用相同的灯光、镜头和 VDB，EEVEE 256 采样，1280 × 720。默认值为 0，旧工程保持原有外观。

| 熔金晚霞 · Ember | 晴空映雪 · Azure |
| :---: | :---: |
| ![熔金晚霞 80%](docs/reviews/2.0.1/Ember_enhanced.png) | ![晴空映雪 80%](docs/reviews/2.0.1/Azure_enhanced.png) |
| [晚霞默认效果](docs/reviews/2.0.1/Ember_default.png) | [晴空默认效果](docs/reviews/2.0.1/Azure_default.png) |
| **紫暮余晖 · Lilac** | **雨后青岚 · Jade** |
| ![紫暮余晖 80%](docs/reviews/2.0.1/Lilac_enhanced.png) | ![雨后青岚 80%](docs/reviews/2.0.1/Jade_enhanced.png) |
| [紫暮默认效果](docs/reviews/2.0.1/Lilac_default.png) | [青岚默认效果](docs/reviews/2.0.1/Jade_default.png) |

[四景实测记录](docs/reviews/2.0.1.md)　·　[对比页及原图](docs/reviews/2.0.1)（下载整个目录后用浏览器打开 `index.html`）　·　[历史 Cycles 1080p 图集](docs/v16)

## 2.0.3 更新

- **动画烘焙**　缩短连续帧之间的等待。中断后用相同参数继续，逐帧检查缓存并补烘缺失或损坏的帧。模型云在光照阶段复用已完成计算的显存缓冲区。
- **造型和预览**　按场景选择 CUDA 设备。转动太阳灯时，多朵云先更新光照，再细化高精度预览。[预览对照](docs/reviews/2.0.2.md)
- **配方与镜头**　导入或导出光色和云海图层 JSON，切换已烘焙的序列版本，批量交付多个镜头，共享一份 VDB。[序列与交接指南](docs/sequence-handoff.md)

### 48 帧烘焙实测

| 中位耗时 | 冷烘 | 续烘，复用前 16 帧 | 全部命中 |
| --- | ---: | ---: | ---: |
| 2.0.2 | 4.065 秒 | 4.047 秒 | 0.371 秒 |
| **2.0.3** | **1.768 秒** | **1.587 秒** | **0.372 秒** |

RTX 4060、Blender 5.3.1、盛夏积云、64 × 24 × 32 体素，每项预热后计时 20 次，含首帧载入和视图更新，不含渲染。高精度单帧尚未确认稳定提速。宣传片和示例说明保留了制作时的候选版标记，示例包中的安装 ZIP 与本次发布一致。

[计时与 252 帧恢复验证](docs/reviews/2.0.3.md)　·　[2.0 兼容性记录](docs/reviews/2.0.0.md)　·　[迭代计划](docs/ROADMAP.md)

## 本地示例

双击 [Open_Light_Studio.cmd](Open_Light_Studio.cmd) 即可打开落日示例。首次使用需要本地源码、1.5 测试用安装包和 1.6.0 基准包，生成后会复用工程。可以设置环境变量 `BLENDER_EXE` 指定 Blender。启动器只在该进程中加载本地版本，不保存全局偏好。

| 入口 | 内容 |
| --- | --- |
| `Open_Light_Studio.cmd Azure` | 晴空映雪。另可指定 `Ember`、`Lilac`、`Jade` |
| [Open_Timeline_Studio.cmd](Open_Timeline_Studio.cmd) | [96 帧太阳与局部风场动画](Studio15/Timeline.mp4) |
| [Open_Wind_Studio.cmd](Open_Wind_Studio.cmd) | [48 帧盛夏积云循环动画](Studio14/Aurelia_Wind.mp4) |
| [Open_Cloud_Studio.cmd](Open_Cloud_Studio.cmd) | 静态造型与材质预览 |

## 造型和动画

- [序列与交接指南](docs/sequence-handoff.md) 介绍版本切换、跨目录复制、接收端摘要校验和工程回退。
- [天光云影使用指南](天光云影%201.6%20使用指南.md) 介绍四组配方、完整档、轻量档和恢复原色。
- [造型与光照手册](使用说明.md) 包含控制球、模型转云、五种布尔组合、六层噪声、太阳跟随、三种光照模式和缓存管理。
- [逐帧采样指南](逐影流云%201.5%20使用指南.md) 记录关键帧、形态键、修改器、逐帧模型和坏帧修复。
- [风场与云海指南](风生云起%201.4%20使用指南.md) 介绍高度曲线、六种动画配方、局部风场、分层和共享实例。

## 构建与验证

在仓库根目录运行。基础检查和接收端验证只需 Python 3.11 或更高版本。下面两条命令在临时目录重复构建，并只读核对已有安装包的内容与 SHA-256。

```powershell
python -B tests/v17/check.py
python -B tests/package.py --verify re-cloud-2.0.3.zip --sha256 164118022ba5f1bc883212fe826e3e760c0871b2d5ad261896b8d484107cc9eb
```

`--archive` 会严格比较两次重建与指定 ZIP 的每个字节。请使用与发布包相同的压缩环境，本轮为 Windows x64、Python 3.14.7 和 zlib-ng 2.2.4。[跨环境对照](docs/reviews/1.7.0/compression_report.json)记录了压缩差异。自行生成新安装包时，运行 `python -B tests/package.py` 会替换仓库根目录下的同版本 ZIP，请先备份。

GPU 验收需要将 `BLENDER_EXE` 指向 Blender。播放素材缺失时会单列跳过项。专项使用隔离配置。历史对照需另备 1.8.1 和 1.9.0 等对应版本的安装包，给各次运行指定不同的新目录。基线命令按旧包的已知问题断言，成功时显示 `REPRODUCED`。

```powershell
python -B tests/v17/check.py --archive re-cloud-2.0.3.zip
python -B tests/v17/gpu.py $env:BLENDER_EXE --probe
python -B tests/v17/gpu.py $env:BLENDER_EXE --archive re-cloud-2.0.3.zip --legacy
python -B tests/v19/check.py $env:BLENDER_EXE releases/qa21/core-test --archive re-cloud-2.0.3.zip
python -B tests/v20/check.py $env:BLENDER_EXE releases/qa21/old-test --baseline
python -B tests/v20/check.py $env:BLENDER_EXE releases/qa21/new-test --archive re-cloud-2.0.3.zip
```

修改 `cumulus.cu` 时，在 `CUDA_NVRTC_DIR` 或 `CUDA_PATH\bin` 提供 NVRTC 及 builtins DLL，再运行 `python tools/compile_ptx.py`。第三方编译器与本地缓存均不随仓库分发。
