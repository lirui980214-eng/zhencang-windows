"""WebView2 缓存回收。

内嵌站点（抖音 / B站 / 红果 / DeepSeek / 椒图 / 扣子）每个都带一份 WebView2 profile，
放在 tools\\bili-host\\profile-<站点>\\ 下。Cache 类目录纯属可再生数据，用一阵能涨到几百 MB
（实测装完看一小时视频，单抖音就 394MB），客户目录看着全是它。

启动后在后台扫一遍，只有总量过阈值才动手；动的只是 Cache / Code Cache / GPUCache 这些
浏览器自己会重建的目录，Network\\Cookies、Local Storage、Preferences 一概不碰，登录态不受影响。
"""
import os
import shutil

# 低于这个量就不折腾：清了省不下多少，反倒让网页下次首屏重新拉资源
THRESHOLD_MB = 200

CACHE_DIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnCache",
    "ShaderCache",
    "GrShaderCache",
    "Crashpad",
    "component_crx_cache",
    "Subresource Filter",
    "optimization_guide_model_store",
)


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def sweep(host_dir, threshold_mb=THRESHOLD_MB):
    """清理 host_dir 下各 profile 的纯缓存目录，返回释放的字节数。"""
    if not os.path.isdir(host_dir):
        return 0
    try:
        names = os.listdir(host_dir)
    except OSError:
        return 0
    profiles = [n for n in names
                if n.startswith("profile-") and os.path.isdir(os.path.join(host_dir, n))]
    if not profiles:
        return 0

    total = 0
    for n in profiles:
        total += _dir_size(os.path.join(host_dir, n))
    if total < threshold_mb * 1024 * 1024:
        return 0

    freed = 0
    for n in profiles:
        base = os.path.join(host_dir, n)
        roots = [base]
        # 新版 WebView2 把数据放在 EBWebView\\Default 下，旧版直接在 profile 根上
        deep = os.path.join(base, "EBWebView", "Default")
        if os.path.isdir(deep):
            roots.insert(0, deep)
        for r in roots:
            for name in CACHE_DIRS:
                d = os.path.join(r, name)
                if not os.path.isdir(d):
                    continue
                size = _dir_size(d)
                try:
                    shutil.rmtree(d)
                    freed += size
                except OSError:
                    # 宿主正开着这个站点，文件被占用，跳过等下一轮
                    pass
    return freed
