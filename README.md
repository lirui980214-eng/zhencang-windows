# 帧藏 · 视觉参考资产库（Windows 客户端）

**官网** https://zhencang.xyz 　|　 **下载** https://zhencang.xyz/download 　|　 **注册** https://zhencang.xyz/register

给动画、短剧、漫剧创作者用的视觉参考资产库：素材入库、标签检索、镜头对比、播放器直看，
全部跑在自己电脑上，一个窗口管住几千条参考素材。

> GitHub 上的 Release 是安装包的镜像备份；**正式版本、账号与授权以官网为准**。

## 它解决什么

做片子最耗时间的不是软件，是找参考。

- **素材统一入库** —— 本地文件夹一键入库，封面、时长、分辨率自动识别
- **按标签检索** —— 人物、场景、动作、情绪多维标签，配合搜索与筛选
- **就地播放对比** —— 库内直接播，同一片段多版本并排看
- **不离开本机** —— 素材与索引都在自己硬盘，云端只记账号与授权状态

## 板块

| 板块 | 干什么 |
|---|---|
| 图片 / 视频 / 音乐 | 三类素材的入库、标签、筛选、播放与下载 |
| 链接 | 网址收藏，带封面、账号密码备注 |
| skill | SKILL.md 归档，79+ 条可检索 |
| 文档 | 内置说明类 HTML 卡片 |
| 清理 | 按盘扫重复文件 |
| 影视 | 动漫 / 影视片源浏览与播放内核 |
| AI | 内嵌对话窗口，可切豆包 / 扣子 / DeepSeek 等 |

## 技术栈

- 服务端：Python + FastAPI + SQLite（单进程，本地回环监听）
- 前端：原生 HTML / CSS / JS，无框架依赖
- 客户端：WebView2 宿主 + PyInstaller 打包 + Inno Setup 安装器
- 内核工具：ffmpeg / mpv / yt-dlp

## 仓库结构

```
app.py             装配入口：建 app、挂路由、启动初始化
zc_core.py         共享层：配置、鉴权、跨板块工具
routers/           10 个板块路由（auth license settings media items docs music video film proxy）
web/               前端源码（index.html、app.js、style.css、anime/）
tools/             打包脚本与内嵌工具（Inno Setup 脚本、播放内核、网关证书）
docs/              使用手册与代码结构说明
VisualAssetLib.spec  PyInstaller 打包配置
```

## 本地跑（源码模式）

```bash
pip install -r requirements.txt
python app.py            # 服务起在 http://127.0.0.1:8848
```

这个 `127.0.0.1:8848` 只是本机调试地址，不是官网，也不是对外服务。

## 打包

```bash
pyinstaller VisualAssetLib.spec          # 产出 dist\ZhenCang\
ISCC tools\ZhenCang.iss                  # 产出安装包
```

版本号以 `license.py` 的 `APP_VERSION` 为准，需与 `tools\ZhenCang.iss` 的 `MyAppVersion` 一致。

## 授权

客户端启动时用账号登录，向中心服务（`https://zhencang.xyz`）校验授权状态。
素材本身不上传，中心只保存账号与授权记录。

## 更多文档

- 完整使用手册：[docs/使用手册.md](docs/使用手册.md)
- 代码结构与打包链路：[docs/代码结构.md](docs/代码结构.md)
