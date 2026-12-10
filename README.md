<div align="center">
<img src="docs/banner.png" width="100%" alt="帧藏 · 视觉参考资产库" />

# 帧藏 · ZhenCang

**散在硬盘里的参考素材，收进一个能用的库。**

[![最新版本](https://img.shields.io/github/v/release/lirui980214-eng/zhencang-windows?color=ff8a3d&label=最新版本)](https://github.com/lirui980214-eng/zhencang-windows/releases/latest) [![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4)](#下载与安装) [![官网](https://img.shields.io/badge/%E5%AE%98%E5%9B%89-zhencang.xyz-ff8a3d)](https://zhencang.xyz) [![技术栈](https://img.shields.io/badge/Python-FastAPI-009688)](#从源码构建)

**[下载 Windows 版](https://zhencang.xyz/download)** · [官网](https://zhencang.xyz) · [使用手册](docs/使用手册.md) · [更新记录](#版本记录) · [反馈问题](https://github.com/lirui980214-eng/zhencang-windows/issues)
</div>

做动画、短剧、漫剧的人，时间多半花在找参考上。
图片在 D 盘，视频在移动硬盘，提示词在记事本，网址在浏览器书签。
帧藏把它们收进一个本机窗口：入库、打标、检索、就地播放对比，素材始终留在自己硬盘。

![帧藏首页：九个板块的分类入口与素材卡片墙](docs/images/readme/home.webp)

升级到 1.0.48 后，安装包从 151 MB 降到 111 MB，装机体积从 1420 MB 降到 1036 MB，界面和功能一条没少。

## 往里拖一次，几千条素材就有了索引

- **本地目录一键扫描**：指一个文件夹，图片、视频、音乐、SKILL.md 同时入库，封面、时长、分辨率自动抽。
- **原文件不复制不搬动**：库里只存路径和缩略图，删掉索引也不会伤到你的素材；换硬盘只改扫描根目录。
- **提示词跟着素材走**：同目录有同名 `.txt`，或目录里有「提示词 / prompt / 反推 / 咒语」字样的文本，扫描时自动写进对应条目的提示词字段；只填空位，不覆盖你手改过的内容。
- **网页上传也归档**：拖进网页的图片、视频、SKILL.md 直接落进素材库目录，和扫描进来的没有区别。

## 五类条目，一个检索框

![视频板块：卡片带时长与分辨率，点开就地播放](docs/images/readme/video.webp)

| 条目 | 存什么 | 怎么用 |
| --- | --- | --- |
| 图片 | 索引 + 缩略图缓存 | 网格卡片墙，点开看大图与原路径 |
| 视频 | 索引 + 首帧封面 + 时长分辨率 | 卡片直接播，可拖进度，支持多版本并排对比 |
| 音乐 | 索引 + 时长 | 卡片播放 + 底部播放条，可按标签批量归档 |
| 链接 | URL 与备注 | 域名卡片，带封面、账号密码备注，一键打开 |
| SKILL | 每个 SKILL.md 的全文索引 | 点开直接读全文，内置与自建分开列出 |

- **按标签找，不翻文件夹**：人物、场景、动作、情绪多维标签，配搜索与筛选，几千条素材里定位一条只要几秒。
- **标签即归档**：音乐与素材可以按标签批量归到子目录，标签体系和硬盘结构保持一致。
- **详情页看全**：路径、大小、格式、来源、提示词、同源多版本，一处看全。

## 音乐：库里的和网上的，一页听完

![音乐板块：库内 25 首与右侧在线搜歌、调音入口](docs/images/readme/music.webp)

- **库内播放**：导入的音乐直接播，底部播放条常驻，切歌不用开第二个播放器。
- **在线搜歌**：接 19 个音源脚本，本机起一个轻量宿主（127.0.0.1:8850）取链，搜到的歌可以直接落进库里。
- **调音入口**：右侧一键进帧藏调音，改完的音轨仍归到同一条素材。

## 网址、技能、文档，也别散着

![链接板块：域名卡片与标签](docs/images/readme/links.webp)

![skill 板块：内置与自建分列，可检索全文](docs/images/readme/skill.webp)

- **链接**：收藏的网站按域名出卡片，自动抓封面，备注账号密码，点开即走。
- **SKILL**：把散落的 SKILL.md 全部归档成可检索条目，79 条以上，内置与自建分开标记，点开就是全文。
- **文档**：说明类 HTML（流程、规范、对照表）存成卡片，检索框里和素材一起搜。

## 硬盘该清了，也在这里

![清理板块：按盘扫描重复文件](docs/images/readme/clean.webp)

- **按盘扫**：C / D / E / F 一起扫，按大小与哈希判重，重复组列清楚。
- **先看清再删**：每组展开能看到每份文件的路径、大小、修改时间，默认只标记不建议删。
- **顺手看占用**：扫描结果按体积排序，哪类文件在吃硬盘一眼看明白。

## 影视：动漫和剧集，直接在库里看

![影视板块：继续看、热门推荐](docs/images/readme/anime.webp)

- **片源聚合**：动漫与影视的目录、简介、分集，统一在库内浏览。
- **内置播放内核**：mpv 内核 + 播控条，进度、字幕、清晰度都在自己手里，不依赖外部播放器。
- **接着上次看**：「继续看」保留断点，换集不用重新找。

## AI：同一个窗口里问

![AI 板块：内嵌对话，已登录账号直接可用](docs/images/readme/ai.webp)

- **内嵌对话**：豆包、扣子、DeepSeek 等切着用，不用来回切浏览器。
- **账号已登录**：登录状态保存在本机，打开就是可用状态。
- **素材能直接问**：库里的提示词、标签、路径可以随时丢进对话里改。

## 九个板块，一张表看完

| 板块 | 干什么 |
| --- | --- |
| 图片 / 视频 / 音乐 | 入库、标签、筛选、就地播放与下载 |
| 链接 | 网址收藏，带封面与账号备注 |
| SKILL | SKILL.md 全文归档与检索 |
| 文档 | 内置说明类 HTML 卡片 |
| 清理 | 按盘扫重复文件 |
| 影视 | 动漫 / 剧集浏览与播放内核 |
| AI | 内嵌对话窗口 |
| 设置 | 扫描根目录、账号授权、更新与备份 |

## 下载与安装

前往 **[官网下载页](https://zhencang.xyz/download)**，或在本仓库的 [Releases](https://github.com/lirui980214-eng/zhencang-windows/releases/latest) 取安装包镜像：

| 文件 | 说明 |
| --- | --- |
| `帧藏_Setup_1.0.48.exe` | **推荐**。双击安装，111 MB，可选安装位置 |
| 官网下载页 | 正式渠道，同时提供版本记录与校验值 |
| Releases | 安装包镜像备份，正式版本与授权以官网为准 |

**系统**：Windows 10 / 11 x64。需要 WebView2 运行时（Win11 自带，Win10 缺了安装器会提示）。

**更新**：客户端里点检查更新，新版下载完成后弹窗提示覆盖安装；也可以直接下载新安装包覆盖，设置与素材库都保留。

当前安装包未做商业代码签名，Windows 可能提示未知发布者，请核对官网来源与文件校验值。

## 版本记录

| 版本 | 日期 | 大小 | 主要变化 |
| --- | --- | --- | --- |
| [1.0.48](https://zhencang.xyz/download) | 12-10 | 111.5 MB | 日志超 5 MB 自动切分；装机体积 1420 → 1036 MB |
| [1.0.47](https://zhencang.xyz/download) | 12-03 | 151 MB | 修自动更新装不上：先清残留宿主再静默装 |
| [1.0.46](https://zhencang.xyz/download) | 12-03 | 151 MB | 新增版本比对接口，检查更新真正生效 |
| [1.0.45](https://zhencang.xyz/download) | 12-03 | 151 MB | 登录不再弹保存密码，更新改弹窗覆盖安装 |

<details>
<summary><b>账号与授权</b></summary>

- 客户端启动用账号登录，向中心服务 `https://zhencang.xyz` 校验授权状态，未授权只读不可用。
- **素材不上传**：中心只保存账号与授权记录，图片、视频、音乐、SKILL.md 全部留在本机。
- 一台设备一个登录态，换机用同一账号登录即可；授权到期在个人中心看剩余时间。
- 官网账号、下载、版本记录都在 [zhencang.xyz](https://zhencang.xyz)，GitHub 只放源码与安装包镜像。

</details>

<details>
<summary><b>数据放在哪，会不会被读走</b></summary>

- 索引库 `gallery.db`、全量索引 `data/index.json`、缩略图缓存都在本机安装目录下，可整体备份或迁移。
- 客户端只索引你指定扫描的目录，不遍历其他磁盘，不读取与素材无关的个人文件。
- 除了登录校验与在线搜歌取链，没有对外上传通路；在线搜歌只在搜歌时访问音源，不落库不上传。
- 联网只发生在：账号登录与心跳、检查更新、在线搜歌、影视片源、AI 对话（走你选的那家服务）。

</details>

<details>
<summary><b>从源码构建</b></summary>

需要 Python 3.11+、Node（在线搜歌宿主用）、ffmpeg / mpv / yt-dlp 内核工具。

```powershell
pip install -r requirements.txt
python app.py            # 服务起在 http://127.0.0.1:8848，仅本机调试地址
```

打包：

```powershell
pyinstaller VisualAssetLib.spec     # 产出 dist\ZhenCang\
ISCC tools\ZhenCang.iss             # 产出安装包
```

版本号以 `license.py` 的 `APP_VERSION` 为准，需与 `tools\ZhenCang.iss` 的 `MyAppVersion` 保持一致。

仓库结构：`app.py` 装配入口、`zc_core.py` 共享层、`routers/` 十个板块路由、`web/` 前端源码、`tools/` 打包与内嵌工具、`docs/` 手册与结构说明。详见 [代码结构](docs/代码结构.md)。

</details>

## 说明与致谢

源码公开供阅读、学习与本机自建；**商业使用、二次分发、改名再发布请先联系授权**。

第三方组件：ffmpeg、mpv、yt-dlp 及在线搜歌音源脚本沿用各自许可；界面图标与品牌标识仅用于帧藏本身，不代表官方合作。

安装包与授权问题走官网 [zhencang.xyz](https://zhencang.xyz)，代码问题开 [Issue](https://github.com/lirui980214-eng/zhencang-windows/issues)。
