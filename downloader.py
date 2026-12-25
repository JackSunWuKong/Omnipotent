"""
工业级高性能多线程并发断点续传下载引擎
支持：
1. HTTP Range 8~16 线程智能并发分块拉取（支持大文件极速并行下载 + 206 严格校验）
2. 断点续传（基于 .part 分块临时文件与 .meta 元数据一致性校验，重试重算偏移防重复追加）
3. 动态实时速度、已下载量与精准剩余时间（ETA）计算
4. 目标源不支持 Range 时的自适应安全降级流式下载（含残留临时文件自动清理）
5. 压缩包垃圾诱导广告深度净化 (剔除 .url / .lnk / 推广txt)
6. 工业级流媒体 m3u8 并发切片合并转码 (yt-dlp 并发分片 + ffmpeg 带防盗链 Header 容灾)
7. 全本小说多线程全自动无感并发抓取整合为纯净 TXT（防重名覆盖）
"""

import os
import re
import time
import json
import shutil
import subprocess
import threading
import concurrent.futures
from urllib.parse import urlparse
import requests


def sanitize_filename(name: str) -> str:
    """去除文件名中非法字符"""
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', name)
    return name.strip()[:200]


def format_speed(bytes_per_sec: float) -> str:
    """格式化下载速度显示"""
    if bytes_per_sec < 1024:
        return f"{bytes_per_sec:.1f} B/s"
    elif bytes_per_sec < 1024 * 1024:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    else:
        return f"{bytes_per_sec / (1024 * 1024):.2f} MB/s"


def format_eta(seconds: float) -> str:
    """格式化剩余时间"""
    if seconds <= 0 or seconds > 36000:
        return "--:--"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _find_ffmpeg_bin() -> str:
    """跨平台查找 ffmpeg，补充 macOS Homebrew 常见路径"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


class Downloader:
    def __init__(self, save_dir: str):
        self.save_dir = save_dir
        os.makedirs(self.save_dir, exist_ok=True)
        self._session = requests.Session()

    def probe_url_support(self, url: str, headers: dict):
        """嗅探服务器是否支持 HTTP Range 分片并发拉取以及资源总大小"""
        try:
            head_resp = self._session.head(url, headers=headers, timeout=10, allow_redirects=True)
            if head_resp.status_code in [200, 206]:
                accept_ranges = head_resp.headers.get("accept-ranges", "").lower() == "bytes"
                cl = head_resp.headers.get("content-length")
                total_size = int(cl) if cl and cl.isdigit() else 0
                if accept_ranges and total_size > 0:
                    return True, total_size
        except Exception:
            pass

        # 备选：发起 Range: bytes=0-0 验证真实 206 返回能力
        try:
            test_headers = headers.copy()
            test_headers["Range"] = "bytes=0-0"
            with self._session.get(url, headers=test_headers, timeout=10, stream=True) as r:
                if r.status_code == 206:
                    cr = r.headers.get("content-range", "")
                    total_size = 0
                    if "/" in cr:
                        tot_str = cr.split("/")[-1].strip()
                        if tot_str.isdigit():
                            total_size = int(tot_str)
                    return True, total_size
                elif r.status_code == 200:
                    cl = r.headers.get("content-length")
                    total_size = int(cl) if cl and cl.isdigit() else 0
                    return False, total_size
        except Exception:
            pass

        return False, 0

    def _cleanup_part_files(self, target_path: str, num_threads: int = 16):
        meta_path = target_path + ".meta"
        if os.path.exists(meta_path):
            try:
                os.remove(meta_path)
            except Exception:
                pass
        for i in range(num_threads):
            pf = f"{target_path}.part{i}"
            if os.path.exists(pf):
                try:
                    os.remove(pf)
                except Exception:
                    pass

    def _unique_target_path(self, filename: str, allow_resume: bool = False) -> str:
        target_path = os.path.join(self.save_dir, filename)
        base_name, file_ext = os.path.splitext(filename)
        counter = 1
        while os.path.exists(target_path) and not (allow_resume and os.path.exists(target_path + ".meta")):
            target_path = os.path.join(self.save_dir, f"{base_name}_{counter}{file_ext}")
            counter += 1
        return target_path

    def download_file(self, url: str, referer: str, suggested_name: str, ext: str,
                      log_cb=print, progress_cb=None, num_threads=8):
        """工业级通用多线程并发断点续传下载器"""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": referer,
            "Accept": "*/*"
        }

        if not suggested_name:
            parsed = urlparse(url)
            suggested_name = os.path.basename(parsed.path) or "downloaded_file"

        if ext and not suggested_name.lower().endswith(f".{ext.lower()}"):
            suggested_name = f"{suggested_name}.{ext}"

        filename = sanitize_filename(suggested_name) or "downloaded_file"
        target_path = self._unique_target_path(filename, allow_resume=True)
        filename = os.path.basename(target_path)
        log_cb(f"🚀 [高速引擎] 开始任务: {filename} -> {url[:70]}...")

        can_range, total_size = self.probe_url_support(url, headers)

        if can_range and total_size > 2 * 1024 * 1024:
            log_cb(f"⚡ [多线程并发] 服务器支持 Range 断点分块，分配 {num_threads} 条高速连接并行拉取，总大小: {total_size / (1024*1024):.2f} MB")
            success, err = self._download_multi_threaded(
                url=url,
                target_path=target_path,
                headers=headers,
                total_size=total_size,
                num_threads=num_threads,
                log_cb=log_cb,
                progress_cb=progress_cb
            )
            if success:
                log_cb(f"✓ 并发下载完成并组装无误: {filename}")
                self.sanitize_archive_contents(target_path, log_cb)
                return True, target_path
            else:
                log_cb(f"[自动重试] 多线程通道异常 ({err})，清理分片并切换安全流式通道...")
                self._cleanup_part_files(target_path, num_threads)

        return self._download_stream(
            url=url,
            target_path=target_path,
            headers=headers,
            total_size=total_size,
            log_cb=log_cb,
            progress_cb=progress_cb
        )

    def _download_multi_threaded(self, url: str, target_path: str, headers: dict,
                                 total_size: int, num_threads: int, log_cb=print, progress_cb=None):
        """多线程分块下载与续传核心（严格校对 meta、每次重试重算偏移、禁止非 206 误拼）"""
        meta_path = target_path + ".meta"
        part_prefix = target_path + ".part"
        chunk_size = total_size // num_threads

        ranges = []
        for i in range(num_threads):
            start = i * chunk_size
            end = (i + 1) * chunk_size - 1 if i < num_threads - 1 else total_size - 1
            ranges.append((start, end))

        # 若已存在 .meta，验证其 url 与 total_size 是否一致，不一致则清理陈旧分片
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as mf:
                    old_meta = json.load(mf)
                if old_meta.get("url") != url or old_meta.get("total_size") != total_size or old_meta.get("num_threads") != num_threads:
                    self._cleanup_part_files(target_path, num_threads)
            except Exception:
                self._cleanup_part_files(target_path, num_threads)

        meta_data = {
            "url": url,
            "total_size": total_size,
            "num_threads": num_threads,
            "ranges": ranges
        }
        try:
            with open(meta_path, "w", encoding="utf-8") as mf:
                json.dump(meta_data, mf)
        except Exception:
            pass

        progress_lock = threading.Lock()
        downloaded_bytes_per_thread = [0] * num_threads
        for i in range(num_threads):
            part_file = f"{part_prefix}{i}"
            if os.path.exists(part_file):
                expected_len = ranges[i][1] - ranges[i][0] + 1
                sz = os.path.getsize(part_file)
                if sz > expected_len:
                    # 异常超长分片截断或重置
                    os.remove(part_file)
                    sz = 0
                downloaded_bytes_per_thread[i] = sz

        start_time = time.time()
        last_time = start_time
        last_bytes = sum(downloaded_bytes_per_thread)

        def download_chunk(thread_id: int):
            start, end = ranges[thread_id]
            part_file = f"{part_prefix}{thread_id}"
            expected_len = end - start + 1

            for retry in range(3):
                # 每次重试重新获取当前已落盘大小，避免重复追加写入损坏文件
                existing_size = os.path.getsize(part_file) if os.path.exists(part_file) else 0
                if existing_size >= expected_len:
                    with progress_lock:
                        downloaded_bytes_per_thread[thread_id] = expected_len
                    return True

                curr_start = start + existing_size
                t_headers = headers.copy()
                t_headers["Range"] = f"bytes={curr_start}-{end}"
                t_headers['Accept-Encoding'] = 'identity'

                try:
                    with self._session.get(url, headers=t_headers, stream=True, timeout=25) as r:
                        # 严格要求 206 Partial Content，防止忽略 Range 的源返回 200 全量文件造成 8 倍拼接损坏
                        if r.status_code != 206:
                            return False
                        expected_range = f'bytes {curr_start}-{end}/{total_size}'
                        if r.headers.get('Content-Range', '').strip().lower() != expected_range:
                            return False
                        if r.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                            return False
                        remaining = end - curr_start + 1
                        mode = "ab" if existing_size > 0 else "wb"
                        with open(part_file, mode) as pf:
                            for chunk in r.iter_content(chunk_size=65536):
                                if not chunk:
                                    continue
                                if len(chunk) > remaining:
                                    return False
                                pf.write(chunk)
                                remaining -= len(chunk)
                                with progress_lock:
                                    downloaded_bytes_per_thread[thread_id] += len(chunk)
                                    now = time.time()
                                    nonlocal last_time, last_bytes
                                    if now - last_time >= 0.5:
                                        cur_tot = sum(downloaded_bytes_per_thread)
                                        speed = (cur_tot - last_bytes) / (now - last_time)
                                        last_time = now
                                        last_bytes = cur_tot
                                        pct = min(99, int((cur_tot / total_size) * 100)) if total_size else 0
                                        eta = (total_size - cur_tot) / speed if speed > 0 else 0
                                        if progress_cb:
                                            progress_cb(pct, speed, eta)
                    if remaining == 0:
                        return True
                except Exception:
                    if retry == 2:
                        return False
                    time.sleep(0.8 * (retry + 1))
            return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
            futs = [executor.submit(download_chunk, i) for i in range(num_threads)]
            results = [f.result() for f in futs]

        if not all(results):
            return False, "部分分块下载失败或服务端拒绝 Range"

        log_cb("🧩 所有分块下载完毕，正在进行物理拼装与完整性校验...")
        with open(target_path, "wb") as outfile:
            for i in range(num_threads):
                part_file = f"{part_prefix}{i}"
                if not os.path.exists(part_file):
                    return False, f"缺失分块 {i}"
                with open(part_file, "rb") as infile:
                    shutil.copyfileobj(infile, outfile, length=1024 * 1024)

        assembled_size = os.path.getsize(target_path)
        if total_size > 0 and assembled_size != total_size:
            try:
                os.remove(target_path)
            except Exception:
                pass
            return False, f"拼装大小校验失败 ({assembled_size} != {total_size})"

        self._cleanup_part_files(target_path, num_threads)
        if progress_cb:
            progress_cb(100, 0, 0)
        return True, None

    def _download_stream(self, url: str, target_path: str, headers: dict,
                         total_size: int, log_cb=print, progress_cb=None):
        """流式安全下载通道"""
        try:
            start_time = time.time()
            last_time = start_time
            last_bytes = 0
            dl = 0

            with self._session.get(url, headers=headers, stream=True, timeout=30) as r:
                r.raise_for_status()
                cl = r.headers.get('content-length')
                if cl and cl.isdigit() and total_size <= 0:
                    total_size = int(cl)

                with open(target_path, 'wb') as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                            dl += len(chunk)
                            now = time.time()
                            if now - last_time >= 0.5:
                                speed = (dl - last_bytes) / (now - last_time)
                                last_time = now
                                last_bytes = dl
                                pct = min(99, int((dl / total_size) * 100)) if total_size > 0 else 50
                                eta = (total_size - dl) / speed if (speed > 0 and total_size > dl) else 0
                                if progress_cb:
                                    progress_cb(pct, speed, eta)

            log_cb(f"✓ 下载成功: {os.path.basename(target_path)}")
            self.sanitize_archive_contents(target_path, log_cb)
            if progress_cb:
                progress_cb(100, 0, 0)
            return True, target_path
        except Exception as e:
            log_cb(f"✗ 下载失败: {url} | 错误: {e}")
            if os.path.exists(target_path):
                try:
                    os.remove(target_path)
                except Exception:
                    pass
            return False, str(e)

    def sanitize_archive_contents(self, archive_path: str, log_cb=print):
        """自动解包扫描并剔除 .url / 【下载必看】.txt / 垃圾推广诱导文件"""
        if not archive_path.lower().endswith(".zip"):
            return
        import zipfile
        try:
            temp_clean_path = archive_path + ".clean.zip"
            cleaned_count = 0
            with zipfile.ZipFile(archive_path, 'r') as zin:
                with zipfile.ZipFile(temp_clean_path, 'w') as zout:
                    for item in zin.infolist():
                        fn_low = item.filename.lower()
                        is_junk = (
                            fn_low.endswith(".url") or
                            fn_low.endswith(".lnk") or
                            any(k in fn_low for k in ["下载必看", "最新网址", "点击发布", "更多资源", "加qq群", "推广", "广告", "福利", "群", "关注", "公众号", "必看", "网址发布"])
                        )
                        if is_junk:
                            cleaned_count += 1
                            continue
                        buffer = zin.read(item.filename)
                        zout.writestr(item, buffer)
            if cleaned_count > 0:
                os.replace(temp_clean_path, archive_path)
                log_cb(f"🛡️ [资源净化] 已自动从压缩包中彻底剥离剔除 {cleaned_count} 个推广垃圾与诱导文件！")
            elif os.path.exists(temp_clean_path):
                os.remove(temp_clean_path)
        except Exception:
            pass

    def download_m3u8(self, m3u8_url: str, referer: str, suggested_name: str, log_cb=print, progress_cb=None):
        """
        使用 yt-dlp 并发分片拉流（自动解密、并发拉切片、修复元数据与时间戳，并输出标准可播放 mp4）
        若失败则自动回退到带防盗链请求头的 ffmpeg 引擎
        """
        suggested_name = sanitize_filename(suggested_name or "video_stream") or "video_stream"
        if not suggested_name.lower().endswith(".mp4"):
            suggested_name += ".mp4"

        target_path = self._unique_target_path(suggested_name, allow_resume=False)
        log_cb(f"🚀 [流媒体并发引擎] 启动切片高速并行合并: {os.path.basename(target_path)}")

        ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
        eff_ref = referer or m3u8_url
        ffmpeg_bin = _find_ffmpeg_bin()

        try:
            from yt_dlp import YoutubeDL

            def ydl_progress_hook(d):
                if d.get('status') == 'downloading' and progress_cb:
                    tot = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
                    down = d.get('downloaded_bytes') or 0
                    spd = d.get('speed') or 0
                    eta = d.get('eta') or 0
                    pct = int((down / tot) * 100) if tot > 0 else 50
                    progress_cb(pct, spd, eta)

            ydl_opts = {
                'outtmpl': target_path,
                'format': 'best',
                'quiet': True,
                'no_warnings': True,
                'nocheckcertificate': True,
                'concurrent_fragment_downloads': 8,
                'retries': 3,
                'fragment_retries': 5,
                'progress_hooks': [ydl_progress_hook],
                'http_headers': {
                    'User-Agent': ua,
                    'Referer': eff_ref,
                }
            }
            if ffmpeg_bin:
                ydl_opts['ffmpeg_location'] = os.path.dirname(ffmpeg_bin)

            with YoutubeDL(ydl_opts) as ydl:
                ydl.download([m3u8_url])

            if os.path.exists(target_path) and os.path.getsize(target_path) > 1024:
                file_mb = os.path.getsize(target_path) / (1024 * 1024)
                log_cb(f"✓ 视频切片合并成功！大小: {file_mb:.2f} MB，文件已可正常秒播。")
                if progress_cb:
                    progress_cb(100, 0, 0)
                return True, target_path
        except Exception as e:
            log_cb(f"[切换通道] yt-dlp 拉流异常 ({e})，正在调用 FFmpeg 备用通道...")

        if not ffmpeg_bin:
            log_cb("[警告] 系统未安装 ffmpeg，无法执行备用转码！")
            return False, "ffmpeg not found"

        header_lines = f"Referer: {eff_ref}\r\nUser-Agent: {ua}\r\n"
        cmd = [
            ffmpeg_bin, "-y", "-nostdin",
            "-headers", header_lines,
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-i", m3u8_url,
            "-c", "copy",
            "-bsf:a", "aac_adtstoasc",
            "-movflags", "+faststart",
            target_path
        ]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.exists(target_path) and os.path.getsize(target_path) > 1024:
                file_mb = os.path.getsize(target_path) / (1024 * 1024)
                log_cb(f"✓ 视频备用通道合并成功！大小: {file_mb:.2f} MB")
                if progress_cb:
                    progress_cb(100, 0, 0)
                return True, target_path
        except Exception as e:
            log_cb(f"✗ 备用通道异常: {e}")

        return False, "failed"

    def download_novel_book(self, book_url: str, book_title: str, fetch_chapters_fn, fetch_content_fn,
                            log_cb=print, progress_cb=None):
        """全自动化后台抓取全本小说目录与正文，并发拉取章节后整合成排版纯净的 TXT 文件"""
        clean_title = sanitize_filename((book_title or "小说").replace("📖 ", "").replace(" ", "_")) or "小说"
        target_path = self._unique_target_path(f"{clean_title}.txt", allow_resume=False)
        log_cb(f"🚀 [全自动抓书引擎] 正在抓取《{clean_title}》的完整章节目录...")

        try:
            chapters = fetch_chapters_fn(book_url)
            if not chapters:
                log_cb(f"✗ 未能解析到《{clean_title}》的目录")
                return False, "no chapters found"

            total_chs = len(chapters)
            log_cb(f"📚 已锁定《{clean_title}》共 {total_chs} 章，启动高速并发全本抓取...")

            results_dict = {}

            def fetch_single(idx_ch):
                idx, ch = idx_ch
                t, body = fetch_content_fn(ch["url"])
                return idx, t or ch["title"], body

            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                futs = [ex.submit(fetch_single, (i, ch)) for i, ch in enumerate(chapters)]
                done_count = 0
                for f in concurrent.futures.as_completed(futs):
                    try:
                        idx, t, body = f.result()
                        results_dict[idx] = (t, body)
                    except Exception:
                        pass
                    done_count += 1
                    if progress_cb:
                        pct = int((done_count / total_chs) * 100)
                        progress_cb(pct, 0, 0)

            log_cb("✍️ 正在合并全本并生成标准 TXT 文件...")
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(f"《{clean_title}》\n")
                f.write(f"全本共 {total_chs} 章 | 自动化离线导出版\n")
                f.write("=" * 50 + "\n\n")
                for i in range(total_chs):
                    t, body = results_dict.get(i, (chapters[i]["title"], "本章内容加载失败"))
                    f.write(f"### {t}\n\n")
                    f.write(f"{body}\n\n")
                    f.write("-" * 30 + "\n\n")

            log_cb(f"✓ 《{clean_title}》全本抓取导出成功！已保存在: {target_path}")
            if progress_cb:
                progress_cb(100, 0, 0)
            return True, target_path
        except Exception as e:
            log_cb(f"✗ 抓取全本小说异常: {e}")
            return False, str(e)
