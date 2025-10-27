import os
import re
import uuid
import mimetypes
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from flask import (
    Flask,
    jsonify,
    redirect,
    render_template_string,
    request,
    send_file,
    url_for,
    Response,
    abort,
)
from werkzeug.utils import secure_filename


BASE_DIR = Path(__file__).parent.resolve()
# 允许通过环境变量自定义数据目录，便于容器中挂载持久卷
DATA_DIR = Path(os.environ.get("APP_DATA_DIR", str(BASE_DIR))).resolve()
TMP_DIR = DATA_DIR / "web_tmp"
UPLOAD_DIR = TMP_DIR / "uploads"
OUTPUT_DIR = TMP_DIR / "outputs"
for d in (UPLOAD_DIR, OUTPUT_DIR):
    d.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
# 上传大小限制（MB），默认 256MB，可通过 MAX_CONTENT_MB 覆盖
max_mb = int(os.environ.get("MAX_CONTENT_MB", "256"))
app.config["MAX_CONTENT_LENGTH"] = max_mb * 1024 * 1024


def get_ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:
        raise RuntimeError(
            "缺少依赖：请先安装 imageio-ffmpeg，且首次运行需联网以下载独立 ffmpeg。\n"
            "pip install imageio-ffmpeg"
        ) from e


def parse_formats(text: str) -> Tuple[Set[str], Set[str]]:
    """解析 ffmpeg 输出中的容器格式集合（输入/输出）。
    同时兼容 -formats / -demuxers / -muxers 的行格式；不依赖段落标题。
    返回 (inputs, outputs)。
    """
    inputs: Set[str] = set()
    outputs: Set[str] = set()
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue

        # 1) -formats 的行：两个标志位+名称列表
        # 例如：" DE mov,mp4,m4a,3gp,3g2,mj2  QuickTime / MOV / MPEG-4"
        m1 = re.match(r"^([D\.])([E\.])\s+([A-Za-z0-9_,\-\+\.]+)\b", s)
        if m1:
            d_flag, e_flag, names = m1.groups()
            name_list = [n.strip() for n in names.split(",") if n.strip()]
            if d_flag == "D":
                inputs.update(name_list)
            if e_flag == "E":
                outputs.update(name_list)
            continue

        # 2) -demuxers / -muxers 的行：单标志 + 名称
        # 例如：" D matroska,webm   Matroska/WebM"
        m2 = re.match(r"^[DE]\s+([A-Za-z0-9_,\-\+\.]+)\b", s)
        if m2:
            names = m2.group(1)
            name_list = [n.strip() for n in names.split(",") if n.strip()]
            if s.startswith("D"):
                inputs.update(name_list)
            elif s.startswith("E"):
                outputs.update(name_list)
            continue

    return inputs, outputs


def list_formats() -> Tuple[Set[str], Set[str]]:
    ffmpeg = get_ffmpeg_exe()
    outputs: List[str] = []

    # 收集 -formats / -demuxers / -muxers 的所有文本，然后统一解析
    for arg in ("-formats", "-demuxers", "-muxers"):
        p = subprocess.run([ffmpeg, "-hide_banner", arg], capture_output=True, text=True)
        outputs.append((p.stdout or "") + (p.stderr or ""))

    ins, outs = parse_formats("\n".join(outputs))
    return ins, outs


@app.route("/debug/ffmpeg_text")
def debug_ffmpeg_text():
    """输出原始 ffmpeg 列表文本，便于排查解析问题。"""
    ffmpeg = get_ffmpeg_exe()
    chunks: List[str] = []
    for arg in ("-formats", "-demuxers", "-muxers"):
        p = subprocess.run([ffmpeg, "-hide_banner", arg], capture_output=True, text=True)
        chunks.append(f"===== ffmpeg {arg} (rc={p.returncode}) =====\n")
        chunks.append(p.stdout or "")
        chunks.append(p.stderr or "")
        chunks.append("\n")
    payload = "".join(chunks)
    return Response(payload, mimetype="text/plain; charset=utf-8")


# 常见格式与扩展名映射（不完整，作为下载文件名的友好扩展）。
EXT_MAP: Dict[str, str] = {
    "mp3": "mp3",
    "aac": "aac",
    "ipod": "m4a",  # iPod/MP4 音频
    "mp4": "mp4",
    "matroska": "mkv",
    "webm": "webm",
    "mpegts": "ts",
    "mpeg": "mpg",
    "mov": "mov",
    "avi": "avi",
    "flac": "flac",
    "wav": "wav",
    "ogg": "ogg",
    "opus": "opus",
}

# 当无法解析到任何格式时的保底集合（常见容器）
DEFAULT_INPUTS: Set[str] = {
    "mp3", "aac", "ipod", "flac", "wav", "ogg", "opus",
    "mp4", "mov", "matroska", "webm", "avi", "mpeg", "mpegts",
}
DEFAULT_OUTPUTS: Set[str] = set(DEFAULT_INPUTS)


def build_remux_cmd(ffmpeg: str, src: Path, target_fmt: str, dst: Path) -> List[str]:
    return [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-i",
        str(src),
        "-map",
        "0",
        "-c",
        "copy",
        "-f",
        target_fmt,
        str(dst),
    ]


def build_transcode_cmd(
    ffmpeg: str,
    src: Path,
    target_fmt: str,
    dst: Path,
    *,
    audio_bitrate: str = "192k",
    video_bitrate: str = "1500k",
) -> List[str]:
    # 基础参数
    cmd: List[str] = [ffmpeg, "-hide_banner", "-y", "-i", str(src)]

    # 简单映射：根据目标格式推断音/视频编码。
    audio_only = target_fmt in {"mp3", "aac", "ipod", "flac", "wav", "ogg", "opus"}
    if audio_only:
        # 仅音频转码
        cmd += ["-vn"]
        if target_fmt == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", audio_bitrate]
        elif target_fmt in {"aac", "ipod"}:  # ipod 常用于 m4a
            cmd += ["-c:a", "aac", "-b:a", audio_bitrate]
        elif target_fmt == "ogg":
            cmd += ["-c:a", "libvorbis", "-b:a", audio_bitrate]
        elif target_fmt == "opus":
            cmd += ["-c:a", "libopus", "-b:a", "128k"]
        elif target_fmt == "flac":
            cmd += ["-c:a", "flac", "-compression_level", "5"]
        elif target_fmt == "wav":
            cmd += ["-c:a", "pcm_s16le"]
        else:
            # 未知音频容器，尝试 aac 作为通用
            cmd += ["-c:a", "aac", "-b:a", audio_bitrate]
    else:
        # 视频容器转码
        if target_fmt == "webm":
            cmd += ["-c:v", "libvpx-vp9", "-b:v", "1M", "-c:a", "libopus", "-b:a", "128k"]
        else:
            # mp4, matroska/mkv, mov, avi 等
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "23", "-c:a", "aac", "-b:a", audio_bitrate]

    cmd += ["-f", target_fmt, str(dst)]
    return cmd


INDEX_HTML = """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>文件格式互转 (imageio-ffmpeg)</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, 'Noto Sans SC', sans-serif; margin: 24px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
    @media (max-width: 768px) { .grid { grid-template-columns: 1fr; gap: 16px; } }
    .card { border: 1px solid #ddd; border-radius: 8px; padding: 16px; background: #fff; }
    .formats { max-height: 320px; overflow: auto; border: 1px solid #eee; padding: 8px; border-radius: 8px; }
    .muted { color: #666; font-size: 12px; }
    .banner { padding: 10px 12px; border-radius: 8px; margin: 10px 0 16px; font-size: 14px; }
    .banner.ok { background: #e8f5e9; color: #1b5e20; border: 1px solid #c8e6c9; }
    .banner.err { background: #ffebee; color: #b71c1c; border: 1px solid #ffcdd2; }
    label { display: block; margin-top: 8px; font-size: 14px; }
    input[type="file"] { margin-top: 4px; }
    select, input[type="text"], input[type="number"] { width: 100%; padding: 10px 12px; border:1px solid #e5e5e5; border-radius:8px; font-size:14px; }
    button { padding: 10px 14px; border-radius: 8px; border: 0; background: #0a7cff; color: #fff; cursor: pointer; }
    button:disabled { background: #9bbcf7; cursor: not-allowed; }
  </style>
  <script>
    function filterList(inputId, listId) {
      const q = document.getElementById(inputId).value.toLowerCase();
      const items = document.getElementById(listId).querySelectorAll('li');
      items.forEach(li => {
        const t = li.textContent.toLowerCase();
        li.style.display = t.includes(q) ? '' : 'none';
      });
    }
    document.addEventListener('DOMContentLoaded', function(){
      var form = document.getElementById('convertForm');
      if(form){
        form.addEventListener('submit', function(){
          var btn = document.getElementById('submitBtn');
          if(btn){ btn.disabled = true; btn.textContent = '处理中…'; }
        });
      }
    });
  </script>
</head>
<body>
  <h1>文件格式互转 (imageio-ffmpeg)</h1>
  {% if ok_msg %}<div class="banner ok">{{ ok_msg }}</div>{% endif %}
  {% if err_msg %}<div class="banner err">{{ err_msg }}</div>{% endif %}
  <p class="muted">使用 Python 库 imageio-ffmpeg 提供的独立 ffmpeg，可显示支持的所有容器格式，并在网页端上传文件进行转换。</p>

  <div class="grid">
    <div class="card">
      <h2>上传并转换</h2>
      <form id="convertForm" action="{{ url_for('convert') }}" method="post" enctype="multipart/form-data">
        <label>选择文件
          <input type="file" name="file" required accept="audio/*,video/*,.mp3,.m4a,.aac,.flac,.wav,.ogg,.opus,.mp4,.mkv,.mov,.avi" />
        </label>
        <label>目标格式（容器/复用器 muxer）
          <select name="target_format" required>
            {% for f in output_formats|sort %}
              <option value="{{ f }}">{{ f }}</option>
            {% endfor %}
          </select>
        </label>
        <label>模式
          <select name="mode">
            <option value="remux" selected>快速：只改封装（c copy）</option>
            <option value="transcode">兼容：重新编码（较慢）</option>
          </select>
        </label>
        <label>音频码率（转码时生效，如 192k）
          <input type="text" name="audio_bitrate" value="192k" />
        </label>
        <button id="submitBtn" type="submit">开始转换</button>
      </form>
      <p class="muted">提示：仅改封装不改变编码，速度快但可能因不兼容失败；失败时可改为“重新编码”。</p>
    </div>

    <div class="card">
      <h2>支持的格式</h2>
      <div class="grid" style="grid-template-columns: 1fr 1fr; gap: 16px;">
        <div>
          <h3>可作为输入 (D)</h3>
          <input id="q_in" placeholder="过滤…" oninput="filterList('q_in','in_list')" />
          <div class="formats">
            <ul id="in_list">
              {% for f in input_formats|sort %}
                <li>{{ f }}</li>
              {% endfor %}
            </ul>
          </div>
        </div>
        <div>
          <h3>可作为输出 (E)</h3>
          <input id="q_out" placeholder="过滤…" oninput="filterList('q_out','out_list')" />
          <div class="formats">
            <ul id="out_list">
              {% for f in output_formats|sort %}
                <li>{{ f }}</li>
              {% endfor %}
            </ul>
          </div>
        </div>
      </div>
      <p class="muted">格式列表来自执行 <code>ffmpeg -formats</code> 的解析。</p>
    </div>
  </div>

  <div class="card" style="margin-top:24px;">
    <h2>已转换文件</h2>
    {% if outputs %}
      <ul>
        {% for o in outputs %}
          <li>
            <strong>{{ o.name }}</strong>
            <span class="muted">( {{ o.size_human }} · {{ o.ext }} )</span>
            <div style="margin:8px 0;">
              {% if o.mime and o.mime.startswith('audio/') %}
                <audio controls preload="metadata" style="width:100%;">
                  <source src="{{ url_for('stream', name=o.name) }}" type="{{ o.mime }}" />
                </audio>
              {% elif o.mime and o.mime.startswith('video/') %}
                <video controls preload="metadata" style="width:100%; max-height:360px;">
                  <source src="{{ url_for('stream', name=o.name) }}" type="{{ o.mime }}" />
                </video>
              {% endif %}
            </div>
            <a href="{{ url_for('download', name=o.name) }}">下载</a>
            ·
            <a href="{{ url_for('stream', name=o.name) }}" target="_blank">在线播放</a>
          </li>
        {% endfor %}
      </ul>
    {% else %}
      <p class="muted">暂无已转换文件</p>
    {% endif %}
  </div>

</body>
</html>
"""


@app.route("/")
def index():
    ok_msg = request.args.get("msg") if request.args.get("ok") else None
    err_msg = request.args.get("err")
    try:
        ins, outs = list_formats()
    except Exception as e:
        err_msg = str(e)
        ins, outs = set(), set()
    if not ins:
        ins = set(DEFAULT_INPUTS)
    if not outs:
        outs = set(DEFAULT_OUTPUTS)
    outputs_list = list_converted_outputs(limit=50)
    return render_template_string(INDEX_HTML, input_formats=ins, output_formats=outs, outputs=outputs_list, ok_msg=ok_msg, err_msg=err_msg)


@app.route("/formats.json")
def formats_json():
    ins, outs = list_formats()
    return jsonify({"input": sorted(ins), "output": sorted(outs)})


def pick_extension(target_fmt: str) -> str:
    return EXT_MAP.get(target_fmt, target_fmt)


@app.route("/convert", methods=["POST"])
def convert():
    try:
        ffmpeg = get_ffmpeg_exe()
    except Exception as e:
        return redirect(url_for("index", err=str(e)))

    if "file" not in request.files:
        return redirect(url_for("index", err="未选择文件"))
    file = request.files["file"]
    if not file or file.filename == "":
        return redirect(url_for("index", err="未选择文件"))

    target_fmt = (request.form.get("target_format") or "").strip()
    mode = (request.form.get("mode") or "remux").strip()
    audio_bitrate = (request.form.get("audio_bitrate") or "192k").strip()

    # 校验目标格式是否为有效输出格式
    try:
        _, outs = list_formats()
    except Exception as e:
        return redirect(url_for("index", err=str(e)))
    if target_fmt not in outs:
        return redirect(url_for("index", err=f"目标格式不受支持: {target_fmt}"))

    # 保存上传文件
    uid = uuid.uuid4().hex
    filename = secure_filename(file.filename)
    src_path = UPLOAD_DIR / f"{uid}_{filename}"
    file.save(str(src_path))

    # 构造输出文件名
    ext = pick_extension(target_fmt)
    out_name = f"{src_path.stem}_to_{ext}.{ext}"
    out_path = OUTPUT_DIR / out_name

    # 构建并执行命令
    if mode == "transcode":
        cmd = build_transcode_cmd(ffmpeg, src_path, target_fmt, out_path, audio_bitrate=audio_bitrate)
    else:
        cmd = build_remux_cmd(ffmpeg, src_path, target_fmt, out_path)

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        # 若只改封装失败，尝试自动回退到转码
        if mode == "remux":
            fallback_cmd = build_transcode_cmd(ffmpeg, src_path, target_fmt, out_path, audio_bitrate=audio_bitrate)
            proc2 = subprocess.run(fallback_cmd, capture_output=True, text=True)
            if proc2.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
                err_tail = (proc2.stderr or proc2.stdout or proc.stderr or proc.stdout or "").splitlines()
                last = err_tail[-1] if err_tail else "未知错误"
                return redirect(url_for("index", err=f"转换失败：{last}"))
        else:
            err_tail = (proc.stderr or proc.stdout or "").splitlines()
            last = err_tail[-1] if err_tail else "未知错误"
            return redirect(url_for("index", err=f"转换失败：{last}"))

    return redirect(url_for("index", ok=1, msg=f"转换成功：{out_path.name}"))


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


def _human_size(n: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    s = float(n)
    for u in units:
        if s < 1024.0 or u == units[-1]:
            return f"{s:.1f}{u}" if u != "B" else f"{int(s)}B"
        s /= 1024.0


def list_converted_outputs(limit: int = 100) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    try:
        paths = [p for p in OUTPUT_DIR.iterdir() if p.is_file()]
    except FileNotFoundError:
        paths = []
    paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for p in paths[:limit]:
        mime, _ = mimetypes.guess_type(str(p))
        try:
            st = p.stat()
            size = st.st_size
        except FileNotFoundError:
            continue
        items.append({
            "name": p.name,
            "ext": p.suffix[1:].lower(),
            "mime": mime or "",
            "size": str(size),
            "size_human": _human_size(size),
        })
    return items


def _get_output_file(name: str) -> Path:
    # 仅允许基础文件名
    if "/" in name or "\\" in name:
        abort(404)
    path = (OUTPUT_DIR / name).resolve()
    try:
        # 确保位于 OUTPUT_DIR 下
        path.relative_to(OUTPUT_DIR.resolve())
    except Exception:
        abort(404)
    if not path.exists() or not path.is_file():
        abort(404)
    return path


def send_file_compat(path: Path, *, as_attachment: bool, filename: str, mimetype: Optional[str] = None):
    params = dict(as_attachment=as_attachment, mimetype=mimetype, conditional=True)
    try:
        # Flask >= 2.0
        return send_file(str(path), download_name=filename, **params)
    except TypeError:
        # Flask < 2.0
        return send_file(str(path), attachment_filename=filename, **params)


@app.route("/download/<path:name>")
def download(name: str):
    p = _get_output_file(name)
    mime, _ = mimetypes.guess_type(str(p))
    return send_file_compat(p, as_attachment=True, filename=p.name, mimetype=mime)


@app.route("/stream/<path:name>")
def stream(name: str):
    p = _get_output_file(name)
    mime, _ = mimetypes.guess_type(str(p))
    return send_file_compat(p, as_attachment=False, filename=p.name, mimetype=mime)


if __name__ == "__main__":
    # 本地调试用：支持通过环境变量覆盖 host/port/debug
    host = os.environ.get("APP_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    debug = os.environ.get("FLASK_DEBUG", "0") in {"1", "true", "True"}
    app.run(host=host, port=port, debug=debug)
