import os
import sys
import subprocess
from pathlib import Path
from typing import Optional, List, Tuple


# ========== 在这里配置要转换的路径 ==========
# 可填入文件或文件夹路径，支持多个；文件夹会递归处理 .m4a
INPUTS = [
    # 示例：文件夹
    r"D:\pythonpro\xy.m4a",
    # 示例：单个文件
    # r"D:\music_m4a\example.m4a",
]

# 输出目录：
# - 为 None 时：与源文件同目录生成 .mp3
# - 为具体路径时：文件模式直接输出到该目录；目录模式保留相对目录结构
OUTPUT_DIR= r"D:\pythonpro"

# 转码参数
BITRATE = "192k"      # mp3 码率
SAMPLERATE = 44100     # 采样率
CHANNELS = 2           # 声道数（1=单声道，2=立体声）
OVERWRITE = False      # 是否覆盖已存在的 mp3


def _ensure_deps():
    """确保依赖库可用：imageio-ffmpeg（提供独立的 ffmpeg 可执行文件）。"""
    try:
        import imageio_ffmpeg  # noqa: F401
    except Exception:
        msg = (
            "缺少依赖，请先安装：\n"
            "  pip install imageio-ffmpeg\n\n"
            "说明：imageio-ffmpeg 会自动提供独立的 ffmpeg 可执行文件，\n"
            "不依赖系统安装的 ffmpeg。"
        )
        print(msg, file=sys.stderr)
        raise


def ensure_parent_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def build_output_path(input_path: Path, out_root: Optional[Path], root_base: Optional[Path]) -> Path:
    """
    计算输出 mp3 路径：
    - 文件模式：若指定 out_root，则输出到 out_root/同名.mp3；否则与源文件同目录。
    - 目录模式：若指定 out_root，则在 out_root 下保留相对目录结构。
    """
    target_name = input_path.with_suffix(".mp3").name
    if out_root is None:
        return input_path.with_suffix(".mp3")

    if root_base is None:
        return out_root / target_name

    try:
        rel = input_path.parent.relative_to(root_base)
    except ValueError:
        rel = Path()
    return out_root / rel / target_name


def iter_m4a_files(root: Path) -> List[Path]:
    files: List[Path] = []
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() == ".m4a":
            files.append(p)
    return files


def convert_one_ffmpeg(
    ffmpeg_exe: str,
    src: Path,
    dst: Path,
    *,
    overwrite: bool,
    bitrate: str,
    samplerate: int,
    channels: int,
) -> Tuple[bool, str]:
    """使用 imageio-ffmpeg 提供的 ffmpeg 可执行文件进行转换。"""
    if not src.exists():
        return False, f"源文件不存在: {src}"
    if dst.exists() and not overwrite:
        return False, f"已存在(跳过，设 OVERWRITE=True 可覆盖): {dst}"

    ensure_parent_dir(dst)

    cmd: List[str] = [
        ffmpeg_exe,
        "-y" if overwrite else "-n",
        "-i",
        str(src),
        "-vn",
        "-ar",
        str(samplerate),
        "-ac",
        str(channels),
        "-b:a",
        str(bitrate),
        str(dst),
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError as e:
        return False, f"无法执行 ffmpeg（{ffmpeg_exe}）：{e}"

    if res.returncode != 0:
        tail = (res.stderr or res.stdout or "").splitlines()
        last = tail[-1] if tail else "未知错误"
        return False, f"转换失败: {src} -> {dst}\n{last}"

    try:
        st = src.stat()
        os.utime(dst, (st.st_atime, st.st_mtime))
    except Exception:
        pass

    return True, f"完成: {src.name} -> {dst.name}"


def run() -> int:
    _ensure_deps()

    # 获取 imageio-ffmpeg 提供的 ffmpeg 可执行文件路径
    import imageio_ffmpeg

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    out_root = Path(OUTPUT_DIR).resolve() if OUTPUT_DIR else None

    total = 0
    done = 0
    skipped = 0
    failed = 0

    for inp in INPUTS:
        p = Path(inp).resolve()
        if not p.exists():
            print(f"输入路径不存在: {p}", file=sys.stderr)
            failed += 1
            continue

        if p.is_file():
            if p.suffix.lower() != ".m4a":
                print(f"跳过（非 .m4a 文件）: {p}")
                skipped += 1
                continue
            dst = build_output_path(p, out_root, None)
            total += 1
            changed, msg = convert_one_ffmpeg(
                ffmpeg_exe,
                p,
                dst,
                overwrite=OVERWRITE,
                bitrate=BITRATE,
                samplerate=SAMPLERATE,
                channels=CHANNELS,
            )
            print(msg)
            if changed:
                done += 1
            else:
                if msg.startswith("已存在"):
                    skipped += 1
                else:
                    failed += 1
        else:
            files = iter_m4a_files(p)
            if not files:
                print(f"目录下未找到 .m4a: {p}")
                continue
            for f in files:
                dst = build_output_path(f, out_root, p)
                total += 1
                changed, msg = convert_one_ffmpeg(
                    ffmpeg_exe,
                    f,
                    dst,
                    overwrite=OVERWRITE,
                    bitrate=BITRATE,
                    samplerate=SAMPLERATE,
                    channels=CHANNELS,
                )
                print(msg)
                if changed:
                    done += 1
                else:
                    if msg.startswith("已存在"):
                        skipped += 1
                    else:
                        failed += 1

    summary = f"完成 {done}/{total}，跳过 {skipped}，失败 {failed}。"
    if failed:
        print(summary, file=sys.stderr)
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
