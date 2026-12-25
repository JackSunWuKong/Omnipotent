"""Manual playback smoke test. Importing this module must not start a download."""


def main():
    import os
    from downloader import Downloader
    from main_ui import open_media_with_system

    save_dir = os.path.join(os.path.expanduser('~'), 'Downloads', 'UniversalScraper')
    dl = Downloader(save_dir)
    sample_m3u8 = 'https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8'
    ok, target_path = dl.download_m3u8(sample_m3u8, referer='', suggested_name='测试成功播放的电影.mp4')
    print('Download result:', ok, target_path)
    if not ok or not os.path.isfile(target_path) or not os.path.getsize(target_path):
        raise SystemExit('未生成有效文件')
    print(f'文件已生成: {target_path} (大小: {os.path.getsize(target_path)} 字节)')
    open_media_with_system(target_path)


if __name__ == '__main__':
    main()
