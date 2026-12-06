# 🎄 Cây Thông Noel 3D & Trình Phát Nhạc (Merry Christmas 2026)

Ứng dụng web tương tác kết hợp **cây thông Noel 3D Three.js** với hiệu ứng cực quang, bokeh, tuyết rơi 3D, ánh sáng phản xạ theo nhạc và trình phát nhạc tích hợp YouTube / lyric đồng bộ thời gian thực.

---

## ✨ Tính năng nổi bật

- **Cảnh 3D Three.js & Hiệu ứng hậu kỳ**:
  - Xoay tự do 360°, phóng to/thu nhỏ, đặt lại góc nhìn và chế độ **Cận cảnh / Toàn cảnh**.
  - Điều chỉnh **Tốc độ xoay** (`0x` – `3.0x`) và **Độ phát sáng Bloom** (`0%` – `150%`).
  - **4 bảng màu**: `Mint-Neon`, `Vàng Kim`, `Băng Giá`, và `🎨 Tự động` (trích màu chủ đạo từ ảnh bìa bài hát đang phát).
  - **3 kiểu nháy đèn LED**: `Thở nhạc`, `Xoắn ốc`, `Ấm áp tĩnh`.
  - Hỗ trợ **Tuyết rơi 3D**, **Tự ẩn UI (Cinema)** và **Tiết kiệm pin (Lite)** (giảm hiệu ứng nặng & giới hạn khung hình cho máy cấu hình thấp).
- **Trình phát nhạc & YouTube**:
  - Có sẵn bài hát mặc định trong `music/man-bu-xiang-gang-1999.m4a` kèm ảnh bìa `music/cover.jpg`.
  - Hỗ trợ **tìm kiếm trực tiếp tên bài hát** hoặc **dán link YouTube / playlist / tracklist** để thêm vào danh sách phát.
  - Tự động trích luồng audio qua `yt-dlp` kèm `yt-dlp-ejs` + `deno`; nếu môi trường cloud bị YouTube chặn bot (`429`/sign-in), trình phát tự chuyển sang chế độ dự phòng **YouTube Embed** (`embedFallbackSupport`).
- **Lyrics đồng bộ & hiệu ứng theo giọng hát**:
  - Tự động tìm lời nhạc đồng bộ thời gian (hỗ trợ chuẩn `.lrc`, Enhanced LRC và phụ đề YouTube `json3`) qua LRCLIB và YouTube subtitles, kèm nút chỉnh độ trễ lyric (`-0.5s` / `+0.5s`).
  - Hiển thị song song **bảng Lyrics** dưới góc màn hình và **Lyrics uốn vòng quanh cây thông** (`Lyrics ở cây`).
  - Tùy chọn **Chữ nảy theo giọng** (`vocalLyricPopSwitch`): từng chữ/âm tiết phóng to & phát sáng theo dải tần giọng hát (Web Audio bandpass analyser), có công tắc bật/tắt độc lập trong bảng **Tùy chỉnh**.
- **Không gian thư giãn & Tối ưu tài nguyên**:
  - **Chill Mixer**: trộn thêm tiếng mưa / tiếng lửa trại và hẹn giờ tự tắt nhạc.
  - Backend viết bằng Python stdlib (`ThreadingHTTPServer`), streamer file tĩnh đọc theo từng khối 64KB và cache tối ưu cho gói hosting miễn phí 512MB RAM.

---

## 📁 Cấu trúc thư mục

```text
.
├── index.html                 # Giao diện, cảnh 3D Three.js và trình phát nhạc/lyrics
├── server.py                  # Backend HTTP phục vụ file tĩnh, YouTube search/extract, audio proxy & lyrics
├── requirements.txt           # Dependencies Python (yt-dlp, yt-dlp-ejs, deno, certifi)
├── render.yaml                # Cấu hình deploy lên Render (Python 3.11.7, free plan)
├── Chay_Web_Noel.bat          # Script mở nhanh web & chạy server cục bộ trên Windows
├── Share_Link_Cong_Khai.bat   # Script tạo link HTTPS tạm qua Cloudflare Tunnel hoặc Pinggy SSH
└── music/
    ├── cover.jpg              # Ảnh bìa mặc định
    └── man-bu-xiang-gang-1999.m4a
```

> Lưu ý: `playlist.json` và `cookies.txt` được liệt kê trong `.gitignore` để giữ danh sách phát cá nhân và cookie không bị đẩy lên Git.

---

## 🚀 Chạy trên máy cá nhân

### Yêu cầu
- **Python 3.11+** (hoặc Python 3.10+ tương thích các gói trong `requirements.txt`)

### Cài đặt & khởi chạy

1. Cài đặt các thư viện cần thiết:

```bash
pip install -r requirements.txt
```

2. Chạy server:
   - **Trên Windows**: bấm đúp [Chay_Web_Noel.bat](Chay_Web_Noel.bat) để tự mở trình duyệt và chạy server.
   - **Hoặc chạy bằng dòng lệnh (Windows / macOS / Linux)**:

```bash
python server.py
```

3. Mở trình duyệt tại:

```text
http://127.0.0.1:8765
```

### Chia sẻ link HTTPS tạm từ máy Windows
Chạy [Share_Link_Cong_Khai.bat](Share_Link_Cong_Khai.bat): script sẽ kiểm tra server ở cổng `8765` (tự khởi động nếu chưa chạy), sau đó mở tunnel qua `cloudflared` (`https://....trycloudflare.com`) hoặc tự chuyển sang **Pinggy SSH Tunnel** (`https://....free.pinggy.net`) nếu không có `cloudflared`.

---

## ☁️ Deploy lên Render

Dự án đã có sẵn cấu hình [render.yaml](render.yaml):

- **Runtime**: Python (`3.11.7`)
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**: `python server.py` (tự nhận biến môi trường `PORT`, mặc định lắng nghe `0.0.0.0` khi có `PORT`)
- **Health Check**: `/api/health`

### Biến môi trường tùy chọn
- `PORT`: cổng HTTP cho server (mặc định `8765`).
- `HOST`: địa chỉ bind (mặc định `127.0.0.1` ở local, `0.0.0.0` khi có `PORT`).
- `YOUTUBE_COOKIES` hoặc `YOUTUBE_COOKIES_B64`: chuỗi cookie YouTube (Netscape / JSON hoặc dạng Base64) để hạn chế lỗi yêu cầu đăng nhập / anti-bot khi `yt-dlp` chạy trên IP cloud.

---

## 🔌 Các API của `server.py`

| Method | Endpoint | Chức năng |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Kiểm tra trạng thái server, phiên bản hỗ trợ `yt-dlp` / `embedFallbackSupport` |
| `GET` / `POST` | `/api/playlist` | Đọc và lưu danh sách phát vào `playlist.json` |
| `GET` | `/api/search` | Tìm kiếm bài hát trên YouTube theo từ khóa |
| `GET` / `POST` | `/api/youtube` | Trích thông tin video/playlist, phụ đề (`json3`) và URL phát âm thanh từ YouTube |
| `GET` | `/api/lyrics` | Tìm kiếm lời bài hát đồng bộ LRC qua LRCLIB |
| `GET` | `/api/audio-proxy` | Stream trung gian luồng âm thanh kèm hỗ trợ `Range` |
| `GET` | `/api/image-proxy` | Proxy ảnh bìa (tránh CORS khi trích màu chủ đạo cho chế độ `🎨 Tự động`) |
