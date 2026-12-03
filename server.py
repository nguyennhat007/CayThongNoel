import base64
import copy
import gc
import importlib.util
import json
import mimetypes
import os
import re
import shutil
import ssl
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import certifi
except ImportError:
    certifi = None

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

BASE_DIR = Path(__file__).resolve().parent
PLAYLIST_FILE = BASE_DIR / "playlist.json"
PORT = int(os.environ.get("PORT", "8765"))
HOST = os.environ.get("HOST") or ("0.0.0.0" if "PORT" in os.environ else "127.0.0.1")

mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/webm", ".webm")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("application/json", ".json")

MEDIA_URL_RE = re.compile(
    r"^https?://(www\.|m\.|music\.|web\.)?(youtube\.com|youtu\.be|facebook\.com|fb\.watch)/",
    re.IGNORECASE,
)

TIMESTAMP_LINE_RE = re.compile(r"(?:^|[\s\[\(\|\-])((?:\d{1,2}:)?\d{1,3}:\d{2})(?=$|[\s\]\)\|\-\.:])")


def get_ssl_context():
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def http_get_text(url: str, timeout: float = 5.0, max_bytes: int = 2 * 1024 * 1024) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AsciiChristmasTreePlayer/1.0"
        },
    )
    with urllib.request.urlopen(req, context=get_ssl_context(), timeout=timeout) as resp:
        return resp.read(max_bytes).decode("utf-8", errors="replace")


def parse_lrc_text(lrc_text: str):
    """Chuyển đổi chuỗi LRC (hỗ trợ cả Enhanced LRC <mm:ss.xx> từng chữ) sang danh sách {time, text, words?}."""
    if not lrc_text:
        return []
    parsed = []
    time_re = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")
    word_re = re.compile(r"<(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?>")
    for line in lrc_text.splitlines():
        raw_no_line_ts = time_re.sub("", line).strip()
        clean = word_re.sub("", raw_no_line_ts).strip()
        if not clean:
            continue

        words = []
        word_matches = list(word_re.finditer(raw_no_line_ts))
        if len(word_matches) >= 2:
            for idx, wm in enumerate(word_matches):
                w_min = int(wm.group(1))
                w_sec = int(wm.group(2))
                w_ms = int((wm.group(3) or "0").ljust(3, "0"))
                w_time = round(w_min * 60 + w_sec + w_ms / 1000.0, 3)
                end_pos = word_matches[idx + 1].start() if idx + 1 < len(word_matches) else len(raw_no_line_ts)
                seg_txt = raw_no_line_ts[wm.end():end_pos]
                if seg_txt:
                    words.append({"time": w_time, "text": seg_txt})

        for m in time_re.finditer(line):
            minutes = int(m.group(1))
            seconds = int(m.group(2))
            ms_raw = m.group(3) or "0"
            ms = int(ms_raw.ljust(3, "0"))
            entry = {"time": round(minutes * 60 + seconds + ms / 1000.0, 3), "text": clean}
            if len(words) >= 2:
                entry["words"] = words
            parsed.append(entry)
    parsed.sort(key=lambda x: x["time"])
    return parsed


def parse_vtt_time(ts: str) -> float:
    parts = ts.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return 0.0


def parse_vtt_text(vtt_text: str):
    """Chuyển đổi phụ đề WebVTT của YouTube sang danh sách {time, text}."""
    if not vtt_text:
        return []
    items = []
    blocks = re.split(r"\r?\n\r?\n+", vtt_text)
    tag_re = re.compile(r"<[^>]+>")
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = -1
        for i, ln in enumerate(lines):
            if "-->" in ln:
                ts_idx = i
                break
        if ts_idx < 0:
            continue
        start_str = lines[ts_idx].split("-->", 1)[0].strip().split()[0]
        start_sec = round(parse_vtt_time(start_str), 3)
        raw_text = " ".join(lines[ts_idx + 1:])
        clean = tag_re.sub("", raw_text)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean or clean == "[Music]" or clean == "[Âm nhạc]":
            continue
        # Loại bỏ dòng trùng liên tiếp do VTT cuộn 2 dòng của YouTube auto-caption
        if items and (items[-1]["text"] == clean or clean.startswith(items[-1]["text"])):
            if clean.startswith(items[-1]["text"]) and len(clean) > len(items[-1]["text"]):
                items[-1]["text"] = clean
            continue
        items.append({"time": start_sec, "text": clean})
    return items


def parse_json3_subtitles(json3_text: str):
    """Chuyển đổi phụ đề json3 của YouTube sang danh sách {time, text, words?}."""
    try:
        data = json.loads(json3_text)
    except Exception:
        return []
    events = data.get("events") or []
    items = []
    for ev in events:
        segs = ev.get("segs")
        if not segs:
            continue
        start_ms = ev.get("tStartMs")
        if start_ms is None:
            continue
        words = []
        raw_parts = []
        for s in segs:
            u = str(s.get("utf8") or "")
            if not u:
                continue
            raw_parts.append(u)
            off_ms = s.get("tOffsetMs") or 0
            words.append({
                "time": round((start_ms + off_ms) / 1000.0, 3),
                "text": u.replace("\n", " "),
            })
        text = re.sub(r"\s+", " ", "".join(raw_parts)).strip()
        if not text or text in ("[Music]", "[Âm nhạc]", "♪"):
            continue
        t_sec = round(start_ms / 1000.0, 3)
        if items and items[-1]["text"] == text:
            continue
        entry = {"time": t_sec, "text": text}
        if len(words) >= 2 and any(w["time"] > t_sec for w in words):
            entry["words"] = words
        items.append(entry)
    return items


def extract_youtube_captions(info: dict, auto_only: bool = False):
    """Lấy phụ đề đồng bộ (subtitles hoặc automatic_captions) từ metadata yt-dlp."""
    sources = []
    if not auto_only and info.get("subtitles"):
        sources.append(info["subtitles"])
    if info.get("automatic_captions"):
        sources.append(info["automatic_captions"])

    preferred_langs = ["vi", "en", "zh-Hans", "zh-Hant", "zh", "ja", "ko"]
    orig_lang = info.get("language")
    if orig_lang:
        preferred_langs.insert(0, orig_lang)

    for cap_map in sources:
        if not isinstance(cap_map, dict) or not cap_map:
            continue
        chosen_lang = None
        for lang in preferred_langs:
            if lang in cap_map:
                chosen_lang = lang
                break
            # Khớp prefix ví dụ en-US, vi-VN
            for k in cap_map.keys():
                if k.lower().startswith(lang.lower()):
                    chosen_lang = k
                    break
            if chosen_lang:
                break
        if not chosen_lang:
            chosen_lang = next(iter(cap_map.keys()))

        tracks = cap_map.get(chosen_lang) or []
        # Ưu tiên json3 rồi tới vtt
        for fmt_ext in ("json3", "vtt"):
            track = next((t for t in tracks if t.get("ext") == fmt_ext and t.get("url")), None)
            if not track:
                continue
            try:
                content = http_get_text(track["url"], timeout=4.5)
                parsed = parse_json3_subtitles(content) if fmt_ext == "json3" else parse_vtt_text(content)
                if len(parsed) >= 3:
                    return parsed
            except Exception:
                continue
    return []


def search_lrclib(query: str, duration: float = 0, limit: int = 8):
    """Tìm kiếm các bài hát có syncedLyrics trên LRCLIB."""
    if not query.strip():
        return []
    try:
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": query.strip()})
        raw = http_get_text(url, timeout=4.5)
        items = json.loads(raw)
        if not isinstance(items, list):
            return []

        results = []
        for item in items:
            synced = item.get("syncedLyrics")
            if not synced:
                continue
            parsed_lrc = parse_lrc_text(synced)
            if not parsed_lrc:
                continue
            item_dur = float(item.get("duration") or 0)
            dur_diff = abs(item_dur - duration) if (duration and item_dur) else 0
            results.append({
                "id": item.get("id"),
                "trackName": item.get("trackName") or "",
                "artistName": item.get("artistName") or "",
                "albumName": item.get("albumName") or "",
                "duration": item_dur,
                "durDiff": dur_diff,
                "lyrics": parsed_lrc,
            })

        if duration:
            results.sort(key=lambda x: x["durDiff"])
        return results[:limit]
    except Exception:
        return []


def clean_song_title(title: str) -> str:
    noise_paren = r"[\(\[\【][^)\]】]*(?:lyrics?|official|mv|music\s*video|video|audio|remix|cover|vietsub|engsub|hd|4k|live|prod\.|feat\.|ft\.|80s|90s)[^)\]】]*[\)\]】]"
    cleaned = re.sub(noise_paren, " ", title, flags=re.I)
    cleaned = re.sub(r"\b(?:official\s*(?:mv|music\s*video|video|audio|lyric[s]?)|lyrics?|vietsub|engsub|hd|4k)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"^\s*[^-–—]+\s*[-–—]\s*", "", cleaned) if " - " in cleaned and len(cleaned) > 45 else cleaned
    cleaned = re.sub(r"\s*[-|–—/]+\s*$", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def fetch_best_lrclib_lyrics(title: str, artist: str = "", duration: float = 0, return_meta: bool = False):
    """Tìm lời đồng bộ phù hợp nhất từ LRCLIB (ưu tiên sát thời lượng <= 12s)."""
    clean_title = clean_song_title(title)
    paren_parts = re.findall(r"\(([^)]{3,40})\)", title)
    queries = []
    if clean_title and artist:
        queries.append(f"{clean_title} {artist}")
    if clean_title:
        queries.append(clean_title)
    for part in paren_parts:
        if not re.search(r"lyrics?|official|remix|audio|video|80s|90s|hd|4k", part, re.I):
            queries.append(part.strip())
    if title and title != clean_title:
        queries.append(title)

    loose_candidate = None
    for q in queries:
        candidates = search_lrclib(q, duration=duration, limit=5)
        if not candidates:
            continue
        best = candidates[0]
        if not duration or best["durDiff"] <= 12:
            return best if return_meta else best["lyrics"]
        if best["durDiff"] <= 22 and (loose_candidate is None or best["durDiff"] < loose_candidate["durDiff"]):
            loose_candidate = best
    if loose_candidate:
        return loose_candidate if return_meta else loose_candidate["lyrics"]
    return None if return_meta else []


def parse_timestamp_seconds(ts: str) -> float:
    parts = [int(p) for p in ts.strip().split(":")]
    if len(parts) == 2:
        m, s = parts
        if s >= 60:
            raise ValueError("Invalid seconds")
        return float(m * 60 + s)
    if len(parts) == 3:
        h, m, s = parts
        if m >= 60 or s >= 60:
            raise ValueError("Invalid HMS")
        return float(h * 3600 + m * 60 + s)
    raise ValueError("Invalid timestamp")


def parse_chapters_from_text(text: str, total_duration: float = 0.0):
    """Tách danh sách bài theo mốc thời gian từ mô tả video hoặc tracklist người dùng dán."""
    if not text or not text.strip():
        return []

    raw_items = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(TIMESTAMP_LINE_RE.finditer(line))
        if not matches:
            continue
        m = matches[0]
        try:
            sec = parse_timestamp_seconds(m.group(1))
        except ValueError:
            continue
        if total_duration > 0 and sec >= total_duration - 2:
            continue

        before = line[:m.start(1)].strip(" \t-–—|•·[]()")
        after = line[m.end(1):].strip(" \t-–—|•·[]().:")
        # Bỏ số thứ tự đứng đầu kiểu "1." hoặc "02)"
        before_clean = re.sub(r"^\d{1,3}[\.\)\-:\s]*$", "", before).strip()
        title = after if after else before_clean
        title = re.sub(r"^\d{1,3}[\.\)\-:\s]+", "", title).strip(" \t-–—|•·")
        if len(title) < 2:
            title = f"Track {len(raw_items) + 1}"
        raw_items.append({"start": sec, "title": title})

    if len(raw_items) < 2:
        return []

    # Lọc tăng dần theo thời gian
    raw_items.sort(key=lambda x: x["start"])
    deduped = []
    for item in raw_items:
        if deduped and item["start"] - deduped[-1]["start"] < 5.0:
            continue
        deduped.append(item)

    if len(deduped) < 2:
        return []

    chapters = []
    for idx, item in enumerate(deduped):
        start = item["start"]
        if idx + 1 < len(deduped):
            end = deduped[idx + 1]["start"]
        else:
            end = float(total_duration) if total_duration > start else 0.0
        chapters.append({
            "title": item["title"],
            "startTime": round(start, 2),
            "endTime": round(end, 2),
        })
    return chapters


def extract_chapters_from_info(info: dict, total_duration: float, manual_tracklist: str = ""):
    """Ưu tiên tracklist người dùng dán -> chapters chuẩn từ yt-dlp -> tracklist trong mô tả."""
    if manual_tracklist and manual_tracklist.strip():
        manual = parse_chapters_from_text(manual_tracklist, total_duration)
        if len(manual) >= 2:
            return manual

    raw_chapters = info.get("chapters") or []
    valid = []
    for ch in raw_chapters:
        if not isinstance(ch, dict):
            continue
        st = float(ch.get("start_time") or 0.0)
        et = float(ch.get("end_time") or 0.0)
        title = (ch.get("title") or "").strip()
        if title and (et <= 0 or et - st >= 8.0):
            valid.append({
                "title": title,
                "startTime": round(st, 2),
                "endTime": round(et if et > st else (total_duration if total_duration > st else 0.0), 2),
            })
    if len(valid) >= 2:
        return valid

    return parse_chapters_from_text(info.get("description") or "", total_duration)


def normalize_cookies_content(raw_cookies: str):
    """Chuẩn hóa cookies từ Netscape (.txt) hoặc JSON sang chuẩn Netscape 7 cột và thống kê an toàn."""
    text = (raw_cookies or "").replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").strip()
    if not text:
        return ("", {"cookieFormat": "none", "cookieLines": 0, "cookieAuthed": False})

    out_lines = ["# Netscape HTTP Cookie File", "# Converted by server.py"]
    names = set()
    fmt = "netscape"

    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list):
                parsed = parsed["cookies"]
            if isinstance(parsed, list):
                fmt = "json"
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    domain = str(item.get("domain") or "").strip()
                    name = str(item.get("name") or "").strip()
                    value = str(item.get("value") or "")
                    if not domain or not name:
                        continue
                    flag = "TRUE" if domain.startswith(".") else "FALSE"
                    path = str(item.get("path") or "/")
                    secure = "TRUE" if item.get("secure") else "FALSE"
                    exp = int(float(item.get("expirationDate") or item.get("expires") or 1893456000))
                    http_only = bool(item.get("httpOnly"))
                    dom_col = f"#HttpOnly_{domain}" if http_only and not domain.startswith("#HttpOnly_") else domain
                    out_lines.append(f"{dom_col}\t{flag}\t{path}\t{secure}\t{exp}\t{name}\t{value}")
                    names.add(name)
        except Exception:
            fmt = "invalid"

    if fmt == "netscape":
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#") and not line.startswith("#HttpOnly_"):
                continue
            cols = line.split("\t")
            if len(cols) < 7:
                # Phòng trường hợp copy/paste làm tab biến thành khoảng trắng
                ws_cols = line.split(None, 6)
                if len(ws_cols) == 7:
                    cols = ws_cols
                else:
                    continue
            out_lines.append("\t".join(cols[:7]))
            names.add(cols[5].strip())

    cookie_count = max(0, len(out_lines) - 2)
    if cookie_count == 0:
        return ("", {"cookieFormat": "invalid", "cookieLines": 0, "cookieAuthed": False})

    has_login = "LOGIN_INFO" in names
    has_sid = any(k in names for k in ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID", "SID"))
    return ("\n".join(out_lines) + "\n", {
        "cookieFormat": fmt,
        "cookieLines": cookie_count,
        "cookieAuthed": bool(has_login and has_sid),
    })


_COOKIE_CACHE = {"raw": None, "meta": {"cookieFormat": "none", "cookieLines": 0, "cookieAuthed": False}, "path": None}
_COOKIE_LOCK = threading.Lock()


def _read_raw_cookies_env() -> str:
    raw_cookies = os.environ.get("YOUTUBE_COOKIES") or ""
    if not raw_cookies.strip():
        b64_cookies = os.environ.get("YOUTUBE_COOKIES_B64") or ""
        if b64_cookies.strip():
            try:
                raw_cookies = base64.b64decode(b64_cookies.strip()).decode("utf-8", errors="replace")
            except Exception:
                raw_cookies = ""
    return raw_cookies


def get_cookie_meta():
    local_file = BASE_DIR / "cookies.txt"
    if local_file.exists() and local_file.stat().st_size > 20:
        _, meta = normalize_cookies_content(local_file.read_text(encoding="utf-8", errors="replace"))
        return meta
    raw_cookies = _read_raw_cookies_env()
    with _COOKIE_LOCK:
        if _COOKIE_CACHE["raw"] == raw_cookies:
            return dict(_COOKIE_CACHE["meta"])
    _, meta = normalize_cookies_content(raw_cookies)
    return meta


def get_cookiefile_path():
    """Trả về đường dẫn cookies.txt từ tệp nội bộ hoặc biến môi trường Render (cache tránh ghi đĩa lặp lại)."""
    local_file = BASE_DIR / "cookies.txt"
    if local_file.exists() and local_file.stat().st_size > 20:
        return str(local_file)

    raw_cookies = _read_raw_cookies_env()
    with _COOKIE_LOCK:
        cached_path = _COOKIE_CACHE["path"]
        if _COOKIE_CACHE["raw"] == raw_cookies:
            if cached_path and Path(cached_path).exists():
                return cached_path
            if not raw_cookies.strip():
                return None

        normalized, meta = normalize_cookies_content(raw_cookies)
        if normalized and meta["cookieLines"] > 0:
            tmp_path = Path(tempfile.gettempdir()) / "yt_cookies_runtime.txt"
            fd, staging = tempfile.mkstemp(prefix="yt_ck_", suffix=".txt", dir=tempfile.gettempdir())
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(normalized)
            try:
                os.chmod(staging, 0o600)
            except Exception:
                pass
            os.replace(staging, tmp_path)
            _COOKIE_CACHE.update({"raw": raw_cookies, "meta": meta, "path": str(tmp_path)})
            return str(tmp_path)

        _COOKIE_CACHE.update({"raw": raw_cookies, "meta": meta, "path": None})
        return None


HAS_LOCAL_EJS = importlib.util.find_spec("yt_dlp_ejs") is not None


def detect_js_runtimes():
    """Tìm JS runtime (deno / node / bun / quickjs) để yt-dlp giải thử thách chữ ký YouTube."""
    scripts_dir = sysconfig.get_path("scripts") or ""
    candidates = [
        ("deno", "deno"),
        ("node", "node"),
        ("bun", "bun"),
        ("quickjs", "qjs"),
    ]
    for rt_key, exe_name in candidates:
        found = shutil.which(exe_name)
        if not found and scripts_dir:
            for ext in ("", ".exe"):
                cand = Path(scripts_dir) / f"{exe_name}{ext}"
                if cand.is_file():
                    found = str(cand)
                    break
        if found:
            return ({rt_key: {"path": found}}, rt_key)
    return (None, None)


class _CaptureYdlLogger:
    def __init__(self, sink=None):
        self.sink = sink

    def debug(self, msg):
        pass

    def warning(self, msg):
        if self.sink is not None and msg:
            self.sink.append(str(msg))

    def error(self, msg):
        if self.sink is not None and msg:
            self.sink.append(str(msg))


def build_base_ydl_opts(cookie_path=None, youtube_clients=None, player_skip=None, silent=False, log_sink=None):
    opts = {
        "quiet": True,
        "no_warnings": log_sink is None,
        "skip_download": True,
        "extractor_args": {
            "youtubetab": {"skip": ["authcheck"]},
        },
    }
    if log_sink is not None:
        opts["logger"] = _CaptureYdlLogger(log_sink)
    elif silent:
        opts["logger"] = _CaptureYdlLogger(None)
    if not HAS_LOCAL_EJS:
        opts["remote_components"] = ["ejs:github"]
    if youtube_clients or player_skip:
        yt_args = {}
        if youtube_clients:
            yt_args["player_client"] = youtube_clients
        if player_skip:
            yt_args["player_skip"] = player_skip
        opts["extractor_args"]["youtube"] = yt_args
    js_runtimes, _ = detect_js_runtimes()
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes
    if cookie_path:
        opts["cookiefile"] = cookie_path
    return opts


def format_ytdlp_error(exc: Exception) -> str:
    msg = str(exc)
    low = msg.lower()
    if "429" in low or "too many requests" in low:
        return "YouTube đang giới hạn tần suất (HTTP 429) trên IP máy chủ Render. Hãy đợi vài phút rồi thử lại."
    if "not a bot" in low or "sign in to confirm" in low or "cookies are no longer valid" in low:
        return (
            "YouTube yêu cầu xác thực lại hoặc cookie đã hết hạn/bị YouTube xoay phiên. "
            "Hãy xuất lại cookies.txt từ tab ẩn danh (tài khoản phụ, không bấm Đăng xuất rồi đóng tab) "
            "và dán đè vào biến YOUTUBE_COOKIES trên Render Dashboard."
        )
    if "failed to extract any player response" in low:
        meta = get_cookie_meta()
        if meta["cookieFormat"] == "invalid":
            return (
                "YOUTUBE_COOKIES trên Render chưa đúng định dạng Netscape/JSON nên bị bỏ qua. "
                "Hãy xuất lại bằng Get cookies.txt LOCALLY và dán lại vào YOUTUBE_COOKIES."
            )
        detail = ""
        if " | " in msg:
            detail = " [" + msg.split(" | ", 1)[1][:180] + "]"
        return (
            "YouTube chặn lấy dữ liệu phát từ IP máy chủ Render (hoặc YOUTUBE_COOKIES chưa hợp lệ/bị xoay phiên). "
            "Bạn hãy thử xuất lại cookies.txt từ tab ẩn danh vào YOUTUBE_COOKIES trên Render, "
            "hoặc vào Render bấm Clear build cache & deploy." + detail
        )
    return f"Không tách được âm thanh: {msg}"


def extract_youtube_audio(url: str, split_chapters: bool = True, manual_tracklist: str = ""):
    """Dùng yt-dlp tách link âm thanh gốc (.m4a/.webm) từ YouTube hoặc Facebook video công khai."""
    if yt_dlp is None:
        raise RuntimeError("Chưa cài đặt yt-dlp trong môi trường Python.")
    clean_url = url.strip()
    if not MEDIA_URL_RE.match(clean_url):
        raise ValueError("Link không phải URL YouTube hoặc Facebook hợp lệ.")

    is_facebook = bool(re.search(r"(facebook\.com|fb\.watch)", clean_url, re.IGNORECASE))
    cookie_path = None if is_facebook else get_cookiefile_path()

    # Giữ tối đa 3 lần thử gọn để không vượt timeout Render khi fallback
    attempts = [
        (cookie_path, None, "bestaudio[protocol^=http]/bestaudio/best[protocol^=http]/best", None),
    ]
    if not is_facebook:
        if cookie_path:
            attempts.append((cookie_path, ["mweb", "tv"], "best[protocol^=http]/best", ["webpage"]))
            attempts.append((None, ["android", "mweb"], "best[protocol^=http]/best", ["webpage", "configs", "initial_data"]))
        else:
            attempts.append((None, ["android", "mweb"], "best[protocol^=http]/best", ["webpage", "configs", "initial_data"]))

    info = None
    last_exc = None
    bot_exc = None
    captured_logs = []
    retryable_tokens = (
        "requested format is not available",
        "reload",
        "failed to extract any player response",
        "not a bot",
        "sign in to confirm",
        "cookies are no longer valid",
    )

    for idx, (att_cookie, att_clients, att_format, att_skip) in enumerate(attempts):
        is_last = idx == len(attempts) - 1
        attempt_logs = []
        ydl_opts = build_base_ydl_opts(
            cookie_path=att_cookie,
            youtube_clients=att_clients,
            player_skip=att_skip,
            silent=not is_last,
            log_sink=attempt_logs,
        )
        ydl_opts["format"] = att_format
        ydl_opts["noplaylist"] = True
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(clean_url, download=False)
            break
        except Exception as exc:
            last_exc = exc
            for m in attempt_logs:
                if m not in captured_logs:
                    captured_logs.append(m)
            err_lower = str(exc).lower() + " " + " ".join(attempt_logs).lower()
            all_err_lower = err_lower + " " + " ".join(captured_logs).lower()
            is_rate_limited = "429" in all_err_lower or "too many requests" in all_err_lower
            if "not a bot" in err_lower or "sign in to confirm" in err_lower or "cookies are no longer valid" in err_lower:
                bot_exc = exc
            if is_last or is_rate_limited or not any(tok in err_lower for tok in retryable_tokens):
                diag = "; ".join(captured_logs[-3:])
                if diag:
                    print(f"[yt-dlp] All attempts failed for {clean_url}: {diag}", file=sys.stderr)
                chosen_exc = bot_exc or exc
                if diag and " | " not in str(chosen_exc):
                    chosen_exc = RuntimeError(f"{chosen_exc} | {diag}")
                vid_fallback = "" if is_facebook else extract_youtube_video_id(clean_url)
                if vid_fallback:
                    return build_youtube_embed_fallback(
                        clean_url,
                        vid_fallback,
                        format_ytdlp_error(chosen_exc),
                        manual_tracklist=manual_tracklist,
                    )
                raise chosen_exc from exc

    if not info and last_exc is not None:
        chosen_exc = bot_exc or last_exc
        vid_fallback = "" if is_facebook else extract_youtube_video_id(clean_url)
        if vid_fallback:
            return build_youtube_embed_fallback(
                clean_url,
                vid_fallback,
                format_ytdlp_error(chosen_exc),
                manual_tracklist=manual_tracklist,
            )
        raise chosen_exc

    if not info:
        raise RuntimeError("Không lấy được thông tin từ video này.")

    def is_direct_http_fmt(f):
        proto = (f.get("protocol") or "").lower()
        u = (f.get("url") or "").lower()
        return proto in ("http", "https", "") and ".m3u8" not in u and "manifest.googlevideo.com" not in u

    def score_fmt(f):
        ext = (f.get("ext") or "").lower()
        ext_rank = 2 if ext == "m4a" else (1 if ext == "webm" else 0)
        abr = f.get("abr") or f.get("tbr") or 0
        return (ext_rank, abr)

    def can_probe_stream(stream_url: str) -> bool:
        probe_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Range": "bytes=0-1",
        }
        for p_try in range(2):
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(stream_url, headers=probe_headers),
                    context=get_ssl_context(),
                    timeout=2.5,
                ) as pr:
                    return pr.status < 400
            except urllib.error.HTTPError as pe:
                try:
                    pe.close()
                except Exception:
                    pass
                if pe.code == 403 and p_try == 0:
                    time.sleep(0.25)
                    continue
                return False
            except Exception:
                return False
        return False

    chosen = None
    formats = info.get("formats") or []
    direct_audio_only = [
        f for f in formats
        if is_direct_http_fmt(f) and f.get("url") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
    ]
    direct_playable = [
        f for f in formats
        if is_direct_http_fmt(f) and f.get("url") and f.get("acodec") not in (None, "none")
    ]
    audio_only = [
        f for f in formats
        if f.get("url") and f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
    ]
    fallback_playable = [
        f for f in formats
        if f.get("url") and f.get("acodec") not in (None, "none")
    ]

    ordered_candidates = []
    seen_urls = set()
    for group in (direct_audio_only, direct_playable, audio_only, fallback_playable):
        for fmt in sorted(group, key=score_fmt, reverse=True):
            u = fmt.get("url")
            if u and u not in seen_urls:
                seen_urls.add(u)
                ordered_candidates.append(fmt)

    if ordered_candidates:
        chosen = ordered_candidates[0]
        if not is_facebook:
            for cand in ordered_candidates[:4]:
                if can_probe_stream(cand["url"]):
                    chosen = cand
                    break

    audio_url = (chosen or info).get("url")
    if not audio_url:
        raise RuntimeError("Không tìm thấy luồng âm thanh trực tiếp (.m4a/.webm).")

    ext = ((chosen or info).get("ext") or "m4a").lower()
    mime_type = "audio/webm" if ext == "webm" else "audio/mp4"
    video_id = str(info.get("id") or "")
    prefix = "fb" if is_facebook else "yt"
    title = info.get("track") or info.get("title") or ("Facebook Audio" if is_facebook else "YouTube Audio")
    artist = info.get("artist") or info.get("creator") or info.get("uploader") or info.get("channel") or ("Facebook" if is_facebook else "YouTube")
    duration = float(info.get("duration") or 0)
    thumbnail = info.get("thumbnail") or (f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if (video_id and not is_facebook) else "")
    source_url = info.get("webpage_url") or clean_url
    base_id = f"{prefix}-{video_id}" if video_id else f"{prefix}-{abs(hash(source_url))}"

    # Nếu video dài có Chapters / mô tả tracklist / tracklist người dùng nhập -> tự tách thành nhiều bài
    if split_chapters:
        chapters = extract_chapters_from_info(info, duration, manual_tracklist)
        if len(chapters) >= 2:
            items = []
            for idx, ch in enumerate(chapters):
                st = ch["startTime"]
                et = ch["endTime"]
                ch_dur = round(et - st, 2) if et > st else (round(duration - st, 2) if duration > st else 0.0)
                items.append({
                    "id": f"{base_id}-ch-{idx}-{int(st)}",
                    "videoId": f"{video_id}#t={int(st)}" if video_id else "",
                    "title": ch["title"],
                    "artist": f"{artist} • {title[:36]}",
                    "duration": max(0.0, ch_dur),
                    "startTime": st,
                    "endTime": et,
                    "thumbnail": thumbnail,
                    "ext": ext,
                    "mimeType": mime_type,
                    "audioUrl": audio_url,
                    "sourceUrl": source_url,
                    "type": prefix,
                    "lyrics": [],
                })
            return {
                "kind": "playlist",
                "fromChapters": True,
                "playlistTitle": title,
                "items": items,
            }

    # Chỉ lấy phụ đề thủ công có sẵn ngay (nhanh); lời LRCLIB sẽ do frontend gọi bất đồng bộ qua /api/lyrics để không làm chậm lúc tách link
    lyrics = []
    if info.get("subtitles"):
        lyrics = extract_youtube_captions(info, auto_only=False)

    del info, formats, direct_audio_only, direct_playable, audio_only, fallback_playable, ordered_candidates
    gc.collect()

    return {
        "kind": "single",
        "id": base_id,
        "videoId": video_id,
        "title": title,
        "artist": artist,
        "duration": duration,
        "thumbnail": thumbnail,
        "ext": ext,
        "mimeType": mime_type,
        "audioUrl": audio_url,
        "sourceUrl": source_url,
        "type": prefix,
        "lyrics": lyrics,
    }


def extract_youtube_playlist(url: str, max_items: int = 30):
    """Dùng yt-dlp --flat-playlist tách danh sách bài từ link YouTube Playlist."""
    if yt_dlp is None:
        raise RuntimeError("Chưa cài đặt yt-dlp trong môi trường Python.")
    clean_url = url.strip()
    if not MEDIA_URL_RE.match(clean_url):
        raise ValueError("Link không phải URL YouTube hoặc Facebook hợp lệ.")

    cookie_path = get_cookiefile_path()
    ydl_opts = build_base_ydl_opts(cookie_path=cookie_path)
    ydl_opts["extract_flat"] = "in_playlist"
    ydl_opts["playlistend"] = max_items

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(clean_url, download=False)

    if not info:
        raise RuntimeError("Không đọc được thông tin playlist YouTube này.")

    raw_entries = info.get("entries")
    if not raw_entries:
        # Link không phải playlist -> fallback sang tách 1 bài
        return extract_youtube_audio(clean_url)

    playlist_title = info.get("title") or "YouTube Playlist"
    default_artist = info.get("uploader") or info.get("channel") or "YouTube"
    items = []

    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        title = (entry.get("title") or "").strip()
        if title in ("[Deleted video]", "[Private video]", ""):
            continue
        vid = (entry.get("id") or "").strip()
        if not vid or len(vid) > 20:
            raw_entry_url = entry.get("url") or entry.get("webpage_url") or ""
            m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{6,20})", raw_entry_url)
            if m:
                vid = m.group(1)
        if not vid:
            continue

        thumbs = entry.get("thumbnails") or []
        thumb_url = (
            thumbs[-1].get("url")
            if thumbs and isinstance(thumbs[-1], dict) and thumbs[-1].get("url")
            else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        )
        items.append({
            "id": f"yt-{vid}",
            "videoId": vid,
            "title": title,
            "artist": entry.get("uploader") or entry.get("channel") or default_artist,
            "duration": float(entry.get("duration") or 0),
            "thumbnail": thumb_url,
            "ext": "m4a",
            "mimeType": "audio/mp4",
            "audioUrl": "",
            "sourceUrl": f"https://www.youtube.com/watch?v={vid}",
            "type": "youtube",
            "lyrics": [],
        })

    if not items:
        raise RuntimeError("Playlist không có video công khai nào phát được.")

    del info, raw_entries
    gc.collect()

    return {
        "kind": "playlist",
        "playlistTitle": playlist_title,
        "items": items,
    }


EXTRACT_CACHE = {}
EXTRACT_CACHE_LOCK = threading.Lock()
EXTRACT_CACHE_TTL_SEC = 1800
EMBED_CACHE_TTL_SEC = 180
EXTRACT_CACHE_MAX_ITEMS = 40


def extract_youtube_video_id(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    parsed = urllib.parse.urlparse(clean)
    host = (parsed.netloc or "").lower()
    if "youtu.be" in host:
        part = (parsed.path or "").strip("/").split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", part):
            return part
    qs = urllib.parse.parse_qs(parsed.query)
    if qs.get("v"):
        cand = qs["v"][0].strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", cand):
            return cand
    m = re.search(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{6,20})", parsed.path or "")
    return m.group(1) if m else ""


def fetch_youtube_oembed(video_id: str):
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    fallback = {
        "title": f"YouTube ({video_id})",
        "artist": "YouTube",
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    }
    try:
        oembed_url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": watch_url, "format": "json"})
        raw = http_get_text(oembed_url, timeout=5.0)
        data = json.loads(raw)
        if isinstance(data, dict):
            return {
                "title": (data.get("title") or "").strip() or fallback["title"],
                "artist": (data.get("author_name") or "").strip() or fallback["artist"],
                "thumbnail": (data.get("thumbnail_url") or "").strip() or fallback["thumbnail"],
            }
    except Exception:
        pass
    return fallback


def build_youtube_embed_fallback(url: str, video_id: str, reason: str = "", manual_tracklist: str = ""):
    meta = fetch_youtube_oembed(video_id)
    source_url = f"https://www.youtube.com/watch?v={video_id}"
    if manual_tracklist and manual_tracklist.strip():
        chapters = parse_chapters_from_text(manual_tracklist, 0.0)
        if len(chapters) >= 2:
            items = []
            for idx, ch in enumerate(chapters):
                st = ch["startTime"]
                et = ch["endTime"]
                ch_dur = round(et - st, 2) if et > st else 0.0
                items.append({
                    "id": f"yt-{video_id}-ch-{idx}-{int(st)}",
                    "videoId": video_id,
                    "title": ch["title"],
                    "artist": f"{meta['artist']} • {meta['title'][:36]}",
                    "duration": max(0.0, ch_dur),
                    "startTime": st,
                    "endTime": et,
                    "thumbnail": meta["thumbnail"],
                    "ext": "yt",
                    "mimeType": "youtube/embed",
                    "audioUrl": "",
                    "sourceUrl": source_url,
                    "type": "yt-embed",
                    "embedFallback": True,
                    "fallbackReason": reason,
                    "lyrics": [],
                })
            return {
                "kind": "playlist",
                "fromChapters": True,
                "embedFallback": True,
                "fallbackReason": reason,
                "playlistTitle": meta["title"],
                "items": items,
            }

    return {
        "kind": "single",
        "id": f"yt-{video_id}",
        "videoId": video_id,
        "title": meta["title"],
        "artist": meta["artist"],
        "duration": 0.0,
        "thumbnail": meta["thumbnail"],
        "ext": "yt",
        "mimeType": "youtube/embed",
        "audioUrl": "",
        "sourceUrl": source_url,
        "type": "yt-embed",
        "embedFallback": True,
        "fallbackReason": reason,
        "lyrics": [],
    }


SEARCH_CACHE = {}
SEARCH_CACHE_LOCK = threading.Lock()
SEARCH_CACHE_TTL_SEC = 1800
SEARCH_CACHE_MAX_ITEMS = 24


def _purge_and_store(cache: dict, key, value, expires_at: float, max_items: int, now: float):
    expired = [k for k, (exp, _) in cache.items() if exp <= now]
    for k in expired:
        cache.pop(k, None)
    while len(cache) >= max_items:
        oldest_k = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest_k, None)
    cache[key] = (expires_at, copy.deepcopy(value))


def search_youtube_songs(query: str, limit: int = 5):
    """Tìm nhanh top 5 video YouTube theo tên bài hát (ưu tiên HTML ytInitialData, fallback ytsearch5) kèm cache RAM."""
    clean_q = re.sub(r"\s+", " ", (query or "").strip())
    if not clean_q:
        raise ValueError("Vui lòng nhập tên bài hát để tìm kiếm.")
    limit = max(1, min(10, int(limit or 5)))
    cache_key = (clean_q.lower(), limit)
    now = time.time()

    with SEARCH_CACHE_LOCK:
        cached = SEARCH_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return copy.deepcopy(cached[1])

    results = []
    # Cách 1: parse ytInitialData từ trang tìm kiếm YouTube (nhanh ~1.5s, không đụng YOUTUBE_COOKIES)
    try:
        search_url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": clean_q})
        html = http_get_text(search_url, timeout=6.0)
        m = re.search(r"var\s+ytInitialData\s*=\s*(\{.*?\});\s*</script>", html, re.S)
        if m:
            data = json.loads(m.group(1))
            seen_ids = set()

            def walk(obj):
                if len(results) >= limit:
                    return
                if isinstance(obj, dict):
                    vr = obj.get("videoRenderer")
                    if isinstance(vr, dict):
                        vid = (vr.get("videoId") or "").strip()
                        runs = (vr.get("title") or {}).get("runs") or []
                        title = "".join(str(r.get("text") or "") for r in runs).strip()
                        owner_runs = (vr.get("ownerText") or vr.get("longBylineText") or {}).get("runs") or []
                        artist = "".join(str(r.get("text") or "") for r in owner_runs).strip() or "YouTube"
                        dur_txt = ((vr.get("lengthText") or {}).get("simpleText") or "").strip()
                        dur_sec = parse_timestamp_seconds(dur_txt) if dur_txt else 0.0
                        thumbs = ((vr.get("thumbnail") or {}).get("thumbnails") or [])
                        thumb_url = (
                            thumbs[-1].get("url")
                            if thumbs and isinstance(thumbs[-1], dict) and thumbs[-1].get("url")
                            else (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "")
                        )
                        if vid and title and vid not in seen_ids:
                            seen_ids.add(vid)
                            results.append({
                                "videoId": vid,
                                "title": title,
                                "artist": artist,
                                "duration": max(0.0, float(dur_sec or 0)),
                                "thumbnail": thumb_url,
                                "url": f"https://www.youtube.com/watch?v={vid}",
                            })
                        return
                    for v in obj.values():
                        walk(v)
                elif isinstance(obj, list):
                    for v in obj:
                        walk(v)

            walk(data)
    except Exception:
        results = []

    # Cách 2: fallback sang yt-dlp ytsearch5 nếu HTML search bị chặn/rỗng
    if not results and yt_dlp is not None:
        ydl_opts = build_base_ydl_opts(cookie_path=None, silent=True)
        ydl_opts["extract_flat"] = True
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{clean_q}", download=False)
            for entry in ((info or {}).get("entries") or []):
                if not isinstance(entry, dict):
                    continue
                vid = (entry.get("id") or "").strip()
                title = (entry.get("title") or "").strip()
                if not vid or not title:
                    continue
                thumbs = entry.get("thumbnails") or []
                thumb_url = (
                    thumbs[-1].get("url")
                    if thumbs and isinstance(thumbs[-1], dict) and thumbs[-1].get("url")
                    else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                )
                results.append({
                    "videoId": vid,
                    "title": title,
                    "artist": entry.get("channel") or entry.get("uploader") or "YouTube",
                    "duration": float(entry.get("duration") or 0),
                    "thumbnail": thumb_url,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                })
                if len(results) >= limit:
                    break
        except Exception as exc:
            raise RuntimeError(f"Không tìm thấy bài hát: {exc}") from exc
        finally:
            gc.collect()

    if results:
        with SEARCH_CACHE_LOCK:
            _purge_and_store(SEARCH_CACHE, cache_key, results, now + SEARCH_CACHE_TTL_SEC, SEARCH_CACHE_MAX_ITEMS, now)
    return results


def extract_youtube_resource(url: str, mode: str = "auto", split_chapters: bool = True, manual_tracklist: str = ""):
    clean_url = url.strip()
    parsed = urllib.parse.urlparse(clean_url)
    qs = urllib.parse.parse_qs(parsed.query)
    has_list = bool(qs.get("list"))
    vid = extract_youtube_video_id(clean_url)
    has_video = bool(vid) or bool(qs.get("v")) or ("youtu.be" in (parsed.netloc or "").lower())
    is_playlist_path = "/playlist" in (parsed.path or "").lower()
    use_playlist = mode == "playlist" or (mode == "auto" and has_list and (is_playlist_path or not has_video))

    if use_playlist:
        cache_key = ("pl", clean_url)
    elif vid:
        cache_key = ("yt", vid, bool(split_chapters), (manual_tracklist or "").strip())
    else:
        cache_key = ("raw", clean_url, mode, bool(split_chapters), (manual_tracklist or "").strip())

    now = time.time()
    with EXTRACT_CACHE_LOCK:
        cached = EXTRACT_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return copy.deepcopy(cached[1])

    if use_playlist:
        try:
            result = extract_youtube_playlist(clean_url)
        except Exception:
            if vid:
                result = extract_youtube_audio(
                    f"https://www.youtube.com/watch?v={vid}",
                    split_chapters=split_chapters,
                    manual_tracklist=manual_tracklist,
                )
            else:
                raise
    else:
        result = extract_youtube_audio(clean_url, split_chapters=split_chapters, manual_tracklist=manual_tracklist)

    ttl = EMBED_CACHE_TTL_SEC if result.get("embedFallback") else EXTRACT_CACHE_TTL_SEC
    with EXTRACT_CACHE_LOCK:
        _purge_and_store(EXTRACT_CACHE, cache_key, result, now + ttl, EXTRACT_CACHE_MAX_ITEMS, now)
    return result


def read_saved_playlist():
    if not PLAYLIST_FILE.exists():
        return None
    try:
        data = json.loads(PLAYLIST_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except Exception:
        return None


def write_saved_playlist(items):
    if not isinstance(items, list):
        raise ValueError("Playlist phải là danh sách JSON.")
    PLAYLIST_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


class ChristmasMusicHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print(f"[{self.address_string()}] {fmt % args}")

    def is_direct_local_request(self) -> bool:
        """Chỉ cho phép đọc/ghi playlist.json chung khi truy cập trực tiếp từ localhost (không qua link share/proxy)."""
        if "PORT" in os.environ:
            return False
        if any(self.headers.get(h) for h in ("X-Forwarded-For", "CF-Connecting-IP", "Forwarded", "X-Real-IP")):
            return False
        client_ip = (self.client_address[0] or "").strip()
        if client_ip not in ("127.0.0.1", "::1"):
            return False
        host_hdr = (self.headers.get("Host") or "").split(":", 1)[0].strip().lower()
        return host_hdr in ("127.0.0.1", "localhost", "")

    def send_json(self, status: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            _, js_rt = detect_js_runtimes()
            ck_meta = get_cookie_meta()
            return self.send_json(200, {
                "ok": True,
                "ytDlp": yt_dlp is not None,
                "hasCookies": bool(get_cookiefile_path()),
                "cookieLines": ck_meta["cookieLines"],
                "cookieAuthed": ck_meta["cookieAuthed"],
                "cookieFormat": ck_meta["cookieFormat"],
                "jsRuntime": js_rt,
                "embedFallbackSupport": True,
            })

        if path == "/api/playlist":
            if not self.is_direct_local_request():
                return self.send_json(200, {"items": None, "private": True})
            items = read_saved_playlist()
            return self.send_json(200, {"items": items})

        if path == "/api/lyrics":
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0]
            artist = (qs.get("artist") or [""])[0]
            dur = float((qs.get("duration") or ["0"])[0] or 0)
            auto_mode = (qs.get("auto") or ["0"])[0] == "1"
            if auto_mode:
                best_hit = fetch_best_lrclib_lyrics(q, artist, dur, return_meta=True)
                results = [{"lyrics": best_hit["lyrics"], "durDiff": best_hit.get("durDiff", 0)}] if best_hit else []
            else:
                results = search_lrclib(q, duration=dur, limit=8)
            return self.send_json(200, {"results": results})

        if path == "/api/search":
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0]
            limit = int((qs.get("limit") or ["5"])[0] or 5)
            try:
                results = search_youtube_songs(q, limit=limit)
                return self.send_json(200, {"results": results})
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                return self.send_json(500, {"error": str(exc)})

        if path == "/api/youtube":
            qs = urllib.parse.parse_qs(parsed.query)
            yt_url = (qs.get("url") or [""])[0]
            mode = (qs.get("mode") or ["auto"])[0]
            try:
                result = extract_youtube_resource(yt_url, mode=mode)
                return self.send_json(200, result)
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                return self.send_json(500, {"error": format_ytdlp_error(exc)})

        if path == "/api/audio-proxy":
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("url") or [""])[0]
            return self.proxy_audio_stream(target)

        if path == "/api/image-proxy":
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("url") or [""])[0]
            return self.proxy_image(target)

        return self.serve_static(path)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return self.send_json(400, {"error": "Dữ liệu JSON không hợp lệ."})

        if path == "/api/youtube":
            yt_url = (data.get("url") or "").strip()
            mode = (data.get("mode") or "auto").strip()
            split_chapters = data.get("splitChapters", True)
            manual_tracklist = data.get("tracklist") or ""
            try:
                result = extract_youtube_resource(
                    yt_url,
                    mode=mode,
                    split_chapters=bool(split_chapters),
                    manual_tracklist=str(manual_tracklist),
                )
                return self.send_json(200, result)
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception as exc:
                return self.send_json(500, {"error": format_ytdlp_error(exc)})

        if path == "/api/playlist":
            try:
                items = data.get("items", [])
                if not self.is_direct_local_request():
                    return self.send_json(200, {"ok": True, "localOnly": True, "count": len(items)})
                write_saved_playlist(items)
                return self.send_json(200, {"ok": True, "count": len(items)})
            except Exception as exc:
                return self.send_json(400, {"error": str(exc)})

        return self.send_json(404, {"error": "API không tồn tại."})

    def proxy_audio_stream(self, target_url: str):
        parsed = urllib.parse.urlparse(target_url)
        host = (parsed.hostname or "").lower()
        allowed = host.endswith(("googlevideo.com", "fbcdn.net", "fbsbx.com"))
        if parsed.scheme not in ("http", "https") or not allowed:
            return self.send_json(400, {"error": "URL stream dự phòng không hợp lệ."})

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "*/*",
        }
        if host.endswith(("fbcdn.net", "fbsbx.com")):
            headers["Referer"] = "https://www.facebook.com/"
        if "Range" in self.headers:
            headers["Range"] = self.headers["Range"]

        headers_sent = False
        try:
            upstream = None
            for attempt in range(3):
                req = urllib.request.Request(target_url, headers=headers)
                try:
                    upstream = urllib.request.urlopen(req, context=get_ssl_context(), timeout=20)
                    break
                except urllib.error.HTTPError as retry_exc:
                    if retry_exc.code == 403 and host.endswith("googlevideo.com") and attempt < 2:
                        try:
                            retry_exc.close()
                        except Exception:
                            pass
                        time.sleep(0.35 * (attempt + 1))
                        continue
                    raise

            with upstream:
                self.send_response(upstream.status)
                for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                    val = upstream.headers.get(h)
                    if val:
                        self.send_header(h, val)
                if not upstream.headers.get("Accept-Ranges"):
                    self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                headers_sent = True
                while True:
                    chunk = upstream.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except urllib.error.HTTPError as exc:
            if not headers_sent:
                self.send_json(exc.code, {"error": f"Luồng âm thanh trả về HTTP {exc.code}"})
        except Exception as exc:
            if not headers_sent:
                self.send_json(502, {"error": f"Lỗi stream dự phòng: {exc}"})

    def proxy_image(self, target_url: str):
        parsed = urllib.parse.urlparse(target_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return self.send_json(400, {"error": "URL ảnh không hợp lệ."})

        req = urllib.request.Request(
            target_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": "https://www.youtube.com/",
            },
        )
        try:
            with urllib.request.urlopen(req, context=get_ssl_context(), timeout=10) as upstream:
                ctype = (upstream.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
                if not (ctype.startswith("image/") or ctype == "application/octet-stream"):
                    return self.send_json(400, {"error": "Nội dung trả về không phải hình ảnh."})
                data = upstream.read(2 * 1024 * 1024)
                self.send_response(200)
                self.send_header("Content-Type", ctype if ctype.startswith("image/") else "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)
        except Exception as exc:
            self.send_json(502, {"error": f"Lỗi tải ảnh: {exc}"})

    def serve_static(self, req_path: str):
        rel = urllib.parse.unquote(req_path.lstrip("/")) or "index.html"
        target = (BASE_DIR / rel).resolve()
        if BASE_DIR not in target.parents and target != BASE_DIR:
            return self.send_json(403, {"error": "Forbidden"})
        if target.is_dir():
            target = target / "index.html"

        # Chỉ cho phép tải giao diện index.html và tệp trong thư mục music/; chặn truy cập mã nguồn server.py, playlist.json, .bat
        music_dir = (BASE_DIR / "music").resolve()
        is_allowed_static = (target == (BASE_DIR / "index.html").resolve()) or (music_dir in target.parents)
        if not is_allowed_static:
            return self.send_json(403, {"error": "Forbidden"})

        if not target.exists() or not target.is_file():
            return self.send_json(404, {"error": "Not found"})

        mime, _ = mimetypes.guess_type(str(target))
        mime = mime or "application/octet-stream"
        size = target.stat().st_size
        range_header = self.headers.get("Range")

        if range_header and range_header.startswith("bytes="):
            spec = range_header.split("=", 1)[1].split(",")[0].strip()
            start_s, end_s = spec.split("-", 1)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else size - 1
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()

            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with target.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(size))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with target.open("rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


if __name__ == "__main__":
    server = QuietThreadingHTTPServer((HOST, PORT), ChristmasMusicHandler)
    print(f"Merry Christmas 2026 Server dang chay tai: http://{HOST}:{PORT}")
    print("Nhan Ctrl+C de tat server.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
